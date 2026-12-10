"use client";
import React from "react";
import { competitionGroups } from "../services/competition-selector.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeCountry } from "../i18n/countries.js";

export function useCompetitionOptionGroups(
  competitions,
  {
    valueKey = "id",
    label = (competition) => competition.name || competition[valueKey],
  } = {},
) {
  const { t, lang, locale } = useI18n();
  const groups = competitionGroups(competitions).map((group) => {
    const localized = group.country
      ? localizeCountry(group.country, lang)
      : t("competitions.otherLeaguesCups");
    return {
      key: group.key,
      label: lang === "fr" ? group.label : localized || group.label,
      options: group.competitions.map((competition) => ({
        value: competition[valueKey],
        label: label(competition),
      })),
    };
  });
  if (lang !== "fr") {
    const collator = new Intl.Collator(locale, { sensitivity: "base", numeric: true });
    groups.sort(
      (a, b) =>
        collator.compare(a.label, b.label) ||
        collator.compare(a.key, b.key),
    );
  }
  return groups;
}

/** Native country groups preserve each filter's existing option values. */
export default function CompetitionOptions({
  competitions,
  valueKey = "id",
  label = (competition) => competition.name || competition[valueKey],
}) {
  const groups = useCompetitionOptionGroups(competitions, { valueKey, label });
  return groups.map((group) => (
    <optgroup key={group.key} label={group.label}>
      {group.options.map((option) => (
        <option key={option.value} value={option.value}>
          {option.label}
        </option>
      ))}
    </optgroup>
  ));
}
