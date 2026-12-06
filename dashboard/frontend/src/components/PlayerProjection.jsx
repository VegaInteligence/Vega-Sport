"use client";

import { CompetitionPicker } from "./CompetitionPicker.jsx";
/* Projection tab: every club of a Top 7 championship sorted by how the
 * player compares with its regulars at his position, and his place in the
 * chosen club. Clubs and players come from the published compact reads. */
import React, { useMemo, useState } from "react";
import Link from "next/link";
import { useFootballData } from "../hooks/FootballContext.jsx";
import useCompactRead from "../hooks/useCompactRead.js";
import { compactGeneration } from "../services/compact-reads.js";
import { isExplicitPublication } from "../services/publication-change.js";
import { buildCohorts } from "../services/scouting.js";
import { MIN_SEASON_MINUTES } from "../services/season-player.js";
import {
  clubLeagueId,
  homeLeagueId,
  LEVEL_MARGIN,
  levelCompatibility,
  projectionLeagues,
  SHORT_SAMPLE_MINUTES,
} from "../services/player-projection.js";
import { Picture } from "./ClubScoutUI.jsx";
import scout from "./PlayerScout.module.css";
import s from "./PlayerProjection.module.css";
import { Term } from "./Hint.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatOrdinal, pluralKey } from "../i18n/engine.js";
import {
  formatLocalizedNumber,
  localizePeerGroup,
  localizeRoleProfile,
} from "../i18n/details-client.js";

const signed = (value, locale) =>
  value == null
    ? "—"
    : `${value > 0 ? "+" : value < 0 ? "−" : ""}${formatLocalizedNumber(Math.abs(value), 0, locale)}`;

function Crests({ clubs, selected, onSelect, describe, dashed }) {
  return (
    <div className={s.crests}>
      {clubs.map((club) => (
        <button
          key={club.id}
          type="button"
          className={s.crest}
          data-short={(dashed && club.short) || undefined}
          aria-pressed={selected === club.id}
          title={describe(club)}
          aria-label={describe(club)}
          onClick={() => onSelect(club.id)}
        >
          <Picture name={club.name} url={club.imageUrl} className={s.logo} />
        </button>
      ))}
    </div>
  );
}

function ClubDepth({ club, result, profile }) {
  const f = useFootballData();
  const { t, td, lang, locale } = useI18n();
  const value = result.own.value;
  const rows = [
    ...club.squad.map((row) => ({ ...row, value: row.index.value })),
    {
      id: profile.id,
      name: td("player.proj.projectedTag", { name: profile.name }),
      value,
      self: true,
    },
  ].sort((a, b) => b.value - a.value);
  const peers = localizePeerGroup(profile.role, td);
  const verdictText = td(`player.proj.verdict.${club.tier}`);
  return (
    <section className={scout.card}>
      <div className={scout.cardHead}>
        <div className={s.depthHead}>
          <Picture name={club.name} url={club.imageUrl} className={s.logo} />
          <div>
            <h3>
              {peers[0].toUpperCase() + peers.slice(1)} · {club.name}
            </h3>
            <p>
              {club.level == null
                ? td("player.proj.noStarter")
                : td("player.proj.depthLead", {
                    level: formatLocalizedNumber(club.level, 0, locale),
                    name: profile.name,
                    verdict: verdictText,
                    gap: signed(club.gap, locale),
                    rank: formatOrdinal(club.place, lang),
                    depth: club.depth,
                  })}
            </p>
          </div>
        </div>
      </div>
      <div className="table-scroll">
        <table className={`data-table ${s.depth}`}>
          <caption className="sr-only">
            {td("player.proj.depthCaption", { club: club.name })}
          </caption>
          <thead>
            <tr>
              <th><Term label="Joueur">{t("home.colPlayer")}</Term></th>
              <th className={s.num}><Term label="Minutes">{t("report.minutes")}</Term></th>
              <th className={s.num}><Term label="Profil par rôle">{td("player.overview.vegaByRole")}</Term></th>
              <th className={s.num}><Term label="Écart">{td("player.form.colDelta")}</Term></th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.id} data-self={row.self || undefined}>
                <th scope="row">
                  {row.self ? (
                    <strong>{row.name}</strong>
                  ) : (
                    <Link prefetch={false}
                      href={f.href("/joueurs/", {
                        id: row.id,
                        q: "",
                        playerView: "projection",
                      })}
                    >
                      {row.name}
                    </Link>
                  )}
                  {club.regulars.has(row.id) && (
                    <span className={s.regular}>{td("player.phys.starter")}</span>
                  )}
                  {row.index && (
                    <small className={s.role}>
                      {localizeRoleProfile(row.index.id || row.index.label, td, row.index.label)}
                    </small>
                  )}
                </th>
                <td className={s.num}>
                  {row.self ? "—" : formatLocalizedNumber(row.minutes, 0, locale)}
                </td>
                <td className={s.num}>{formatLocalizedNumber(row.value, 0, locale)}</td>
                <td className={s.num}>
                  {row.self ? "—" : signed(value - row.value, locale)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export default function PlayerProjection({ profile, profiles, team, ready }) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const leagues = useMemo(
    () => projectionLeagues(f.manifest, f.season),
    [f.manifest, f.season],
  );
  const leagueIds = useMemo(
    () => new Set(leagues.map((league) => league.id)),
    [leagues],
  );
  const generation = compactGeneration(f.manifest);
  const versionedClubs =
    !isExplicitPublication(generation) &&
    f.manifest.capabilities?.versionedReads?.clubs === true;
  const clubsRead = useCompactRead(
    "clubs",
    {
      season: f.season,
      leagues: [...leagueIds].sort().join(","),
      generation,
      ...(versionedClubs ? { versioned: 1 } : {}),
      page: 1,
      limit: 100,
    },
    {
      enabled: leagueIds.size > 0,
      allPages: true,
      refreshManifest: f.refreshManifest,
    },
  );
  const clubs = clubsRead.value?.data.clubs;
  const cohorts = useMemo(
    () => buildCohorts(profiles, MIN_SEASON_MINUTES),
    [profiles],
  );
  const home = useMemo(
    () => (clubs ? homeLeagueId(clubs, profile, team?.id, leagues) : null),
    [clubs, profile, team?.id, leagues],
  );
  const [picked, setPicked] = useState(null);
  const leagueId = picked || home || leagues[0]?.id;
  const league = leagues.find((item) => item.id === leagueId);
  const result = useMemo(
    () =>
      clubs && ready && leagueId
        ? levelCompatibility({
            profile,
            cohorts,
            clubs: clubs.filter(
              (club) => clubLeagueId(club, leagueIds) === leagueId,
            ),
            teamId: team?.id,
          })
        : null,
    [clubs, ready, leagueId, leagueIds, profile, cohorts, team?.id],
  );
  const [selectedId, setSelectedId] = useState(null);
  const selected =
    result?.clubs.find((club) => club.id === selectedId) ||
    result?.tiers.find((tier) => tier.id === "level")?.clubs[0] ||
    result?.clubs[0];

  if (!leagues.length)
    return (
      <p className="notice" role="status">
        {td("player.proj.noTop7")}
      </p>
    );
  if (clubsRead.error)
    return (
      <p className="notice notice-warning" role="alert">
        {td("player.proj.clubsUnavail")} {clubsRead.error}{" "}
        <button onClick={clubsRead.retry}>{t("errors.retry")}</button>
      </p>
    );
  if (!clubs || !ready)
    return (
      <p className="loading-state" data-page-loading="" role="status">
        {td("player.proj.loading")}
      </p>
    );
  if (!result?.own)
    return (
      <p className="notice" role="status">
        {td("player.proj.noOwn", {
          name: profile.name,
          min: formatLocalizedNumber(MIN_SEASON_MINUTES, 0, locale),
        })}
      </p>
    );

  const peers = localizePeerGroup(profile.role, td);
  const describe = (club) =>
    club.level == null
      ? td("player.proj.clubDescNone", { club: club.name })
      : td("player.proj.clubDesc", {
          club: club.name,
          level: formatLocalizedNumber(club.level, 0, locale),
          gap: signed(club.gap, locale),
          short: club.short ? td("player.proj.shortTag") : "",
        });
  const shortClubs = result.clubs.filter((club) => club.short).length;
  // Early season every club is short: one sentence, no dashed outlines.
  const allShort = shortClubs > 0 && shortClubs === result.clubs.length;

  return (
    <div className={s.root}>
      <div className={`${scout.overview} ${scout.block}`}>
        <div className={scout.sectionHead}>
          <div>
            <h2>{td("player.proj.heading")}</h2>
            <p>
              {td("player.proj.lead", {
                value: formatLocalizedNumber(result.own.value, 0, locale),
                role: localizeRoleProfile(result.own.id || result.own.label, td, result.own.label),
                peers,
                scope:
                  f.focus === "europe"
                    ? td("player.proj.scopeTop7")
                    : td("player.proj.scopeCompared"),
                season: f.season,
              })}
            </p>
          </div>
        </div>
        <CompetitionPicker
          label={td("player.proj.leaguePicker")}
          value={leagueId}
          competitions={leagues.map((item) => ({
            ...item,
            name:
              item.id === home
                ? td("player.proj.currentSuffix", { name: item.name })
                : item.name,
          }))}
          allLabel={null}
          onChange={(id) => {
            setPicked(id);
            setSelectedId(null);
          }}
        />
      </div>

      <section className={`${scout.card} ${scout.block}`}>
        <div className={scout.cardHead}>
          <div>
            <h3>
              {td("player.proj.compatTitle")}{" "}
              <span className={s.count}>· {result.clubs.length}</span>
            </h3>
            <p>
              {td("player.proj.compatSub", {
                league: league?.name || "",
                margin: LEVEL_MARGIN,
                excl:
                  team?.name && home === leagueId
                    ? td("player.proj.exclTeam", { team: team.name })
                    : "",
              })}
            </p>
          </div>
        </div>
        {(result.short || shortClubs > 0) && (
          <p className={s.warning}>
            <strong>{td("player.proj.shortTitle")}</strong>{" "}
            {result.short
              ? td("player.proj.shortOwn", {
                  name: profile.name,
                  minutes: formatLocalizedNumber(profile.minutes, 0, locale),
                })
              : allShort
                ? td("player.proj.shortAll", {
                    min: formatLocalizedNumber(SHORT_SAMPLE_MINUTES, 0, locale),
                  })
                : td(pluralKey("player.proj.shortSome", shortClubs), {
                    count: formatLocalizedNumber(shortClubs, 0, locale),
                    min: formatLocalizedNumber(SHORT_SAMPLE_MINUTES, 0, locale),
                  })}
          </p>
        )}
        {result.tiers.map((tier) => (
          <div className={s.tier} data-tier={tier.id} key={tier.id}>
            <span className={s.tierLabel}>
              <i aria-hidden="true" />
              {td(`player.proj.tier.${tier.id}`)} <small>({tier.clubs.length})</small>
            </span>
            {tier.clubs.length ? (
              <Crests
                clubs={tier.clubs}
                selected={selected?.id}
                onSelect={setSelectedId}
                describe={describe}
                dashed={!allShort}
              />
            ) : (
              <span className={s.none}>{td("player.proj.noClub")}</span>
            )}
          </div>
        ))}
      </section>

      {selected && (
        <div className={scout.block}>
          <ClubDepth club={selected} result={result} profile={profile} />
        </div>
      )}
    </div>
  );
}
