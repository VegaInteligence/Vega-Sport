"use client";
import React, { useMemo, useState } from "react";
import { Segments, Skeleton } from "./UI.jsx";
import Icon from "./Icon.jsx";
import { useCardFold } from "./PhoneFold.jsx";
import {
  cohortTraits,
  rankMetric,
  roleAssessments,
  SCOUT_METRICS,
  similarPlayers,
} from "../services/scouting.js";
import { normalizeText } from "../services/format.js";
import { percentile } from "../services/player-profile.js";
import {
  aggregateSeason,
  contributionRate,
  seasonMetric,
} from "../services/season-player.js";
import { number } from "../services/format.js";
import { gradeTone, matchGrade10, seasonGrade } from "../services/grades.js";
import { advancedMetric } from "./PlayerAdvancedStats.jsx";
import {
  fmt,
  LineChart,
  PercentileBadge,
  PercentileBar,
  PercentilePizza,
  RadarChart,
  SeriesLegend,
  TipBody,
  ToneLegend,
  toneClass,
} from "./PlayerScoutCharts.jsx";
import { PlayStyleCard } from "./PlayerStyleCards.jsx";
import { clubStyles as c } from "./ClubScoutUI.jsx";
import { Hint, Term } from "./Hint.jsx";
import { explain } from "../services/glossary.js";
import { seasonShort } from "../services/previous-season.js";
import usePreviousSeason from "../hooks/usePreviousSeason.js";
import { RankingTrigger } from "./RankingDialog.jsx";
import { PlayerScoutExtrasHonours, PlayerScoutExtrasTiles } from "./PlayerScoutRail.jsx";
import PlayerSwap from "./PlayerSwap.jsx";
import FormBars from "./FormBars.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { useGlossary } from "../i18n/glossary-client.js";
import { formatOrdinal, pluralKey } from "../i18n/engine.js";
import {
  formatDayMonthIso,
  formatLocalizedNumber,
  localizePeerGroup,
  localizePlayerFamily,
  localizePlayerMetricShort,
  localizePlayerStyleTag,
  localizeResultLetter,
  localizeRoleProfile,
} from "../i18n/details-client.js";
import s from "./PlayerScout.module.css";

/** Metric families of mock-up C, filled with the PitchAPI indicators. */
export function scoutFamilies(group) {
  const families = [
    {
      id: "finishing",
      title: "Finition",
      keys: [
        "goals",
        "xg",
        "npxg",
        "xgot",
        "shots",
        "shotsOnTarget",
        "touchesBox",
      ],
    },
    {
      id: "creation",
      title: "Création",
      keys: ["assists", "xa", "chancesCreated", "bigChancesCreated"],
    },
    {
      id: "progression",
      title: "Progression",
      keys: ["dribbles", "passesFinalThird", "touches"],
    },
    {
      id: "passing",
      title: "Passe",
      keys: ["passesAccurate", "passesAttempted", "passAccuracy"],
    },
    {
      id: "defending",
      title: "Défense",
      keys: [
        "defensiveActions",
        "tackles",
        "interceptions",
        "recoveries",
        "duelsWon",
        "duelRate",
        "clearances",
        "blocks",
      ],
    },
    {
      id: "security",
      title: "Sécurité de balle",
      keys: ["duelsLost", "dispossessed", "wasFouled", "fouls"],
    },
  ];
  return group === "G"
    ? [
        { id: "keeper", title: "Gardien", keys: ["saves", "goalsPrevented"] },
        ...families,
      ]
    : families;
}

/** Pizza axes per position line, ordered by phase of play. */
const PIZZA_KEYS = {
  G: [
    "saves",
    "goalsPrevented",
    "passesAccurate",
    "passAccuracy",
    "touches",
    "recoveries",
    "clearances",
  ],
  D: [
    "chancesCreated",
    "passesFinalThird",
    "passesAccurate",
    "passAccuracy",
    "touches",
    "duelsWon",
    "duelRate",
    "tackles",
    "interceptions",
    "recoveries",
    "clearances",
    "blocks",
  ],
  M: [
    "goals",
    "xg",
    "chancesCreated",
    "passesFinalThird",
    "dribbles",
    "passesAccurate",
    "passAccuracy",
    "touches",
    "duelsWon",
    "tackles",
    "interceptions",
    "recoveries",
  ],
  O: [
    "goals",
    "xg",
    "shots",
    "shotsOnTarget",
    "touchesBox",
    "assists",
    "chancesCreated",
    "bigChancesCreated",
    "passesFinalThird",
    "dribbles",
    "duelsWon",
    "recoveries",
  ],
};
PIZZA_KEYS.F = PIZZA_KEYS.O;

const SHORT = {
  xg: "xG",
  shotsOnTarget: "Tirs cadrés",
  touchesBox: "Ballons dans la surface",
  bigChancesCreated: "Grosses occasions",
  passesFinalThird: "Passes dernier tiers",
  duelRate: "Duels gagnés %",
  goalsPrevented: "Buts évités",
};
const label = (key) => SHORT[key] || SCOUT_METRICS[key]?.label || key;
const localizedLabel = (key, t, td) =>
  localizePlayerMetricShort(key, t, td, label(key));
// A statistic's sentence: by its full name, else its short one, else its definition.
const metricHint = (key, glossary, lang) =>
  explain(SCOUT_METRICS[key]?.label, glossary) ||
  explain(label(key), glossary) ||
  (lang === "fr" ? SCOUT_METRICS[key]?.description : null) ||
  null;
const total = (profile, key) => {
  const stat = profile.stats?.[key];
  return stat?.count ? stat.sum : null;
};
/** A match's goals and assists in a grade tooltip: an unknown one is « — », never 0 (VI-23 stage 7, §16.3). */
const observed = (value) => (Number.isFinite(value) ? value : "—");
const goalsAndAssists = (row) =>
  `${observed(row.goals)} / ${observed(row.assists)}`;
const shortDate = (value, locale = "fr-FR") =>
  value ? formatDayMonthIso(value, locale) || "—" : "—";

/** `fold`: on a phone the card shows closed, its heading alone (PhoneFold). */
function Card({ title, term, text, actions, children, fold = false, className = "" }) {
  const f = useCardFold(fold, title);
  return (
    <section className={`${s.card} ${className}`.trim()} {...f.section}>
      <div className={s.cardHead} {...f.head}>
        <div>
          <h3>
            <Term label={term || title}>{title}</Term>
          </h3>
          {text && <p className={f.part || undefined}>{text}</p>}
        </div>
        {actions}
        {f.button}
      </div>
      {f.wrap(children)}
    </section>
  );
}

function Pending({ ready, children }) {
  const { td } = useI18n();
  return ready ? (
    children
  ) : (
    <Skeleton label={td("player.loadingPeers")} lines={2} />
  );
}

/** The season's six figures, for every competition or the one picked in the bar. */
function SeasonKpis({ profile, season, scope }) {
  const { t, td, locale } = useI18n();
  const subject = useMemo(
    () =>
      scope === "all"
        ? profile
        : aggregateSeason(
            profile.rows.filter((row) => row.league === scope),
            profile.id,
          ),
    [scope, profile],
  );
  const goals = total(subject, "goals");
  const assists = total(subject, "assists");
  const xg = seasonMetric(subject, "xg", "total");
  const xa = seasonMetric(subject, "xa", "total");
  // Only on goals and assists known on every match (VI-23 N9): an unknown one is no zero.
  const rate = contributionRate(subject);
  const partial = (metric) =>
    metric.count > 0 && metric.count < subject.matches
      ? td("player.overview.partial")
      : "";
  const kpis = [
    [
      "Matchs",
      td("player.tab.games"),
      formatLocalizedNumber(subject.matches, 0, locale),
      subject.knownStarts > 0
        ? td(pluralKey("player.overview.starts", subject.starts), {
            count: formatLocalizedNumber(subject.starts, 0, locale),
          })
        : null,
    ],
    [
      "Minutes",
      t("report.minutes"),
      formatLocalizedNumber(subject.minutes, 0, locale),
      subject.matches
        ? td("player.overview.minPerMatch", {
            minutes: formatLocalizedNumber(subject.minutes / subject.matches, 0, locale),
          })
        : null,
    ],
    [
      "Buts",
      t("home.goals"),
      goals == null ? "—" : formatLocalizedNumber(goals, 0, locale),
      xg.count
        ? `xG ${formatLocalizedNumber(xg.value, 2, locale)}${partial(xg)}`
        : null,
    ],
    [
      "Passes décisives",
      t("metrics.assists"),
      assists == null ? "—" : formatLocalizedNumber(assists, 0, locale),
      xa.count
        ? `xA ${formatLocalizedNumber(xa.value, 2, locale)}${partial(xa)}`
        : null,
    ],
    [
      "Note / match",
      td("player.overview.matchGradeAvg"),
      subject.grade == null ? "—" : formatLocalizedNumber(matchGrade10(subject.grade), 1, locale),
      subject.grade == null ? null : td("player.tile.outOf10"),
    ],
    [
      "Min. par but ou PD",
      td("player.overview.minPerContrib"),
      rate ? `${formatLocalizedNumber(rate.minutes, 0, locale)}′` : "—",
      rate
        ? td(pluralKey("player.overview.contributions", rate.count), {
            count: formatLocalizedNumber(rate.count, 0, locale),
          })
        : null,
    ],
  ];
  return (
    <section
      className={s.block}
      aria-label={td("player.overview.seasonAria", { season })}
    >
      <div className={s.kpis}>
        {kpis.map(([termLabel, title, value, note]) => (
          <div className={s.kpi} key={termLabel}>
            <span>
              <Term label={termLabel}>{title}</Term>
            </span>
            <strong>{value}</strong>
            {note && <small>{note}</small>}
          </div>
        ))}
      </div>
    </section>
  );
}

/** A family's score out of 100: the mean centile of its ranked indicators. */
function familyScores(target, cohorts, group) {
  return scoutFamilies(group).map((section) => {
    const centiles = section.keys
      .map((key) => {
        const definition = SCOUT_METRICS[key];
        if (!definition?.rankable) return null;
        const ranked = rankMetric(target, key, cohorts);
        if (ranked.percentile == null) return null;
        return definition.lowerIsBetter ? 100 - ranked.percentile : ranked.percentile;
      })
      .filter((value) => value != null);
    return {
      ...section,
      label: section.title,
      value: centiles.length
        ? Math.round(centiles.reduce((sum, value) => sum + value, 0) / centiles.length)
        : null,
    };
  });
}

/** `own`'s items with their rank among the same items of `others` (higher is better). */
function withRanks(own, others) {
  return own.map((item) => {
    if (item.value == null) return item;
    const values = others
      .map((list) => list.find((other) => other.id === item.id)?.value)
      .filter((value) => value != null);
    return {
      ...item,
      rank: 1 + values.filter((value) => value > item.value).length,
      of: values.length + 1,
    };
  });
}

/** The club card's phase bars, for a player's roles or skills: name, rank, bar, value. */
function RankedBars({ items }) {
  const { td, lang, locale } = useI18n();
  return (
    <div className={s.roleBars}>
      {items.map((item) => (
        <div className={s.roleBar} key={item.id}>
          <span>
            <Term label={item.termLabel || item.label}>
              {item.displayLabel || item.label}
            </Term>
            <small>
              {item.rank
                ? td("player.overview.rankOf", {
                    rank: formatOrdinal(item.rank, lang),
                    total: formatLocalizedNumber(item.of, 0, locale),
                  })
                : td("player.chart.unrankedLower")}
            </small>
          </span>
          {item.value == null ? <span /> : <PercentileBar value={Math.round(item.value)} />}
          <strong>{item.value == null ? "—" : Math.round(item.value)}</strong>
        </div>
      ))}
    </div>
  );
}

// Plain-language tags from the player's centiles at his position, like the club's
// style tags: a tag needs the indicator in his position's top fifth.
const STYLE_TAGS = [
  ["goals", "Marque beaucoup"],
  ["touchesBox", "Présent dans la surface"],
  ["shots", "Tente souvent sa chance"],
  ["shotsOnTarget", "Cadre ses tirs"],
  ["dribbles", "Dribbleur"],
  ["chancesCreated", "Crée des occasions"],
  ["passesFinalThird", "Fait avancer le jeu"],
  ["passAccuracy", "Passe sûre"],
  ["touches", "Très impliqué dans le jeu"],
  ["duelRate", "Gagne ses duels"],
  ["recoveries", "Récupérateur"],
  ["interceptions", "Lit les trajectoires"],
  ["tackles", "Tacleur"],
  ["clearances", "Solide dans sa surface"],
  ["saves", "Beaucoup d’arrêts"],
  ["goalsPrevented", "Évite des buts"],
];
export function playerStyleTags(metrics, limit = 6, td = null) {
  return STYLE_TAGS.map(([key, tag]) => ({
    key,
    tag,
    percentile: metrics.get(key)?.percentile,
  }))
    .filter((item) => item.percentile != null && item.percentile >= 80)
    .sort((a, b) => b.percentile - a.percentile)
    .slice(0, limit)
    .map((item) => (td ? localizePlayerStyleTag(item.key, td, item.tag) : item.tag));
}

/** His highest and lowest centiles in one table: strengths first, then weaknesses. */
function TraitTable({ high, low, metrics }) {
  const { t, td, lang, locale } = useI18n();
  const glossary = useGlossary(lang);
  if (!high.length && !low.length)
    return <p className={s.note}>{td("player.overview.noRankable")}</p>;
  const row = (item) => {
    const metric = metrics.get(item.key);
    const percentile = metric?.percentile ?? item.percentile;
    const displayLabel = localizedLabel(item.key, t, td);
    return (
      <tr key={item.key} className={toneClass(percentile)}>
        <th scope="row">
          <RankingTrigger target={{ type: "metric", key: item.key }}>
            {displayLabel}
          </RankingTrigger>
          <Hint text={metricHint(item.key, glossary, lang)} label={displayLabel} />
        </th>
        <td>
          {formatLocalizedNumber(item.value, metric?.decimals ?? 2, locale, {
            unit: metric?.unit || "",
          })}
          {metric?.unit ? "" : " /90"}
        </td>
        <td>
          {percentile == null ? "—" : Math.round(percentile)}
          <i
            className={s.traitBar}
            style={{ "--w": `${percentile ?? 0}%` }}
            aria-hidden="true"
          />
        </td>
      </tr>
    );
  };
  return (
    <table className={s.traitTable}>
      <thead>
        <tr>
          <th scope="col">{td("player.stats.colIndicator")}</th>
          <th scope="col">{td("player.chart.value")}</th>
          <th scope="col">{td("player.chart.percentile")}</th>
        </tr>
      </thead>
      {high.length > 0 && <tbody>{high.map(row)}</tbody>}
      {low.length > 0 && <tbody>{low.map(row)}</tbody>}
    </table>
  );
}

const ordinalP = (value) => `P${Math.round(value)}`;

/** Plain-language summary written from the player's own figures. */
function ScoutReading({ profile, best, traits }) {
  const { t, td, locale } = useI18n();
  const goals = seasonMetric(profile, "goals", "per90");
  const assists = seasonMetric(profile, "assists", "per90");
  const andWord = td("player.overview.and");
  // Only the rates the player's matches know (VI-23 N8): an unknown one is not a zero.
  const production = [
    goals.value != null &&
      td("player.overview.readingGoalUnit", {
        value: formatLocalizedNumber(goals.value, 2, locale),
      }),
    assists.value != null &&
      td("player.overview.readingAssistUnit", {
        value: formatLocalizedNumber(assists.value, 2, locale),
      }),
  ].filter(Boolean);
  const lines = [
    best &&
      td("player.overview.readingBestRole", {
        role: localizeRoleProfile(best.id, td, best.label).toLowerCase(),
        value: Math.round(best.value),
        peers: localizePeerGroup(profile.role, td),
      }),
    traits.high.length > 0 &&
      td("player.overview.readingStrengths", {
        items: traits.high
          .slice(0, 2)
          .map(
            (item) =>
              `${localizedLabel(item.key, t, td).toLowerCase()} (${ordinalP(item.percentile)})`,
          )
          .join(andWord),
      }),
    production.length > 0 &&
      td("player.overview.readingProd", {
        items: production.join(andWord),
        grade:
          profile.grade != null
            ? td("player.overview.readingVegaGrade", {
                grade: formatLocalizedNumber(matchGrade10(profile.grade), 1, locale),
              })
            : "",
      }),
    traits.low.length > 0 &&
      td("player.overview.readingWatch", {
        item: `${localizedLabel(traits.low[0].key, t, td).toLowerCase()} (${ordinalP(traits.low[0].percentile)})`,
      }),
  ].filter(Boolean);
  if (!lines.length)
    return <p className={s.note}>{td("player.overview.notEnoughRanked")}</p>;
  return (
    <ul className={s.summary}>
      {lines.map((line) => (
        <li key={line}>{line}</li>
      ))}
    </ul>
  );
}

/** A rated match as the form chart draws it, read from the player's side; a match the
 *  page has no details for keeps its grade but no invented opponent, score or result. */
function formItem(row, match) {
  const sides = match?.home && match?.away ? [match.home, match.away] : null;
  const own = sides?.find((side) => side.id === row.teamId);
  const other = own && sides.find((side) => side !== own);
  const score =
    other && [own.score, other.score].every(Number.isFinite)
      ? { for: own.score, against: other.score }
      : null;
  return {
    key: row.id || row.matchId,
    matchId: row.matchId,
    grade: row.grade,
    date: row.date,
    home: other ? own === match.home : null,
    opponent: other ? { name: other.name, imageUrl: other.imageUrl ?? null } : null,
    score,
    result: score
      ? score.for > score.against
        ? "V"
        : score.for < score.against
          ? "D"
          : "N"
      : null,
    competition: row.league || "",
    minutes: row.minutes,
    goalsAssists: goalsAndAssists(row),
  };
}

function RecentForm({ profile, matches, onTab }) {
  const { td, locale } = useI18n();
  const index = useMemo(
    () => new Map((matches || []).map((match) => [match.id, match])),
    [matches],
  );
  const recent = [...profile.rows]
    .filter((row) => Number.isFinite(row.grade))
    .sort((a, b) => String(a.date || "").localeCompare(String(b.date || "")))
    .slice(-10);
  // The period's grade: the grade of its minutes-weighted mean z (grades.js).
  const average = seasonGrade(recent).grade ?? 50;
  return (
    <Card
      title={td("player.overview.recentForm")}
      term="Forme récente"
      text={td("player.overview.recentSub", {
        count: recent.length,
        avg: formatLocalizedNumber(matchGrade10(average), 1, locale),
      })}
      actions={
        onTab && (
          <button
            type="button"
            className="button button-ghost"
            onClick={() => onTab("games")}
          >
            {td("player.overview.allMatches")}
          </button>
        )
      }
    >
      {recent.length >= 2 ? (
        <FormBars
          items={recent.map((row) => formItem(row, index.get(row.matchId)))}
          average={average}
          ariaLabel={td("player.overview.recentAria")}
        />
      ) : (
        <p className={s.note}>{td("player.overview.notEnoughGraded")}</p>
      )}
    </Card>
  );
}

/** Version C overview: season figures, percentile profile, role indices,
 *  strengths and recent form, all from published appearances. */
export default function PlayerScoutOverview({
  profile,
  cohorts,
  ready,
  season,
  matches,
  comparisonRef,
  onTab,
  competition = "all",
}) {
  const { t, td, locale } = useI18n();
  const group = profile.role?.group;
  const peers = cohorts.groups.get(group)?.profiles.length || 0;
  const metrics = useMemo(() => {
    const keys = new Set([
      ...(PIZZA_KEYS[group] || PIZZA_KEYS.O),
      ...scoutFamilies(group).flatMap((section) => section.keys),
    ]);
    const result = new Map();
    for (const key of keys) {
      const metric = advancedMetric(profile, key, cohorts);
      if (metric) result.set(key, metric);
    }
    return result;
  }, [profile, cohorts, group]);
  const pizza = (PIZZA_KEYS[group] || PIZZA_KEYS.O)
    .filter((key) => SCOUT_METRICS[key]?.rankable)
    .map((key) => {
      const ranked = metrics.get(key);
      const value = seasonMetric(profile, key, "per90").value;
      return {
        key,
        label: localizedLabel(key, t, td),
        value: ranked?.value ?? value,
        percentile: ranked?.percentile ?? null,
        rank: ranked?.rank,
        peers: ranked?.peers,
        decimals: SCOUT_METRICS[key].unit ? 1 : 2,
        unit: SCOUT_METRICS[key].unit || "",
      };
    });
  // Each role index with the player's rank among the peers of his position.
  const roles = useMemo(() => {
    const own = roleAssessments(profile, cohorts);
    const others = (cohorts.groups.get(group)?.profiles || [])
      .filter((peer) => peer.id !== profile.id)
      .map((peer) => roleAssessments(peer, cohorts));
    return withRanks(own, others).sort(
      (a, b) => (b.value ?? -1) - (a.value ?? -1),
    );
  }, [profile, cohorts, group]);
  const best = roles.find((role) => role.value != null);
  // Each skill score with the player's rank among the peers of his position.
  const families = useMemo(() => {
    const own = familyScores(profile, cohorts, group);
    const others = (cohorts.groups.get(group)?.profiles || [])
      .filter((peer) => peer.id !== profile.id)
      .map((peer) => familyScores(peer, cohorts, group));
    return withRanks(own, others);
  }, [profile, cohorts, group]);
  const localizedRoles = roles.map((item) => ({
    ...item,
    termLabel: item.label,
    displayLabel: localizeRoleProfile(item.id, td, item.label),
  }));
  const localizedFamilies = families.map((item) => ({
    ...item,
    termLabel: item.label,
    displayLabel: localizePlayerFamily(item.id, td, item.label),
  }));
  const traits = cohortTraits(profile, cohorts);
  const tags = playerStyleTags(metrics, 6, td);
  const enoughMinutes = profile.minutes >= cohorts.minMinutes;
  return (
    <div className={s.overview}>
      <SeasonKpis
        profile={profile}
        season={season}
        scope={competition}
      />
      {/* § 87: the value, the Vega index, the positions and the availability, out of the former column. */}
      <div className={s.block}>
        <PlayerScoutExtrasTiles />
      </div>
      <div className={s.block} ref={comparisonRef}>
        <Card
          title={td("player.overview.statProfile")}
          term="Profil statistique"
          text={td("player.overview.statProfileSub", {
            peers: localizePeerGroup(profile.role, td),
            sample:
              ready && peers
                ? td("player.overview.sampleSuffix", {
                    peers: formatLocalizedNumber(peers, 0, locale),
                    min: formatLocalizedNumber(cohorts.minMinutes, 0, locale),
                  })
                : "",
          })}
        >
          <Pending ready={ready}>
            <div className={s.profileGrid}>
              <div>
                {enoughMinutes ? (
                  <>
                    {/* The club page's scale (the user, 20 Nov 2026): drawn at 440 px, no growth. */}
                    <PercentilePizza items={pizza} cohort={peers} size={440} grow={1} />
                    <ToneLegend />
                    <p className={s.note} style={{ marginTop: 8 }}>
                      {td("player.overview.dashFootnote", {
                        minPeers: cohorts.minPeers,
                      })}
                    </p>
                  </>
                ) : (
                  <p className={s.note}>
                    {td("player.overview.minMinutesNeeded", {
                      minutes: formatLocalizedNumber(profile.minutes, 0, locale),
                      min: formatLocalizedNumber(cohorts.minMinutes, 0, locale),
                    })}
                  </p>
                )}
              </div>
              <div className={s.profileSide}>
                <div>
                  <h4 className={s.subTitle}>{td("player.overview.vegaByRole")}</h4>
                  {best ? (
                    <RankedBars items={localizedRoles} />
                  ) : (
                    <p className={s.note}>{td("player.overview.noRoleIndex")}</p>
                  )}
                </div>
                <div>
                  <h4 className={s.subTitle}>{td("player.overview.skillScores")}</h4>
                  {families.some((family) => family.value != null) ? (
                    <RankedBars items={localizedFamilies} />
                  ) : (
                    <p className={s.note}>{td("player.overview.noSkillScore")}</p>
                  )}
                </div>
              </div>
            </div>
            {(tags.length > 0 || onTab) && (
              <div className={s.profileTags}>
                <div className={c.tags}>
                  {tags.map((tag) => (
                    <span key={tag} className={c.tag}>
                      {tag}
                    </span>
                  ))}
                </div>
                {onTab && (
                  <button
                    type="button"
                    className={s.profileLink}
                    onClick={() => onTab("advanced")}
                  >
                    {td("player.overview.seeAdvanced")}
                  </button>
                )}
              </div>
            )}
          </Pending>
        </Card>
      </div>
      <div className={`${s.block} ${s.grid4}`}>
        <Card
          title={td("player.overview.traitsTitle")}
          term="Points forts et faibles"
          className={s.traitCard}
        >
          <Pending ready={ready}>
            <TraitTable high={traits.high} low={traits.low} metrics={metrics} />
          </Pending>
        </Card>
        <Card
          title={td("player.overview.scoutReading")}
          term="Lecture du scout"
          text={td("player.overview.scoutReadingSub")}
        >
          <Pending ready={ready}>
            <ScoutReading profile={profile} best={best} traits={traits} />
          </Pending>
        </Card>
        <PlayStyleCard id={profile.id} season={season} />
      </div>
      <div className={s.block}>
        <RecentForm profile={profile} matches={matches} onTab={onTab} />
      </div>
      <PlayerScoutExtrasHonours />
    </div>
  );
}

// The badge's shade by the grade's tail share of full matches (grades.js): 10 to 90.
const gradeShade = (grade) => [10, 30, 50, 70, 90][gradeTone(grade) - 1];

/** Version C match log: Vega grade curve and one row per published appearance. */
/**
 * The Matchs tab. « Par compétition » sums the profile's (finished) matches; the period's table and
 * its grade plot list `logRows`, every played observation (VI-23 stage 6, §15).
 */
export function PlayerGames({ profile, matches, logRows = profile.rows }) {
  const { t, td, lang, locale } = useI18n();
  const index = useMemo(
    () => new Map((matches || []).map((match) => [match.id, match])),
    [matches],
  );
  const rows = [...logRows].sort((a, b) =>
    String(b.date || "").localeCompare(String(a.date || "")),
  );
  const rated = [...rows]
    .reverse()
    .filter((row) => Number.isFinite(row.grade));
  const average = seasonGrade(rated).grade ?? 50;
  const opponent = (row) => {
    const match = index.get(row.matchId);
    if (!match?.home || !match?.away) return { name: "—" };
    const home = match.home.id === row.teamId;
    const other = home ? match.away : match.home;
    const own = home ? match.home : match.away;
    const scored = Number.isFinite(own.score) && Number.isFinite(other.score);
    return {
      name: other.name,
      venue: home ? "D" : "E",
      score: scored ? `${match.home.score}-${match.away.score}` : null,
      result: scored
        ? own.score > other.score
          ? "V"
          : own.score < other.score
            ? "D"
            : "N"
        : null,
    };
  };
  const cell = (row, key, decimals = 0) =>
    Number.isFinite(row[key]) ? formatLocalizedNumber(row[key], decimals, locale) : "—";
  const competitions = [
    ...new Set(profile.rows.map((row) => row.league).filter(Boolean)),
  ]
    .map((name) => ({
      name,
      split: aggregateSeason(
        profile.rows.filter((row) => row.league === name),
        profile.id,
      ),
    }))
    .sort((a, b) => b.split.minutes - a.split.minutes);
  const sum = (split, key, decimals = 0) => {
    const metric = seasonMetric(split, key, "total");
    return metric.count ? formatLocalizedNumber(metric.value, decimals, locale) : "—";
  };
  return (
    <div className={s.overview}>
      <div className={`${s.block} ${s.tableCard}`}>
        <div className={s.tableHead}>
          <h3>{td("player.games.byComp")}</h3>
        </div>
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th><Term label="Compétition">{td("club.standings.compFallback")}</Term></th>
                <th className={s.num}><Term label="MJ">{td("player.games.colMp")}</Term></th>
                <th className={s.num}><Term label="Min">{td("player.games.colMin")}</Term></th>
                <th className={s.num}><Term label="Buts">{t("home.goals")}</Term></th>
                <th className={s.num}><Term label="PD">{td("player.games.colAst")}</Term></th>
                <th className={s.num}><Term>xG</Term></th>
                <th className={s.num}><Term>xA</Term></th>
                <th className={s.num}><Term label="Min / B+PD">{td("player.games.colMinPerGA")}</Term></th>
                <th className={s.num}><Term label="Note /10">{t("common.matchGrade")}</Term></th>
              </tr>
            </thead>
            <tbody>
              {competitions.map(({ name, split }) => {
                const rate = contributionRate(split);
                return (
                  <tr key={name}>
                    <th scope="row">{name}</th>
                    <td className={s.num}>{formatLocalizedNumber(split.matches, 0, locale)}</td>
                    <td className={s.num}>{formatLocalizedNumber(split.minutes, 0, locale)}</td>
                    <td className={s.num}>{sum(split, "goals")}</td>
                    <td className={s.num}>{sum(split, "assists")}</td>
                    <td className={s.num}>{sum(split, "xg", 2)}</td>
                    <td className={s.num}>{sum(split, "xa", 2)}</td>
                    <td className={s.num}>
                      {rate ? `${formatLocalizedNumber(rate.minutes, 0, locale)}′` : "—"}
                    </td>
                    <td className={s.num}>
                      {split.grade == null ? "—" : formatLocalizedNumber(matchGrade10(split.grade), 1, locale)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
      <div className={s.block}>
        <Card
          title={td("player.games.gradeByMatch")}
          term="Note par match"
          text={td("player.games.gradeByMatchSub", { count: rated.length })}
        >
          {rated.length >= 2 ? (
            <LineChart
              width={900}
              height={200}
              points={rated.map((row) => ({
                x: shortDate(row.date, locale),
                y: matchGrade10(row.grade),
                row,
              }))}
              domain={[0, 10]}
              ticks={[2, 4, 6, 8, 10]}
              labelEvery={Math.max(1, Math.ceil(rated.length / 15))}
              reference={{
                y: matchGrade10(average),
                label: td("player.games.avgLabel", {
                  value: formatLocalizedNumber(matchGrade10(average), 1, locale),
                }),
              }}
              ariaLabel={td("player.games.gradeByMatch")}
              tip={(point) => (
                <TipBody
                  title={`${opponent(point.row).name} · ${shortDate(point.row.date, locale)}`}
                  rows={[
                    [td("club.standings.compFallback"), point.row.league || "—"],
                    [t("common.matchGrade"), formatLocalizedNumber(matchGrade10(point.row.grade), 1, locale)],
                    [td("player.games.goalsAstTip"), goalsAndAssists(point.row)],
                  ]}
                />
              )}
            />
          ) : (
            <p className={s.note}>{td("player.overview.notEnoughGraded")}</p>
          )}
        </Card>
      </div>
      <div className={`${s.block} ${s.tableCard}`}>
        <div className="table-scroll">
          <table className="data-table">
            <caption className="sr-only">{td("player.games.periodCaption")}</caption>
            <thead>
              <tr>
                <th><Term label="Date">{t("report.dateCol")}</Term></th>
                <th><Term label="Compétition">{td("club.standings.compFallback")}</Term></th>
                <th><Term label="Adversaire">{td("player.games.colOpponent")}</Term></th>
                <th><Term label="Résultat">{td("player.games.colResult")}</Term></th>
                <th className={s.num}><Term label="Min">{td("player.games.colMin")}</Term></th>
                <th className={s.num}><Term label="B">{td("player.games.colGoalsShort")}</Term></th>
                <th className={s.num}><Term label="PD">{td("player.games.colAst")}</Term></th>
                <th className={s.num}><Term>xG</Term></th>
                <th className={s.num}><Term>xA</Term></th>
                <th className={s.num}><Term label="Tirs">{t("metrics.shots")}</Term></th>
                <th className={s.num}><Term label="Dribbles">{td("player.games.colDribbles")}</Term></th>
                <th className={s.num}><Term label="Note /10">{t("common.matchGrade")}</Term></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const other = opponent(row);
                return (
                  <tr key={row.matchId}>
                    <td>{shortDate(row.date, locale)}</td>
                    <td>{row.league || "—"}</td>
                    <td>
                      {other.venue && (
                        <span style={{ color: "var(--muted)" }}>
                          {other.venue === "D"
                            ? td("player.games.homePrefix")
                            : td("player.games.awayPrefix")}
                        </span>
                      )}
                      {other.name}
                    </td>
                    <td>
                      {other.score
                        ? `${localizeResultLetter(other.result, lang)} · ${other.score}`
                        : "—"}
                    </td>
                    <td className={s.num}>{row.minutes}′</td>
                    <td className={s.num}>{cell(row, "goals")}</td>
                    <td className={s.num}>{cell(row, "assists")}</td>
                    <td className={s.num}>{cell(row, "xg", 2)}</td>
                    <td className={s.num}>{cell(row, "xa", 2)}</td>
                    <td className={s.num}>{cell(row, "shots")}</td>
                    <td className={s.num}>{cell(row, "dribbles")}</td>
                    <td className={s.num}>
                      {Number.isFinite(row.grade) ? (
                        <PercentileBadge
                          value={gradeShade(row.grade)}
                          label={formatLocalizedNumber(matchGrade10(row.grade), 1, locale)}
                          title={td("player.games.gradeTitle", {
                            grade: formatLocalizedNumber(matchGrade10(row.grade), 1, locale),
                          })}
                        />
                      ) : (
                        "—"
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

const MODE_LABEL_KEYS = {
  total: "player.mode.totalCol",
  per90: "player.mode.per90Col",
  perMatch: "player.mode.perMatchCol",
};

/** Version C statistics: one table per family with value, median, a
 *  percentile bar, the percentile and the rank in the position cohort. */
export function PlayerScoutStats({ profile, cohorts, mode, ready }) {
  const { t, td, lang, locale } = useI18n();
  const glossary = useGlossary(lang);
  const group = profile.role?.group;
  const sections = scoutFamilies(group);
  if (!ready)
    return (
      <Skeleton label={td("player.loadingPeers")} lines={2} />
    );
  return (
    <div className={s.overview}>
      <div className={s.block}>
        <ToneLegend />
      </div>
      {sections.map((section) => {
        const rows = section.keys.filter((key) => SCOUT_METRICS[key]);
        const ranked = rows
          .map((key) => advancedMetric(profile, key, cohorts))
          .filter(Boolean);
        const average = ranked.length
          ? Math.round(
              ranked.reduce((sum, item) => sum + item.percentile, 0) /
                ranked.length,
            )
          : null;
        return (
          <section className={s.block} key={section.id}>
            <div className={s.sectionHead}>
              <h2>{localizePlayerFamily(section.id, td, section.title)}</h2>
              <p>
                {average == null
                  ? td("player.stats.unranked")
                  : td("player.stats.avgPercentile", { value: average })}
              </p>
            </div>
            <div className={s.tableCard}>
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th><Term label="Indicateur">{td("player.stats.colIndicator")}</Term></th>
                      <th className={s.num}>{td(MODE_LABEL_KEYS[mode] || "player.mode.totalCol")}</th>
                      <th className={s.num}><Term label="Médiane / 90">{td("player.stats.colMedian90")}</Term></th>
                      <th><Term label="Position dans la cohorte">{td("player.stats.colCohortPos")}</Term></th>
                      <th className={s.num}><Term label="Centile">{td("player.chart.percentile")}</Term></th>
                      <th className={s.num}><Term label="Rang">{td("player.chart.rank")}</Term></th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((key) => {
                      const definition = SCOUT_METRICS[key];
                      const metric = advancedMetric(profile, key, cohorts);
                      const value = seasonMetric(profile, key, mode).value;
                      const displayLabel = localizedLabel(key, t, td);
                      const decimals =
                        mode === "total" && !definition.ratio
                          ? definition.decimals || 0
                          : definition.unit
                            ? 1
                            : 2;
                      return (
                        <tr key={key}>
                          <th scope="row">
                            {metric ? (
                              <RankingTrigger target={{ type: "metric", key }}>
                                {displayLabel}
                              </RankingTrigger>
                            ) : (
                              displayLabel
                            )}
                            <Hint text={metricHint(key, glossary, lang)} label={displayLabel} />
                            {definition.lowerIsBetter && (
                              <span style={{ color: "var(--muted)" }}>
                                {td("player.stats.lowerIsBetter")}
                              </span>
                            )}
                          </th>
                          <td className={s.num}>
                            {formatLocalizedNumber(value, decimals, locale, {
                              unit: definition.unit || "",
                            })}
                          </td>
                          <td
                            className={s.num}
                            style={{ color: "var(--muted)" }}
                          >
                            {metric
                              ? formatLocalizedNumber(metric.dist[2], metric.decimals, locale, {
                                  unit: metric.unit,
                                })
                              : "—"}
                          </td>
                          <td className={s.barCell}>
                            {metric ? (
                              <PercentileBar value={metric.percentile} />
                            ) : (
                              <span style={{ color: "var(--muted-light)" }}>
                                {td("player.stats.unranked")}
                              </span>
                            )}
                          </td>
                          <td className={s.num}>
                            {metric ? (
                              <PercentileBadge
                                value={metric.percentile}
                                label={String(metric.percentile)}
                              />
                            ) : (
                              "—"
                            )}
                          </td>
                          <td className={s.num}>
                            {metric ? (
                              <>
                                {formatOrdinal(metric.rank, lang)}
                                <span style={{ color: "var(--muted-light)" }}>
                                  {" "}
                                  / {metric.peers}
                                </span>
                              </>
                            ) : (
                              "—"
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          </section>
        );
      })}
    </div>
  );
}

const SERIES = [
  "var(--mq-series-1)",
  "var(--mq-series-2)",
  "var(--mq-series-3)",
];
const COMPARE_VIEW_KEYS = [
  ["radar", "player.scompare.radar"],
  ["table", "player.scompare.sideBySide"],
];

/** Version C comparison: automatic comparisons, up to two peers from the
 *  position cohort, then a radar or a side-by-side table. */
export function PlayerScoutCompare({ profile, cohorts, ready }) {
  const { t, td, locale } = useI18n();
  const group = profile.role?.group;
  const peers = cohorts.groups.get(group)?.profiles || [];
  const suggestions = useMemo(
    () => similarPlayers(profile, cohorts, 6).map((item) => item.profile),
    [profile, cohorts],
  );
  const [chosen, setChosen] = useState(null);
  const [autoId, setAutoId] = useState(null);
  const [view, setView] = useState("radar");
  const [search, setSearch] = useState("");
  const keys = (PIZZA_KEYS[group] || PIZZA_KEYS.O).filter(
    (key) => advancedMetric(profile, key, cohorts) != null,
  );
  const percentiles = (player) =>
    Object.fromEntries(
      keys.map((key) => [
        key,
        advancedMetric(player, key, cohorts)?.percentile ?? null,
      ]),
    );
  const base = percentiles(profile);
  // His previous season, read once asked for: same group, competitions and minutes floor.
  const previous = usePreviousSeason({
    profile,
    group,
    keys,
    minMinutes: cohorts.minMinutes,
    enabled: autoId === "previous",
    percentileOf: (player, key, pool) => advancedMetric(player, key, pool)?.percentile ?? null,
  });
  const before = previous.result;
  // Second competition by minutes: the player's own season there.
  const competition = useMemo(() => {
    const minutes = new Map();
    for (const row of profile.rows)
      if (row.league)
        minutes.set(row.league, (minutes.get(row.league) || 0) + row.minutes);
    const name = [...minutes].sort((a, b) => b[1] - a[1])[1]?.[0];
    if (!name) return null;
    const split = aggregateSeason(
      profile.rows.filter((row) => row.league === name),
      profile.id,
    );
    const pool = (key) => cohorts.groups.get(group)?.distributions[key];
    // A single competition rarely reaches the cohort's minutes floor: rank
    // its per-90 values directly against the same distribution.
    const values = Object.fromEntries(
      keys.map((key) => {
        const metric = seasonMetric(split, key, "per90");
        const values = pool(key);
        if (
          !values?.length ||
          metric.value == null ||
          metric.count !== split.matches
        )
          return [key, null];
        const p = percentile(values, metric.value);
        return [key, SCOUT_METRICS[key].lowerIsBetter ? 100 - p : p];
      }),
    );
    return { name, profile: split, values };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profile, cohorts, group, keys.join()]);
  const peersLabel = localizePeerGroup(profile.role, td);
  const autos = [
    previous.season && {
      id: "previous",
      label: td("player.scompare.prevSeason"),
      detail: before?.profile
        ? td("player.scompare.prevDetail", {
            season: seasonShort(previous.season),
            matches: formatLocalizedNumber(before.profile.matches, 0, locale),
            minutes: formatLocalizedNumber(before.profile.minutes, 0, locale),
            suffix: before.enough
              ? ""
              : td("player.scompare.lessThanMin", {
                  min: formatLocalizedNumber(cohorts.minMinutes, 0, locale),
                }),
          })
        : autoId !== "previous"
          ? seasonShort(previous.season)
          : previous.error
            ? td("player.scompare.prevUnavailable")
            : before?.missing
              ? td("player.scompare.prevAbsent", { season: seasonShort(previous.season) })
              : td("player.scompare.loading"),
      name: `${profile.name} · ${seasonShort(previous.season)}`,
      values: before?.profile && before.enough ? before.values : {},
    },
    {
      id: "median",
      label: td("player.scompare.medianPlayer"),
      detail: profile.role?.peers ? peersLabel : td("player.scompare.samePosition"),
      name: td("player.scompare.medianPosName"),
      dashed: true,
      values: Object.fromEntries(keys.map((key) => [key, 50])),
    },
    competition && {
      id: "competition",
      label: td("player.scompare.seasonInComp", { comp: competition.name }),
      detail: td("player.scompare.compDetail", {
        matches: formatLocalizedNumber(competition.profile.matches, 0, locale),
        minutes: formatLocalizedNumber(competition.profile.minutes, 0, locale),
        suffix:
          competition.profile.minutes < cohorts.minMinutes
            ? td("player.scompare.smallSample")
            : "",
      }),
      name: `${profile.name} · ${competition.name}`,
      values: competition.values,
    },
  ].filter(Boolean);
  const auto = autos.find((item) => item.id === autoId);
  const limit = auto ? 1 : 2;
  const selected = (chosen ?? suggestions.slice(0, 1).map((p) => p.id))
    .map((id) => peers.find((item) => item.id === id))
    .filter(Boolean)
    .slice(0, limit);
  const ids = selected.map((item) => item.id);
  const needle = normalizeText(search).trim();
  const matches =
    needle.length >= 2
      ? peers
          .filter(
            (item) =>
              item.id !== profile.id &&
              !ids.includes(item.id) &&
              normalizeText(item.name).includes(needle),
          )
          .slice(0, 6)
      : [];
  const columns = [
    {
      id: profile.id,
      name: profile.name,
      sub: td("player.scompare.basePlayerSub", {
        teams: profile.teams.join(" · "),
        minutes: formatLocalizedNumber(profile.minutes, 0, locale),
      }),
      values: base,
    },
    ...(auto
      ? [
          {
            id: auto.id,
            name: auto.name,
            sub: auto.detail,
            values: auto.values,
            dashed: auto.dashed,
            onRemove: () => setAutoId(null),
          },
        ]
      : []),
    ...selected.map((player) => ({
      id: player.id,
      name: player.name,
      sub: td("player.scompare.peerSub", {
        teams: player.teams.join(" · "),
        minutes: formatLocalizedNumber(player.minutes, 0, locale),
      }),
      values: percentiles(player),
      onRemove: () => setChosen(ids.filter((value) => value !== player.id)),
    })),
  ].map((column, index) => ({ ...column, color: SERIES[index] }));
  // The radar only plots axes ranked for every column: an unranked metric
  // must not read as a zero.
  const shared = keys.filter((key) =>
    columns.every((column) => column.values[key] != null),
  );
  const series = columns.map((column) => ({
    name: column.name,
    color: column.color,
    dashed: column.dashed,
    values: Object.fromEntries(shared.map((key) => [key, column.values[key]])),
  }));
  if (!ready)
    return (
      <Skeleton label={td("player.loadingPeers")} lines={2} />
    );
  return (
    <div className={s.overview}>
      <div className={s.viewSwitch}>
        <Segments
          label={td("player.scompare.viewAria")}
          value={view}
          onChange={setView}
          items={COMPARE_VIEW_KEYS.map(([id, key]) => [id, td(key)])}
        />
        <p>
          {view === "radar"
            ? td("player.scompare.radarDesc")
            : td("player.scompare.tableDesc", {
                count: formatLocalizedNumber(peers.length, 0, locale),
                peers: peersLabel,
              })}
        </p>
      </div>
      <section className={s.block}>
        <div className={s.sectionHead}>
          <div>
            <h2>{td("player.scompare.autoTitle")}</h2>
            <p>{td("player.scompare.autoSub")}</p>
          </div>
        </div>
        <div className={s.autoGrid}>
          {autos.map((item) => (
            <button
              type="button"
              key={item.id}
              className={s.autoButton}
              aria-pressed={autoId === item.id}
              onClick={() => setAutoId(autoId === item.id ? null : item.id)}
            >
              <span>
                {item.label}
              </span>
              <small>{item.detail}</small>
            </button>
          ))}
        </div>
      </section>
      <section className={s.block}>
        <div className={s.sectionHead}>
          <div>
            <h2>{td("player.scompare.comparedTitle")}</h2>
            <p>{td("player.scompare.upToThree")}</p>
          </div>
        </div>
        <div className={s.slots}>
          {columns.map((column) => (
            <div
              className={s.slot}
              key={column.id}
              style={{ "--tone": column.color }}
            >
              <div>
                <strong>
                  {column.name}
                </strong>
                <small>{column.sub}</small>
              </div>
              {column.onRemove && (
                <button
                  type="button"
                  className="button button-ghost"
                  aria-label={td("player.scompare.removeAria", { name: column.name })}
                  onClick={column.onRemove}
                >
                  {td("player.scompare.remove")}
                </button>
              )}
            </div>
          ))}
          {columns.length < 3 && (
            <div className={s.slotSearch}>
              <label className="home-settings-search">
                <Icon name="search" />
                <input
                  type="search"
                  aria-label={td("player.scompare.searchAria")}
                  placeholder={td("player.scompare.searchPlaceholder")}
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                />
              </label>
              <div className={s.quickPicks}>
                {(matches.length
                  ? matches
                  : suggestions.filter((item) => !ids.includes(item.id))
                )
                  .slice(0, 5)
                  .map((item) => (
                    <button
                      type="button"
                      key={item.id}
                      onClick={() => {
                        setChosen([...ids, item.id]);
                        setSearch("");
                      }}
                    >
                      {item.name}
                    </button>
                  ))}
              </div>
              {!matches.length && needle.length < 2 && (
                <p className={s.note}>{td("player.scompare.suggested")}</p>
              )}
            </div>
          )}
        </div>
      </section>
      <PlayerSwap player={profile} others={selected} />
      {keys.length < 3 ? (
        <p className={`${s.block} ${s.note}`}>
          {td("player.scompare.notEnough")}
        </p>
      ) : view === "radar" ? (
        <section className={`${s.block} ${s.grid2}`}>
          <Card
            title={td("player.scompare.radarTitle")}
            term="Radar de centiles"
            text={td("player.scompare.sharedCount", { count: shared.length })}
          >
            {shared.length >= 3 ? (
              <>
                <RadarChart
                  axes={shared.map((key) => ({ key, label: localizedLabel(key, t, td) }))}
                  series={series}
                  showValues={false}
                  size={460}
                />
                <SeriesLegend series={series} />
              </>
            ) : (
              <p className={s.note}>
                {td("player.scompare.tooFewShared")}
              </p>
            )}
          </Card>
          <PercentileTable columns={columns} keys={keys} />
        </section>
      ) : (
        <SideBySide profile={profile} cohorts={cohorts} columns={columns} />
      )}
    </div>
  );
}

function bestOf(values) {
  const known = values.filter((value) => value != null);
  return known.length ? Math.max(...known) : null;
}

function PercentileTable({ columns, keys }) {
  const { t, td, lang } = useI18n();
  const glossary = useGlossary(lang);
  return (
    <div className={`${s.tableCard} ${s.fillTable}`}>
      <div className="table-scroll">
        <table className="data-table" style={{ minWidth: 420 }}>
          <thead>
            <tr>
              <th><Term label="Indicateur">{td("player.stats.colIndicator")}</Term></th>
              {columns.map((column) => (
                <th key={column.id} className={s.num}>
                  {column.name}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {keys.map((key) => {
              const values = columns.map((column) => column.values[key]);
              const best = bestOf(values);
              const displayLabel = localizedLabel(key, t, td);
              return (
                <tr key={key}>
                  <th scope="row">
                    {displayLabel}
                    <Hint text={metricHint(key, glossary, lang)} label={displayLabel} />
                  </th>
                  {values.map((value, index) => (
                    <td
                      key={columns[index].id}
                      className={s.num}
                      style={
                        value != null && value === best
                          ? { color: "var(--ink-strong)", fontWeight: 700 }
                          : undefined
                      }
                    >
                      {value ?? "—"}
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** « Côte à côte »: every family of indicators, one column per profile. */
function SideBySide({ profile, cohorts, columns }) {
  const { t, td, lang, locale } = useI18n();
  const glossary = useGlossary(lang);
  const families = scoutFamilies(profile.role?.group)
    .map((family) => ({
      ...family,
      keys: family.keys.filter((key) =>
        columns.some((column) => column.values[key] != null),
      ),
    }))
    .filter((family) => family.keys.length);
  const averages = columns.map((column) => {
    const known = Object.values(column.values).filter((v) => v != null);
    return known.length
      ? Math.round(known.reduce((sum, v) => sum + v, 0) / known.length)
      : null;
  });
  const best = bestOf(averages);
  return (
    <section className={`${s.block} ${s.tableCard}`}>
      <div className="table-scroll">
        <table className="data-table">
          <thead>
            <tr>
              <th><Term label="Indicateur">{td("player.stats.colIndicator")}</Term></th>
              {columns.map((column) => (
                <th
                  key={column.id}
                  className={s.num}
                  style={{ "--tone": column.color }}
                >
                  <div className={s.compareHead}>
                    <strong>
                      {column.name}
                    </strong>
                    <small>{column.sub}</small>
                    <i />
                  </div>
                </th>
              ))}
            </tr>
          </thead>
          {families.map((family) => (
            <tbody key={family.id}>
              <tr className={s.groupRow}>
                <th colSpan={columns.length + 1}>
                  {localizePlayerFamily(family.id, td, family.title)}
                </th>
              </tr>
              {family.keys.map((key) => {
                const values = columns.map((column) => column.values[key]);
                const top = bestOf(values);
                const own = advancedMetric(profile, key, cohorts);
                const displayLabel = localizedLabel(key, t, td);
                return (
                  <tr key={key}>
                    <th scope="row">
                      {displayLabel}
                      <Hint text={metricHint(key, glossary, lang)} label={displayLabel} />
                    </th>
                    {values.map((value, index) => (
                      <td key={columns[index].id} className={s.num}>
                        <span className={s.compareCell}>
                          {index === 0 && own && (
                            <small>
                              {formatLocalizedNumber(own.value, own.decimals, locale, {
                                unit: own.unit,
                              })}
                            </small>
                          )}
                          {value == null ? (
                            "—"
                          ) : (
                            <span
                              className={
                                value === top ? s.bestBadge : undefined
                              }
                            >
                              <PercentileBadge
                                value={value}
                                label={String(value)}
                              />
                            </span>
                          )}
                        </span>
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          ))}
          <tbody>
            <tr className={s.highlight}>
              <th scope="row">
                <Term label="Moyenne des centiles">{td("player.scompare.avgRow")}</Term>
              </th>
              {averages.map((value, index) => (
                <td
                  key={columns[index].id}
                  className={s.num}
                  style={
                    value != null && value === best
                      ? { color: "var(--ink-strong)", fontWeight: 700 }
                      : undefined
                  }
                >
                  {value ?? "—"}
                </td>
              ))}
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  );
}
