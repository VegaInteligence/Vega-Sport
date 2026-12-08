"use client";
// Account onboarding popup over the site (VI-178, GitHub #294; docs/COMPTES_SITE.md section 11).
// Approved direction (29 Nov 2026): minimalist 540 px centered card on desktop, bottom sheet on mobile,
// 4 fast steps (Bienvenue, Compétitions, Équipes [Clubs / Sélections], Joueurs), 4 thin progress bars,
// single quiet « Passer » action, no country choice (automatic, editable in /compte#parametres).
import "../onboarding.css";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { ArrowRight, Check, CircleAlert, Search } from "lucide-react";
import AccountArt from "./AccountArt.jsx";
import { Media } from "./UI.jsx";
import { useFootball } from "../hooks/FootballContext.jsx";
import { useResearch } from "../hooks/ResearchContext.jsx";
import { useHomeCompetitions } from "./HomePreferences.jsx";
import { inEuropeFocus } from "../../../shared/competition-scope.js";
import { competitionCountryLabel, countryLabel } from "../services/competition-selector.js";
import { nationName } from "../services/nations.js";
import { completeOnboarding } from "../services/account-state.js";
import {
  competitionPatch,
  filterOnboardingItems,
  mergeOnboardingEntries,
  normalizeSuggestedClubs,
  normalizeSuggestedNations,
  normalizeSuggestedPlayers,
} from "../services/account-onboarding.js";
import { searchIdentities } from "../services/global-search-client.js";
import { json } from "../services/resources.js";
import { toContract } from "../services/user-preferences.js";
import { readPreferredCompetition, readTheme } from "../services/local-preferences.js";
import { normalizeText } from "../model.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { useI18nExtra } from "../i18n/extra-client.js";
import { localizeCompetitionCountry, localizeCountry } from "../i18n/countries.js";

const STEPS = 4;

const PILLAR_KEYS = [
  { num: "01", titleKey: "onboarding.pillar1Title", textKey: "onboarding.pillar1Text" },
  { num: "02", titleKey: "onboarding.pillar2Title", textKey: "onboarding.pillar2Text" },
  { num: "03", titleKey: "onboarding.pillar3Title", textKey: "onboarding.pillar3Text" },
];

function formatClubSubtitle(subtitle, lang) {
  if (!subtitle) return "";
  return /^[A-Z]{3}$/.test(subtitle) ? localizeCountry(countryLabel(subtitle), lang) : subtitle;
}

export default function AccountOnboardingDialog() {
  useI18nExtra();
  const f = useFootball();
  const { lang, t } = useI18n();
  const research = useResearch();
  const { competitions } = useHomeCompetitions(f);
  const season = f.season || f.manifest?.defaultSeason || "";

  const [step, setStep] = useState(0);
  const [teamTab, setTeamTab] = useState("clubs");
  const [compQuery, setCompQuery] = useState("");
  const [teamQuery, setTeamQuery] = useState("");
  const [playerQuery, setPlayerQuery] = useState("");

  // Competitions draft: untouched until user interacts so skipping or finishing without touching keeps existing scope.
  const [compTouched, setCompTouched] = useState(false);
  const [selectedLeagues, setSelectedLeagues] = useState(() => new Set(f.preferences?.favoriteLeagueIds || []));

  // Selected clubs, nations, players keyed by id → normalized item.
  const [pickedClubs, setPickedClubs] = useState(() => new Map());
  const [pickedNations, setPickedNations] = useState(() => new Map());
  const [pickedPlayers, setPickedPlayers] = useState(() => new Map());

  // Curated suggestions from cached public endpoints.
  const [suggestedClubs, setSuggestedClubs] = useState([]);
  const [suggestedNations, setSuggestedNations] = useState([]);
  const [suggestedPlayers, setSuggestedPlayers] = useState([]);
  const [suggestionsReady, setSuggestionsReady] = useState({ clubs: false, nations: false, players: false });

  // Live search results from /api/search for clubs & players.
  const [clubSearch, setClubSearch] = useState(null);
  const [playerSearch, setPlayerSearch] = useState(null);
  const [searchingClubs, setSearchingClubs] = useState(false);
  const [searchingPlayers, setSearchingPlayers] = useState(false);

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const dialogRef = useRef(null);
  const titleId = useId();

  // Lock page scroll while the modal is open and move keyboard focus inside.
  useEffect(() => {
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    dialogRef.current?.focus({ preventScroll: true });
    return () => {
      document.body.style.overflow = previous;
    };
  }, []);

  // Load curated top clubs, nations, and players once from cached public reads (B7: fail silently).
  useEffect(() => {
    if (!season) return undefined;
    let alive = true;
    const qs = (params) => new URLSearchParams(params).toString();
    json(`/api/rankings/power?${qs({ kind: "clubs", season, limit: "24" })}`)
      .then((body) => alive && setSuggestedClubs(normalizeSuggestedClubs(body)))
      .catch(() => {})
      .finally(() => alive && setSuggestionsReady((s) => ({ ...s, clubs: true })));
    json(`/api/nations?${qs({ season })}`)
      .then((body) => alive && setSuggestedNations(normalizeSuggestedNations(body)))
      .catch(() => {})
      .finally(() => alive && setSuggestionsReady((s) => ({ ...s, nations: true })));
    json(`/api/rankings/level?${qs({ season, universe: "men", limit: "24" })}`)
      .then((body) => alive && setSuggestedPlayers(normalizeSuggestedPlayers(body)))
      .catch(() => {})
      .finally(() => alive && setSuggestionsReady((s) => ({ ...s, players: true })));
    return () => {
      alive = false;
    };
  }, [season]);

  // Debounced live search for clubs when user types 2+ characters.
  useEffect(() => {
    const q = teamQuery.trim();
    if (teamTab !== "clubs" || q.length < 2 || !season) {
      setClubSearch(null);
      setSearchingClubs(false);
      return undefined;
    }
    const controller = new AbortController();
    setSearchingClubs(true);
    const timer = window.setTimeout(() => {
      searchIdentities(q, season, { signal: controller.signal })
        .then((body) => !controller.signal.aborted && setClubSearch(normalizeSuggestedClubs(body)))
        .catch(() => !controller.signal.aborted && setClubSearch(null))
        .finally(() => !controller.signal.aborted && setSearchingClubs(false));
    }, 180);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [teamTab, teamQuery, season]);

  // Debounced live search for players when user types 2+ characters.
  useEffect(() => {
    const q = playerQuery.trim();
    if (q.length < 2 || !season) {
      setPlayerSearch(null);
      setSearchingPlayers(false);
      return undefined;
    }
    const controller = new AbortController();
    setSearchingPlayers(true);
    const timer = window.setTimeout(() => {
      searchIdentities(q, season, { signal: controller.signal })
        .then((body) => !controller.signal.aborted && setPlayerSearch(normalizeSuggestedPlayers(body)))
        .catch(() => !controller.signal.aborted && setPlayerSearch(null))
        .finally(() => !controller.signal.aborted && setSearchingPlayers(false));
    }, 180);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [playerQuery, season]);

  // Competitions catalog & Europe preset.
  const detailedCompetitions = useMemo(() => {
    const catalog = f?.allCatalog || [];
    const byId = new Map(catalog.map((item) => [item.id, item]));
    const byName = new Map();
    for (const item of catalog) byName.set(item.name, byName.has(item.name) ? null : item);
    return competitions.map((competition) => {
      const metadata = byId.get(competition.id) || byName.get(competition.name);
      return metadata ? { ...metadata, ...competition } : competition;
    });
  }, [competitions, f?.allCatalog]);

  const europeIds = useMemo(() => detailedCompetitions.filter(inEuropeFocus).map((c) => c.id), [detailedCompetitions]);
  const isEurope =
    selectedLeagues.size > 0 && selectedLeagues.size === europeIds.length && europeIds.every((id) => selectedLeagues.has(id));

  const visibleCompetitions = useMemo(() => {
    const needle = normalizeText(compQuery).trim();
    if (!needle) return detailedCompetitions;
    return detailedCompetitions.filter((c) =>
      normalizeText(
        [c.name, c.country, competitionCountryLabel(c), localizeCompetitionCountry(c, lang)].filter(Boolean).join(" "),
      ).includes(needle),
    );
  }, [detailedCompetitions, compQuery, lang]);

  // Visible clubs: merge remote search hits (first) + local matches from curated + picked items.
  const visibleClubs = useMemo(() => {
    const local = filterOnboardingItems(suggestedClubs, teamQuery);
    const base = clubSearch ? [...clubSearch, ...local] : local;
    if (!teamQuery.trim()) {
      // Keep picked items that came from search visible at top of curated list.
      const extra = [...pickedClubs.values()].filter((p) => !base.some((c) => c.id === p.id));
      return [...extra, ...base];
    }
    const seen = new Set();
    return base.filter((item) => (seen.has(item.id) ? false : (seen.add(item.id), true)));
  }, [suggestedClubs, clubSearch, teamQuery, pickedClubs]);

  // Visible nations: localize names and filter locally.
  const localizedNations = useMemo(
    () =>
      suggestedNations.map((n) => {
        const french = nationName(n.name);
        return {
          ...n,
          displayName: lang === "fr" ? french : localizeCountry(french, lang),
        };
      }),
    [suggestedNations, lang],
  );
  const visibleNations = useMemo(() => {
    const needle = normalizeText(teamQuery).trim();
    const list = needle
      ? localizedNations.filter((n) => normalizeText(`${n.displayName} ${n.name} ${n.subtitle}`).includes(needle))
      : localizedNations.slice(0, 24);
    return list;
  }, [localizedNations, teamQuery]);

  // Visible players: remote search hits (first) + local matches from curated.
  const visiblePlayers = useMemo(() => {
    const local = filterOnboardingItems(suggestedPlayers, playerQuery);
    const base = playerSearch ? [...playerSearch, ...local] : local;
    if (!playerQuery.trim()) {
      const extra = [...pickedPlayers.values()].filter((p) => !base.some((c) => c.id === p.id));
      return [...extra, ...base];
    }
    const seen = new Set();
    return base.filter((item) => (seen.has(item.id) ? false : (seen.add(item.id), true)));
  }, [suggestedPlayers, playerSearch, playerQuery, pickedPlayers]);

  const toggleLeague = (id) => {
    setCompTouched(true);
    setSelectedLeagues((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const toggleMapItem = (setter, item) => {
    setter((prev) => {
      const next = new Map(prev);
      if (next.has(item.id)) next.delete(item.id);
      else next.set(item.id, item);
      return next;
    });
  };

  const totalSelected =
    (compTouched ? selectedLeagues.size : 0) + pickedClubs.size + pickedNations.size + pickedPlayers.size;

  // B5: Skip marks is_onboarded = true without modifying existing browser preferences/favourites.
  async function handleSkip() {
    if (busy) return;
    setBusy(true);
    setError("");
    const result = await completeOnboarding({ savePreferences: false });
    if (!result.ok) {
      setError(result.error?.message || t("onboarding.saveError"));
      setBusy(false);
    }
  }

  // B4: Apply selections into stores, flush preferences, then mark is_onboarded = true.
  async function handleFinish() {
    if (busy) return;
    setBusy(true);
    setError("");

    const prefPatch = competitionPatch({
      touched: compTouched,
      selectedIds: [...selectedLeagues],
      europeIds,
    });
    const additions = [
      ...[...pickedClubs.values()].map((c) => ({ id: c.id, kind: "clubs", name: c.name, imageUrl: c.imageUrl })),
      ...[...pickedNations.values()].map((n) => ({ id: n.id, kind: "nations", name: n.name, imageUrl: n.imageUrl })),
      ...[...pickedPlayers.values()].map((p) => ({
        id: p.id,
        kind: "players",
        name: p.name,
        season,
        imageUrl: p.imageUrl,
      })),
    ];

    const currentResearch = research?.data;
    const nextResearch = mergeOnboardingEntries(currentResearch, additions, season);
    const hasResearchChanges = nextResearch !== currentResearch;
    const hasChanges = Boolean(prefPatch) || hasResearchChanges;

    let nextPreferences = f.preferences;
    if (prefPatch) {
      f.changeFocus(prefPatch.focus);
      f.setFilters((current) => ({ ...current, league: "all", match: "all" }));
      f.savePreferences({ favoriteLeagueIds: prefPatch.favoriteLeagueIds, onboardingComplete: true });
      nextPreferences = {
        ...f.preferences,
        focus: prefPatch.focus,
        favoriteLeagueIds: prefPatch.favoriteLeagueIds,
        onboardingComplete: true,
      };
    }
    if (hasResearchChanges && research?.update) {
      research.update(() => nextResearch);
    }

    const nextContract = hasChanges
      ? toContract({
          preferences: nextPreferences,
          research: nextResearch,
          theme: readTheme(),
          competition: readPreferredCompetition(),
        })
      : null;

    const result = await completeOnboarding({ savePreferences: hasChanges, contract: nextContract });
    if (!result.ok) {
      setError(result.error?.message || t("onboarding.saveError"));
      setBusy(false);
    }
  }

  // B9: Escape skips when idle.
  useEffect(() => {
    const onKey = (event) => {
      if (event.key !== "Escape" || busy) return;
      event.preventDefault();
      handleSkip();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [busy]);

  const progressBars = (lightOnNight = false) => (
    <div className="onb-progress" role="group" aria-label={t("onboarding.stepOf", { step: step + 1, total: STEPS })}>
      {Array.from({ length: STEPS }, (_, index) => (
        <button
          key={index}
          type="button"
          className={`onb-progress-bar${lightOnNight ? " is-night" : ""}`}
          data-state={index === step ? "current" : index < step ? "done" : "todo"}
          aria-label={t("onboarding.stepNum", { step: index + 1 })}
          aria-current={index === step ? "step" : undefined}
          disabled={busy}
          onClick={() => setStep(index)}
        />
      ))}
    </div>
  );

  const ctaLabel =
    step === 0
      ? t("onboarding.chooseFavorites")
      : step === 3
        ? totalSelected > 0
          ? t("onboarding.finishCount", { count: totalSelected })
          : t("onboarding.finish")
        : t("onboarding.continue");

  return (
    <div className="onb-veil" role="presentation">
      <div
        ref={dialogRef}
        className="onb-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        data-step={step}
      >
        {step > 0 && <div className="onb-grab" aria-hidden="true" />}

        {step === 0 ? (
          <div className="onb-step">
            <div className="onb-hero">
              <AccountArt />
              <div className="onb-hero-top">
                {progressBars(true)}
                <button type="button" className="onb-skip is-night" onClick={handleSkip} disabled={busy}>
                  {t("onboarding.skip")}
                </button>
              </div>
              <div className="onb-hero-brand">
                <img src="/branding/vega/symbol-dark.svg" alt="" width="17" height="19" aria-hidden="true" />
                <span>Vega Sport</span>
              </div>
            </div>

            <h2 id={titleId} className="onb-title">
              {t("onboarding.welcome")}
              <span className="brand-dot" aria-hidden="true" />
            </h2>

            <ol className="onb-pillars">
              {PILLAR_KEYS.map((pillar) => (
                <li key={pillar.num} className="onb-pillar">
                  <span className="onb-pillar-num" aria-hidden="true">
                    {pillar.num}
                  </span>
                  <div className="onb-pillar-copy">
                    <strong>{t(pillar.titleKey)}</strong>
                    <p>{t(pillar.textKey)}</p>
                  </div>
                </li>
              ))}
            </ol>
          </div>
        ) : (
          <div className="onb-step">
            <div className="onb-topbar">
              {progressBars(false)}
              <button type="button" className="onb-skip" onClick={handleSkip} disabled={busy}>
                {t("onboarding.skip")}
              </button>
            </div>

            {step === 1 && (
              <>
                <h2 id={titleId} className="onb-title">
                  {t("onboarding.yourCompetitions")}
                  <span className="brand-dot" aria-hidden="true" />
                </h2>
                <div className="onb-controls">
                  <div className="onb-segment" role="group" aria-label={t("onboarding.quickPicksAria")}>
                    <button
                      type="button"
                      aria-pressed={selectedLeagues.size === 0}
                      onClick={() => {
                        setCompTouched(true);
                        setSelectedLeagues(new Set());
                      }}
                    >
                      {t("ui.all")}
                    </button>
                    <button
                      type="button"
                      aria-pressed={isEurope}
                      onClick={() => {
                        setCompTouched(true);
                        setSelectedLeagues(new Set(europeIds));
                      }}
                    >
                      {t("onboarding.top7Europe")}
                    </button>
                  </div>
                  <label className="onb-search">
                    <Search size={14} strokeWidth={1.9} aria-hidden="true" />
                    <input
                      type="search"
                      aria-label={t("ui.searchCompetitionAria")}
                      placeholder={t("onboarding.searchPlaceholder")}
                      value={compQuery}
                      onChange={(e) => setCompQuery(e.target.value)}
                    />
                  </label>
                </div>
                <div className="onb-grid" role="group" aria-label={t("nav.competitions")}>
                  {visibleCompetitions.map((competition) => {
                    const selected = selectedLeagues.has(competition.id);
                    return (
                      <button
                        key={competition.id}
                        type="button"
                        className="onb-tile"
                        data-id={competition.id}
                        aria-pressed={selected}
                        onClick={() => toggleLeague(competition.id)}
                      >
                        <Media name={competition.name} url={competition.imageUrl} kind="club" size={28} />
                        <span className="onb-tile-text">
                          <strong>{competition.name}</strong>
                          <small>{localizeCompetitionCountry(competition, lang)}</small>
                        </span>
                        {selected && (
                          <span className="onb-check" aria-hidden="true">
                            <Check size={11} strokeWidth={2.8} />
                          </span>
                        )}
                      </button>
                    );
                  })}
                  {!visibleCompetitions.length && (
                    <p className="onb-empty">{t("ui.noCompetitionFound")}</p>
                  )}
                </div>
              </>
            )}

            {step === 2 && (
              <>
                <h2 id={titleId} className="onb-title">
                  {t("onboarding.yourTeams")}
                  <span className="brand-dot" aria-hidden="true" />
                </h2>
                <div className="onb-controls">
                  <div className="onb-segment" role="group" aria-label={t("onboarding.teamTypeAria")}>
                    <button
                      type="button"
                      aria-pressed={teamTab === "clubs"}
                      onClick={() => {
                        setTeamTab("clubs");
                        setTeamQuery("");
                      }}
                    >
                      {t("nav.clubs")}{pickedClubs.size ? ` · ${pickedClubs.size}` : ""}
                    </button>
                    <button
                      type="button"
                      aria-pressed={teamTab === "nations"}
                      onClick={() => {
                        setTeamTab("nations");
                        setTeamQuery("");
                      }}
                    >
                      {t("nav.nations")}{pickedNations.size ? ` · ${pickedNations.size}` : ""}
                    </button>
                  </div>
                  <label className="onb-search">
                    <Search size={14} strokeWidth={1.9} aria-hidden="true" />
                    <input
                      type="search"
                      aria-label={teamTab === "clubs" ? t("clubs.searchAria") : t("onboarding.searchNationAria")}
                      placeholder={teamTab === "clubs" ? t("onboarding.clubPlaceholder") : t("onboarding.nationPlaceholder")}
                      value={teamQuery}
                      onChange={(e) => setTeamQuery(e.target.value)}
                    />
                  </label>
                </div>
                <div className="onb-grid" role="group" aria-label={teamTab === "clubs" ? t("nav.clubs") : t("nav.nations")}>
                  {teamTab === "clubs" ? (
                    <>
                      {visibleClubs.map((club) => {
                        const selected = pickedClubs.has(club.id);
                        return (
                          <button
                            key={club.id}
                            type="button"
                            className="onb-tile"
                            data-id={club.id}
                            aria-pressed={selected}
                            onClick={() => toggleMapItem(setPickedClubs, club)}
                          >
                            <Media name={club.name} url={club.imageUrl} kind="club" size={28} />
                            <span className="onb-tile-text">
                              <strong>{club.name}</strong>
                              {club.subtitle && <small>{formatClubSubtitle(club.subtitle, lang)}</small>}
                            </span>
                            {selected && (
                              <span className="onb-check" aria-hidden="true">
                                <Check size={11} strokeWidth={2.8} />
                              </span>
                            )}
                          </button>
                        );
                      })}
                      {!visibleClubs.length && (
                        <p className="onb-empty">
                          {searchingClubs || !suggestionsReady.clubs
                            ? t("clubs.loadingClubs")
                            : t("onboarding.noClubsFound")}
                        </p>
                      )}
                    </>
                  ) : (
                    <>
                      {visibleNations.map((nation) => {
                        const selected = pickedNations.has(nation.id);
                        return (
                          <button
                            key={nation.id}
                            type="button"
                            className="onb-tile"
                            data-id={nation.id}
                            aria-pressed={selected}
                            onClick={() => toggleMapItem(setPickedNations, nation)}
                          >
                            <Media name={nation.displayName} url={nation.imageUrl} kind="club" size={28} />
                            <span className="onb-tile-text">
                              <strong>{nation.displayName}</strong>
                              {nation.subtitle && <small>{nation.subtitle}</small>}
                            </span>
                            {selected && (
                              <span className="onb-check" aria-hidden="true">
                                <Check size={11} strokeWidth={2.8} />
                              </span>
                            )}
                          </button>
                        );
                      })}
                      {!visibleNations.length && (
                        <p className="onb-empty">
                          {!suggestionsReady.nations ? t("nations.loading") : t("nations.emptyFiltered")}
                        </p>
                      )}
                    </>
                  )}
                </div>
              </>
            )}

            {step === 3 && (
              <>
                <h2 id={titleId} className="onb-title">
                  {t("onboarding.yourPlayers")}
                  <span className="brand-dot" aria-hidden="true" />
                </h2>
                <label className="onb-search onb-search-wide">
                  <Search size={14} strokeWidth={1.9} aria-hidden="true" />
                  <input
                    type="search"
                    aria-label={t("onboarding.searchPlayerAria")}
                    placeholder={t("onboarding.searchPlayerPlaceholder")}
                    value={playerQuery}
                    onChange={(e) => setPlayerQuery(e.target.value)}
                  />
                </label>
                <div className="onb-grid" role="group" aria-label={t("nav.players")}>
                  {visiblePlayers.map((player) => {
                    const selected = pickedPlayers.has(player.id);
                    return (
                      <button
                        key={player.id}
                        type="button"
                        className="onb-tile"
                        data-id={player.id}
                        aria-pressed={selected}
                        onClick={() => toggleMapItem(setPickedPlayers, player)}
                      >
                        <Media name={player.name} url={player.imageUrl} kind="player" size={32} />
                        <span className="onb-tile-text">
                          <strong>{player.name}</strong>
                          {player.subtitle && <small>{player.subtitle}</small>}
                        </span>
                        {selected && (
                          <span className="onb-check" aria-hidden="true">
                            <Check size={11} strokeWidth={2.8} />
                          </span>
                        )}
                      </button>
                    );
                  })}
                  {!visiblePlayers.length && (
                    <p className="onb-empty">
                      {searchingPlayers || !suggestionsReady.players
                        ? t("players.loadingPlayers")
                        : t("onboarding.noPlayersFound")}
                    </p>
                  )}
                </div>
              </>
            )}
          </div>
        )}

        {error && (
          <p className="onb-error" role="alert">
            <CircleAlert size={15} strokeWidth={1.8} aria-hidden="true" />
            <span>{error}</span>
          </p>
        )}

        <footer className="onb-foot">
          <div>
            {step > 0 && (
              <button
                type="button"
                className="onb-back"
                disabled={busy}
                onClick={() => setStep((current) => Math.max(0, current - 1))}
              >
                {t("onboarding.back")}
              </button>
            )}
          </div>
          <button
            type="button"
            className="onb-cta"
            disabled={busy}
            data-busy={busy || undefined}
            onClick={() => (step < STEPS - 1 ? setStep((current) => current + 1) : handleFinish())}
          >
            <span>{ctaLabel}</span>
            <ArrowRight size={16} strokeWidth={1.9} aria-hidden="true" />
          </button>
        </footer>
      </div>
    </div>
  );
}
