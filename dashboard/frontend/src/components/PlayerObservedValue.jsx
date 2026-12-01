import React from "react";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatLocalizedNumber } from "../i18n/details-client.js";

export default function PlayerObservedValue({
  value,
  count,
  total,
  decimals = 0,
}) {
  const { td, locale } = useI18n();
  return (
    <>
      {formatLocalizedNumber(value, decimals, locale)}
      {count > 0 && count < total && (
        <span
          className="player-history-partial"
          title={td("player.observed.partialTitle", { count, total })}
        >
          *
        </span>
      )}
    </>
  );
}
