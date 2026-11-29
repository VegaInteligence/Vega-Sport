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
import { number } from "../services/format.js";
import { playerFacts } from "../services/player-bio.js";
import {
  loadPlayerMarketValues,
  latestMarketEstimate,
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
function heldPositions(profile) {
  return [...(profile?.positions || new Map())]
    .filter(([label, item]) => LINE_SPOTS[label] && item.minutes > 0)
    .map(([label, item]) => ({
      code: LINE_SPOTS[label][0],
      label,
      x: LINE_SPOTS[label][1],
      y: 50,
      minutes: item.minutes,
    }));
}

/** National-team caps over every collected season. */
function selection(history) {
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
    label: "Sélection",
    value: `${number(caps)} sél.`,
    note: `${number(goals)} but${goals > 1 ? "s" : ""} · ${nationalTeamName(team, season)}`,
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
        <div key={item.label}>
          <dt><Term>{item.label}</Term></dt>
          <dd>{item.value}</dd>
          {item.note && <small title={item.title}>{item.note}</small>}
        </div>
      ))}
    </dl>
  );
}

/** What the player's head and tiles show (§ 87): the facts, the nation, the main competition, the market value,
 *  the positions held and the availability, read once for both. */
export function usePlayerScoutData({ id, profile, record, season, team, playingTime }) {
  const { facts: published, value: publishedValue } = playerFacts(record);
  const f = useFootball();
  const marketServed = servesMarketValues(f.manifest);
  const marketRead = useResource(
    playerMarketValuesKey(id),
    ({ signal }) => loadPlayerMarketValues(id, { signal }),
    Boolean(id) && marketServed,
  );
  const market = marketServed ? marketRead : MARKET_VALUES_UNSERVED;
  const valuation = latestMarketEstimate(market.value?.history, publishedValue);
  // The season the page has just read is not read again (GH129): the history takes it, as PlayerSeasonStats does.
  const history = useResource(
    playerHistoryKey(f.manifest, id),
    ({ signal }) => loadPlayerHistory(f.manifest, id, { signal, cachedSeason: (value) => currentPlayerSeason(f, id, value) }),
    Boolean(id && f.manifest),
  );
  const nation = useMemo(() => selection(history.value), [history.value]);
  const timeTeam = playingTime?.team;
  const playerMeta = f.data?.meta;
  const generation = compactGeneration(f.manifest);
  const complete =
    playerMeta?.complete === true &&
    playerMeta.actor?.kind === "player" &&
    playerMeta.actor.id === id &&
    playerMeta.currentSeason === season &&
    playerMeta.generation === generation;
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
  const timeFact = { label: "Temps de jeu", value: "—", note: "Indisponible" };
  if (time?.percentage != null) {
    timeFact.value = `${number(time.percentage, 1)} %`;
    const minutes = `${number(time.minutes)} / ${number(time.totalMinutes)} min`;
    timeFact.note =
      timeTeam.id === team?.id
        ? `${minutes} · 90 min/match`
        : `${timeTeam.name} · ${minutes} · 90 min/match`;
    timeFact.title = `${timeTeam.name} · ${number(time.matches)} matchs terminés`;
    if (time.recovered) {
      const games = time.recovered === 1 ? "match" : "matchs";
      timeFact.title += ` · Minutes issues des mi-temps pour ${number(time.recovered)} ${games}`;
    }
  } else if (time?.incompleteCalendar) {
    timeFact.note = "Calendrier incomplet";
  } else if (time) {
    timeFact.note = `Couverture partielle · ${time.covered}/${time.matches}`;
  } else if (calendar.loading) {
    timeFact.note = <Skeleton kind="inline" label="Chargement du temps de jeu…" />;
  }
  // The contract's end is shown by its month alone: no date and club line under it.
  const facts = [
    ...published
      .filter((item) => item.label !== "Nom complet")
      .map((item) => (item.label === "Fin de contrat" ? { ...item, note: undefined } : item)),
    timeFact,
  ];
  const injuries = usePlayerInjuries(id);
  const absent = injuries.value ? availability(injuryRows(injuries.value)) : null;
  if (nation) facts.splice(Math.min(4, facts.length), 0, nation);
  const role = profile?.role;
  const league = mainCompetition(profile, season);
  const positions = heldPositions(profile);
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
  // On a phone the head opens on the identity and the actions; the facts fold.
  const more = usePhoneFold();
  const { facts = [], nation, role, league } = data || {};
  return (
    <header className={`card player-head ${s.head}`} aria-label="Identité du joueur" {...more.fold}>
      {showIdentity && (
        <div className={s.identity}>
          <div className={s.portrait}>
            <Media
              name={identity.name}
              url={identity.imageUrl}
              fallbackUrl={fallbackUrl}
              className="player-avatar season-player-portrait"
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
                {role?.label}
                {role?.peers && <span className={s.peers}> · comparé aux {role.peers}</span>}
              </p>
            )}
            <div className={s.chips}>
              {nation &&
                (nation.teamId ? (
                  <Link className={`${s.chip} ${s.chipLink}`} href={f.href("/nations/", { id: nation.teamId })}>
                    <NationalFlag name={nation.team} season={nation.season} />
                    {nationalTeamName(nation.team, nation.season)}
                  </Link>
                ) : (
                  <span className={s.chip}>
                    <NationalFlag name={nation.team} season={nation.season} />
                    {nationalTeamName(nation.team, nation.season)}
                  </span>
                ))}
              {team && (
                <Link className={`${s.chip} ${s.chipLink}`} href={f.href("/clubs/", { id: team.id })}>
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
        <PhoneFoldToggle {...more.toggle} label="Fiche du joueur" />
      </div>
      <div className="phone-fold-part">
        <Facts items={facts} label="Fiche du joueur" />
      </div>
    </header>
  );
}

/** Four tiles of one height under the season's key figures (§ 87): the market value, the Vega index, the positions
 *  held and the availability. */
export function PlayerScoutTiles({ data, vega, season, profile, onTab }) {
  const { valuation, market, positions = [], injuries, absent } = data || {};
  return (
    <div className={`player-tiles ${s.tiles}`}>
      <section className={s.tile}>
        <p className={s.railTitle}>
          <i className={s.railName}><Term>Valeur marchande</Term></i>
        </p>
        <div className={s.value}>{valuation?.amount ?? "—"}</div>
        {valuation ? (
          valuation.updated && <p className={s.valueMeta}>Estimation au {valuation.updated}</p>
        ) : (
          <p className={s.valueMeta}>
            {market?.loading ? (
              <Skeleton kind="inline" label="Chargement de la valeur marchande…" />
            ) : market?.error ? (
              "Données indisponibles"
            ) : (
              "Aucune estimation disponible"
            )}
          </p>
        )}
      </section>
      <section className={s.tile}>
        <p className={s.railTitle}>
          <i className={s.railName}><Term>Indice Vega</Term></i> <span>sur 100</span>
        </p>
        <div className={s.indexRow}>
          <div>
            <strong>{vega?.value ?? "—"}</strong>
            <span><Term>Niveau actuel</Term></span>
          </div>
          <div>
            <strong>{vega?.rank ? (vega.rank === 1 ? "1er" : `${vega.rank}e`) : "—"}</strong>
            <span>
              {vega?.of ? `sur ${number(vega.of)} au poste` : "au poste"}
              {vega?.women ? ", parmi les joueuses" : ""}
            </span>
          </div>
        </div>
        {vega?.parts && <p className={s.valueMeta}>{vega.parts}</p>}
        {vega?.provisional && <p className={s.valueMeta}>{vega.provisional}</p>}
        {vega?.signal && <p className={s.valueMeta}>{vega.signal}</p>}
      </section>
      <section className={s.tile}>
        <p className={s.railTitle}>
          <i className={s.railName}><Term>Postes occupés</Term></i> <span>{season}</span>
        </p>
        {positions.length > 0 ? (
          <PositionsPitch positions={positions} total={profile?.minutes} />
        ) : (
          <p className={s.valueMeta}>Aucun poste relevé</p>
        )}
      </section>
      <section className={s.tile}>
        <p className={s.railTitle}>
          <i className={s.railName}><Term>Disponibilité</Term></i> <span>12 derniers mois</span>
        </p>
        {injuries?.loading ? (
          <Skeleton label="Chargement de la disponibilité…" lines={1} />
        ) : (
          <div className={s.indexRow}>
            <div>
              <strong>{absent ? number(absent.count) : "—"}</strong>
              <span>{absent?.count === 1 ? "absence" : "absences"}</span>
            </div>
            <div>
              <strong>{absent ? `${number(absent.weeks)} sem.` : "—"}</strong>
              <span>d’arrêt cumulé</span>
            </div>
            <div>
              <strong>{absent?.current != null ? `${number(absent.current)} j` : "—"}</strong>
              <span>{!absent ? "pas encore relevée" : absent.current != null ? "absence en cours" : "disponible"}</span>
            </div>
          </div>
        )}
        {onTab && (
          <button type="button" className={s.railLink} onClick={() => onTab("evolution")}>
            Historique des blessures →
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
  actions,
}) {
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
    team?.name && { label: "Club", value: team.name },
    profile?.matches && { label: "Matchs", value: number(profile.matches) },
    profile?.matches && { label: "Minutes", value: number(profile.minutes) },
    goals != null && {
      label: "Buts · PD",
      value: `${number(goals)} · ${number(assists ?? 0)}`,
    },
    profile?.grade != null && {
      label: "Note Vega",
      value: number(profile.grade, 0),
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
          <span className={s.pos}>{profile.role.label}</span>
        )}
      </div>
      <dl className={s.floatingFacts}>
        {items.map((item) => (
          <div key={item.label}>
            <dt><Term>{item.label}</Term></dt>
            <dd>{item.value}</dd>
          </div>
        ))}
      </dl>
      {actions && <div className={s.floatingActions}>{actions}</div>}
    </div>
  );
}
