"use client";
import React from "react";
import { Card, AsyncState } from "./UI.jsx";
import { useResource } from "../services/resources.js";
import { clubRanking } from "../services/catalog-client.js";
import { editionYear } from "../services/api-routes.js";
import { Term } from "./Hint.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";

function editionLabel(edition, td) {
  const now = new Date();
  const ending = now.getUTCFullYear() + (now.getUTCMonth() >= 6 ? 1 : 0);
  return editionYear(edition.edition) === String(ending)
    ? td("club.ranking.ongoing", { period: edition.period })
    : edition.period;
}

export default function ClubRanking({ clubId, title, before = null }) {
  const { td, formatNumber } = useI18n();
  const result = useResource(`club-ranking:${clubId}`, () => clubRanking(clubId));
  return (
    <Card fold title={title || td("club.ranking.defaultTitle")} className="club-ranking">
      {before}
      <AsyncState resource={result}>
        {(rows) =>
          // A club never ranked (or not matched to the UEFA list) has no table of empty rows.
          rows?.some(({ row }) => row) ? (
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th><Term label="Saison">{td("club.ranking.colSeason")}</Term></th>
                    <th><Term label="Rang européen">{td("club.ranking.colEuroRank")}</Term></th>
                    <th><Term label="Coefficient">{td("club.ranking.colCoeff")}</Term></th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map(({ edition, row }) => (
                    <tr key={edition.edition}>
                      <td>{editionLabel(edition, td)}</td>
                      <td>{row ? formatNumber(row.position) : td("club.ranking.unranked")}</td>
                      <td>
                        {row?.points != null
                          ? formatNumber(row.points, {
                              minimumFractionDigits: 3,
                              maximumFractionDigits: 3,
                            })
                          : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p>{td("club.ranking.noUefa")}</p>
          )
        }
      </AsyncState>
    </Card>
  );
}
