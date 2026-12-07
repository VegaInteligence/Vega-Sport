"use client";
/**
 * Compact fantasy squad indicators rendered across player tables, calendar fixtures,
 * and match lineups / player boards whenever a player or club belongs to one of the
 * visitor's linked fantasy squads. Renders null when empty.
 */

export function FantasyBadges({ badges, compact = false }) {
  if (!badges || !badges.length) return null;
  return (
    <span className={`fantasy-badges${compact ? " is-compact" : ""}`}>
      {badges.slice(0, 2).map((b) => (
        <span
          key={b.providerId}
          className="fantasy-badge"
          data-captain={b.isCaptain ? "true" : undefined}
          title={b.isCaptain ? `${b.shortName} (C)` : b.shortName}
        >
          {b.badgeLabel}
          {b.isCaptain ? " ©" : ""}
        </span>
      ))}
      {badges.length > 2 && <span className="fantasy-badge">+{badges.length - 2}</span>}
    </span>
  );
}

function summarizeFixtureLive(liveData, playerIds) {
  if (!liveData || !Array.isArray(liveData.events) || !playerIds?.size) return null;
  let goals = 0, assists = 0, reds = 0;
  const scorers = [];
  for (const ev of liveData.events) {
    if (ev.cancelled) continue;
    if (ev.type === "goal" && ev.playerId && playerIds.has(ev.playerId)) {
      goals += 1;
      if (ev.playerName && !scorers.includes(ev.playerName)) scorers.push(ev.playerName);
    }
    if (ev.type === "goal" && ev.assistPlayerId && playerIds.has(ev.assistPlayerId)) assists += 1;
    if (ev.type === "red_card" && ev.playerId && playerIds.has(ev.playerId)) reds += 1;
  }
  return goals || assists || reds ? { goals, assists, reds, scorers } : null;
}

export function FixtureFantasyBadges({ badges, liveData = null, playerIds = null }) {
  if (!badges || !badges.length) return null;
  const liveSummary = summarizeFixtureLive(liveData, playerIds);
  return (
    <span className="fantasy-badges is-fixture">
      {badges.slice(0, 2).map((b) => (
        <span
          key={b.providerId}
          className="fantasy-badge"
          title={`${b.shortName}: ${b.players.join(", ")}`}
        >
          {b.badgeLabel} · {b.players.length}
        </span>
      ))}
      {liveSummary && (
        <span
          className="fantasy-badge"
          data-captain="true"
          title={liveSummary.scorers.join(", ") || undefined}
        >
          {liveSummary.goals > 0 ? `⚽${liveSummary.goals}` : ""}
          {liveSummary.assists > 0 ? `${liveSummary.goals > 0 ? " " : ""}🅰${liveSummary.assists}` : ""}
          {liveSummary.reds > 0 ? `${liveSummary.goals > 0 || liveSummary.assists > 0 ? " " : ""}🟥${liveSummary.reds}` : ""}
        </span>
      )}
    </span>
  );
}
