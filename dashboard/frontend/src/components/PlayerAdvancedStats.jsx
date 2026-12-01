"use client";
import React, { useMemo, useState } from "react";
import { Segments, Skeleton } from "./UI.jsx";
import SelectPill from "./SelectPill.jsx";
import { Hint } from "./Hint.jsx";
import { explain } from "../services/glossary.js";
import {
  rankMetric,
  roleAssessments,
  SCOUT_METRICS,
} from "../services/scouting.js";
import { seasonMetric, seasonSections } from "../services/season-player.js";
import {
  DistributionStrip,
  fmt,
  ordinal,
  PercentileBadge,
  PercentileBar,
  RadarChart,
  SeriesLegend,
  ToneLegend,
  toneClass,
} from "./PlayerScoutCharts.jsx";
import { RankingTrigger } from "./RankingDialog.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { useGlossary } from "../i18n/glossary-client.js";
import { formatOrdinal } from "../i18n/engine.js";
import { localizeMetricLabel, localizePositionBucket } from "../i18n/domain.js";
import {
  formatLocalizedNumber,
  localizePeerGroup,
  localizePlayerFamily,
  localizeRoleProfile,
} from "../i18n/details-client.js";
import s from "./PlayerScout.module.css";

const VIEW_KEYS = [
  ["synthesis", "player.adv.view.synthesis"],
  ["telemetry", "player.adv.view.telemetry"],
  ["distribution", "player.adv.view.distribution"],
];
const UNIT_KEYS = [
  ["per90", "player.mode.per90"],
  ["total", "player.mode.total"],
];
const MINUTES = [450, 900, 1350, 1800];
const QUANTILES = [0.1, 0.25, 0.5, 0.75, 0.9];

function quantile(sorted, p) {
  const index = (sorted.length - 1) * p,
    low = Math.floor(index),
    high = Math.ceil(index);
  return sorted[low] + (sorted[high] - sorted[low]) * (index - low);
}

const metricLabel = (key) => {
  const definition = SCOUT_METRICS[key];
  return definition.ratio ? `${definition.label} (%)` : definition.label;
};

const localizedMetricLabel = (key, t) => {
  const definition = SCOUT_METRICS[key];
  const base = localizeMetricLabel(key, t, definition?.label || key);
  return definition?.ratio ? `${base} (%)` : base;
};

/** One ranked metric against the player's position cohort, or null when the
 *  coverage or the cohort size does not allow a reliable rank. */
export function advancedMetric(profile, key, cohorts) {
  const definition = SCOUT_METRICS[key];
  const values = cohorts.groups.get(profile.role?.group)?.distributions[key];
  if (!definition?.rankable || !values?.length) return null;
  const ranked = rankMetric(profile, key, cohorts);
  if (ranked.percentile == null) return null;
  const inverted = Boolean(definition.lowerIsBetter);
  const better = values.filter((value) =>
    inverted ? value < ranked.value : value > ranked.value,
  ).length;
  const unit = definition.unit || "";
  return {
    key,
    label: metricLabel(key),
    value: ranked.value,
    total: seasonMetric(profile, key, "total").value,
    percentile: inverted ? 100 - ranked.percentile : ranked.percentile,
    rank: better + 1,
    peers: values.length,
    dist: QUANTILES.map((p) => quantile(values, p)),
    decimals: unit ? 1 : 2,
    unit,
    inverted,
  };
}

function DistRow({ metric }) {
  const { t, td, lang, locale } = useI18n();
  const glossary = useGlossary(lang);
  const displayLabel = localizedMetricLabel(metric.key, t);
  const hintText =
    explain(SCOUT_METRICS[metric.key]?.label, glossary) ||
    explain(metric.label, glossary) ||
    (lang === "fr" ? SCOUT_METRICS[metric.key]?.description : null);
  const format = (value) =>
    formatLocalizedNumber(value, metric.decimals, locale, { unit: metric.unit });
  return (
    <div className={s.distRow}>
      <div className={s.distLabel}>
        <strong>
          <RankingTrigger target={{ type: "metric", key: metric.key }}>
            {displayLabel}
            {metric.unit ? "" : " / 90"}
          </RankingTrigger>
          <Hint text={hintText} label={displayLabel} />
        </strong>
        <small>
          {td("player.adv.distSub", {
            median: format(metric.dist[2]),
            rank: formatOrdinal(metric.rank, lang),
            peers: formatLocalizedNumber(metric.peers, 0, locale),
            inverted: metric.inverted ? td("player.stats.lowerIsBetter") : "",
          })}
        </small>
      </div>
      <DistributionStrip metric={{ ...metric, label: displayLabel }} />
      <span className={s.distValue}>{format(metric.value)}</span>
      <PercentileBadge value={metric.percentile} />
    </div>
  );
}

function Panel({ title, text, children, body = true }) {
  return (
    <section className={s.panel}>
      <div className={s.panelTitle}>
        <h3>{title}</h3>
        {text && <p>{text}</p>}
      </div>
      {body ? <div className={s.panelBody}>{children}</div> : children}
    </section>
  );
}

function Synthesis({ profile, cohorts, sections, metrics }) {
  const { td } = useI18n();
  const roles = roleAssessments(profile, cohorts).filter(
    (role) => role.value != null,
  );
  const series = [
    {
      name: profile.name,
      values: Object.fromEntries(
        roles.map((role) => [role.id, Math.round(role.value)]),
      ),
      color: "var(--mq-series-1)",
    },
    {
      name: td("player.adv.posMedianP50"),
      values: Object.fromEntries(roles.map((role) => [role.id, 50])),
      dashed: true,
    },
  ];
  const keyMetrics = sections
    .slice(0, 2)
    .flatMap((section) => section.keys)
    .map((key) => metrics.get(key))
    .filter(Boolean);
  return (
    <>
      <div className={s.cols2}>
        <Panel
          title={td("player.adv.footprint")}
          text={td("player.adv.footprintSub")}
        >
          {roles.length ? (
            <>
              {roles.length >= 3 && (
                <>
                  <RadarChart
                    axes={roles.map((role) => ({
                      key: role.id,
                      label: localizeRoleProfile(role.id, td, role.label),
                    }))}
                    series={series}
                    size={400}
                    showValues={false}
                  />
                  <SeriesLegend series={series} />
                </>
              )}
              <ul className={s.roles} style={{ marginTop: 14 }}>
                {roles.map((role) => (
                  <li key={role.id}>
                    <span>{localizeRoleProfile(role.id, td, role.label)}</span>
                    <b>{Math.round(role.value)}</b>
                    <div>
                      <PercentileBar value={Math.round(role.value)} />
                    </div>
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <p className={s.note}>{td("player.adv.noRoleCalc")}</p>
          )}
        </Panel>
        <Panel
          title={td("player.adv.posDist")}
          text={td("player.adv.posDistSub")}
          body={false}
        >
          <div className={s.distRows}>
            {keyMetrics.length ? (
              keyMetrics.map((metric) => (
                <DistRow key={metric.key} metric={metric} />
              ))
            ) : (
              <p className={s.panelBody}>{td("player.overview.noRankable")}</p>
            )}
          </div>
        </Panel>
      </div>
    </>
  );
}

function Telemetry({ sections, metrics, unit }) {
  const { t, td, lang, locale } = useI18n();
  const glossary = useGlossary(lang);
  return (
    <div className={s.pillarsWrap}>
      <div className={s.pillars}>
        {sections.map((section) => {
          const items = section.keys
            .map((key) => metrics.get(key))
            .filter(Boolean);
          if (!items.length) return null;
          const average = Math.round(
            items.reduce((sum, item) => sum + item.percentile, 0) /
              items.length,
          );
          const sectionTitle = localizePlayerFamily(
            section.id || section.title,
            td,
            section.title,
          );
          return (
            <section
              className={s.pillar}
              key={section.id}
              aria-label={sectionTitle}
            >
              <div className={s.pillarHead}>
                <strong>{sectionTitle}</strong>
                <PercentileBadge
                  value={average}
                  label={td("player.adv.avgP", { value: average })}
                />
              </div>
              <div className={s.tiles}>
                {items.map((item) => {
                  const displayLabel = localizedMetricLabel(item.key, t);
                  const hintText =
                    explain(SCOUT_METRICS[item.key]?.label, glossary) ||
                    explain(item.label, glossary) ||
                    (lang === "fr" ? SCOUT_METRICS[item.key]?.description : null);
                  const value =
                    unit === "total" && !item.unit ? item.total : item.value;
                  return (
                    <div
                      className={`${s.tile} ${toneClass(item.percentile)}`}
                      key={item.key}
                    >
                      <span title={displayLabel}>
                        {displayLabel}
                        <Hint text={hintText} label={displayLabel} />
                      </span>
                      <div className={s.tileFoot}>
                        <strong>
                          {formatLocalizedNumber(
                            value,
                            unit === "total" && !item.unit
                              ? SCOUT_METRICS[item.key].decimals || 0
                              : item.decimals,
                            locale,
                            { unit: item.unit },
                          )}
                        </strong>
                        <small>
                          <b>P{item.percentile}</b> · {formatOrdinal(item.rank, lang)}/
                          {item.peers}
                        </small>
                      </div>
                    </div>
                  );
                })}
              </div>
            </section>
          );
        })}
      </div>
    </div>
  );
}

function Distribution({ sections, metrics }) {
  const { td } = useI18n();
  const [family, setFamily] = useState("all");
  const [sort, setSort] = useState("family");
  const grouped = sort === "family";
  const rows = sections
    .filter((section) => family === "all" || section.id === family)
    .flatMap((section) =>
      section.keys
        .map((key) => metrics.get(key))
        .filter(Boolean)
        .map((metric) => ({ ...metric, section })),
    );
  if (sort === "desc") rows.sort((a, b) => b.percentile - a.percentile);
  if (sort === "asc") rows.sort((a, b) => a.percentile - b.percentile);
  return (
    <>
      <div className={s.toolbar}>
        <Segments
          label={td("player.adv.familyAria")}
          value={family}
          onChange={setFamily}
          items={[
            ["all", td("player.adv.all")],
            ...sections.map((section) => [
              section.id,
              localizePlayerFamily(section.id || section.title, td, section.title),
            ]),
          ]}
        />
        <div className={s.control} style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <span>{td("player.adv.sort")}</span>
          <SelectPill
            label={td("player.adv.sort")}
            value={sort}
            onChange={setSort}
            options={[
              { value: "family", label: td("player.adv.sortFamily") },
              { value: "desc", label: td("player.adv.sortDesc") },
              { value: "asc", label: td("player.adv.sortAsc") },
            ]}
          />
        </div>
      </div>
      <section className={s.panel}>
        <div className={s.distRows}>
          {rows.map((metric, index) => (
            <React.Fragment key={metric.key}>
              {grouped &&
                (index === 0 ||
                  rows[index - 1].section.id !== metric.section.id) && (
                  <div className={s.distGroup}>
                    {localizePlayerFamily(
                      metric.section.id || metric.section.title,
                      td,
                      metric.section.title,
                    )}
                  </div>
                )}
              <DistRow metric={metric} />
            </React.Fragment>
          ))}
        </div>
      </section>
    </>
  );
}

export default function PlayerAdvancedStats({
  profile,
  cohorts,
  minMinutes,
  onMinMinutes,
  ready = true,
}) {
  const { t, td, locale } = useI18n();
  const [view, setView] = useState("synthesis");
  const [unit, setUnit] = useState("per90");
  const role = profile.role;
  const cohort = cohorts.groups.get(role?.group);
  const sections = useMemo(
    () =>
      seasonSections(role?.group).map((section) => ({
        ...section,
        keys: section.keys.filter((key) => SCOUT_METRICS[key]?.rankable),
      })),
    [role?.group],
  );
  const metrics = useMemo(() => {
    const result = new Map();
    for (const section of sections)
      for (const key of section.keys) {
        const metric = advancedMetric(profile, key, cohorts);
        if (metric) result.set(key, metric);
      }
    return result;
  }, [profile, cohorts, sections]);
  const peers = cohort?.profiles.length || 0;
  const enoughMinutes = profile.minutes >= minMinutes;
  const enoughPeers = peers >= cohorts.minPeers;
  const peersLabel = role?.peers ? localizePeerGroup(role, td) : "";
  return (
    <section className={s.advanced} aria-label={td("player.adv.aria")}>
      <div className={s.panelHead}>
        <div>
          <h2>{td("player.tab.advanced")}</h2>
          <p>{td("player.adv.lead")}</p>
        </div>
      </div>
      <div className={s.context} role="group" aria-label={td("player.adv.refAria")}>
        <div className={s.control}>
          {td("player.adv.evalPos")}
          <strong>
            {role?.label
              ? localizePositionBucket(role.label, t)
              : td("player.posPitch.unknown")}
          </strong>
        </div>
        <div className={s.control}>
          <span>{td("player.cohort.minMinutes")}</span>
          <SelectPill
            label={td("player.cohort.minMinutes")}
            value={minMinutes}
            onChange={(value) => onMinMinutes(Number(value))}
            options={[...new Set([...MINUTES, minMinutes])]
              .sort((a, b) => a - b)
              .map((value) => ({
                value,
                label: `${value} min`,
              }))}
          />
        </div>
        <div className={s.control}>
          {td("player.adv.unit")}
          <Segments
            label={td("player.adv.unitAria")}
            value={unit}
            onChange={setUnit}
            items={UNIT_KEYS.map(([id, key]) => [id, td(key)])}
          />
        </div>
        <div className={s.sample}>
          <span>
            {ready ? (
              <>
                {td("player.adv.samplePrefix")}
                <b>
                  {td("player.adv.samplePlayers", {
                    count: formatLocalizedNumber(peers, 0, locale),
                  })}
                </b>
              </>
            ) : (
              td("player.adv.sampleLoading")
            )}
            {peersLabel ? ` · ${peersLabel}` : ""}
            {td("player.adv.minSuffix", {
              min: formatLocalizedNumber(minMinutes, 0, locale),
            })}
          </span>
          <span className={s.scale}>
            P0
            <i />
            P100
          </span>
        </div>
      </div>
      {!ready ? (
        <Skeleton label={td("player.adv.loadingCohort")} lines={2} />
      ) : !role ? (
        <p className={s.notice}>{td("player.adv.noPosition")}</p>
      ) : !enoughMinutes ? (
        <p className={s.notice}>
          {td("player.adv.tooFewMinutes", {
            minutes: formatLocalizedNumber(profile.minutes, 0, locale),
            min: formatLocalizedNumber(minMinutes, 0, locale),
          })}
        </p>
      ) : !enoughPeers ? (
        <p className={s.notice}>
          {td("player.adv.tooFewPeers", {
            peers: formatLocalizedNumber(peers, 0, locale),
            minPeers: formatLocalizedNumber(cohorts.minPeers, 0, locale),
          })}
        </p>
      ) : (
        <>
          <div className={s.subnav}>
            <Segments
              label={td("player.adv.viewAria")}
              value={view}
              onChange={setView}
              items={VIEW_KEYS.map(([id, key]) => [id, td(key)])}
            />
            <ToneLegend />
          </div>
          {view === "synthesis" && (
            <Synthesis
              profile={profile}
              cohorts={cohorts}
              sections={sections}
              metrics={metrics}
            />
          )}
          {view === "telemetry" && (
            <Telemetry sections={sections} metrics={metrics} unit={unit} />
          )}
          {view === "distribution" && (
            <Distribution sections={sections} metrics={metrics} />
          )}
          <p className={s.note}>{td("player.adv.footnote")}</p>
        </>
      )}
    </section>
  );
}
