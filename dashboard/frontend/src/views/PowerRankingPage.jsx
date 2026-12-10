"use client";
import "../players-pills.css";
import React, { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import Layout from "../components/Layout.jsx";
import { Card, Media, Pager, Segments } from "../components/UI.jsx";
import SeasonSelect from "../components/SeasonSelect.jsx";
import SettingsPicker from "../components/SettingsPicker.jsx";
import RankingSkeleton from "../components/RankingSkeleton.jsx";
import {
  NationsRankingView,
  RankingScore,
  RankingSkeletonRows,
  RankingTopThree,
  deltaClass,
  signedNumber,
} from "../components/PowerRankingUI.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { useStaticQuery } from "../hooks/useStaticRender.js";
import { number } from "../services/format.js";
import {
  PLAYERS_PER_PAGE,
  PROVISIONAL_SHORT,
  RANKING_ROLES,
  ROLE_LABEL,
  useClubRanking,
  useWholeRanking,
} from "../services/power-ranking.js";
import { useNations } from "../services/nations.js";
import { Term } from "../components/Hint.jsx";
import { powerRankingTarget } from "../services/preference-effects.js";
import { useI18n } from "../i18n/I18nProvider.jsx";

const ROLE_BY_LABEL = Object.fromEntries(
  Object.entries(ROLE_LABEL).map(([id, label]) => [label, id]),
);
function roleLabelFor(id, fallback, t) {
  if (!id) return t("ranking.allPositions");
  const key = `ranking.role.${id}`;
  const translated = t(key);
  return translated === key ? fallback : translated;
}
function positionLabelFor(entry, t) {
  const id = entry?.role || ROLE_BY_LABEL[entry?.position];
  if (!id) return entry?.position || "";
  const key = `ranking.position.${id}`;
  const translated = t(key);
  return translated === key ? entry?.position || "" : translated;
}
function provisionalLabelFor(reason, t) {
  const key = `ranking.provisional.${reason}`;
  const translated = t(key);
  return translated === key ? PROVISIONAL_SHORT[reason] : translated;
}

/**
 * URL-backed state safe under static ISR hydration (no React #418):
 * starts at deterministic fallback on SSR/hydration, syncs from search params on mount
 * and on every client-side navigation (e.g. clicking navbar hover tiles).
 */
function useUrlState(key, fallback, allowed, fallbackFromParams) {
  const params = useStaticQuery(useSearchParams());
  const raw = params.get(key);
  const derived = allowed.includes(raw)
    ? raw
    : fallbackFromParams
      ? fallbackFromParams(params)
      : fallback;
  const [value, setValue] = useState(fallback);
  useEffect(() => {
    setValue(derived);
  }, [derived]);
  const set = (next) => {
    setValue(next);
    const url = new URL(window.location.href);
    const effectiveFallback = fallbackFromParams
      ? fallbackFromParams(url.searchParams)
      : fallback;
    if (next === fallback && effectiveFallback === fallback) url.searchParams.delete(key);
    else url.searchParams.set(key, next);
    window.history.replaceState(null, "", url.pathname + url.search);
  };
  return [value, set];
}

function PlayersTab({ season, role }) {
  const f = useFootballData();
  const { t, locale } = useI18n();
  const [page, setPage] = useState(1);
  useEffect(() => setPage(1), [role]);
  const resource = useWholeRanking(season, { page, role });
  const body = resource.value;
  const pages = body ? Math.max(1, Math.ceil(body.total / PLAYERS_PER_PAGE)) : 1;
  // The first page opens on its first three, on cards; the table goes on from the fourth.
  const top =
    page === 1 && !resource.loading && !resource.error && body?.rows?.length > 3
      ? body.rows.slice(0, 3)
      : null;
  const tableRows = top ? body.rows.slice(3) : body?.rows;
  const head = (
    <thead>
      <tr>
        <th scope="col" className="is-num">
          <Term label="Rang">{t("ranking.rank")}</Term>
        </th>
        <th scope="col">
          <Term label="Joueur">{t("home.colPlayer")}</Term>
        </th>
        <th scope="col">
          <Term label="Poste">{t("home.colPosition")}</Term>
        </th>
        <th scope="col">
          <Term label="Club">{t("ranking.club")}</Term>
        </th>
        <th scope="col" className="power-score-head is-num">
          <Term hint={t("ranking.playerScoreHint")}>{t("ranking.colScore")}</Term>
        </th>
      </tr>
    </thead>
  );
  const rank = (r) => number(role ? r.roleRank : r.rank, 0, locale);
  const countLabel = body
    ? t("ranking.playersCount", {
        count: number(body.total, 0, locale),
        roleSuffix: role ? t("ranking.atThisPosition") : "",
      })
    : null;
  return (
    <>
      {top && (
        <RankingTopThree rows={top} label={t("ranking.topThreePlayersAria")}>
          {(r) => (
            <>
              <Link
                className="power-top3-who"
                href={f.href("/joueurs/", { id: r.playerId })}
                prefetch={false}
              >
                <Media
                  name={r.name}
                  url={r.imageUrl}
                  kind="player"
                  size={48}
                  className="player-avatar"
                />
                <span>
                  <strong>{r.name}</strong>
                  <small>
                    {r.teamImageUrl && (
                      <Media name={r.team} url={r.teamImageUrl} kind="club" size={16} />
                    )}
                    <span className="power-top3-sub">
                      {r.team || "—"} · {positionLabelFor(r, t)}
                    </span>
                  </small>
                  {r.provisionalReason && (
                    <em className="power-top3-provisional" title={t("ranking.provisionalRank")}>
                      {provisionalLabelFor(r.provisionalReason, t)}
                    </em>
                  )}
                </span>
              </Link>
              <RankingScore value={r.score} digits={1} highThreshold={90} />
            </>
          )}
        </RankingTopThree>
      )}
      <Card
        title={t("ranking.playersTitle")}
        action={countLabel ? <span className="power-card-count">{countLabel}</span> : null}
      >
        <div className="table-scroll">
          <table className="data-table power-ranking-table">
            {head}
            <tbody>
              {resource.loading ? (
                <RankingSkeletonRows columns={5} />
              ) : resource.error ? (
                <tr>
                  <td colSpan={5}>
                    {resource.error}{" "}
                    <button
                      type="button"
                      className="button button-secondary"
                      onClick={resource.retry}
                    >
                      {t("errors.retry")}
                    </button>
                  </td>
                </tr>
              ) : !body?.rows?.length ? (
                <tr>
                  <td colSpan={5}>{t("ranking.noSelectionRanking")}</td>
                </tr>
              ) : (
                tableRows.map((r) => (
                  <tr key={r.playerId}>
                    <td className="power-rank is-num">{rank(r)}</td>
                    <td>
                      <Link
                        className="power-ranking-name"
                        href={f.href("/joueurs/", { id: r.playerId })}
                        prefetch={false}
                      >
                        <Media
                          name={r.name}
                          url={r.imageUrl}
                          kind="player"
                          size={28}
                          className="player-avatar"
                        />
                        <span>
                          <strong>{r.name}</strong>
                          {r.provisionalReason && (
                            <small title={t("ranking.provisionalRank")}>
                              {provisionalLabelFor(r.provisionalReason, t)}
                            </small>
                          )}
                        </span>
                      </Link>
                    </td>
                    <td className="power-muted">{positionLabelFor(r, t)}</td>
                    <td className="power-club">
                      {r.teamId ? (
                        <Link href={f.href("/clubs/", { id: r.teamId })} prefetch={false}>
                          <Media name={r.team} url={r.teamImageUrl} kind="club" size={20} />
                          {r.team}
                        </Link>
                      ) : (
                        <>
                          <Media name={r.team || ""} url={r.teamImageUrl} kind="club" size={20} />
                          {r.team || "—"}
                        </>
                      )}
                    </td>
                    <td className="is-num">
                      <RankingScore value={r.score} digits={1} highThreshold={90} />
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
        <Pager page={page} total={pages} onChange={setPage} label={t("ranking.pagesAria")} />
      </Card>
    </>
  );
}

function ClubsTab({ season }) {
  const f = useFootballData();
  const { t, locale } = useI18n();
  const resource = useClubRanking(season);
  // Effect 12: the table opens at the visitor's country's first club (scrolled to it, nothing added); never
  // after the visitor scrolled, nor with an anchor in the address.
  const scrolled = useRef(false);
  useEffect(() => {
    if (scrolled.current || !f.preferencesReady || !resource.value?.length) return;
    scrolled.current = true;
    const target = powerRankingTarget(resource.value, f.preferences?.homeCountry);
    if (!target || window.location.hash || window.scrollY > 0) return;
    document
      .querySelector(`.power-ranking-page [data-team-id="${target}"]`)
      ?.scrollIntoView({ block: "center" });
  }, [f.preferencesReady, f.preferences?.homeCountry, resource.value]);
  const top = resource.value?.length > 3 ? resource.value.slice(0, 3) : null;
  const countLabel = resource.value?.length
    ? t("ranking.clubsCount", { count: number(resource.value.length, 0, locale) })
    : null;
  return (
    <>
      {top && (
        <RankingTopThree
          rows={top}
          label={t("ranking.topThreeClubsAria")}
          keyFor={(r) => r.teamId}
          teamIdFor={(r) => r.teamId}
        >
          {(r) => (
            <>
              <Link
                className="power-top3-who"
                href={f.href("/clubs/", { id: r.teamId })}
                prefetch={false}
              >
                <Media name={r.name} url={r.imageUrl} kind="club" size={48} />
                <span>
                  <strong>{r.name}</strong>
                  <small>
                    <span className="power-top3-sub">
                      <span className="power-mono">{r.country || "—"}</span> · Elo{" "}
                      {number(r.elo, 0, locale)}
                    </span>
                  </small>
                </span>
              </Link>
              <RankingScore
                value={r.score}
                digits={0}
                highThreshold={90}
                title={t("ranking.clubScoreTitle")}
              />
            </>
          )}
        </RankingTopThree>
      )}
      <Card
        title={t("ranking.clubsTitle")}
        action={countLabel ? <span className="power-card-count">{countLabel}</span> : null}
      >
        <div className="table-scroll">
          <table className="data-table power-ranking-table">
            <thead>
              <tr>
                <th scope="col" className="is-num">
                  <Term label="Rang">{t("ranking.rank")}</Term>
                </th>
                <th scope="col">
                  <Term label="Club">{t("ranking.club")}</Term>
                </th>
                <th scope="col">
                  <Term label="Pays">{t("ranking.country")}</Term>
                </th>
                <th scope="col" className="is-num">
                  <Term hint={t("ranking.clubScoreHint")}>{t("ranking.colClubForce")}</Term>
                </th>
                <th scope="col" className="is-num">
                  <Term label="Elo">Elo</Term>
                </th>
                <th scope="col" className="is-num">
                  <Term label="Variation">{t("ranking.variation")}</Term>
                </th>
                <th scope="col" className="is-num">
                  <Term label="Matchs">{t("ranking.matches")}</Term>
                </th>
              </tr>
            </thead>
            <tbody>
              {resource.loading ? (
                <RankingSkeletonRows columns={7} />
              ) : !resource.value?.length ? (
                <tr>
                  <td colSpan={7}>{resource.error || t("ranking.noSeasonRanking")}</td>
                </tr>
              ) : (
                (top ? resource.value.slice(3) : resource.value).map((r) => (
                  <tr key={r.teamId} data-team-id={r.teamId}>
                    <td className="power-rank is-num">{number(r.rank, 0, locale)}</td>
                    <td>
                      <Link
                        className="power-ranking-name"
                        href={f.href("/clubs/", { id: r.teamId })}
                        prefetch={false}
                      >
                        <Media name={r.name} url={r.imageUrl} kind="club" size={24} />
                        <strong>{r.name}</strong>
                      </Link>
                    </td>
                    <td>
                      <span className="power-mono">{r.country || "—"}</span>
                    </td>
                    <td className="is-num">
                      <RankingScore
                        value={r.score}
                        digits={0}
                        highThreshold={90}
                        title={t("ranking.clubScoreTitle")}
                      />
                    </td>
                    <td className="is-num">{number(r.elo, 0, locale)}</td>
                    <td className={`is-num ${deltaClass(r.eloChange)}`}>
                      {signedNumber(r.eloChange, 0, locale)}
                    </td>
                    <td className="is-num power-muted">{number(r.matches, 0, locale)}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}

function NationsTab({ season }) {
  const { t, locale } = useI18n();
  const nations = useNations(season);
  const data = nations.value;
  const rankedRows = useMemo(
    () => (data?.nations || []).filter((n) => Boolean(n.ranking)),
    [data],
  );
  const countLabel = rankedRows.length
    ? t("ranking.nationsCount", { count: number(rankedRows.length, 0, locale) })
    : null;
  return (
    <NationsRankingView
      rows={rankedRows}
      ranked
      showTop3
      loading={nations.loading && !data}
      error={nations.error}
      onRetry={nations.retry}
      emptyMessage={t("ranking.noSeasonRanking")}
      title={t("ranking.nationsTitle")}
      countLabel={countLabel}
    />
  );
}

const DEFAULT_TAB_FROM_PARAMS = (params) => (params.get("role") ? "players" : "clubs");

export default function PowerRankingPage() {
  const f = useFootballData(),
    { t } = useI18n(),
    seasons = f.manifest?.seasons || [];
  const [tab, setTab] = useUrlState(
    "tab",
    "clubs",
    ["clubs", "players", "nations"],
    DEFAULT_TAB_FROM_PARAMS,
  );
  const [role, setRole] = useUrlState("role", "", RANKING_ROLES.map(([id]) => id));
  const roleEntry = RANKING_ROLES.find(([id]) => id === role);
  const roleLabel = roleLabelFor(role, roleEntry?.[1], t);
  const tabs = [
    ["clubs", t("nav.clubs")],
    ["players", t("nav.players")],
    ["nations", t("nav.nations")],
  ];
  // The bar on the title's line (§ 87): the season, and the position for the players.
  const bar = (seasons.length > 1 || tab === "players") && (
    <div className="home-settings power-bar">
      {seasons.length > 1 && (
        <SeasonSelect
          bare
          label={t("home.seasonLabel")}
          value={f.season}
          seasons={seasons.map((s) => s.id)}
          onChange={f.changeSeason}
        />
      )}
      {tab === "players" && (
        <SettingsPicker
          pane="role"
          icon="players"
          label={t("home.colPosition")}
          text={roleLabel}
          value={role}
          bare
        >
          {(close) => (
            <div className="home-settings-seasons" role="group" aria-label={t("home.colPosition")}>
              {RANKING_ROLES.map(([id, label]) => (
                <button
                  key={id || "all"}
                  type="button"
                  className="home-settings-season"
                  aria-pressed={id === role}
                  onClick={() => {
                    setRole(id);
                    close();
                  }}
                >
                  {roleLabelFor(id, label, t)}
                </button>
              ))}
            </div>
          )}
        </SettingsPicker>
      )}
    </div>
  );
  return (
    <Layout
      path="/power-ranking/"
      title={t("nav.powerRanking")}
      className="power-ranking-page"
      actions={bar}
      loader={<RankingSkeleton kind="power" />}
    >
      <div className="power-tabs" data-secondary-nav="wrap">
        <Segments label={t("home.rankingLabel")} value={tab} items={tabs} onChange={setTab} />
      </div>
      {tab === "players" ? (
        <PlayersTab season={f.season} role={role} />
      ) : tab === "nations" ? (
        <NationsTab season={f.season} />
      ) : (
        <ClubsTab season={f.season} />
      )}
    </Layout>
  );
}
