"use client";
/**
 * Feature #3 — Gameweek Planner Pane:
 * Vega Elo 5-fixture Difficulty Matrix, Top-3 Captaincy Advisor (Elo × xPts),
 * Recommended Bench Order, availability flags, and <15% Ownership Differential Radar.
 */
import React from "react";
import Link from "next/link";
import { Crown, Radar, RotateCw, ShieldAlert } from "lucide-react";
import { number } from "../../services/format.js";
import { Grade, Media } from "../UI.jsx";

function fmtScore(value, ruleset) {
  if (value == null) return "—";
  if (ruleset.id === "kickbase_actions") return Math.round(value).toLocaleString();
  if (ruleset.id === "mpg_notes" || ruleset.id === "fantavoto") return number(value, 2);
  return number(value, 1);
}

function fdrTone(avg) {
  if (avg == null) return undefined;
  if (avg <= 2.3) return "pos";
  if (avg >= 3.6) return "neg";
  return undefined;
}

export default function FantasyPlannerPane({
  planner,
  ruleset,
  flagsOnly = false,
  onToggleFlagsOnly,
  href,
  t,
}) {
  if (!planner) return null;
  const { captainPicks, benchOrder, rows, differentials, hasFixtures, starterFlags } = planner;
  const visibleRows = flagsOnly ? rows.filter((r) => r.hasFlag) : rows;
  const benchGk = benchOrder.find((p) => p.position === "G") || null;
  const benchOutfield = benchOrder.filter((p) => p.position !== "G");
  const maxFixtures = Math.max(0, ...rows.map((r) => r.nextFixtures.length));
  const fixtureCols = Math.min(5, Math.max(maxFixtures, hasFixtures ? 4 : 0));

  return (
    <div className="fc-pane">
      {/* Captaincy Advisor (Top 3 ranked cards) */}
      {captainPicks.length > 0 && (
        <section className="fc-panel">
          <div className="fc-head">
            <h3>{t("fantasyClub.planner.captainTitle")}</h3>
            {benchOrder.length > 0 && (
              <div className="fc-end fc-cell">
                <span className="fc-label">{t("fantasyClub.planner.benchTitle")}</span>
                {benchGk && (
                  <span className="fc-pill" title={benchGk.name}>
                    {t("positions.G")} · {benchGk.name.split(" ").slice(-1)[0]}
                  </span>
                )}
                <ol className="fc-bench">
                  {benchOutfield.map((b) => (
                    <li key={b.playerId || b.name}>
                      <span className="fc-pill" title={b.name}>
                        {b.name.split(" ").slice(-1)[0]}
                      </span>
                    </li>
                  ))}
                </ol>
              </div>
            )}
          </div>

          <div className="fc-caps">
            {captainPicks.map((cap) => {
              const fx = cap.nextFixture;
              return (
                <article key={cap.playerId || cap.name} className="fc-cap" data-rank={cap.rank}>
                  <Media name={cap.name} url={cap.imageUrl} className="fc-av fc-av--lg" />
                  <div className="fc-who">
                    <b>
                      {cap.rank === 1 && <Crown size={13} strokeWidth={2.2} style={{ marginRight: 5 }} aria-hidden="true" />}
                      {cap.playerId ? (
                        <Link prefetch={false} className="fc-link" href={href("/joueurs/", { id: cap.playerId, q: "" })}>
                          {cap.name}
                        </Link>
                      ) : (
                        cap.name
                      )}
                    </b>
                    <small>
                      {cap.clubName || "—"} · {cap.position ? t(`positions.${cap.position === "F" ? "A" : cap.position}`) : "—"}
                    </small>
                  </div>
                  <div className="fc-cap__xp">
                    {fmtScore(cap.captainProjected, ruleset)}
                    <small>
                      {fmtScore(cap.nextGwProjected, ruleset)}
                      {ruleset.captainMultiplier > 1 ? ` × ${ruleset.captainMultiplier}` : ` ${ruleset.unit}`}
                    </small>
                  </div>
                  <div className="fc-cap__meta">
                    {fx && (
                      <span className="fc-pill fc-fdr" data-fdr={fx.fdr} title={fx.opponentName}>
                        {fx.opponentShort} ({fx.isHome ? "H" : "A"})
                      </span>
                    )}
                    {fx?.winProb != null && (
                      <span className="fc-pill fc-pill--mono">
                        {Math.round(fx.winProb * 100)}% {t("common.win")}
                      </span>
                    )}
                    {cap.ownership != null && (
                      <span className="fc-pill" data-tone={cap.isDifferential ? "accent" : undefined}>
                        <Radar size={11} aria-hidden="true" />
                        {number(cap.ownership, 1)}%
                      </span>
                    )}
                  </div>
                </article>
              );
            })}
          </div>
        </section>
      )}

      {/* 2-Column Split: Elo FDR Matrix (1.7fr) + Differential Radar (1fr) */}
      <div className="fc-cols">
        <section className="fc-panel">
          <div className="fc-head">
            <h3>{t("fantasyClub.planner.fdrTitle")}</h3>
            <small>{t("fantasyClub.planner.fdrLegend")}</small>
            {starterFlags.length > 0 && onToggleFlagsOnly && (
              <button
                type="button"
                className="fc-btn fc-btn--sm fc-end"
                aria-pressed={flagsOnly}
                onClick={() => onToggleFlagsOnly(!flagsOnly)}
              >
                <ShieldAlert size={13} aria-hidden="true" />
                <span>{t("fantasyClub.deadline.flags", { count: starterFlags.length })}</span>
              </button>
            )}
          </div>

          {!hasFixtures && !visibleRows.length ? (
            <p className="fc-muted">{t("fantasyClub.planner.noFixtures")}</p>
          ) : (
            <div className="fc-scroll">
              <table className="fc-table fc-table--compact fc-table--sticky">
                <thead>
                  <tr>
                    <th scope="col">{t("home.colPlayer")}</th>
                    {Array.from({ length: fixtureCols }, (_, i) => (
                      <th scope="col" key={i}>
                        +{i + 1}
                      </th>
                    ))}
                    {fixtureCols > 0 && (
                      <th scope="col" className="is-num">
                        {t("fantasyClub.planner.avgFdr")}
                      </th>
                    )}
                    <th scope="col" className="is-num">
                      {t("fantasyClub.planner.nextProj")}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {visibleRows.map((row, idx) => (
                    <tr key={row.playerId || `${row.name}-${idx}`} data-out={row.isBench ? "" : undefined}>
                      <td>
                        <span className="fc-cell">
                          <Media name={row.name} url={row.imageUrl} className="fc-av" />
                          <span className="fc-who">
                            <b>
                              {row.playerId ? (
                                <Link prefetch={false} className="fc-link" href={href("/joueurs/", { id: row.playerId, q: "" })}>
                                  {row.name}
                                </Link>
                              ) : (
                                row.name
                              )}
                            </b>
                            <small>
                              {row.position ? t(`positions.${row.position === "F" ? "A" : row.position}`) : "—"} · {row.clubName || "—"}
                              {row.ownership != null ? ` · ${number(row.ownership, 1)}%` : ""}
                            </small>
                          </span>
                          {(row.availability === "i" || row.availability === "s" || row.availability === "u") ? (
                            <span className="fc-pill" data-tone="neg" title={row.news || undefined}>
                              {t("fantasyClub.planner.availOut")}
                            </span>
                          ) : row.chanceOfPlaying != null && row.chanceOfPlaying < 100 ? (
                            <span className="fc-pill" data-tone="warn" title={row.news || undefined}>
                              {t("fantasyClub.planner.availDoubt", { pct: row.chanceOfPlaying })}
                            </span>
                          ) : row.lowMinutesRisk ? (
                            <span className="fc-pill" data-tone="warn" title={`${Math.round(row.avgMinutes)}′`}>
                              <RotateCw size={11} aria-hidden="true" />
                              {Math.round(row.avgMinutes)}′
                            </span>
                          ) : null}
                        </span>
                      </td>
                      {Array.from({ length: fixtureCols }, (_, i) => {
                        const fx = row.nextFixtures[i];
                        return (
                          <td key={i}>
                            {fx ? (
                              <span
                                className="fc-pill fc-fdr"
                                data-fdr={fx.fdr}
                                title={`${fx.opponentName} (${fx.isHome ? "H" : "A"}) · FDR ${fx.fdr}/5`}
                              >
                                {fx.opponentShort} ({fx.isHome ? "H" : "A"})
                              </span>
                            ) : (
                              <span className="fc-pill fc-fdr" data-fdr="0">
                                —
                              </span>
                            )}
                          </td>
                        );
                      })}
                      {fixtureCols > 0 && (
                        <td className="is-num">
                          <span className="fc-num" data-tone={fdrTone(row.avgFdr)}>
                            {row.avgFdr != null ? number(row.avgFdr, 1) : "—"}
                          </span>
                        </td>
                      )}
                      <td className="is-num">
                        <span className="fc-num">{fmtScore(row.nextGwProjected, ruleset)}</span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        {/* Differential Radar (<15% ownership) */}
        <section className="fc-panel">
          <div className="fc-head">
            <h3>{t("fantasyClub.planner.diffTitle")}</h3>
          </div>
          {differentials.length === 0 ? (
            <p className="fc-muted">{t("fantasyClub.upgrade.empty")}</p>
          ) : (
            <ul className="fc-list">
              {differentials.map((d) => (
                <li key={d.playerId}>
                  <Media name={d.name} url={d.imageUrl} className="fc-av" />
                  <span className="fc-who">
                    <b>
                      <Link prefetch={false} className="fc-link" href={href("/joueurs/", { id: d.playerId, q: "" })}>
                        {d.name}
                      </Link>
                    </b>
                    <small>
                      {d.clubName}
                      {d.price != null ? ` · ${number(d.price, 1)}` : ""}
                      {d.nextFixture ? ` · ${d.nextFixture.opponentShort} (${d.nextFixture.isHome ? "H" : "A"})` : ""}
                    </small>
                  </span>
                  {d.ownership != null && (
                    <span className="fc-cell fc-hide-sm" title={`${number(d.ownership, 1)}%`}>
                      <i className="fc-meter" style={{ "--v": `${Math.min(100, Math.round(d.ownership))}%` }} />
                      <span className="fc-pill fc-pill--mono" data-tone="accent">
                        {number(d.ownership, 1)}%
                      </span>
                    </span>
                  )}
                  {d.vegaScore != null && <Grade value={d.vegaScore} title={t("players.scoreTitle")} />}
                  <b className="fc-pts">{fmtScore(d.expectedPerMatch, ruleset)}</b>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </div>
  );
}
