"use client";
import React, { createContext, useContext, useEffect, useMemo, useState } from "react";
import { useFootball } from "../hooks/FootballContext.jsx";
import { PhoneFoldToggle, usePhoneFold } from "./PhoneFold.jsx";
import useActorRead from "../hooks/useActorRead.js";
import { useResource } from "../services/resources.js";
import { actorReadParams, currentPlayerSeason } from "../services/actor-reads.js";
import {
  compactGeneration,
  supportsCompactRead,
} from "../services/compact-reads.js";
import { playerPlayingTime } from "../services/player-playing-time.js";
import { loadPlayerHalfMinutes } from "../services/player-half-minutes.js";
import {
  loadPlayerHistory,
  playerHistoryKey,
} from "../services/scouting-history.js";
import { playerTeamSeasons } from "../services/player-team-seasons.js";
import Link from "next/link";
import { Media, Skeleton } from "./UI.jsx";
import NationalFlag from "./NationalFlag.jsx";
import { playerFacts } from "../services/player-bio.js";
import {
  loadPlayerMarketValues,
  MARKET_VALUES_UNSERVED,
  playerMarketValuesKey,
  servesMarketValues,
} from "../services/player-market-values.js";
import {
  nationalFlagCode,
  nationalTeamName,
} from "../services/national-flags.js";
import { PositionsPitch } from "./PlayerScoutCharts.jsx";
import { availability, injuryRows, usePlayerInjuries } from "../services/player-availability.js";
import { Term } from "./Hint.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatOrdinal, pluralKey } from "../i18n/engine.js";
import { localizeCountry } from "../i18n/countries.js";
import { localizePositionBucket } from "../i18n/domain.js";
import {
  formatLocalizedNumber,
  localizeBioFact,
  localizeMarketValuation,
  localizePeerGroup,
  localizePositionCode,
} from "../i18n/details-client.js";
import s from "./PlayerScout.module.css";

// Formation lines placed on a horizontal pitch, attack to the right.
const LINE_SPOTS = {
  Gardien: ["GAR", 6],
  Défenseur: ["DÉF", 24],
  Milieu: ["MIL", 46],
  "Milieu offensif": ["MO", 64],
  Attaquant: ["ATT", 84],
};

/** Positions held in the current scope, from the published appearances. */
function heldPositions(profile, td, t) {
  return [...(profile?.positions || new Map())]
    .filter(([label, item]) => LINE_SPOTS[label] && item.minutes > 0)
    .map(([label, item]) => ({
      code: localizePositionCode(LINE_SPOTS[label][0], td),
      label: localizePositionBucket(label, t),
      x: LINE_SPOTS[label][1],
      y: 50,
      minutes: item.minutes,
    }));
}

/** National-team caps over every collected season. */
function selection(history, td, t, lang, locale) {
  const rows = playerTeamSeasons(history || []).filter(
    (row) => row.kind === "selection",
  );
  if (!rows.length) return null;
  const caps = rows.reduce((sum, row) => sum + row.profile.matches, 0);
  const goals = rows.reduce(
    (sum, row) => sum + (row.profile.stats?.goals?.sum || 0),
    0,
  );
  const { team, season, teamId } = rows[0];
  return {
    team,
    teamId,
    season,
    termLabel: "Sélection",
    label: "Sélection",
    displayLabel: td("player.bio.selection"),
    value: td("player.bio.caps", { count: formatLocalizedNumber(caps, 0, locale) }),
    note: `${t(pluralKey("common.goal", goals), { count: formatLocalizedNumber(goals, 0, locale) })} · ${localizeCountry(nationalTeamName(team, season), lang)}`,
  };
}

/** Club competition holding most of the player's minutes. */
function mainCompetition(profile, season) {
  const minutes = new Map();
  for (const row of profile?.rows || [])
    if (row.league && !nationalFlagCode(row.team, season))
      minutes.set(row.league, (minutes.get(row.league) || 0) + row.minutes);
  return [...minutes].sort((a, b) => b[1] - a[1])[0]?.[0] || null;
}

function Facts({ items, label }) {
  if (!items.length) return null;
  return (
    <dl className={s.facts} aria-label={label}>
      {items.map((item) => (
        <div key={item.termLabel || item.label}>
          <dt><Term label={item.termLabel || item.label}>{item.displayLabel || item.label}</Term></dt>
          <dd>{item.displayValue ?? item.value}</dd>
          {(item.displayNote ?? item.note) && <small title={item.title}>{item.displayNote ?? item.note}</small>}
        </div>
      ))}
    </dl>
  );
}

/** What the player's head and tiles show (§ 87): the facts, the nation, the main competition, the market value,
 *  the positions held and the availability, read once for both. */
export function usePlayerScoutData({ id, profile, record, season, team, playingTime }) {
  const { t, td, lang, locale } = useI18n();
  const { facts: published } = playerFacts(record);
  const f = useFootball();
  const marketServed = servesMarketValues(f.manifest);
  const marketRead = useResource(
    playerMarketValuesKey(id),
    ({ signal }) => loadPlayerMarketValues(id, { signal }),
    Boolean(id) && marketServed,
  );
  const market = marketServed ? marketRead : MARKET_VALUES_UNSERVED;
  const valuation = localizeMarketValuation(market.value?.history, record, locale, td);
  const timeTeam = playingTime?.team;
  const playerMeta = f.data?.meta;
  const generation = compactGeneration(f.manifest);
  const complete =
    playerMeta?.complete === true &&
    playerMeta.actor?.kind === "player" &&
    playerMeta.actor.id === id &&
    playerMeta.currentSeason === season &&
    playerMeta.generation === generation;
  // Wait for the current season's actor read to settle before fetching multi-season history so
  // currentPlayerSeason() hits (no duplicate current-season fetch) and history never contends with
  // the primary player profile requests on the browser API queue.
  const historyReady = Boolean(
    id &&
      f.manifest &&
      (complete ||
        !supportsCompactRead(f.manifest, "player") ||
        (!f.loading && Boolean(f.data || f.error))),
  );
  // The season the page has just read is not read again (GH129): the history takes it, as PlayerSeasonStats does.
  const history = useResource(
    `${playerHistoryKey(f.manifest, id)}:selection`,
    ({ signal }) => loadPlayerHistory(f.manifest, id, {
      signal,
      selectionOnly: true,
      cachedSeason: (value) => currentPlayerSeason(f, id, value),
    }),
    historyReady,
  );
  const nation = useMemo(
    () => selection(history.value, td, t, lang, locale),
    [history.value, td, t, lang, locale],
  );
  const calendar = useActorRead(
    f.manifest,
    "club",
    {
      ...actorReadParams(f.manifest, "club", {
        id: timeTeam?.id,
        season,
        leagues: f.actorScope || "all",
      }),
      // Coverage and lineup confirmation are available on the full read.
      detail: undefined,
      limit: 100,
    },
    {
      enabled:
        complete &&
        supportsCompactRead(f.manifest, "club") &&
        /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(timeTeam?.id || ""),
      refreshManifest: f.refreshManifest,
    },
  );
  const timeFilters = {
    from: f.filters.advanced?.from,
    to: f.filters.advanced?.to,
    league: f.filters.league,
    leagues: f.filters.leagues,
    competition: playingTime?.competition,
    matchId: f.filters.match,
  };
  const observed = complete
    ? playerPlayingTime(
        calendar.value,
        playingTime?.rows,
        timeTeam?.id,
        timeFilters,
      )
    : null;
  const missing = observed?.missingMinutes || [];
  const canRecover =
    Boolean(f.client && missing.length) &&
    !observed.incompleteCalendar &&
    observed.covered + missing.length === observed.matches;
  const halfMinutes = useResource(
    `playing-time-halves:${generation}:${id}:${timeTeam?.id}:${missing.map((game) => game.id).join(",")}`,
    ({ signal }) =>
      loadPlayerHalfMinutes(f.client, missing, id, timeTeam.id, signal),
    canRecover,
  );
  const time =
    canRecover && halfMinutes.value?.size
      ? playerPlayingTime(
          calendar.value,
          playingTime.rows,
          timeTeam.id,
          timeFilters,
          halfMinutes.value,
        )
      : observed;
  const timeFact = {
    termLabel: "Temps de jeu",
    label: "Temps de jeu",
    displayLabel: td("player.bio.playingTime"),
    value: "—",
    note: td("player.bio.unavailable"),
  };
  if (time?.percentage != null) {
    timeFact.value = formatLocalizedNumber(time.percentage, 1, locale, { unit: "%" });
    const minutes = `${formatLocalizedNumber(time.minutes, 0, locale)} / ${formatLocalizedNumber(time.totalMinutes, 0, locale)} ${lang === "ru" ? "мин" : "min"}`;
    timeFact.note =
      timeTeam.id === team?.id
        ? td("player.bio.perMatch90", { minutes })
        : td("player.bio.teamPerMatch90", { team: timeTeam.name, minutes });
    timeFact.title = td("player.bio.finishedMatches", {
      team: timeTeam.name,
      count: formatLocalizedNumber(time.matches, 0, locale),
    });
    if (time.recovered) {
      timeFact.title += td(pluralKey("player.bio.recoveredHalves", time.recovered), {
        count: formatLocalizedNumber(time.recovered, 0, locale),
      });
    }
  } else if (time?.incompleteCalendar) {
    timeFact.note = td("player.bio.incompleteCal");
  } else if (time) {
    timeFact.note = td("player.bio.partialCoverage", {
      covered: time.covered,
      matches: time.matches,
    });
  } else if (calendar.loading) {
    timeFact.note = <Skeleton kind="inline" label={td("player.bio.loadingPlayingTime")} />;
  }
  // The contract's end is shown by its month alone: no date and club line under it.
  const facts = [
    ...published
      .filter((item) => item.label !== "Nom complet")
      .map((item) =>
        localizeBioFact(
          item.label === "Fin de contrat" ? { ...item, note: undefined } : item,
          td,
          t,
          lang,
          locale,
        ),
      ),
    timeFact,
  ];
  const injuries = usePlayerInjuries(id);
  const absent = injuries.value ? availability(injuryRows(injuries.value)) : null;
  if (nation) facts.splice(Math.min(4, facts.length), 0, nation);
  const role = profile?.role;
  const league = mainCompetition(profile, season);
  const positions = heldPositions(profile, td, t);
  return { facts, nation, role, league, positions, valuation, market, injuries, absent };
}

/** The tiles and the honours the overview shows (§ 87): provided by the profile's layout, which reads them. */
const ScoutExtras = createContext(null);
export const PlayerScoutExtras = ScoutExtras.Provider;
export function PlayerScoutExtrasTiles() {
  return useContext(ScoutExtras)?.tiles || null;
}
export function PlayerScoutExtrasHonours() {
  return useContext(ScoutExtras)?.honours || null;
}

/** The player's head (§ 87, piste B, in place of the identity column): his portrait with his club's crest, his
 *  name, position, nation, club and league in pills, the facts in tiles, the actions. */
export default function PlayerScoutRail({
  data,
  identity,
  fallbackUrl,
  showIdentity = true,
  team,
  actions,
}) {
  const f = useFootball();
  const { t, td, lang } = useI18n();
  // On a phone the head opens on the identity and the actions; the facts fold.
  const more = usePhoneFold();
  const { facts = [], nation, role, league } = data || {};
  const nationLabel = nation
    ? localizeCountry(nationalTeamName(nation.team, nation.season), lang)
    : null;
  return (
    <header className={`card player-head ${s.head}`} aria-label={td("player.rail.identityAria")} {...more.fold}>
      {showIdentity && (
        <div className={s.identity}>
          <div className={s.portrait}>
            <Media
              name={identity.name}
              url={identity.imageUrl}
              fallbackUrl={fallbackUrl}
              className="player-avatar season-player-portrait"
              priority
            />
            {team?.imageUrl && (
              <span className={s.portraitCrest} title={team.name}>
                <Media name={team.name} url={team.imageUrl} />
              </span>
            )}
          </div>
          <div className={s.who}>
            <h1 className="player-profile-name">{identity.name}</h1>
            {(role?.label || role?.peers) && (
              <p className={s.role}>
                {role?.label && localizePositionBucket(role.label, t)}
                {role?.peers && (
                  <span className={s.peers}>
                    {td("player.rail.comparedTo", { peers: localizePeerGroup(role, td) })}
                  </span>
                )}
              </p>
            )}
            <div className={s.chips}>
              {nation &&
                (nation.teamId ? (
                  <Link prefetch={false} className={`${s.chip} ${s.chipLink}`} href={f.href("/nations/", { id: nation.teamId })}>
                    <NationalFlag name={nation.team} season={nation.season} />
                    {nationLabel}
                  </Link>
                ) : (
                  <span className={s.chip}>
                    <NationalFlag name={nation.team} season={nation.season} />
                    {nationLabel}
                  </span>
                ))}
              {team && (
                <Link prefetch={false} className={`${s.chip} ${s.chipLink}`} href={f.href("/clubs/", { id: team.id })}>
                  {team.imageUrl && <Media name={team.name} url={team.imageUrl} />}
                  {team.name}
                </Link>
              )}
              {league && <span className={s.chip}>{league}</span>}
            </div>
          </div>
          {actions && <div className={s.headActions}>{actions}</div>}
        </div>
      )}
      <div className={`${s.headFold} phone-fold-row`}>
        <PhoneFoldToggle {...more.toggle} label={td("player.rail.sheetLabel")} />
      </div>
      <div className="phone-fold-part">
        <Facts items={facts} label={td("player.rail.sheetLabel")} />
      </div>
    </header>
  );
}

/** Four tiles of one height under the season's key figures (§ 87): the market value, the Vega index, the positions
 *  held and the availability. */
export function PlayerScoutTiles({ data, vega, season, profile, onTab }) {
  const { td, lang, locale } = useI18n();
  const { valuation, market, positions = [], injuries, absent } = data || {};
  return (
    <div className={`player-tiles ${s.scoutTiles}`}>
      <section className={s.scoutTile}>
        <p className={s.railTitle}>
          <i className={s.railName}><Term label="Valeur marchande">{td("player.tile.marketValue")}</Term></i>
        </p>
        <div className={s.scoutTileBody}>
          <div className={s.value}>{valuation?.amount ?? "—"}</div>
          {valuation ? (
            valuation.updated && (
              <p className={s.valueMeta}>
                {td("player.tile.estimatedAsOf", { date: valuation.updated })}
              </p>
            )
          ) : (
            <p className={s.valueMeta}>
              {market?.loading ? (
                <Skeleton kind="inline" label={td("player.tile.loadingMarket")} />
              ) : market?.error ? (
                td("player.tile.dataUnavailable")
              ) : (
                td("player.tile.noEstimate")
              )}
            </p>
          )}
        </div>
      </section>
      <section className={s.scoutTile}>
        <p className={s.railTitle}>
          <i className={s.railName}><Term label="Score Vega">{td("player.tile.vegaIndex")}</Term></i>{" "}
          <span>{td("player.tile.outOf100")}</span>
        </p>
        <div className={s.scoutTileBody}>
          <div className={`${s.indexRow} ${s.indexRowPair}`}>
            <div>
              <strong>{vega?.value ?? "—"}</strong>
              <span><Term label="Niveau actuel">{td("player.tile.currentLevel")}</Term></span>
            </div>
            <div>
              <strong>{vega?.rank ? formatOrdinal(vega.rank, lang) : "—"}</strong>
              <span>
                {vega?.of
                  ? td("player.tile.ofPosition", { count: formatLocalizedNumber(vega.of, 0, locale) })
                  : td("player.tile.atPosition")}
                {vega?.women ? td("player.tile.amongWomen") : ""}
              </span>
            </div>
          </div>
          {vega?.parts && <p className={s.valueMeta}>{vega.parts}</p>}
          {vega?.provisional && <p className={s.valueMeta}>{vega.provisional}</p>}
          {vega?.signal && <p className={s.valueMeta}>{vega.signal}</p>}
        </div>
      </section>
      <section className={s.scoutTile}>
        <p className={s.railTitle}>
          <i className={s.railName}><Term label="Postes occupés">{td("player.tile.positionsHeld")}</Term></i>{" "}
          <span>{season}</span>
        </p>
        <div className={s.scoutTileBody}>
          {positions.length > 0 ? (
            <PositionsPitch positions={positions} total={profile?.minutes} />
          ) : (
            <p className={s.valueMeta}>{td("player.tile.noPosition")}</p>
          )}
        </div>
      </section>
      <section className={s.scoutTile}>
        <p className={s.railTitle}>
          <i className={s.railName}><Term label="Disponibilité">{td("player.tile.availability")}</Term></i>{" "}
          <span>{td("player.tile.last12Months")}</span>
        </p>
        <div className={s.scoutTileBody}>
          {injuries?.loading ? (
            <Skeleton label={td("player.tile.loadingAvail")} lines={1} />
          ) : (
            <div className={s.indexRow}>
              <div>
                <strong>{absent ? formatLocalizedNumber(absent.count, 0, locale) : "—"}</strong>
                <span>{td(pluralKey("player.tile.absence", absent?.count ?? 0))}</span>
              </div>
              <div>
                <strong>
                  {absent
                    ? td("player.tile.weeksShort", { count: formatLocalizedNumber(absent.weeks, 0, locale) })
                    : "—"}
                </strong>
                <span>{td("player.tile.cumulOut")}</span>
              </div>
              <div>
                <strong>
                  {absent?.current != null
                    ? td("player.tile.daysShort", { count: formatLocalizedNumber(absent.current, 0, locale) })
                    : "—"}
                </strong>
                <span>
                  {!absent
                    ? td("player.tile.notRecordedYet")
                    : absent.current != null
                      ? td("player.tile.ongoingAbsence")
                      : td("player.tile.available")}
                </span>
              </div>
            </div>
          )}
        </div>
        {onTab && (
          <button type="button" className={s.railLink} onClick={() => onTab("evolution")}>
            {td("player.tile.injuryHistoryLink")}
          </button>
        )}
      </section>
    </div>
  );
}

/** Compact identity bar shown once the head's portrait leaves the screen. */
export function PlayerScoutStrip({
  railRef,
  identity,
  profile,
  team,
  vega = null,
  actions,
}) {
  const { t, td, locale } = useI18n();
  const [visible, setVisible] = useState(false);
  // Mounted on first use so its images never delay the initial page reveal.
  const [mounted, setMounted] = useState(false);
  useEffect(() => {
    const update = () => {
      const rail = railRef.current?.getBoundingClientRect();
      const next = Boolean(rail && rail.bottom < 0);
      setVisible(next);
      if (next) setMounted(true);
    };
    update();
    window.addEventListener("scroll", update, { passive: true });
    window.addEventListener("resize", update);
    return () => {
      window.removeEventListener("scroll", update);
      window.removeEventListener("resize", update);
    };
  }, [railRef]);
  const goals = profile?.stats?.goals?.count ? profile.stats.goals.sum : null;
  const assists = profile?.stats?.assists?.count
    ? profile.stats.assists.sum
    : null;
  const items = [
    team?.name && { termLabel: "Club", label: td("club.leagueTable.club"), value: team.name },
    profile?.matches && {
      termLabel: "Matchs",
      label: td("player.tab.games"),
      value: formatLocalizedNumber(profile.matches, 0, locale),
    },
    profile?.matches && {
      termLabel: "Minutes",
      label: t("report.minutes"),
      value: formatLocalizedNumber(profile.minutes, 0, locale),
    },
    goals != null && {
      termLabel: "Buts · PD",
      label: td("player.rail.goalsAssists"),
      value: `${formatLocalizedNumber(goals, 0, locale)} · ${formatLocalizedNumber(assists ?? 0, 0, locale)}`,
    },
    vega?.value != null && {
      termLabel: "Score Vega",
      label: td("player.tile.vegaIndex"),
      value: formatLocalizedNumber(vega.value, 0, locale),
    },
  ].filter(Boolean);
  if (!mounted) return null;
  return (
    <div
      className={s.floating}
      data-visible={visible}
      aria-hidden={!visible || undefined}
      inert={!visible || undefined}
    >
      <div className={s.floatingWho}>
        <Media
          name={identity.name}
          url={identity.imageUrl}
          className="player-avatar"
        />
        <strong>{identity.name}</strong>
        {profile?.role?.label && (
          <span className={s.pos}>{localizePositionBucket(profile.role.label, t)}</span>
        )}
      </div>
      <dl className={s.floatingFacts}>
        {items.map((item) => (
          <div key={item.termLabel}>
            <dt><Term label={item.termLabel}>{item.label}</Term></dt>
            <dd>{item.value}</dd>
          </div>
        ))}
      </dl>
      {actions && <div className={s.floatingActions}>{actions}</div>}
    </div>
  );
}
