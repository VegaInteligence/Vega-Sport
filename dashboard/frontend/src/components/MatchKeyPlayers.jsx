"use client";
/* Full-width "Joueurs clés" table (validated Piste A design):
 * Team filter (Both | Home | Away), Vega Score (/100) + club rank, 5-match sparklines,
 * EB to-score %, assist %, xGI/90, Mins %, Rotation risk, historical vs-opponent xGI/90,
 * and collapsible full-squad expansion. Strictly displays "—" when a metric is unavailable. */
import React, { useMemo, useState } from "react";
import Link from "next/link";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { Card, Grade, PlayerAvatar, Segments } from "./UI.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { isNumber, number } from "../services/format.js";
import { localizePositionBucket } from "../i18n/domain.js";
import s from "./MatchKeyPlayers.module.css";

const INITIAL_LIMIT = 6;

const sparkColor = (g) => {
  if (!isNumber(g)) return "var(--border-strong)";
  if (g >= 7.2) return "light-dark(#15803d, #22c55e)";
  if (g >= 6.8) return "light-dark(#4d7c0f, #84cc16)";
  if (g >= 6.3) return "light-dark(#b45309, #eab308)";
  return "light-dark(#c2410c, #f97316)";
};

const pctTone = (v, hi, mid) => {
  if (!isNumber(v)) return "";
  if (v >= hi) return s.good;
  if (v >= mid) return s.mid;
  return s.bad;
};

function shortClub(name) {
  if (!name) return "";
  const clean = String(name).trim();
  return clean.length <= 12 ? clean : clean.slice(0, 11) + "…";
}

export default function MatchKeyPlayers({ match, rows, season }) {
  const f = useFootballData();
  const { t, td } = useI18n();
  const [filter, setFilter] = useState("both");
  const [expanded, setExpanded] = useState(false);

  const filtered = useMemo(
    () => (filter === "both" ? rows : rows.filter((r) => r.side === filter)),
    [rows, filter],
  );

  if (!rows?.length) return null;

  const visible = expanded ? filtered : filtered.slice(0, INITIAL_LIMIT);
  const hiddenCount = Math.max(0, filtered.length - INITIAL_LIMIT);
  const playerHref = (id) => f.href("/joueurs/", { id, season: season || "", league: "", q: "" });

  return (
    <Card
      title={td("match.preview.keyPlayersTitle")}
      className={s.card}
      data-preview="players"
      action={
        <Segments
          label={td("match.preview.keyPlayersFilterAria")}
          value={filter}
          onChange={(next) => {
            setFilter(next);
            setExpanded(false);
          }}
          items={[
            ["both", td("match.preview.bothTeams")],
            ["home", shortClub(match.home?.name)],
            ["away", shortClub(match.away?.name)],
          ]}
        />
      }
    >
      <div className={s.tableWrap}>
        <table className={s.table}>
          <thead>
            <tr>
              <th scope="col">{td("match.preview.colPlayer")}</th>
              <th scope="col">{td("match.preview.colVegaScore")}</th>
              <th scope="col">{td("match.preview.colLast5")}</th>
              <th scope="col">{td("match.preview.colToScore")}</th>
              <th scope="col">{td("match.preview.colAssist")}</th>
              <th scope="col">{td("match.preview.colXgi90")}</th>
              <th scope="col">{td("match.preview.colMins")}</th>
              <th scope="col">{td("match.preview.colRotation")}</th>
              <th scope="col">{td("match.preview.colVsOpp")}</th>
              <th scope="col" aria-label={td("match.preview.colProfile")} />
            </tr>
          </thead>
          <tbody>
            {visible.map((row) => {
              const roleLabel = row.position ? localizePositionBucket(row.position, t) : null;
              const last5Tip = row.last5.map((g) => (isNumber(g) ? number(g, 1) : "—")).join(" · ");
              const vs = row.vsOpponent;
              const vsTitle = vs
                ? td("match.preview.vsOppTooltip", {
                    matches: vs.matches,
                    goals: vs.goals,
                    assists: vs.assists,
                  })
                : td("match.preview.vsOppNone");
              const rotCls =
                row.rotation === "high" ? s.bad : row.rotation === "medium" ? s.mid : "";
              return (
                <tr key={`${row.side}:${row.id}`} className={row.absent ? s.rowAbsent : undefined}>
                  <td>
                    <Link className={s.playerLink} href={playerHref(row.id)} prefetch={false}>
                      <PlayerAvatar player={row} size={28} />
                      <span className={s.who}>
                        <b>
                          {row.name}
                          {row.absent && (
                            <em className={s.absentTag}>{td("match.preview.absentBadge")}</em>
                          )}
                        </b>
                        <small>{[roleLabel, row.teamName].filter(Boolean).join(" · ")}</small>
                      </span>
                    </Link>
                  </td>
                  <td>
                    {isNumber(row.score) ? (
                      <span className={s.scoreCell}>
                        <Grade value={row.score} title={t("players.scoreTitle")} />
                        <small>{row.rank ? `#${row.rank}` : "–"}</small>
                      </span>
                    ) : (
                      <span className={s.dash}>—</span>
                    )}
                  </td>
                  <td>
                    <span
                      className={s.spark}
                      title={td("match.preview.last5GradesTip", { grades: last5Tip })}
                      aria-label={td("match.preview.last5GradesTip", { grades: last5Tip })}
                    >
                      {row.last5.map((g, idx) => (
                        <i
                          key={idx}
                          style={{
                            height: isNumber(g)
                              ? `${Math.max(4, Math.min(18, Math.round((g - 4.5) * 4.2)))}px`
                              : "3px",
                            background: sparkColor(g),
                          }}
                        />
                      ))}
                    </span>
                  </td>
                  <td className={row.absent ? s.dash : pctTone(row.toScorePct, 18, 10)}>
                    {isNumber(row.toScorePct) ? `${row.toScorePct} %` : "—"}
                  </td>
                  <td className={row.absent || !isNumber(row.assistPct) ? s.dash : undefined}>
                    {isNumber(row.assistPct) ? `${row.assistPct} %` : "—"}
                  </td>
                  <td className={!isNumber(row.xgiPer90) ? s.dash : undefined}>
                    {isNumber(row.xgiPer90) ? number(row.xgiPer90, 2) : "—"}
                  </td>
                  <td className={row.absent ? s.dash : pctTone(row.minsPct, 75, 55)}>
                    {isNumber(row.minsPct) ? `${row.minsPct} %` : "—"}
                  </td>
                  <td className={rotCls || s.dash}>
                    {row.rotation ? td(`match.preview.rotation.${row.rotation}`) : "—"}
                  </td>
                  <td title={vsTitle} className={!isNumber(vs?.xgiPer90) ? s.dash : undefined}>
                    {isNumber(vs?.xgiPer90) ? number(vs.xgiPer90, 2) : "—"}
                  </td>
                  <td className={s.chevCell}>
                    <Link
                      className={s.chev}
                      href={playerHref(row.id)}
                      prefetch={false}
                      aria-label={row.name}
                    >
                      ›
                    </Link>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {hiddenCount > 0 && (
        <footer className={s.footer}>
          <span className={s.countNote}>
            {expanded
              ? td("match.preview.playersShown", { shown: visible.length, total: filtered.length })
              : td("match.preview.morePlayersCount", { count: hiddenCount })}
          </span>
          <button
            type="button"
            className={s.toggleBtn}
            onClick={() => setExpanded((v) => !v)}
          >
            {expanded
              ? td("match.preview.collapsePlayers")
              : td("match.preview.expandPlayers", { count: hiddenCount })}
          </button>
        </footer>
      )}
    </Card>
  );
}
