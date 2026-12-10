"use client";
import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import Icon from "./Icon.jsx";
import SelectPill from "./SelectPill.jsx";
import { Card, Grade, Media } from "./UI.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { number } from "../services/format.js";
import { raceRowsThatFit, roundLabel, roundStar, teamLines, useLeagueRound, useLeagueRounds } from "../services/league-rounds.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import { localizeRoundLabel } from "../i18n/details-client.js";

// The race's rows on a phone, where the two cards stand one under the other.
const STACKED_RACE_ROWS = 5;

/** Lines standing in for a card while it loads. */
function Skeleton({ rows = 3 }) {
  return (
    <div className="round-skeleton" aria-hidden="true">
      {Array.from({ length: rows }, (_, i) => (
        <span key={i} className="skeleton-line" style={{ width: `${70 - i * 12}%` }} />
      ))}
    </div>
  );
}

function shortName(name = "") {
  const parts = name.trim().split(/\s+/);
  return parts.length > 1 ? `${parts[0][0]}. ${parts.slice(1).join(" ")}` : name;
}

/** The closed rounds of a league, latest first, to pick one from (nothing with a single one). */
export function RoundSelect({ closed, value, onChange }) {
  const { td, locale } = useI18n();
  if (closed.length < 2) return null;
  return (
    <div className="filter-field league-round-select">
      <SelectPill
        label={td("comp.round.selectAria")}
        value={value}
        options={closed.map((r) => ({
          value: r.key,
          label: localizeRoundLabel(roundLabel(r), td, locale),
        }))}
        onChange={onChange}
      />
    </div>
  );
}

/**
 * A league's Player of the Season race and Team of the Round (backend/vega/rounds.py), after
 * its latest closed matchweek or one picked among the closed ones. Nothing for a league
 * without a closed round. « Tous les joueurs » opens the whole race (`onAllPlayers`, VI-44); the
 * Team of the Round's best grade wears the Player of the Round's crown.
 */
export default function LeagueRoundCards({ competition, season, onAllPlayers, enabled = true }) {
  const f = useFootballData();
  const { t, td, locale } = useI18n();
  const activeCompetition = enabled ? competition : null;
  const rounds = useLeagueRounds(activeCompetition, season);
  const [picked, setPicked] = useState("");
  const targetRound = picked || rounds.value?.latest || "";
  const round = useLeagueRound(
    rounds.loading || !targetRound ? null : activeCompetition,
    season,
    targetRound,
  );
  const closed = (rounds.value?.rounds || []).filter((r) => r.status !== "open").reverse();
  // Beside the Team of the Round the race fills its card: its list sits in what the card
  // leaves (it never sets the row's height) and shows the whole rows that fit there.
  const fill = useRef(null);
  const [fits, setFits] = useState(null);
  useEffect(() => {
    const box = fill.current;
    if (!box || typeof ResizeObserver === "undefined") return undefined;
    const measure = () => {
      const list = box.firstElementChild;
      const row = list?.querySelector("li");
      if (!list || !row) return;
      const style = getComputedStyle(list);
      if (style.position !== "absolute") return setFits(STACKED_RACE_ROWS);
      setFits(raceRowsThatFit({ available: box.clientHeight, rowHeight: row.getBoundingClientRect().height, gap: parseFloat(style.rowGap) || 0, max: list.childElementCount }));
    };
    const observer = new ResizeObserver(measure);
    observer.observe(box);
    measure();
    return () => observer.disconnect();
  }, [round.value]);
  if (!rounds.loading && !rounds.value?.latest) return null;
  const body = round.value;
  const lines = teamLines(body?.team);
  const star = roundStar(body?.team);
  const roundName = body ? localizeRoundLabel(roundLabel(body.round), td, locale) : "";
  return (
    <div className="league-round-cards">
      <Card
        title={td("comp.round.porsTitle")}
        className="league-race"
        action={
          onAllPlayers && Number.isFinite(body?.raceTotal) && body.raceTotal > 0 && (
            <button type="button" className="competition-highlights-more" onClick={onAllPlayers}>
              {td("match.allPlayers")}
            </button>
          )
        }
      >
        {body && <p className="card-note">{td("comp.round.afterRoundNote", { round: roundName })}</p>}
        {round.loading || rounds.loading ? (
          <Skeleton />
        ) : !body?.race?.length ? (
          <p className="standings-note">{td("comp.round.notEnoughMatches")}</p>
        ) : (
          <div className="league-race-fill" ref={fill}>
          <ol className="league-race-list">
            {body.race.slice(0, fits ?? body.race.length).map((p) => (
              <li key={p.playerId}>
                <span className="league-race-rank">{p.rank}</span>
                <Link className="power-ranking-name" href={f.href("/joueurs/", { id: p.playerId })} prefetch={false}>
                  <Media name={p.name} url={p.imageUrl} className="player-avatar" />
                  <span>
                    <strong>{p.name}</strong>
                    <small>
                      {p.team} · {t(pluralKey("common.match", p.matches), { count: number(p.matches) })}
                    </small>
                  </span>
                </Link>
                <Grade value={p.grade} scale={10} title={td("comp.round.seasonGradeTitle")} />
              </li>
            ))}
          </ol>
          </div>
        )}
      </Card>
      <Card
        title={td("comp.round.totrTitle")}
        className="league-team"
        action={<RoundSelect closed={closed} value={picked || rounds.value?.latest || ""} onChange={setPicked} />}
      >
        {body?.team && <p className="card-note">{td("comp.round.totrNote", { formation: body.team.formation })}</p>}
        {round.loading || rounds.loading ? (
          <Skeleton rows={4} />
        ) : !body?.team ? (
          <p className="standings-note">{td("comp.round.totrEmpty")}</p>
        ) : (
          <div className="team-pitch" role="list" aria-label={td("comp.round.totrAria", { round: roundName, formation: body.team.formation })}>
            {lines.map((line, i) => (
              <div className="team-pitch-line" key={i}>
                {line.map((p) => (
                  <Link
                    key={p.slot}
                    role="listitem"
                    className="team-pitch-player"
                    href={f.href("/joueurs/", { id: p.playerId })}
                    prefetch={false}
                    title={`${p.name} · ${p.team} · ${p.position} · ${number(p.minutes)} min`}
                  >
                    <span className="team-pitch-avatar">
                      {p.slot === star && (
                        <span className="team-pitch-crown" role="img" aria-label={td("comp.round.potrLabel")} title={td("comp.round.potrLabel")}>
                          <Icon name="crown" />
                        </span>
                      )}
                      <Media name={p.name} url={p.imageUrl} className="player-avatar" />
                      <Grade value={p.grade} scale={10} title={td("comp.round.matchGradeTitle")} />
                    </span>
                    <span className="team-pitch-name">{shortName(p.name)}</span>
                  </Link>
                ))}
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}
