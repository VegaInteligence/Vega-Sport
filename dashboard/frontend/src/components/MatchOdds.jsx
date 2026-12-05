"use client";
import React from "react";
import { Card } from "./UI.jsx";
import { isUpcomingForOdds, oddsText, share, useMatchOdds } from "../services/forecasts.js";
import { Term } from "./Hint.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";

/**
 * A coming match's odds: each licensed bookmaker's full-time result prices (1 · N · 2), the
 * best of each, and Vega's own forecast as fair odds (1 / chance) beside the market's chances.
 * French law asks every page that shows gambling operators' offers to carry the prevention
 * message below.
 */
export default function MatchOdds({ match }) {
  const { td } = useI18n();
  const odds = useMatchOdds(match?.id, isUpcomingForOdds(match));
  if (!odds?.bookmakers?.length) return null;
  const sides = ["home", "draw", "away"];
  const label = { home: "1", draw: td("match.oddsDrawShort"), away: "2" };
  return (
    <Card title={td("match.oddsTitle")}>
      <p className="card-note">{td("match.oddsNote")}</p>
      <div className="table-scroll">
        <table className="data-table match-odds-table">
          <thead>
            <tr>
              <th scope="col"><Term label="Opérateur">{td("match.oddsOperator")}</Term></th>
              {sides.map((side) => (
                <th key={side} scope="col">
                  {label[side]}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {odds.bookmakers.map((b) => (
              <tr key={b.key}>
                <th scope="row">{b.name}</th>
                {sides.map((side) => (
                  <td key={side} data-best={b[side] === odds.best[side] || undefined} title={td("match.oddsOpening", { value: oddsText(b.opening[side]) })}>
                    {oddsText(b[side])}
                  </td>
                ))}
              </tr>
            ))}
            {odds.vega && (
              <tr className="match-odds-vega">
                <th scope="row">
                  <Term label="Vega (cote juste)">{td("match.oddsVegaFair")}</Term>
                </th>
                {sides.map((side) => (
                  <td key={side} title={td("match.oddsCompareTitle", { vega: share(odds.vega[side]), market: share(odds.market[side]) })}>
                    {oddsText(odds.vega.fair[side])}
                  </td>
                ))}
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <p className="match-forecast-note">
        {td("match.oddsMarketNote", {
          home: share(odds.market.home),
          draw: share(odds.market.draw),
          away: share(odds.market.away),
        })}
      </p>
      <p className="match-odds-warning">{td("match.oddsWarning")}</p>
    </Card>
  );
}
