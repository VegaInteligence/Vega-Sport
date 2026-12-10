"use client";
import React, {
  useContext,
  useDeferredValue,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";
import Link from "next/link";
import Icon from "./Icon.jsx";
import { Media, Skeleton } from "./UI.jsx";
import { FootballContext } from "../hooks/FootballContext.jsx";
import { normalizeText, number } from "../services/format.js";
import {
  buildSearchIndex,
  liftFavouriteResults,
  searchIndex,
  globalCompetitionCatalog,
  searchedEdition,
  SEARCH_LABELS,
} from "../services/global-search.js";
import { cachedResource, useResource } from "../services/resources.js";
import useFavourites from "../hooks/useFavourites.js";
import { nationName, useNations } from "../services/nations.js";
import { cupIndex, servesCupWorkerIndex } from "../services/catalog-client.js";
import {
  hasBoundedSearch,
  searchIdentities,
} from "../services/global-search-client.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatOrdinal } from "../i18n/engine.js";
import { localizeCountry } from "../i18n/countries.js";

const PAGES = {
  players: "/joueurs/",
  clubs: "/clubs/",
  nations: "/nations/",
  competitions: "/competitions/",
};
const NATION_LIMIT = 4;

/** The national teams whose French or English name holds the typed text, a name that starts with it first. */
function matchNations(list, text, lang, t) {
  const needle = normalizeText(String(text || "").trim());
  if (needle.length < 2 || !list?.length) return [];
  return list
    .map((n) => {
      const french = nationName(n.name);
      const display = lang === "fr" ? french : localizeCountry(french, lang);
      const names = [normalizeText(display), normalizeText(french), normalizeText(n.name)];
      const at = Math.min(...names.map((name) => (name.includes(needle) ? (name.startsWith(needle) ? 0 : 1) : 9)));
      return { n, display, at };
    })
    .filter((x) => x.at < 9)
    .sort((a, b) => a.at - b.at || (a.n.ranking?.rank ?? 999) - (b.n.ranking?.rank ?? 999) || a.display.localeCompare(b.display))
    .slice(0, NATION_LIMIT)
    .map(({ n, display }) => ({
      kind: "nations",
      id: n.id,
      name: display,
      imageUrl: n.imageUrl,
      meta: n.ranking
        ? t("search.nationRankMeta", {
            ordinal: lang === "fr" && n.ranking.rank === 1 ? "1re" : formatOrdinal(n.ranking.rank, lang),
          })
        : t("search.nationalTeam"),
    }));
}
const EMPTY_DATA = { appearances: [], matches: [] };
const EMPTY_COMPETITIONS = [];

/**
 * Navbar search. The typed text lives only in this component: no URL write
 * and no app-wide render per keystroke. Results follow in a deferred render
 * from bounded identity reads, independent of the page's competition filter.
 * The competition catalogue already in memory remains searchable immediately.
 *
 * `sheet` is the phone's search, opened from the tab bar: a bar floating over
 * the page, which takes the focus as it appears, with the results in a panel
 * under it. `onClose` is called by its close button, Escape and a followed
 * result (with "keyboard" when the keyboard closed it).
 *
 * In the header the search is `is-engaged` from the moment its field takes the
 * focus until the visitor leaves it (a click elsewhere, Escape, the Tab key, a
 * followed result). Where the header has no room for a field (styles.css, 641
 * to 919px) the search is its icon and opens as a field only while engaged.
 */
export default function GlobalSearch({
  sheet = false,
  onClose,
  placeholder,
  ariaLabel,
}) {
  const f = useContext(FootballContext),
    { lang, t } = useI18n(),
    resolvedPlaceholder = placeholder ?? t("search.placeholder"),
    resolvedAriaLabel = ariaLabel ?? t("search.aria"),
    id = useId(),
    inputRef = useRef(null),
    rootRef = useRef(null),
    panelRef = useRef(null);
  const [query, setQuery] = useState(""),
    [open, setOpen] = useState(sheet),
    [armed, setArmed] = useState(sheet),
    [active, setActive] = useState(0),
    [settledQuery, setSettledQuery] = useState(""),
    // Declared last: tests/bounded-reads.test.mjs reads the states above by position.
    [engaged, setEngaged] = useState(false);
  const deferred = useDeferredValue(query);
  const season = f?.season;
  const remote = hasBoundedSearch(f?.manifest);
  const needle = query.trim();
  const searchCompetitions = armed && needle.length >= 2;
  const searchKey = JSON.stringify([
    season,
    needle.toLocaleLowerCase("fr"),
    f?.manifest?.publicationVersion || f?.manifest?.scouting?.sourceDigest,
  ]);
  const legacyCups = useResource(
    "supplemental-cup-index",
    () => cupIndex("supplemental"),
    searchCompetitions,
  );
  const workerCups = useResource(
    "cup-worker-index",
    () => cupIndex("worker"),
    searchCompetitions && (!remote || servesCupWorkerIndex(f?.manifest)),
  );
  // Compatibility with a backend deployed before the discovery endpoint. The
  // complete legacy index is requested only after typing, never on hover/focus.
  // An advertised endpoint failure must remain an error, not trigger this path.
  const legacySearch = useResource(
    `search-index:${f?.searchDataKey}`,
    () => f.searchData(),
    !remote && armed && needle.length >= 2 && Boolean(f?.searchData),
  );
  // Only a settled query starts a request. The bounded shared cache lets a
  // reopened query or a remounted header reuse its answer immediately, while
  // unsubscribing cancels an abandoned request.
  useEffect(() => {
    if (!remote || !open || needle.length < 2 || !season) return;
    const timer = setTimeout(() => setSettledQuery(searchKey), 150);
    return () => clearTimeout(timer);
  }, [remote, open, searchKey]);
  const remoteKey = `identity-search:${searchKey}`;
  const ready = Boolean(
    remote &&
    open &&
    needle.length >= 2 &&
    season &&
    (settledQuery === searchKey || cachedResource(remoteKey)),
  );
  const remoteResult = useResource(
    remoteKey,
    ({ signal }) => searchIdentities(needle, season, { signal }),
    ready,
  );
  const data = remote ? EMPTY_DATA : legacySearch.value || EMPTY_DATA;
  const baseCompetitions = f?.allCatalog?.length
    ? f.allCatalog
    : f?.allCompetitions?.length
      ? f.allCompetitions
      : f?.competitions || EMPTY_COMPETITIONS;
  const supplemental = workerCups.value?.competitions?.length
    ? workerCups.value
    : legacyCups.value;
  const competitions = useMemo(
    () =>
      globalCompetitionCatalog(
        baseCompetitions,
        supplemental,
        workerCups.value?.native,
      ),
    [baseCompetitions, supplemental, workerCups.value?.native],
  );
  const index = useMemo(
    () => (armed ? buildSearchIndex(data, competitions) : null),
    [armed, data, competitions],
  );
  // Effect 7: at equal relevance, the visitor's favourite clubs and players first.
  const favourites = useFavourites();
  const localResults = useMemo(
    () => searchIndex(index, deferred, { favourites }),
    [index, deferred, favourites],
  );
  const currentRemote = ready ? remoteResult : null;
  const loading =
    open &&
    needle.length >= 2 &&
    (legacyCups.loading || (remote ? !ready || remoteResult.loading : legacySearch.loading));
  const searchError = remote ? currentRemote?.error : legacySearch.error;
  // Defer /api/nations until the visitor actually types >= 2 chars so focusing the search bar
  // does not fire an uncached nations request.
  const nationList = useNations(armed && needle.length >= 2 ? f?.season : null);
  const nationResults = useMemo(
    () => matchNations(nationList.value?.nations, deferred, lang, t),
    [nationList.value, deferred, lang, t],
  );
  const results = useMemo(() => {
    const withNations = (r) => ({
      ...r,
      nations: nationResults,
      order: (r.order || []).flatMap((kind) => (kind === "clubs" ? ["clubs", "nations"] : [kind])),
      total: (r.total || 0) + nationResults.length,
    });
    if (!remote) return withNations(localResults);
    const players = liftFavouriteResults("players", currentRemote?.value?.players || [], deferred, favourites.players),
      clubs = liftFavouriteResults("clubs", currentRemote?.value?.clubs || [], deferred, favourites.clubs),
      competitions = localResults.competitions || [];
    return withNations({
      ...localResults,
      players,
      clubs,
      playersHasMore: currentRemote?.value?.playersHasMore,
      playersCount: undefined,
      clubsCount: undefined,
      total: players.length + clubs.length + competitions.length,
    });
  }, [remote, localResults, currentRemote?.value, nationResults, deferred, favourites]);
  const options = useMemo(
    () => results.order.flatMap((kind) => results[kind] || []),
    [results],
  );
  const stale = deferred !== query;
  const href = (item) =>
    f?.href
      ? f.href(PAGES[item.kind], {
          id: item.id,
          q: "",
          league: "",
          leagues: "",
          ranking: "",
          ...(item.kind === "players" ? { playerView: "" } : {}),
          ...(item.kind === "competitions"
            ? { edition: searchedEdition(item, query) }
            : {}),
          // A result outside the Top 7 + UEFA scope opens with every competition.
          ...(f.focus === "europe" && item.outside ? { focus: "all" } : {}),
        })
      : `${PAGES[item.kind]}?id=${encodeURIComponent(item.id)}`;
  const allPlayers = () =>
    f?.href
      ? f.href("/joueurs/", {
          id: "",
          q: query.trim(),
          playersView: "table",
          league: "",
          leagues: "",
          ranking: "all",
          focus: "all",
        })
      : `/joueurs/?q=${encodeURIComponent(query.trim())}`;

  useEffect(() => setActive(0), [results]);
  // "/" or Ctrl/⌘+K focuses the search from anywhere outside a field.
  useEffect(() => {
    if (sheet) return;
    const onKey = (event) => {
      const target = event.target,
        typing =
          target instanceof HTMLElement &&
          (target.isContentEditable ||
            ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));
      if (
        (event.key === "/" && !typing && !event.metaKey && !event.ctrlKey) ||
        ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k")
      ) {
        event.preventDefault();
        inputRef.current?.focus();
        inputRef.current?.select();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [sheet]);
  useEffect(() => {
    // The sheet has no outside: its results stay until it closes.
    if (!(open || engaged) || sheet) return;
    const close = (event) => {
      if (rootRef.current?.contains(event.target)) return;
      setOpen(false);
      setEngaged(false);
    };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, [open, engaged, sheet]);
  // The focus left for another control of the page (the Tab key, a click on a button): the
  // search closes. A focus that goes nowhere stays engaged: Safari gives none to a clicked
  // button, and the clear button must still be there when the click ends.
  const onLeave = (event) => {
    const next = event.relatedTarget;
    if (sheet || !next || rootRef.current?.contains(next)) return;
    setOpen(false);
    setEngaged(false);
  };

  // Results are real links: Enter follows the highlighted one.
  function close() {
    setOpen(false);
    setEngaged(false);
    setQuery("");
    inputRef.current?.blur();
    onClose?.();
  }
  const follow = (selector) =>
    panelRef.current?.querySelector(selector)?.click();
  function onKeyDown(event) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (!options.length) return;
      event.preventDefault();
      setOpen(true);
      setActive((value) =>
        event.key === "ArrowDown"
          ? (value + 1) % options.length
          : (value - 1 + options.length) % options.length,
      );
    } else if (event.key === "Enter") {
      // Enter acts on the results shown for the text actually typed.
      if (stale) return;
      event.preventDefault();
      if (options[active]) follow(`#${CSS.escape(`${id}-option-${active}`)}`);
      else follow(".global-search-all");
    } else if (event.key === "Escape") {
      if (sheet) onClose?.("keyboard");
      else if (open && query) setOpen(false);
      else {
        setQuery("");
        setEngaged(false);
        inputRef.current?.blur();
      }
    }
  }

  const show = open && query.trim().length >= 2;
  const listId = `${id}-results`;
  let position = -1;
  return (
    <div
      className={`global-search${show ? " is-open" : ""}${sheet ? " is-sheet" : ""}${engaged && !sheet ? " is-engaged" : ""}`}
      ref={rootRef}
      onBlur={onLeave}
    >
      <div className="global-search-field">
        <Icon name="search" />
        <input
          ref={inputRef}
          type="search"
          role="combobox"
          aria-label={resolvedAriaLabel}
          aria-expanded={show}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={
            show && options[active] ? `${id}-option-${active}` : undefined
          }
          autoComplete="off"
          autoFocus={sheet}
          enterKeyHint="search"
          maxLength={100}
          spellCheck="false"
          placeholder={resolvedPlaceholder}
          value={query}
          onFocus={() => {
            setArmed(true);
            setOpen(true);
            setEngaged(true);
          }}
          onChange={(event) => {
            setQuery(event.target.value);
            setOpen(true);
          }}
          onKeyDown={onKeyDown}
        />
        {query ? (
          <button
            type="button"
            className="global-search-clear"
            aria-label={t("calendar.clearSearch")}
            onClick={() => {
              setQuery("");
              inputRef.current?.focus();
            }}
          >
            <Icon name="close" />
          </button>
        ) : sheet ? (
          <button
            type="button"
            className="global-search-clear"
            aria-label={t("search.closeAria")}
            // A click without a pointer (detail 0) comes from the keyboard.
            onClick={(event) =>
              onClose?.(event.detail ? undefined : "keyboard")
            }
          >
            <Icon name="close" />
          </button>
        ) : (
          <kbd className="global-search-hint" aria-hidden="true">
            /
          </kbd>
        )}
      </div>
      {show && (
        <div
          ref={panelRef}
          className={`global-search-panel${stale ? " is-stale" : ""}`}
          id={listId}
          role="listbox"
          aria-label={t("search.resultsAria")}
        >
          {loading && !results.total ? (
            <Skeleton label={t("search.loadingData")} lines={2} />
          ) : (
            <>
              {results.order.map((kind) =>
                results[kind]?.length ? (
                  <div
                    className="global-search-group"
                    role="group"
                    aria-label={t(`search.group.${kind}`) || SEARCH_LABELS[kind]}
                    key={kind}
                  >
                    <p className="global-search-heading" aria-hidden="true">
                      {t(`search.group.${kind}`) || SEARCH_LABELS[kind]}
                      {results[`${kind}Count`] > results[kind].length && (
                        <span>{number(results[`${kind}Count`])}</span>
                      )}
                    </p>
                    {results[kind].map((item) => {
                      position++;
                      const index = position;
                      const meta =
                        kind === "competitions" && item.meta
                          ? localizeCountry(item.meta, lang)
                          : item.meta;
                      return (
                        <Link
                          key={item.id}
                          id={`${id}-option-${index}`}
                          role="option"
                          aria-selected={index === active}
                          className="global-search-option"
                          href={href(item)}
                          prefetch={false}
                          onPointerDown={(event) => event.preventDefault()}
                          onPointerMove={() => setActive(index)}
                          onClick={close}
                        >
                          <Media
                            name={item.name}
                            url={item.imageUrl}
                            initials={kind !== "competitions"}
                            className={
                              kind === "players" ? "player-avatar" : "crest"
                            }
                          />
                          <span className="global-search-copy">
                            <strong>{item.name}</strong>
                            {meta && <span>{meta}</span>}
                          </span>
                          <Icon name="arrow" />
                        </Link>
                      );
                    })}
                  </div>
                ) : null,
              )}
              {loading && results.total > 0 && (
                <p className="global-search-note" role="status">
                  {t("search.searchingEntities")}
                </p>
              )}
              {searchError && (
                <p className="global-search-note" role="alert">
                  {searchError}
                </p>
              )}
              {!results.total && !searchError && !loading && (
                <p className="global-search-note" role="status">
                  {stale || !index
                    ? t("ui.searching")
                    : t("search.noResults", { query: query.trim() })}
                </p>
              )}
              {(results.playersHasMore ||
                results.playersCount > results.players?.length) && (
                <Link
                  className="global-search-all"
                  href={allPlayers()}
                  prefetch={false}
                  onPointerDown={(event) => event.preventDefault()}
                  onClick={close}
                >
                  {remote
                    ? t("search.viewAllPlayers")
                    : t("search.viewCountPlayers", { count: number(results.playersCount) })}
                  <Icon name="arrow" />
                </Link>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
