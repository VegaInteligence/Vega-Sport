"use client";
import { currentPlayerSeason } from "../services/actor-reads.js";
import React, { useMemo } from "react";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { useResource } from "../services/resources.js";
import { hasBoundedSearch } from "../services/global-search-client.js";
import {
  loadPlayerHistory,
  playerHistoryKey,
} from "../services/scouting-history.js";
import { playerTeamSeasons } from "../services/player-team-seasons.js";
import { playerContractFact } from "../services/player-bio.js";
import { nationalTeamName } from "../services/national-flags.js";
import { seasonMetric } from "../services/season-player.js";
import {
  loadPlayerMarketValues,
  MARKET_VALUES_UNSERVED,
  playerMarketValuesKey,
  servesMarketValues,
} from "../services/player-market-values.js";
import {
  loadPlayerTransfers,
  playerTransfersKey,
} from "../services/player-transfers.js";
import { AsyncState, Media } from "./UI.jsx";
import NationalFlag from "./NationalFlag.jsx";
import PlayerMarketValueCard from "./PlayerMarketValueCard.jsx";
import { PlayerInjuries, VegaIndexHistory } from "./PlayerCareerCards.jsx";
import { matchGrade10 } from "../services/grades.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeCountry } from "../i18n/countries.js";
import {
  formatLocalizedNumber,
  localizeContractSummary,
  localizeMarketValuation,
} from "../i18n/details-client.js";
import s from "./PlayerScout.module.css";
import { Term } from "./Hint.jsx";

const total = (profile, key) => {
  const metric = seasonMetric(profile, key, "total");
  return metric.count ? metric.value : null;
};

function sumRows(rows) {
  const goals = rows.map((row) => total(row.profile, "goals"));
  const assists = rows.map((row) => total(row.profile, "assists"));
  return {
    matches: rows.reduce((sum, row) => sum + row.profile.matches, 0),
    minutes: rows.reduce((sum, row) => sum + row.profile.minutes, 0),
    goals: goals.some((v) => v != null)
      ? goals.reduce((sum, v) => sum + (v || 0), 0)
      : null,
    assists: assists.some((v) => v != null)
      ? assists.reduce((sum, v) => sum + (v || 0), 0)
      : null,
  };
}

/** « Carrière et marché » of mock-up C: career figures from every collected
 *  season, market and injury blocks as labelled placeholders. */
export default function PlayerScoutCareer({
  id,
  record,
  team,
  season,
  children,
}) {
  const f = useFootballData();
  const { t, td, lang, locale } = useI18n();
  const show = (value, decimals = 0) =>
    value == null ? "—" : formatLocalizedNumber(value, decimals, locale);
  const marketServed = servesMarketValues(f.manifest);
  const marketRead = useResource(
    playerMarketValuesKey(id),
    ({ signal }) => loadPlayerMarketValues(id, { signal }),
    Boolean(id) && marketServed,
  );
  const market = marketServed ? marketRead : MARKET_VALUES_UNSERVED;
  const values = market.value?.history || [];
  // The clubs he joined, drawn on the value curve: asked for with the values.
  const transfers = useResource(
    playerTransfersKey(id),
    ({ signal }) => loadPlayerTransfers(id, { signal }),
    Boolean(id) && marketServed,
  );
  const valuation = localizeMarketValuation(values, record, locale, td);
  // The same key as the rail's history: the same loader, the page's season taken as it is (GH129).
  const history = useResource(playerHistoryKey(f.manifest, id), ({ signal }) =>
    loadPlayerHistory(f.manifest, id, { signal, cachedSeason: (value) => currentPlayerSeason(f, id, value) }),
  );
  const seasons = useMemo(
    () =>
      playerTeamSeasons(history.value ?? []).sort(
        (a, b) =>
          b.season.localeCompare(a.season) ||
          (a.kind === "selection") - (b.kind === "selection"),
      ),
    [history.value],
  );
  const clubs = seasons.filter((row) => row.kind !== "selection");
  const selections = seasons.filter((row) => row.kind === "selection");
  const clubTotals = sumRows(clubs);
  const selectionTotals = sumRows(selections);
  const contract = playerContractFact(record);
  const contractSummary = localizeContractSummary(contract, td, locale);
  const kpis = [
    ["club", "Club actuel", td("player.career.currentClub"), team?.name || "—"],
    ["contract", "Fin de contrat", td("player.bio.contract"), contractSummary || "—"],
    ["market", "Valeur marchande", td("player.tile.marketValue"), valuation?.amount || "—", true],
    ["matches", "Matchs en club", td("player.career.clubMatches"), show(clubTotals.matches)],
    ["minutes", "Minutes en club", td("player.career.clubMinutes"), show(clubTotals.minutes)],
    [
      "ga",
      "Buts · PD",
      td("player.rail.goalsAssists"),
      td("player.career.goalsAstSummary", {
        goals: show(clubTotals.goals),
        assists: show(clubTotals.assists),
      }),
    ],
    [
      "sel",
      "Sélection",
      td("player.bio.selection"),
      selections.length
        ? td("player.career.selectionSummary", {
            caps: show(selectionTotals.matches),
            goals: show(selectionTotals.goals),
          })
        : "—",
    ],
  ];
  return (
    <div className={s.overview}>
      <div className={`${s.block} ${s.stack}`}>
        <div className={s.kpiStrip}>
          {kpis.map(([key, termLabel, label, value, accent]) => (
            <div key={key}>
              <span>
                <Term label={termLabel}>{label}</Term>
              </span>
              <strong className={accent ? s.kpiAccent : undefined}>
                {(
                  key === "market"
                    ? market.loading && !valuation
                    : history.loading && key !== "club" && key !== "contract"
                )
                  ? "…"
                  : value}
              </strong>
            </div>
          ))}
        </div>
      </div>
      <div className={`${s.block} ${s.careerCharts}`}>
        <VegaIndexHistory id={id} />
        <PlayerMarketValueCard
          key={id}
          values={values}
          transfers={transfers.value}
          transfersPending={transfers.loading}
          loading={market.loading}
          error={market.error}
          teams={[team, ...clubs.map((row) => row.teamInfo)].filter(Boolean)}
          lookupSeason={
            !history.loading && hasBoundedSearch(f.manifest) ? season : null
          }
        />
      </div>
      <section className={s.block}>
        <div className={s.sectionHead}>
          <div>
            <h2>{td("player.career.seasonBySeason")}</h2>
            <p>{td("player.career.seasonBySeasonSub")}</p>
          </div>
        </div>
        <AsyncState resource={history}>
          {() =>
            seasons.length ? (
              <div className={s.tableCard}>
                <div className="table-scroll">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th><Term label="Saison">{t("home.seasonLabel")}</Term></th>
                        <th><Term label="Équipe">{t("report.teamCol")}</Term></th>
                        <th><Term label="Compétitions">{t("nav.competitions")}</Term></th>
                        <th className={s.num}><Term label="MJ">{td("player.games.colMp")}</Term></th>
                        <th className={s.num}><Term label="Tit.">{td("player.career.colStartsShort")}</Term></th>
                        <th className={s.num}><Term label="Min">{td("player.games.colMin")}</Term></th>
                        <th className={s.num}><Term label="Buts">{t("home.goals")}</Term></th>
                        <th className={s.num}><Term label="PD">{td("player.games.colAst")}</Term></th>
                        <th className={s.num}><Term label="Note /10">{t("common.matchGrade")}</Term></th>
                      </tr>
                    </thead>
                    <tbody>
                      {seasons.map((row) => {
                        const leagues = [
                          ...new Set(
                            row.profile.rows
                              .map((item) => item.league)
                              .filter(Boolean),
                          ),
                        ];
                        return (
                          <tr key={row.key}>
                            <th scope="row">{row.season}</th>
                            <td>
                              <span className={s.cell}>
                                {row.kind === "selection" ? (
                                  <NationalFlag
                                    name={row.team}
                                    season={row.season}
                                  />
                                ) : (
                                  <Media
                                    name={row.team}
                                    url={row.teamInfo?.imageUrl}
                                  />
                                )}
                                {row.kind === "selection"
                                  ? localizeCountry(nationalTeamName(row.team, row.season), lang)
                                  : row.team}
                              </span>
                            </td>
                            <td>
                              <div className={s.compChips}>
                                {leagues.map((name) => (
                                  <span key={name}>{name}</span>
                                ))}
                              </div>
                            </td>
                            <td className={s.num}>
                              {formatLocalizedNumber(row.profile.matches, 0, locale)}
                            </td>
                            <td className={s.num}>
                              {row.profile.knownStarts > 0
                                ? formatLocalizedNumber(row.profile.starts, 0, locale)
                                : "—"}
                            </td>
                            <td className={s.num}>
                              {formatLocalizedNumber(row.profile.minutes, 0, locale)}
                            </td>
                            <td className={s.num}>
                              {show(total(row.profile, "goals"))}
                            </td>
                            <td className={s.num}>
                              {show(total(row.profile, "assists"))}
                            </td>
                            <td className={s.num}>
                              {row.profile.grade == null
                                ? "—"
                                : formatLocalizedNumber(matchGrade10(row.profile.grade), 1, locale)}
                            </td>
                          </tr>
                        );
                      })}
                      <tr className={s.totalRow}>
                        <th scope="row"><Term label="Total club">{td("player.career.totalClub")}</Term></th>
                        <td>{team?.name || ""}</td>
                        <td />
                        <td className={s.num}>{show(clubTotals.matches)}</td>
                        <td />
                        <td className={s.num}>{show(clubTotals.minutes)}</td>
                        <td className={s.num}>{show(clubTotals.goals)}</td>
                        <td className={s.num}>{show(clubTotals.assists)}</td>
                        <td />
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>
            ) : (
              <p className={s.note}>
                {td("player.career.noTeamApps")}
              </p>
            )
          }
        </AsyncState>
      </section>
      <PlayerInjuries id={id} />
      {children}
    </div>
  );
}
