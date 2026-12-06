"use client";
import "../players-pills.css";
import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import Layout from "../components/Layout.jsx";
import { Card, Media, Pager, Segments } from "../components/UI.jsx";
import SeasonSelect from "../components/SeasonSelect.jsx";
import SettingsPicker from "../components/SettingsPicker.jsx";
import RankingSkeleton from "../components/RankingSkeleton.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { number } from "../services/format.js";
import {
  PLAYERS_PER_PAGE,
  PROVISIONAL_SHORT,
  RANKING_ROLES,
  ROLE_LABEL,
  useClubRanking,
  useWholeRanking,
} from "../services/power-ranking.js";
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

/** The page's state lives in its URL, so a view can be shared. */
function useUrlState(key, fallback, allowed) {
  const params = useSearchParams();
  const initial = params.get(key);
  const [value, setValue] = useState(allowed.includes(initial) ? initial : fallback);
  const set = (next) => {
    setValue(next);
    const url = new URL(window.location.href);
    if (next === fallback) url.searchParams.delete(key);
    else url.searchParams.set(key, next);
    window.history.replaceState(null, "", url.pathname + url.search);
  };
  return [value, set];
}

/** Rows standing in for a page of the ranking while it loads. */
function SkeletonRows({ count = 12, columns = 5 }) {
  return Array.from({ length: count }, (_, i) => (
    <tr key={i} aria-hidden="true">
      {Array.from({ length: columns }, (_, j) => (
        <td key={j}>
          <span className="skeleton-line" style={{ width: j === 1 ? "70%" : "45%" }} />
        </td>
      ))}
    </tr>
  ));
}

/** A score out of 100 as a pill, filled from 90 (§ 87). */
function Score({ value, digits = 1, title }) {
  return (
    <span className={`power-score${value >= 90 ? " is-high" : ""}`} title={title}>
      {number(value, digits)}
    </span>
  );
}

/** The first three of a ranking on three cards of one height (§ 87, piste B); `children(row)` is a card's body. */
function TopThree({ rows, label, children }) {
  if (!rows?.length) return null;
  return (
    <ol className="power-top3" role="list" aria-label={label}>
      {rows.slice(0, 3).map((row, index) => (
        <li key={row.playerId || row.teamId} className={`power-top3-card power-top3-${index + 1}`} data-team-id={row.playerId ? undefined : row.teamId}>
          <span className="power-top3-rank" aria-hidden="true">{index + 1}</span>
          {children(row)}
        </li>
      ))}
    </ol>
  );
}

function PlayersTab({ season, role }) {
  const f = useFootballData();
  const { t } = useI18n();
  const [page, setPage] = useState(1);
  useEffect(() => setPage(1), [role]);
  const resource = useWholeRanking(season, { page, role });
  const body = resource.value;
  const pages = body ? Math.max(1, Math.ceil(body.total / PLAYERS_PER_PAGE)) : 1;
  // The first page opens on its first three, on cards; the table goes on from the fourth.
  const top = page === 1 && !resource.loading && !resource.error && body?.rows?.length > 3 ? body.rows.slice(0, 3) : null;
  const tableRows = top ? body.rows.slice(3) : body?.rows;
  const head = (
    <thead>
      <tr>
        <th scope="col"><Term label="Rang">{t("ranking.rank")}</Term></th>
        <th scope="col"><Term label="Joueur">{t("home.colPlayer")}</Term></th>
        <th scope="col"><Term label="Poste">{t("home.colPosition")}</Term></th>
        <th scope="col"><Term label="Club">{t("ranking.club")}</Term></th>
        <th scope="col" className="power-score-head"><Term hint={t("ranking.playerScoreHint")}>{t("ranking.colScore")}</Term></th>
      </tr>
    </thead>
  );
  const rank = (r) => number(role ? r.roleRank : r.rank);
  return (
    <>
      {top && (
        <TopThree rows={top} label={t("ranking.topThreePlayersAria")}>
          {(r) => (
            <>
              <Link className="power-top3-who" href={f.href("/joueurs/", { id: r.playerId })} prefetch={false}>
                <Media name={r.name} url={r.imageUrl} className="player-avatar" />
                <span>
                  <strong>{r.name}</strong>
                  <small>
                    {r.teamImageUrl && <Media name={r.team} url={r.teamImageUrl} />}
                    {r.team || "—"} · {positionLabelFor(r, t)}
                  </small>
                  {r.provisionalReason && (
                    <em className="power-top3-provisional" title={t("ranking.provisionalRank")}>
                      {provisionalLabelFor(r.provisionalReason, t)}
                    </em>
                  )}
                </span>
              </Link>
              <Score value={r.score} />
            </>
          )}
        </TopThree>
      )}
      <Card title={t("ranking.playersTitle")}>
        <p className="card-note">
          {body
            ? t("ranking.playersRankedCount", {
                count: number(body.total),
                roleSuffix: role ? t("ranking.atThisPosition") : "",
              })
            : t("ranking.playersFallbackNote")}
        </p>
        <div className="table-scroll">
          <table className="data-table power-ranking-table">
            {head}
            <tbody>
              {resource.loading ? (
                <SkeletonRows columns={5} />
              ) : resource.error ? (
                <tr>
                  <td colSpan={5}>
                    {resource.error}{" "}
                    <button className="button button-secondary" onClick={resource.retry}>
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
                    <td className="power-rank">{rank(r)}</td>
                    <td>
                      <Link className="power-ranking-name" href={f.href("/joueurs/", { id: r.playerId })} prefetch={false}>
                        <Media name={r.name} url={r.imageUrl} className="player-avatar" />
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
                          <Media name={r.team} url={r.teamImageUrl} />
                          {r.team}
                        </Link>
                      ) : (
                        <>
                          <Media name={r.team || ""} url={r.teamImageUrl} />
                          {r.team || "—"}
                        </>
                      )}
                    </td>
                    <td>
                      <Score value={r.score} />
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
  const { t } = useI18n();
  const resource = useClubRanking(season);
  // Effect 12: the table opens at the visitor's country's first club (scrolled to it, nothing added); never
  // after the visitor scrolled, nor with an anchor in the address.
  const scrolled = useRef(false);
  useEffect(() => {
    if (scrolled.current || !f.preferencesReady || !resource.value?.length) return;
    scrolled.current = true;
    const target = powerRankingTarget(resource.value, f.preferences?.homeCountry);
    if (!target || window.location.hash || window.scrollY > 0) return;
    document.querySelector(`.power-ranking-page [data-team-id="${target}"]`)?.scrollIntoView({ block: "center" });
  }, [f.preferencesReady, f.preferences?.homeCountry, resource.value]);
  const top = resource.value?.length > 3 ? resource.value.slice(0, 3) : null;
  return (
    <>
    {top && (
      <TopThree rows={top} label={t("ranking.topThreeClubsAria")}>
        {(r) => (
          <>
            <Link className="power-top3-who" href={f.href("/clubs/", { id: r.teamId })} prefetch={false}>
              <Media name={r.name} url={r.imageUrl} />
              <span>
                <strong>{r.name}</strong>
                <small>
                  {r.country || "—"} · Elo {number(r.elo, 0)}
                </small>
              </span>
            </Link>
            {r.score == null ? "—" : <Score value={r.score} digits={0} title={t("ranking.clubScoreTitle")} />}
          </>
        )}
      </TopThree>
    )}
    <Card title={t("ranking.clubsTitle")}>
      <p className="card-note">{t("ranking.clubsNote")}</p>
      <div className="table-scroll">
        <table className="data-table power-ranking-table">
          <thead>
            <tr>
              <th scope="col"><Term label="Rang">{t("ranking.rank")}</Term></th>
              <th scope="col"><Term label="Club">{t("ranking.club")}</Term></th>
              <th scope="col"><Term label="Pays">{t("ranking.country")}</Term></th>
              <th scope="col"><Term hint={t("ranking.clubScoreHint")}>{t("ranking.colClubForce")}</Term></th>
              <th scope="col"><Term label="Elo">Elo</Term></th>
              <th scope="col"><Term label="Variation">{t("ranking.variation")}</Term></th>
              <th scope="col"><Term label="Matchs">{t("ranking.matches")}</Term></th>
            </tr>
          </thead>
          <tbody>
            {resource.loading ? (
              <SkeletonRows columns={7} />
            ) : !resource.value?.length ? (
              <tr>
                <td colSpan={7}>{resource.error || t("ranking.noSeasonRanking")}</td>
              </tr>
            ) : (
              (top ? resource.value.slice(3) : resource.value).map((r) => (
                <tr key={r.teamId} data-team-id={r.teamId}>
                  <td className="power-rank">{number(r.rank)}</td>
                  <td>
                    <Link className="power-ranking-name" href={f.href("/clubs/", { id: r.teamId })} prefetch={false}>
                      <Media name={r.name} url={r.imageUrl} className="player-avatar" />
                      <strong>{r.name}</strong>
                    </Link>
                  </td>
                  <td>{r.country || "—"}</td>
                  <td>{r.score == null ? "—" : <Score value={r.score} digits={0} title={t("ranking.clubScoreTitle")} />}</td>
                  <td>{number(r.elo, 0)}</td>
                  <td>{r.eloChange == null ? "—" : `${r.eloChange > 0 ? "+" : ""}${number(r.eloChange, 0)}`}</td>
                  <td>{number(r.matches)}</td>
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

export default function PowerRankingPage() {
  const f = useFootballData(),
    { t } = useI18n(),
    seasons = f.manifest?.seasons || [];
  const [tab, setTab] = useUrlState("tab", "players", ["players", "clubs"]);
  const [role, setRole] = useUrlState("role", "", RANKING_ROLES.map(([id]) => id));
  const roleEntry = RANKING_ROLES.find(([id]) => id === role);
  const roleLabel = roleLabelFor(role, roleEntry?.[1], t);
  const tabs = [
    ["players", t("nav.players")],
    ["clubs", t("nav.clubs")],
  ];
  // The bar on the title's line (§ 87): the season, and the position for the players.
  const bar = (seasons.length > 1 || tab === "players") && (
    <div className="home-settings power-bar">
      {seasons.length > 1 && (
        <SeasonSelect bare label={t("home.seasonLabel")} value={f.season} seasons={seasons.map((s) => s.id)} onChange={f.changeSeason} />
      )}
      {tab === "players" && (
        <SettingsPicker pane="role" icon="players" label={t("home.colPosition")} text={roleLabel} value={role} bare>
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
    <Layout path="/power-ranking/" title={t("nav.powerRanking")} className="power-ranking-page" actions={bar} loader={<RankingSkeleton kind="power" />}>
      <div className="power-tabs">
        <Segments label={t("home.rankingLabel")} value={tab} items={tabs} onChange={setTab} />
      </div>
      {tab === "players" ? <PlayersTab season={f.season} role={role} /> : <ClubsTab season={f.season} />}
    </Layout>
  );
}
