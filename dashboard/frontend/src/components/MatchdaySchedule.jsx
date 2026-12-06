"use client";
import React, { useEffect, useId, useMemo, useRef, useState } from "react";
import Icon from "./Icon.jsx";
import SelectPill from "./SelectPill.jsx";
import { Empty, Pager, Skeleton } from "./UI.jsx";
import { MatchLink } from "./MatchLink.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import useLiveScores from "../hooks/useLiveScores.js";
import { json, useResource } from "../services/resources.js";
import { isLiveWindow, isProvisionalFallbackWindow } from "../services/live-client.js";
import { liveTickState } from "../services/match-live.js";
import { liveForecast } from "../services/forecasts.js";
import {
  defaultMatchday,
  matchdayGroups,
  nearestUntried,
  withNextMatchday,
  withWeeklyMatchdays,
} from "../services/competition-matchdays.js";
import { inferRounds } from "../services/match-nav.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import {
  localizeMatchdaySummary,
  localizeRoundLabel,
} from "../i18n/details-client.js";

async function fetchRounds(client, competition, season, candidates) {
  const found = {};
  let cursor = 0;
  await Promise.all(
    Array.from({ length: Math.min(4, candidates.length) }, async () => {
      while (cursor < candidates.length) {
        const match = candidates[cursor++];
        try {
          const detail = (
            await client.request(`matches/${encodeURIComponent(match.id)}`)
          ).data;
          const name = detail?.round_name;
          if (
            detail?.id === match.id &&
            detail?.league?.id === competition &&
            String(detail?.season) === String(season) &&
            (typeof name === "string" || typeof name === "number") &&
            String(name).trim()
          ) {
            found[match.id] = {
              name: String(name).trim(),
              playoff: detail.has_playoff === true,
            };
          }
        } catch {
          // A missing detail leaves the match accessible in the unlabelled list.
        }
      }
    }),
  );
  return found;
}

export default function MatchdaySchedule({
  competition,
  season,
  matches,
  initialStatus = "finished",
  initialRounds = null,
}) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const [now, setNow] = useState(() => Date.now());
  const [selection, setSelection] = useState(null);
  const [page, setPage] = useState(1);
  const [extra, setExtra] = useState({});
  const [triedExtra, setTriedExtra] = useState([]);
  const [loadingMore, setLoadingMore] = useState(false);
  const automaticStarted = useRef(false);
  const resource = useResource(
    `matchdays:${competition.id}:${season}:${f.manifest?.publicationVersion || f.manifest?.scouting?.sourceDigest || ""}`,
    async ({ signal }) => {
      const url = `/api/matchdays?competition=${encodeURIComponent(competition.id)}&season=${encodeURIComponent(season)}`;
      const archived =
        (
          await json(url, { signal }).catch((error) => {
            if (error.name === "AbortError") throw error;
            return { matches: {} };
          })
        ).matches || {};
      return { rounds: archived };
    },
    Boolean(competition.id && season),
  );
  useEffect(() => {
    if (
      f.manifest?.storage === "aws-relational" ||
      !resource.value ||
      !f.client.configured ||
      automaticStarted.current
    )
      return;
    // Published round metadata already describes the collected fixtures.
    // Missing labels must not trigger 24 match-detail requests on each visit.
    automaticStarted.current = true;
    const archived = resource.value.rounds;
    let missing = nearestUntried(
      matches,
      new Set(Object.keys(archived)),
      Date.now(),
      Object.keys(archived).length ? 12 : 24,
    );
    if (Object.keys(archived).length) {
      missing = missing.filter((match) => {
        const time = Date.parse(match.time_utc || match.timeUtc || match.date);
        return (
          Number.isFinite(time) && Math.abs(time - Date.now()) <= 10 * 86400000
        );
      });
    }
    if (!missing.length) return;
    setLoadingMore(true);
    fetchRounds(f.client, competition.id, season, missing).then((found) => {
      setExtra((previous) => ({ ...previous, ...found }));
      setTriedExtra((previous) => [
        ...previous,
        ...missing.map((match) => match.id),
      ]);
      setLoadingMore(false);
    });
  }, [resource.value, f.client, competition.id, season, matches]);
  const rounds = useMemo(
    () => ({ ...(initialRounds || {}), ...(resource.value?.rounds || {}), ...extra }),
    [initialRounds, resource.value, extra],
  );
  const groups = useMemo(
    () => withWeeklyMatchdays(withNextMatchday(inferRounds(matchdayGroups(matches, rounds)))),
    [matches, rounds],
  );
  const nextHeading = useId();
  const selected =
    groups.find((group) => group.key === selection) ||
    groups.find(
      (group) => group.key === defaultMatchday(groups, initialStatus),
    );
  const position = groups.findIndex((group) => group.key === selected?.key);
  // The following matchday under the selected one; never the unnamed rest of the calendar.
  const following =
    groups[position + 1]?.key === "unknown" ? null : groups[position + 1];
  const tried = new Set([...Object.keys(rounds), ...triedExtra]);
  const remaining = nearestUntried(matches, tried);
  const pages = Math.max(1, Math.ceil((selected?.matches.length || 0) / 30));
  const current = Math.min(page, pages);
  const visibleMatches = useMemo(() => {
    const sel = (selected?.matches || []).slice((current - 1) * 30, current * 30);
    return [...sel, ...(following?.matches || [])];
  }, [selected, current, following]);
  const liveCandidateIds = useMemo(
    () =>
      visibleMatches
        .filter((m) => {
          if (m.status === "finished" || m.status === "postponed" || m.status === "canceled" || m.status === "abandoned" || m.status === "awarded") {
            return false;
          }
          const shaped = { id: m.id, status: m.status, timeUtc: m.time_utc || m.timeUtc || null };
          return m.status === "in_play" || isLiveWindow(shaped, now) || isProvisionalFallbackWindow(shaped, now);
        })
        .map((m) => m.id),
    [visibleMatches, now],
  );
  useEffect(() => {
    if (liveCandidateIds.length) {
      const id = window.setInterval(() => setNow(Date.now()), 30_000);
      return () => window.clearInterval(id);
    }
    const curNow = Math.max(now, Date.now());
    let nextWake = Infinity;
    for (const m of visibleMatches) {
      if (m.status !== "not_started") continue;
      const ko = Date.parse(m.time_utc || m.timeUtc || "");
      if (!Number.isFinite(ko)) continue;
      const openAt = ko - 30 * 60_000;
      if (openAt > curNow && openAt < nextWake) nextWake = openAt;
    }
    if (!Number.isFinite(nextWake)) return undefined;
    const delay = Math.min(3_600_000, Math.max(1_000, nextWake - curNow));
    const timer = window.setTimeout(() => setNow(Date.now()), delay);
    return () => window.clearTimeout(timer);
  }, [liveCandidateIds.length, visibleMatches, now]);
  const liveScores = useLiveScores(liveCandidateIds, liveCandidateIds.length > 0);
  const livePropsFor = (match) => {
    const ld = liveScores[match.id] || null;
    if (!ld || ld.status === "scheduled") return {};
    const shaped = { id: match.id, status: match.status, timeUtc: match.time_utc || match.timeUtc || null };
    const inWin = isLiveWindow(shaped, now);
    const isTerm = ld.status === "finished" || ld.status === "abandoned";
    if (!inWin && !isTerm && match.status !== "in_play") return {};
    const tick = liveTickState(ld, { isLive: true, kickoffText: "", t, now });
    const liveOdds =
      tick.tone && tick.tone !== "over"
        ? liveForecast(match.forecast, match.rates, ld, f.manifest?.inplayModel, { now })
        : null;
    return { liveTick: tick, liveOdds };
  };

  async function loadMore() {
    if (loadingMore || !remaining.length) return;
    setLoadingMore(true);
    const found = await fetchRounds(
      f.client,
      competition.id,
      season,
      remaining,
    );
    setExtra((previous) => ({ ...previous, ...found }));
    setTriedExtra((previous) => [
      ...previous,
      ...remaining.map((match) => match.id),
    ]);
    setLoadingMore(false);
  }
  function choose(key) {
    setSelection(key);
    setPage(1);
  }

  if (!matches.length)
    return <Empty>{td("match.noFixturesSeason")}</Empty>;
  if (!selected)
    return <Empty>{td("match.noFixturesSeason")}</Empty>;
  // The matchday names answer after the fixtures. Until they do, the calendar would read as one
  // unnamed list (« Journée non renseignée »): the view keeps its loading state instead,
  // unless rounds were already seeded from `initialRounds` or fixture `round_name`.
  const hasSeededRounds =
    Boolean(initialRounds && Object.keys(initialRounds).length) ||
    matches.some((m) => m.round_name != null && String(m.round_name).trim());
  if (competition.id && season && resource.loading && !resource.value && !hasSeededRounds)
    return (
      <section className="matchday-schedule" aria-label={td("match.matchesByRoundAria")}>
        <Skeleton
          data-page-loading=""
          label={td("match.loadingRounds")}
          kind="table"
          lines={9}
        />
      </section>
    );
  return (
    <section className="matchday-schedule" aria-label={td("match.matchesByRoundAria")}>
      {resource.loading && (
        <Skeleton label={td("match.loadingRounds")} lines={2} />
      )}
      {/* The chosen matchday on its own card, the next one on another (§ 83). */}
      <div className="matchday-current">
        <div className="matchday-toolbar">
          <div className="matchday-title">
            <h3 className="matchday-heading" aria-live="polite">
              {localizeRoundLabel(selected.label, td, locale)}
            </h3>
            <small className="matchday-summary">
              {localizeMatchdaySummary(selected, td, locale)}
            </small>
          </div>
          <nav
            className="matchday-navigation"
            aria-label={td("match.roundsNavAria")}
          >
            <button
              type="button"
              className="button button-secondary matchday-arrow"
              aria-label={td("match.prevRound")}
              disabled={position <= 0}
              onClick={() => choose(groups[position - 1].key)}
            >
              <Icon name="back" />
            </button>
            <SelectPill
              controlId="matchday-choice"
              label={td("match.chooseRound")}
              value={selected.key}
              options={groups.map((group) => ({
                value: group.key,
                label: localizeRoundLabel(group.label, td, locale),
              }))}
              onChange={choose}
            />
            <button
              type="button"
              className="button button-secondary matchday-arrow"
              aria-label={td("match.nextRound")}
              disabled={position >= groups.length - 1}
              onClick={() => choose(groups[position + 1].key)}
            >
              <Icon name="arrow" />
            </button>
          </nav>
        </div>
        {selected.matches.some((match) => match.fixtureIdentityUncertain) && (
          <p className="matchday-note">{td("match.uncertainIdentityNote")}</p>
        )}
        {selected.key === "unknown" && (
          <p className="matchday-note">
            {loadingMore
              ? td("match.searchingRounds")
              : td("match.unknownRoundNote")}
          </p>
        )}
        {selected.matches
          .slice((current - 1) * 30, current * 30)
          .map((match) => (
            <MatchLink key={match.id} match={match} showKickoff {...livePropsFor(match)} />
          ))}
        <Pager
          page={current}
          total={pages}
          onChange={setPage}
          label={td("match.roundPaginationAria")}
        />
      </div>
      {following && (
        <section className="matchday-next" aria-labelledby={nextHeading}>
          <div className="matchday-next-title">
            <h3 id={nextHeading} className="matchday-next-heading">
              {localizeRoundLabel(following.label, td, locale)}
            </h3>
            <small className="matchday-summary">
              {localizeMatchdaySummary(following, td, locale)}
            </small>
          </div>
          {following.matches.map((match) => (
            <MatchLink key={match.id} match={match} showKickoff {...livePropsFor(match)} />
          ))}
        </section>
      )}
      {selected.key === "unknown" &&
        remaining.length > 0 &&
        f.client.configured && (
          <button
            className="button button-secondary matchday-more"
            onClick={loadMore}
            disabled={loadingMore}
          >
            {loadingMore
              ? td("match.searchingMoreRounds")
              : td("match.searchMoreRounds")}
          </button>
        )}
    </section>
  );
}
