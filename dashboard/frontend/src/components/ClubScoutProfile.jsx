"use client";
import "../team-pages.css";
/* Club profile: identity rail and tabs, statistics ranked in a referential
 * the user chooses, comparison and similar clubs across every competition. */
import React, { useCallback, useEffect, useMemo, useState } from "react";
import BackLink from "./BackLink.jsx";
import SeasonSelect from "./SeasonSelect.jsx";
import { CompetitionPicker } from "./CompetitionPicker.jsx";
import Link from "next/link";
import Icon from "./Icon.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { Media, Segments, Skeleton } from "./UI.jsx";
import { ResearchTabs } from "./ResearchUI.jsx";
import { chartTokens, RadarChart } from "./PlayerScoutCharts.jsx";
import { countryLabel } from "../services/competition-selector.js";
import { primeTeamAbsences } from "../services/team-absences.js";
import {
  METRICS,
  PERFORMANCE_KEYS,
  PHASES,
  clubEarly,
  europeReferential,
  rebase,
  useClubDossier,
  useClubSearch,
  useClubStart,
  useEuropePool,
  useReferential,
  useSeasonCompetitions,
  useSeasonLeagues,
} from "../services/club-scout.js";
import { compareGaps } from "../services/club-supported.js";
import {
  neighbourBrief,
  useClubNeighbours,
} from "../services/club-neighbours.js";
import {
  Card,
  ClubEmptySeason,
  ClubLoading,
  Crest,
  loadingLabel,
  Info,
  MatchRows,
  MenuItem,
  SearchMenu,
  clubStyles as c,
  ordinal,
} from "./ClubScoutUI.jsx";
import { RankingDialog, RankingProvider } from "./RankingDialog.jsx";
import ClubSkeleton from "./ClubSkeleton.jsx";
import SettingsPicker from "./SettingsPicker.jsx";
import { competitionCountryLabel } from "../services/competition-selector.js";
import { competitionSearchText, normalizeCompetitionQuery } from "../services/cup-catalog.js";
import {
  ClubHero,
  ClubHeroWho,
  Matches,
  Overview,
  Squad,
  Statistics,
  Style,
} from "./ClubScoutTabs.jsx";
import {
  Finishing,
  SetPieces,
  Standings,
  Synthesis,
  WithBall,
  WithoutBall,
} from "./ClubScoutAdvanced.jsx";
import sA from "./ClubScoutTabs.module.css";
import s from "./ClubScoutProfile.module.css";
import { Term } from "./Hint.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import {
  localizeCompetitionCountry,
  localizeCountry,
} from "../i18n/countries.js";
import {
  formatClubMetric,
  localizeClubMetricInfo,
  localizeClubMetricLabel,
  localizeClubMetricShortLabel,
  localizeClubPhase,
  localizeReferentialLabel,
} from "../i18n/details-client.js";

const TAB_KEYS = [
  ["overview", "club.tab.overview"],
  ["stats", "club.tab.stats"],
  ["advanced", "club.tab.advanced"],
  ["style", "club.tab.style"],
  ["matches", "club.tab.matches"],
  ["squad", "club.tab.squad"],
  ["compare", "club.tab.compare"],
  ["similar", "club.tab.similar"],
];

/** Tab mirrored in `?clubView=` without a navigation, as before. */
function useClubTab() {
  const [tab, setTab] = useState("overview");
  useEffect(() => {
    const requested = new URL(window.location.href).searchParams.get(
      "clubView",
    );
    if (TAB_KEYS.some(([key]) => key === requested)) setTab(requested);
  }, []);
  const change = useCallback((next) => {
    setTab(next);
    const url = new URL(window.location.href);
    if (next === "overview") url.searchParams.delete("clubView");
    else url.searchParams.set("clubView", next);
    window.history.replaceState(null, "", url.pathname + url.search);
  }, []);
  return [tab, change];
}

export default function ClubScoutProfile({ clubId, backHref, club }) {
  const { td } = useI18n();
  useClubStart(/^t_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(clubId || "") ? clubId : null);
  const state = useClubDossier(clubId);
  // The squad tab's absents are read beside the dossier: its card is there when the tab opens.
  useEffect(() => primeTeamAbsences(clubId), [clubId]);
  // Render dossier immediately on state.status === "ready"; Profile's useComparison
  // hydrates Europe-pool percentiles and badges progressively without blocking paint.
  const read = state.status === "ready" ? state.dossier : null;
  // A season without any match of the club names nobody: the page's club does.
  const dossier =
    read && !read.allRows.length && club?.name
      ? { ...read, name: club.name, imageUrl: read.imageUrl || club.imageUrl }
      : read;
  // No rail while reading, after an error or for an empty season: the link stays above.
  const backAbove =
    backHref && (state.status === "error" || dossier?.coverage.empty);
  return (
    <div className={`${chartTokens} ${c.shell}`}>
      {backAbove && (
        <BackLink
          className="inline-link competition-back"
          href={backHref}
          label={td("club.backAllClubs")}
        />
      )}
      {!dossier && state.status !== "error" ? (
        <ClubEarly clubId={clubId} state={state} backHref={backHref} />
      ) : !dossier ? (
        <ClubLoading state={state}>
          {club?.name && <strong>{club.name}</strong>}
          <ClubSeasonSelect />
        </ClubLoading>
      ) : dossier.coverage.empty ? (
        <ClubEmptySeason dossier={dossier} played={dossier.coverage.played}>
          <ClubSeasonSelect season={dossier.season} />
        </ClubEmptySeason>
      ) : (
        <Profile key={dossier.id} dossier={dossier} backHref={backHref} />
      )}
    </div>
  );
}

/**
 * While the dossier is read (the club's shots and appearances, its league's matches): the
 * identity column's head and the last matches from the page's read of the club, already in
 * memory, the rest in grey. The page is revealed then; nothing ranked is shown before the
 * league's cohort. Without that read (another club's, or none), the whole skeleton.
 */
function ClubEarly({ clubId, state, backHref }) {
  const f = useFootballData();
  const { td } = useI18n();
  const club = useMemo(
    () => clubEarly(f.data, clubId, f.season),
    [f.data, clubId, f.season],
  );
  const label = loadingLabel(state, td);
  if (!club) return <ClubLoading state={state} />;
  return (
    <ClubSkeleton
      live
      label={label}
      head={<ClubHeroWho club={club} />}
      after={
        <Card
          title={td("club.lastMatches.title")}
          term="Derniers matchs"
          text={td("club.lastMatches.text")}
        >
          <MatchRows rows={club.allRows} limit={6} />
        </Card>
      }
    />
  );
}

/** The club's season, chosen where the club is shown: the page reads the club in it. */
function ClubSeasonSelect({ season, bare = false }) {
  const f = useFootballData();
  const seasons = (f?.manifest?.seasons || []).map((item) => item.id);
  if (!seasons.length || !f.changeSeason) return null;
  return (
    <SeasonSelect
      value={season || f.season}
      seasons={seasons}
      onChange={f.changeSeason}
      className={bare ? "" : sA.season}
      bare={bare}
    />
  );
}

const countryOf = (code, lang) =>
  (code && (localizeCountry(code, lang) || countryLabel(code))) || "";

/** Identity shown in a search menu before the club's dossier is read. */
const brief = (club, league, lang = "fr") => ({
  id: club.id,
  name: club.name,
  imageUrl: club.imageUrl,
  meta: [
    club.country && countryOf(club.country, lang),
    league?.name || club.league,
  ]
    .filter(Boolean)
    .join(" · "),
});

function Profile({ dossier, backHref }) {
  const { td, lang } = useI18n();
  const [tab, setTab] = useClubTab();
  const tabs = useMemo(() => TAB_KEYS.map(([key, msgKey]) => [key, td(msgKey)]), [td]);
  const cmp = useComparison(dossier);
  const view = cmp.view;
  const referentialTab = REFERENTIAL_TABS.has(tab);
  // Ranking dialog behind any indicator of the referential tabs.
  const [ranking, setRanking] = useState(null);
  // The comparison opens on the closest club of the league, as the API ranks it (the same
  // numbers as « Clubs similaires » narrowed to the league) until the visitor picks one.
  const [chosen, setRival] = useState(null);
  const leagueNeighbours = useLeagueNeighbours(dossier, tab === "compare");
  const countryFn = useCallback((code) => countryOf(code, lang), [lang]);
  const rival =
    chosen ??
    (leagueNeighbours[0]
      ? neighbourBrief(leagueNeighbours[0], countryFn)
      : null);
  const compare = (club) => {
    setRival(club);
    setTab("compare");
  };
  return (
    <RankingProvider value={setRanking}>
      <div className="team-layout">
        <ClubHero
          dossier={dossier}
          segments={
            <>
              <ClubSeasonSelect season={dossier.season} bare />
              {referentialTab && <ComparisonPicker dossier={dossier} cmp={cmp} />}
            </>
          }
        />
        <ResearchTabs
          animated
          secondaryNav
          label={td("club.tabsAria")}
          items={tabs}
          value={tab}
          onChange={setTab}
          panelId="club-profile-panel"
        />
        <div
          id="club-profile-panel"
          role="tabpanel"
          aria-label={tabs.find(([key]) => key === tab)?.[1]}
          className={s.panel}
        >
          {tab === "overview" && (
            <Overview dossier={view} base={dossier} onTab={setTab} />
          )}
          {tab === "stats" && <Statistics dossier={view} />}
          {tab === "advanced" && <AdvancedStats dossier={view} />}
          {tab === "style" && <Style dossier={view} />}
          {tab === "matches" && <Matches dossier={dossier} />}
          {tab === "squad" && <Squad dossier={dossier} />}
          {tab === "compare" && (
            <Comparison dossier={dossier} rival={rival} onRival={setRival} />
          )}
          {tab === "similar" && (
            <Similar dossier={dossier} onCompare={compare} />
          )}
        </div>
      </div>
      {ranking && (
        <ClubRankingDialog
          dossier={ranking.base ? dossier : view}
          target={ranking}
          onClose={() => setRanking(null)}
        />
      )}
    </RankingProvider>
  );
}

/* --------------------------------------------------------- referential */

const REFERENTIAL_TABS = new Set(["overview", "stats", "advanced", "style"]);

/**
 * Which clubs every centile, rank and median is computed against: Europe
 * (every club of the Top 7 leagues, or only those of a comparable level),
 * the club's league, or any competition the user picks.
 */
function useComparison(dossier) {
  const [scope, setScope] = useState("europe");
  const [level, setLevel] = useState(true);
  const [competition, setCompetition] = useState(null);
  const pool = useEuropePool(scope === "europe");
  const refState = useReferential(
    scope === "competition" ? competition?.leagues || null : null,
  );
  const view = useMemo(() => {
    if (scope === "europe" && pool.status === "ready")
      return europeReferential(dossier, pool.value, { level });
    if (scope === "competition" && competition && refState.status === "ready")
      return rebase(dossier, refState.value, competition.name);
    return dossier;
  }, [dossier, scope, level, competition, pool, refState]);
  const state =
    scope === "europe"
      ? pool
      : scope === "competition"
        ? refState
        : { status: "ready" };
  return {
    scope,
    level,
    competition,
    view,
    state,
    setScope,
    setLevel,
    pick(item) {
      if (item.own) setScope("league");
      else {
        setCompetition(item);
        setScope("competition");
      }
    },
  };
}

/**
 * « Comparer à » in the head's bar (FAILURE_MODES § 86; the row of boxes above the tabs before): the home's panel,
 * with Europe at a comparable level, Europe whole and the club's league in its track, then every competition as a
 * tile (a search across them). A choice applies at once. While the referential is read the segment says so, in its
 * place: nothing is inserted above the tabs.
 */
function ComparisonPicker({ dossier, cmp }) {
  const { td } = useI18n();
  const competitions = useSeasonCompetitions();
  const { scope, level, state } = cmp;
  const single = (c) => ({ ...c, leagues: [c] });
  const own = { ...dossier.league, own: true, leagues: null };
  const played = dossier.competitions
    .filter((c) => c.id !== dossier.league?.id)
    .map((c) => single(competitions.find((x) => x.id === c.id) || c));
  // The competitions the club plays first, then every other one.
  const options = [...new Map([...played, ...competitions]
    .filter((item) => item.id && item.id !== dossier.league?.id)
    .map((item) => [item.id, item])).values()];
  const leagueName = dossier.league?.name || td("club.ref.leagueFallback");
  const text =
    state.status === "error"
      ? td("club.ref.unavailable")
      : state.status !== "ready"
        ? scope === "europe"
          ? td("club.ref.loadingEurope")
          : td("club.ref.loadingClubs", {
              done: state.progress?.done ?? 0,
              total: state.progress?.total || "…",
            })
        : scope === "europe"
          ? `${td("club.ref.europe")} · ${level ? td("club.ref.comparableLevel") : td("club.ref.allClubs")}`
          : scope === "league"
            ? leagueName
            : cmp.competition?.name || td("club.ref.otherComp");
  return (
    <SettingsPicker
      pane="competitions"
      icon="filters"
      label={td("club.ref.compareTo")}
      text={text}
      display={
        scope === "europe" && state.status === "ready" ? (
          <>
            {td("club.ref.europe")}
            <span className="team-wide">
              {" "}· {level ? td("club.ref.comparableLevel") : td("club.ref.allClubs")}
            </span>
          </>
        ) : (
          text
        )
      }
      value={scope === "competition" ? cmp.competition?.id : scope}
      bare
    >
      {(close) => (
        <ComparisonPane
          leagueName={leagueName}
          options={options}
          scope={scope}
          level={level}
          current={scope === "competition" ? cmp.competition?.id : null}
          onEurope={(comparable) => {
            cmp.setScope("europe");
            cmp.setLevel(comparable);
            close();
          }}
          onLeague={() => {
            cmp.pick(own);
            close();
          }}
          onPick={(item) => {
            cmp.pick(single(item));
            close();
          }}
          error={state.status === "error" ? state.error : null}
        />
      )}
    </SettingsPicker>
  );
}

function ComparisonPane({ leagueName, options, scope, level, current, onEurope, onLeague, onPick, error }) {
  const { td, lang } = useI18n();
  const [query, setQuery] = useState("");
  const search = normalizeCompetitionQuery(query).trim();
  const shown = useMemo(
    () =>
      search
        ? options.filter((competition) => {
            const countryText = `${competitionCountryLabel(competition)} ${localizeCompetitionCountry(competition, lang)}`;
            return competitionSearchText(competition, countryText).includes(search);
          })
        : options,
    [options, search, lang],
  );
  return (
    <div className="competition-switcher">
      <div className="home-settings-tools">
        <div className="home-settings-presets" role="group" aria-label={td("club.ref.comparedClubsAria")}>
          <button type="button" aria-pressed={scope === "europe" && level} onClick={() => onEurope(true)}>
            {td("club.ref.europe")} · {td("club.ref.comparableLevel")}
          </button>
          <button type="button" aria-pressed={scope === "europe" && !level} onClick={() => onEurope(false)}>
            {td("club.ref.europe")} · {td("club.ref.allClubs")}
          </button>
          <button type="button" aria-pressed={scope === "league"} onClick={onLeague}>
            {leagueName}
          </button>
        </div>
        <label className="home-settings-search">
          <Icon name="search" />
          <input
            type="search"
            aria-label={td("club.ref.searchAria")}
            placeholder={td("club.ref.searchPlaceholder")}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </label>
      </div>
      {error && <p className="home-settings-empty" role="status">{error}</p>}
      <div className="home-settings-tiles" role="group" aria-label={td("club.ref.competitionsAria")}>
        {shown.map((competition) => (
          <button
            key={competition.id}
            type="button"
            className="home-settings-tile"
            data-league={competition.id}
            aria-pressed={competition.id === current}
            onClick={() => onPick(competition)}
          >
            {competition.id === current && <Icon name="check" className="home-settings-check" />}
            <Media name={competition.name} url={competition.imageUrl} />
            <strong>{competition.name}</strong>
            <small>{competition.detail || localizeCompetitionCountry(competition, lang)}</small>
          </button>
        ))}
        {!shown.length && (
          <p className="home-settings-empty">{td("club.ref.emptySearch")}</p>
        )}
      </div>
    </div>
  );
}

/** Every club of the referential behind one indicator or phase index. */
function ClubRankingDialog({ dossier, target, onClose }) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const ref = dossier.referential;
  const mixed = Boolean(ref?.multi || ref?.inserted);
  const href = (club) => f.href("/clubs/", { id: club.id, clubView: "" });
  const meta = (club, extra) =>
    [mixed && club.league?.name, extra].filter(Boolean).join(" · ");
  const scope = td("club.dialog.scope", {
    count: dossier.clubs.length,
    league: localizeReferentialLabel(dossier.league?.name, td, t),
  });
  let title, note, rows;
  if (target.type === "metric") {
    const metric = METRICS[target.key];
    const dir = metric.better === -1 ? 1 : -1;
    title = localizeClubMetricLabel(target.key, td, metric.label);
    note =
      metric.better === -1
        ? td("club.dialog.lowerBetter")
        : metric.better === 0
          ? td("club.dialog.styleMetric")
          : td("club.dialog.bestToWorst");
    rows = [...dossier.clubs]
      .sort((a, b) => {
        const x = a.values[target.key],
          y = b.values[target.key];
        if (x == null) return 1;
        if (y == null) return -1;
        return dir * (x - y);
      })
      .map((club) => ({
        id: club.id,
        rank: club.ranks?.[target.key] ?? null,
        name: club.name,
        imageUrl: club.imageUrl,
        meta: meta(club),
        value: formatClubMetric(metric, club.values[target.key], locale, {
          total: metric.total,
        }),
        centile: metric.better === 0 ? null : club.centiles?.[target.key],
        href: href(club),
      }));
  } else {
    const phase = PHASES.find((p) => p.key === target.key);
    const phaseLabel = localizeClubPhase(phase.key, td, phase.label);
    title = td("club.dialog.phaseTitle", { phase: phaseLabel.toLowerCase() });
    note = td("club.dialog.phaseNote", {
      metrics: phase.keys
        .map((k) => localizeClubMetricLabel(k, td, METRICS[k].label).toLowerCase())
        .join(", "),
    });
    const sorted = [...dossier.clubs].sort(
      (a, b) => (b.phases[target.key] ?? -1) - (a.phases[target.key] ?? -1),
    );
    rows = sorted.map((club) => {
      const v = club.phases[target.key];
      return {
        id: club.id,
        rank:
          v == null
            ? null
            : 1 + sorted.filter((c) => (c.phases[target.key] ?? -1) > v).length,
        name: club.name,
        imageUrl: club.imageUrl,
        meta: meta(club),
        value: v == null ? "—" : `${v} / 100`,
        centile: v,
        href: href(club),
      };
    });
  }
  return (
    <RankingDialog
      title={title}
      subtitle={scope}
      note={note}
      rows={rows}
      selfId={dossier.id}
      onClose={onClose}
    />
  );
}

/* ------------------------------------------------------ stats avancées */

const ADVANCED_VIEW_KEYS = [
  ["carte", "club.adv.tab.carte", "club.adv.text.carte"],
  ["ballon", "club.adv.tab.ballon", "club.adv.text.ballon"],
  ["sans-ballon", "club.adv.tab.sansBallon", "club.adv.text.sansBallon"],
  ["cpa", "club.adv.tab.cpa", "club.adv.text.cpa"],
  ["finition", "club.adv.tab.finition", "club.adv.text.finition"],
  ["attendu", "club.adv.tab.attendu", "club.adv.text.attendu"],
];

function AdvancedStats({ dossier }) {
  const { t, td } = useI18n();
  const [view, setView] = useState("carte");
  const currentMeta = ADVANCED_VIEW_KEYS.find(([key]) => key === view);
  return (
    <section className={s.advanced} aria-label={td("club.adv.aria")}>
      <div className={s.advancedHead}>
        <h2>
          {td("club.tab.advanced")}
          <span className={s.badgeNew}>{td("club.adv.badgeNew")}</span>
        </h2>
        <p>
          {td("club.adv.lead", {
            count: dossier.clubs.length,
            league: localizeReferentialLabel(dossier.league?.name, td, t),
          })}
        </p>
      </div>
      <div className={s.advancedBody}>
        <div className={s.subnav}>
          <Segments
            label={td("club.adv.viewAria")}
            value={view}
            onChange={setView}
            items={ADVANCED_VIEW_KEYS.map(([key, labelKey]) => [key, td(labelKey)])}
          />
          <p>{currentMeta ? td(currentMeta[2]) : ""}</p>
        </div>
        {view === "carte" && <Synthesis dossier={dossier} bare />}
        {view === "ballon" && <WithBall dossier={dossier} bare />}
        {view === "sans-ballon" && <WithoutBall dossier={dossier} bare />}
        {view === "cpa" && <SetPieces dossier={dossier} bare />}
        {view === "finition" && <Finishing dossier={dossier} bare />}
        {view === "attendu" && <Standings dossier={dossier} bare />}
      </div>
    </section>
  );
}

/* ---------------------------------------------------------- comparison */

const COMPARE_KEYS = [
  "ppm",
  "xpts",
  "xg",
  "xga",
  "bigChances",
  "bigChancesAgainst",
  "xgPerShot",
  "possession",
  "fieldTilt",
  "ppda",
  "passAccuracy",
  "duels",
  "xgSet",
  "xgSetAgainst",
  "finishing",
  "keeper",
];

/** Club picker over every competition: league neighbours first, then search. */
/** The club's closest neighbours in its own league, from the API; none while they load. */
function useLeagueNeighbours(dossier, enabled = true) {
  const state = useClubNeighbours(
    dossier.season,
    dossier.id,
    dossier.league?.id || null,
    enabled,
  );
  return state.value || [];
}

function ClubMenu({ dossier, value, onSelect, label }) {
  const { td, lang } = useI18n();
  const search = useClubSearch();
  const neighbours = useLeagueNeighbours(dossier);
  const countryFn = useCallback((code) => countryOf(code, lang), [lang]);
  const suggestions = useMemo(
    () =>
      neighbours.slice(0, 6).map((club) => neighbourBrief(club, countryFn)),
    [neighbours, countryFn],
  );
  return (
    <SearchMenu
      label={label || td("club.compare.label")}
      placeholder={td("club.compare.placeholder")}
      suggestionsLabel={td("club.compare.suggestions", {
        league: dossier.league?.name || td("club.compare.leagueWord"),
      })}
      suggestions={suggestions}
      search={async (query, signal) =>
        (await search(query, signal))
          .filter((club) => club.id !== dossier.id)
          .map((club) => brief(club, null, lang))
      }
      button={
        value ? (
          <MenuItem item={value} meta={value.meta} />
        ) : (
          <span className={c.muted}>{td("club.compare.chooseClub")}</span>
        )
      }
      renderItem={(item) => <MenuItem item={item} meta={item.meta} />}
      onSelect={onSelect}
    />
  );
}

/** The three axes where each club leads the other by the most centiles (measured on both sides). */
function Gaps({ self, other }) {
  const { td } = useI18n();
  const diffs = compareGaps(self, other, PERFORMANCE_KEYS);
  const side = (club, sign) =>
    diffs
      .filter((d) => d.diff * sign > 0)
      .sort((a, b) => (b.diff - a.diff) * sign)
      .slice(0, 3);
  return (
    <div className={s.gaps}>
      {[
        [self, side(self, 1), 1],
        [other, side(other, -1), -1],
      ].map(([club, list, sign]) => (
        <div key={club.id} data-side={sign > 0 ? "self" : "rival"}>
          <h4>{td("club.compare.ahead", { name: club.name })}</h4>
          {list.length ? (
            <ul>
              {list.map(({ key, diff }) => (
                <li key={key}>
                  <span>{localizeClubMetricShortLabel(key, td, METRICS[key].label)}</span>
                  <b>+{Math.abs(diff)}</b>
                </li>
              ))}
            </ul>
          ) : (
            <p className={c.muted}>{td("club.compare.noAxis")}</p>
          )}
        </div>
      ))}
    </div>
  );
}

function Comparison({ dossier, rival, onRival }) {
  const { td, lang, locale } = useI18n();
  const state = useClubDossier(rival?.id || null);
  const other = state.status === "ready" ? state.dossier : null;
  const self = dossier.self;
  const sameLeague = other && other.league?.id === dossier.league?.id;
  const meetings = other
    ? dossier.allRows.filter((row) => row.opponent.id === other.id)
    : [];
  return (
    <div className={c.stack}>
      <div className={s.toolbar}>
        <ClubMenu dossier={dossier} value={rival} onSelect={onRival} />
      </div>
      {!rival ? (
        <p className={c.muted}>{td("club.compare.pickPrompt")}</p>
      ) : !other ? (
        <ClubLoading state={state} compact />
      ) : (
        <>
          <div className={sA.versus}>
            {[
              [dossier, self],
              [other, other.self],
            ].map(([club, row], i) => (
              <div key={club.id} data-side={i ? "rival" : "self"}>
                <Crest club={club} />
                <span>
                  <strong>{club.name}</strong>
                  <small>
                    {td("club.compare.versusMeta", {
                      rank: ordinal(row.position, lang),
                      league: club.league?.name || "",
                      pts: row.record.points,
                      w: row.record.w,
                      d: row.record.d,
                      l: row.record.l,
                      index: row.vegaIndex ?? "—",
                    })}
                  </small>
                </span>
              </div>
            ))}
          </div>
          {!sameLeague && (
            <p className={s.notice}>
              {td("club.compare.diffLeagueNotice", {
                leagueA: dossier.league?.name || "",
                clubA: dossier.name,
                leagueB: other.league?.name || "",
                clubB: other.name,
              })}
            </p>
          )}
          <div className={c.grid2}>
            <Card
              className={c.grow}
              title={td("club.compare.overlayTitle")}
              term="Profils superposés"
              text={td("club.compare.overlayText")}
            >
              <div className={s.radarBox}>
                {(() => {
                  const sharedKeys = PERFORMANCE_KEYS.filter(
                    (key) =>
                      Number.isFinite(self.centiles[key]) &&
                      Number.isFinite(other.self.centiles[key]),
                  );
                  const radarKeys =
                    sharedKeys.length >= 3 ? sharedKeys : PERFORMANCE_KEYS;
                  return (
                    <RadarChart
                      size={440}
                      axes={radarKeys.map((key) => ({
                        key,
                        label: localizeClubMetricShortLabel(
                          key,
                          td,
                          METRICS[key].label,
                        ),
                      }))}
                      series={[self, other.self].map((club, i) => ({
                        name: club.name,
                        color: i ? "var(--mq-series-2)" : "var(--mq-series-1)",
                        values: Object.fromEntries(
                          radarKeys.map((key) => [
                            key,
                            Number.isFinite(club.centiles[key])
                              ? club.centiles[key]
                              : null,
                          ]),
                        ),
                      }))}
                    />
                  );
                })()}
              </div>
              <Gaps self={self} other={other.self} />
            </Card>
            <Card
              title={td("club.compare.sideBySideTitle")}
              term="Côte à côte"
              text={td("club.compare.sideBySideText")}
            >
              <div className={c.tableScroll}>
                <table className={c.table}>
                  <thead>
                    <tr>
                      <th scope="col">
                        <Term label="Indicateur">{td("club.col.indicator")}</Term>
                      </th>
                      <th scope="col">{dossier.name}</th>
                      <th scope="col">{other.name}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {COMPARE_KEYS.map((key) => {
                      const a = self.values[key],
                        b = other.self.values[key],
                        better = METRICS[key].better;
                      const best =
                        better && a != null && b != null && a !== b
                          ? a > b === better > 0
                            ? 0
                            : 1
                          : null;
                      return (
                        <tr key={key}>
                          <th scope="row">
                            {localizeClubMetricLabel(key, td, METRICS[key].label)}
                            <Info
                              text={localizeClubMetricInfo(key, td, METRICS[key].info)}
                              label={METRICS[key].label}
                            />
                          </th>
                          {[self, other.self].map((club, i) => (
                            <td
                              key={club.id}
                              className={best === i ? s.best : undefined}
                            >
                              {formatClubMetric(METRICS[key], club.values[key], locale)}
                              <small className={s.centile}>
                                P{club.centiles[key] ?? "—"}
                              </small>
                            </td>
                          ))}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </Card>
          </div>
          <Card
            title={td("club.compare.meetingsTitle")}
            term="Confrontations cette saison"
            text={td("club.matches.allComps")}
          >
            {meetings.length ? (
              <MatchRows rows={meetings} />
            ) : (
              <p className={c.muted}>{td("club.compare.noMeetings")}</p>
            )}
          </Card>
        </>
      )}
    </div>
  );
}

/* -------------------------------------------------------- similar clubs */

const ALL_LEAGUES = { id: "all", all: true };

const neighbourMeta = (club, lang) =>
  [
    club.position != null && ordinal(club.position, lang),
    club.league &&
      [club.league.name, countryOf(club.league.country, lang)]
        .filter(Boolean)
        .join(", "),
    club.record &&
      `${club.record.won}-${club.record.drawn}-${club.record.lost}`,
  ]
    .filter(Boolean)
    .join(" · ");

function Similar({ dossier, onCompare }) {
  const f = useFootballData();
  const { td, lang } = useI18n();
  const leagues = useSeasonLeagues();
  const [league, setLeague] = useState(ALL_LEAGUES);
  const countryFn = useCallback((code) => countryOf(code, lang), [lang]);
  const state = useClubNeighbours(
    dossier.season,
    dossier.id,
    league.all ? null : league.id,
  );
  const list = state.value || [];
  const allLeaguesLabel = td("club.similar.allLeagues");
  return (
    <div className={c.stack}>
      <div className={s.toolbar}>
        <CompetitionPicker
          label={td("club.similar.leagueLabel")}
          value={league.id}
          summary={league.all ? allLeaguesLabel : league.name}
          competitions={leagues}
          allLabel={allLeaguesLabel}
          onChange={(id) => setLeague(leagues.find((item) => item.id === id) || ALL_LEAGUES)}
        />
        <Info
          label={td("club.similar.infoLabel")}
          text={td("club.similar.infoText")}
        />
      </div>
      {state.error && !state.value ? (
        <ClubLoading state={{ status: "error", error: state.error }} compact />
      ) : state.value === undefined ? (
        <Skeleton
          label={td("club.similar.loading")}
          kind="table"
          lines={4}
        />
      ) : !list.length ? (
        <p className={c.muted}>
          {league.all
            ? td("club.similar.notEnoughStyle")
            : td("club.similar.noneInLeague", { league: league.name })}
        </p>
      ) : (
        <div className={sA.similar}>
          {list.map((club) => (
            <article key={club.id} className={c.card}>
              <div className={sA.similarHead}>
                <Crest club={club} />
                <span>
                  <strong>{club.name}</strong>
                  <small>{neighbourMeta(club, lang)}</small>
                </span>
                <b>
                  {club.similarity}
                  <small>/100</small>
                </b>
              </div>
              <p className={c.note}>
                {td("club.similar.closest")}{" "}
                {club.closest
                  .filter((key) => METRICS[key])
                  .map((key) => localizeClubMetricShortLabel(key, td, METRICS[key].label))
                  .join(" · ")}
              </p>
              <div className={sA.similarActions}>
                <button
                  className="button button-secondary"
                  onClick={() => onCompare(neighbourBrief(club, countryFn))}
                >
                  {td("club.similar.compareBtn")}
                </button>
                <Link prefetch={false}
                  className="inline-link"
                  href={f.href("/clubs/", { id: club.id, clubView: "" })}
                >
                  {td("club.similar.openProfile")}
                </Link>
              </div>
            </article>
          ))}
        </div>
      )}
    </div>
  );
}
