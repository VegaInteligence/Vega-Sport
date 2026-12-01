"""Id mapping (doc "Correspondance des identifiants"): before kick-off, a provider match is
linked to its core match by its current provider key or by date and teams, and its players
through core.provider_ids. Without that link the live page would not know its match.

The ingestor writes as the collect role: core and provider ids are read directly (no
api.* function), and public ids are built identically to api.public_id().
"""

from datetime import timedelta

from ..sources import normalize

KICKOFF_TOLERANCE = timedelta(hours=3)


def _format_fallback_id(prefix, ident):
    """Canonical fallback public id when no current PitchAPI key exists (zero-padded to at least 7 digits;
    never truncates >= 10^7 IDs, avoiding lpad collisions while matching api.public_id for all < 10^7 IDs)."""
    return f"{prefix}_v{int(ident):07d}"


def public_id(conn, kind, ident, prefix):
    """The id the site knows: the current PitchAPI key, else Vega's own (identical to api.public_id for < 10^7).

    Intentionally does NOT follow merged_into on match team columns so event.teamId === match.home.id
    stays aligned with api.fixtures (144_edition_artwork_reads.sql).
    """
    if ident is None:
        return None
    row = conn.execute(
        "SELECT provider_key FROM core.provider_ids WHERE entity_type=%s AND entity_id=%s AND provider='pitchapi' AND is_current",
        (kind, ident),
    ).fetchone()
    return row[0] if row else _format_fallback_id(prefix, ident)


def _spellings(conn, team):
    names = set()
    for row in conn.execute(
        """SELECT t.name, t.short_name, n.name FROM core.teams t
           LEFT JOIN core.entity_names n ON n.entity_type = 'team' AND n.entity_id = t.id WHERE t.id = %s""",
        (team,),
    ).fetchall():
        names.update(normalize(v) for v in row if v)
    return names - {""}


def _by_key(conn, provider, key, kind):
    if not provider or not key:
        return None
    if kind == "match":
        row = conn.execute(
            "SELECT entity_id FROM core.provider_ids WHERE entity_type='match' AND provider=%s AND provider_key=%s AND is_current",
            (provider, key),
        ).fetchone()
        return row[0] if row else None
    if kind == "team":
        row = conn.execute(
            """SELECT coalesce(t.merged_into, p.entity_id)
               FROM core.provider_ids p
               JOIN core.teams t ON t.id = p.entity_id
               WHERE p.entity_type = 'team' AND p.provider = %s AND p.provider_key = %s
               ORDER BY p.is_current DESC
               LIMIT 1""",
            (provider, key),
        ).fetchone()
        return row[0] if row else None
    if kind == "player":
        row = conn.execute(
            """SELECT coalesce(pl.merged_into, p.entity_id)
               FROM core.provider_ids p
               JOIN core.players pl ON pl.id = p.entity_id
               WHERE p.entity_type = 'player' AND p.provider = %s AND p.provider_key = %s
               ORDER BY p.is_current DESC
               LIMIT 1""",
            (provider, key),
        ).fetchone()
        return row[0] if row else None
    row = conn.execute(
        "SELECT entity_id FROM core.provider_ids WHERE entity_type=%s AND provider=%s AND provider_key=%s",
        (kind, provider, key),
    ).fetchone()
    return row[0] if row else None


def link(conn, fixture, provider=None):
    """The core match of a provider fixture, or None (no match, or more than one)."""
    # Direct O(1) lookup by current provider match key (supports both source='pitchapi' and source='opta').
    if provider and fixture.key:
        direct = conn.execute(
            """SELECT m.id
               FROM core.provider_ids pm
               JOIN core.matches m ON m.id = pm.entity_id
               JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
               WHERE pm.entity_type = 'match' AND pm.provider = %s AND pm.provider_key = %s AND pm.is_current
                 AND cs.archive_key IS NULL AND cs.cup_key IS NULL
                 AND m.home_team_id IS NOT NULL AND m.away_team_id IS NOT NULL""",
            (provider, fixture.key),
        ).fetchall()
        if len(direct) == 1:
            return direct[0][0]
        # If the fixture key looks like a PitchAPI match key (m_XXXXXX) and wasn't found as is_current,
        # do NOT silently link a retired match key via fuzzy team+kickoff fallback.
        if provider == "pitchapi" and fixture.key.startswith("m_") and len(fixture.key) == 8:
            return None

    # Legacy kickoff + canonical team fallback (ReplayAdapter and non-keyed fixtures).
    candidates = conn.execute(
        """SELECT m.id,
                  m.home_team_id, m.away_team_id,
                  coalesce(ht.merged_into, m.home_team_id) AS home_canon,
                  coalesce(awt.merged_into, m.away_team_id) AS away_canon
           FROM core.matches m
           JOIN core.competition_seasons cs ON cs.id = m.competition_season_id
           JOIN core.teams ht ON ht.id = m.home_team_id
           JOIN core.teams awt ON awt.id = m.away_team_id
           WHERE m.source IN ('pitchapi', 'opta')
             AND cs.archive_key IS NULL AND cs.cup_key IS NULL
             AND m.kickoff_at BETWEEN %s AND %s
             AND m.home_team_id IS NOT NULL AND m.away_team_id IS NOT NULL""",
        (fixture.kickoff_at - KICKOFF_TOLERANCE, fixture.kickoff_at + KICKOFF_TOLERANCE),
    ).fetchall()
    home_id = _by_key(conn, provider, fixture.home_key, "team")
    away_id = _by_key(conn, provider, fixture.away_key, "team")
    home_name, away_name = normalize(fixture.home), normalize(fixture.away)
    found = []
    for match, home, away, home_canon, away_canon in candidates:
        same_home = (
            home_canon == home_id
            if home_id
            else (home_name in _spellings(conn, home) or (home_canon != home and home_name in _spellings(conn, home_canon)))
        )
        same_away = (
            away_canon == away_id
            if away_id
            else (away_name in _spellings(conn, away) or (away_canon != away and away_name in _spellings(conn, away_canon)))
        )
        if same_home and same_away:
            found.append(match)
    return found[0] if len(found) == 1 else None


def player(conn, provider, key):
    """The canonical public id of a provider's player, when core knows it."""
    ident = _by_key(conn, provider, key, "player")
    return public_id(conn, "player", ident, "p") if ident else None


def players_by_keys(conn, provider, keys):
    """Resolve many provider player keys in a single SQL query (mapping merged/retired aliases to canonical public_id)."""
    clean = sorted({k for k in keys if k})
    if not provider or not clean:
        return {}
    rows = conn.execute(
        """SELECT pi.provider_key,
                  pub.provider_key,
                  coalesce(p.merged_into, pi.entity_id) AS canon_id,
                  pi.is_current
           FROM core.provider_ids pi
           JOIN core.players p ON p.id = pi.entity_id
           LEFT JOIN core.provider_ids pub
             ON pub.entity_type = 'player'
            AND pub.entity_id = coalesce(p.merged_into, pi.entity_id)
            AND pub.provider = 'pitchapi'
            AND pub.is_current
           WHERE pi.entity_type = 'player'
             AND pi.provider = %s
             AND pi.provider_key = ANY(%s::text[])
           ORDER BY pi.is_current DESC""",
        (provider, clean),
    ).fetchall()
    resolved = {}
    for provider_key, pub_key, canon_id, _ in rows:
        if provider_key not in resolved:
            resolved[provider_key] = pub_key if pub_key else _format_fallback_id("p", canon_id)
    return resolved
