import Link from "next/link";
import Icon from "./Icon.jsx";
import { pages } from "../../../shared/pages.js";
import React, {
  lazy,
  Suspense,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  useFootball,
  useFootballData,
  useFootballFilters,
  useFootballUI,
} from "../hooks/FootballContext.jsx";
import { useResearch } from "../hooks/ResearchContext.jsx";
import { recordPreselectionChange } from "../hooks/usePreselect.js";
import { AdvancedPanel, AdvancedToggle } from "./AdvancedFilters.jsx";
const PlayerDialog = lazy(() => import("./PlayerDetails.jsx"));
const Comparison = lazy(() =>
  import("./PlayerDetails.jsx").then((mod) => ({ default: mod.Comparison })),
);
import { advancedChips, countAdvanced } from "../services/advanced-filters.js";
import SiteHeader from "./SiteHeader.jsx";
import SiteFooter from "./SiteFooter.jsx";
import TabBar from "./TabBar.jsx";
import { SectionSegments } from "./SiteNavigation.jsx";
import PageWorkspace from "./PageWorkspace.jsx";
import NavigationPrefetch from "./NavigationPrefetch.jsx";
import PlayerSearchResults from "./PlayerSearchResults.jsx";
import {
  CompetitionPicker,
  EUROPE_SCOPE,
  FollowedCompetitionsPicker,
} from "./CompetitionPicker.jsx";
import SeasonFilter from "./SeasonFilter.jsx";
import SettingsPicker from "./SettingsPicker.jsx";
import SelectPill from "./SelectPill.jsx";
import { PLAYER_RANKINGS } from "../services/player-leaderboard.js";
import {
  competitionLabel,
  orderedCompetitions,
} from "../services/competition-selector.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeCompetitionCountry } from "../i18n/countries.js";
import { localizeMetricLabel, localizePositionBucket } from "../i18n/domain.js";
export const navigation = pages
  .filter((page) => page.navigation !== false)
  .map((page) => [page.path, page.title]);
/**
 * The list filter keeps its own text so fast typing is never overwritten by
 * a URL update still in flight. The URL follows after a short pause; outside
 * changes (chip removal, reset, navigation) still replace the text.
 */
export function QueryField({ label, placeholder, bare = false }) {
  const f = useFootballFilters(),
    external = f.filters.query;
  const [value, setValue] = useState(external),
    committed = useRef(external),
    timer = useRef(null);
  useEffect(() => {
    if (external === committed.current) return;
    committed.current = external;
    window.clearTimeout(timer.current);
    setValue(external);
  }, [external]);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const commit = (text) => {
    window.clearTimeout(timer.current);
    if (text === committed.current) return;
    committed.current = text;
    f.setFilters((v) => ({ ...v, query: text }));
  };
  const Wrap = bare ? React.Fragment : "div";
  return (
    <Wrap {...(bare ? {} : { className: "home-settings-search" })}>
      <Icon name="search" />
      <input
        id="player-search"
        type="search"
        aria-label={label}
        placeholder={placeholder}
        autoComplete="off"
        spellCheck="false"
        value={value}
        onChange={(e) => {
          const text = e.target.value;
          setValue(text);
          window.clearTimeout(timer.current);
          // Clearing applies at once; typing waits for a short pause.
          if (!text) commit(text);
          else timer.current = window.setTimeout(() => commit(text), 180);
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") commit(value);
        }}
        onBlur={() => commit(value)}
      />
    </Wrap>
  );
}
/**
 * `part` (§ 87, the players' directory only): "bar" is the one bar on the title's line (season, competitions, playing
 * time, advanced filters), "body" what opens under the title (the advanced filters' panel, the chips of what is
 * applied); the two share `advanced` ([open, setOpen]) and `panelId`. Other pages keep the whole panel ("all").
 */
export function Filters({
  kind = "performances",
  part = "all",
  advanced,
  panelId: sharedPanelId,
}) {
  const f = useFootball(),
    { lang, t, formatDate } = useI18n(),
    fixtures = kind === "fixtures",
    home = kind === "home",
    // Playing time and advanced filters only make sense on the players page.
    players = kind === "players",
    advancedCount = players ? countAdvanced(f.filters.advanced) : 0,
    ownAdvanced = useState(advancedCount > 0),
    [advancedOpen, setAdvancedOpen] = advanced || ownAdvanced,
    ownPanelId = useId(),
    panelId = sharedPanelId || ownPanelId;
  const reset = () => {
    f.setFilters({ query: "", league: "all", minutes: 1, match: "all" });
    if (home) {
      f.changeFocus("all");
      f.savePreferences({ favoriteLeagueIds: [], onboardingComplete: true });
    }
  };
  const minutes = [
    [1, t("filters.playedAtLeast1")],
    [30, t("filters.avgMin30")],
    [60, t("filters.avgMin60")],
    [90, t("filters.avgMin90")],
    [0, t("filters.includeBench")],
  ];
  const activeRanking = PLAYER_RANKINGS[f.filters.ranking];
  const activeRankingLabel = activeRanking
    ? (() => {
        const key = `players.ranking.${f.filters.ranking}`;
        const tr = t(key);
        return tr === key ? activeRanking.label : tr;
      })()
    : "";
  const active =
    (!home && f.filters.query) ||
    f.filters.league !== "all" ||
    (home &&
      (f.preferences.favoriteLeagueIds.length > 0 || f.focus === "europe")) ||
    (players &&
      (f.filters.minutes !== 1 ||
        advancedCount > 0 ||
        activeRanking ||
        f.filters.leagues?.length)) ||
    (!fixtures && f.filters.match !== "all");
  const competitions = useMemo(
    () => orderedCompetitions(f.allCompetitions || f.competitions),
    [f.allCompetitions, f.competitions],
  );
  const selected = competitions.find((c) => c.id === f.filters.league);
  const formatChipLabel = (chip) => {
    if (lang === "fr") return chip.label;
    if (chip.key === "pos") {
      return chip.label
        .split(", ")
        .map((p) => localizePositionBucket(p, t))
        .join(", ");
    }
    if (chip.key === "role")
      return t(`filters.role.${f.filters.advanced.role}`);
    if (chip.key === "venue")
      return t(`filters.venue.${f.filters.advanced.venue}`);
    if (chip.key === "result")
      return t(`filters.result.${f.filters.advanced.result}`);
    if (chip.key === "smin")
      return `${t("players.colVegaScore")} ≥ ${f.filters.advanced.minScore}`;
    if (chip.key === "gmin")
      return `${t("common.matchGrade")} ≥ ${f.filters.advanced.grade}`;
    if (chip.key === "dates") {
      const from = f.filters.advanced.from
        ? formatDate(f.filters.advanced.from)
        : "";
      const to = f.filters.advanced.to ? formatDate(f.filters.advanced.to) : "";
      if (from && to) return t("filters.chipFromTo", { from, to });
      return from
        ? t("filters.chipFrom", { from })
        : t("filters.chipTo", { to });
    }
    if (chip.key.startsWith("stat-")) {
      const idx = Number(chip.key.slice(5));
      const cond = f.filters.advanced.conditions[idx];
      if (cond) {
        const metricText =
          cond.key === "passAccuracy"
            ? t("filters.passAccuracyPct")
            : localizeMetricLabel(cond.key, t);
        return `${metricText} ≥ ${cond.min}`;
      }
    }
    return chip.label;
  };
  const competitionPicker = (bare = false) => (
    <CompetitionPicker
      bare={bare}
      controlId="league-filter"
      competitions={competitions}
      selectedIds={f.filters.leagues}
      value={
        f.filters.league === "all" && f.focus === "europe"
          ? EUROPE_SCOPE
          : f.filters.league
      }
      summary={
        f.filters.leagues?.length > 1
          ? t("filters.competitionsCount", { count: f.filters.leagues.length })
          : undefined
      }
      topEurope
      onChange={(value) => {
        const preset = value === "all" || value === EUROPE_SCOPE;
        const focus = value === EUROPE_SCOPE ? "europe" : "all";
        const league = preset ? "all" : value;
        // A scope change can remount the view before its preselection effect observes the clear.
        recordPreselectionChange(players ? "players" : "matches", league);
        if (
          preset
            ? f.focus !== focus
            : !f.competitions.some((competition) => competition.id === value)
        )
          f.changeFocus(focus);
        f.setFilters((v) => ({ ...v, league, leagues: [], match: "all" }));
      }}
    />
  );
  if (players && part === "bar")
    return (
      <div
        className="home-settings players-bar"
        role="group"
        aria-label={t("filters.playersBarAria")}
      >
        <SeasonFilter f={f} bare />
        {competitionPicker(true)}
        <SettingsPicker
          pane="minutes"
          icon="timer"
          label={t("filters.avgPlayTime")}
          text={
            minutes.find(([value]) => value === f.filters.minutes)?.[1] ||
            minutes[0][1]
          }
          controlId="minutes-filter"
          value={f.filters.minutes}
          bare
        >
          {(close) => (
            <div
              className="home-settings-seasons"
              role="group"
              aria-label={t("filters.avgPlayTime")}
            >
              {minutes.map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  className="home-settings-season"
                  aria-pressed={value === f.filters.minutes}
                  onClick={() => {
                    f.setFilters((v) => ({ ...v, minutes: value }));
                    close();
                  }}
                >
                  {label}
                </button>
              ))}
            </div>
          )}
        </SettingsPicker>
        <AdvancedToggle
          className="home-settings-segment advanced-toggle"
          open={advancedOpen}
          controls={panelId}
          onToggle={() => setAdvancedOpen((open) => !open)}
        />
      </div>
    );
  const body = players && part === "body";
  if (body && !advancedOpen && !active) return null;
  return (
    <section
      className={`filter-panel${body ? " players-filter-body" : ""}`}
      aria-label={t("filters.dataFiltersAria")}
    >
      {!body && (
        <div
          className={`filter-fields${fixtures ? " fixture-filter-fields" : ""}`}
        >
          {!home && (
            <div className="filter-field filter-search">
              <label htmlFor="player-search">{t("filters.searchLabel")}</label>
              <QueryField
                label={
                  fixtures
                    ? t("filters.filterClubCompAria")
                    : players
                      ? t("players.filterAria")
                      : t("filters.filterPlayerClubAria")
                }
                placeholder={
                  fixtures
                    ? t("calendar.searchPlaceholder")
                    : players
                      ? t("players.filterPlaceholder")
                      : t("filters.playerClubPlaceholder")
                }
              />
            </div>
          )}
          {/* One row of pills on a phone; transparent on a wide screen. */}
          <div className="filter-rail">
            {home ? <FollowedCompetitionsPicker f={f} /> : competitionPicker()}
            {!home && <SeasonFilter f={f} />}
            {players && (
              <div className="filter-field">
                <label htmlFor="minutes-filter">
                  {t("filters.avgPlayTime")}
                </label>
                <SelectPill
                  controlId="minutes-filter"
                  icon="timer"
                  label={t("filters.avgPlayTime")}
                  value={f.filters.minutes}
                  options={minutes.map(([value, label]) => ({ value, label }))}
                  onChange={(val) =>
                    f.setFilters((v) => ({
                      ...v,
                      minutes: Number(val),
                    }))
                  }
                />
              </div>
            )}
            {players && (
              <AdvancedToggle
                open={advancedOpen}
                controls={panelId}
                onToggle={() => setAdvancedOpen((open) => !open)}
              />
            )}
            {home && active && (
              <button className="filter-reset-button" onClick={reset}>
                <Icon name="reset" /> {t("ui.reset")}
              </button>
            )}
          </div>
        </div>
      )}
      {players && advancedOpen && <AdvancedPanel id={panelId} />}
      {active && !home && (
        <div className="filter-panel-footer">
          <div className="filter-applied">
            {players && activeRanking && (
              <button
                className="filter-chip"
                aria-label={t("filters.removeRankingAria", {
                  label: activeRankingLabel,
                })}
                onClick={() => f.setFilters((v) => ({ ...v, ranking: "all" }))}
              >
                {activeRankingLabel}
                <Icon name="close" />
              </button>
            )}
            {players && f.filters.leagues?.length > 1 && (
              <button
                className="filter-chip"
                aria-label={t("filters.removeHomeCompsAria")}
                onClick={() => f.setFilters((v) => ({ ...v, leagues: [] }))}
              >
                {t("filters.competitionsCount", {
                  count: f.filters.leagues.length,
                })}
                <Icon name="close" />
              </button>
            )}
            {selected && !home && (
              <button
                className="filter-chip"
                aria-label={t("filters.removeCompAria", {
                  name: selected.name,
                })}
                onClick={() =>
                  f.setFilters((v) => ({ ...v, league: "all", match: "all" }))
                }
              >
                <span className="scope-dot" />
                {lang === "fr"
                  ? competitionLabel(selected)
                  : `${selected.name} · ${localizeCompetitionCountry(selected, lang)}`}
                <Icon name="close" />
              </button>
            )}
            {f.filters.query && (
              <button
                className="filter-chip"
                aria-label={t("filters.removeSearchAria")}
                onClick={() => f.setFilters((v) => ({ ...v, query: "" }))}
              >
                {f.filters.query}
                <Icon name="close" />
              </button>
            )}
            {players && f.filters.minutes !== 1 && (
              <button
                className="filter-chip"
                aria-label={t("filters.removeMinutesAria")}
                onClick={() => f.setFilters((v) => ({ ...v, minutes: 1 }))}
              >
                {minutes.find(([v]) => v === f.filters.minutes)?.[1]}
                <Icon name="close" />
              </button>
            )}
            {players &&
              advancedChips(f.filters.advanced).map((chip) => {
                const label = formatChipLabel(chip);
                return (
                  <button
                    key={chip.key}
                    className="filter-chip"
                    aria-label={t("filters.removeFilterAria", { label })}
                    onClick={() =>
                      f.setFilters((v) => ({
                        ...v,
                        advanced: chip.clear(v.advanced),
                      }))
                    }
                  >
                    {label}
                    <Icon name="close" />
                  </button>
                );
              })}
            {!fixtures && f.filters.match !== "all" && (
              <button
                className="filter-chip"
                onClick={() => f.setFilters((v) => ({ ...v, match: "all" }))}
              >
                {t("filters.removeMatchFilter")}
                <Icon name="close" />
              </button>
            )}
          </div>
          <button className="filter-reset-button" onClick={reset}>
            <Icon name="reset" />
            {t("ui.reset")}
          </button>
        </div>
      )}
    </section>
  );
}
export default function Layout({
  path,
  title,
  titleIcon,
  filters = false,
  filterKind = "performances",
  hideHeading = false,
  actions,
  className = "",
  subnav,
  performanceComparison = true,
  loader,
  children,
}) {
  const f = useFootball();
  const { t } = useI18n();
  const research = useResearch();
  // The players' directory (§ 87): its filters' bar on the title's line, the advanced panel under it, one state.
  const playersBar = filters && filterKind === "players",
    advanced = useState(() => countAdvanced(f.filters.advanced) > 0),
    advancedPanelId = useId();
  const headingActions = playersBar ? (
    <>
      {actions}
      <Filters
        kind="players"
        part="bar"
        advanced={advanced}
        panelId={advancedPanelId}
      />
    </>
  ) : (
    actions
  );
  const showComparison =
    performanceComparison &&
    (f.comparing || f.comparison.length > 0) &&
    (!(
      path === "/joueurs/" &&
      research?.data.comparison.length &&
      research.comparisonKind === "players"
    ) ||
      f.comparing);
  return (
    <>
      <NavigationPrefetch />
      <Link prefetch={false} className="skip-link" href="#main">
        {t("common.skipToContent")}
      </Link>
      <div className="app-shell">
        <SiteHeader path={path} href={f.navigationHref || f.href} />
        <PageWorkspace key={path} className={className} loader={loader}>
          {!hideHeading && (
            <div className="page-heading">
              <div className="page-heading-copy">
                <h1
                  className={`page-title${titleIcon ? " page-title-with-icon" : ""}`}
                >
                  {titleIcon ? (
                    <>
                      {titleIcon}
                      <span>{title}</span>
                    </>
                  ) : (
                    title
                  )}
                </h1>
                {f.partial && (
                  <p className="page-context">
                    <span className="page-progress" role="status">
                      {t("filters.partialLoading")}
                    </span>
                  </p>
                )}
              </div>
              {headingActions && (
                <div className="heading-actions">{headingActions}</div>
              )}
            </div>
          )}
          {/* Phones: the section's pages as segments (GH #422). */}
          <SectionSegments path={path} href={f.navigationHref || f.href} />
          {subnav}
          {filters &&
            (playersBar ? (
              <Filters
                kind="players"
                part="body"
                advanced={advanced}
                panelId={advancedPanelId}
              />
            ) : (
              <Filters kind={filterKind} />
            ))}
          {filters && filterKind === "performances" && <PlayerSearchResults />}
          {f.notice && (
            <div role="status" className="notice">
              {f.notice}
              <button onClick={() => f.setNotice("")}>{t("ui.close")}</button>
            </div>
          )}
          {children}
        </PageWorkspace>
        <SiteFooter href={f.navigationHref || f.href} path={path} />
        <TabBar href={f.navigationHref || f.href} />
      </div>
      {f.player && (
        <Suspense fallback={null}>
          <PlayerDialog />
        </Suspense>
      )}
      {showComparison && (
        <Suspense fallback={null}>
          <Comparison />
        </Suspense>
      )}
    </>
  );
}
