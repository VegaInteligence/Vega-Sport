"use client";
import React from "react";
import { competitionGroups } from "../services/competition-selector.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeCountry } from "../i18n/countries.js";

/** Native country groups preserve each filter's existing option values. */
export default function CompetitionOptions({
  competitions,
  valueKey = "id",
  label = (competition) => competition.name || competition[valueKey],
}) {
  const { t, lang, locale } = useI18n();
  const groups = competitionGroups(competitions).map((group) => {
    const localized = group.country
      ? localizeCountry(group.country, lang)
      : t("competitions.otherLeaguesCups");
    return {
      ...group,
      localizedLabel: lang === "fr" ? group.label : localized || group.label,
    };
  });
  if (lang !== "fr") {
    const collator = new Intl.Collator(locale, { sensitivity: "base", numeric: true });
    groups.sort(
      (a, b) =>
        collator.compare(a.localizedLabel, b.localizedLabel) ||
        collator.compare(a.key, b.key),
    );
  }
  return groups.map((group) => (
    <optgroup key={group.key} label={group.localizedLabel}>
      {group.competitions.map((competition) => (
        <option key={competition[valueKey]} value={competition[valueKey]}>
          {label(competition)}
        </option>
      ))}
    </optgroup>
  ));
}
