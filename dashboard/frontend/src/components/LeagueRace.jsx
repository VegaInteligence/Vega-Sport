"use client";
import React, { useState } from "react";
import Link from "next/link";
import { Empty, Grade, Media, Pager } from "./UI.jsx";
import { RoundSelect } from "./LeagueRoundCards.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { number } from "../services/format.js";
import { racePage, roundLabel, useLeagueRace, useLeagueRounds } from "../services/league-rounds.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import { localizeRoundLabel } from "../i18n/details-client.js";

/**
 * A league's « Joueurs » view (VI-44): the whole Player of the Season race after a closed
 * round, by the card's rule and with its grade, 20 a page.
 */
export default function LeagueRace({ competition, season }) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const rounds = useLeagueRounds(competition, season);
  const [picked, setPicked] = useState("");
  const [page, setPage] = useState(1);
  const key = picked || rounds.value?.latest || "";
  const race = useLeagueRace(competition, season, key);
  const closed = (rounds.value?.rounds || []).filter((r) => r.status !== "open").reverse();
  const body = race.value;
  const shown = racePage(body?.race, page);
  const loading = rounds.loading || race.loading;
  return (
    <div className="league-race-view">
      <div className="league-race-view-head">
        <div className="league-race-title">
          <h3 className="league-race-heading">
            {body ? td("comp.race.afterRound", { round: localizeRoundLabel(roundLabel(body.round), td, locale) }) : td("comp.round.porsTitle")}
          </h3>
          <p className="card-note">
            {body
              ? td("comp.race.rankedNote", { count: number(body.raceTotal ?? body.race?.length ?? 0) })
              : "\u00a0"}
          </p>
        </div>
        <RoundSelect
          closed={closed}
          value={key}
          onChange={(next) => {
            setPicked(next);
            setPage(1);
          }}
        />
      </div>
      {loading && !body ? (
        <div className="round-skeleton" aria-hidden="true">
          {Array.from({ length: 6 }, (_, i) => (
            <span key={i} className="skeleton-line" style={{ width: `${80 - i * 8}%` }} />
          ))}
        </div>
      ) : race.error ? (
        <div className="notice" role="alert">
          {td("comp.race.unavailable")}{" "}
          <button className="button button-secondary" onClick={race.retry}>
            {t("errors.retry")}
          </button>
        </div>
      ) : !body?.race?.length ? (
        <Empty>{td("comp.round.notEnoughMatches")}</Empty>
      ) : (
        <>
          <div className="table-scroll" role="region" aria-label={td("comp.race.tableAria")} tabIndex={0}>
            <table className="data-table league-race-table" aria-label={td("comp.race.tableAria")}>
              <thead>
                <tr>
                  <th scope="col">#</th>
                  <th scope="col">{t("home.colPlayer")}</th>
                  <th scope="col" className="league-race-minutes">{t("report.minutes")}</th>
                  <th scope="col">{t("report.gradeCol")}</th>
                </tr>
              </thead>
              <tbody>
                {shown.rows.map((p) => (
                  <tr key={p.playerId}>
                    <td className="league-race-rank">{p.rank}</td>
                    <th scope="row">
                      <Link className="power-ranking-name" href={f.href("/joueurs/", { id: p.playerId })} prefetch={false}>
                        <Media name={p.name} url={p.imageUrl} className="player-avatar" />
                        <span>
                          <strong>{p.name}</strong>
                          <small>
                            {p.team} · {t(pluralKey("common.match", p.matches), { count: number(p.matches) })}
                          </small>
                        </span>
                      </Link>
                    </th>
                    <td className="league-race-minutes">{number(p.minutes)}</td>
                    <td>
                      <Grade value={p.grade} scale={10} title={td("comp.round.seasonGradeTitle")} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pager page={shown.page} total={shown.pages} onChange={setPage} label={td("comp.race.pagesAria")} />
        </>
      )}
    </div>
  );
}
