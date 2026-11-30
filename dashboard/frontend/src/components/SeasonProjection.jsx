"use client";
import React from "react";
import { Media } from "./UI.jsx";
import { number } from "../services/format.js";
import { knockoutRows, projectionRows, share } from "../services/forecasts.js";
import { ZONES, leaguePhaseZones, leagueZones, tableZones } from "../services/standings-zones.js";
import { useEuropeanPlaces, ZoneLegend } from "./CompetitionStandings.jsx";
import { Term } from "./Hint.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatOrdinal } from "../i18n/engine.js";
import { localizeRoundLabel } from "../i18n/details-client.js";

// A UEFA cup's columns (122): the league phase's three outcomes, then each knockout round.
const PHASE = [
  ["top8", "Top 8", null, "comp.proj.top8Title", "ko"],
  ["playoff", "Barrages", "comp.proj.playoffRange", "comp.proj.playoffTitle", "po"],
  ["out", "Éliminé", "comp.proj.outRange", "comp.proj.outTitle", "out"],
];
const ROUNDS = [
  ["r16", "8es", "comp.round.r16Short", "comp.proj.r16Title"],
  ["qf", "Quarts", "comp.round.qfShort", "comp.proj.qfTitle"],
  ["sf", "Demies", "comp.round.sfShort", "comp.proj.sfTitle"],
  ["final", "Finale", "comp.round.final", "comp.proj.finalTitle"],
  ["win", "Vainqueur", "comp.round.winner", "comp.proj.winTitle"],
];

/** A share as a cell shaded by its size. */
export function Heat({ value, tone, first }) {
  return (
    <td className="projection-heat" data-tone={tone} data-first={first || undefined} style={{ "--p": value }}>
      <span>{share(value)}</span>
    </td>
  );
}

/** A league's share as a pill shaded by its size (§ 83): title and top four in the accent, the bottom three in red. */
function Share({ value, tone }) {
  return (
    <td className="projection-share">
      <span data-tone={tone} style={{ "--p": Number.isFinite(value) ? value : 0 }}>
        {share(value)}
      </span>
    </td>
  );
}

/** A domestic cup replayed from its round in play (124): each club's Elo and opponent, then its chance of each later round. */
function KnockoutProjection({ projection }) {
  const { t, td, locale } = useI18n();
  const { rows, current, rounds } = knockoutRows(projection);
  if (!rows.length || !current) return null;
  return (
    <div className="season-projection-view">
      <div className="table-scroll standings-scroll" role="region" aria-label={td("comp.proj.cupAria")} tabIndex={0}>
        <table className="data-table standings-table season-projection">
          <caption className="sr-only">{td("comp.proj.cupCaption")}</caption>
          <thead>
            <tr>
              <th scope="col">#</th>
              <th scope="col"><Term label="Équipe">{t("report.teamCol")}</Term></th>
              <th scope="col" title={td("comp.proj.clubStrengthTitle")}><Term label="Elo">Elo</Term></th>
              <th scope="col" className="projection-group projection-opponent" data-first title={td("comp.proj.drawnOpponentTitle")}>{localizeRoundLabel(current.label, td, locale)}</th>
              {rounds.map((round, i) => (
                <th key={round.key} scope="col" className="projection-group" data-first={i === 0 || undefined}
                  title={round.key === "win" ? td("comp.proj.cupWinTitle") : td("comp.proj.cupReachTitle")}>
                  {localizeRoundLabel(round.label, td, locale)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={row.id}>
                <td>{index + 1}</td>
                <th scope="row">
                  <span className="standings-team">
                    <Media name={row.name} url={row.imageUrl} /> <span>{row.name}</span>
                  </span>
                </th>
                <td>{row.elo == null ? "—" : number(row.elo)}</td>
                <td className="projection-opponent" data-first>
                  {row.opponent ? <>{row.opponent.name} <small>{row.opponent.home ? td("match.homeShort").toLowerCase() : td("match.awayShort").toLowerCase()}</small></> : "—"}
                </td>
                {rounds.map((round, i) => (
                  <Heat key={round.key} value={row.stages[round.key]} tone="round" first={i === 0} />
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="standings-note">
        {td("comp.proj.cupNote", { replays: number(projection.model?.replays || 0) })}
      </p>
    </div>
  );
}

/**
 * A league replayed to its end: each club's points now and projected, and its chances. Each
 * row wears the zone of its projected place (Europe, promotion, relegation), as the table does.
 * A UEFA cup's league phase is replayed with its bracket: the chance of each stage.
 */
export default function SeasonProjection({ projection, competition, season }) {
  if (projection?.format === "knockout") return <KnockoutProjection projection={projection} />;
  return <LeagueProjection projection={projection} competition={competition} season={season} />;
}

function LeagueProjection({ projection, competition, season }) {
  const { t, td, lang } = useI18n();
  const rows = projectionRows(projection);
  const places = useEuropeanPlaces(competition, season);
  if (!rows.length) return null;
  const cup = rows.some((row) => row.stages);
  const zones = cup
    ? leaguePhaseZones(rows.length)
    : tableZones(rows.length, {
        european: places.places,
        league: leagueZones(competition?.id, rows.length),
      });
  const relegation = !cup && rows.some((row) => row.bottomThree !== null);
  const coming = !cup && rows.some((row) => row.next);
  const phaseLabel = (key, fallback) =>
    key === "playoff" ? td("comp.round.playoffs") : key === "out" ? td("comp.proj.outLabel") : fallback;
  const zoneTitle = (zoneKey) => {
    if (!zoneKey) return undefined;
    const trKey = `competitions.zone.${zoneKey}`;
    const localized = t(trKey);
    return localized !== trKey ? localized : ZONES[zoneKey]?.label;
  };
  return (
    <div className="season-projection-view">
      <div className="table-scroll standings-scroll" role="region" aria-label={td("comp.proj.leagueAria")} tabIndex={0}>
        <table className="data-table standings-table season-projection">
          <caption className="sr-only">{td("comp.proj.leagueCaption")}</caption>
          <thead>
            <tr>
              <th scope="col">#</th>
              <th scope="col"><Term label="Équipe">{t("report.teamCol")}</Term></th>
              <th scope="col" title={td("comp.nations.currentPointsTitle")}><Term label="Pts">{t("competitions.colPts")}</Term></th>
              <th scope="col" title={t("home.matchesPlayed")}><Term label="J">{t("competitions.colPlayed")}</Term></th>
              <th scope="col" title={td("comp.proj.projectedPtsTitle")}><Term label="Pts projetés">{td("comp.proj.projectedPts")}</Term></th>
              {cup ? (
                <>
                  {PHASE.map(([key, canonical, rangeKey, titleKey], i) => (
                    <th key={key} scope="col" title={td(titleKey)} className="projection-group" data-first={i === 0 || undefined}>
                      <Term label={canonical}>{phaseLabel(key, canonical)}</Term>
                      {rangeKey && <small>{td(rangeKey)}</small>}
                    </th>
                  ))}
                  {ROUNDS.map(([key, canonical, labelKey, titleKey], i) => (
                    <th key={key} scope="col" title={td(titleKey)} className="projection-group" data-first={i === 0 || undefined}>
                      <Term label={canonical}>{td(labelKey)}</Term>
                    </th>
                  ))}
                </>
              ) : (
                <>
                  <th scope="col" title={td("comp.proj.titleColTitle")}><Term label="Titre">{td("comp.proj.titleCol")}</Term></th>
                  <th scope="col" title={td("comp.proj.top4Title")}><Term label="4 premiers">{td("match.preview.top4")}</Term></th>
                </>
              )}
              {relegation && (
                <th scope="col" title={td("comp.proj.bottom3Title")}><Term label="3 derniers">{td("match.preview.bottom3")}</Term></th>
              )}
              {coming && (
                <th scope="col">
                  <Term label="Adv. à venir">{td("comp.proj.nextOppCol")}</Term>
                </th>
              )}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr
                key={row.id}
                data-zone={zones[index] || undefined}
                title={zoneTitle(zones[index])}
              >
                <td>{index + 1}</td>
                <th scope="row">
                  <span className="standings-team">
                    <Media name={row.name} url={row.imageUrl} /> <span>{row.name}</span>
                  </span>
                </th>
                <td className="standings-points">{row.points}</td>
                <td>{row.played}</td>
                <td>{number(Math.round(row.projectedPoints))}</td>
                {cup ? (
                  <>
                    {PHASE.map(([key, , , , tone], i) => (
                      <Heat key={key} value={row.stages[key]} tone={tone} first={i === 0} />
                    ))}
                    {ROUNDS.map(([key], i) => (
                      <Heat key={key} value={row.stages[key]} tone="round" first={i === 0} />
                    ))}
                  </>
                ) : (
                  <>
                    <Share value={row.title} />
                    <Share value={row.topFour} />
                  </>
                )}
                {relegation && <Share value={row.bottomThree} tone="out" />}
                {coming && (
                  <td
                    title={
                      row.next
                        ? td("comp.proj.nextOppTooltip", {
                            matches: row.next.matches,
                            home: row.next.home,
                            xpts: number(row.next.expectedPoints, 1),
                          })
                        : undefined
                    }
                  >
                    {row.next
                      ? `${number(row.next.opponentLevel)}${row.next.rank ? ` (${formatOrdinal(row.next.rank, lang)})` : ""}`
                      : "—"}
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <ZoneLegend zones={zones} places={places} />
      <p className="standings-note">
        {td("comp.proj.leagueNote", { replays: number(projection.model?.replays || 0) })}
        {cup && ` ${td("comp.proj.cupPhaseNote")}`}
        {coming && ` ${td("comp.proj.comingNote")}`}
      </p>
    </div>
  );
}
