import "../match-pills.css";
import "../competitions-pills.css";
import { nationalFlagCode } from "../services/national-flags.js";
import BackLink from "./BackLink.jsx";
import MatchNav from "./MatchNav.jsx";
import TopBarDetailActions from "./TopBarDetailActions.jsx";
import { editionArtworkUrl } from "../services/competition-artwork.js";
import React, {
  lazy,
  Suspense,
  useEffect,
  useMemo,
  useRef,
  useId,
  useState,
} from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useFootball } from "../hooks/FootballContext.jsx";
import { useLiveMatchState } from "../hooks/useLiveMatch.js";
import {
  isLiveWindow,
  isProvisionalFallbackWindow,
  liveConfigured,
  loadLiveConfig,
  peekLiveConfig,
  peekLiveMatch,
  readLive,
} from "../services/live-client.js";
import { loadRemoteMatch } from "../services/remote-match.js";
import {
  Card,
  Media,
  Grade,
  Segments,
  Empty,
  AsyncState,
  Skeleton,
} from "./UI.jsx";
import Icon from "./Icon.jsx";
import { normalizeShots } from "./MatchSections.jsx";
const MatchTable = lazy(() => import("./MatchTable.jsx"));
import MatchShotMap from "./MatchShotMap.jsx";
import { StatRow } from "./StatRows.jsx";
const MatchContext = lazy(() => import("./MatchContext.jsx"));
// Before the kick-off (FAILURE_MODES § 81): the scoreboard's strip and the « Avant-match » tab.
const MatchPreview = lazy(() => import("./MatchPreview.jsx"));
const PreviewStrip = lazy(() =>
  import("./MatchPreview.jsx").then((m) => ({ default: m.PreviewStrip })),
);
const MatchHighlights = lazy(() => import("./MatchHighlights.jsx"));
import MatchFlow from "./MatchFlow.jsx";
import { MatchAbsences } from "./Absences.jsx";
import { useMatchWinProbability } from "../services/forecasts.js";
import {
  countdown,
  place,
  tableRow,
  useCompetitionTable,
} from "../services/match-preview.js";
import MatchKpis from "./MatchKpis.jsx";
const MatchLineups = lazy(() => import("./MatchLineups.jsx"));
import MatchPlayersBoard, { MatchLeaders } from "./MatchPlayersBoard.jsx";
const MatchAnalyses = lazy(() => import("./MatchAnalyses.jsx"));
const MatchLive = lazy(() => import("./MatchLive.jsx"));
const MatchBroadcastStrip = lazy(() =>
  import("./MatchBroadcast.jsx").then((m) => ({ default: m.MatchBroadcastStrip })),
);
import { isBroadcastEligibleMatch } from "../services/broadcaster-helpers.js";
import {
  cleanLivePlayerName,
  effectiveLiveMinute,
  liveMatchViews,
  liveRunning,
  resolveProvisionalFallbackDoc,
  liveShootout,
  liveStatus,
} from "../services/match-live.js";
import {
  LINEUPS_WATCH,
  lineupsBeforeKickoff,
  teamStatsFlagged,
} from "../services/match-tabs.js";
import { periodShort } from "./PlayerMetrics.jsx";
import { number, isNumber } from "../services/format.js";
import { groupedStats, periodStats } from "../services/match-data.js";
import { json, updateResource, useResource } from "../services/resources.js";
import { matchGradeForDisplay } from "../services/grades.js";
import {
  gradeTitle,
  leadingPlayers,
  playerOf,
  useMatchGrades,
} from "../services/match-grades.js";
import {
  matchReadSource,
  matchResourceKey,
} from "../services/match-resources.js";
import { seasonLabel } from "../model.js";
import { parisDay, validDay } from "../services/fixtures.js";
import { pagedMatchList } from "../services/season-version.js";
import { BookmarkButton } from "./ResearchUI.jsx";
import MatchAlertButton from "./MatchAlertButton.jsx";
import useCrestColours from "../hooks/useCrestColours.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatOrdinal, pluralKey } from "../i18n/engine.js";
import {
  formatClock,
  formatShortDate,
  localizeCountdown,
  localizeLiveLabel,
  localizeLiveStatus,
  localizeMatchGroupTitle,
  localizeMatchStatLabel,
  localizePeriodLabel,
} from "../i18n/details-client.js";
// The match in five tabs (issue #221, FAILURE_MODES § 62): « Vue d’ensemble », « Tirs & xG » and
// the momentum of « Analyses » make the Résumé, « Joueurs » joins « Compositions », « Classement »
// joins « Avant-match ».
const views = [
  ["overview", "match.tab.summary", "activity"],
  ["lineups", "match.tab.lineups", "pitch"],
  ["stats", "match.tab.stats", "filters"],
  ["analyses", "match.tab.analysis", "target"],
  // The competition's table and its projection, a tab of their own again (FAILURE_MODES § 63).
  ["standings", "match.tab.standings", "trophy"],
  ["context", "match.tab.preview", "calendar"],
];
/** The former tabs' addresses open the tab that holds them now. */
const FORMER_VIEWS = { shots: "overview", players: "lineups" };
function MatchStatistics({ match }) {
  const f = useFootball(),
    { t, td } = useI18n(),
    [period, setPeriod] = useState("All"),
    resource = useResource(
      matchResourceKey(
        f.manifest || f.client,
        "statistics",
        match,
        matchReadSource(f.manifest, f.configured),
      ),
      async ({ signal }) => {
        const entry =
          (await f.client.ensureEndpoint(
            match,
            "stats",
            Boolean(f.client.payloads.get(`${match.id}:stats`)?.error),
            { signal },
          )) || f.client.payloads.get(`${match.id}:stats`);
        if (entry.error) throw new Error(entry.error);
        return entry.data;
      },
      f.statusKnown,
    );
  const display = (payload) => {
    const periods = (payload?.periods || []).filter((p) => p.groups?.length),
      selected = periods.find((p) => p.period === period) || periods[0],
      groups = groupedStats(selected ? periodStats(selected) : match),
      possession = groups.find((g) => g.title === "Possession")?.rows[0],
      sections = groups.filter((g) => g.title !== "Possession");
    if (!sections.length && !possession)
      return (
        <Card title={td("match.teamStatsTitle")}>
          <Empty>{td("match.teamStatsEmpty")}</Empty>
        </Card>
      );
    return (
      <section className="stats-board" aria-label={td("match.teamStatsAria")}>
        <header className="stats-board-head">
          {[match.home, match.away].map((team, i) => (
            <span key={team.id} className={`stats-team ${i ? "away" : "home"}`}>
              <Media name={team.name} url={team.imageUrl} />
              <strong>{team.name}</strong>
            </span>
          ))}
          {periods.length > 1 && (
            <Segments
              label={td("match.statsPeriodAria")}
              value={selected.period}
              onChange={setPeriod}
              items={periods.map((p) => [
                p.period,
                localizePeriodLabel(p.period, t, td) || periodShort(p.period),
              ])}
            />
          )}
        </header>
        {possession && (
          <dl className="stat-rows stats-possession">
            <StatRow match={match} stat={possession} />
          </dl>
        )}
        <div className="stats-sections">
          {sections.map((group) => (
            <section className="stats-section" key={group.title}>
              <h3>{localizeMatchGroupTitle(group.title, t, td)}</h3>
              <dl className="stat-rows">
                {group.rows.map((s, i) => (
                  <StatRow key={`${s.key}:${i}`} match={match} stat={s} />
                ))}
              </dl>
            </section>
          ))}
        </div>
      </section>
    );
  };
  if (resource.error && match.stats?.length)
    return (
      <>
        <p className="notice" role="status">
          {td("match.detailedPeriodsUnavailable")}{" "}
          <button className="inline-link" onClick={resource.retry}>
            {t("errors.retry")}
          </button>
        </p>
        {display(null)}
      </>
    );
  return <AsyncState resource={resource}>{display}</AsyncState>;
}
// While the feed runs the match, its view comes first and opens the page.
const liveView = ["live", "match.tab.live", "activity"];
// Before kick-off, only what exists before a match: its context first, then the (probable) line-ups and the table.
const upcomingViews = ["context", "lineups", "standings"].map((key) =>
  views.find(([k]) => k === key),
);
function MatchViewTabs({ view, onChange, panelId, views }) {
  const { td } = useI18n();
  const refs = useRef([]);
  const stripRef = useRef(null);
  const [overflowRight, setOverflowRight] = useState(false);
  useEffect(() => {
    const strip = stripRef.current;
    if (!strip) return;
    const syncOverflow = () => {
      setOverflowRight(
        strip.scrollWidth - strip.clientWidth - strip.scrollLeft > 4,
      );
    };
    const active = refs.current[views.findIndex(([key]) => key === view)];
    const reveal = () => {
      if (active) {
        const bounds = strip.getBoundingClientRect();
        const button = active.getBoundingClientRect();
        const left = bounds.left + strip.clientLeft;
        const right = left + strip.clientWidth;
        if (button.left < left) strip.scrollLeft -= left - button.left + 8;
        else if (button.right > right)
          strip.scrollLeft += button.right - right + 8;
      }
      syncOverflow();
    };
    reveal();
    const observer =
      typeof ResizeObserver === "undefined" ? null : new ResizeObserver(reveal);
    observer?.observe(strip);
    strip.addEventListener("scroll", syncOverflow, { passive: true });
    window.addEventListener("resize", reveal);
    return () => {
      observer?.disconnect();
      strip.removeEventListener("scroll", syncOverflow);
      window.removeEventListener("resize", reveal);
    };
  }, [view, views]);
  return (
    <div
      ref={stripRef}
      className="match-view-tabs"
      data-secondary-nav=""
      role="tablist"
      aria-label={td("match.tabsAria")}
      data-overflow-right={overflowRight || undefined}
    >
      {views.map(([key, labelKey, icon], i) => (
        <button
          role="tab"
          id={`${panelId}-${key}`}
          aria-controls={panelId}
          aria-selected={view === key}
          tabIndex={view === key ? 0 : -1}
          ref={(node) => {
            refs.current[i] = node;
          }}
          key={key}
          onClick={() => onChange(key)}
          onKeyDown={(e) => {
            let next;
            if (e.key === "ArrowRight") next = (i + 1) % views.length;
            if (e.key === "ArrowLeft")
              next = (i + views.length - 1) % views.length;
            if (e.key === "Home") next = 0;
            if (e.key === "End") next = views.length - 1;
            if (next !== undefined) {
              e.preventDefault();
              onChange(views[next][0]);
              refs.current[next]?.focus();
            }
          }}
        >
          <Icon name={icon} />
          {td(labelKey)}
        </button>
      ))}
    </div>
  );
}
function MatchPlayer({ row, rank, grade }) {
  const f = useFootball();
  const { t, td, lang } = useI18n();
  const displayGrade = matchGradeForDisplay(grade, row.grade);
  // A best grade opens his performance of the match; its dialog leads to his page.
  const props = {
    type: "button",
    onClick: () => f.setPlayer(row.id),
    "aria-busy":
      (f.player === row.id && f.deferredPerformance?.loading) || undefined,
  };
  return (
    <button className="match-player-row" {...props}>
      {rank && (
        <span className="leader-rank">{String(rank).padStart(2, "0")}</span>
      )}
      <Media name={row.name} url={row.imageUrl} className="player-avatar" />
      <span className="player-copy">
        <strong className="player-name">{row.name}</strong>
        <span className="player-meta">
          {f.player === row.id && f.deferredPerformance?.loading ? (
            <Skeleton kind="inline" label={td("match.loadingPerformance")} />
          ) : (
            row.team
          )}
          {isNumber(row.goals) && row.goals > 0
            ? ` · ${t(pluralKey("common.goal", row.goals), { count: number(row.goals) })}`
            : ""}
          {isNumber(row.assists) && row.assists > 0
            ? ` · ${number(row.assists)} ${t("report.assistsShort")}`
            : ""}
        </span>
      </span>
      <span className="match-player-minutes">{number(row.minutes)}′</span>
      {displayGrade != null && (
        <Grade
          value={displayGrade}
          scale={10}
          title={
            grade
              ? grade.rank != null
                ? td("match.gradeRankTitle", {
                    rank: formatOrdinal(grade.rank, lang),
                  })
                : gradeTitle(grade)
              : undefined
          }
        />
      )}
    </button>
  );
}
/** A summary's match reads its shots, with their coordinates, from the shots family. */
function SummaryShots({ match }) {
  const f = useFootball();
  const resource = useResource(
    matchResourceKey(
      f.manifest || f.client,
      "shots-view",
      match,
      matchReadSource(f.manifest, f.configured),
    ),
    async ({ signal }) => {
      const value =
        (await f.client.ensureEndpoint(
          match,
          "shots",
          Boolean(f.client.payloads.get(`${match.id}:shots`)?.error),
          { signal },
        )) || f.client.payloads.get(`${match.id}:shots`);
      if (value?.error) throw new Error(value.error);
      return { ...match, shots: normalizeShots(value.data) };
    },
    f.statusKnown,
  );
  return (
    <AsyncState resource={resource}>
      {(value) => <MatchShotMap match={value} />}
    </AsyncState>
  );
}
// Live: the feed's goals and cards and its team statistics, while PitchAPI has not
// sent them yet (doc "Fin de match": the timeline moves to core once its events are in).
const LIVE_EVENTS = {
  goal: "But",
  own_goal: "But contre son camp",
  penalty_goal: "But sur penalty",
  missed_penalty: "Penalty manqué",
  yellow_card: "Carton jaune",
  red_card: "Carton rouge",
};
const LIVE_STATS = [
  ["possessionPct", "Possession", (v) => `${number(v)} %`],
  ["totalShots", "Tirs", number],
  ["shotsOnTarget", "Tirs cadrés", number],
  ["corners", "Corners", number],
];
export function liveTimeline(live) {
  if (!live || live.families?.events === "core") return [];
  return (live.events || []).filter((e) => LIVE_EVENTS[e.type]);
}
export function liveTeamStats(live, match) {
  if (!live || live.families?.stats === "core") return null;
  const home = (live.stats || []).find((s) => s.teamId === match.home.id);
  const away = (live.stats || []).find((s) => s.teamId === match.away.id);
  if (!home || !away) return null;
  const rows = LIVE_STATS.filter(
    ([key]) => home[key] != null && away[key] != null,
  );
  return rows.length
    ? rows.map(([key, label, format]) => ({
        key,
        label,
        home: format(home[key]),
        away: format(away[key]),
      }))
    : null;
}
function LiveTimeline({ events, match }) {
  const { t, td } = useI18n();
  // The scoreboard keeps the goals that stand and the dismissals; the Direct view has the rest.
  const shown = events.filter(
    (e) => !e.cancelled && e.type !== "yellow_card" && e.period !== "penalties",
  );
  if (!shown.length) return null;
  return (
    <ol
      className="scoreboard-live-events"
      aria-label={td("match.liveEventsAria")}
    >
      {shown.map((e) => {
        const playerName = cleanLivePlayerName(e.playerName);
        return (
          <li
            key={e.seq}
            className={e.teamId === match.away.id ? "is-away" : "is-home"}
          >
            {e.type === "red_card" ? (
              <i className="live-red" aria-hidden="true" />
            ) : null}
            <strong>
              {playerName || localizeLiveLabel(LIVE_EVENTS[e.type], t, td)}
            </strong>
            <span>
              {e.minute != null
                ? `${e.minute}${e.minuteAdded ? `+${e.minuteAdded}` : ""}’`
                : ""}
              {e.type === "penalty_goal"
                ? playerName
                  ? ` ${td("match.penAbbr")}`
                  : ""
                : e.type === "own_goal"
                  ? playerName
                    ? ` ${td("match.ogAbbr")}`
                    : ""
                  : e.type === "missed_penalty"
                    ? playerName
                      ? ` ${td("match.missedPenAbbr")}`
                      : ""
                    : ""}
            </span>
            {e.type === "red_card" && (
              <span className="sr-only">{td("match.redCard")}</span>
            )}
          </li>
        );
      })}
    </ol>
  );
}

/** A team's page: its nation's for a national team (named like a country), else its club's. */
const teamHref = (f, match, team) =>
  nationalFlagCode(team.name, match.season)
    ? f.href("/nations/", { id: team.id })
    : f.href("/clubs/", { id: team.id });

const CORE_TERMINAL_STATUSES = new Set([
  "finished",
  "abandoned",
  "postponed",
  "canceled",
  "awarded",
]);

export default function MatchDetail({ match: initialMatch }) {
  const f = useFootball(),
    { t, td, lang, locale } = useI18n(),
    search = useSearchParams(),
    panelId = useId();
  const [refreshedState, setRefreshedState] = useState({
    id: "",
    match: null,
    familiesKey: "",
  });
  const initialReadyTerminal =
    CORE_TERMINAL_STATUSES.has(initialMatch.status) &&
    initialMatch.summaryState !== "pending";
  const match =
    !initialReadyTerminal &&
    refreshedState.id === initialMatch.id &&
    refreshedState.match
      ? refreshedState.match
      : initialMatch;
  const detailPending = match.summaryState === "pending";
  const lastTerminalLiveRef = useRef({ id: "", data: null });
  const sawLiveDetailsRef = useRef("");
  // Keep handoff armed while live reports finished with score in core but events/stats still settling in live
  // (avoids unsubscribing early when pre-match lineups alone make /summary return state: "ready").
  const prevTermLive =
    !initialReadyTerminal && lastTerminalLiveRef.current.id === match.id
      ? lastTerminalLiveRef.current.data
      : null;
  const liveDetailsPending = Boolean(
    prevTermLive &&
    prevTermLive.status === "finished" &&
    prevTermLive.families &&
    (prevTermLive.families.events === "live" ||
      prevTermLive.families.stats === "live"),
  );
  const askedView = search.get("view");
  const requestedView = FORMER_VIEWS[askedView] || askedView;
  const [now, setNow] = useState(() => Date.now());
  const beforeKickoff = lineupsBeforeKickoff(match, now);
  // Keep live window open while core /summary is pending OR live detail families (events/stats) are still settling
  // so useLiveMatchState stays subscribed until events/stats settle into core (GH #404 / Astra P1).
  const liveWindowMatch =
    detailPending || liveDetailsPending
      ? { ...match, status: "in_play" }
      : match;
  const liveWindow = isLiveWindow(liveWindowMatch, now);
  const provisionalFallbackWindow =
    !liveWindow && isProvisionalFallbackWindow(liveWindowMatch, now);
  // Live: the feed's minute and score until PitchAPI has the score, then core's (GH #399, LP-09: warm-seeded).
  const { data: liveStream, settling: liveSettling } = useLiveMatchState(
    match.id,
    liveWindow,
  );
  if (
    liveStream &&
    liveStream.match === match.id &&
    (liveStream.status === "finished" || liveStream.status === "abandoned")
  ) {
    lastTerminalLiveRef.current = { id: match.id, data: liveStream };
  }
  // GH #404: past the 4.5 h live window while core is still non-terminal (or detailPending), perform a
  // single-shot read of /live/matches/{id} (no WebSocket, no 30 s polling) so a provisional finished result
  // retained in DynamoDB (up to 72 h) stays visible AND still observes post-4.5h corrections or core handoff.
  const [fallbackState, setFallbackState] = useState({
    id: "",
    data: null,
    done: false,
  });
  const warmTerminal =
    provisionalFallbackWindow && lastTerminalLiveRef.current.id === match.id
      ? lastTerminalLiveRef.current.data
      : null;
  const fallbackSettling =
    provisionalFallbackWindow &&
    !warmTerminal &&
    !(fallbackState.id === match.id && fallbackState.done);
  useEffect(() => {
    if (!provisionalFallbackWindow) return undefined;
    const matchId = match.id;
    const cfg = peekLiveConfig();
    const warm = cfg ? peekLiveMatch(matchId, { origin: cfg.origin }) : null;
    const warmDoc =
      warm &&
      !warm._scoreOnlySeed &&
      (warm.status === "finished" || warm.status === "abandoned")
        ? warm
        : null;
    // Seed immediately from warm cache (zero flicker on navigation/4.5 h crossing), but still revalidate
    // once when score family is still "live" so corrections/handoffs are never suppressed (Astra P2 #8).
    if (warmDoc) {
      setFallbackState({ id: matchId, data: warmDoc, done: true });
      if (
        warmDoc.families?.score === "core" &&
        warmDoc.families?.events !== "live" &&
        warmDoc.families?.stats !== "live"
      ) {
        return undefined;
      }
    }
    const ac = new AbortController();
    let active = true;
    let retryTimer = null;
    const capTimer = setTimeout(() => {
      if (active) {
        setFallbackState((prev) =>
          prev.id === matchId && prev.done
            ? prev
            : { id: matchId, data: warmDoc, done: true },
        );
      }
    }, 1_800);
    const runRead = async (retriesLeft) => {
      try {
        const config = await loadLiveConfig();
        if (!active || ac.signal.aborted || !liveConfigured(config)) {
          if (active)
            setFallbackState((prev) => ({
              id: matchId,
              data: prev.id === matchId ? prev.data : warmDoc,
              done: true,
            }));
          return;
        }
        const doc = await readLive(matchId, { config, signal: ac.signal });
        if (!active || ac.signal.aborted) return;
        const retainedRef =
          lastTerminalLiveRef.current.id === matchId
            ? lastTerminalLiveRef.current.data
            : warmDoc;
        if (resolveProvisionalFallbackDoc(retainedRef, doc).cleared) {
          lastTerminalLiveRef.current = { id: "", data: null };
        }
        setFallbackState((prev) => {
          const retained = prev.id === matchId ? prev.data : warmDoc;
          const { data } = resolveProvisionalFallbackDoc(retained, doc);
          return { id: matchId, data, done: true };
        });
      } catch (err) {
        if (!active || ac.signal.aborted) return;
        if (err?.retryable && retriesLeft > 0) {
          const wait = Math.min(
            3_000,
            Math.max(250, err.retryAfterMs || 1_000),
          );
          retryTimer = window.setTimeout(() => runRead(retriesLeft - 1), wait);
          return;
        }
        setFallbackState((prev) => ({
          id: matchId,
          data: prev.id === matchId ? prev.data : warmDoc,
          done: true,
        }));
      } finally {
        clearTimeout(capTimer);
      }
    };
    runRead(1);
    return () => {
      active = false;
      clearTimeout(capTimer);
      if (retryTimer != null) window.clearTimeout(retryTimer);
      ac.abort();
    };
  }, [provisionalFallbackWindow, match.id]);
  const live =
    liveStream ||
    (provisionalFallbackWindow
      ? fallbackState.id === match.id
        ? fallbackState.data
        : warmTerminal
      : null);
  const running = liveRunning(live);
  const liveOver = live?.status === "finished" || live?.status === "abandoned";
  const activelyLive = running && !liveOver;
  // GH #404: once live reports core has taken over the score (finished or abandoned), refresh /summary
  // in-place and update the shared resource cache; keep armed across partial pending -> ready handoff
  // and retry across CloudFront's 15 s + 30 s SWR window ([16 s, 32 s]).
  const liveFamiliesStillSettling = Boolean(
    live?.status === "finished" &&
    live?.families &&
    (live.families.events === "live" || live.families.stats === "live"),
  );
  if (liveFamiliesStillSettling) {
    sawLiveDetailsRef.current = match.id;
  }
  const liveFamiliesKey = live?.families
    ? `${live.families.score || ""}:${live.families.events || ""}:${live.families.stats || ""}`
    : "";
  const needsFinalFamiliesRefresh = Boolean(
    !initialReadyTerminal &&
    liveOver &&
    live?.families?.score === "core" &&
    sawLiveDetailsRef.current === match.id &&
    liveFamiliesKey &&
    !(
      refreshedState.id === match.id &&
      refreshedState.familiesKey === liveFamiliesKey
    ),
  );
  const coreReadyTerminal =
    CORE_TERMINAL_STATUSES.has(match.status) &&
    !detailPending &&
    !liveFamiliesStillSettling &&
    !needsFinalFamiliesRefresh;
  const coreScoreReady = Boolean(
    !coreReadyTerminal && liveOver && live?.families?.score === "core",
  );
  const coreRefreshKey = coreScoreReady
    ? `${match.id}:${live.status}:${liveFamiliesKey}`
    : "";
  useEffect(() => {
    if (!coreRefreshKey) return undefined;
    const matchId = match.id;
    const summaryKey = matchResourceKey(
      f.manifest || f.client,
      "summary",
      matchId,
    );
    const ac = new AbortController();
    let retryTimer = null;
    const retryDelays = [16_000, 32_000];
    const targetFamiliesKey = liveFamiliesKey;
    const allLiveFamiliesCore =
      live?.families?.score === "core" &&
      live?.families?.events === "core" &&
      live?.families?.stats === "core";
    const attempt = (idx) => {
      loadRemoteMatch(matchId, f.client, json, { signal: ac.signal })
        .then((fresh) => {
          if (ac.signal.aborted || !fresh || fresh.id !== matchId) return;
          const isTerminal = CORE_TERMINAL_STATUSES.has(fresh.status);
          const isPending = fresh.summaryState === "pending";
          if (isTerminal) {
            setRefreshedState({
              id: matchId,
              match: fresh,
              familiesKey: targetFamiliesKey,
            });
            updateResource(summaryKey, fresh);
            // If score landed in core while events/stats are still settling in live, wait for the next WS
            // family update to re-trigger this effect; once all families are in core and summary is ready, stop.
            if (!allLiveFamiliesCore) return;
            if (!isPending) return;
          }
          if (idx < retryDelays.length) {
            retryTimer = window.setTimeout(
              () => attempt(idx + 1),
              retryDelays[idx],
            );
          }
        })
        .catch(() => {
          if (!ac.signal.aborted && idx < retryDelays.length) {
            retryTimer = window.setTimeout(
              () => attempt(idx + 1),
              retryDelays[idx],
            );
          }
        });
    };
    attempt(0);
    return () => {
      ac.abort();
      if (retryTimer != null) window.clearTimeout(retryTimer);
    };
  }, [
    coreRefreshKey,
    match.id,
    f.client,
    f.manifest,
    liveFamiliesKey,
    live?.families?.score,
    live?.families?.events,
    live?.families?.stats,
  ]);
  const kickoffMs = Date.parse(match.timeUtc || "");
  // On a cold load past kick-off while the initial /live/matches/{id} probe is in flight (~200 ms),
  // avoid flashing MatchPreview/empty overview and firing/aborting wasted reads before switching.
  const liveProbePending = Boolean(
    (!live &&
      liveSettling &&
      liveWindow &&
      (beforeKickoff || match.status === "in_play") &&
      Number.isFinite(kickoffMs) &&
      now >= kickoffMs) ||
    (!live && fallbackSettling),
  );
  // Keep 60 s clock ticking while liveWindow is open (even when liveOver & core in_play) so the tab
  // always crosses the 4.5 h boundary cleanly instead of polling past cutoff indefinitely (Astra #3 / Fable #8).
  const watchClock =
    beforeKickoff || liveWindow || activelyLive || requestedView === "lineups";
  const clockEvery = activelyLive ? 15_000 : LINEUPS_WATCH.every;
  useEffect(() => {
    if (!watchClock) return;
    const update = () => setNow(Date.now());
    update();
    const timer = setInterval(update, clockEvery);
    document.addEventListener("visibilitychange", update);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, [watchClock, clockEvery]);
  // PL-73: monotonic Anchor+Tick clock floor scoped to (match.id, period) while in_play.
  const [minFloor, setMinFloor] = useState({ key: "", minute: null });
  const floorKey =
    live?.status === "in_play" ? `${match.id}:${live.period || ""}` : "";
  const activeMinFloor =
    floorKey && minFloor.key === floorKey ? minFloor.minute : null;
  const effClock = useMemo(
    () => effectiveLiveMinute(live, now, { minMinute: activeMinFloor }),
    [live, now, activeMinFloor],
  );
  useEffect(() => {
    if (!floorKey || !Number.isInteger(effClock.minute)) return;
    setMinFloor((prev) =>
      prev.key === floorKey &&
      prev.minute != null &&
      prev.minute >= effClock.minute
        ? prev
        : { key: floorKey, minute: effClock.minute },
    );
  }, [floorKey, effClock.minute]);
  const liveStarted = live?.status && live.status !== "scheduled";
  const isOffUnplayed =
    !running &&
    (match.status === "postponed" ||
      match.status === "canceled" ||
      match.status === "abandoned") &&
    !Number.isFinite(match.home?.score) &&
    !Number.isFinite(match.away?.score);
  const upcoming = beforeKickoff && !liveStarted;
  const inPlayNoCore = !running && !upcoming && match.status === "in_play";
  const liveTabs = useMemo(
    () =>
      running || inPlayNoCore
        ? liveMatchViews(live, match, liveView, views)
        : null,
    [running, inPlayNoCore, live, match],
  );
  const tabs = running
    ? liveTabs
    : inPlayNoCore
      ? liveTabs.slice(1)
      : upcoming || isOffUnplayed
        ? upcomingViews
        : views;
  const defaultView = running
    ? "live"
    : upcoming || isOffUnplayed
      ? "context"
      : inPlayNoCore
        ? "lineups"
        : "overview";
  const view = tabs.some(([key]) => key === requestedView)
    ? requestedView
    : defaultView;
  const selectView = (value) => {
    const url = new URL(window.location.href);
    if (value === defaultView) url.searchParams.delete("view");
    else url.searchParams.set("view", value);
    window.history.replaceState(null, "", url.pathname + url.search);
  };
  const grades = useMatchGrades(
    match.id,
    view === "overview" && !running && !inPlayNoCore && !liveProbePending,
  );
  const players = useMemo(
    () =>
      f.data.appearances
        .filter((r) => r.matchId === match.id)
        .sort((a, b) => (b.gradeZ ?? -99) - (a.gradeZ ?? -99)),
    [f.data, match.id],
  );
  const leading = leadingPlayers(
    players.length ? players : match.leadingPlayers,
    grades,
    // Eight rows reach the foot of the shot map beside them (hugo, 25 Nov).
    { match: match.id, count: 8 },
  );
  const competition = f.allCompetitions.find((c) => c.id === match.leagueId);
  const homeName = match.home.name ?? td("match.teamUnknown");
  const awayName = match.away.name ?? td("match.teamUnknown");
  const liveScore = running
    ? live.status === "abandoned" &&
      live.score?.home == null &&
      live.score?.away == null
      ? null
      : live.score
    : match.status !== "finished" &&
        live?.status === "finished" &&
        live.families?.score === "core" &&
        live.score?.home != null &&
        live.score?.away != null
      ? live.score
      : null;
  const liveEvents = liveScore ? liveTimeline(live) : [];
  const liveStats =
    live && live.status !== "scheduled" ? liveTeamStats(live, match) : null;
  const liveState = localizeLiveStatus(
    liveStatus(live, now, { minMinute: activeMinFloor }),
    t,
    td,
  );
  const shootout =
    running ||
    (live?.status === "finished" &&
      live.families?.score === "core" &&
      live.penalties)
      ? liveShootout(live, match)
      : null;
  // How a finished match went past the 90th, from the read the chart shares (/api/forecasts/live):
  // the summary does not say it.
  const past = useMatchWinProbability(
    match.id,
    match.status === "finished" && !running,
  );
  const afterNote = shootout
    ? `${td("match.shootoutTitle")} ${shootout.score}`
    : past?.penalties
      ? `${td("match.shootoutTitle")} ${past.penalties[0]}–${past.penalties[1]}`
      : past?.extraTime
        ? td("match.afterExtraTime")
        : null;
  const coreLiveAbandonedLabel =
    live?.status === "abandoned" && live?.families?.score === "core"
      ? live.statusReason === "postponed"
        ? t("calendar.postponed")
        : live.statusReason === "canceled"
          ? t("calendar.canceled")
          : live.statusReason === "awarded"
            ? t("calendar.awarded")
            : t("calendar.abandoned")
      : null;
  const status = liveState
    ? liveState.label
    : match.status === "finished" ||
        (live?.status === "finished" && live?.families?.score === "core")
      ? t("common.finished")
      : match.status === "awarded"
        ? t("calendar.awarded")
        : match.status === "postponed"
          ? t("calendar.postponed")
          : match.status === "canceled"
            ? t("calendar.canceled")
            : match.status === "suspended"
              ? t("calendar.suspended")
              : match.status === "abandoned"
                ? t("calendar.abandoned")
                : coreLiveAbandonedLabel
                  ? coreLiveAbandonedLabel
                  : liveProbePending
                    ? ""
                    : upcoming
                      ? t("calendar.upcoming")
                      : td("match.scoreCollected");
  const isFinishedStatus =
    match.status === "finished" ||
    match.status === "awarded" ||
    match.status === "abandoned" ||
    match.status === "postponed" ||
    match.status === "canceled" ||
    liveState?.tone === "over" ||
    (liveOver && live?.families?.score === "core");
  const time =
    match.timeUtc && !Number.isNaN(Date.parse(match.timeUtc))
      ? formatClock(match.timeUtc, locale)
      : null;
  const fromUpcoming =
    ["upcoming", "calendar"].includes(search.get("from")) || upcoming;
  // The calendar (§ 88, the matches read by pages): the way back opens the day the match was chosen on, else its own.
  const calendarDay = validDay(search.get("day"))
    ? search.get("day")
    : match.timeUtc && Number.isFinite(Date.parse(match.timeUtc))
      ? parisDay(match.timeUtc)
      : validDay(match.date)
        ? match.date
        : "";
  const calendarBack = pagedMatchList(f.manifest, "/matchs/", null)
    ? f.href("/matchs/", calendarDay ? { day: calendarDay } : {})
    : null;
  // Each team in its crest's colour, blue and violet without one (hugo, 25 Nov; § 64).
  const teamColours = useCrestColours(match.home, match.away);
  // Before the kick-off, each side's place in the competition and the time left (§ 81.2).
  // Deferred while the brief cold live probe is pending so a live match never fires a wasted standings call.
  const table = useCompetitionTable(match, upcoming && !liveProbePending);
  const standing = (team) => {
    const row = upcoming ? tableRow(table, team.id) : null;
    return row
      ? `${formatOrdinal(row.position, lang) || place(row.position)} · ${number(row.points)} ${t("common.pts")}`
      : "";
  };
  const homeStanding = standing(match.home);
  const awayStanding = standing(match.away);
  // Concise club label for the phone's condensed topbar so long names never push the score off-screen.
  const phoneShort = (name) => {
    const stripped = String(name || "")
      .replace(
        /^(?:FC|RC|CF|CD|UD|SD|CA|AS|AC|SC|SV|SS|SSC|OGC|RSC|RCD|Real Club|Club Deportivo|Olympique de|Olympique)\s+/i,
        "",
      )
      .replace(/\s+(?:FC|CF|SC|AC|BC|SV|1907|1899)$/i, "")
      .replace(/\s+de\s+A\s+Coruña$/i, "")
      .trim();
    const label = stripped || String(name || "").trim();
    return label.length > 13 ? `${label.slice(0, 12).trimEnd()}…` : label;
  };
  const phoneScore = liveScore
    ? `${number(liveScore.home)}–${number(liveScore.away)}`
    : !upcoming &&
        !isOffUnplayed &&
        !liveProbePending &&
        match.home?.score != null &&
        match.away?.score != null
      ? `${number(match.home.score)}–${number(match.away.score)}`
      : "–";
  const phoneTitle = `${phoneShort(homeName)} ${phoneScore} ${phoneShort(awayName)}`;
  const left = upcoming
    ? (localizeCountdown(match.timeUtc, now, td) ??
      countdown(match.timeUtc, now))
    : null;
  const showBroadcast =
    !liveProbePending &&
    isBroadcastEligibleMatch(match, {
      upcoming,
      running,
      inPlayNoCore,
      isFinishedStatus,
    });
  return (
    <div className="match-detail" style={teamColours}>
      <TopBarDetailActions
        bookmark={{
          kind: "matches",
          id: match.id,
          name: `${homeName} – ${awayName}`,
          season: seasonLabel(match.season || f.season),
        }}
        report={{
          href: f.href("/rapport/", { id: match.id }),
          label: td("match.reportLink"),
        }}
      />
      <MatchNav
        match={match}
        competition={competition}
        currentLive={live}
        back={
          calendarBack ? (
            <BackLink
              href={calendarBack}
              className="match-head-back"
              prefix={<Icon name="back" />}
              label={t("nav.calendar")}
            />
          ) : (
            <BackLink
              href={
                fromUpcoming
                  ? f.href("/matchs/", {
                      tab: "upcoming",
                      ...(search.get("week")
                        ? { week: search.get("week") }
                        : {}),
                    })
                  : f.href("/matchs/", {
                      tab: "results",
                      ...(search.get("week")
                        ? { week: search.get("week") }
                        : {}),
                    })
              }
              className="match-head-back"
              prefix={<Icon name="back" />}
              label={
                fromUpcoming
                  ? t("calendar.upcomingMatches")
                  : t("calendar.results")
              }
            />
          )
        }
        logo={
          (competition || match.editionArtwork) && (
            <Media
              url={editionArtworkUrl(
                match.leagueId,
                competition?.imageUrl,
                match.editionArtwork,
              )}
              initials={false}
            />
          )
        }
        actions={
          <>
            <Link
              prefetch={false}
              className="button button-secondary match-report-link"
              href={f.href("/rapport/", { id: match.id })}
            >
              {td("match.reportLink")}
            </Link>
            <BookmarkButton
              kind="matches"
              id={match.id}
              name={`${homeName} – ${awayName}`}
              season={seasonLabel(match.season || f.season)}
            />
            {upcoming && <MatchAlertButton match={match} />}
          </>
        }
      />
      <section
        className="match-scoreboard"
        aria-label={td("match.scoreboardAria")}
      >
        <h1
          className="sr-only"
          data-phone-title={phoneTitle}
          data-phone-anchor=".scoreboard-main"
        >
          {homeName} — {awayName}
        </h1>
        <div className="scoreboard-main">
          <Link
            prefetch={false}
            className="scoreboard-team"
            href={teamHref(f, match, match.home)}
          >
            <Media name={homeName} url={match.home.imageUrl} priority />
            <div>
              <strong>{homeName}</strong>
              <span>
                <em className="scoreboard-venue">{t("filters.venue.home")}</em>
                {match.home.formation ? (
                  <>
                    <em className="scoreboard-venue-sep">{" · "}</em>
                    <em className="scoreboard-formation">
                      {match.home.formation}
                    </em>
                  </>
                ) : (
                  ""
                )}
                {homeStanding ? (
                  <>
                    <em
                      className={
                        match.home.formation
                          ? "scoreboard-sep"
                          : "scoreboard-venue-sep"
                      }
                    >
                      {" · "}
                    </em>
                    {homeStanding}
                  </>
                ) : (
                  ""
                )}
              </span>
            </div>
          </Link>
          <div className="scoreboard-center">
            <span
              className={`match-status${isFinishedStatus ? " is-finished" : ""}${liveState?.tone === "live" ? " is-live" : ""}${liveState?.tone === "pause" ? " is-pause" : ""}${liveState?.tone === "stale" ? " is-stale" : ""}`}
            >
              <span />
              {status}
              {/* The date in the status line (§ 63.6): the scoreboard has no line above the teams. */}
              {(match.timeUtc || match.date) && (
                <> · {formatShortDate(match.timeUtc || match.date, locale)}</>
              )}
              {time && !upcoming && !isOffUnplayed && <> · {time}</>}
            </span>
            <div
              className="scoreboard-score"
              data-live={liveScore && !liveOver ? "" : undefined}
            >
              {liveScore ? (
                <>
                  <strong>{number(liveScore.home)}</strong>
                  <span>–</span>
                  <strong>{number(liveScore.away)}</strong>
                </>
              ) : upcoming ? (
                <span className="scoreboard-upcoming">{time || "—"}</span>
              ) : isOffUnplayed ||
                (running && live.status === "abandoned" && !liveScore) ? (
                <span className="scoreboard-upcoming">{time || "—"}</span>
              ) : liveProbePending ? (
                <span className="scoreboard-upcoming">—</span>
              ) : (
                <>
                  <strong>{number(match.home.score)}</strong>
                  <span>–</span>
                  <strong>{number(match.away.score)}</strong>
                </>
              )}
            </div>
            {left && (
              <span className="scoreboard-countdown" data-countdown="">
                {left}
              </span>
            )}
            {afterNote && (
              <span className="scoreboard-shootout">{afterNote}</span>
            )}
          </div>
          <Link
            prefetch={false}
            className="scoreboard-team scoreboard-away"
            href={teamHref(f, match, match.away)}
          >
            <Media name={awayName} url={match.away.imageUrl} priority />
            <div>
              <strong>{awayName}</strong>
              <span>
                <em className="scoreboard-venue">{t("filters.venue.away")}</em>
                {match.away.formation ? (
                  <>
                    <em className="scoreboard-venue-sep">{" · "}</em>
                    <em className="scoreboard-formation">
                      {match.away.formation}
                    </em>
                  </>
                ) : (
                  ""
                )}
                {awayStanding ? (
                  <>
                    <em
                      className={
                        match.away.formation
                          ? "scoreboard-sep"
                          : "scoreboard-venue-sep"
                      }
                    >
                      {" · "}
                    </em>
                    {awayStanding}
                  </>
                ) : (
                  ""
                )}
              </span>
            </div>
          </Link>
        </div>
        {showBroadcast && (
          <Suspense fallback={null}>
            <MatchBroadcastStrip match={match} />
          </Suspense>
        )}
        <LiveTimeline events={liveEvents} match={match} />
        {view === "live" ? null : liveStats ? (
          <div className="match-kpis" data-live="">
            {liveStats.map((s) => (
              <div key={s.key}>
                <span>{localizeMatchStatLabel(s.label, t, td)}</span>
                <strong>
                  <b className="home-number">{s.home}</b>
                  <i>–</i>
                  <b className="away-number">{s.away}</b>
                </strong>
              </div>
            ))}
          </div>
        ) : upcoming && !liveProbePending ? (
          <Suspense fallback={null}>
            <PreviewStrip match={match} />
          </Suspense>
        ) : running ||
          inPlayNoCore ||
          liveProbePending ||
          isOffUnplayed ? null : (
          <MatchKpis match={match} />
        )}
      </section>
      {teamStatsFlagged(match) && (
        <p role="status" className="notice notice-warning">
          {td("match.statsInconsistent")}
        </p>
      )}
      <MatchViewTabs
        view={view}
        onChange={selectView}
        panelId={panelId}
        views={tabs}
      />
      <div
        id={panelId}
        className="match-view-panel"
        tabIndex={0}
        role="tabpanel"
        aria-labelledby={`${panelId}-${view}`}
      >
        {view === "live" && (
          <Suspense fallback={<Skeleton kind="block" lines={4} />}>
            <MatchLive
              match={match}
              live={live}
              now={now}
              minMinute={activeMinFloor}
            />
          </Suspense>
        )}
        {view === "overview" &&
          (liveProbePending ? (
            <Skeleton data-page-loading="" label={td("match.loadingContext")} />
          ) : (
            <div className="match-overview-grid">
              {/* The finished match's best grade and three leaders open its Résumé (FAILURE_MODES § 63). */}
              {match.status === "finished" && !running && (
                <MatchLeaders match={match} />
              )}
              <MatchFlow
                match={match}
                live={liveScore ? live : null}
                now={now}
                minMinute={activeMinFloor}
                extraTime={past?.extraTime === true}
              />
              {match.summaryVersion ? (
                <SummaryShots match={match} />
              ) : (
                <MatchShotMap match={match} />
              )}
              <Card
                title={td("match.bestGrades")}
                className="match-leaders-card"
                footer={
                  <button
                    className="inline-link"
                    onClick={() => selectView("lineups")}
                  >
                    {td("match.allPlayers")}
                    <Icon name="arrow" />
                  </button>
                }
              >
                <div className="match-leaders-list">
                  {leading.map((r, i) => (
                    <MatchPlayer
                      key={r.id}
                      row={r}
                      rank={i + 1}
                      grade={grades.get(playerOf(r))}
                    />
                  ))}
                </div>
                {!leading.length && (
                  <Empty>{td("match.noGradesCollected")}</Empty>
                )}
              </Card>
              {match.status === "finished" && !running && (
                <Suspense fallback={null}>
                  <MatchHighlights match={match} />
                </Suspense>
              )}
            </div>
          ))}
        {view === "context" && (
          <Suspense
            fallback={
              <Skeleton
                data-page-loading=""
                label={td("match.loadingContext")}
              />
            }
          >
            {/* Before the kick-off the preview (§ 81); from it, the absents are in « Compositions » (§ 79.7). */}
            {liveProbePending ? (
              <Skeleton
                data-page-loading=""
                label={td("match.loadingContext")}
              />
            ) : upcoming ? (
              <MatchPreview match={match} />
            ) : (
              <MatchContext match={match} />
            )}
          </Suspense>
        )}
        <Suspense fallback={<Skeleton data-page-loading="" label={td("match.loadingContext")} />}>
          {view === "standings" && <MatchTable match={match} />}
          {view === "stats" && <MatchStatistics match={match} />}
          {view === "lineups" &&
            (liveProbePending ? (
              <Skeleton data-page-loading="" label={td("match.loadingContext")} />
            ) : (
              <div className="match-lineups-view">
                <MatchLineups
                  key={`${match.id}:lineups`}
                  match={match}
                  before={upcoming}
                  now={now}
                  live={live}
                />
                {!upcoming && <MatchAbsences match={match} started />}
                {!upcoming &&
                  ((!running && !inPlayNoCore) ||
                    (live?.families?.events === "core" &&
                      live?.families?.stats === "core") ||
                    match.status === "finished") && (
                    <MatchPlayersBoard
                      key={`${match.id}:players`}
                      match={match}
                    />
                  )}
              </div>
            ))}
          {view === "analyses" && <MatchAnalyses key={`${match.id}:analyses`} match={match} />}
        </Suspense>
      </div>
    </div>
  );
}
