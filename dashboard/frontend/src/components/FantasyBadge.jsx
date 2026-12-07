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

export function FixtureFantasyBadges({ badges }) {
  if (!badges || !badges.length) return null;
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
    </span>
  );
}
