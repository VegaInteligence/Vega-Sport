import React, { useEffect, useId, useState } from "react";
import Icon from "./Icon.jsx";
import { Segments } from "./UI.jsx";
import SelectPill from "./SelectPill.jsx";
import { useFootballData, useFootballFilters } from "../hooks/FootballContext.jsx";
import {
  CONDITION_METRICS,
  MAX_CONDITIONS,
  POSITIONS,
  RESULTS,
  ROLES,
  VENUES,
  countAdvanced,
} from "../services/advanced-filters.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeMetricLabel } from "../i18n/domain.js";

const POS_KEYS = {
  G: "metrics.position.goalkeeper",
  D: "metrics.position.defender",
  M: "metrics.position.midfielder",
  A: "metrics.position.forward",
};

/** Number input that keeps what is being typed ("7," or "0.") and only
 *  publishes complete numbers. */
function NumberField({ value, onChange, ...props }) {
  const [text, setText] = useState(value == null ? "" : String(value));
  useEffect(() => {
    if (Number.parseFloat(text.replace(",", ".")) !== value)
      setText(value == null ? "" : String(value));
  }, [value]);
  return (
    <input
      type="number"
      inputMode="decimal"
      value={text}
      onChange={(e) => {
        setText(e.target.value);
        const parsed = Number.parseFloat(e.target.value.replace(",", "."));
        onChange(Number.isFinite(parsed) ? parsed : null);
      }}
      {...props}
    />
  );
}

export function AdvancedToggle({ open, onToggle, controls, className = "competition-scope-button advanced-toggle" }) {
  const f = useFootballFilters(),
    { t } = useI18n(),
    count = countAdvanced(f.filters.advanced);
  return (
    <button
      type="button"
      className={className}
      aria-expanded={open}
      aria-controls={controls}
      aria-pressed={count > 0}
      onClick={onToggle}
    >
      <Icon name="filters" />
      <span>{t("filters.advanced")}</span>
      {count > 0 && <span className="advanced-count">{count}</span>}
    </button>
  );
}

export function AdvancedPanel({ id }) {
  const f = useFootballFilters(),
    data = useFootballData(),
    { t } = useI18n(),
    advanced = f.filters.advanced,
    base = useId(),
    scoreFilterReady = Boolean(
      data?.compactMode && data?.manifest?.capabilities?.playerScoreMin === true,
    );
  const roleItems = ROLES.map(([key]) => [key, t(`filters.role.${key}`)]);
  const venueItems = VENUES.map(([key]) => [key, key === "all" ? t("filters.role.all") : t(`filters.venue.${key}`)]);
  const resultItems = RESULTS.map(([key]) => [key, key === "all" ? t("filters.role.all") : t(`filters.result.${key}`)]);
  const update = (change) =>
    f.setFilters((v) => ({
      ...v,
      advanced: { ...v.advanced, ...change(v.advanced) },
    }));
  const used = new Set(advanced.conditions.map((c) => c.key));
  return (
    <div className="advanced-panel" id={id}>
      <div className="advanced-field advanced-position-field">
        <span className="advanced-label" id={`${base}-pos`}>
          {t("filters.position")}
        </span>
        <div
          className="segmented-control"
          role="group"
          aria-labelledby={`${base}-pos`}
        >
          <button
            type="button"
            aria-pressed={advanced.positions.length === 0}
            onClick={() => update(() => ({ positions: [] }))}
          >
            {t("ranking.allPositions")}
          </button>
          {POSITIONS.map(([key, label]) => {
            const on = advanced.positions.includes(key);
            return (
              <button
                key={key}
                type="button"
                aria-pressed={on}
                onClick={() =>
                  update((a) => ({
                    positions: on
                      ? a.positions.filter((p) => p !== key)
                      : [...a.positions, key],
                  }))
                }
              >
                {POS_KEYS[key] ? t(POS_KEYS[key]) : label}
              </button>
            );
          })}
        </div>
      </div>
      <div className="advanced-field">
        <span className="advanced-label">{t("filters.status")}</span>
        <Segments
          label={t("filters.matchStatusAria")}
          value={advanced.role}
          items={roleItems}
          onChange={(role) => update(() => ({ role }))}
        />
      </div>
      <div className="advanced-field">
        <span className="advanced-label">{t("filters.venue")}</span>
        <Segments
          label={t("filters.matchVenueAria")}
          value={advanced.venue}
          items={venueItems}
          onChange={(venue) => update(() => ({ venue }))}
        />
      </div>
      <div className="advanced-field">
        <span className="advanced-label">{t("filters.teamResult")}</span>
        <Segments
          label={t("filters.teamResult")}
          value={advanced.result}
          items={resultItems}
          onChange={(result) => update(() => ({ result }))}
        />
      </div>
      {scoreFilterReady && (
        <div className="advanced-field">
          <label className="advanced-label" htmlFor={`${base}-score`}>
            {t("filters.minScore")}
          </label>
          <NumberField
            id={`${base}-score`}
            className="advanced-input"
            min="0"
            max="100"
            step="1"
            placeholder={t("filters.minScorePlaceholder")}
            value={advanced.minScore}
            onChange={(minScore) =>
              update(() => ({
                minScore:
                  minScore != null && minScore >= 0 && minScore <= 100
                    ? minScore
                    : null,
                grade: null,
              }))
            }
          />
        </div>
      )}
      <div className="advanced-field">
        <span className="advanced-label">{t("filters.period")}</span>
        <div className="advanced-dates">
          <input
            type="date"
            className="advanced-input"
            aria-label={t("filters.fromDateAria")}
            value={advanced.from}
            max={advanced.to || undefined}
            onChange={(e) => update(() => ({ from: e.target.value }))}
          />
          <span aria-hidden="true">→</span>
          <input
            type="date"
            className="advanced-input"
            aria-label={t("filters.toDateAria")}
            value={advanced.to}
            min={advanced.from || undefined}
            onChange={(e) => update(() => ({ to: e.target.value }))}
          />
        </div>
      </div>
      <div className="advanced-field advanced-conditions">
        <span className="advanced-label">
          {f.filters.basis === "per90"
            ? t("filters.avgPer90")
            : t("filters.avgPerMatch")}
        </span>
        {advanced.conditions.map((condition, index) => (
          <div className="advanced-condition" key={index}>
            <SelectPill
              className="advanced-select-pill"
              label={t("filters.statIndexAria", { index: index + 1 })}
              value={condition.key}
              options={CONDITION_METRICS.map(([key, label]) => ({
                value: key,
                disabled: key !== condition.key && used.has(key),
                label:
                  key === "passAccuracy"
                    ? t("filters.passAccuracyPct")
                    : key === "xg" || key === "xa"
                      ? label
                      : localizeMetricLabel(key, t, label),
              }))}
              onChange={(val) =>
                update((a) => ({
                  conditions: a.conditions.map((c, i) =>
                    i === index ? { ...c, key: val } : c,
                  ),
                }))
              }
            />
            <span aria-hidden="true">≥</span>
            <NumberField
              className="advanced-input"
              aria-label={t("filters.statMinAria", { index: index + 1 })}
              min="0"
              step="any"
              value={condition.min}
              onChange={(min) =>
                min !== null &&
                update((a) => ({
                  conditions: a.conditions.map((c, i) =>
                    i === index ? { ...c, min } : c,
                  ),
                }))
              }
            />
            <button
              type="button"
              className="advanced-remove"
              aria-label={t("filters.removeConditionAria", { index: index + 1 })}
              onClick={() =>
                update((a) => ({
                  conditions: a.conditions.filter((_, i) => i !== index),
                }))
              }
            >
              <Icon name="close" />
            </button>
          </div>
        ))}
        {advanced.conditions.length < MAX_CONDITIONS && (
          <button
            type="button"
            className="inline-link advanced-add"
            onClick={() =>
              update((a) => ({
                conditions: [
                  ...a.conditions,
                  {
                    key:
                      CONDITION_METRICS.find(([key]) => !used.has(key))?.[0] ||
                      "goals",
                    min: 1,
                  },
                ],
              }))
            }
          >
            {t("filters.addCondition")}
          </button>
        )}
      </div>
    </div>
  );
}
