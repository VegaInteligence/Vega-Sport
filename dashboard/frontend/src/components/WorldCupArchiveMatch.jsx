"use client";
/* An archived World Cup match's page (mock-up validated 18 Nov 2026): the head as a collected match's (teams, score,
 * managers), its stadium and referee, the match's thread (home left, away right), the line-ups with each player's
 * marks, the shoot-out's kicks, and the credit the licence asks for. From the Fjelstul World Cup Database
 * (GET /api/worldcup/matches/{key}); line-ups exist from 1970. */
import React from "react";
import BackLink from "./BackLink.jsx";
import { Empty, Skeleton } from "./UI.jsx";
import NationalFlag from "./NationalFlag.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { nationalTeamLabel } from "../services/national-flags.js";
import { WORLD_CUP_ARCHIVE_ID, WORLD_CUP_ID } from "../services/cup-catalog.js";
import {
  matchThread,
  playerMarks,
  stageLabel,
  useWorldCupMatch,
} from "../services/worldcup-matches.js";
import { creditHref } from "../services/worldcup-credit.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeCountry } from "../i18n/countries.js";
import {
  formatLocalizedDate,
  localizeRoundLabel,
} from "../i18n/details-client.js";

const LINE = {
  GK: "G",
  DF: "D",
  CB: "D",
  RB: "D",
  LB: "D",
  SW: "D",
  RWB: "D",
  LWB: "D",
  WB: "D",
  MF: "M",
  CM: "M",
  DM: "M",
  AM: "M",
  RM: "M",
  LM: "M",
};
const line = (position) => (position ? LINE[position] || "A" : "");
const NOTE_KEYS = {
  penalty: "match.wcm.onPenalty",
  own_goal: "match.wcm.ownGoal",
  second_yellow: "match.wcm.secondYellow",
  red: "match.wcm.red",
};

function Icon({ kind }) {
  const { td } = useI18n();
  if (kind === "yellow" || kind === "red" || kind === "second_yellow")
    return (
      <i
        className={`wcm-card wcm-card-${kind}`}
        aria-label={
          NOTE_KEYS[kind] ? td(NOTE_KEYS[kind]) : td("match.wcm.yellow")
        }
      />
    );
  if (kind === "off")
    return (
      <i className="wcm-ico wcm-off" aria-label={td("match.wcm.subOff")}>
        ↓
      </i>
    );
  if (kind === "on" || kind === "change")
    return (
      <i className="wcm-ico wcm-on" aria-label={td("match.wcm.subOn")}>
        ↑
      </i>
    );
  return (
    <i
      className="wcm-ico"
      aria-label={
        NOTE_KEYS[kind] ? td(NOTE_KEYS[kind]) : td("match.legendGoal")
      }
    >
      ⚽
    </i>
  );
}

function Team({ name, edition, side }) {
  const { lang } = useI18n();
  const display = localizeCountry(nationalTeamLabel(name), lang);
  return (
    <span className={`wcm-team wcm-${side}`}>
      <NationalFlag name={name} season={String(edition)} className="wcm-flag" />
      <span>{display}</span>
    </span>
  );
}

function Thread({ match }) {
  const { td } = useI18n();
  const lines = matchThread(match.events);
  if (!lines.length)
    return <p className="wcm-empty">{td("match.wcm.noGoals")}</p>;
  return (
    <div className="wcm-thread">
      {lines.map((l, i) =>
        l.half ? (
          <div key={i} className="wcm-half">
            {td("match.live.halfTime")}
          </div>
        ) : (
          <div key={i} className="wcm-event">
            {["home", "away"]
              .map((side) =>
                l.side === side ? (
                  <div key={side} className={`wcm-what wcm-${side}`}>
                    <Icon kind={l.kind} />
                    <span>
                      <b>{l.name}</b>
                      {l.kind === "change" ? (
                        <small> ↓ {l.off}</small>
                      ) : NOTE_KEYS[l.kind] ? (
                        <small> {td(NOTE_KEYS[l.kind])}</small>
                      ) : null}
                    </span>
                  </div>
                ) : (
                  <div key={side} className={`wcm-what wcm-${side}`} />
                ),
              )
              .reduce(
                (acc, node, idx) =>
                  idx === 0
                    ? [
                        node,
                        <div key="min" className="wcm-min">
                          {l.minute}
                        </div>,
                      ]
                    : [...acc, node],
                [],
              )}
          </div>
        ),
      )}
    </div>
  );
}

function Marks({ events, person }) {
  const { td } = useI18n();
  const ogLabel = td("match.ogDots").replace(/[()]/g, "");
  return (
    <span className="wcm-marks">
      {playerMarks(events, person).map((m, i) => (
        <span key={i}>
          <Icon kind={m.kind} />
          {m.kind === "yellow" || m.kind === "red" || m.kind === "second_yellow"
            ? null
            : (m.kind === "own_goal" ? `${ogLabel} ` : "") + m.minute}
        </span>
      ))}
    </span>
  );
}

function Lineup({ match, side }) {
  const { td } = useI18n();
  const players = match.lineups[side];
  const row = (p) => (
    <div key={p.person} className="wcm-player">
      <span className="wcm-num">{p.number ?? ""}</span>
      <span className="wcm-pos">{line(p.position)}</span>
      <span className="wcm-name">{p.name}</span>
      <Marks events={match.events} person={p.person} />
    </div>
  );
  const bench = players.filter((p) => !p.starter);
  return (
    <div className="wcm-lineup">
      <h3>
        <Team name={match[side].name} edition={match.edition} side="left" />
      </h3>
      {players.filter((p) => p.starter).map(row)}
      {bench.length > 0 && <h4>{td("match.enteredPlay")}</h4>}
      {bench.map(row)}
    </div>
  );
}

export default function WorldCupArchiveMatch({ matchKey }) {
  const f = useFootballData();
  const { t, td, lang, locale } = useI18n();
  const resource = useWorldCupMatch(matchKey);
  const match = resource.value;
  if (resource.loading && !match)
    return (
      <Skeleton data-page-loading="" label={td("skeleton.match")} lines={6} />
    );
  if (resource.error || !match)
    return <Empty>{td("match.wcm.unavailable")}</Empty>;
  const edition = String(match.edition);
  const back = f.href("/competitions/", {
    id: edition > "2018" ? WORLD_CUP_ID : WORLD_CUP_ARCHIVE_ID,
    edition,
    view: "tableau",
  });
  const stage = localizeRoundLabel(
    stageLabel(match.stage, match.group),
    td,
    locale,
  );
  const result = match.penalties
    ? `${td("match.shootoutTitle")} ${match.penalties[0]}–${match.penalties[1]}`
    : match.extraTime
      ? td("match.afterExtraTime")
      : t("common.finished");
  const lineups = match.lineups.home.length + match.lineups.away.length > 0;
  const formattedDay = formatLocalizedDate(match.date, locale, {
    day: "numeric",
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
  const wcTitle = td("match.wcm.worldCupEdition", { edition });
  // The source's address comes from the API's data: a link only to GitHub over https.
  const source = creditHref(match.credit?.url);
  return (
    <div className="wcm">
      <nav className="wcm-crumb" aria-label={td("match.wcm.breadcrumbAria")}>
        <BackLink href={back} label={wcTitle} />
        <span aria-hidden="true">›</span>
        <span>{stage}</span>
      </nav>
      <section className="card wcm-head">
        <div className="wcm-head-top">
          <h1>
            {wcTitle} · {stage}
          </h1>
          <span>
            {formattedDay}
            {match.time ? ` · ${match.time}` : ""}
          </span>
        </div>
        <div className="wcm-score">
          {["home", "away"]
            .map((side) => (
              <div key={side} className={`wcm-side wcm-side-${side}`}>
                <NationalFlag
                  name={match[side].name}
                  season={edition}
                  className="wcm-big-flag"
                />
                <div>
                  <strong>
                    {localizeCountry(nationalTeamLabel(match[side].name), lang)}
                  </strong>
                  {match[side].manager && <small>{match[side].manager}</small>}
                </div>
              </div>
            ))
            .reduce(
              (acc, node, idx) =>
                idx === 0
                  ? [
                      node,
                      <div key="result" className="wcm-result">
                        <strong>
                          {match.score ? (
                            <>
                              {match.score[0]}
                              <i>–</i>
                              {match.score[1]}
                            </>
                          ) : (
                            "–"
                          )}
                        </strong>
                        <small>{result}</small>
                      </div>,
                    ]
                  : [...acc, node],
              [],
            )}
        </div>
        <dl className="wcm-facts">
          <div>
            <dt>{t("report.stadium")}</dt>
            <dd>
              {match.stadium.name}
              {match.stadium.city && <small>{match.stadium.city}</small>}
            </dd>
          </div>
          <div>
            <dt>{t("report.referee")}</dt>
            <dd>
              {match.referee ? (
                <>
                  {match.referee.name}
                  {match.referee.country && (
                    <small>
                      {localizeCountry(
                        nationalTeamLabel(match.referee.country),
                        lang,
                      )}
                    </small>
                  )}
                </>
              ) : (
                "—"
              )}
            </dd>
          </div>
        </dl>
      </section>
      <div className={"wcm-grid" + (lineups ? "" : " wcm-grid-single")}>
        <div>
          <section className="card wcm-card-box">
            <h2>{td("match.wcm.threadTitle")}</h2>
            <Thread match={match} />
          </section>
          {match.kicks.length > 0 && (
            <section className="card wcm-card-box">
              <h2>{td("match.shootoutTitle")}</h2>
              <div className="wcm-kicks">
                {["home", "away"].map((side) => (
                  <div key={side}>
                    <h3>
                      <Team
                        name={match[side].name}
                        edition={match.edition}
                        side="left"
                      />
                    </h3>
                    {match.kicks
                      .filter((k) => k.side === side)
                      .map((k, i) => (
                        <div key={i} className="wcm-kick">
                          <i
                            className={k.converted ? "wcm-in" : "wcm-out"}
                            aria-label={
                              k.converted
                                ? td("match.wcm.convertedLower")
                                : td("match.kickMissed")
                            }
                          >
                            {k.converted ? "✓" : "✕"}
                          </i>
                          {k.name}
                        </div>
                      ))}
                  </div>
                ))}
              </div>
            </section>
          )}
        </div>
        {lineups && (
          <section className="card wcm-card-box">
            <h2>{td("match.tab.lineups")}</h2>
            <div className="wcm-lineups">
              <Lineup match={match} side="home" />
              <Lineup match={match} side="away" />
            </div>
          </section>
        )}
      </div>
      {match.credit && (
        <p className="wcm-credit">
          {td("match.wcm.creditLead")}{" "}
          {source ? (
            <a href={source}>The Fjelstul World Cup Database</a>
          ) : (
            "The Fjelstul World Cup Database"
          )}
          , © 2023 Joshua C. Fjelstul, Ph.D., {td("match.wcm.creditLicense")}{" "}
          <a href="https://creativecommons.org/licenses/by-sa/4.0/legalcode">
            CC-BY-SA 4.0
          </a>
          .
        </p>
      )}
    </div>
  );
}
