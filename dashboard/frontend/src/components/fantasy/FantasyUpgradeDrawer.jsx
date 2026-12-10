"use client";
/**
 * Feature #4 — Transfer / Waiver Upgrade Finder Drawer:
 * Opens inline beneath any row in the Squad table (or as a mobile bottom sheet <= 640px)
 * comparing the outgoing player against the Top 5 same-position, same-league replacements
 * ranked by expected fantasy pts (xPts), next-4 Vega Elo FDR, value/price, and ownership.
 */
import React, { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { ArrowLeftRight, ArrowUpRight, Loader2, X } from "lucide-react";
import { number } from "../../services/format.js";
import { Grade, Media } from "../UI.jsx";

function fmtVal(value, ruleset) {
  if (value == null) return "—";
  if (ruleset.id === "kickbase_actions") return Math.round(value).toLocaleString();
  if (ruleset.id === "mpg_notes" || ruleset.id === "fantavoto") return number(value, 2);
  return number(value, 1);
}

export default function FantasyUpgradeDrawer({
  outgoing,
  upgrades = [],
  loading = false,
  ruleset,
  colSpan = 9,
  href,
  onClose,
  t,
}) {
  const [sortMode, setSortMode] = useState("xpts");

  useEffect(() => {
    const onKey = (e) => {
      if (e.key === "Escape") onClose?.();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const sorted = useMemo(() => {
    const list = [...upgrades];
    list.sort((a, b) => {
      if (sortMode === "fdr") return (a.avgFdr ?? 9) - (b.avgFdr ?? 9);
      if (sortMode === "value") return (b.valuePerCost ?? -1) - (a.valuePerCost ?? -1);
      if (sortMode === "own") return (a.ownership ?? 101) - (b.ownership ?? 101);
      return (b.expectedPerMatch ?? -1) - (a.expectedPerMatch ?? -1);
    });
    return list;
  }, [upgrades, sortMode]);

  if (!outgoing) return null;

  return (
    <tr className="fc-drawer-row">
      <td colSpan={colSpan}>
        <div className="fc-scrim" onClick={onClose} aria-hidden="true" />
        <div
          className="fc-drawer"
          data-sheet=""
          role="dialog"
          aria-label={t("fantasyClub.upgrade.title", { name: outgoing.name })}
        >
          <header className="fc-drawer__head">
            <ArrowLeftRight size={15} strokeWidth={2} aria-hidden="true" />
            <span className="fc-who">
              <b>{t("fantasyClub.upgrade.title", { name: outgoing.name })}</b>
              <small>
                {outgoing.position} · {outgoing.clubName || "—"}
                {outgoing.price != null ? ` · ${number(outgoing.price, 1)}` : ""}
                {outgoing.expectedPerMatch != null
                  ? ` · ${fmtVal(outgoing.expectedPerMatch, ruleset)} ${ruleset.unit}`
                  : ""}
              </small>
            </span>

            <div className="fc-tabs fc-tabs--sm fc-end" role="tablist">
              {[
                ["xpts", "xPts"],
                ["fdr", "FDR"],
                ["value", t("fantasyClub.upgrade.valueCol")],
                ["own", t("fantasyClub.planner.ownCol")],
              ].map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  role="tab"
                  className="fc-tab"
                  aria-selected={sortMode === id}
                  onClick={() => setSortMode(id)}
                >
                  {label}
                </button>
              ))}
            </div>

            <button
              type="button"
              className="fc-btn fc-btn--icon"
              aria-label={t("ui.close")}
              onClick={onClose}
            >
              <X size={14} aria-hidden="true" />
            </button>
          </header>

          <div className="fc-drawer__body">
            {loading ? (
              <p className="fantasy-standings-loading">
                <Loader2 size={14} className="account-spin" aria-hidden="true" />
                <span>{t("fantasyClub.upgrade.loading")}</span>
              </p>
            ) : sorted.length === 0 ? (
              <p className="fc-muted">{t("fantasyClub.upgrade.empty")}</p>
            ) : (
              <div className="fc-scroll">
                <table className="fc-table fc-table--compact fc-table--sticky">
                  <thead>
                    <tr>
                      <th scope="col">{t("home.colPlayer")}</th>
                      <th scope="col" className="is-num">
                        {t("fantasyClub.colExpected")}
                      </th>
                      <th scope="col">FDR ×4</th>
                      <th scope="col" className="is-num">
                        {t("fantasyClub.upgrade.valueCol")}
                      </th>
                      <th scope="col">{t("fantasyClub.planner.ownCol")}</th>
                      <th scope="col">{t("players.colVegaScore")}</th>
                      <th scope="col" aria-label={t("fantasyClub.upgrade.action")} />
                    </tr>
                  </thead>
                  <tbody>
                    <tr data-out="">
                      <td>
                        <span className="fc-cell">
                          <Media name={outgoing.name} url={outgoing.imageUrl} className="fc-av" />
                          <span className="fc-who">
                            <b>{outgoing.name}</b>
                            <small>{t("fantasyClub.upgrade.outgoing")}</small>
                          </span>
                        </span>
                      </td>
                      <td className="is-num">{fmtVal(outgoing.expectedPerMatch, ruleset)}</td>
                      <td>—</td>
                      <td className="is-num">{outgoing.price != null ? number(outgoing.price, 1) : "—"}</td>
                      <td>{outgoing.ownership != null ? `${number(outgoing.ownership, 1)}%` : "—"}</td>
                      <td>
                        {outgoing.vegaScore != null ? (
                          <Grade value={outgoing.vegaScore} title={t("players.scoreTitle")} />
                        ) : (
                          "—"
                        )}
                      </td>
                      <td />
                    </tr>

                    {sorted.map((cand) => {
                      const delta = cand.xPtsDelta;
                      return (
                        <tr key={cand.playerId}>
                          <td>
                            <span className="fc-cell">
                              <Media name={cand.name} url={cand.imageUrl} className="fc-av" />
                              <span className="fc-who">
                                <b>{cand.name}</b>
                                <small>
                                  {cand.clubName}
                                  {cand.price != null ? ` · ${number(cand.price, 1)}` : ""}
                                </small>
                              </span>
                            </span>
                          </td>
                          <td className="is-num">
                            <span className="fc-cell fc-cell--end">
                              <strong>{fmtVal(cand.expectedPerMatch, ruleset)}</strong>
                              {delta != null && Math.abs(delta) >= 0.1 && (
                                <span
                                  className="fc-pill fc-pill--mono"
                                  data-tone={delta > 0 ? "pos" : "neg"}
                                >
                                  {delta > 0 ? "+" : ""}
                                  {number(delta, 1)}
                                </span>
                              )}
                            </span>
                          </td>
                          <td>
                            <span className="fc-heat">
                              {cand.nextFixtures.length > 0 ? (
                                cand.nextFixtures.slice(0, 4).map((fx, i) => (
                                  <i
                                    key={i}
                                    className="fc-pill fc-fdr fc-fdr--xs"
                                    data-fdr={fx.fdr}
                                    title={`${fx.opponentName} (${fx.isHome ? "H" : "A"}) · FDR ${fx.fdr}`}
                                  />
                                ))
                              ) : (
                                <span className="fc-muted">—</span>
                              )}
                            </span>
                          </td>
                          <td className="is-num">
                            {cand.valuePerCost != null ? number(cand.valuePerCost, 2) : "—"}
                          </td>
                          <td>
                            {cand.ownership != null ? (
                              <span className="fc-cell">
                                <i
                                  className="fc-meter"
                                  style={{ "--v": `${Math.min(100, Math.round(cand.ownership))}%` }}
                                />
                                <span>{number(cand.ownership, 1)}%</span>
                              </span>
                            ) : (
                              "—"
                            )}
                          </td>
                          <td>
                            {cand.vegaScore != null ? (
                              <Grade value={cand.vegaScore} title={t("players.scoreTitle")} />
                            ) : (
                              "—"
                            )}
                          </td>
                          <td>
                            <Link
                              prefetch={false}
                              className="fc-btn fc-btn--icon"
                              href={href("/joueurs/", { id: cand.playerId, q: "" })}
                              aria-label={cand.name}
                            >
                              <ArrowUpRight size={14} aria-hidden="true" />
                            </Link>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      </td>
    </tr>
  );
}
