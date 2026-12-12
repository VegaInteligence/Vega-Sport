"use client";

import { CompetitionPicker } from "./CompetitionPicker.jsx";
/* Club profile tabs: identity rail and the overview, statistics, style,
 * matches and squad tabs (the player profile adapted to a club). */
import React, { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { Segments, Skeleton } from "./UI.jsx";
import { BookmarkButton } from "./ResearchUI.jsx";
import Icon from "./Icon.jsx";
import { PhoneFoldToggle, usePhoneFold } from "./PhoneFold.jsx";
import { useFootball } from "../hooks/FootballContext.jsx";
import useLiveScores from "../hooks/useLiveScores.js";
import { Term } from "./Hint.jsx";
import { PointsRaceLines, PointsPerMatch } from "./PointsRace.jsx";
import { useClubSquad, weightedAge } from "../services/profile-blocks.js";
import { json, useResource } from "../services/resources.js";
import { useClubRanking } from "../services/power-ranking.js";
import {
  liveForecast,
  share,
  shareTriplet,
  useMatchForecast,
} from "../services/forecasts.js";
import {
  isLiveWindow,
  isProvisionalFallbackWindow,
} from "../services/live-client.js";
import { liveTickState } from "../services/match-live.js";
import { matchForecast } from "../services/cup-matches.js";
import ClubInformation from "./ClubInformation.jsx";
import TeamHero from "./TeamHero.jsx";
import TopBarDetailActions from "./TopBarDetailActions.jsx";
import { PercentilePizza } from "./PlayerScoutCharts.jsx";
import {
  FAMILIES,
  METRICS,
  PERFORMANCE_KEYS,
  PHASES,
  competitionSelf,
  expectedCompetitions,
  opponentEloStrength,
  opponentStrength,
  rebase,
  useEuropeLevels,
  useLeagueCohort,
  usePreviousSeasonRows,
} from "../services/club-scout.js";
import {
  Card,
  Crest,
  FormStrip,
  GameState,
  GoalPeriods,
  Info,
  Kpis,
  LeaguePlot,
  LeagueTable,
  mixedReferential,
  MatchRowLink,
  MatchRows,
  MetricTable,
  PhaseBars,
  ShotPair,
  SituationTable,
  SquadTable,
  StyleSpectrum,
  XgTrend,
  clubStyles as c,
  dateShort,
  fmtNum,
  ordinal,
  styleTags,
} from "./ClubScoutUI.jsx";
import ClubSubstitutions from "./ClubSubstitutions.jsx";
import { AbsenceBoard, AbsenceCoverage, AbsenceMark } from "./Absences.jsx";
import { absenceView, useTeamAbsences } from "../services/team-absences.js";
import ClubPassingTriangle from "./ClubPassingTriangle.jsx";
import {
  goalsBesideXg,
  pairedPoints,
  pairedXg,
  partOf,
  seasonTotal,
} from "../services/club-supported.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import {
  formatClock,
  formatEuros,
  formatLocalizedDate,
  localizeClubFamily,
  localizeClubMetricLabel,
  localizeClubMetricShortLabel,
  localizeReferentialLabel,
} from "../i18n/details-client.js";
import s from "./ClubScoutTabs.module.css";

function competitionRecords(dossier) {
  const out = new Map();
  for (const row of dossier.allRows) {
    const key = row.match.leagueId;
    const entry = out.get(key) || {
      id: key,
      name: row.match.league,
      w: 0,
      d: 0,
      l: 0,
      gf: 0,
      ga: 0,
      matches: 0,
    };
    entry.matches++;
    entry[row.result === "V" ? "w" : row.result === "N" ? "d" : "l"]++;
    entry.gf += row.gf;
    entry.ga += row.ga;
    out.set(key, entry);
  }
  return [...out.values()].map((entry) => ({
    ...entry,
    imageUrl: dossier.competitions.find((comp) => comp.id === entry.id)
      ?.imageUrl,
  }));
}

/**
 * The head's crest and name (FAILURE_MODES § 86). `club` is the dossier, or what the page's read of the club gives
 * before it (clubEarly): the head starts the same either way.
 */
export function ClubHeroWho({ club }) {
  return (
    <div className="team-hero-who">
      <div className="team-hero-mark">
        <Crest club={club} className="crest team-hero-crest" />
      </div>
      <div className="team-hero-words">
        <h1 className="team-hero-name">{club.name}</h1>
        {club.league?.name && (
          <p className="team-hero-sub">
            <span>{club.league.name}</span>
          </p>
        )}
      </div>
    </div>
  );
}

/**
 * The club's head (FAILURE_MODES § 86, piste B): what the identity column said first, across the page. `segments`:
 * the bar's season and referential; then « Favoris » and « Rapport »; under them the league's rank, the Vega index,
 * the record, the goals, the xPts and the form.
 */
export function ClubHero({ dossier, segments }) {
  const f = useFootball();
  const { td, lang, locale } = useI18n();
  const self = dossier.self,
    r = self.record;
  const clubRanking = useClubRanking(dossier.season);
  const powerClub = useMemo(
    () =>
      (clubRanking?.value || []).find((row) => row.teamId === dossier.id) ||
      null,
    [clubRanking?.value, dossier.id],
  );
  // Points and xPts of the same matches (club-supported.js).
  const paired = pairedPoints(self);
  const gap = paired.delta;
  const form = Math.min(5, dossier.allRows.length);
  const on =
    paired.matches < r.matches
      ? td(pluralKey("club.hero.onMatches", paired.matches), {
          count: paired.matches,
        })
      : "";
  return (
    <>
      <TopBarDetailActions
        bookmark={{
          kind: "clubs",
          id: dossier.id,
          name: dossier.name,
          imageUrl: dossier.imageUrl,
          season: dossier.season,
        }}
        report={{
          href: f.href("/rapport/", { id: dossier.id }),
          label: td("club.hero.report"),
        }}
      />
      <TeamHero
        label={td("club.hero.aria")}
        tintOf={dossier}
        mark={<Crest club={dossier} className="crest team-hero-crest" />}
        name={dossier.name}
        sub={[
          dossier.league?.name,
          dossier.coach && td("club.hero.coachLine", { name: dossier.coach }),
          dossier.stadium,
        ]}
        segments={segments}
        actions={
          <>
            <BookmarkButton
              kind="clubs"
              id={dossier.id}
              name={dossier.name}
              imageUrl={dossier.imageUrl}
              season={dossier.season}
            />
            <Link
              prefetch={false}
              className="button button-secondary team-hero-report"
              href={f.href("/rapport/", { id: dossier.id })}
            >
              {td("club.hero.report")}
            </Link>
          </>
        }
        figures={[
          {
            key: "rank",
            label: dossier.league?.name || td("club.hero.standingsFallback"),
            value: ordinal(self.position, lang),
            note: td("club.hero.ptsMatches", {
              pts: r.points,
              matches: r.matches,
            }),
            lead: true,
          },
          {
            key: "index",
            label: td("club.hero.vegaIndex"),
            value:
              powerClub?.score != null
                ? fmtNum(powerClub.score, 0, false, locale)
                : "—",
            note:
              powerClub?.elo != null
                ? `Elo ${fmtNum(Math.round(powerClub.elo), 0, false, locale)}${
                    powerClub.rank ? ` · ${ordinal(powerClub.rank, lang)}` : ""
                  }`
                : null,
            lead: true,
          },
          {
            key: "record",
            label: td("club.hero.record"),
            value: `${r.w}-${r.d}-${r.l}`,
            note: td("club.hero.wdlLegend"),
          },
          {
            key: "goals",
            label: td("club.shots.fig.goals"),
            value: `${r.gf}–${r.ga}`,
            note: td("club.hero.forAgainst"),
          },
          {
            key: "xpts",
            label: "xPts",
            value: fmtNum(paired.expected, 1, false, locale),
            note: Number.isFinite(gap)
              ? td("club.hero.ptsVsExpected", {
                  delta: fmtNum(gap, 1, true, locale),
                  on,
                })
              : null,
            tone: Number.isFinite(gap) ? (gap >= 0 ? "up" : "down") : undefined,
          },
          {
            key: "form",
            label: td("club.hero.form"),
            value: <FormStrip rows={dossier.allRows} />,
            note: form
              ? td(pluralKey("club.hero.lastMatches", form), { count: form })
              : null,
            form: true,
          },
        ]}
      />
    </>
  );
}

/** The competitions the club played this season: matches, record, goals (the column's list, § 86). */
export function ClubCompetitions({ dossier }) {
  const { td } = useI18n();
  return (
    <ul className="team-comps">
      {competitionRecords(dossier).map((comp) => (
        <li key={comp.id}>
          <Crest club={comp} />
          <span>
            {comp.name}
            <small>
              {td("club.compRowMeta", {
                matches: comp.matches,
                w: comp.w,
                d: comp.d,
                l: comp.l,
                gf: comp.gf,
                ga: comp.ga,
              })}
            </small>
          </span>
        </li>
      ))}
    </ul>
  );
}

/**
 * The squad's value and average age as the club's record gives them today (shown for the season in progress only),
 * and the age weighted by the minutes played when the ages known cover enough of them. « Le club en bref » shows
 * them (§ 86; the identity column did before).
 */
function useSquadFacts(dossier) {
  const f = useFootball();
  const { td, lang, locale } = useI18n();
  const current =
    Boolean(dossier.season) && dossier.season === f?.manifest?.defaultSeason;
  const squad = useClubSquad(dossier.id, dossier.season, current).value;
  const ages = useAgeProfile(dossier.id, dossier.season).value;
  const weighted = weightedAge(ages?.minutesByAge);
  return [
    current &&
      squad && {
        label: td("club.squad.estValue"),
        value: formatEuros(squad.value, locale, td),
        note: !squad.league
          ? squad.top18Value
            ? td("club.squad.top18Value", {
                value: formatEuros(squad.top18Value, locale, td),
              })
            : ""
          : squad.league.valued === squad.league.clubs
            ? td("club.squad.valueRankAll", {
                rank: ordinal(squad.league.rank, lang),
                total: squad.league.clubs,
              })
            : td("club.squad.valueRankPartial", {
                rank: ordinal(squad.league.rank, lang),
                valued: squad.league.valued,
                total: squad.league.clubs,
              }),
      },
    current &&
      squad?.averageAge != null && {
        label: td("club.squad.avgAge"),
        value: td("club.squad.yearsVal", {
          value: fmtNum(squad.averageAge, 1, false, locale),
        }),
        note: squad.size
          ? td("club.squad.squadSizeNote", { count: squad.size })
          : td("club.squad.ofSquad"),
      },
    weighted && {
      label: td("club.squad.weightedAge"),
      value: td("club.squad.yearsVal", {
        value: fmtNum(weighted.age, 1, false, locale),
      }),
      note: td("club.squad.byMinutes"),
    },
  ].filter(Boolean);
}

/* --------------------------------------------------------- overview */

function readings(dossier) {
  const self = dossier.self;
  const ranked = Object.keys(METRICS)
    .filter(
      (key) =>
        METRICS[key].better !== 0 &&
        self.centiles[key] != null &&
        METRICS[key].family !== "results",
    )
    .map((key) => ({ key, centile: self.centiles[key] }));
  ranked.sort((a, b) => b.centile - a.centile);
  return {
    strengths: ranked.slice(0, 4),
    weaknesses: ranked.slice(-3).reverse(),
  };
}

function dossierCompetitionId(target) {
  if (!target) return null;
  if (target.referential) {
    return (
      target.referential.leagueId ||
      target.self?.rows?.[0]?.match?.leagueId ||
      null
    );
  }
  return target.league?.id || target.self?.rows?.[0]?.match?.leagueId || null;
}

/**
 * Points, goals and the expected table of one competition. A mixed
 * referential (several leagues) passes the club's own league instead: a
 * table across leagues with different calendars would not mean anything.
 * When the club is engaged in several competitions this season, the card
 * lets the visitor switch between them directly.
 */
export function ExpectedCard({ dossier, base = dossier }) {
  const { t, td, locale } = useI18n();
  const competitions = useMemo(
    () => expectedCompetitions(base, dossier),
    [base, dossier],
  );
  const defaultCompId =
    dossierCompetitionId(dossier) || competitions[0]?.id || null;
  const scopeKey = `${base?.id || dossier?.id || ""}|${base?.season || dossier?.season || ""}|${defaultCompId || ""}`;
  const [picked, setPicked] = useState({ scopeKey: null, id: null });
  const activeCompId =
    picked.scopeKey === scopeKey &&
    competitions.some((comp) => comp.id === picked.id)
      ? picked.id
      : defaultCompId;
  const selectedComp =
    competitions.find((comp) => comp.id === activeCompId) || null;
  const matchesDossier =
    !activeCompId || activeCompId === dossierCompetitionId(dossier);
  const matchesBase =
    !matchesDossier &&
    Boolean(base) &&
    activeCompId === dossierCompetitionId(base);
  const needsCohort = Boolean(selectedComp && !matchesDossier && !matchesBase);
  const cohortState = useLeagueCohort(needsCohort ? selectedComp : null);
  const rebased = useMemo(() => {
    if (!needsCohort || cohortState.status !== "ready" || !cohortState.value)
      return null;
    if (
      cohortState.value.league?.id &&
      cohortState.value.league.id !== selectedComp.id
    )
      return null;
    if (!cohortState.value.clubs?.some((club) => club.id === base.id))
      return null;
    return rebase(base, [cohortState.value], selectedComp.name);
  }, [needsCohort, cohortState.status, cohortState.value, base, selectedComp]);
  const localSelf = useMemo(
    () =>
      needsCohort && selectedComp
        ? competitionSelf(base, selectedComp.id)
        : null,
    [needsCohort, base, selectedComp],
  );
  const activeDossier = matchesDossier
    ? dossier
    : matchesBase
      ? base
      : rebased;
  const self = activeDossier ? activeDossier.self : localSelf || dossier.self;
  const leagueName =
    localizeReferentialLabel(
      selectedComp?.name || activeDossier?.league?.name || dossier.league?.name,
      td,
      t,
    ) || td("club.expected.ownLeague");
  // Each pair on the same matches; a season total on its own (club-supported.js).
  const points = pairedPoints(self),
    goals = goalsBesideXg(self),
    keeper = seasonTotal(self, "keeper").value;
  const on = (matches) =>
    matches > 0 && partOf(matches, self.record.matches)
      ? td(pluralKey("club.hero.onMatches", matches), { count: matches })
      : "";
  const tone = (value, better = 1) =>
    Number.isFinite(value) ? (value * better >= 0 ? c.up : c.down) : undefined;
  const hasXpts = (self.rows || []).some((row) => row.xpts != null);
  return (
    <Card
      fold
      className={s.expectedCard}
      title={td("club.expected.title")}
      term="Résultats et attendus"
      text={td("club.expected.text", { league: leagueName })}
      action={
        competitions.length > 1 && (
          <div onClick={(event) => event.stopPropagation()}>
            <Segments
              label={td("club.expected.competitionAria")}
              value={activeCompId}
              onChange={(id) => setPicked({ scopeKey, id })}
              items={competitions.map((comp) => [comp.id, comp.name])}
            />
          </div>
        )
      }
    >
      <dl className={`${c.facts} ${s.factsLine}`}>
        <div>
          <dt>
            <Term label="Points · xPts">{td("club.expected.ptsXpts")}</Term>
          </dt>
          <dd>
            {fmtNum(points.actual, 0, false, locale)} ·{" "}
            {fmtNum(points.expected, 1, false, locale)}
          </dd>
          <small className={tone(points.delta)}>
            {td("club.expected.ptsDelta", {
              delta: fmtNum(points.delta, 1, true, locale),
              on: on(points.matches),
            })}
          </small>
        </div>
        <div>
          <dt>
            <Term label="Buts · xG">{td("club.expected.goalsXg")}</Term>
          </dt>
          <dd>
            {fmtNum(goals.for.goals, 0, false, locale)} ·{" "}
            {fmtNum(goals.for.xg, 1, false, locale)}
          </dd>
          <small className={tone(goals.for.delta)}>
            {td("club.expected.goalsDelta", {
              delta: fmtNum(goals.for.delta, 1, true, locale),
              on: on(goals.for.matches),
            })}
          </small>
        </div>
        <div>
          <dt>
            <Term label="Encaissés · xG contre">
              {td("club.expected.concededXg")}
            </Term>
          </dt>
          <dd>
            {fmtNum(goals.against.goals, 0, false, locale)} ·{" "}
            {fmtNum(goals.against.xg, 1, false, locale)}
          </dd>
          <small className={tone(goals.against.delta, -1)}>
            {td("club.expected.goalsDelta", {
              delta: fmtNum(goals.against.delta, 1, true, locale),
              on: on(goals.against.matches),
            })}
          </small>
        </div>
        <div>
          <dt>
            <Term label="Buts évités par le gardien">
              {td("club.expected.keeperPrevented")}
            </Term>
          </dt>
          <dd>{fmtNum(keeper, 1, true, locale)}</dd>
          <small>{td("club.expected.keeperSub")}</small>
        </div>
      </dl>
      <div className={s.expectedGrid}>
        <div className={s.expectedSide}>
          {hasXpts ? (
            <>
              <PointsRaceLines rows={self.rows} />
              <PointsPerMatch rows={self.rows} />
            </>
          ) : (
            <p className={c.muted}>{td("club.xg.notSpecified")}</p>
          )}
        </div>
        {activeDossier ? (
          <LeagueTable dossier={activeDossier} sort="xpts" compact />
        ) : cohortState.status === "error" ? (
          <div className={s.expectedTableState} role="alert">
            <p className={c.muted}>
              {td("club.expected.tableUnavailable", { league: leagueName })}
            </p>
            {cohortState.retry && (
              <button
                type="button"
                className={s.cardLink}
                onClick={cohortState.retry}
              >
                {t("errors.retry")}
              </button>
            )}
          </div>
        ) : cohortState.status === "ready" ? (
          <p className={c.muted}>
            {td("club.expected.tableUnavailable", { league: leagueName })}
          </p>
        ) : (
          <Skeleton
            kind="table"
            lines={8}
            label={td("club.expected.loadingTable", { league: leagueName })}
          />
        )}
      </div>
    </Card>
  );
}

export function Overview({ dossier, onTab, base = dossier }) {
  const { t, td, lang, locale } = useI18n();
  // On a phone the profile card opens on the radar.
  const readingFold = usePhoneFold();
  const self = dossier.self,
    v = self.values,
    total = dossier.clubs.length;
  // xG for minus against on the matches that know both (club-supported.js).
  const xgPaired = pairedXg(self);
  const { strengths, weaknesses } = readings(dossier);
  const squad = useSquadFacts(base);
  const pctSep = lang === "fr" ? " %" : "%";
  const pizza = PERFORMANCE_KEYS.map((key) => ({
    key,
    label: localizeClubMetricShortLabel(key, td, METRICS[key].label),
    percentile: self.centiles[key],
    value: v[key],
    decimals: METRICS[key].digits,
    signed: METRICS[key].signed,
    unit: METRICS[key].unit,
    rank: self.ranks[key],
    peers: total,
  }));
  return (
    <div className={c.stack}>
      <Kpis
        items={[
          [
            td("club.metric.ppm"),
            fmtNum(v.ppm, 2, false, locale),
            `${ordinal(self.ranks.ppm, lang)} / ${total}`,
            undefined,
            "Points / match",
          ],
          [
            td("club.shots.fig.goals"),
            `${self.record.gf}–${self.record.ga}`,
            td("club.kpi.goalsPerMatch", {
              gf: fmtNum(v.goalsFor, 2, false, locale),
              ga: fmtNum(v.goalsAgainst, 2, false, locale),
            }),
            undefined,
            "Buts",
          ],
          [
            td("club.sitTable.xgFor"),
            fmtNum(v.xg, 2, false, locale),
            `${ordinal(self.ranks.xg, lang)} / ${total}`,
            undefined,
            "xG pour",
          ],
          [
            td("club.sitTable.xgAgainst"),
            fmtNum(v.xga, 2, false, locale),
            `${ordinal(self.ranks.xga, lang)} / ${total}`,
            undefined,
            "xG contre",
          ],
          [
            td("club.kpi.diffXgMatch"),
            fmtNum(xgPaired.perMatch, 2, true, locale),
            td("club.kpi.forMinusAgainst"),
            Number.isFinite(xgPaired.perMatch)
              ? xgPaired.perMatch >= 0
                ? "up"
                : "down"
              : undefined,
            "Diff. xG / match",
          ],
          [
            td("club.kpi.cleanSheets"),
            `${fmtNum(v.cleanSheets, 0, false, locale)}${pctSep}`,
            td("club.kpi.matchesCount", {
              count: self.rows?.length
                ? self.rows.filter((row) => row.ga === 0).length
                : (self.cleanSheetsCount ?? 0),
            }),
            undefined,
            "Sans encaisser",
          ],
        ]}
      />
      <Card
        title={td("club.perf.title")}
        term="Profil tactique"
        text={td("club.perf.text", {
          total,
          league:
            localizeReferentialLabel(dossier.league?.name, td, t) ||
            td("club.expected.ownLeague"),
        })}
      >
        <div className={s.profileGrid} {...readingFold.fold}>
          <PercentilePizza items={pizza} cohort={total} size={440} grow={1} />
          <PhoneFoldToggle
            {...readingFold.toggle}
            label={td("club.perf.foldToggle")}
          />
          <div className={`${s.profileSide} phone-fold-part`}>
            <div>
              <h4 className={s.subTitle}>{td("club.perf.phasesHeading")}</h4>
              <PhaseBars dossier={dossier} phases={PHASES} />
            </div>
            <div className={s.reading}>
              <div>
                <h4>{td("club.perf.strengths")}</h4>
                <ul>
                  {strengths.map(({ key, centile }) => (
                    <li key={key}>
                      <span>
                        {localizeClubMetricLabel(key, td, METRICS[key].label)}
                      </span>
                      <b>P{centile}</b>
                    </li>
                  ))}
                </ul>
              </div>
              <div>
                <h4>{td("club.perf.watchOut")}</h4>
                <ul>
                  {weaknesses.map(({ key, centile }) => (
                    <li key={key}>
                      <span>
                        {localizeClubMetricLabel(key, td, METRICS[key].label)}
                      </span>
                      <b>P{centile}</b>
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          </div>
        </div>
        <div className={s.profileTags}>
          <div className={c.tags}>
            {styleTags(self, td).map((tag) => (
              <span key={tag} className={c.tag}>
                {tag}
              </span>
            ))}
          </div>
          <button className={s.railLink} onClick={() => onTab("style")}>
            {td("club.perf.seeStyle")}
          </button>
        </div>
      </Card>
      <ExpectedCard
        dossier={mixedReferential(dossier) ? base : dossier}
        base={base}
      />
      <div className={`${c.grid2} ${c.matchPair}`}>
        <Card
          title={td("club.lastMatches.title")}
          term="Derniers matchs"
          text={td("club.lastMatches.text")}
          action={
            <button className={s.cardLink} onClick={() => onTab("matches")}>
              {td("club.lastMatches.allMatches")}
            </button>
          }
        >
          <MatchRows rows={dossier.allRows} limit={6} />
        </Card>
        <Card
          title={td("club.upcoming.title")}
          term="Prochains matchs"
          text={td("club.upcoming.text")}
        >
          <Upcoming dossier={base} />
        </Card>
      </div>
      <ClubInformation
        dossier={base}
        squad={squad}
        competitions={<ClubCompetitions dossier={base} />}
      />
    </div>
  );
}

export function Upcoming({ dossier, limit = 6 }) {
  const { t, td, lang, locale } = useI18n();
  const shown = dossier.upcoming.slice(0, limit);
  const f = useFootball();
  // The summary refreshes on focus even while the detailed dossier stays cached.
  const summary = f?.data;
  const sameClubRead =
    summary?.meta?.actor?.kind === "club" &&
    summary.meta.actor.id === dossier.id &&
    summary.meta.currentSeason === dossier.season;
  const currentForecasts = new Map();
  for (const fixture of sameClubRead ? summary.fixtures || [] : []) {
    if (fixture.status && fixture.status !== "not_started") {
      currentForecasts.set(fixture.id, null);
    } else if (Object.hasOwn(fixture, "forecast")) {
      currentForecasts.set(fixture.id, fixture.forecast);
    }
  }
  const [now, setNow] = useState(() => Date.now());
  const liveCandidateIds = useMemo(
    () =>
      shown
        .filter(
          (m) =>
            isLiveWindow(m, now) ||
            isProvisionalFallbackWindow(m, now) ||
            m.status === "in_play",
        )
        .map((m) => m.id),
    [shown, now],
  );
  useEffect(() => {
    if (liveCandidateIds.length) {
      const id = window.setInterval(() => setNow(Date.now()), 30_000);
      return () => window.clearInterval(id);
    }
    const curNow = Math.max(now, Date.now());
    let nextWake = Infinity;
    for (const m of shown) {
      if (m.status !== "not_started") continue;
      const ko = Date.parse(m.timeUtc || "");
      if (!Number.isFinite(ko)) continue;
      const openAt = ko - 30 * 60_000;
      if (openAt > curNow && openAt < nextWake) nextWake = openAt;
    }
    if (!Number.isFinite(nextWake)) return undefined;
    const delay = Math.min(3_600_000, Math.max(1_000, nextWake - curNow));
    const timer = window.setTimeout(() => setNow(Date.now()), delay);
    return () => window.clearTimeout(timer);
  }, [liveCandidateIds.length, shown, now]);
  const liveScores = useLiveScores(
    liveCandidateIds,
    liveCandidateIds.length > 0,
  );
  const opponentOf = (match) =>
    match.home.id === dossier.id ? match.away : match.home;
  // An opponent outside the league (Europe, cups) is placed by its club Elo among the
  // league's clubs; the Elo is read only when such an opponent is on the list.
  const foreign = shown.some(
    (match) => !dossier.clubs.some((club) => club.id === opponentOf(match).id),
  );
  const levels = useEuropeLevels(foreign);
  if (!dossier.upcoming.length)
    return <p className={c.muted}>{td("club.upcoming.empty")}</p>;
  return (
    <div className={c.matchList}>
      {shown.map((match) => {
        const home = match.home.id === dossier.id;
        const baseForecast = currentForecasts.has(match.id)
          ? currentForecasts.get(match.id)
          : match.forecast;
        const ld = liveScores[match.id] || null;
        const inWin = isLiveWindow(match, now);
        const isTermFeed = Boolean(
          ld && (ld.status === "finished" || ld.status === "abandoned"),
        );
        const hasLiveEntry = Boolean(
          ld &&
          ld.status !== "scheduled" &&
          (inWin || isTermFeed || match.status === "in_play"),
        );
        const liveTick = hasLiveEntry
          ? liveTickState(ld, { isLive: true, kickoffText: "", t, now })
          : null;
        const coreInPlay = !liveTick && match.status === "in_play";
        const coreSuspended = !liveTick && match.status === "suspended";
        const liveOdds =
          liveTick && liveTick.tone && liveTick.tone !== "over"
            ? liveForecast(
                baseForecast,
                match.rates,
                ld,
                f?.manifest?.inplayModel,
                { now },
              )
            : null;
        // Hide static pre-match chances while live (feed or core in_play), suspended, or finished provisionally;
        // show live probabilities when isLive.
        const forecast = liveTick
          ? liveOdds?.isLive
            ? liveOdds
            : null
          : coreInPlay || coreSuspended
            ? null
            : baseForecast;
        const parisMatchDate =
          match.timeUtc && Number.isFinite(Date.parse(match.timeUtc))
            ? formatLocalizedDate(match.timeUtc, locale, {
                day: "numeric",
                month: "short",
                timeZone: "Europe/Paris",
              })
            : dateShort(match.date, locale);
        const livePenSuffix = liveTick?.penalties
          ? ` (${liveTick.penalties[0]}–${liveTick.penalties[1]} ${t("common.penaltiesShort")})`
          : "";
        const liveScoreLabel = liveTick
          ? liveTick.isOver && liveTick.scores
            ? `${liveTick.scores[0]}–${liveTick.scores[1]}${livePenSuffix}`
            : liveTick.scores
              ? `${liveTick.scores[0]}–${liveTick.scores[1]}${livePenSuffix} · ${liveTick.clock}`
              : liveTick.clock
          : coreInPlay
            ? Number.isFinite(match.home?.score) &&
              Number.isFinite(match.away?.score)
              ? `${match.home.score}–${match.away.score} · ${t("common.live")}`
              : t("common.live")
            : coreSuspended
              ? Number.isFinite(match.home?.score) &&
                Number.isFinite(match.away?.score)
                ? `${match.home.score}–${match.away.score} · ${t("calendar.suspended")}`
                : t("calendar.suspended")
              : null;
        const opponent = opponentOf(match);
        // A member of the reference keeps its place; a difficulty needs a measured centile
        // (never level 1 by default), and the label says which of the two is missing.
        const member = dossier.clubs.find((club) => club.id === opponent.id);
        const byElo = !member && levels.status === "ready";
        const strength = member
          ? opponentStrength(dossier, opponent.id)
          : byElo
            ? opponentEloStrength(dossier, levels.value.levels, opponent.id)
            : null;
        const measured = Boolean(strength) && Number.isFinite(strength.centile);
        const pending = !member && levels.status === "loading";
        const level = measured
          ? Math.max(1, Math.ceil(strength.centile / 20))
          : 0;
        return (
          <MatchRowLink
            className={c.matchRow}
            key={match.id}
            match={
              liveTick
                ? { ...match, status: liveTick.isOver ? "finished" : "in_play" }
                : match
            }
          >
            <span className={c.matchDate}>{parisMatchDate}</span>
            <span className={c.muted} style={{ fontSize: 11 }}>
              {td(home ? "club.homeAbbr" : "club.awayAbbr")}
            </span>
            <span className={c.matchOpp}>
              <Crest club={opponent} />
              <span className={c.oppText}>
                <span>
                  {opponent.name}
                  {member?.position != null && (
                    <small> · {ordinal(member.position, lang)}</small>
                  )}
                </span>
                {/* On a narrow card the difficulty's column is hidden: the chances come under the name. */}
                <UpcomingChances
                  matchId={match.id}
                  forecast={forecast}
                  home={home}
                  narrow
                />
              </span>
            </span>
            <span className={c.matchScore}>
              {liveScoreLabel ||
                (match.timeUtc ? formatClock(match.timeUtc, locale) : "—")}
            </span>
            <span
              title={
                measured
                  ? member
                    ? td("club.upcoming.diffLeagueTip", {
                        centile: strength.centile,
                      })
                    : td("club.upcoming.diffEloTip", {
                        elo: Math.round(strength.elo),
                        centile: strength.centile,
                      })
                  : member
                    ? td("club.upcoming.noXgTip")
                    : pending
                      ? undefined
                      : td("club.upcoming.noEloTip")
              }
            >
              <span className={c.difficultyCell}>
                {measured ? (
                  <span
                    className={c.difficulty}
                    aria-label={td("club.upcoming.diffAria", { level })}
                  >
                    {[1, 2, 3, 4, 5].map((i) => (
                      <i key={i} data-on={i <= level} />
                    ))}
                  </span>
                ) : (
                  <small className={c.muted}>
                    {member
                      ? td("club.upcoming.insufficientData")
                      : pending
                        ? "…"
                        : td("club.upcoming.noElo")}
                  </small>
                )}
                <UpcomingChances
                  matchId={match.id}
                  forecast={forecast}
                  home={home}
                />
              </span>
            </span>
            <span className={c.matchComp}>{match.league}</span>
          </MatchRowLink>
        );
      })}
    </div>
  );
}

/** The club's chances in a match to come, from its side: win, draw, loss. Nothing without a forecast.
 * The club read gives each match to come its forecast (null without one); a read before it gives
 * none, and the match's own read is asked (GH139). */
function UpcomingChances({
  matchId,
  forecast: supplied,
  home,
  narrow = false,
}) {
  const { td } = useI18n();
  const carried = supplied !== undefined;
  const own = useMatchForecast(matchId, !carried)?.forecast;
  const forecast = matchForecast(carried ? supplied : own);
  if (!forecast) return null;
  const pct = supplied?.isLive ? shareTriplet(forecast.home, forecast.draw, forecast.away, true) : null;
  const parts = [
    ["V", td("club.upcoming.win"), home ? forecast.home : forecast.away, home ? pct?.home : pct?.away],
    ["N", td("club.upcoming.draw"), forecast.draw, pct?.draw],
    ["D", td("club.upcoming.loss"), home ? forecast.away : forecast.home, home ? pct?.away : pct?.home],
  ];
  const label = parts
    .map(([, word, value, text]) => `${word} ${text ?? share(value)}`)
    .join(", ");
  return (
    <span
      className={`${c.chances}${narrow ? ` ${c.chancesNarrow}` : ""}`}
      role="img"
      aria-label={label}
      title={label}
    >
      <span className={c.chancesBar}>
        {parts.map(([key, , value]) => (
          <i
            key={key}
            data-result={key}
            style={{ flexGrow: Math.max(value, 0.02) }}
          />
        ))}
      </span>
      <span className={c.chancesShares}>
        {parts.map(([key, , value, text]) => (
          <b key={key} data-result={key}>
            {text ?? share(value)}
          </b>
        ))}
      </span>
    </span>
  );
}

/* ------------------------------------------------------- statistics */

export function Statistics({ dossier }) {
  const { td } = useI18n();
  const families = Object.keys(FAMILIES).filter(
    (key) =>
      key !== "physical" ||
      Object.keys(METRICS).some(
        (m) =>
          METRICS[m].family === "physical" && dossier.self?.values?.[m] != null,
      ),
  );
  const [family, setFamily] = useState("all");
  const activeFamily =
    family === "all" || families.includes(family) ? family : "all";
  const shown = activeFamily === "all" ? families : [activeFamily];
  return (
    <div className={c.stack}>
      <div className={s.toolbar}>
        <Segments
          label={td("club.stats.familyAria")}
          value={activeFamily}
          onChange={setFamily}
          items={[
            ["all", td("club.stats.all")],
            ...families.map((key) => [
              key,
              localizeClubFamily(key, td, FAMILIES[key]),
            ]),
          ]}
        />
      </div>
      <div className={c.stack}>
        {shown.map((key) => {
          const title = localizeClubFamily(key, td, FAMILIES[key]);
          const keys = Object.keys(METRICS).filter(
            (m) =>
              METRICS[m].family === key &&
              (key !== "physical" ||
                dossier.self?.values?.[m] != null ||
                dossier.stats?.[m]?.median != null),
          );
          return (
            <Card key={key} title={title} term={FAMILIES[key]}>
              <MetricTable
                dossier={dossier}
                keys={keys}
                caption={title}
              />
            </Card>
          );
        })}
      </div>
      <p className={c.note}>{td("club.stats.footnote")}</p>
    </div>
  );
}

/* ------------------------------------------------------------ style */

export function Style({ dossier }) {
  const { td, locale } = useI18n();
  const tags = styleTags(dossier.self, td);
  return (
    <div className={c.stack}>
      <div className={`${c.columns} ${c.fillRow}`}>
        <div className={c.stack}>
          <Card
            title={td("club.style.title")}
            term="Identité de jeu"
            text={td("club.style.text")}
          >
            {tags.length > 0 && (
              <div className={c.tags} style={{ marginBottom: 18 }}>
                {tags.map((tag) => (
                  <span key={tag} className={c.tag}>
                    {tag}
                  </span>
                ))}
              </div>
            )}
            <StyleSpectrum dossier={dossier} />
          </Card>
          <Card
            title={td("club.style.systemsTitle")}
            term="Systèmes utilisés"
            text={td("club.style.systemsText")}
          >
            {dossier.formations.length ? (
              <div className={c.tableScroll}>
                <table className={c.table}>
                  <thead>
                    <tr>
                      <th scope="col">
                        <Term label="Système">
                          {td("club.style.colSystem")}
                        </Term>
                      </th>
                      <th scope="col">
                        <Term label="MJ">{td("club.squadTable.mp")}</Term>
                      </th>
                      <th scope="col">
                        <Term label="V-N-D">{td("club.style.colWdl")}</Term>
                      </th>
                      <th scope="col">
                        <Term label="Buts">{td("club.shots.fig.goals")}</Term>
                      </th>
                      <th scope="col">
                        <Term label="Pts / match">{td("club.metric.ppm")}</Term>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {dossier.formations.map((f) => (
                      <tr key={f.formation}>
                        <th scope="row">{f.formation}</th>
                        <td>{f.matches}</td>
                        <td>
                          {f.wins}-{f.draws}-{f.losses}
                        </td>
                        <td>
                          {f.goalsFor}–{f.goalsAgainst}
                        </td>
                        <td>
                          {fmtNum(
                            (3 * f.wins + f.draws) / f.matches,
                            2,
                            false,
                            locale,
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className={c.muted}>{td("club.style.noSystem")}</p>
            )}
          </Card>
        </div>
        <div className={c.stack}>
          <Card
            className={c.grow}
            title={td("club.style.mapTitle")}
            term="Carte des styles"
            text={td("club.style.mapText")}
          >
            <LeaguePlot
              dossier={dossier}
              x="possession"
              y="ppda"
              invertY
              fill
              yLabel={td("club.style.ppdaAxis")}
              quadrants={[
                [td("club.style.qPressNoBall"), "top-left"],
                [td("club.style.qDomPress"), "top-right"],
                [td("club.style.qLowBlock"), "bottom-left"],
                [td("club.style.qPatientPoss"), "bottom-right"],
              ]}
            />
          </Card>
          <Card
            title={td("club.style.chancesTitle")}
            term="Comment le club se procure ses occasions"
            text={td("club.style.chancesText")}
          >
            <SituationTable profile={dossier.shotsAll} />
          </Card>
        </div>
      </div>
      <ClubPassingTriangle id={dossier.id} season={dossier.season} />
    </div>
  );
}

/* ----------------------------------------------------------- matches */

export function Matches({ dossier }) {
  const { td } = useI18n();
  const comps = useMemo(() => {
    const seen = new Map();
    for (const row of dossier.allRows)
      seen.set(row.match.leagueId, row.match.league);
    return [...seen];
  }, [dossier]);
  const [scope, setScope] = useState("all");
  const previous = usePreviousSeasonRows(dossier.id, dossier.season);
  const rows =
    scope === "all"
      ? dossier.allRows
      : dossier.allRows.filter((row) => row.match.leagueId === scope);
  return (
    <div className={c.stack}>
      <Card
        title={td("club.matches.xgTrendTitle")}
        term="Dynamique des xG"
        text={td("club.matches.allComps")}
      >
        <XgTrend rows={dossier.allRows} previous={previous} />
      </Card>
      <div className={c.grid2}>
        <Card
          className={c.fillCard}
          title={td("club.matches.goalPeriodsTitle")}
          term="Buts par période"
          text={td("club.matches.goalPeriodsText")}
        >
          <GoalPeriods times={dossier.summary.goalTimes} />
        </Card>
        <Card
          title={td("club.matches.gameStateTitle")}
          term="États de match"
          text={td("club.matches.gameStateText")}
        >
          <GameState states={dossier.states} />
        </Card>
      </div>
      <ClubSubstitutions id={dossier.id} season={dossier.season} />
      <Card
        title={td("club.matches.shotMapsTitle")}
        term="Cartes des tirs"
        text={td("club.matches.allComps")}
      >
        <ShotPair profile={dossier.shotsAll} />
      </Card>
      <Card
        title={td("club.lastMatches.allMatches")}
        term="Tous les matchs"
        action={
          comps.length > 1 && (
            <CompetitionPicker
              value={scope}
              onChange={setScope}
              competitions={comps.map(([id, name]) => ({ id, name }))}
            />
          )
        }
      >
        <MatchRows rows={rows} />
      </Card>
    </div>
  );
}

/* ------------------------------------------------------------- squad */

const AGE_BANDS = [
  ["< 21", 21],
  ["21–23", 24],
  ["24–26", 27],
  ["27–29", 30],
  ["30–32", 33],
  ["33 +", Infinity],
];

function useAgeProfile(id, season) {
  return useResource(
    `team-age-profile:${id}:${season}`,
    ({ signal }) =>
      json(
        `/api/teams/${encodeURIComponent(id)}/age-profile?${new URLSearchParams({ season })}`,
        { signal },
      ).then((body) => body.data),
    Boolean(id && season),
  );
}

function SquadAgeProfile({ id, season }) {
  const { td, lang, locale } = useI18n();
  const { value, loading, error } = useAgeProfile(id, season);
  const bands = AGE_BANDS.map(() => 0);
  let total = 0;
  for (const { age, minutes } of value?.minutesByAge || []) {
    total += minutes;
    if (age != null && age >= 0)
      bands[AGE_BANDS.findIndex(([, limit]) => age < limit)] += minutes;
  }
  const covered = bands.reduce((sum, minutes) => sum + minutes, 0);
  const pctSep = lang === "fr" ? " %" : "%";

  return (
    <Card
      title={td("club.age.title")}
      term="Profil d’âge de l’effectif"
      text={td("club.age.text")}
    >
      {loading ? (
        <Skeleton label={td("club.age.loading")} lines={2} />
      ) : error || !covered ? (
        <p className={c.note}>{td("club.age.unavailable")}</p>
      ) : (
        <>
          <div className={s.ages}>
            {AGE_BANDS.map(([label], index) => {
              const share = (100 * bands[index]) / covered;
              return (
                <div key={label}>
                  <span style={{ height: `${share * 1.6}px` }} />
                  <b>
                    {fmtNum(share, 1, false, locale)}
                    {pctSep}
                  </b>
                  <small>{label}</small>
                </div>
              );
            })}
          </div>
          <p className={c.note}>
            {td("club.age.knownNote", {
              covered: fmtNum(covered, 0, false, locale),
              total: fmtNum(total, 0, false, locale),
              pct: fmtNum((100 * covered) / total, 1, false, locale),
            })}
          </p>
        </>
      )}
    </Card>
  );
}

export function Squad({ dossier }) {
  const { td, lang, locale } = useI18n();
  const squad = dossier.squad;
  const top = [...squad.profiles]
    .map((p) => ({
      ...p,
      ga: (p.stats.goals?.sum || 0) + (p.stats.assists?.sum || 0),
    }))
    .filter((p) => p.ga > 0)
    .sort((a, b) => b.ga - a.ga)
    .slice(0, 8);
  const maxGa = Math.max(1, ...top.map((p) => p.ga));
  const absent = useTeamAbsences(dossier.id);
  const absences = absenceView(absent.value);
  const pctSep = lang === "fr" ? " %" : "%";
  return (
    <div className={c.stack}>
      {/* Its place is kept while it is read; nobody out, a squad not read or a failed read: no card. */}
      {absent.loading && !absent.value ? (
        <Card title={td("match.absents")} term="Absents">
          <AbsenceBoard loading />
        </Card>
      ) : (
        absences?.rows.length > 0 && (
          <Card
            title={td("match.absents")}
            term="Absents"
            action={<AbsenceCoverage view={absences} />}
          >
            <AbsenceBoard view={absences} />
          </Card>
        )
      )}
      <Kpis
        items={[
          [
            td("club.squad.playersUsed"),
            fmtNum(squad.used, 0, false, locale),
            td("club.squad.allCompsLower"),
            undefined,
            "Joueurs utilisés",
          ],
          [
            td("club.squad.top11Minutes"),
            `${fmtNum(squad.topElevenMinuteShare, 0, false, locale)}${pctSep}`,
            td("club.squad.concentrationNote"),
            undefined,
            "Minutes des 11 plus utilisés",
          ],
          [
            td("club.squad.retainedStarters"),
            squad.continuity == null
              ? "—"
              : `${fmtNum(squad.continuity, 1, false, locale)} / 11`,
            td("club.squad.matchToMatch"),
            undefined,
            "Titulaires reconduits",
          ],
          [
            td("club.squad.knownLineups"),
            `${squad.lineupMatches} / ${dossier.allRecord.matches}`,
            td("club.squad.fullStartXI"),
            undefined,
            "Compositions connues",
          ],
        ]}
      />
      <div className={c.grid2}>
        <Card
          title={td("club.squad.directContribTitle")}
          term="Contributions directes"
          text={td("club.squad.directContribText")}
        >
          <div className={s.contrib}>
            {top.map((p) => (
              <div key={p.id}>
                <span>{p.name}</span>
                <span className={s.contribBar}>
                  <i
                    style={{
                      width: `${(100 * (p.stats.goals?.sum || 0)) / maxGa}%`,
                    }}
                  />
                  <i
                    style={{
                      width: `${(100 * (p.stats.assists?.sum || 0)) / maxGa}%`,
                    }}
                  />
                </span>
                <b>
                  {p.stats.goals?.sum || 0} + {p.stats.assists?.sum || 0}
                </b>
              </div>
            ))}
          </div>
          <div className={c.trendLegend} style={{ marginTop: 10 }}>
            <span>
              <i style={{ background: "var(--accent)" }} />{" "}
              {td("club.shots.fig.goals")}
            </span>
            <span>
              <i style={{ background: "var(--mq-series-3)" }} />{" "}
              {td("club.squad.assistsLegend")}
            </span>
          </div>
        </Card>
        <SquadAgeProfile id={dossier.id} season={dossier.season} />
      </div>
      <Card
        title={td("club.squad.playingTimeTitle")}
        term="Temps de jeu et contributions"
        text={td("club.squad.playingTimeText")}
      >
        <SquadTable
          dossier={dossier}
          mark={(id) => (
            <AbsenceMark
              absence={absences?.byPlayer.get(id)}
              asOf={absences?.asOf}
            />
          )}
        />
      </Card>
    </div>
  );
}

/* -------------------------------------------------------- comparison */
