"use client";
import "../favorites.css";
import React, { useId, useLayoutEffect, useRef, useState } from "react";
import Link from "next/link";
import { createPortal } from "react-dom";
import { useResearch } from "../hooks/ResearchContext.jsx";
import { useFootball } from "../hooks/FootballContext.jsx";
import { SCOUT_METRICS, SCOUTING_VERSION } from "../services/scouting.js";
import { explain } from "../services/glossary.js";
import {
  comparisonKey,
  playerSelection,
} from "../services/research-storage.js";
import { fantasyProviderFromListId } from "../services/fantasy-squads.js";
import { number } from "../services/format.js";
import { Empty, Media, Modal } from "./UI.jsx";
import PageFeedback from "./PageFeedback.jsx";
import Icon from "./Icon.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeMetricDescription, localizeMetricLabel } from "../i18n/domain.js";
import { useGlossary } from "../i18n/glossary-client.js";

/**
 * True once the visitor has saved at least one record of this kind. A
 * non-empty saved list becomes the first tab, and the default one, of its page.
 */
export function useHasSaved(kind) {
  const r = useResearch();
  return Boolean(
    r?.ready &&
    r.data.lists.some((list) =>
      list.entries.some((entry) => entry.kind === kind),
    ),
  );
}
export function ResearchTabs({
  label,
  value,
  items,
  onChange,
  panelId,
  animated = false,
  secondaryNav = false,
}) {
  const id = useId(),
    refs = useRef([]),
    list = useRef(null),
    indicator = useRef(null),
    ready = useRef(false),
    geometry = useRef(null);
  const selectedIndex = items.findIndex(([key]) => key === value);
  const positionIndicator = (index, animate = false) => {
    const container = list.current,
      line = indicator.current,
      active = refs.current[index];
    if (!animated || !container || !line || !active) return;
    const left =
      active.getBoundingClientRect().left -
      container.getBoundingClientRect().left +
      container.scrollLeft -
      container.clientLeft;
    const width = active.getBoundingClientRect().width;
    if (
      geometry.current &&
      Math.abs(geometry.current.left - left) < 0.1 &&
      Math.abs(geometry.current.width - width) < 0.1
    )
      return;
    line.style.transition = animate && ready.current ? "" : "none";
    line.style.transform = `translateX(${left}px) scaleX(${width})`;
    geometry.current = { left, width };
    container.dataset.indicatorReady = "true";
    ready.current = true;
  };
  useLayoutEffect(() => {
    if (!animated) {
      ready.current = false;
      geometry.current = null;
      if (list.current) delete list.current.dataset.indicatorReady;
      return;
    }
    const container = list.current;
    const measure = () => positionIndicator(selectedIndex);
    measure();
    const observer =
      typeof ResizeObserver === "undefined"
        ? null
        : new ResizeObserver(() => measure());
    if (observer) {
      observer.observe(container);
      for (const node of refs.current) if (node) observer.observe(node);
    }
    const update = () => measure();
    window.addEventListener("resize", update);
    document.fonts?.addEventListener?.("loadingdone", update);
    let live = true;
    document.fonts?.ready?.then(() => {
      if (live) update();
    });
    return () => {
      live = false;
      observer?.disconnect();
      window.removeEventListener("resize", update);
      document.fonts?.removeEventListener?.("loadingdone", update);
    };
  }, [animated, selectedIndex, items]);
  return (
    <div
      ref={list}
      className={`research-tabs${animated ? " research-tabs-animated" : ""}`}
      data-secondary-nav={secondaryNav ? "" : undefined}
      role="tablist"
      aria-label={label}
    >
      {items.map(([key, title], i) => (
        <button
          key={key}
          ref={(node) => {
            refs.current[i] = node;
          }}
          type="button"
          role="tab"
          id={`${id}-${key}`}
          aria-controls={panelId}
          aria-selected={key === value}
          tabIndex={key === value ? 0 : -1}
          onClick={(event) => {
            positionIndicator(i, key !== value && event.detail !== 0);
            onChange(key);
          }}
          onKeyDown={(event) => {
            let next;
            if (event.key === "ArrowRight") next = (i + 1) % items.length;
            if (event.key === "ArrowLeft")
              next = (i + items.length - 1) % items.length;
            if (event.key === "Home") next = 0;
            if (event.key === "End") next = items.length - 1;
            if (next !== undefined) {
              event.preventDefault();
              positionIndicator(next);
              onChange(items[next][0]);
              refs.current[next]?.focus();
            }
          }}
        >
          {title}
        </button>
      ))}
      {animated && (
        <span
          ref={indicator}
          className="research-tabs-indicator"
          aria-hidden="true"
        />
      )}
    </div>
  );
}

export function MetricInfo({ metric, observed, total }) {
  const { lang, t } = useI18n();
  const glossary = useGlossary(lang);
  const [open, setOpen] = useState(false);
  const definition = SCOUT_METRICS[metric];
  if (!definition) return null;
  const label = localizeMetricLabel(metric, t, definition.label);
  const description = localizeMetricDescription(metric, definition, t, glossary, lang, explain);
  return (
    <>
      <button
        type="button"
        className="metric-info"
        aria-label={t("research.definitionAria", { label })}
        onClick={() => setOpen(true)}
      >
        <Icon name="info" />
      </button>
      {open && (
        <Modal title={label} onClose={() => setOpen(false)}>
          {description && <p>{description}</p>}
          <dl className="research-definition">
            <div>
              <dt>{t("research.calculation")}</dt>
              <dd>
                {definition.ratio
                  ? t("research.calcRatio")
                  : t("research.calcAggregate")}
              </dd>
            </div>
            {observed != null && (
              <div>
                <dt>{t("research.coverage")}</dt>
                <dd>
                  {t("research.coverageMatches", {
                    observed: number(observed),
                    total: number(total),
                  })}
                </dd>
              </div>
            )}
            <div>
              <dt>{t("research.percentiles")}</dt>
              <dd>
                {definition.rankable
                  ? t("research.percentilesRankable")
                  : t("research.percentilesUnrankable")}
              </dd>
            </div>
          </dl>
        </Modal>
      )}
    </>
  );
}

export function MetricPicker({
  label,
  value,
  onChange,
  includeMeta = false,
}) {
  const { t } = useI18n();
  const resolvedLabel = label ?? t("research.indicators");
  const [open, setOpen] = useState(false);
  const all = [
    ...(includeMeta
      ? [
          ["score", { label: t("players.colVegaScore") }],
          ["matches", { label: t("ranking.matches") }],
          ["minutes", { label: t("research.avgMinutes") }],
        ]
      : []),
    ...Object.entries(SCOUT_METRICS).map(([key, def]) => [
      key,
      { ...def, label: localizeMetricLabel(key, t, def.label) },
    ]),
  ];
  return (
    <>
      <button className="button button-secondary" onClick={() => setOpen(true)}>
        <Icon name="filters" />
        {resolvedLabel}
      </button>
      {open && (
        <Modal title={resolvedLabel} onClose={() => setOpen(false)}>
          <div className="research-checklist">
            {all.map(([key, definition]) => (
              <label key={key}>
                <input
                  type="checkbox"
                  checked={value.includes(key)}
                  disabled={value.length === 1 && value[0] === key}
                  onChange={() =>
                    onChange(
                      value.includes(key)
                        ? value.filter((x) => x !== key)
                        : [...value, key],
                    )
                  }
                />
                {definition.label}
              </label>
            ))}
          </div>
        </Modal>
      )}
    </>
  );
}

export function BookmarkButton({
  kind,
  id,
  name,
  imageUrl,
  season,
  compact = false,
}) {
  const { t } = useI18n();
  const research = useResearch();
  const selected = research.isFavorite(kind, id);
  return (
    <button
      type="button"
      className={`research-bookmark${selected ? " is-saved" : ""}${compact ? " icon-button" : " button button-secondary"}`}
      disabled={!research.ready}
      aria-pressed={selected}
      aria-label={t(
        selected ? "research.removeFavoriteAria" : "research.addFavoriteAria",
        { name },
      )}
      onClick={() =>
        research.toggleFavorite({ kind, id, name, imageUrl, season })
      }
    >
      <Icon name="bookmark" />
      {/* « Favoris », not « Enregistrer » (hugo, 27 Nov 2026, § 86). */}
      {!compact && (selected ? t("research.inFavorites") : t("research.favorites"))}
    </button>
  );
}

export function ComparePlayerButton({ profile, season, compact = false }) {
  const { t } = useI18n();
  const research = useResearch();
  const f = useFootball(),
    entry = playerSelection(profile, f, season);
  const selected = research.isComparing(entry);
  return (
    <button
      className={compact ? "icon-button" : "button button-secondary"}
      aria-pressed={selected}
      aria-label={t(
        selected ? "research.removeCompareAria" : "research.addCompareAria",
        { name: profile.name, season },
      )}
      disabled={!research.ready}
      onClick={() => research.toggleComparison(entry)}
    >
      <Icon name="compare" />
      {!compact && (selected ? t("research.inComparison") : t("research.compare"))}
    </button>
  );
}

export function ResearchComparisonTray({ performanceComparison = false }) {
  const { t } = useI18n();
  const r = useResearch(),
    f = useFootball();
  if (
    !r.data.comparison.length ||
    r.comparing ||
    (performanceComparison &&
      f.comparison.length &&
      r.comparisonKind === "performances")
  )
    return null;
  return (
    <aside
      className="compare-tray research-compare-tray"
      aria-label={t("research.compareTrayAria")}
    >
      <strong>{r.data.comparison.length}/4</strong>
      {r.data.comparison.map((item) => (
        <span className="compare-pill" key={comparisonKey(item)}>
          {item.name}
          <small>{item.season}</small>
          <button
            aria-label={t("research.removeFromComparisonAria", {
              name: item.name,
              season: item.season,
            })}
            onClick={() => r.toggleComparison(item)}
          >
            ×
          </button>
        </span>
      ))}
      <button
        className="button button-primary"
        disabled={r.data.comparison.length < 2}
        onClick={() => r.setComparing(true)}
      >
        {t("research.compare")}
      </button>
      <button
        className="button button-ghost"
        onClick={() =>
          r.update((previous) => ({ ...previous, comparison: [] }))
        }
      >
        {t("research.clear")}
      </button>
    </aside>
  );
}

export function SavedViews() {
  const { t } = useI18n();
  const r = useResearch();
  const [open, setOpen] = useState(false),
    [name, setName] = useState("");
  return (
    <>
      <button className="button button-secondary" onClick={() => setOpen(true)}>
        <Icon name="save" />
        {t("research.searches")}
      </button>
      {open && (
        <Modal title={t("research.savedSearches")} onClose={() => setOpen(false)}>
          <form
            className="research-inline-form"
            onSubmit={(event) => {
              event.preventDefault();
              if (!name.trim()) return;
              const view = {
                id: `view-${Date.now()}`,
                name: name.trim(),
                query: window.location.search,
                settings: r.data.settings,
              };
              r.update((previous) => ({
                ...previous,
                views: [...previous.views, view],
              }));
              setName("");
            }}
          >
            <input
              aria-label={t("research.searchName")}
              placeholder={t("research.searchName")}
              maxLength={60}
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
            />
            <button className="button button-primary">
              {t("research.saveView")}
            </button>
          </form>
          <ul className="research-saved-list">
            {r.data.views.map((view) => (
              <li key={view.id}>
                <button
                  className="inline-link"
                  onClick={() => {
                    r.setSettings(view.settings);
                    window.history.replaceState(
                      null,
                      "",
                      "/joueurs?" + view.query,
                    );
                    setOpen(false);
                  }}
                >
                  {view.name}
                </button>
                <button
                  className="icon-button"
                  aria-label={t("research.deleteSearchAria", { name: view.name })}
                  onClick={() =>
                    r.update((previous) => ({
                      ...previous,
                      views: previous.views.filter(
                        (item) => item.id !== view.id,
                      ),
                    }))
                  }
                >
                  <Icon name="close" />
                </button>
              </li>
            ))}
          </ul>
          {!r.data.views.length && <Empty>{t("research.noSavedSearches")}</Empty>}
        </Modal>
      )}
    </>
  );
}

export function ResearchLists({ kind = "players" }) {
  const { t } = useI18n();
  const r = useResearch(),
    f = useFootball();
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  // Fantasy watchlists only hold players: keep them out of /clubs, /nations, and /matchs.
  const visibleLists =
    kind === "players"
      ? r.data.lists
      : r.data.lists.filter((list) => !fantasyProviderFromListId(list.id));
  const selectedList =
    visibleLists.find((list) => list.id === r.data.activeList) ||
    visibleLists[0] ||
    r.currentList;
  const entries = selectedList.entries.filter((item) => item.kind === kind);
  const emptyKey =
    kind === "players"
      ? "research.emptyPlayers"
      : kind === "clubs"
        ? "research.emptyClubs"
        : kind === "nations"
          ? "research.emptyNations"
          : "research.emptyMatches";
  const emptyCta =
    kind === "clubs"
      ? { href: f.href("/clubs/", { clubsView: "explore" }), label: t("clubs.explore") }
      : kind === "players"
        ? { href: f.href("/joueurs/", { playersView: "table" }), label: t("players.performancesTab") }
        : null;
  const route =
    kind === "players"
      ? "/joueurs/"
      : kind === "clubs"
        ? "/clubs/"
        : kind === "nations"
          ? "/nations/"
          : "/matchs/";
  const mediaKind = kind === "players" ? "player" : "club";
  const displayListName = (list) =>
    list.id === "main" && list.name === "Ma sélection"
      ? t("research.defaultList")
      : list.name;
  const activeListName = displayListName(selectedList);
  const fantasyProviderId =
    kind === "players" ? fantasyProviderFromListId(selectedList.id) : "";
  return (
    <section className="favorites-section" aria-label={t("research.favorites")}>
      <div className="favorites-bar">
        <div
          className="favorites-lists"
          role="group"
          aria-label={t("research.activeListAria")}
        >
          {visibleLists.map((list) => {
            const count = list.entries.filter((item) => item.kind === kind).length;
            const active = list.id === selectedList.id;
            return (
              <button
                key={list.id}
                type="button"
                className="favorites-list-pill"
                aria-pressed={active}
                onClick={() =>
                  r.update((previous) => ({
                    ...previous,
                    activeList: list.id,
                  }))
                }
              >
                <span>{displayListName(list)}</span>
                <span className="favorites-list-count">{number(count)}</span>
              </button>
            );
          })}
          {creating ? (
            <form
              className="favorites-new-form"
              onSubmit={(event) => {
                event.preventDefault();
                if (!name.trim()) return;
                const list = {
                  id: `list-${Date.now()}`,
                  name: name.trim(),
                  entries: [],
                };
                r.update((previous) => ({
                  ...previous,
                  lists: [...previous.lists, list],
                  activeList: list.id,
                }));
                setName("");
                setCreating(false);
              }}
            >
              <input
                autoFocus
                aria-label={t("research.listNameAria")}
                placeholder={t("research.newListPlaceholder")}
                maxLength={60}
                value={name}
                onChange={(e) => setName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Escape") {
                    setCreating(false);
                    setName("");
                  }
                }}
                required
              />
              <button type="submit" className="favorites-new-submit">
                {t("research.createList")}
              </button>
              <button
                type="button"
                className="favorites-new-cancel"
                aria-label={t("ui.close")}
                onClick={() => {
                  setCreating(false);
                  setName("");
                }}
              >
                <Icon name="close" />
              </button>
            </form>
          ) : (
            <button
              type="button"
              className="favorites-new-trigger"
              onClick={() => setCreating(true)}
            >
              + {t("research.newListPlaceholder")}
            </button>
          )}
        </div>
        {visibleLists.length > 1 && (
          <button
            type="button"
            className="favorites-delete"
            onClick={() =>
              r.update((previous) => {
                const lists = previous.lists.filter(
                  (list) => list.id !== selectedList.id,
                );
                return {
                  ...previous,
                  lists,
                  activeList: lists[0]?.id || previous.activeList,
                };
              })
            }
          >
            {t("research.deleteList")}
          </button>
        )}
      </div>
      <article className="favorites-card" aria-label={activeListName}>
        <div className="favorites-card-head">
          <span className="favorites-kicker">{activeListName}</span>
        </div>
        {entries.length ? (
          <ol className="favorites-rows">
            {entries.map((entry) => (
              <li key={entry.id}>
                <Link
                  className="favorites-row-link"
                  href={f.href(route, {
                    id: entry.id,
                    season: entry.season || f.season,
                    league: "all",
                    q: "",
                    gmin: "",
                    smin: "",
                    stats: "",
                  })}
                  prefetch={false}
                >
                  {kind !== "matches" && (
                    <Media
                      name={entry.name}
                      url={entry.imageUrl}
                      kind={mediaKind}
                      size={32}
                      className={
                        kind === "players"
                          ? "player-avatar favorites-media"
                          : "crest favorites-media"
                      }
                    />
                  )}
                  <span className="favorites-row-copy">
                    <strong>{entry.name}</strong>
                    {entry.season && <small>{entry.season}</small>}
                  </span>
                </Link>
                <BookmarkButton {...entry} compact />
              </li>
            ))}
          </ol>
        ) : (
          <div className="favorites-empty">
            <p>{t(emptyKey)}</p>
            {emptyCta && (
              <Link
                className="favorites-empty-cta"
                href={emptyCta.href}
                prefetch={false}
              >
                {emptyCta.label} <Icon name="arrow" />
              </Link>
            )}
          </div>
        )}
      </article>
      {fantasyProviderId && (
        <PageFeedback
          entityType="fantasy"
          entityName={activeListName}
          entityId={fantasyProviderId}
          fallbackPath="/joueurs?playersView=lists"
        />
      )}
    </section>
  );
}

export function ReportButton({ title, context, children }) {
  const { locale, t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button className="button button-secondary" onClick={() => setOpen(true)}>
        <Icon name="eye" />
        {t("research.report")}
      </button>
      {open &&
        createPortal(
          <div className="research-print-root">
            <Modal title={title} onClose={() => setOpen(false)}>
              <article className="research-report">
                <header>
                  <strong>Vega</strong>
                  <p>{context}</p>
                  <small>
                    {new Date().toLocaleDateString(locale)} ·{" "}
                    {SCOUTING_VERSION}
                  </small>
                </header>
                {children}
              </article>
            </Modal>
          </div>,
          document.body,
        )}
    </>
  );
}
