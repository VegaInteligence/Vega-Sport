"use client";
/* Pre-game « Avant-match » experience (validated Mix A + B + original Matchup tactique):
 * - Top 5-tile PreviewStrip (untouched)
 * - Bento Hero: Model Verdict (confidence, 3 views, honest missing-star caveat, feedback) + Projected xG & Spotlights
 * - Pair 1 (wide): Form · 10 derniers matchs (+ last-6 clinical delta & multi-comp congestion) + Absents
 * - Full-width flagship: Matchup tactique (unified half-pitch duel + corridor clash readout)
 * - Full-width: Joueurs clés (Vega Score /100, last-5 sparkline, to-score/assist %, xGI/90, mins %, rotation, vs opp)
 * - Pair 2: Style de jeu & Repères (8-axis sliders | Season face-to-face) + Face aux équipes au profil similaire
 * - Pair 3: L'enjeu au classement (+ xPos column & Table vs xPos dumbbells + MC histograms) + Confrontations précédentes
 * - Full-width: Cotes du marché (when bookmaker odds exist)
 * Every optional card collapses gracefully when its backing data is unavailable (zero fabrication). */
import React, { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { Card, ClubCrest, Grade, PlayerAvatar, Segments, Skeleton } from "./UI.jsx";
import { useMatchContext } from "./MatchContext.jsx";
import { AbsenceGlyph, useUpcomingAbsences } from "./Absences.jsx";
import { absenceKind, absenceReason } from "../services/team-absences.js";
import MatchOdds from "./MatchOdds.jsx";
import { MatchBroadcastCard } from "./MatchBroadcast.jsx";
import MatchupTactique from "./MatchupTactique.jsx";
import MatchKeyPlayers from "./MatchKeyPlayers.jsx";
import { SimilarSidesCard, StyleAndFaceCard } from "./MatchStyleSection.jsx";
import { matchForecastReading, projectionRows, share, useMatchForecast, useSeasonProjection } from "../services/forecasts.js";
import { beforeMatch, clubMetric, clubSquad, clubSummary } from "../services/club-analysis.js";
import { formMatches, formMeans, gridReading, inForm, place, profileCount, SEASON_MINUTES, tableRow, tableSlices, useCompetitionTable } from "../services/match-preview.js";
import {
  keyPlayerRows,
  lastSixSummary,
  useMatchPreviewInsights,
  verdictSummary,
} from "../services/match-preview-insights.js";
import { loadVerdictFeedback, saveVerdictFeedback } from "../services/match-alerts.js";
import { isNumber, number } from "../services/format.js";
import { matchGrade10 } from "../services/grades.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatOrdinal, pluralKey } from "../i18n/engine.js";
import {
  formatShortDate,
  localizeAbsenceDate,
  localizeAbsenceReason,
  localizeElevenWords,
  localizeResultLetter,
  localizeResultWord,
} from "../i18n/details-client.js";
import s from "./MatchPreview.module.css";
import k from "./MatchTabs.module.css";

const decimals = (value, digits = 2) => (isNumber(value) ? number(value, digits) : "—");
const playerHref = (f, id, season) => f.href("/joueurs/", { id, season: season || "", league: "", q: "" });

function shortTeamName(name) {
  if (!name) return "";
  const clean = String(name).trim();
  return clean.length <= 12 ? clean : clean.slice(0, 11) + "…";
}

/** The two clubs' season before the kick-off, read once for the strip and the tab. */
function useClubs(match) {
  const context = useMatchContext(match);
  const value = context.value;
  return useMemo(() => {
    if (!value) return { loading: context.loading, value: null };
    const home = clubSummary(value.data, match.home.id, { before: match }),
      away = clubSummary(value.data, match.away.id, { before: match });
    return { loading: false, value, home, away };
  }, [value, context.loading, match]);
}

function Pills({ club }) {
  const { t, lang } = useI18n();
  const last = (club?.forms || []).slice(0, 5).reverse();
  return (
    <span className={s.pills}>
      {last.map((form) => (
        <i key={form.match.id} className={s.pill} data-result={form.result} title={`${localizeResultWord(form.result, t)} ${form.scoreFor}–${form.scoreAgainst}`}>
          {localizeResultLetter(form.result, lang)}
        </i>
      ))}
    </span>
  );
}

/** The scoreboard's strip (§ 81.2): kept untouched per user decision. */
export function PreviewStrip({ match }) {
  const { t, td } = useI18n();
  const forecast = matchForecastReading(useMatchForecast(match.id), match.home?.name || t("filters.venue.home"), match.away?.name || t("filters.venue.away"))?.forecast;
  const clubs = useClubs(match);
  const tiles = [];
  const pair = (home, away) => (
    <strong>
      <b className={k.homeText}>{home}</b>
      <i>–</i>
      <b className={k.awayText}>{away}</b>
    </strong>
  );
  if (forecast) {
    tiles.push([td("match.preview.win"), pair(share(forecast.home), share(forecast.away))]);
    tiles.push([td("match.preview.expectedGoals"), pair(decimals(forecast.homeGoals), decimals(forecast.awayGoals))]);
    tiles.push([
      td("match.preview.mostLikelyScore"),
      <strong key="score">
        <b>{forecast.score[0]}</b>
        <i>–</i>
        <b>{forecast.score[1]}</b>
      </strong>,
    ]);
  }
  if (clubs.home && (clubs.home.matches || clubs.away.matches)) {
    const xg = (club) => clubMetric(club, "xgFor").value;
    if (isNumber(xg(clubs.home)) || isNumber(xg(clubs.away)))
      tiles.push([td("match.preview.xgPerMatchSeason"), pair(decimals(xg(clubs.home)), decimals(xg(clubs.away)))]);
    tiles.push([
      td("match.preview.last5Matches"),
      <strong key="form" className={s.stripPills}>
        <Pills club={clubs.home} />
        <Pills club={clubs.away} />
      </strong>,
    ]);
  }
  if (!tiles.length) return null;
  return (
    <div className={`match-kpis ${s.strip}`} data-upcoming="" style={{ "--tiles": tiles.length }}>
      {tiles.map(([label, value]) => (
        <div key={label}>
          <span>{label}</span>
          {value}
        </div>
      ))}
    </div>
  );
}

/** Best season Score Vega player of one club (>= 300 minutes), used as spotlight fallback (GH #441). */
function bestClubVegaPlayer(clubs, side) {
  if (!clubs?.value || !clubs[side]) return null;
  return (
    clubSquad(clubs.value.data, clubs[side])
      .profiles.filter((p) => p.minutes >= SEASON_MINUTES && isNumber(p.score))
      .sort((a, b) => b.score - a.score)[0] || null
  );
}

/** Of the players the « Absents » card shows, the one with the best season grade/Score Vega (>= 300 mins). */
function greatAbsent(match, clubs, absents, t, td, locale) {
  if (!clubs.value) return null;
  let best = null;
  for (const side of ["home", "away"]) {
    const rows = absents[side].view?.rows || [];
    if (!rows.length) continue;
    const profiles = new Map(clubSquad(clubs.value.data, clubs[side]).profiles.map((p) => [p.id, p]));
    for (const a of rows) {
      const p = profiles.get(a.player.id);
      if (!p || !(p.minutes >= SEASON_MINUTES) || (!isNumber(p.score) && !isNumber(p.grade))) continue;
      const metric = isNumber(p.score) ? p.score : p.grade * 10;
      if (!best || metric > best.metric) best = { side, profile: p, absence: a, metric };
    }
  }
  if (!best) return null;
  const { profile, absence } = best;
  const goals = profileCount(profile, "goals"), assists = profileCount(profile, "assists");
  const back = absence.expectedReturn
    ? td("match.preview.returnDate", { date: formatShortDate(absence.expectedReturn, locale) })
    : absence.kind === "suspension"
      ? td("match.preview.suspended")
      : td("match.preview.returnUnknown");
  return {
    side: best.side,
    player: { id: absence.player.id, name: absence.player.name, imageUrl: absence.player.imageUrl || profile.imageUrl },
    sub: [assists > 0 && `${assists} ${t("report.assistsShort")}`, back].filter(Boolean).join(" · "),
    figure: goals > 0 ? t(pluralKey("common.goal", goals), { count: goals }) : isNumber(profile.score) ? <Grade value={profile.score} title={t("players.scoreTitle")} /> : number(matchGrade10(profile.grade), 1),
  };
}

/** Left side of Top Bento Hero: « Verdict du modèle » (confidence badge, 3 views, honest caveat, feedback). */
function ModelVerdictCard({ match, answer, reading, clubs, absents }) {
  const { t, td } = useI18n();
  const [view, setView] = useState("result");
  const [vote, setVote] = useState(null);

  useEffect(() => {
    setVote(loadVerdictFeedback(match.id));
  }, [match.id]);

  const f = reading.forecast;
  const grid = gridReading(f.grid);
  const home = match.home.name, away = match.away.name;
  const summary = useMemo(
    () => verdictSummary(reading, home, away, clubs, absents),
    [reading, home, away, clubs, absents],
  );
  const parts = [
    [home, f.home, "home"],
    [t("filters.result.draw"), f.draw, "draw"],
    [away, f.away, "away"],
  ];
  const columns = { gridTemplateColumns: parts.map(([, v]) => `minmax(var(--forecast-min), ${Math.max(v, 0.01)}fr)`).join(" ") };
  const read = [
    [td("match.preview.teamStrength"), true],
    ...(answer.form ? [[td("match.preview.last10Xg"), true]] : []),
    reading.lineups ? [td("match.preview.confirmedLineups"), true] : [td("match.preview.probableEleven"), false],
    [td("match.absents"), false],
  ];
  const shown = grid ? view : "result";

  const handleVote = (next) => {
    const saved = saveVerdictFeedback(match.id, vote === next ? null : next);
    setVote(saved);
  };

  const headline = summary
    ? td(`match.preview.verdictHeadline.${summary.verdictKey}`, { team: summary.favName, home, away })
    : null;
  const missingNames = summary?.missingStars?.map((p) => p.name).join(", ");

  return (
    <Card
      title={td("match.preview.verdictTitle")}
      className={s.model}
      data-preview="model"
      action={
        <div className={s.verdictActions}>
          {summary && (
            <span className={s.confBadge} data-level={summary.confidence}>
              <i className={s.confBars} aria-hidden="true">
                <b />
                <b />
                <b />
              </i>
              {td(`match.preview.confidence.${summary.confidence}`)}
            </span>
          )}
          {grid && (
            <Segments
              label={td("match.preview.viewAria")}
              value={shown}
              onChange={setView}
              items={[
                ["result", td("match.preview.resultTab")],
                ["score", td("match.preview.exactScoreTab")],
                ["goals", td("match.preview.goalsTab")],
              ]}
            />
          )}
        </div>
      }
    >
      {headline && <p className={s.verdictHeadline}>{headline}</p>}

      {shown === "result" && (
        <div className={s.view}>
          <ul className={`match-forecast-shares ${s.shares}`} style={columns}>
            {parts.map(([name, value, side]) => (
              <li key={side} data-side={side}>
                <strong>{share(value)}</strong>
                <span>{name}</span>
              </li>
            ))}
          </ul>
          <div className={`match-forecast-bar ${s.bar}`} style={columns} role="img" aria-label={parts.map(([n, v]) => `${n} ${share(v)}`).join(", ")}>
            {parts.map(([name, , side]) => (
              <span key={side} data-side={side} title={name} />
            ))}
          </div>
        </div>
      )}
      {shown === "score" && grid && <ScoreGrid match={match} grid={f.grid} reading={grid} />}
      {shown === "goals" && grid && <GoalsView match={match} f={f} reading={grid} />}

      {reading.elevens.length > 0 && (
        <ul className="match-forecast-elevens">
          {reading.elevens.map((eleven) => (
            <li key={eleven.side} data-side={eleven.side}>
              <span>
                <i aria-hidden="true" />
                {td("match.preview.elevenOf", { team: eleven.name })}
              </span>
              <span data-tone={eleven.tone}>{localizeElevenWords(eleven.words, td)}</span>
            </li>
          ))}
        </ul>
      )}
      {reading.without && (
        <table className="match-forecast-compare">
          <thead>
            <tr>
              <th scope="col">
                <span className="sr-only">{td("match.preview.forecastSr")}</span>
              </th>
              <th scope="col">{home}</th>
              <th scope="col">{t("filters.result.draw")}</th>
              <th scope="col">{away}</th>
            </tr>
          </thead>
          <tbody>
            {[
              [td("match.preview.withLineups"), f],
              [td("match.preview.withoutLineups"), reading.without],
            ].map(([label, values]) => (
              <tr key={label}>
                <th scope="row">{label}</th>
                <td>{share(values.home)}</td>
                <td>{share(values.draw)}</td>
                <td>{share(values.away)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <div className={s.caveat}>
        <div className={s.read} data-model-read="">
          <small>{td("match.preview.readByModel")}</small>
          {read.map(([label, ok]) => (
            <span key={label} className={s.chip} data-read="" data-ok={ok ? "" : undefined}>
              {label}
            </span>
          ))}
        </div>
        {!reading.lineups && missingNames && (
          <p className={s.missingCallout}>
            {td("match.preview.caveatMissingStar", { names: missingNames })}
          </p>
        )}
        <div className={s.caveatBottom}>
          {summary?.sampleMatches > 0 && (
            <span className={s.sampleNote}>
              {td("match.preview.sampleMatches", { count: summary.sampleMatches })}
            </span>
          )}
          <div className={s.feedback}>
            <span>{td("match.preview.usefulPrompt")}</span>
            <button
              type="button"
              aria-pressed={vote === "up"}
              aria-label={td("match.preview.usefulYes")}
              onClick={() => handleVote("up")}
            >
              👍
            </button>
            <button
              type="button"
              aria-pressed={vote === "down"}
              aria-label={td("match.preview.usefulNo")}
              onClick={() => handleVote("down")}
            >
              👎
            </button>
            {vote && <em className={s.thanks}>{td("match.preview.usefulThanks")}</em>}
          </div>
        </div>
      </div>
    </Card>
  );
}

/** Right side of Top Bento Hero: « xG projetés » + compact 3-spotlight « Dynamiques clés ». */
function ProjectedXgAndSpotlightsCard({ match, reading, clubs, absents }) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const fc = reading?.forecast || null;
  const grid = fc ? gridReading(fc.grid) : null;
  const home = match.home.name, away = match.away.name;
  const totalXg = fc ? Math.max(0.01, (fc.homeGoals || 0) + (fc.awayGoals || 0)) : 0;
  const xgEdge = fc ? Math.abs((fc.homeGoals || 0) - (fc.awayGoals || 0)) : 0;
  const xgLeader = fc ? ((fc.homeGoals || 0) >= (fc.awayGoals || 0) ? home : away) : "";

  const spotlights = [];
  if (clubs.value) {
    for (const side of ["home", "away"]) {
      const formPlayer = inForm(clubs.value.data, clubs[side]);
      if (formPlayer) {
        spotlights.push({
          key: side,
          side,
          eyebrow: td("match.preview.inForm", { team: shortTeamName(match[side].name) }),
          player: formPlayer,
          sub: td("match.preview.last5Matches"),
          figure: number(matchGrade10(formPlayer.grade), 1),
        });
      } else {
        const p = bestClubVegaPlayer(clubs, side);
        if (p) {
          spotlights.push({
            key: side,
            side,
            eyebrow: td("match.preview.topClubPlayer", { team: shortTeamName(match[side].name) }),
            player: p,
            sub: `${number(p.minutes)}′`,
            figure: <Grade value={p.score} title={t("players.scoreTitle")} />,
          });
        }
      }
    }
  }
  const missing = greatAbsent(match, clubs, absents, t, td, locale);
  if (missing) {
    spotlights.push({
      key: "absent",
      side: missing.side,
      eyebrow: td("match.preview.bigAbsent"),
      player: missing.player,
      sub: missing.sub,
      figure: missing.figure,
    });
  }

  if (!fc && !spotlights.length) return null;

  return (
    <Card className={s.edgeCard} data-preview-heroes="">
      {fc && (
        <div className={s.edgeZone}>
          <div className={s.edgeHead}>
            <h3>{td("match.preview.projectedXgTitle")}</h3>
          </div>
          <div className={s.xgLine}>
            <span>
              <ClubCrest club={match.home} size={20} />
              <span>{shortTeamName(home)}</span>
              <b className={k.homeText}>{decimals(fc.homeGoals, 1)}</b>
            </span>
            <span>
              <b className={k.awayText}>{decimals(fc.awayGoals, 1)}</b>
              <span>{shortTeamName(away)}</span>
              <ClubCrest club={match.away} size={20} />
            </span>
          </div>
          <div
            className={s.xgSplit}
            role="img"
            aria-label={`${home} ${decimals(fc.homeGoals, 1)} – ${decimals(fc.awayGoals, 1)} ${away}`}
          >
            <span style={{ flex: Math.max(0.05, fc.homeGoals / totalXg), background: "var(--home)" }} />
            <span style={{ flex: Math.max(0.05, fc.awayGoals / totalXg), background: "var(--away)" }} />
          </div>
          <p className={s.xgTakeaway}>
            {xgEdge < 0.15
              ? td("match.preview.xgEdgeEven")
              : td("match.preview.xgEdgeLead", { team: xgLeader, edge: number(xgEdge, 1) })}
          </p>
          <div className={s.inlineChips} data-model-figures="">
            <span className={s.miniChip}>
              {td("match.preview.mostLikelyScore")}{" "}
              <b>
                {fc.score[0]}–{fc.score[1]}
              </b>
            </span>
            {grid && (
              <>
                <span className={s.miniChip}>
                  {td("match.preview.over25")} <b>{share(grid.over)}</b>
                </span>
                <span className={s.miniChip}>
                  {td("match.preview.bothScore")} <b>{share(grid.both)}</b>
                </span>
              </>
            )}
          </div>
        </div>
      )}

      {spotlights.length > 0 && (
        <div className={s.edgeZone}>
          <small className={s.spotEyebrow}>{td("match.preview.keyDynamics")}</small>
          <div className={s.spots} style={{ "--spots": spotlights.length }}>
            {spotlights.map((sp) => (
              <Link
                key={sp.key}
                className={s.spot}
                style={{ "--c": `var(--${sp.side})` }}
                href={playerHref(f, sp.player.id, clubs.value?.season)}
                prefetch={false}
              >
                <small>{sp.eyebrow}</small>
                <span className={s.spotWho} data-hero-line="">
                  <PlayerAvatar player={sp.player} size={32} />
                  <span>
                    <b>{sp.player.name}</b>
                    <em>{sp.sub}</em>
                  </span>
                </span>
                <strong className={s.spotFig}>{sp.figure}</strong>
              </Link>
            ))}
          </div>
        </div>
      )}
    </Card>
  );
}

function ScoreGrid({ match, grid, reading }) {
  const { td } = useI18n();
  const top = reading.top || 1;
  const label = (n) => (n === reading.last ? `${n}+` : String(n));
  return (
    <div className={s.grid} role="table" aria-label={td("match.preview.scoreGridAria")}>
      <span className={s.corner} role="presentation" title={td("match.preview.scoreGridCorner", { home: match.home.name, away: match.away.name })}>
        <ClubCrest club={match.away} size={16} label />
        <ClubCrest club={match.home} size={16} label />
      </span>
      {grid[0].map((_, j) => (
        <span key={"a" + j} className={`${s.axis} ${k.awayText}`}>
          {label(j)}
        </span>
      ))}
      {grid.map((row, i) => (
        <React.Fragment key={i}>
          <span className={`${s.axis} ${k.homeText}`}>{label(i)}</span>
          {row.map((v, j) => (
            <span
              key={j}
              className={s.cell}
              data-score-cell={`${i}–${j}`}
              data-side={i > j ? "home" : i < j ? "away" : "draw"}
              data-likely={reading.likely[0] === i && reading.likely[1] === j ? "" : undefined}
              style={{ "--a": (v / top).toFixed(3) }}
              title={`${match.home.name} ${label(i)} – ${label(j)} ${match.away.name} : ${share(v)}`}
            >
              {v >= 0.005 ? Math.round(v * 100) : v > 0 ? "<1" : "0"}
              <small>%</small>
            </span>
          ))}
        </React.Fragment>
      ))}
    </div>
  );
}

function GoalsView({ match, f, reading }) {
  const { td } = useI18n();
  const sides = [
    ["home", reading.home, f.homeGoals],
    ["away", reading.away, f.awayGoals],
  ];
  return (
    <div className={s.goals} data-goals-view="">
      {sides.map(([side, shares, expected]) => {
        const top = Math.max(...shares) || 1;
        return (
          <div key={side} className={s.goalSide} data-side={side}>
            <h3>
              <ClubCrest club={match[side]} size={20} />
              <span className={s.goalName}>{match[side].name}</span>
              <span className={s.expected}>{td("match.preview.expectedShort", { value: decimals(expected) })}</span>
            </h3>
            <div className={s.goalCols}>
              {shares.map((v, n) => (
                <div key={n} data-goals={n}>
                  <b style={{ height: `${(100 * v) / top}%` }} />
                  <em>{share(v)}</em>
                  <small>{n === shares.length - 1 ? `${n}+` : n}</small>
                </div>
              ))}
            </div>
          </div>
        );
      })}
    </div>
  );
}

/** « Forme · 10 derniers matchs » enriched with Last-6 clinical delta & multi-comp schedule congestion. */
function FormCard({ match, clubs, congestion = [] }) {
  const { t, td, locale } = useI18n();
  const rows = ["home", "away"].map((side) => ({
    side,
    club: clubs[side],
    matches: formMatches(clubs[side], 10),
    last6: lastSixSummary(clubs[side]),
  }));
  const scale = Math.max(1.5, ...rows.flatMap((r) => r.matches.flatMap((m) => [m.xgFor, m.xgAgainst]).filter(isNumber)));
  return (
    <Card
      title={td("match.preview.formLast10")}
      className={s.form}
      data-preview="form"
      action={
        <span className={s.legend}>
          <i data-up="" />
          {t("report.xgForCol")}
          <i data-down="" />
          {t("report.xgAgainstCol")}
        </span>
      }
    >
      {rows.map(({ side, matches, last6 }) => {
        const means = formMeans(matches);
        return (
          <section key={side} className={s.formRow} style={{ "--c": `var(--${side})` }}>
            <header>
              <ClubCrest club={match[side]} size={20} />
              <b>{match[side].name}</b>
              {matches.length > 0 && (
                <span className={s.formMeans}>
                  <em>xG</em> {decimals(means.xgFor)} · {decimals(means.xgAgainst)}{" "}
                  <em>{t("home.goals")}</em> {decimals(means.goalsFor)} · {decimals(means.goalsAgainst)}
                </span>
              )}
              {last6 && isNumber(last6.delta) && (
                <span
                  className={s.clinicalBadge}
                  data-tone={last6.delta >= 0 ? "good" : "bad"}
                  title={td("match.preview.last6Tooltip")}
                >
                  {td("match.preview.last6Short", {
                    goals: last6.goals,
                    xg: number(last6.xg, 1),
                  })}{" "}
                  <b>
                    {last6.delta > 0 ? "+" : last6.delta < 0 ? "−" : "±"}
                    {number(Math.abs(last6.delta), 1)}
                  </b>
                </span>
              )}
            </header>
            {matches.length ? (
              <div className={s.formChart}>
                {[...matches].reverse().map((m) => (
                  <div
                    key={m.match.id}
                    className={s.formCol}
                    title={`${formatShortDate(m.match.date, locale)} · ${m.side === "home" ? td("match.homeShort") : td("match.awayShort")} · ${m.opponent?.name || ""}${isNumber(m.xgFor) ? ` · xG ${decimals(m.xgFor)}–${decimals(m.xgAgainst)}` : ""}`}
                  >
                    <span className={s.up}>{isNumber(m.xgFor) && <b style={{ height: `${(100 * m.xgFor) / scale}%` }} />}</span>
                    <span className={s.down}>{isNumber(m.xgAgainst) && <b style={{ height: `${(100 * m.xgAgainst) / scale}%` }} />}</span>
                    <i className={s.pill} data-result={m.result}>
                      {m.scoreFor}–{m.scoreAgainst}
                    </i>
                    <ClubCrest club={m.opponent} size={16} className={s.opponent} label />
                  </div>
                ))}
              </div>
            ) : (
              <p className={s.none}>{td("match.preview.noMatchCollected")}</p>
            )}
          </section>
        );
      })}

      {congestion.length > 0 && (
        <footer className={s.congestion}>
          <span className={s.congLabel}>{td("match.preview.congestionLabel")}</span>
          {congestion.map((ev, idx) => (
            <span key={`${ev.side}:${ev.relation}:${idx}`} className={s.congChip}>
              <ClubCrest club={match[ev.side]} size={16} />
              <em>
                {td(ev.relation === "before" ? "match.preview.daysBefore" : "match.preview.daysAfter", {
                  days: ev.daysOffset,
                })}
              </em>
              <span>
                {[ev.competition, ev.opponent && `vs ${ev.opponent}`].filter(Boolean).join(" · ")}
              </span>
            </span>
          ))}
        </footer>
      )}
    </Card>
  );
}

/** Right half of Pair 1: upgraded « Absents » card (both clubs, honest return dates, ZERO fake Chance%/LOA). */
function CompactAbsencesCard({ match, absents }) {
  const f = useFootballData();
  const { td, lang, locale } = useI18n();
  const sides = [
    { key: "home", ...absents.home },
    { key: "away", ...absents.away },
  ];
  if (!absents.loading && sides.every((x) => !x.state.value)) return null;

  return (
    <Card title={td("match.absents")} className={s.absentsCard} data-preview="absents">
      <div className={s.absentsBody}>
        {sides.map(({ key, team, state, view }) => {
          const rows = view?.rows || [];
          const countText =
            state.loading && !state.value
              ? "…"
              : !view
                ? td("absence.notSpecifiedLower")
                : String(rows.length);
          return (
            <section key={key} className={s.absentGroup} style={{ "--c": `var(--${key})` }}>
              <header>
                <ClubCrest club={team} size={20} />
                <b>{team?.name}</b>
                <span className={s.countPill}>{countText}</span>
              </header>
              {rows.length > 0 ? (
                <ul className={s.absentList}>
                  {rows.map((a) => {
                    const kind = absenceKind(a);
                    const reason =
                      localizeAbsenceReason(a, td, lang, absenceReason(a)) || absenceReason(a);
                    const missed =
                      a.matchesMissed > 0
                        ? td(pluralKey("absence.matchesMissed", a.matchesMissed), { count: a.matchesMissed })
                        : null;
                    const retPrimary =
                      kind === "suspension"
                        ? a.matchesRemaining
                          ? td(pluralKey("absence.matchesCount", a.matchesRemaining), { count: a.matchesRemaining })
                          : td("match.preview.suspended")
                        : a.expectedReturn
                          ? localizeAbsenceDate(a.expectedReturn, view.asOf, locale)
                          : td("absence.unknown");
                    return (
                      <li key={a.key} className={s.absentItem} data-kind={kind}>
                        <Link
                          className={s.absentLink}
                          href={f.href("/joueurs/", { id: a.player.id, q: "" })}
                          prefetch={false}
                        >
                          <PlayerAvatar player={a.player} size={28} />
                          <span className={s.absentWho}>
                            <b>{a.player.name}</b>
                            <small>
                              <AbsenceGlyph kind={kind} />
                              {[reason, missed].filter(Boolean).join(" · ")}
                            </small>
                          </span>
                        </Link>
                        <span className={s.absentRet}>
                          <b>{retPrimary}</b>
                          <small>{td("absence.colReturn")}</small>
                        </span>
                      </li>
                    );
                  })}
                </ul>
              ) : (
                <p className={s.none}>
                  {state.loading
                    ? "…"
                    : view
                      ? td("match.noAbsent")
                      : td("match.notSpecifiedPlural")}
                </p>
              )}
            </section>
          );
        })}
      </div>
    </Card>
  );
}

/** « L'enjeu au classement » enriched with xPos column & compact Table vs xPos dumbbells alongside MC histograms. */
function StakesCard({ match, table, xpos }) {
  const { t, td, lang } = useI18n();
  const ids = [match.home.id, match.away.id];
  const row = tableRow(table, match.home.id) || tableRow(table, match.away.id);
  const projection = useSeasonProjection(match.leagueId, match.season);
  if (!row) return null;
  const slices = tableSlices(row.table.rows, ids);
  const league = projection && (!projection.format || projection.format === "league");
  const projected = league ? new Map(projectionRows(projection).map((r) => [r.id, r])) : new Map();
  const places = league ? new Map((projection.teams || []).map((t) => [t.id, t.places || []])) : new Map();
  const sideOf = (id) => (id === match.home.id ? "home" : id === match.away.id ? "away" : null);
  const ord = (n) => formatOrdinal(n, lang) || place(n);
  const xposByTeam = xpos?.byTeam || {};
  const hasXposCol = Object.keys(xposByTeam).length > 0;
  const dumbbellSides = ["home", "away"]
    .map((side) => (xpos?.[side] ? { side, team: match[side], ...xpos[side] } : null))
    .filter(Boolean);

  return (
    <Card title={td("match.preview.stakesTitle")} className={s.stakes} data-preview="stakes">
      <div className={s.stakesBody} data-projection={projected.size ? "" : undefined}>
        <div className={s.sliceColumn}>
          <table className={s.slice}>
            <thead>
              <tr>
                <th scope="col">#</th>
                <th scope="col">{t("ranking.club")}</th>
                <th scope="col">{t("competitions.colPlayed")}</th>
                <th scope="col">{t("competitions.colGD")}</th>
                <th scope="col">{t("competitions.colPts")}</th>
                {hasXposCol && (
                  <th scope="col" title={td("match.preview.xposTooltip")}>
                    xPos
                  </th>
                )}
              </tr>
            </thead>
            <tbody>
              {slices.map((rows, n) => (
                <React.Fragment key={n}>
                  {n > 0 && (
                    <tr className={s.gap} aria-hidden="true">
                      <td colSpan={hasXposCol ? 6 : 5}>⋯</td>
                    </tr>
                  )}
                  {rows.map((r) => (
                    <tr key={r.id} data-side={sideOf(r.id) || undefined} style={sideOf(r.id) ? { "--c": `var(--${sideOf(r.id)})` } : undefined}>
                      <td>{r.position}</td>
                      <td>
                        <span className={s.club}>
                          <ClubCrest club={r} size={16} />
                          {r.name}
                        </span>
                      </td>
                      <td>{r.played ?? "—"}</td>
                      <td>{isNumber(r.difference) ? (r.difference > 0 ? `+${r.difference}` : r.difference) : "—"}</td>
                      <td>
                        <b>{r.points}</b>
                      </td>
                      {hasXposCol && (
                        <td className={s.xposCell}>
                          {isNumber(xposByTeam[r.id]) ? ord(xposByTeam[r.id]) : "—"}
                        </td>
                      )}
                    </tr>
                  ))}
                </React.Fragment>
              ))}
            </tbody>
          </table>

          {dumbbellSides.length > 0 && (
            <div className={s.dumbbells}>
              {dumbbellSides.map((d) => {
                const denom = Math.max(1, d.leagueSize - 1);
                const posPct = (rank) => ((rank - 1) / denom) * 100;
                const tPos = posPct(d.tablePos);
                const xPos = posPct(d.xpos);
                const lo = Math.min(tPos, xPos);
                const hi = Math.max(tPos, xPos);
                const tip = td("match.preview.xposDumbbellTip", {
                  team: d.team?.name || "",
                  tablePos: ord(d.tablePos),
                  xpos: ord(d.xpos),
                });
                return (
                  <div key={d.side} className={s.dumbRow} title={tip}>
                    <span className={s.dumbTeam}>
                      <ClubCrest club={d.team} size={16} />
                      <span>{shortTeamName(d.team?.name)}</span>
                    </span>
                    <div className={s.dumbTrack}>
                      <span
                        className={s.dumbConn}
                        data-tone={d.delta > 0 ? "under" : "over"}
                        style={{ left: `${lo}%`, width: `${Math.max(0, hi - lo)}%` }}
                      />
                      <span className={`${s.dumbDot} ${s.dumbTable}`} style={{ left: `${tPos}%` }} />
                      <span className={`${s.dumbDot} ${s.dumbXpos}`} style={{ left: `${xPos}%` }} />
                    </div>
                  </div>
                );
              })}
              <div className={s.dumbLegend}>
                <span>
                  <i className={s.dumbTable} />
                  {td("match.preview.tablePosShort")}
                </span>
                <span>
                  <i className={s.dumbXpos} />
                  xPos
                </span>
                <span className={s.dumbRange}>
                  {ord(1)} → {ord(dumbbellSides[0].leagueSize)}
                </span>
              </div>
            </div>
          )}
        </div>

        {projected.size > 0 && (
          <div className={s.places}>
            {["home", "away"].map((side) => {
              const p = projected.get(match[side].id), shares = places.get(match[side].id) || [];
              if (!p || !shares.length) return null;
              const top = Math.max(...shares) || 1, n = shares.length;
              return (
                <div key={side} className={s.placeSide} style={{ "--c": `var(--${side})` }}>
                  <header>
                    <ClubCrest club={match[side]} size={16} />
                    <b>{match[side].name}</b>
                    <span className={s.projected}>{td("match.preview.projectedPtsEnd", { pts: number(p.projectedPoints, 0) })}</span>
                  </header>
                  <div className={s.placeBars} style={{ "--n": n }} role="img" aria-label={td("match.preview.projectedPlacesAria", { team: match[side].name })}>
                    {shares.map((v, i) => (
                      <b key={i} data-zone={i < 4 ? "top" : i >= n - 3 ? "bottom" : undefined} style={{ height: `${Math.max(2, (100 * v) / top)}%` }} title={`${ord(i + 1)} : ${share(v)}`} />
                    ))}
                  </div>
                  <div className={s.placeAxis} style={{ "--n": n }}>
                    <span style={{ gridColumn: 1 }}>{ord(1)}</span>
                    <span style={{ gridColumn: 4 }}>{ord(4)}</span>
                    <span style={{ gridColumn: n - 2 }}>{ord(n - 2)}</span>
                    <span style={{ gridColumn: n }}>{ord(n)}</span>
                  </div>
                  <div className={s.placeKeys}>
                    <span>
                      {td("match.preview.top4")} <b>{share(p.topFour)}</b>
                    </span>
                    {p.bottomThree !== null && (
                      <span>
                        {td("match.preview.bottom3")} <b>{share(p.bottomThree)}</b>
                      </span>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </Card>
  );
}

/** « Confrontations précédentes » (§ 81.8). */
function MeetingsCard({ match, fixtures }) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const ids = [match.home.id, match.away.id];
  const meetings = fixtures
    .filter((m) => m.status === "finished" && beforeMatch(m, match) && ids.includes(m.home.id) && ids.includes(m.away.id) && isNumber(m.home.score) && isNumber(m.away.score))
    .sort((a, b) => String(b.timeUtc || b.date).localeCompare(String(a.timeUtc || a.date)));
  if (!meetings.length) return null;
  const winner = (m) => (m.home.score === m.away.score ? null : m.home.score > m.away.score ? m.home.id : m.away.id);
  const record = { home: 0, draw: 0, away: 0 };
  for (const m of meetings) record[winner(m) === match.home.id ? "home" : winner(m) === match.away.id ? "away" : "draw"]++;
  const total = meetings.length;
  return (
    <Card title={td("match.prevMeetings")} className={s.meetings} data-preview="h2h">
      <div className={s.meetingsStack}>
        <div className={s.record}>
          <div data-record="">
            <span style={{ "--c": "var(--home)" }}>
              <b>{record.home}</b>
              <small>{match.home.name}</small>
            </span>
            <span>
              <b>{record.draw}</b>
              <small>{td("match.drawsPlural")}</small>
            </span>
            <span style={{ "--c": "var(--away)" }}>
              <b>{record.away}</b>
              <small>{match.away.name}</small>
            </span>
          </div>
          <div className={s.recordBar} aria-hidden="true">
            {["home", "draw", "away"].map((key) => record[key] > 0 && <span key={key} data-side={key} style={{ flex: record[key] / total }} />)}
          </div>
        </div>
        <ul className={s.tiles}>
          {meetings.slice(0, 6).map((m) => {
            const won = winner(m);
            const side = won === match.home.id ? "home" : won === match.away.id ? "away" : null;
            return (
              <li key={m.id} style={side ? { "--c": `var(--${side})` } : undefined}>
                <Link
                  href={f.href("/matchs/", { tab: "results", id: m.id, competition: m.leagueId || "", sourceSeason: m.season || "" })}
                  prefetch={false}
                >
                  <small>{formatShortDate(m.date, locale)}</small>
                  <span className={s.tileScore}>
                    <ClubCrest club={m.home} size={20} label={m.home.name} />
                    <b>
                      {m.home.score}–{m.away.score}
                    </b>
                    <ClubCrest club={m.away} size={20} label={m.away.name} />
                  </span>
                  <span className={s.tileWinner}>{side ? match[side].name : t("filters.result.draw")}</span>
                </Link>
              </li>
            );
          })}
        </ul>
      </div>
    </Card>
  );
}

/** Two cards on a row, of the same height; one alone takes the row. */
function Pair({ children, wide = false, bento = false }) {
  const cards = React.Children.toArray(children).filter(Boolean);
  if (!cards.length) return null;
  return (
    <div
      className={`${s.pair}${cards.length === 2 ? ` ${s.two}` : ""}${wide ? ` ${s.wide}` : ""}${bento ? ` ${s.bento}` : ""}`}
      data-preview-pair=""
    >
      {cards}
    </div>
  );
}

/** « Avant-match » before the kick-off. */
export default function MatchPreview({ match }) {
  const { t, td } = useI18n();
  const answer = useMatchForecast(match.id);
  const reading = matchForecastReading(answer, match.home?.name || t("filters.venue.home"), match.away?.name || t("filters.venue.away"));
  const clubs = useClubs(match);
  const absents = useUpcomingAbsences(match);
  const table = useCompetitionTable(match);
  const insightsRes = useMatchPreviewInsights(match.id);
  const insights = insightsRes.value;
  const ready = Boolean(clubs.value);

  const playerRows = useMemo(
    () => (ready ? keyPlayerRows(match, clubs, absents, insights) : []),
    [ready, match, clubs, absents, insights],
  );

  const hasAbsentsCard = Boolean(absents.loading || absents.home.state.value || absents.away.state.value);
  const hasStakes = Boolean(table && (tableRow(table, match.home.id) || tableRow(table, match.away.id)));

  return (
    <div className={s.preview}>
      {/* Top Bento Hero: Model Verdict (1.35fr) + Projected xG & Spotlights (1fr) */}
      <Pair bento>
        {reading && (
          <ModelVerdictCard
            match={match}
            answer={answer}
            reading={reading}
            clubs={clubs}
            absents={absents}
          />
        )}
        <ProjectedXgAndSpotlightsCard
          match={match}
          reading={reading}
          clubs={clubs}
          absents={absents}
        />
      </Pair>

      <MatchBroadcastCard match={match} />

      {ready ? (
        <>
          {/* Pair 1 (wide): Form 10 matches (+ last-6 delta & congestion) + Absents */}
          <Pair wide>
            <FormCard match={match} clubs={clubs} congestion={insights?.congestion || []} />
            {hasAbsentsCard && <CompactAbsencesCard match={match} absents={absents} />}
          </Pair>

          {/* Full-width flagship: Original Vega Matchup tactique */}
          {insights?.matchup && <MatchupTactique match={match} matchup={insights.matchup} />}

          {/* Full-width: Enriched Key Players */}
          {playerRows.length > 0 && (
            <MatchKeyPlayers match={match} rows={playerRows} season={clubs.value.season} />
          )}

          {/* Pair 2: Style de jeu & Repères (8 axes | Face-à-face) + Similar Sides */}
          <Pair>
            <StyleAndFaceCard match={match} clubs={clubs} style={insights?.style} />
            {insights?.similarSides && (
              <SimilarSidesCard match={match} similarSides={insights.similarSides} />
            )}
          </Pair>

          {/* Pair 3: L'enjeu au classement (+ xPos) + Confrontations précédentes */}
          <Pair>
            {hasStakes && <StakesCard match={match} table={table} xpos={insights?.xpos} />}
            <MeetingsCard match={match} fixtures={clubs.value.fixtures} />
          </Pair>
        </>
      ) : (
        <>
          {clubs.loading && <Skeleton data-page-loading="" label={td("match.preview.loading")} lines={6} />}
          {hasAbsentsCard && <CompactAbsencesCard match={match} absents={absents} />}
        </>
      )}

      {/* Full-width compact: Cotes du marché (auto-hides if no bookmaker odds) */}
      <MatchOdds match={match} />
    </div>
  );
}
