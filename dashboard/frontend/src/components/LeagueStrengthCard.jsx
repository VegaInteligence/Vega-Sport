"use client";
import React from "react";
import { Card } from "./UI.jsx";
import { Term } from "./Hint.jsx";
import { number } from "../services/format.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatOrdinal } from "../i18n/engine.js";
import { localizeCountry } from "../i18n/countries.js";

const signed = (value) => {
  const rounded = Math.round(value);
  return rounded > 0 ? `+${rounded}` : rounded < 0 ? `−${Math.abs(rounded)}` : "=";
};

// Two leagues may share a name (Serie A in Italy and in Brazil): a neighbour is named with its country.
const named = (league, lang) => {
  const country = league.country ? localizeCountry(league.country, lang) : "";
  return country ? `${league.name} (${country})` : league.name;
};

// Seasons shown under the level: the column beside the table stays shorter than it.
const SEASONS_SHOWN = 3;

/** What the level is, said by the title's « i » rather than in paragraphs under the card. */
function levelHint(strength, td) {
  const parts = [td("comp.strength.hintBase")];
  if (strength.score != null) parts.push(td("comp.strength.hintScore"));
  if (strength.margin != null && !strength.provisional)
    parts.push(td("comp.strength.hintMargin", { margin: number(strength.margin) }));
  return parts.join(" ");
}

/** A league's level on the scale common to the leagues, with its last seasons and its neighbours. */
export default function LeagueStrengthCard({ strength }) {
  const { td, lang } = useI18n();
  if (!strength) return null;
  return (
    <Card
      title={<Term label="Niveau du championnat" hint={strength.onScale ? levelHint(strength, td) : undefined}>{td("comp.strength.title")}</Term>}
      className="competition-highlights-card competition-level"
    >
      {strength.onScale ? (
        <>
          <p className="competition-level-value">
            <strong>{strength.score != null ? number(Math.round(strength.score)) : number(Math.round(strength.level))}</strong>
            <span>
              {strength.score != null && td("comp.strength.scoreLine", { level: number(Math.round(strength.level)) })}
              {td("comp.strength.rankOf", { ordinal: formatOrdinal(strength.rank, lang), total: number(strength.of) })}
            </span>
          </p>
          {strength.history.length > 0 && (
            <ul className="competition-level-rows" aria-label={td("comp.strength.bySeasonAria")}>
              {strength.history.slice(0, SEASONS_SHOWN).map((row) => (
                <li key={row.season}>
                  <span>{row.season}</span>
                  <span>
                    {number(Math.round(row.level))}
                    {row.change !== null && <small>{signed(row.change)}</small>}
                  </span>
                </li>
              ))}
            </ul>
          )}
          {(strength.above || strength.below) && (
            <ul className="competition-level-rows competition-level-neighbours" aria-label={td("comp.strength.neighboursAria")}>
              {strength.above && (
                <li>
                  <span>{td("comp.strength.ahead", { name: named(strength.above, lang) })}</span>
                  <span>{number(Math.round(strength.above.level))}</span>
                </li>
              )}
              {strength.below && (
                <li>
                  <span>{td("comp.strength.behind", { name: named(strength.below, lang) })}</span>
                  <span>{number(Math.round(strength.below.level))}</span>
                </li>
              )}
            </ul>
          )}
          {strength.provisional && (
            <p className="competition-highlights-caption">
              {td("comp.strength.provisional", {
                margin: strength.margin != null ? td("comp.strength.provisionalMargin", { margin: number(strength.margin) }) : "",
              })}
            </p>
          )}
        </>
      ) : (
        <p className="competition-highlights-empty">
          {strength.women ? td("comp.strength.womenEmpty") : td("comp.strength.fewMatchesEmpty")}
        </p>
      )}
    </Card>
  );
}
