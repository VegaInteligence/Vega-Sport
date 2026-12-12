// The server seeds the same values the browser would read for this player.
export const playerRecordKey = (id) => `player-record:${id}`;
export const playerLevelKey = (season, id) =>
  `power-ranking:player:${season || "none"}:${id || "none"}`;

export const normalizePlayerLevel = (p) =>
  p
    ? {
        ...p,
        role: p.positionKey ?? p.role ?? null,
        roleRank: p.positionRank ?? p.roleRank ?? null,
        roleCount: p.positionCount ?? p.roleCount ?? null,
        ownContribution: p.own ?? p.ownContribution ?? null,
        clubLevel: p.club ?? p.clubLevel ?? null,
      }
    : null;
