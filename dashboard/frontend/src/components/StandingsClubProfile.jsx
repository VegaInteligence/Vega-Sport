"use client";
import "../team-pages.css";
import "../season-profile.css";
import "../player-profile-redesign.css";
import React from "react";
import BackLink from "./BackLink.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { cupWorkerSnapshot } from "../services/cup-worker-client.js";
import { preferredOverallTables } from "../services/competition-standings.js";
import { json, useResource } from "../services/resources.js";
import { AsyncState, Card, Empty, Media } from "./UI.jsx";
import { Term } from "./Hint.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";

export default function StandingsClubProfile({
  leagueId,
  leagueName,
  season,
  name,
  cup,
}) {
  const f = useFootballData();
  const { td, formatNumber } = useI18n();
  const result = useResource(
    `club-standing:${leagueId}:${season}:${cup}`,
    () => {
      const url = `/api/standings?competition=${encodeURIComponent(leagueId)}`;
      return cup
        ? cupWorkerSnapshot("standings", leagueId, season, url)
        : json(url);
    },
  );
  const display = (value) => (value == null ? "—" : formatNumber(value));
  return (
    <>
      <BackLink
        className="inline-link competition-back"
        href={f.href("/competitions/", { id: leagueId })}
        label={td("club.standings.back")}
      />
      <AsyncState resource={result}>
        {(standing) => {
          const row = preferredOverallTables(standing?.tables)
            .flatMap((table) => table.rows || [])
            .find((item) => item.name === name);
          return (
            <Card className="player-season-card research-player-profile club-workspace">
              <div className="season-player-heading">
                <div className="season-player-identity">
                  <Media
                    name={name}
                    url={row?.imageUrl}
                    className="crest season-player-portrait club-portrait"
                  />
                  <div>
                    <h2>{name}</h2>
                    <p>
                      {[leagueName || td("club.standings.compFallback"), season]
                        .filter(Boolean)
                        .join(" · ")}
                    </p>
                  </div>
                </div>
              </div>
              <section className="club-section">
                <div className="season-section-heading">
                  <h3>{td("club.standings.heading")}</h3>
                </div>
                {row ? (
                  <div
                    className="table-scroll"
                    role="region"
                    aria-label={td("club.standings.regionAria")}
                    tabIndex={0}
                  >
                    <table className="data-table club-record-table">
                      <thead>
                        <tr>
                          <th>
                            <Term label="Position">{td("club.standings.colPos")}</Term>
                          </th>
                          <th>
                            <Term label="Pts">{td("club.leagueTable.pts")}</Term>
                          </th>
                          <th>
                            <Term label="J">{td("club.standings.colPlayed")}</Term>
                          </th>
                          <th>
                            <Term label="V">{td("club.standings.colWon")}</Term>
                          </th>
                          <th>
                            <Term label="N">{td("club.standings.colDrawn")}</Term>
                          </th>
                          <th>
                            <Term label="D">{td("club.standings.colLost")}</Term>
                          </th>
                          <th>
                            <Term label="BP">{td("club.standings.colGf")}</Term>
                          </th>
                          <th>
                            <Term label="BC">{td("club.standings.colGa")}</Term>
                          </th>
                          <th>
                            <Term label="Diff.">{td("club.leagueTable.diff")}</Term>
                          </th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr>
                          <td>{display(row.position)}</td>
                          <td>{display(row.points)}</td>
                          <td>{display(row.played)}</td>
                          <td>{display(row.wins)}</td>
                          <td>{display(row.draws)}</td>
                          <td>{display(row.losses)}</td>
                          <td>{display(row.goalsFor)}</td>
                          <td>{display(row.goalsAgainst)}</td>
                          <td>{display(row.difference)}</td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <Empty>{td("club.standings.notInTable")}</Empty>
                )}
                <p className="club-note">{td("club.standings.noDetailedStats")}</p>
              </section>
            </Card>
          );
        }}
      </AsyncState>
    </>
  );
}
