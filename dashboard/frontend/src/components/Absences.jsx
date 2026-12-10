"use client";
/* A team's absent players (/api/teams/{id}/absences): the squad tab's card with each return on
 * one time scale, the mark beside an absent player's name in a table, and the two sides of a
 * match still to be played. The forecast does not count them: these blocks only show them. */
import React from "react";
import Link from "next/link";
import { Card as MatchCard, ClubCrest, PlayerAvatar, Skeleton } from "./UI.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import {
  absenceCompetition,
  absenceKind,
  absenceReason,
  absenceRole,
  absenceView,
  useMatchAbsences,
  useTeamAbsences,
} from "../services/team-absences.js";
// The chart tokens (--mq-*) are scoped to their class: each root of these blocks carries it.
import { chartTokens } from "./PlayerScoutCharts.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import { localizePositionBucket } from "../i18n/domain.js";
import {
  localizeAbsenceDate,
  localizeAbsenceReason,
  localizeAbsenceScale,
  localizeAbsenceTitle,
  localizeReturnDistance,
} from "../i18n/details-client.js";
import s from "./Absences.module.css";

/** The kind's sign: a cross for an injury or an illness, a card for a suspension, a ring otherwise. */
export function AbsenceGlyph({ kind }) {
  return <i className={s.glyph} data-kind={kind} aria-hidden="true" />;
}

/** Beside a player's name in a table: his sign, the reason and return in its title. */
export function AbsenceMark({ absence, asOf }) {
  const { td, lang, locale } = useI18n();
  if (!absence) return null;
  const title = localizeAbsenceTitle(absence, asOf, td, lang, locale, absenceReason(absence));
  // An <i>, not a <span>: the tables lay out their cell's spans as blocks (ClubScout .player span).
  return (
    <i className={`${s.mark} ${chartTokens}`} title={title}>
      <AbsenceGlyph kind={absenceKind(absence)} />
      <span className="sr-only">{title}</span>
    </i>
  );
}

/** How much of the squad was read: one cell per player, the absent ones in their kind's colour,
 *  the players not read left empty. */
function SquadCells({ view }) {
  const { players, read } = view.squad;
  // One cell per player: one out twice (suspended and injured) is one member of the squad.
  const out = [...view.byPlayer.values()].map((a) => absenceKind(a));
  const cells = [
    ...out,
    ...Array.from({ length: Math.max(0, read - out.length) }, () => "available"),
    ...Array.from({ length: Math.max(0, players - read) }, () => "unread"),
  ];
  return (
    <span className={s.cells} aria-hidden="true">
      {cells.map((kind, i) => (
        <i key={i} data-kind={kind} />
      ))}
    </span>
  );
}

/** The card's corner: the squad's cells and how many players were read. */
export function AbsenceCoverage({ view }) {
  const { td } = useI18n();
  if (!view?.squad) return null;
  const { players, read } = view.squad;
  return (
    <span className={`${s.coverage} ${chartTokens}`}>
      <SquadCells view={view} />
      <span>
        <b>
          {read} / {players}
        </b>{" "}
        {td("absence.coverageRead")}
      </span>
    </span>
  );
}

function Lane({ absence, scale }) {
  const kind = absenceKind(absence);
  // A suspension whose matches to serve are not known: the open bar, not a count of cards.
  if (kind === "suspension" && absence.matchesRemaining > 0)
    return (
      <span className={s.lane}>
        <span className={s.cards}>
          {Array.from({ length: Math.min(absence.matchesRemaining, 6) }, (_, i) => (
            <AbsenceGlyph key={i} kind="suspension" />
          ))}
        </span>
      </span>
    );
  if (kind === "suspension" || !absence.expectedReturn)
    return (
      <span className={s.lane}>
        <i className={s.bar} data-kind={kind} data-open="" />
      </span>
    );
  const beyond = scale.beyond(absence.expectedReturn);
  return (
    <span className={s.lane}>
      <i
        className={s.bar}
        data-kind={kind}
        data-beyond={beyond ? "" : undefined}
        style={{ width: `max(4px, ${100 * scale.at(absence.expectedReturn)}%)` }}
      />
    </span>
  );
}

function Back({ absence, asOf, past = false }) {
  const { td, locale } = useI18n();
  if (absenceKind(absence) === "suspension")
    return (
      <span className={s.back}>
        <strong>
          {absence.matchesRemaining
            ? td(pluralKey("absence.matchesCount", absence.matchesRemaining), {
                count: absence.matchesRemaining,
              })
            : "—"}
        </strong>
      </span>
    );
  if (!absence.expectedReturn)
    return (
      <span className={s.back}>
        <strong className={s.unknown}>{td("absence.unknown")}</strong>
      </span>
    );
  // A match already played: the return date alone, no « dans N j » (§ 79.6).
  const distance = past ? null : localizeReturnDistance(absence.expectedReturn, asOf, td);
  return (
    <span className={s.back}>
      <strong>{localizeAbsenceDate(absence.expectedReturn, asOf, locale)}</strong>
      {distance && <small>{distance}</small>}
    </span>
  );
}

function since(absence, asOf, td, locale) {
  const parts = [];
  if (absenceKind(absence) === "suspension" && absenceCompetition(absence)) parts.push(absenceCompetition(absence));
  if (absence.start) {
    const startDate = localizeAbsenceDate(absence.start, asOf, locale);
    if (startDate) parts.push(td("absence.sinceDate", { date: startDate }));
  }
  if (absence.matchesMissed > 0) {
    parts.push(
      td(pluralKey("absence.matchesMissed", absence.matchesMissed), {
        count: absence.matchesMissed,
      }),
    );
  }
  return parts.join(" · ");
}

/** While the read runs: the board's head and two rows' height, so that the tab does not move when it arrives. */
function BoardPlaceholder() {
  const { td } = useI18n();
  return (
    <div className={`${s.board} ${chartTokens}`} aria-busy="true">
      <div className={s.head} aria-hidden="true">
        <span>{td("absence.colPlayer")}</span>
        <span>{td("absence.colReason")}</span>
        <span className={s.axis} />
        <span>{td("absence.colReturn")}</span>
      </div>
      <div className={s.placeholder}>
        <Skeleton label={td("absence.loading")} lines={2} />
      </div>
    </div>
  );
}

/** The squad tab's board: one row per absence, every return on the same time scale. */
export function AbsenceBoard({ view, loading = false }) {
  const f = useFootballData();
  const { t, td, lang, locale } = useI18n();
  if (loading) return <BoardPlaceholder />;
  if (!view?.rows.length) return null;
  const scale = localizeAbsenceScale(view.rows, view.asOf, locale);
  return (
      <div className={`${s.board} ${chartTokens}`}>
        <div className={s.head} aria-hidden="true">
          <span>{td("absence.colPlayer")}</span>
          <span>{td("absence.colReason")}</span>
          <span className={s.axis}>
            {scale.ticks.map((t) => (
              <span key={t.at} style={{ left: `${100 * t.at}%` }}>
                {t.label}
              </span>
            ))}
          </span>
          <span>{td("absence.colReturn")}</span>
        </div>
        <ul className={s.rows}>
          {view.rows.map((a) => {
            const kind = absenceKind(a);
            const rawRole = absenceRole(a);
            const roleLabel =
              rawRole === "Poste non renseigné"
                ? td("club.roleUnknown")
                : localizePositionBucket(rawRole, t);
            const reason =
              localizeAbsenceReason(a, td, lang, absenceReason(a)) || absenceReason(a);
            return (
              <li key={a.key} className={s.row} data-kind={kind}>
                <Link className={s.who} href={f.href("/joueurs/", { id: a.player.id, q: "" })} prefetch={false}>
                  <PlayerAvatar player={a.player} size={32} />
                  <span>
                    <strong>{a.player.name}</strong>
                    <small>{roleLabel}</small>
                  </span>
                </Link>
                <span className={s.reason}>
                  <span>
                    <AbsenceGlyph kind={kind} />
                    {reason}
                  </span>
                  <small>{since(a, view.asOf, td, locale)}</small>
                </span>
                <span className={s.laneCell}>
                  <span className={s.grid} aria-hidden="true">
                    {scale.ticks.map((t) => (
                      <i key={t.at} style={{ left: `${100 * t.at}%` }} />
                    ))}
                  </span>
                  <Lane absence={a} scale={scale} />
                </span>
                <Back absence={a} asOf={view.asOf} />
              </li>
            );
          })}
        </ul>
      </div>
  );
}

/** A side's absent players in a list: portrait, name, reason, return (a match's sides; a probable XI's absents). */
export function AbsentRows({ rows, asOf, past = false }) {
  const f = useFootballData();
  const { td, lang } = useI18n();
  return (
    <ul className={`${s.sideRows} ${chartTokens}`}>
      {rows.map((a) => {
        const kind = absenceKind(a);
        const reason =
          localizeAbsenceReason(a, td, lang, absenceReason(a)) || absenceReason(a);
        return (
          <li key={a.key} data-kind={kind}>
            <Link className={s.who} href={f.href("/joueurs/", { id: a.player.id, q: "" })} prefetch={false}>
              <PlayerAvatar player={a.player} size={28} />
              <span>
                <strong>{a.player.name}</strong>
                <small>
                  <AbsenceGlyph kind={kind} />
                  {reason}
                </small>
              </span>
            </Link>
            <Back absence={a} asOf={asOf} past={past} />
          </li>
        );
      })}
    </ul>
  );
}

function MatchSide({ team, state, match, past = false }) {
  const { td } = useI18n();
  // A match played: its side's rows are already those of its day (§ 79); before it, today's that count for it.
  const view = absenceView(state.value, past ? {} : { match });
  let body;
  if (state.loading && !state.value) body = <p className={s.empty}>…</p>;
  else if (!view) body = <p className={s.empty}>{td("match.notSpecifiedPlural")}</p>;
  else if (!view.rows.length) body = <p className={s.empty}>{td("match.noAbsent")}</p>;
  else body = <AbsentRows rows={view.rows} asOf={view.asOf} past={past} />;
  return (
    <section className={s.side}>
      <h3>
        <ClubCrest club={team} size={24} />
        <span>{team.name}</span>
        {view?.rows.length ? <b>{view.rows.length}</b> : null}
      </h3>
      {body}
    </section>
  );
}

/** A match's absent players: before the kick-off each side's absents of today that count for it (the suspensions of
 *  this competition only, the injuries and illnesses not over by the kick-off); from the kick-off those of its day,
 *  read from the match (§ 79). */
export function MatchAbsences({ match, started = false }) {
  return started ? <PlayedMatchAbsences match={match} /> : <UpcomingMatchAbsences match={match} />;
}

function PlayedMatchAbsences({ match }) {
  const { td } = useI18n();
  const day = useMatchAbsences(match?.id);
  if (!match?.home?.id || !match?.away?.id) return null;
  // A side with none of its members read is « Non renseignés », never « Aucun absent » (§ 79.2), unless the day's
  // episodes known with an end over it are there: those are shown (§ 79.4).
  const value = (key) => {
    const sideOf = day.value?.[key];
    return sideOf?.squad?.read > 0 || sideOf?.absences?.length ? { id: sideOf.team, ...sideOf } : null;
  };
  // Not read (404, a failure) or neither side read: no card rather than two empty halves.
  if (!day.loading && !value("home") && !value("away")) return null;
  const side = (key) => ({ loading: day.loading, value: value(key) });
  return (
    <MatchCard title={td("match.absents")} className={s.matchCard}>
      <div className={`${s.sides} ${chartTokens}`}>
        <MatchSide team={match.home} state={side("home")} past />
        <MatchSide team={match.away} state={side("away")} past />
      </div>
    </MatchCard>
  );
}

function UpcomingMatchAbsences({ match }) {
  const { td } = useI18n();
  const home = useTeamAbsences(match?.home?.id);
  const away = useTeamAbsences(match?.away?.id);
  if (!match?.home?.id || !match?.away?.id) return null;
  // Neither side read: no card rather than two empty halves.
  if (!home.loading && !away.loading && !home.value && !away.value) return null;
  const scope = { competitionId: match.leagueId || null, kickoff: match.timeUtc || match.date || null };
  return (
    <MatchCard title={td("match.absents")} className={s.matchCard}>
      <div className={`${s.sides} ${chartTokens}`}>
        <MatchSide team={match.home} state={home} match={scope} />
        <MatchSide team={match.away} state={away} match={scope} />
      </div>
    </MatchCard>
  );
}

/** Before the kick-off, each side's read and its absents that count for the match (the scope of `UpcomingMatchAbsences`). */
export function useUpcomingAbsences(match) {
  const home = useTeamAbsences(match?.home?.id);
  const away = useTeamAbsences(match?.away?.id);
  const scope = { competitionId: match?.leagueId || null, kickoff: match?.timeUtc || match?.date || null };
  const side = (team, state) => ({ team, state, view: absenceView(state.value, { match: scope }) });
  return { home: side(match?.home, home), away: side(match?.away, away), loading: home.loading || away.loading };
}

/**
 * The preview's « Absents » (FAILURE_MODES § 81.7): the same rows as the two sides of `UpcomingMatchAbsences`, in one
 * list over two columns of equal length, each row with its club's crest; each club's count in the header.
 */
export function PreviewAbsences({ absents }) {
  const f = useFootballData();
  const { td, lang } = useI18n();
  const sides = [absents.home, absents.away];
  if (!absents.loading && sides.every((x) => !x.state.value)) return null;
  const rows = sides.flatMap((x) => (x.view?.rows || []).map((a) => ({ a, team: x.team, asOf: x.view.asOf })));
  const count = (x) =>
    x.state.loading && !x.state.value
      ? "…"
      : !x.view
        ? td("absence.notSpecifiedLower")
        : String(x.view.rows.length);
  return (
    <MatchCard
      title={td("match.absents")}
      className={s.matchCard}
      data-preview="absents"
      action={
        <span className={s.previewCounts} data-absent-counts="">
          {sides.map((x) => (
            <span key={x.team.id}>
              <ClubCrest club={x.team} size={20} />
              {x.team.name} <b>{count(x)}</b>
            </span>
          ))}
        </span>
      }
    >
      {rows.length ? (
        <ul className={`${s.previewRows} ${chartTokens}`} style={{ "--rows": Math.ceil(rows.length / 2) }}>
          {rows.map(({ a, team, asOf }) => {
            const kind = absenceKind(a);
            const reason =
              localizeAbsenceReason(a, td, lang, absenceReason(a)) || absenceReason(a);
            return (
              <li key={team.id + a.key} data-kind={kind}>
                <Link className={s.who} href={f.href("/joueurs/", { id: a.player.id, q: "" })} prefetch={false}>
                  <PlayerAvatar player={a.player} size={28} />
                  <span>
                    <strong>{a.player.name}</strong>
                    <small>
                      <span className={s.previewClub} data-absent-club="">
                        <ClubCrest club={team} size={16} label />
                      </span>
                      <AbsenceGlyph kind={kind} />
                      {reason}
                    </small>
                  </span>
                </Link>
                <Back absence={a} asOf={asOf} />
              </li>
            );
          })}
        </ul>
      ) : (
        <p className={s.empty}>
          {absents.loading
            ? "…"
            : sides.some((x) => x.view)
              ? td("match.noAbsent")
              : td("match.notSpecifiedPlural")}
        </p>
      )}
    </MatchCard>
  );
}

