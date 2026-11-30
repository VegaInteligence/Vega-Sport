import React, { useState } from "react";
import Link from "next/link";
import {
  Card,
  Empty,
  AsyncState,
  StructuredData,
  Segments,
  Media,
} from "./UI.jsx";
import { useFootball } from "../hooks/FootballContext.jsx";
import { useResource } from "../services/resources.js";
import {
  matchReadSource,
  matchResourceKey,
} from "../services/match-resources.js";
import { teamStatsFlagged } from "../services/match-tabs.js";
import PlayerMetrics, { periodLabel } from "./PlayerMetrics.jsx";
import { MATCH_SECTIONS, number, isNumber } from "../services/format.js";
import { momentumSpells } from "../services/momentum.js";
import { ShotMap, XgTimeline } from "./Charts.jsx";
import { MatchLink } from "./MatchLink.jsx";
import { Term } from "./Hint.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeLiveLabel } from "../i18n/details-client.js";
const SECTION_LABEL_KEYS = {
  lineups: "match.section.lineups",
  players: "match.section.players",
  "players/halves": "match.section.playersHalves",
  shots: "match.section.shots",
  events: "match.section.events",
  momentum: "match.section.momentum",
  heatmaps: "match.section.heatmaps",
  "advanced/network": "match.section.network",
  h2h: "match.section.h2h",
};
const MATCH_ANALYSES = MATCH_SECTIONS.filter(([key]) =>
  [
    "lineups",
    "players",
    "players/halves",
    "shots",
    "events",
    "momentum",
    "heatmaps",
    "advanced/network",
    "h2h",
  ].includes(key),
);
export function Lineups({ payload }) {
  const f = useFootball();
  const { td } = useI18n();
  return (
    <>
      <div className="lineup-grid">
        {["home", "away"].map((side) => {
          const lineup = payload[side],
            team = payload[side + "_team"] || {};
          if (!lineup)
            return (
              <Empty key={side}>
                {td("match.lineupMissing", { team: team.name || side })}
              </Empty>
            );
          return (
            <section className="lineup-team" key={side}>
              <div className="lineup-title">
                <Media name={team.name} url={team.image_url} />
                <h3>{team.name}</h3>
                <strong>{lineup.formation || "—"}</strong>
              </div>
              <p>
                {lineup.confirmed === true
                  ? td("match.lineupConfirmed")
                  : lineup.confirmed === false
                    ? lineup.starters?.length || lineup.subs?.length
                      ? td("match.lineupForecast")
                      : td("match.lineupUnknown")
                    : td("match.confirmationUnknown")}
              </p>
              <div
                className="formation-pitch"
                role="img"
                aria-label={td("match.startersPlacementAria", { team: team.name || "" })}
              >
                <div className="formation-center" />
                {(lineup.starters || [])
                  .filter(
                    (p) =>
                      isNumber(p.pitch_x) &&
                      isNumber(p.pitch_y) &&
                      p.pitch_x >= 0 &&
                      p.pitch_x <= 1 &&
                      p.pitch_y >= 0 &&
                      p.pitch_y <= 1,
                  )
                  .map((p, i) => (
                    <span
                      className="formation-player"
                      key={p.player_id || i}
                      style={{
                        left: `${8 + p.pitch_y * 84}%`,
                        top: `${8 + (1 - p.pitch_x) * 78}%`,
                      }}
                    >
                      <b>{p.shirt_number || "•"}</b>
                      <small>
                        {p.name}
                        {p.is_captain ? " ©" : ""}
                      </small>
                    </span>
                  ))}
              </div>
              {[
                ["starters", td("match.starters")],
                ["subs", td("match.subs")],
              ].map(([key, label]) => (
                <details
                  className="data-record"
                  key={key}
                  open={key === "starters"}
                >
                  <summary>
                    {label} · {lineup[key]?.length || 0}
                  </summary>
                  <div className="lineup-list">
                    {(lineup[key] || []).map((p, i) => (
                      <div key={p.player_id || i}>
                        <span className="shirt-number">
                          {p.shirt_number || "—"}
                        </span>
                        <span>{p.name}</span>
                        {p.player_id && (
                          <Link
                            className="inline-link"
                            href={f.href("/joueurs/", { id: p.player_id })}
                            aria-label={td("match.viewPlayerProfileAria", { name: p.name })}
                          >
                            {td("match.profile")}
                          </Link>
                        )}
                      </div>
                    ))}
                  </div>
                </details>
              ))}
            </section>
          );
        })}
      </div>
    </>
  );
}
export function TeamStats({ match, payload }) {
  const { t, td } = useI18n();
  const periods = payload.periods || [],
    [selected, setSelected] = useState("");
  const period = periods.find((p) => p.period === selected) || periods[0];
  if (!period) return <Empty>{td("match.statsAbsent")}</Empty>;
  return (
    <>
      {teamStatsFlagged(match) && (
        <p className="notice notice-warning">
          {td("match.statsInconsistentCaution")}
        </p>
      )}
      <label>
        {t("filters.period")}
        <select
          aria-label={td("match.statsPeriodAria")}
          value={period.period}
          onChange={(e) => setSelected(e.target.value)}
        >
          {periods.map((p) => (
            <option key={p.period} value={p.period}>
              {periodLabel(p.period, t) || p.period}
            </option>
          ))}
        </select>
      </label>
      <StructuredData value={period.groups || period} />
    </>
  );
}
export function PlayerStats({
  match,
  payload,
  section = "players",
  initialPlayer,
  initialPeriod,
}) {
  const { t, td } = useI18n();
  const players = Array.isArray(payload) ? payload : payload.players || [],
    [selected, setSelected] = useState(initialPlayer || ""),
    [period, setPeriod] = useState(initialPeriod || "");
  const row = players.find((p) => p.player?.id === selected) || players[0];
  if (!row) return <Empty>{td("match.playerStatsAbsent")}</Empty>;
  const periods = row.periods || [],
    chosen = periods.find((p) => p.period === period) || periods[0];
  return (
    <>
      {teamStatsFlagged(match) && (
        <p className="notice notice-warning">
          {td("match.possibleInconsistencies")}
        </p>
      )}
      <div className="table-toolbar">
        <label>
          {t("home.colPlayer")}
          <select
            aria-label={td("match.statsPlayerAria")}
            value={row.player.id}
            onChange={(e) => {
              setSelected(e.target.value);
              setPeriod("");
            }}
          >
            {players.map((p) => (
              <option key={p.player.id} value={p.player.id}>
                {p.player.name}
              </option>
            ))}
          </select>
        </label>
        {periods.length > 0 && (
          <label>
            {t("filters.period")}
            <select
              aria-label={td("match.halfAria")}
              value={chosen.period}
              onChange={(e) => setPeriod(e.target.value)}
            >
              {periods.map((p) => (
                <option key={p.period} value={p.period}>
                  {periodLabel(p.period, t)}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      <h3>{td("match.allMetricsTitle", { name: row.player.name })}</h3>
      <PlayerMetrics row={chosen || row} />
    </>
  );
}
export function normalizeShots(payload) {
  return (payload.periods || [])
    .flatMap((p) => (p.shots || []).map((s) => ({ ...s, period: p.period ?? null })))
    .map((s) => ({
      id: s.id,
      period: s.period,
      goalY: s.goal_crossed_y,
      goalZ: s.goal_crossed_z,
      playerId: s.player?.id,
      playerName: s.player?.name,
      teamId: s.team_id,
      x: s.x,
      y: s.y,
      xg: s.expected_goals,
      xgot: s.expected_goals_on_target,
      vegaXg: s.expected_goals_vega,
      minute: s.minute,
      minuteAdded: s.minute_added,
      bodyPart: s.shot_type,
      situation: s.situation,
      isBlocked: s.is_blocked,
      type: s.is_own_goal ? "OwnGoal" : s.event_type,
      isGoal:
        typeof s.is_goal === "boolean"
          ? s.is_goal
          : ["Goal", "OwnGoal"].includes(s.event_type),
      isOwnGoal:
        typeof s.is_own_goal === "boolean"
          ? s.is_own_goal
          : s.event_type === "OwnGoal",
      isOnTarget: s.is_on_target,
    }));
}
export function Shots({ match, payload, onPlayer = () => {} }) {
  const { t, td } = useI18n();
  const shots = normalizeShots(payload),
    normalized = { ...match, shots };
  // Vega's own reading of each chance, when the base has scored the match's shots.
  const withVega = shots.some((s) => isNumber(s.vegaXg));
  return (
    <>
      <div className="data-chart-grid">
        <ShotMap match={normalized} onPlayer={onPlayer} />
        <XgTimeline match={normalized} onPlayer={onPlayer} />
      </div>
      <div className="table-scroll">
        <table className="data-table">
          <thead>
            <tr>
              <th><Term label="Minute">{t("report.minuteCol")}</Term></th>
              <th><Term label="Joueur">{t("home.colPlayer")}</Term></th>
              <th><Term label="Événement">{td("match.eventCol")}</Term></th>
              <th><Term label="xG">xG</Term></th>
              {withVega && (
                <th>
                  <Term label="xG Vega">{td("match.xgVega")}</Term>
                </th>
              )}
              <th><Term label="xGOT">xGOT</Term></th>
            </tr>
          </thead>
          <tbody>
            {shots.map((s, i) => (
              <tr key={s.id || i}>
                <td>{number(s.minute)}′</td>
                <td>{s.playerName}</td>
                <td>{s.isOwnGoal ? td("match.ogCaps") : s.type}</td>
                <td>{number(s.xg, 3)}</td>
                {withVega && <td>{number(s.vegaXg, 3)}</td>}
                <td>{number(s.xgot, 3)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
const EVENT_LABELS = {
  goal: "But",
  owngoal: "But contre son camp",
  substitution: "Remplacement",
  yellowcard: "Carton jaune",
  secondyellow: "Second carton jaune",
  redcard: "Carton rouge",
  var: "VAR",
};
export const eventKind = (e) =>
  e.is_own_goal ? "owngoal" : String(e.event_type || "").toLowerCase();
export const eventLabel = (e) =>
  EVENT_LABELS[eventKind(e)] || e.event_type || "Événement";
export function Events({ payload, match }) {
  const { t, td } = useI18n();
  const events = payload.events || [];
  if (!events.length) return <Empty>{td("match.noEvents")}</Empty>;
  const teams = match
    ? {
        [match.home.id]: { name: match.home.name, side: "home" },
        [match.away.id]: { name: match.away.name, side: "away" },
      }
    : {};
  const labelFor = (e) => {
    const raw = eventLabel(e);
    if (raw === "Second carton jaune") return td("match.secondYellow");
    if (raw === "Événement") return td("match.eventFallback");
    return localizeLiveLabel(raw, t, td);
  };
  return (
    <ol className="event-timeline">
      {events.map((e, i) => {
        const team = teams[e.team?.id || e.team_id];
        return (
          <li key={e.id || i} data-kind={eventKind(e)} data-side={team?.side}>
            <strong className="event-minute">
              {number(e.minute)}
              {e.minute_added ? `+${number(e.minute_added)}` : ""}′
            </strong>
            <span className="event-marker" />
            <div>
              <strong>{labelFor(e)}</strong>
              <p>
                {e.player?.name}
                {e.sub_in_player ? ` → ${e.sub_in_player.name}` : ""}
                {e.is_penalty ? ` · ${td("match.live.penalty")}` : ""}
                {team ? <span className="event-team"> · {team.name}</span> : ""}
              </p>
            </div>
            {e.score_home != null && e.score_away != null && (
              <span className="score">
                {number(e.score_home)}–{number(e.score_away)}
              </span>
            )}
          </li>
        );
      })}
    </ol>
  );
}
export function Momentum({ match, payload }) {
  const { td } = useI18n();
  const points = (payload.points || []).filter(
    (p) => isNumber(p.minute) && isNumber(p.value),
  );
  if (!points.length) return <Empty>{td("match.momentumUnavailable")}</Empty>;
  const limit = Math.max(...points.map((p) => Math.abs(p.value)), 0.01),
    duration = Math.max(90, ...points.map((p) => p.minute));
  const spells = momentumSpells(points);
  return (
    <figure className="chart-figure">
      <svg
        viewBox="0 0 720 240"
        role="img"
        aria-label={td("match.pressureAria")}
      >
        <line
          x1="30"
          y1="110"
          x2="700"
          y2="110"
          stroke="light-dark(#707072, #5a5a5c)"
        />
        {points.map((p, i) => {
          const height = (Math.abs(p.value) / limit) * 82;
          return (
            <rect
              key={i}
              x={30 + (p.minute / duration) * 660}
              y={p.value >= 0 ? 110 - height : 110}
              width={Math.max(2, 640 / points.length)}
              height={height}
              fill={
                p.value >= 0
                  ? "light-dark(#1d6fd6, #3b8eff)"
                  : "light-dark(#53687f, #9cc7ff)"
              }
            >
              <title>{`${number(p.minute)}′ : ${number(p.value, 3)}`}</title>
            </rect>
          );
        })}
        <text x="30" y="20" fill="light-dark(#1d6fd6, #3b8eff)">
          {match.home.name}
        </text>
        <text x="30" y="230" fill="light-dark(#53687f, #9cc7ff)">
          {match.away.name}
        </text>
      </svg>
      {spells.length > 0 && (
        <figcaption>
          {td("match.momentumSpells")}{" "}
          {spells
            .map(
              (spell) =>
                `${match[spell.side].name} ${number(spell.from)}′–${number(spell.to)}′`,
            )
            .join(" · ")}
        </figcaption>
      )}
    </figure>
  );
}
export function Heatmap({ match, payload, initialSelection = "" }) {
  const { td } = useI18n();
  const [selection, setSelection] = useState(initialSelection),
    entries = [
      ...(payload.teams || []).map((x) => ({
        ...x,
        key: `team:${x.team.id}`,
        label: x.team.name,
      })),
      ...(payload.players || []).map((x) => ({
        ...x,
        key: x.player.id,
        label: x.player.name,
      })),
    ];
  const chosen = entries.find((x) => x.key === selection) || entries[0];
  if (!chosen) return <Empty>{td("match.heatmapUnavailable")}</Empty>;
  const length = Number(payload.grid?.length) || 16,
    width = Number(payload.grid?.width) || 12,
    cells = (chosen.cells || []).filter(
      (c) =>
        Array.isArray(c) &&
        c.length >= 3 &&
        c.every(isNumber) &&
        c[0] >= 0 &&
        c[0] < length &&
        c[1] >= 0 &&
        c[1] < width &&
        c[2] >= 0,
    ),
    max = Math.max(1, ...cells.map((c) => c[2]));
  return (
    <>
      <div className="table-toolbar">
        <label>
          {td("match.teamOrPlayer")}
          <select
            value={chosen.key}
            onChange={(e) => setSelection(e.target.value)}
          >
            {entries.map((x) => (
              <option key={x.key} value={x.key}>
                {x.label}
              </option>
            ))}
          </select>
        </label>
        <span>
          {td("match.actionsCount", { count: number(chosen.actions) })} ·{" "}
          {payload.grid?.frame === "home_ltr"
            ? td("match.homeFrame")
            : td("match.teamFrame")}
        </span>
      </div>
      <figure className="chart-figure">
        <svg
          viewBox="0 0 680 450"
          role="img"
          aria-label={td("match.heatmapAria", { name: chosen.label })}
        >
          <rect
            x="20"
            y="20"
            width="640"
            height="400"
            fill="light-dark(#eaeaec, #19191b)"
            stroke="light-dark(#707072, #565658)"
          />
          {cells.map(([x, y, n], i) => (
            <rect
              key={i}
              x={20 + (x / length) * 640}
              y={20 + (y / width) * 400}
              width={640 / length}
              height={400 / width}
              fill="light-dark(#1d6fd6, #3b8eff)"
              fillOpacity={0.12 + (n / max) * 0.8}
            >
              <title>{td("match.heatmapCellTooltip", { count: n, x, y })}</title>
            </rect>
          ))}
          <path
            d="M340 20v400M20 140h100v160H20M660 140H560v160h100"
            fill="none"
            stroke="light-dark(#6a6a6c, #959597)"
          />
        </svg>
      </figure>
    </>
  );
}
export function PassNetworks({ payload }) {
  const { td } = useI18n();
  const networks = payload.networks || [];
  if (!networks.length) return <Empty>{td("match.networkUnavailable")}</Empty>;
  return (
    <div className="lineup-grid">
      {networks.map((network, i) => {
        const nodes = (network.nodes || []).filter(
            (n) => isNumber(n.avg_x) && isNumber(n.avg_y),
          ),
          byId = new Map(nodes.map((n) => [n.player.id, n])),
          color = i
            ? "light-dark(#53687f, #9cc7ff)"
            : "light-dark(#1d6fd6, #3b8eff)";
        return (
          <figure className="chart-figure" key={network.team?.id || i}>
            <h3>{network.team?.name}</h3>
            <svg
              viewBox="0 0 400 310"
              role="img"
              aria-label={td("match.networkAria", { name: network.team?.name || "" })}
            >
              <rect
                x="15"
                y="15"
                width="370"
                height="250"
                fill="light-dark(#eaeaec, #1a1a1c)"
                stroke="light-dark(#707072, #505052)"
              />
              {(network.edges || [])
                .filter(
                  (e) =>
                    byId.has(e.from?.id) &&
                    byId.has(e.to?.id) &&
                    isNumber(e.passes),
                )
                .map((e, j) => {
                  const from = byId.get(e.from.id),
                    to = byId.get(e.to.id);
                  return (
                    <line
                      key={j}
                      x1={15 + (from.avg_x / 105) * 370}
                      y1={15 + (from.avg_y / 68) * 250}
                      x2={15 + (to.avg_x / 105) * 370}
                      y2={15 + (to.avg_y / 68) * 250}
                      stroke={color}
                      strokeWidth={Math.min(8, Math.max(1, e.passes / 3))}
                    >
                      <title>{td("match.networkEdgeTooltip", { from: from.player.name, to: to.player.name, passes: e.passes })}</title>
                    </line>
                  );
                })}
              {nodes.map((n) => (
                <g key={n.player.id}>
                  <circle
                    cx={15 + (n.avg_x / 105) * 370}
                    cy={15 + (n.avg_y / 68) * 250}
                    r={Math.min(13, 6 + (Number(n.passes) || 0) / 15)}
                    fill={color}
                  >
                    <title>{`${n.player.name} · ${td("match.passesCount", { count: number(n.passes) })}`}</title>
                  </circle>
                  <text
                    x={15 + (n.avg_x / 105) * 370}
                    y={35 + (n.avg_y / 68) * 250}
                    textAnchor="middle"
                    fill="light-dark(#2e2e30, #e2e2e4)"
                    fontSize="8"
                  >
                    {n.player.name}
                  </text>
                </g>
              ))}
            </svg>
            <figcaption>
              {td("match.networkUntilSub")}
              {isNumber(network.window?.until_seconds)
                ? ` (${number(network.window.until_seconds / 60, 1)} min)`
                : ""}
              .
            </figcaption>
          </figure>
        );
      })}
    </div>
  );
}
export function SectionContent({
  match,
  section,
  payload,
  onPlayer,
  initialPlayer,
  initialPeriod,
  initialSelection,
}) {
  const { td } = useI18n();
  if (payload == null) return <Empty>{td("match.dataNotSpecified")}</Empty>;
  switch (section) {
    case "lineups":
      return <Lineups payload={payload} />;
    case "stats":
      return <TeamStats match={match} payload={payload} />;
    case "players":
    case "players/halves":
      return (
        <PlayerStats
          match={match}
          payload={payload}
          section={section}
          initialPlayer={initialPlayer}
          initialPeriod={initialPeriod}
        />
      );
    case "shots":
      return match.coverage?.shots === false ? (
        <Empty>{td("match.shotsUnavailable")}</Empty>
      ) : (
        <Shots match={match} payload={payload} onPlayer={onPlayer} />
      );
    case "events":
      return <Events payload={payload} match={match} />;
    case "momentum":
      return <Momentum match={match} payload={payload} />;
    case "heatmaps":
      return (
        <Heatmap
          match={match}
          payload={payload}
          initialSelection={initialSelection}
        />
      );
    case "advanced/network":
      return <PassNetworks payload={payload} />;
    case "h2h":
      return (
        <>
          {(payload.recent_matches || []).map((m, i) => (
            <MatchLink key={m.id || m.match?.id || i} match={m} />
          ))}
          {!payload.recent_matches?.length && (
            <Empty>{td("match.noH2hAvailable")}</Empty>
          )}
        </>
      );
    default:
      return <Empty>{td("match.analysisUnavailable")}</Empty>;
  }
}
export function MatchSections({
  match,
  showNavigation = true,
  initialSection = "lineups",
}) {
  const f = useFootball(),
    { td } = useI18n(),
    [section, setSection] = useState(initialSection),
    [version, setVersion] = useState(0);
  const result = useResource(
    matchResourceKey(
      f.manifest || f.client,
      "section",
      match,
      section,
      matchReadSource(f.manifest, f.configured),
      version,
    ),
    async ({ signal }) => {
      const entry =
        (await f.client.ensureEndpoint(match, section, version > 0, {
          signal,
        })) || f.client.payloads.get(`${match.id}:${section}`);
      if (entry.error) throw new Error(entry.error);
      return entry;
    },
    f.statusKnown,
  );
  const sectionLabel = (key, fallback) =>
    SECTION_LABEL_KEYS[key] ? td(SECTION_LABEL_KEYS[key]) : fallback;
  return (
    <Card
      title={
        showNavigation
          ? td("match.analysesTitle")
          : sectionLabel(
              initialSection,
              MATCH_ANALYSES.find(([key]) => key === initialSection)?.[1] ||
                td("match.tab.lineups"),
            )
      }
      className="match-archive-card"
    >
      {showNavigation && (
        <div className="archive-select">
          <label htmlFor="match-data-section">{td("match.analysisLabel")}</label>
          <select
            id="match-data-section"
            aria-label={td("match.tabsAria")}
            value={section}
            onChange={(e) => {
              setSection(e.target.value);
              setVersion(0);
            }}
          >
            {MATCH_ANALYSES.map(([key, label]) => (
              <option key={key} value={key}>
                {sectionLabel(key, label)}
              </option>
            ))}
          </select>
          <span>{td("match.analysesCount", { count: MATCH_ANALYSES.length })}</span>
        </div>
      )}
      <AsyncState
        resource={{ ...result, retry: () => setVersion((v) => v + 1) }}
      >
        {(value) => (
          <div className="archive-payload" data-section={section}>
            {value.warning && <p role="status">{value.warning}</p>}
            <SectionContent
              key={match.id + section}
              match={match}
              section={section}
              payload={value.data}
              onPlayer={f.setPlayer}
            />
          </div>
        )}
      </AsyncState>
    </Card>
  );
}
