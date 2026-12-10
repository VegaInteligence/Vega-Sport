"use client";
/* The players' board of « Compositions »: every player who came on in one table, sorted by grade, sortable by any
 * column, filtered by team and by a search on the name; every player opens his performance of the match. The match's
 * best grade and three markers (the most dangerous, the most present, the most solid) are `MatchLeaders`, on the
 * Résumé of a finished match (FAILURE_MODES § 63). */
import React, { useMemo, useState } from "react";
import { Empty, Media, Segments, Skeleton } from "./UI.jsx";
import { Hint } from "./Hint.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import useFantasySquads from "../hooks/useFantasySquads.js";
import { FantasyBadges } from "./FantasyBadge.jsx";
import useMatchSection from "../hooks/useMatchSection.js";
import useMatchPlayerStats from "../hooks/useMatchPlayerStats.js";
import { useMatchGrades } from "../services/match-grades.js";
import { boardRows, leaders, sortRows, BOARD_COLUMNS } from "../services/match-tabs.js";
import { explain } from "../services/glossary.js";
import { normalizeText, number } from "../services/format.js";
import Icon from "./Icon.jsx";
import { GRADE_HIGH, matchGrade10 } from "../services/grades.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { useGlossary } from "../i18n/glossary-client.js";
import { pluralKey } from "../i18n/engine.js";
import { localizeMatchStatLabel } from "../i18n/details-client.js";
import s from "./MatchTabs.module.css";
import o from "./MatchPlayerOpen.module.css";

const tone = (grade) => (grade == null ? "" : grade >= GRADE_HIGH ? s.gradeHigh : grade < 45 ? s.gradeLow : "");

function Leader({ title, value, row, detail, team, onOpen }) {
  if (!row) return null;
  return (
    <button type="button" className={`card ${s.panel} ${s.leader} ${o.open} ${o.cardButton}`} onClick={() => onOpen(row)}>
      <span className={s.label}>{title}</span>
      <strong className={s.big}>{value}</strong>
      <span className={s.leaderWho}>
        <Media name={row.name} url={row.imageUrl} className={`player-avatar ${s.subAvatar}`} />
        <span>
          <b>{row.name}</b>
          <small>
            {team} · {detail}
          </small>
        </span>
      </span>
    </button>
  );
}

function Cell({ row, column, best }) {
  const { t } = useI18n();
  const value = row[column.key];
  const text =
    value == null ? (
      <small className={s.muted}>{t("metrics.missing")}</small>
    ) : column.key === "grade" ? (
      <span className={`${s.grade} ${tone(row.displayGrade)}`}>{number(matchGrade10(row.displayGrade), 1)}</span>
    ) : (
      <>
        {number(value, column.digits || 0)}
        {column.total && row[column.total] != null && <small className={s.muted}> / {number(row[column.total])}</small>}
        {column.extra && row[column.extra] != null && <small className={s.muted}> ({number(row[column.extra])})</small>}
      </>
    );
  return <td className={best && value != null && value === best && column.key !== "minutes" ? s.best : undefined}>{text}</td>;
}

/** The finished match's strip (FAILURE_MODES § 63, on the Résumé): its best grade and three leaders. */
export function MatchLeaders({ match }) {
  const f = useFootballData();
  const { t, td } = useI18n();
  const players = useMatchPlayerStats(match);
  const events = useMatchSection(match, "events");
  const grades = useMatchGrades(match.id);
  const rows = useMemo(() => boardRows(players.data, events.data?.events, grades), [players.data, events.data, grades]);
  if (!rows.length) return null;
  const teamName = (id) => (id === match.home.id ? match.home.name : id === match.away.id ? match.away.name : "");
  const top = leaders(rows);
  const motm = top.grade;
  const open = (row) => row.id && f.setPlayer(`${match.id}:${row.id}`);
  if (!motm && !top.threat && !top.passes && !top.duels) return null;
  return (
    <div className={`${s.leaders} match-leaders-strip`} data-match-leaders="">
      {motm && (
        <button type="button" className={`card ${s.panel} ${s.motm} ${o.open} ${o.cardButton}`} onClick={() => open(motm)}>
          <Media name={motm.name} url={motm.imageUrl} className={`player-avatar ${s.motmAvatar}`} />
          <span>
            <span className={`${s.label} ${s.good}`}>{t("home.bestMatchGrade")}</span>
            <b className={s.motmName}>{motm.name}</b>
            <small className={s.muted}>
              {teamName(motm.teamId)} · {number(motm.minutes)} min
            </small>
            <span className={s.motmLine}>
              <strong className={`${s.big} ${s.good}`}>{number(matchGrade10(motm.displayGrade), 1)}</strong>
              <small className={s.muted}>
                {[
                  motm.goals > 0 && t(pluralKey("common.goal", motm.goals), { count: motm.goals }),
                  motm.assists > 0 && t(pluralKey("common.assistShort", motm.assists), { count: motm.assists }),
                  motm.chancesCreated > 0 && td(pluralKey("match.chancesCreatedCount", motm.chancesCreated), { count: motm.chancesCreated }),
                  motm.duelsWon > 0 && td(pluralKey("match.duelsWonCount", motm.duelsWon), { count: motm.duelsWon }),
                ].filter(Boolean).join(" · ")}
              </small>
            </span>
          </span>
        </button>
      )}
      <Leader
        title={td("match.mostDangerous")}
        row={top.threat}
        value={top.threat && `${number(top.threat.threat, 2)} xG + xA`}
        detail={
          top.threat &&
          `${t(pluralKey("common.goal", top.threat.goals ?? 0), { count: number(top.threat.goals ?? 0) })} · ${t(pluralKey("notFound.shotCount", top.threat.shots ?? 0), { count: number(top.threat.shots ?? 0) })}`
        }
        team={top.threat && teamName(top.threat.teamId)}
        onOpen={open}
      />
      <Leader
        title={td("match.mostPresent")}
        row={top.passes}
        value={top.passes && td("match.passesCount", { count: number(top.passes.passes) })}
        detail={top.passes?.passesTotal ? td("match.passSuccessPct", { pct: number((100 * top.passes.passes) / top.passes.passesTotal, 0) }) : ""}
        team={top.passes && teamName(top.passes.teamId)}
        onOpen={open}
      />
      <Leader
        title={td("match.mostSolid")}
        row={top.duels}
        value={top.duels && td(pluralKey("match.duelsWonCount", top.duels.duelsWon), { count: number(top.duels.duelsWon) })}
        detail={top.duels && td("match.tacklesInterceptionsCount", { count: number(top.duels.recovered) })}
        team={top.duels && teamName(top.duels.teamId)}
        onOpen={open}
      />
    </div>
  );
}

export default function MatchPlayersBoard({ match }) {
  const f = useFootballData();
  const fantasy = useFantasySquads();
  const { t, td, lang } = useI18n();
  const glossary = useGlossary(lang);
  const players = useMatchPlayerStats(match);
  const events = useMatchSection(match, "events");
  const grades = useMatchGrades(match.id);
  const [team, setTeam] = useState("all");
  const [sort, setSort] = useState({ key: "grade", direction: "desc" });
  const [search, setSearch] = useState("");
  const rows = useMemo(() => boardRows(players.data, events.data?.events, grades), [players.data, events.data, grades]);
  if (players.loading && !players.data) return <Skeleton label={t("players.loadingPlayers")} lines={5} />;
  if (!rows.length) return <Empty>{td("match.noPerformanceCollected")}</Empty>;
  const teamName = (id) => (id === match.home.id ? match.home.name : id === match.away.id ? match.away.name : "");
  const shown = sortRows(rows.filter((r) => team === "all" || r.teamId === team), sort);
  const query = normalizeText(search.trim()).toLowerCase();
  const found = query ? shown.filter((r) => normalizeText(r.name || "").toLowerCase().includes(query)) : shown;
  const best = Object.fromEntries(BOARD_COLUMNS.map((c) => [c.key, Math.max(...rows.map((r) => r[c.key] ?? -Infinity))]));
  const open = (row) => row.id && f.setPlayer(`${match.id}:${row.id}`);
  return (
    <div className={s.stack}>
      <section className={`card ${s.panel}`}>
        <div className={s.toolbar}>
          <Segments
            label={t("report.teamCol")}
            value={team}
            onChange={setTeam}
            items={[["all", td("match.bothTeams")], [match.home.id, match.home.name], [match.away.id, match.away.name]]}
          />
          <label className={s.search}>
            <Icon name="search" />
            <input
              type="search"
              aria-label={td("match.searchPlayer")}
              placeholder={td("match.searchPlayer")}
              value={search}
              onChange={(event) => setSearch(event.target.value)}
            />
          </label>
        </div>
        <div className="table-scroll">
          <table className={`data-table ${s.board}`}>
            <thead>
              <tr>
                <th scope="col">{t("home.colPlayer")}</th>
                {BOARD_COLUMNS.map((c) => {
                  const colLabel = localizeMatchStatLabel(c.label, t, td);
                  const colHint = explain(c.label, glossary) || localizeMatchStatLabel(c.hint, t, td);
                  return (
                    <th scope="col" key={c.key} aria-sort={sort.key === c.key ? (sort.direction === "desc" ? "descending" : "ascending") : undefined}>
                      <button
                        type="button"
                        className={`${s.sortButton} ${sort.key === c.key ? s.sorted : ""}`}
                        onClick={() => setSort((current) => ({ key: c.key, direction: current.key === c.key && current.direction === "desc" ? "asc" : "desc" }))}
                      >
                        {colLabel}
                        {sort.key === c.key ? (sort.direction === "desc" ? " ↓" : " ↑") : ""}
                      </button>
                      <Hint text={colHint} label={colLabel} />
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {found.map((row) => (
                <tr key={row.id || row.name} className={s.clickable} onClick={() => open(row)}>
                  <th scope="row">
                    <span className={s.playerCell}>
                      <i className={s.teamBar} style={{ background: row.teamId === match.home.id ? "var(--home)" : "var(--away)" }} />
                      <Media name={row.name} url={row.imageUrl} className={`player-avatar ${s.subAvatar}`} />
                      <span>
                        {row.id ? (
                          <button
                            type="button"
                            className={`${o.open} ${o.name}`}
                            onClick={(event) => {
                              event.stopPropagation();
                              open(row);
                            }}
                          >
                            {row.name}
                          </button>
                        ) : (
                          row.name
                        )}
                        <FantasyBadges badges={fantasy.badgesForPlayer(row.id)} />
                        <small className={s.muted}>
                          {row.keeper ? t("positions.G") : teamName(row.teamId)}
                          {row.on && <span className={s.on}> ▲ {row.on}′</span>}
                          {row.off && <span className={s.off}> ▼ {row.off}′</span>}
                        </small>
                      </span>
                    </span>
                  </th>
                  {BOARD_COLUMNS.map((c) => (
                    <Cell key={c.key} row={row} column={c} best={best[c.key]} />
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!found.length && <Empty>{td("match.noPlayerQuery", { query: search.trim() })}</Empty>}
      </section>
    </div>
  );
}
