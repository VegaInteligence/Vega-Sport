"use client";
import React, { useMemo } from "react";
import {
  loadMarketClubCrests,
  marketClubCrest,
} from "../services/player-market-clubs.js";
import { careerMoves, clubChanges } from "../services/career-moves.js";
import { useResource } from "../services/resources.js";
import { LineChart, TipBody } from "./PlayerScoutCharts.jsx";
import { Media, Skeleton } from "./UI.jsx";
import { Term } from "./Hint.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import {
  formatLocalizedDate,
  formatMarketAmount,
  formatShortIsoDate,
  localizeTransferTip,
} from "../i18n/details-client.js";
import s from "./PlayerScout.module.css";

const day = 86_400_000;
const time = (date) => Date.parse(`${date}T00:00:00Z`);
const TIME_OPTS = [
  { day: "numeric", month: "short", timeZone: "UTC" },
  { month: "short", year: "2-digit", timeZone: "UTC" },
  { year: "numeric", timeZone: "UTC" },
];

/** From the first valuation to the last, or to a transfer made since. */
function timeTicks(points, end, locale) {
  const first = points[0].time;
  const span = end - first;
  if (!span) return [{ value: first, label: points[0].x }];
  const count = Math.max(2, Math.min(5, points.length));
  const opts = TIME_OPTS[span < 180 * day ? 0 : span < 1461 * day ? 1 : 2];
  return Array.from({ length: count }, (_, i) => {
    const value = first + (span * i) / (count - 1);
    return { value, label: formatLocalizedDate(new Date(value), locale, opts) };
  });
}

function valueScale(points) {
  const maximum = Math.max(1, ...points.map((point) => point.y));
  const unit = 10 ** Math.floor(Math.log10(maximum / 4));
  const factor = [1, 2, 2.5, 5, 10].find((n) => n * unit * 4 >= maximum);
  const step = Math.max(1, factor * unit);
  const intervals = Math.ceil(maximum / step);
  return {
    domain: [0, (intervals + 0.35) * step],
    ticks: Array.from({ length: intervals + 1 }, (_, i) => i * step),
  };
}

/** `transfers`: the player's transfers, null when they were not read; nothing is drawn of
 * them while they load (`transfersPending`), so the valuations' clubs never flash first. */
export default function PlayerMarketValueCard({
  values,
  transfers,
  transfersPending,
  loading,
  error,
  teams,
  lookupSeason,
}) {
  const { td, locale } = useI18n();
  const latest = values.at(-1);
  const changes = useMemo(
    () =>
      transfersPending || !values.length
        ? []
        : clubChanges(careerMoves(values, transfers).curve, values[0].date),
    [values, transfers, transfersPending],
  );
  const fmtValue = (v) => formatMarketAmount(v, locale, td);
  const points = values.map((value) => ({
    x: formatShortIsoDate(value.date, locale),
    y: value.valueEur,
    time: time(value.date),
    club: value.club?.name,
  }));
  // A club of ours comes with its crest; another one is looked for by its name.
  const known = (club) => club.image_url || marketClubCrest(club.name, teams);
  const missing = [
    ...new Set(
      changes
        .filter((move) => !known(move.club))
        .map((move) => move.club.name),
    ),
  ].sort();
  const lookup = useResource(
    `market-crests:${lookupSeason}:${JSON.stringify(missing)}`,
    ({ signal }) => loadMarketClubCrests(missing, lookupSeason, { signal }),
    Boolean(lookupSeason && missing.length),
  );
  const crest = (club) => (
    <Media
      name={club.name}
      url={known(club) || lookup.value?.[club.name]}
      className={s.marketClubCrest}
    />
  );
  const badges = changes.map((move) => {
    const tip = localizeTransferTip(move, td, locale);
    return {
      key: move.key,
      x: time(move.at),
      name: [tip.title, ...tip.rows.map((row) => row.join(" "))].join(", "),
      icon: crest(move.club),
      tip: <TipBody title={tip.title} rows={tip.rows} />,
    };
  });

  return (
    <section className={s.evolutionCard}>
      <header className={s.evolutionHead}>
        <div className={s.evolutionTitleGroup}>
          <h2>
            <Term label="Valeur marchande">{td("player.tile.marketValue")}</Term>
          </h2>
          <p className={s.note}>{td("player.market.sub")}</p>
        </div>
        {latest && (
          <div className={s.evolutionLatest}>
            <strong>{fmtValue(latest.valueEur)}</strong>
            <span className={s.note}>
              {td("player.market.asOf", { date: formatShortIsoDate(latest.date, locale) })}
            </span>
          </div>
        )}
      </header>
      <div className={s.evolutionPlot}>
        {latest ? (
          <LineChart
            {...valueScale(points)}
            width={600}
            height={badges.length ? 200 : 220}
            leftMargin={58}
            points={points}
            xValue={(point) => point.time}
            xTicks={timeTicks(
              points,
              Math.max(points.at(-1).time, ...badges.map((badge) => badge.x)),
              locale,
            )}
            badges={badges}
            format={fmtValue}
            tip={(point) => (
              <TipBody
                title={point.x}
                rows={[
                  [td("player.chart.value"), fmtValue(point.y)],
                  ...(point.club ? [[td("club.leagueTable.club"), point.club]] : []),
                ]}
              />
            )}
            ariaLabel={td("player.market.aria")}
          />
        ) : (
          <div className={s.evolutionEmpty}>
            <p className={s.note}>
              {loading
                ? <Skeleton kind="inline" label={td("player.market.loading")} />
                : error
                  ? td("player.injuries.unavailable")
                  : td("player.market.empty")}
            </p>
          </div>
        )}
      </div>
    </section>
  );
}
