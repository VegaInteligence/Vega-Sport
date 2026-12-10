"use client";
import React, { useState } from "react";
import BackLink from "../components/BackLink.jsx";
import { useSearchParams } from "next/navigation";
import Layout from "../components/Layout.jsx";
import { Card, Grade, Segments, Skeleton } from "../components/UI.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { number } from "../services/format.js";
import { matchGrade10, matchGradeForDisplay } from "../services/grades.js";
import { useResource } from "../services/resources.js";
import {
  reportImageUrl,
  reportSlug,
  reportUrl,
  REPORT_TITLES,
} from "../services/reports.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatOrdinal } from "../i18n/engine.js";
import { localizeMetricLabel, localizePositionBucket } from "../i18n/domain.js";
import {
  localizeReportSlideTitle,
  localizeReportThread,
} from "../i18n/details-client.js";

/** The report of a player, a club or a match (/rapport/?id=…): six images for a thread on X,
 * and the technical version, every figure in full, to print. */
export default function ReportPage() {
  const { lang, t } = useI18n();
  const params = useSearchParams();
  const f = useFootballData();
  const id = params.get("id") || "",
    season = params.get("season") || "";
  const [view, setView] = useState("thread");
  const resource = useResource(
    `report:${id}:${season}`,
    () =>
      fetch(reportUrl(id, season)).then((r) =>
        r.ok
          ? r.json()
          : Promise.reject(
              new Error(
                r.status === 404
                  ? t("report.notFound")
                  : t("report.tempUnavailable"),
              ),
            ),
      ),
    Boolean(id),
  );
  const report = resource.value;
  const back =
    report &&
    (report.kind === "player"
      ? f.href("/joueurs/", { id })
      : report.kind === "club"
        ? f.href("/clubs/", { id })
        : f.href("/matchs/", { id }));
  return (
    <Layout
      path="/rapport/"
      title={
        report
          ? t("report.titleNamed", { title: report.title })
          : t("report.title")
      }
    >
      {!id ? (
        <p className="notice">{t("report.openFromProfile")}</p>
      ) : resource.loading ? (
        <Skeleton data-page-loading="" label={t("report.loading")} lines={6} />
      ) : resource.error || !report ? (
        <p role="alert" className="notice notice-warning">
          {resource.error || t("report.unavailable")}
        </p>
      ) : (
        <>
          <div className="report-head" data-secondary-nav="row">
            <BackLink
              className="inline-link"
              href={back}
              label={t("report.backToProfile")}
            />
            <Segments
              label={t("report.versionAria")}
              value={view}
              onChange={setView}
              items={[
                ["thread", t("report.threadTab")],
                ["technical", t("report.technicalTab")],
              ]}
            />
          </div>
          {view === "thread" ? (
            <Thread report={report} season={season} lang={lang} />
          ) : (
            <Technical report={report} />
          )}
        </>
      )}
    </Layout>
  );
}

function Thread({ report, season, lang }) {
  const { t, td, locale } = useI18n();
  const [copied, setCopied] = useState(false);
  const text = localizeReportThread(report, td, lang, locale);
  // Each image names the page's language, French too: the CDN keeps such an address for everyone.
  const urls = [1, 2, 3, 4, 5, 6].map((n) =>
    reportImageUrl(report.id, n, season, lang),
  );
  const all = () =>
    urls.forEach((url, i) => {
      const a = document.createElement("a");
      a.href = url;
      a.download = `${reportSlug(report)}-${i + 1}.png`;
      setTimeout(() => a.click(), i * 400);
    });
  return (
    <>
      <Card title={t("report.threadCard")}>
        <p className="card-note">{t("report.threadNote")}</p>
        <textarea className="report-text" readOnly value={text} rows={4} />
        <div className="report-actions">
          <button
            className="button button-secondary"
            onClick={() =>
              navigator.clipboard?.writeText(text).then(() => setCopied(true))
            }
          >
            {copied ? t("report.copied") : t("report.copyText")}
          </button>
          <button className="button button-secondary" onClick={all}>
            {t("report.downloadAll")}
          </button>
        </div>
      </Card>
      <div className="report-images">
        {urls.map((url, i) => {
          const slideTitle = localizeReportSlideTitle(
            report.kind,
            i,
            td,
            REPORT_TITLES[report.kind][i],
          );
          return (
            <figure key={url} className="report-image">
              <img
                src={url}
                alt={t("report.imageAlt", { title: slideTitle, index: i + 1 })}
                loading={i < 2 ? "eager" : "lazy"}
                width={1080}
                height={1350}
              />
              <figcaption>
                <span>{`${i + 1}. ${slideTitle}`}</span>
                <a
                  className="inline-link"
                  href={url}
                  download={`${reportSlug(report)}-${i + 1}.png`}
                >
                  {t("report.download")}
                </a>
              </figcaption>
            </figure>
          );
        })}
      </div>
    </>
  );
}

const fmt = (value, digits = 0) =>
  value == null ? "—" : number(value, digits);
const pct = (value) => (value == null ? "—" : `${number(value, 1)} %`);

function Table({ caption, head, rows }) {
  return (
    <div className="table-scroll">
      <table className="data-table report-table">
        {caption ? <caption className="sr-only">{caption}</caption> : null}
        <thead>
          <tr>
            {head.map((h, i) => (
              <th key={i} scope="col">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>
              {row.map((cell, j) => (
                <td key={j}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Technical({ report }) {
  const { locale, t } = useI18n();
  return (
    <div className="report-technical">
      <div className="report-actions report-print-hide">
        <button
          className="button button-secondary"
          onClick={() => window.print()}
        >
          {t("report.printPdf")}
        </button>
      </div>
      {report.kind === "player" ? (
        <PlayerTechnical r={report} />
      ) : report.kind === "club" ? (
        <ClubTechnical r={report} />
      ) : (
        <MatchTechnical r={report} />
      )}
      <p className="card-note">
        {t("report.generatedFooter", {
          date: new Date(report.generatedAt).toLocaleDateString(locale),
        })}
      </p>
    </div>
  );
}

function PlayerTechnical({ r }) {
  const { lang, t: tr } = useI18n();
  const p = r.player,
    s = r.seasonStats,
    t = s.totals,
    per = s.per90;
  const stat = (key, digits = 0) => [
    localizeMetricLabel(key, tr),
    fmt(t[key], digits),
    fmt(per[key], 2),
  ];
  const footLabel = p.foot ? tr(`report.foot.${p.foot}`) : "—";
  return (
    <>
      <Card title={tr("report.identity")}>
        <Table
          caption={tr("report.identity")}
          head={["", ""]}
          rows={[
            [
              tr("ranking.club"),
              p.team ? `${p.team.name} (${p.team.league || ""})` : "—",
            ],
            [
              tr("home.colPosition"),
              p.position ? localizePositionBucket(p.position, tr) : "—",
            ],
            [
              tr("report.age"),
              p.age == null
                ? "—"
                : tr("report.ageYears", { age: p.age, birthDate: p.birthDate }),
            ],
            [
              tr("report.height"),
              p.heightCm ? `${p.heightCm} ${lang === "ru" ? "см" : "cm"}` : "—",
            ],
            [tr("report.strongFoot"), footLabel],
            [tr("report.contract"), p.contractUntil || "—"],
            [
              tr("report.vegaScore"),
              r.power?.score == null
                ? "—"
                : tr("report.vegaScoreLine", {
                    score: fmt(r.power.score),
                    rank: formatOrdinal(r.power.rank, lang),
                    roleRank: formatOrdinal(r.power.roleRank, lang),
                    roleCount: fmt(r.power.roleCount),
                    provisional: r.power.provisional
                      ? tr("report.provisionalSuffix")
                      : "",
                  }),
            ],
            [
              tr("report.seasonGrade"),
              s.grade == null
                ? "—"
                : tr("report.seasonGradeLine", {
                    grade: fmt(matchGrade10(s.grade), 1),
                    graded: s.graded,
                  }),
            ],
          ]}
        />
      </Card>
      <Card title={tr("report.seasonAllComps", { season: r.season })}>
        <Table
          caption={tr("report.seasonStatsCaption")}
          head={[
            tr("report.statCol"),
            tr("players.basisTotal"),
            tr("players.basisPer90"),
          ]}
          rows={[
            [tr("report.matchesStarts"), `${s.matches} (${s.starts})`, ""],
            [tr("report.minutes"), fmt(s.minutes), ""],
            stat("goals"),
            stat("assists"),
            stat("xg", 2),
            stat("xa", 2),
            stat("shots"),
            stat("shotsOnTarget"),
            stat("chancesCreated"),
            stat("bigChancesCreated"),
            stat("passesAccurate"),
            stat("passesFinalThird"),
            stat("touchesBox"),
            stat("dribbles"),
            stat("duelsWon"),
            stat("duelsLost"),
            stat("tackles"),
            stat("interceptions"),
            stat("recoveries"),
          ]}
        />
      </Card>
      {r.power?.blocks?.length ? (
        <Card title={tr("report.profileByPhase")}>
          <Table
            caption={tr("report.profileCaption")}
            head={[
              tr("report.phaseCol"),
              tr("report.rolePercentileCol"),
              tr("report.contributionCol"),
            ]}
            rows={r.power.blocks.map((b) => [
              b.label,
              fmt(b.percentile, 1),
              fmt(b.contribution, 2),
            ])}
          />
        </Card>
      ) : null}
      <Card title={tr("report.allMatches")}>
        <Table
          caption={tr("ranking.matches")}
          head={[
            tr("report.dateCol"),
            tr("ui.competition"),
            tr("report.opponentCol"),
            tr("report.scoreCol"),
            tr("report.minShort"),
            tr("report.gradeCol"),
            tr("report.goalsShort"),
            tr("report.assistsShort"),
            "xG",
            "xA",
            tr("metrics.shots"),
            tr("report.onTargetCol"),
            tr("report.chancesShort"),
            tr("report.passesCol"),
            tr("report.duelsCol"),
          ]}
          rows={r.appearances
            .slice()
            .reverse()
            .map((a) => [
              a.date || "—",
              a.league || "—",
              `${a.home ? "" : "@ "}${a.opponent || "?"}`,
              a.score || "—",
              a.minutes,
              a.grade == null ? "—" : <Grade value={a.grade} scale={10} />,
              a.goals,
              a.assists,
              fmt(a.xg, 2),
              fmt(a.xa, 2),
              a.shots,
              a.shotsOnTarget,
              a.chancesCreated,
              fmt(a.passesAccurate),
              fmt(a.duelsWon),
            ])}
        />
      </Card>
      {r.values.history.length ? (
        <Card title={tr("report.marketValue")}>
          <Table
            caption={tr("report.valuesCaption")}
            head={[tr("report.dateCol"), tr("report.valueCol")]}
            rows={r.values.history
              .slice()
              .reverse()
              .map((v) => [v.date, `${number(v.valueEur / 1e6, 1)} M€`])}
          />
        </Card>
      ) : null}
    </>
  );
}

function ClubTechnical({ r }) {
  const { lang, t } = useI18n();
  const rec = r.record,
    o = r.outlook;
  return (
    <>
      <Card title={t("report.theClub")}>
        <Table
          caption={t("report.theClub")}
          head={["", ""]}
          rows={[
            [t("report.leagueCol"), r.club.league || "—"],
            [
              t("report.vegaScore"),
              r.power
                ? t("report.clubPowerLine", {
                    score: fmt(r.power.score),
                    rank: formatOrdinal(r.power.rank, lang),
                    of: r.power.of,
                    elo: fmt(r.power.elo),
                    change: `${r.power.eloChange >= 0 ? "+" : ""}${fmt(r.power.eloChange)}`,
                  })
                : t("report.outsideTop200"),
            ],
            [
              t("report.recordCol"),
              t("report.clubRecordLine", {
                matches: rec.matches,
                wins: rec.wins,
                draws: rec.draws,
                losses: rec.losses,
                points: rec.points,
              }),
            ],
            [
              t("metrics.goals"),
              t("report.clubGoalsLine", {
                forGoals: rec.goalsFor,
                againstGoals: rec.goalsAgainst,
              }),
            ],
            [
              "xG",
              t("report.clubXgLine", {
                xgFor: fmt(rec.xgFor, 1),
                xgAgainst: fmt(rec.xgAgainst, 1),
              }),
            ],
          ]}
        />
      </Card>
      <Card title={t("report.allMatches")}>
        <Table
          caption={t("ranking.matches")}
          head={[
            t("report.dateCol"),
            t("ui.competition"),
            t("report.opponentCol"),
            t("report.scoreCol"),
            t("report.resultCol"),
            t("report.xgForCol"),
            t("report.xgAgainstCol"),
          ]}
          rows={r.matches
            .slice()
            .reverse()
            .map((m) => [
              m.date,
              m.league || "—",
              `${m.home ? "" : "@ "}${m.opponent.name || "?"}`,
              `${m.scored}-${m.conceded}`,
              m.result || "—",
              fmt(m.xgFor, 2),
              fmt(m.xgAgainst, 2),
            ])}
        />
      </Card>
      <Card title={t("report.thePlayers")}>
        <Table
          caption={t("nav.players")}
          head={[
            t("home.colPlayer"),
            t("ranking.matches"),
            t("report.minutes"),
            t("report.seasonGradeCol"),
            t("metrics.goals"),
            t("report.assistsShort"),
            "xG",
            "xA",
          ]}
          rows={r.players.map((p) => [
            p.name || "—",
            p.matches,
            fmt(p.minutes),
            p.grade == null ? "—" : <Grade value={p.grade} scale={10} />,
            p.goals,
            p.assists,
            fmt(p.xg, 2),
            fmt(p.xa, 2),
          ])}
        />
      </Card>
      {o ? (
        <Card title={t("report.endOfSeasonProjection")}>
          <p className="card-note">
            {t("report.projectionNote", {
              played: o.played,
              points: o.points,
              position: formatOrdinal(o.position, lang),
              projected: fmt(o.projectedPoints, 1),
            })}
          </p>
          <Table
            caption={t("report.placeOddsCaption")}
            head={[t("report.placeCol"), t("report.chanceCol")]}
            rows={o.places.map((x, i) => [formatOrdinal(i + 1, lang), pct(x)])}
          />
        </Card>
      ) : null}
      {r.upcoming.length ? (
        <Card title={t("report.nextMatches")}>
          <Table
            caption={t("calendar.upcoming")}
            head={[
              t("report.dateCol"),
              t("ui.competition"),
              t("report.opponentCol"),
              t("filters.result.win"),
              t("filters.result.draw"),
              t("filters.result.loss"),
            ]}
            rows={r.upcoming.map((m) => [
              m.date,
              m.league || "—",
              `${m.home ? "" : "@ "}${m.opponent || "?"}`,
              m.win == null ? "—" : `${m.win} %`,
              m.draw == null ? "—" : `${m.draw} %`,
              m.loss == null ? "—" : `${m.loss} %`,
            ])}
          />
        </Card>
      ) : null}
    </>
  );
}

function MatchTechnical({ r }) {
  const { lang, t } = useI18n();
  const m = r.match;
  const minutes = r.timeline.filter((p) => p.minute % 15 === 0);
  return (
    <>
      <Card title={t("report.theMatch")}>
        <Table
          caption={t("report.theMatch")}
          head={["", ""]}
          rows={[
            [
              t("ui.competition"),
              [
                m.league,
                m.round ? t("report.roundWord", { round: m.round }) : null,
              ]
                .filter(Boolean)
                .join(" · ") || "—",
            ],
            [t("report.dateCol"), m.date || "—"],
            [
              t("report.scoreCol"),
              m.home.score == null
                ? t("report.toBePlayed")
                : `${m.home.name} ${m.home.score} – ${m.away.score} ${m.away.name}`,
            ],
            [t("report.stadium"), m.stadium || "—"],
            [t("report.referee"), m.referee || "—"],
            [
              t("report.kickoffForecast"),
              r.before
                ? t("report.forecastLine", {
                    home: r.before.home,
                    draw: r.before.draw,
                    away: r.before.away,
                  })
                : "—",
            ],
          ]}
        />
      </Card>
      <Card title={t("report.statsTitle")}>
        <Table
          caption={t("report.statsTitle")}
          head={[m.home.name, "", m.away.name]}
          rows={r.stats.map((s) => [s.homeText, s.label, s.awayText])}
        />
      </Card>
      <Card title={t("report.allPlayerGrades")}>
        <Table
          caption={t("report.gradesCaption")}
          head={[
            t("home.colPlayer"),
            t("report.teamCol"),
            t("home.colPosition"),
            t("report.minShort"),
            t("metrics.goals"),
            t("report.assistsShort"),
            t("report.gradeCol"),
          ]}
          rows={r.grades.map((p) => [
            p.name,
            p.team,
            p.position ? localizePositionBucket(p.position, t) : "—",
            p.minutes,
            p.goals,
            p.assists,
            p.grade == null ? (
              "—"
            ) : (
              <Grade value={matchGradeForDisplay(p)} scale={10} />
            ),
          ])}
        />
      </Card>
      {minutes.length ? (
        <Card title={t("report.winProbTitle")}>
          <Table
            caption={t("report.winProbCaption")}
            head={[
              t("report.minuteCol"),
              m.home.name,
              t("filters.result.draw"),
              m.away.name,
            ]}
            rows={minutes.map((p) => [
              formatOrdinal(p.minute, lang),
              pct(p.home * 100),
              pct(p.draw * 100),
              pct(p.away * 100),
            ])}
          />
        </Card>
      ) : null}
    </>
  );
}
