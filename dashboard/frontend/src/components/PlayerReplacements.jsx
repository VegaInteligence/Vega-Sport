"use client";
/* « Remplaçant » on /joueurs (VI-39, mock-up validated 20 Nov 2026): a reference player, the
   players whose season profile is the closest, filtered by age and value, and a comparison of
   the one selected with the reference. The reference is in the URL (`replace`). */
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import React, { useEffect, useId, useMemo, useState } from "react";
import { useFootballData, useFootballFilters } from "../hooks/FootballContext.jsx";
import { searchIdentities } from "../services/global-search-client.js";
import {
  AGE_FILTERS,
  AXES,
  REPLACEMENT_SORTS,
  sortCandidates,
  usePlayerReplacements,
  VALUE_FILTERS,
} from "../services/player-replacements.js";
import { BookmarkButton } from "./ResearchUI.jsx";
import Icon from "./Icon.jsx";
import { useResearch } from "../hooks/ResearchContext.jsx";
import {
  comparisonKey,
  playerSelection,
} from "../services/research-storage.js";
import { Empty, Grade, Media, Skeleton } from "./UI.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizePositionBucket } from "../i18n/domain.js";
import {
  formatLocalizedNumber,
  formatMarketAmount,
  formatNumberCached,
  localizeClubMetricShortLabel,
} from "../i18n/details-client.js";
import s from "./PlayerReplacements.module.css";

export function ChipGroup({ label, value, items, onChange }) {
  return (
    <div role="group" aria-label={label} className={s.group}>
      <span className={s.groupLabel} aria-hidden="true">
        {label}
      </span>
      <div className="segmented-control">
        {items.map(([id, text]) => (
          <button
            key={id}
            type="button"
            aria-pressed={value === id}
            onClick={() => onChange(id)}
          >
            {text}
          </button>
        ))}
      </div>
    </div>
  );
}

const subtitle = (p, t) =>
  [p.position ? localizePositionBucket(p.position, t) : null, p.team?.name]
    .filter(Boolean)
    .join(" · ");

function setReference(id) {
  const url = new URL(window.location.href);
  url.searchParams.set("replace", id);
  window.history.replaceState(null, "", url.pathname + url.search);
}

function ReferenceSearch({ season, onPick }) {
  const { td } = useI18n();
  const [query, setQuery] = useState(""),
    [results, setResults] = useState([]),
    [active, setActive] = useState(0),
    [open, setOpen] = useState(false),
    [error, setError] = useState("");
  const listId = useId();
  useEffect(() => {
    if (query.trim().length < 2) {
      setResults([]);
      return undefined;
    }
    const controller = new AbortController();
    const timer = setTimeout(() => {
      searchIdentities(query, season, { signal: controller.signal })
        .then((body) => {
          setResults(body.players);
          setActive(0);
          setError("");
          setOpen(true);
        })
        .catch((e) => e.name !== "AbortError" && setError(e.message));
    }, 200);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [query, season]);
  const pick = (player) => {
    onPick(player.id);
    setQuery("");
    setResults([]);
    setOpen(false);
  };
  return (
    <div className={s.search}>
      <input
        role="combobox"
        aria-label={td("player.repl.searchAria")}
        aria-expanded={open && results.length > 0}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={
          open && results[active] ? `${listId}-${active}` : undefined
        }
        placeholder={td("player.repl.searchPlaceholder")}
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        onFocus={() => setOpen(true)}
        onBlur={() => setTimeout(() => setOpen(false), 150)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown")
            setActive((i) => Math.min(i + 1, results.length - 1));
          else if (e.key === "ArrowUp") setActive((i) => Math.max(i - 1, 0));
          else if (e.key === "Enter" && results[active]) pick(results[active]);
          else if (e.key === "Escape") setOpen(false);
          else return;
          e.preventDefault();
        }}
      />
      {open && results.length > 0 && (
        <ul role="listbox" id={listId} className={s.options}>
          {results.map((player, i) => (
            <li
              key={player.id}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={i === active}
              onMouseDown={(e) => {
                e.preventDefault();
                pick(player);
              }}
            >
              <Media
                name={player.name}
                url={player.image_url}
                className="crest"
              />
              <span>
                <strong>{player.name}</strong>
                {player.team && <small>{player.team}</small>}
              </span>
            </li>
          ))}
        </ul>
      )}
      {error && (
        <p role="alert" className={s.error}>
          {error}
        </p>
      )}
    </div>
  );
}

function Delta({ value, unit = "", better }) {
  const { locale } = useI18n();
  if (!Number.isFinite(value)) return null;
  const tone =
    Math.abs(value) < 0.5
      ? s.flat
      : (better === "lower" ? value < 0 : value > 0)
        ? s.good
        : s.bad;
  const sign = value > 0 ? "+" : value < 0 ? "−" : "±";
  return (
    <span className={`${s.delta} ${tone}`}>
      {sign}
      {formatNumberCached(Math.abs(value), locale, 0, 1)}
      {unit}
    </span>
  );
}

const COMPONENT_KEYS = [
  "profile",
  "role",
  "style",
  "defense",
  "effort",
  "discipline",
];
const SHARE_SPECS = [
  ["touches", "t", "metrics.touches"],
  ["passes", "t", "metrics.group.passes"],
  ["finalThird", "td", "player.metricShort.passesFinalThird"],
  ["chances", "t", "metrics.chancesCreated"],
  ["shots", "t", "metrics.shots"],
  ["defensive", "t", "metrics.defensiveActions"],
];
const STYLE_KEYS = [
  ["possession", "Possession"],
  ["fieldTilt", "Territoire"],
  ["directness", "Jeu direct"],
  ["ppda", "Pressing"],
  ["crosses", "Centres"],
];

/** Reference against candidate, one row per figure, bars on a common scale. */
function Pairs({ rows, refName, candName }) {
  const shown = rows.filter(([, a, b]) => a != null || b != null);
  if (!shown.length) return <p className={s.detailEmpty}>—</p>;
  return (
    <div className={s.axes}>
      <p className={s.legend}>
        <span className={s.legendRef}>{refName}</span>
        <span className={s.legendCand}>{candName}</span>
      </p>
      {shown.map(([label, a, b, text, max = 100]) => (
        <div key={label} className={s.pair}>
          <span>{label}</span>
          <span className={s.bars}>
            <i
              className={s.barRef}
              style={{ "--w": `${Math.min(100, (100 * (a ?? 0)) / max)}%` }}
            />
            <i
              className={s.barCand}
              style={{ "--w": `${Math.min(100, (100 * (b ?? 0)) / max)}%` }}
            />
          </span>
          <em>
            {text(a)} → <b>{text(b)}</b>
          </em>
        </div>
      ))}
    </div>
  );
}

function ComponentDetail({ part, reference, candidate }) {
  const { t, td, locale } = useI18n();
  const fmt = (value, digits = 0, unit = "") =>
    value == null
      ? "—"
      : formatLocalizedNumber(value, digits, locale, { unit: unit.trim() });
  const r = reference.context || {},
    c = candidate.context || {};
  const names = [reference.name, candidate.name];
  if (part === "role") {
    const max =
      Math.max(
        0.05,
        ...SHARE_SPECS.flatMap(([k]) => [r.shares?.[k] ?? 0, c.shares?.[k] ?? 0]),
      ) * 1.15;
    return (
      <Pairs
        refName={names[0]}
        candName={names[1]}
        rows={SHARE_SPECS.map(([k, ns, msgKey]) => [
          ns === "t" ? t(msgKey) : td(msgKey),
          r.shares?.[k],
          c.shares?.[k],
          (v) => fmt(v == null ? null : v * 100, 1, "%"),
          max,
        ])}
      />
    );
  }
  if (part === "style")
    return (
      <Pairs
        refName={r.team?.name || names[0]}
        candName={c.team?.name || names[1]}
        rows={STYLE_KEYS.map(([k, fallback]) => [
          k === "possession"
            ? t("home.statPossession")
            : localizeClubMetricShortLabel(k, td, fallback),
          r.style?.[k],
          c.style?.[k],
          (v) => fmt(v),
        ])}
      />
    );
  if (part === "defense")
    return (
      <Pairs
        refName={names[0]}
        candName={names[1]}
        rows={[
          [
            td("player.repl.defActions90"),
            r.defensiveP90,
            c.defensiveP90,
            (v) => fmt(v, 1),
            Math.max(1, r.defensiveP90 ?? 0, c.defensiveP90 ?? 0) * 1.15,
          ],
          [td("player.stats.colPosPct"), r.defensive, c.defensive, (v) => fmt(v)],
        ]}
      />
    );
  if (part === "effort")
    return (
      <Pairs
        refName={names[0]}
        candName={names[1]}
        rows={[
          [
            td("player.chart.distPer90"),
            r.distanceP90,
            c.distanceP90,
            (v) => fmt(v == null ? null : v / 1000, 1, "km"),
            13000,
          ],
          [
            td("player.repl.fastRun90"),
            r.runningP90,
            c.runningP90,
            (v) => fmt(v, 0, "m"),
            Math.max(1, r.runningP90 ?? 0, c.runningP90 ?? 0) * 1.15,
          ],
          [
            td("player.repl.sprints90"),
            r.sprintsP90,
            c.sprintsP90,
            (v) => fmt(v, 1),
            Math.max(1, r.sprintsP90 ?? 0, c.sprintsP90 ?? 0) * 1.15,
          ],
          [td("player.stats.colPosPct"), r.effort, c.effort, (v) => fmt(v)],
        ]}
      />
    );
  if (part === "discipline")
    return (
      <Pairs
        refName={names[0]}
        candName={names[1]}
        rows={[
          [
            td("player.repl.fouls90"),
            r.foulsP90,
            c.foulsP90,
            (v) => fmt(v, 1),
            Math.max(1, r.foulsP90 ?? 0, c.foulsP90 ?? 0) * 1.15,
          ],
          [
            td("player.repl.cards90"),
            r.cardPointsP90,
            c.cardPointsP90,
            (v) => fmt(v, 2),
            Math.max(0.1, r.cardPointsP90 ?? 0, c.cardPointsP90 ?? 0) * 1.15,
          ],
          [td("player.repl.disciplineScore"), r.discipline, c.discipline, (v) => fmt(v)],
        ]}
      />
    );
  return (
    <Pairs
      refName={names[0]}
      candName={names[1]}
      rows={AXES.map(([k]) => [
        td(`player.repl.axis.${k}`),
        reference.axes?.[k],
        candidate.axes?.[k],
        (v) => fmt(v),
      ])}
    />
  );
}

/** The five profile axes as a pentagon: the replaced player in grey, the candidate in blue.
 *  Hovering, focusing or tapping an axis reads both values; the legend hides either player. */
function ProfileRadar({ reference, candidate }) {
  const { td } = useI18n();
  const [active, setActive] = useState(null),
    [hidden, setHidden] = useState({ reference: false, candidate: false });
  if (!reference.axes && !candidate.axes) return null;
  const W = 340,
    H = 300,
    cx = 170,
    cy = 152,
    R = 108;
  const at = (i, v) => {
    const angle = -Math.PI / 2 + (i * 2 * Math.PI) / AXES.length;
    return [
      cx + Math.cos(angle) * R * (v / 100),
      cy + Math.sin(angle) * R * (v / 100),
    ];
  };
  const polygon = (axes) =>
    AXES.map(([key], i) =>
      at(i, axes?.[key] ?? 0)
        .map((x) => x.toFixed(1))
        .join(","),
    ).join(" ");
  const value = (axes, key) => (axes?.[key] == null ? "—" : axes[key]);
  const players = [
    ["reference", reference, s.radarRef],
    ["candidate", candidate, s.radarCand],
  ];
  return (
    <figure className={s.radar} data-radar="">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={td("player.repl.radarAria", {
          ref: reference.name,
          cand: candidate.name,
        })}
      >
        {[25, 50, 75, 100].map((k) => (
          <polygon
            key={k}
            className={s.radarGrid}
            points={AXES.map((_, i) => at(i, k).join(",")).join(" ")}
          />
        ))}
        {AXES.map(([key], i) => {
          const [x, y] = at(i, 100);
          return (
            <line
              key={key}
              className={`${s.radarSpoke} ${active === key ? s.radarSpokeOn : ""}`}
              x1={cx}
              y1={cy}
              x2={x}
              y2={y}
            />
          );
        })}
        {players.map(([who, player, cls]) =>
          hidden[who] ? null : (
            <polygon key={who} className={cls} points={polygon(player.axes)} />
          ),
        )}
        {players.map(([who, player, cls]) =>
          hidden[who]
            ? null
            : AXES.map(([key], i) => {
                const [x, y] = at(i, player.axes?.[key] ?? 0);
                return (
                  <circle
                    key={`${who}${key}`}
                    className={cls}
                    cx={x}
                    cy={y}
                    r={active === key ? 5 : 3}
                  />
                );
              }),
        )}
        {AXES.map(([key], i) => {
          const label = td(`player.repl.axis.${key}`);
          const [x, y] = at(i, 128);
          const on = active === key;
          return (
            <g
              key={key}
              className={`${s.radarAxis} ${on ? s.radarAxisOn : ""}`}
              tabIndex={0}
              role="button"
              aria-pressed={on}
              aria-label={`${label} : ${reference.name} ${value(reference.axes, key)}, ${candidate.name} ${value(candidate.axes, key)}`}
              data-radar-axis={key}
              onMouseEnter={() => setActive(key)}
              onMouseLeave={() => setActive(null)}
              onFocus={() => setActive(key)}
              onBlur={() => setActive(null)}
              onClick={() => setActive(on ? null : key)}
            >
              <rect
                x={x - 46}
                y={y - 16}
                width="92"
                height={on ? 40 : 24}
                rx="6"
                className={s.radarHit}
              />
              <text x={x} y={y} textAnchor="middle">
                {label}
              </text>
              {on && (
                <text
                  x={x}
                  y={y + 16}
                  textAnchor="middle"
                  className={s.radarValues}
                >
                  <tspan className={s.radarRefText}>
                    {value(reference.axes, key)}
                  </tspan>
                  <tspan dx="4">·</tspan>
                  <tspan dx="4" className={s.radarCandText}>
                    {value(candidate.axes, key)}
                  </tspan>
                </text>
              )}
            </g>
          );
        })}
      </svg>
      <figcaption className={s.radarLegend}>
        {players.map(([who, player]) => (
          <button
            key={who}
            type="button"
            aria-pressed={!hidden[who]}
            className={who === "reference" ? s.legendRef : s.legendCand}
            onClick={() => setHidden((h) => ({ ...h, [who]: !h[who] }))}
            data-radar-toggle={who}
          >
            {player.name}
          </button>
        ))}
      </figcaption>
    </figure>
  );
}

/** « Comparer » compares the candidate with the player he would replace: both go into the
 *  comparison and it opens; pressed again, the candidate leaves it (the reference stays). */
function CompareWithReference({ reference, candidate, season }) {
  const research = useResearch(),
    f = useFootballData(),
    flt = useFootballFilters(),
    { t, td } = useI18n();
  const selectionCtx = { season: f.season, focus: f.focus, filters: flt.filters };
  const entry = (p) =>
    playerSelection(
      { id: p.id, name: p.name, imageUrl: p.image_url },
      selectionCtx,
      season,
    );
  const ref = entry(reference),
    cand = entry(candidate);
  const selected = research.isComparing(cand);
  return (
    <button
      type="button"
      className="button button-secondary"
      aria-pressed={selected}
      aria-label={td(
        selected ? "player.repl.removePairAria" : "player.repl.comparePairAria",
        { cand: candidate.name, ref: reference.name },
      )}
      disabled={!research.ready}
      onClick={() => {
        if (selected) return research.toggleComparison(cand);
        const key = (e) => comparisonKey(e);
        const others = research.data.comparison.filter(
          (item) => key(item) !== key(ref) && key(item) !== key(cand),
        );
        if (others.length + 2 > 4)
          return research.setMessage(td("player.repl.limitReached"));
        // The replaced player first, marked, then the others and the candidate.
        research.setComparisonKind("players");
        research.update((previous) => ({
          ...previous,
          comparison: [
            { ...ref, replaces: true },
            ...others.map(({ replaces, ...item }) => item),
            cand,
          ],
        }));
        research.setComparing(true);
      }}
      data-compare-with-reference=""
    >
      <Icon name="compare" />
      {selected ? td("player.repl.inCompare") : t("research.compare")}
    </button>
  );
}

function Comparison({ reference, candidate, season, inline = false }) {
  const f = useFootballData();
  const { td, locale } = useI18n();
  const [part, setPart] = useState("role");
  const fit = candidate.fit || {
    score: candidate.similarity,
    profile: candidate.similarity,
  };
  return (
    // On a phone the comparison opens under the selected player (inline), not after the list.
    <section
      className={`${s.comparison} ${inline ? s.inline : s.side}`}
      {...(inline
        ? { "data-replacement-comparison-inline": candidate.id }
        : { "data-replacement-comparison": candidate.id })}
      aria-label={td("player.tab.compare")}
    >
      <div className={s.comparisonHead}>
        <h3 className={s.comparisonTitle}>
          <span>{reference.name}</span>
          <span aria-hidden="true">→</span>
          <span>{candidate.name}</span>
        </h3>
        <strong
          className={s.score}
          aria-label={td("player.repl.fitAria", { score: fit.score })}
        >
          {fit.score}
          <small>%</small>
        </strong>
      </div>
      <ProfileRadar reference={reference} candidate={candidate} />
      <div
        className={s.components}
        role="group"
        aria-label={td("player.repl.sort.fit")}
      >
        {COMPONENT_KEYS.map((key) => (
          <button
            key={key}
            type="button"
            className={s.component}
            aria-pressed={part === key}
            onClick={() => setPart(key)}
            data-fit-component={key}
          >
            <span>{td(`player.repl.comp.${key}`)}</span>
            <i
              className={s.componentBar}
              style={{ "--w": `${fit[key] ?? 0}%` }}
            />
            <b>{fit[key] ?? "—"}</b>
          </button>
        ))}
      </div>
      <div className={s.detail}>
        <ComponentDetail
          part={part}
          reference={reference}
          candidate={candidate}
        />
      </div>
      <dl className={s.trio}>
        <div>
          <dt>{td("player.bio.age")}</dt>
          <dd>
            {candidate.age == null
              ? "—"
              : td("player.bio.ageYears", { age: candidate.age })}
          </dd>
          {reference.age != null && candidate.age != null && (
            <Delta
              value={candidate.age - reference.age}
              unit={td("player.repl.yearUnit")}
              better="lower"
            />
          )}
        </div>
        <div>
          <dt>{td("player.chart.value")}</dt>
          <dd>{formatMarketAmount(candidate.value_eur, locale, td)}</dd>
          {reference.value_eur != null && candidate.value_eur != null && (
            <Delta
              value={(candidate.value_eur - reference.value_eur) / 1e6}
              unit={td("player.repl.millionUnit")}
              better="lower"
            />
          )}
        </div>
        <div>
          <dt>{td("player.cmp.gradeShort")}</dt>
          <dd>{candidate.grade == null ? "—" : candidate.grade}</dd>
          {reference.grade != null && candidate.grade != null && (
            <Delta value={candidate.grade - reference.grade} better="higher" />
          )}
        </div>
      </dl>
      <div className={s.actions}>
        <Link prefetch={false}
          className="button"
          href={f.href("/joueurs/", { id: candidate.id, q: "" })}
        >
          {td("player.repl.seeProfile")}
        </Link>
        <CompareWithReference
          reference={reference}
          candidate={candidate}
          season={season}
        />
        <BookmarkButton
          kind="players"
          id={candidate.id}
          name={candidate.name}
          imageUrl={candidate.image_url}
          season={season}
        />
      </div>
    </section>
  );
}

export default function PlayerReplacements({ fallback }) {
  const f = useFootballData(),
    { t, td, locale } = useI18n(),
    params = useSearchParams();
  const referenceId =
    params.get("replace") || fallback?.playerId || fallback?.id || null;
  const [age, setAge] = useState("all"),
    [value, setValue] = useState("all"),
    [sort, setSort] = useState("fit"),
    [picked, setPicked] = useState(null);
  const read = usePlayerReplacements(referenceId, f.season, { age, value });
  const data = read.value;
  const rows = useMemo(
    () => sortCandidates(data?.similar || [], sort),
    [data, sort],
  );
  const selected = rows.find((row) => row.id === picked) || rows[0] || null;
  const choose = (id) => {
    setReference(id);
    setPicked(null);
  };
  const reference = data?.reference;
  const ageItems = AGE_FILTERS.map(([id]) => [
    id,
    id === "all" ? td("player.repl.ageAll") : td("player.repl.ageMax", { age: id }),
  ]);
  const valueItems = VALUE_FILTERS.map(([id]) => [
    id,
    id === "all"
      ? td("player.repl.valAll")
      : td("player.repl.valMax", {
          val: td("club.eurMillion", {
            value: formatLocalizedNumber(Number(id) / 1e6, 0, locale),
          }),
        }),
  ]);
  const sortItems = REPLACEMENT_SORTS.map(([id]) => [
    id,
    td(`player.repl.sort.${id}`),
  ]);
  return (
    <div className={s.root}>
      <div className={s.head}>
        {reference ? (
          <div
            className={s.reference}
            data-reference-team={
              reference.context?.team?.name ?? reference.team?.name ?? ""
            }
          >
            <Media
              name={reference.name}
              url={reference.image_url}
              className={`crest ${s.avatar}`}
            />
            <h2 className={s.referenceName}>{reference.name}</h2>
            <p className={s.referenceMeta}>
              {subtitle(reference, t) && <span>{subtitle(reference, t)}</span>}
              {reference.age != null && (
                <span>{td("player.bio.ageYears", { age: reference.age })}</span>
              )}
              {reference.value_eur != null && (
                <span>{formatMarketAmount(reference.value_eur, locale, td)}</span>
              )}
              {reference.grade != null && (
                <span>
                  {td("player.cmp.gradeShort")} <Grade value={reference.grade} scale={10} />
                </span>
              )}
            </p>
          </div>
        ) : (
          <span />
        )}
        <ReferenceSearch season={f.season} onPick={choose} />
      </div>
      <div className={s.chips} data-chip-row="">
        <ChipGroup
          label={td("player.bio.age")}
          value={age}
          items={ageItems}
          onChange={setAge}
        />
        <ChipGroup
          label={td("player.chart.value")}
          value={value}
          items={valueItems}
          onChange={setValue}
        />
        <ChipGroup
          label={td("player.repl.sortLabel")}
          value={sort}
          items={sortItems}
          onChange={setSort}
        />
      </div>
      {!referenceId || !read.enabled ? (
        <Empty>{td("player.repl.choosePlayer")}</Empty>
      ) : read.error ? (
        <div role="alert" className="notice notice-warning">
          {String(read.error)}{" "}
          <button onClick={read.retry}>{t("errors.retry")}</button>
        </div>
      ) : data === null ? (
        <Empty>{td("player.repl.notEnoughMinutes")}</Empty>
      ) : !data ? (
        <Skeleton
          data-page-loading=""
          kind="table"
          lines={8}
          label={td("player.repl.searching")}
        />
      ) : !rows.length ? (
        <div className={s.none}>
          <Empty>{td("player.repl.noMatches")}</Empty>
          {(age !== "all" || value !== "all") && (
            <button
              type="button"
              className="button button-secondary"
              onClick={() => {
                setAge("all");
                setValue("all");
              }}
            >
              {td("player.repl.clearFilters")}
            </button>
          )}
        </div>
      ) : (
        <div className={s.body}>
          <div className={s.listCard}>
            <div className={s.listHead} aria-hidden="true">
              <span>{t("home.colPlayer")}</span>
              <span>{td("player.repl.sort.fit")}</span>
              <span className={s.ageCol}>{td("player.bio.age")}</span>
              <span>{td("player.chart.value")}</span>
              <span>{td("player.cmp.gradeShort")}</span>
            </div>
            <ul className={s.list}>
              {rows.map((row) => (
                <li key={row.id}>
                  <button
                    type="button"
                    className={s.candidate}
                    aria-pressed={row.id === selected?.id}
                    onClick={() => setPicked(row.id)}
                    data-replacement-candidate={row.id}
                    data-name={row.name}
                    data-age={row.age ?? ""}
                    data-value={row.value_eur ?? ""}
                    data-note={row.grade ?? ""}
                    data-similarity={row.similarity}
                    data-team={row.context?.team?.name ?? row.team?.name ?? ""}
                    data-fit={row.fit?.score ?? row.similarity}
                  >
                    <span className={s.who}>
                      <Media
                        name={row.name}
                        url={row.image_url}
                        className="crest"
                      />
                      <span>
                        <strong>{row.name}</strong>
                        <small>
                          {subtitle(row, t)}
                          {row.levelGap != null && (
                            <span className={s.tag}>{td("player.repl.weakerLeague")}</span>
                          )}
                        </small>
                      </span>
                    </span>
                    <span className={s.similarity}>
                      <span>
                        {formatLocalizedNumber(
                          row.fit?.score ?? row.similarity,
                          0,
                          locale,
                          { unit: "%" },
                        )}
                      </span>
                      <i
                        style={{
                          "--w": `${row.fit?.score ?? row.similarity}%`,
                        }}
                      />
                    </span>
                    <span className={s.ageCol}>
                      {row.age == null
                        ? "—"
                        : td("player.bio.ageYears", { age: row.age })}
                    </span>
                    <span className={s.value}>
                      {formatMarketAmount(row.value_eur, locale, td)}
                    </span>
                    <span>
                      {row.grade == null ? "—" : <Grade value={row.grade} scale={10} />}
                    </span>
                  </button>
                  {reference && row.id === selected?.id && (
                    <Comparison
                      reference={reference}
                      candidate={row}
                      season={f.season}
                      inline
                    />
                  )}
                </li>
              ))}
            </ul>
          </div>
          {reference && selected && (
            <Comparison
              reference={reference}
              candidate={selected}
              season={f.season}
            />
          )}
        </div>
      )}
    </div>
  );
}
