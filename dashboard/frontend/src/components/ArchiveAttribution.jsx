import "../openfootball-history.css";
import React from "react";
import { useI18n } from "../i18n/I18nProvider.jsx";

/** Coverage limits of the historical archives. */
export default function ArchiveAttribution() {
  const { t } = useI18n();
  return (
    <details className="historical-archive-note">
      <summary>{t("archives.coverageLimits")}</summary>
      <p>{t("archives.coverageText")}</p>
    </details>
  );
}
