"""UEFA five-year coefficients of clubs and associations (comp.uefa.com).

Same reading as the previous pipeline's collect_rankings.py on main: the coefficient is
overallRanking.totalValue (association floor included); `period` is the season, the
edition label its "YYYY/YYYY+1" form. Clubs are linked to our teams only on the same
country and an exact normalized name or alias that designates one team; otherwise the
UEFA club becomes its own team, linked later by reconcile_teams (never a fuzzy match).
"""

from collections import defaultdict
from datetime import timedelta
import struct
from urllib.parse import urlencode

from . import SourceError, normalize

BASE = "https://comp.uefa.com/v2/coefficients"
KINDS = {"uefa_clubs": "MEN_CLUB", "uefa_associations": "MEN_ASSOCIATION"}
MAX_PAGES = 100


def current_end_year(now):
    return now.year + 1 if now.month >= 7 else now.year


def scopes(now):
    """The running season daily (it changes after every European week), the three before it
    monthly: the four editions main keeps (a club's ranking history on its profile)."""
    end = current_end_year(now)
    return {
        **{f"{kind}:{end}": timedelta(days=1) for kind in KINDS},
        **{f"{kind}:{end - back}": timedelta(days=30) for kind in KINDS for back in (1, 2, 3)},
    }


def source_url(kind, year, page=1):
    return BASE + "?" + urlencode({
        "coefficientRange": "OVERALL", "coefficientType": KINDS[kind], "language": "EN",
        "page": page, "pagesize": 50, "seasonYear": year,
    })


def fetch(get, kind, year):
    members, updated, page = [], None, 1
    while True:
        body = get(source_url(kind, year, page))
        data = body["data"]
        part = data["members"]
        members.extend(part)
        updated = data.get("lastUpdateDate") or updated
        total = int(body["meta"]["collection"]["totalElements"])
        if len(members) >= total:
            break
        if not part or page >= MAX_PAGES:
            raise SourceError("INCOMPLETE_PAGINATION")
        page += 1
    if len(members) != total:
        raise SourceError("INCOMPLETE_PAGINATION")
    if not members:
        # An edition without a member is never written: it would delete the stored rows, or create an empty edition
        # marked current (FAILURE_MODES.md §44, 40n).
        raise SourceError("EMPTY_EDITION")
    rows = []
    real = lambda value: float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    count = lambda value: int(value) if isinstance(value, int) and not isinstance(value, bool) else None
    for entry in members:
        member, rank = entry["member"], entry["overallRanking"]
        points = rank.get("totalValue", rank.get("totalPoints"))
        rows.append({
            "id": str(member["id"]),
            "name": member["displayName"],
            # Every spelling UEFA gives, for the strict name match (main's club_links).
            "names": [n for n in (member.get(k) for k in ("displayName", "displayOfficialName", "internationalName", "displayNameShort")) if n],
            "country": member.get("countryCode") or member.get("associationCode"),
            "position": int(rank["position"]) if rank.get("position") is not None else None,
            "points": float(points) if points is not None else None,
            "earned": real(rank.get("totalPoints")),
            "still": count(rank.get("numberOfTeamsStillInPlaying")),
            "logo": member.get("logoUrl") if isinstance(member.get("logoUrl"), str) and member["logoUrl"].startswith("https://") else None,
            "seasons": [
                (count(s.get("seasonYear")), real(s.get("totalPoints")), real(s.get("nationalAssociationPoints")), count(s.get("numberOfTeamsStillInPlaying")))
                for s in entry.get("seasonRankings") or [] if count(s.get("seasonYear"))
            ],
        })
    return rows, updated


def _country(conn, code):
    if code:
        conn.execute("INSERT INTO core.countries(code) VALUES (%s) ON CONFLICT DO NOTHING", (code,))
    return code


# A ranking's spelling (SportScore, source_spelling) names a club for the table of the edition it was read in, never
# for UEFA's link: « Andorra CF » is FC Andorra in LaLiga2's table and another Spanish club elsewhere (FAILURE_MODES.md §39).
RANKING_SPELLING = "n.kind = 'source_spelling' AND n.source = 'sportscore'"


def _candidates(conn, country, key):
    found = set()
    for team, name, short, alias in conn.execute(
        f"""SELECT t.id, t.name, t.short_name, n.name FROM core.teams t
           LEFT JOIN core.entity_names n ON n.entity_type = 'team' AND n.entity_id = t.id AND NOT ({RANKING_SPELLING})
           WHERE t.country_code = %s AND t.is_national IS NOT TRUE AND t.merged_into IS NULL""",
        (country,),
    ):
        if key in {normalize(name), normalize(short), normalize(alias)} - {""}:
            found.add(team)
    return found


def link_team(conn, row):
    """(team id, linked to an existing team?)."""
    known = conn.execute(
        "SELECT entity_id FROM core.provider_ids WHERE entity_type='team' AND provider='uefa' AND provider_key=%s",
        (row["id"],),
    ).fetchone()
    if known:
        return known[0], True
    country = _country(conn, row["country"])
    key = normalize(row["name"])
    candidates = set()
    if country:
        for spelling in {normalize(n) for n in row.get("names") or [row["name"]]} - {""}:
            candidates |= _candidates(conn, country, spelling)
    # A team that already carries another UEFA id is not this club.
    candidates = {
        t for t in candidates
        if not conn.execute("SELECT 1 FROM core.provider_ids WHERE entity_type='team' AND provider='uefa' AND entity_id=%s", (t,)).fetchone()
    }
    linked = len(candidates) == 1
    if linked:
        team = candidates.pop()
    else:
        team = conn.execute(
            "INSERT INTO core.teams(name, country_code, is_national) VALUES (%s, %s, false) RETURNING id", (row["name"], country)
        ).fetchone()[0]
    conn.execute(
        "INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id) VALUES ('team', 'uefa', %s, %s)",
        (row["id"], team),
    )
    for spelling in dict.fromkeys(row.get("names") or [row["name"]]):
        if normalize(spelling):
            conn.execute(
                """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                   VALUES ('team', %s, %s, %s, 'source_spelling', 'uefa') ON CONFLICT DO NOTHING""",
                (team, spelling, normalize(spelling)),
            )
    return team, linked


# A club's logo as UEFA publishes it for its own id (media.ALLOWED copies exactly this form).
CLUB_LOGO = "https://img.uefa.com/imgml/TP/teams/logos/70x70/{}.png"


def crest_club(conn, team):
    """The club a UEFA id's crest belongs to: the bound team, or the canonical club it is merged into (one existing
    pointer, followed, never set). None, and nothing written, for a national team or a chain merged again (§22)."""
    row = conn.execute("SELECT merged_into, is_national FROM core.teams WHERE id = %s", (team,)).fetchone()
    if row is None:
        return None
    merged, national = row
    if merged is None:
        return None if national else team
    canonical = conn.execute("SELECT merged_into, is_national FROM core.teams WHERE id = %s", (merged,)).fetchone()
    if canonical is None or canonical[0] is not None or canonical[1]:
        return None
    return merged


def _real(value):
    """A value as a real column gives it back."""
    return None if value is None else struct.unpack("f", struct.pack("f", float(value)))[0]


ROW_COLUMNS = "row_no, team_id, country_code, position, points, provider_key, entity_name, earned_points, teams_still_playing, image_asset_id"


def save(conn, kind, year, rows, updated, now):
    """Write one edition when its rows differ from the stored ones: replaced whole and its version raised once. Identical
    pages write no row and raise no version; the edition's record changes only where a field differs (FAILURE_MODES.md
    §44, 40x). Returns (rows written, clubs not linked to a team)."""
    label = f"{year - 1}/{year}"
    current = year == current_end_year(now)
    record = ((updated or "")[:10] or None, current, source_url(kind, year), updated or None)
    found = conn.execute("SELECT id FROM core.ranking_editions WHERE kind = %s AND provider = 'uefa' AND label = %s", (kind, label)).fetchone()
    if found:
        edition = found[0]
        conn.execute(
            """UPDATE core.ranking_editions SET published_on = %s, is_current = %s, source_url = %s, source_updated_at = %s, updated_at = now()
               WHERE id = %s AND (published_on, is_current, source_url, source_updated_at) IS DISTINCT FROM (%s::date, %s, %s, %s::timestamptz)""",
            (*record, edition, *record),
        )
    else:
        edition = conn.execute(
            """INSERT INTO core.ranking_editions(kind, provider, label, period, published_on, is_current, source_url, source_updated_at)
               VALUES (%s, 'uefa', %s, %s, %s, %s, %s, %s) RETURNING id""",
            (kind, label, label, *record),
        ).fetchone()[0]
    if current:
        conn.execute(
            "UPDATE core.ranking_editions SET is_current = (id = %s) WHERE kind = %s AND provider = 'uefa' AND is_current IS DISTINCT FROM (id = %s)",
            (edition, kind, edition),
        )
    planned, seasons, unmatched, seen = [], {}, 0, set()
    for row_no, row in enumerate(rows, 1):
        if kind == "uefa_clubs":
            team, linked = link_team(conn, row)
            unmatched += not linked
            if team in seen:  # one club, one row per edition
                continue
            seen.add(team)
            target = (team, None)
        else:
            target = (None, _country(conn, row["country"]))
            if target[1] is None:
                continue
        logo = None
        if row.get("logo"):
            logo = conn.execute(
                """INSERT INTO core.assets(kind, source_url) VALUES ('logo', %s)
                   ON CONFLICT (source_url) DO UPDATE SET source_url = EXCLUDED.source_url RETURNING id""",
                (row["logo"],),
            ).fetchone()[0]
        club = crest_club(conn, team) if kind == "uefa_clubs" and logo is not None and row["logo"] == CLUB_LOGO.format(row["id"]) else None
        if club is not None:
            # The club's own UEFA logo (its id in the path) is its crest when it has none: an existing
            # crest, PitchAPI's first, is kept (VI-27, FAILURE_MODES.md §21); a merged alias's goes to its club (§22).
            if conn.execute(
                "UPDATE core.teams SET crest_asset_id = %s, updated_at = now() WHERE id = %s AND crest_asset_id IS NULL AND is_national IS NOT TRUE",
                (logo, club),
            ).rowcount:
                for resource in (("team", club), ("home", 1)):
                    conn.execute(
                        """INSERT INTO ops.resource_versions(resource_kind, resource_id) VALUES (%s, %s)
                           ON CONFLICT (resource_kind, resource_id) DO UPDATE SET version = ops.resource_versions.version + 1, updated_at = now()""",
                        resource,
                    )
        planned.append((row_no, *target, row["position"], row["points"], row["id"], row["name"], row.get("earned"), row.get("still"), logo))
        for season_year, points, association, still in row.get("seasons") or []:
            seasons.setdefault((row_no, season_year), (points, association, still))  # ON CONFLICT DO NOTHING: the first
    stored = [tuple(r) for r in conn.execute(f"SELECT {ROW_COLUMNS} FROM core.ranking_rows WHERE edition_id = %s ORDER BY row_no", (edition,))]
    stored_seasons = {(r, y): (p, a, s_) for r, y, p, a, s_ in conn.execute(
        "SELECT row_no, season_year, points, association_points, teams_still_playing FROM core.ranking_season_points WHERE edition_id = %s", (edition,))}
    same_rows = stored == [(*r[:4], _real(r[4]), r[5], r[6], _real(r[7]), *r[8:]) for r in planned]
    same_seasons = stored_seasons == {k: (_real(p), _real(a), s_) for k, (p, a, s_) in seasons.items()}
    if same_rows and same_seasons:
        return 0, unmatched
    conn.execute("DELETE FROM core.ranking_rows WHERE edition_id = %s", (edition,))
    for row in planned:
        conn.execute(f"INSERT INTO core.ranking_rows(edition_id, {ROW_COLUMNS}) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", (edition, *row))
    for (row_no, season_year), (points, association, still) in seasons.items():
        conn.execute(
            """INSERT INTO core.ranking_season_points(edition_id, row_no, season_year, points, association_points, teams_still_playing)
               VALUES (%s,%s,%s,%s,%s,%s)""",
            (edition, row_no, season_year, points, association, still),
        )
    # The European level reads the current club coefficients: its cohorts recalculate.
    conn.execute(
        """INSERT INTO ops.resource_versions(resource_kind, resource_id) VALUES ('ranking', %s)
           ON CONFLICT (resource_kind, resource_id) DO UPDATE SET version = ops.resource_versions.version + 1, updated_at = now()""",
        (edition,),
    )
    return len(planned), unmatched


def run(conn, get, scope, now):
    kind, year = scope.split(":")
    rows, updated = fetch(get, kind, int(year))
    club_countries(conn)
    return save(conn, kind, int(year), rows, updated, now)


# Competitions that are no country (main's relational-clubs.js leaves them out the same way).
NOT_A_COUNTRY = ("UEFA", "INT", "INT-2", "FIFA", "EUR", "WORLD")


def club_countries(conn):
    """A PitchAPI club the source gives no country takes the country of the last domestic
    competition it played (main reads a club's country the same way); the UEFA links need
    it. One PitchAPI knows from European competitions alone (its league is not in the base:
    Ferencváros, Shakhtar Donetsk, Pafos) takes the country of the UEFA club of its name, the
    club-form words aside, when exactly one UEFA club has it. Returns the clubs given a country."""
    written = conn.execute(
        """UPDATE core.teams t SET country_code = x.country, updated_at = now()
           FROM (SELECT t2.id, (SELECT c.country_code FROM core.matches m
                   JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
                   JOIN core.competitions c ON c.id = cs.competition_id
                   WHERE (m.home_team_id = t2.id OR m.away_team_id = t2.id) AND c.country_code IS NOT NULL
                     AND c.country_code <> ALL(%s) AND c.kind IS DISTINCT FROM 'international'
                   ORDER BY m.kickoff_at DESC NULLS LAST, m.id DESC LIMIT 1) AS country
                 FROM core.teams t2
                 WHERE t2.country_code IS NULL AND t2.is_national IS NOT TRUE
                   AND EXISTS (SELECT 1 FROM core.provider_ids p WHERE p.entity_type = 'team' AND p.entity_id = t2.id AND p.provider = 'pitchapi')) x
           WHERE t.id = x.id AND x.country IS NOT NULL""",
        (list(NOT_A_COUNTRY),),
    ).rowcount
    from .identity import club_parts

    by_name = defaultdict(set)
    for name, country in conn.execute(
        """SELECT n.name, t.country_code FROM core.teams t
           CROSS JOIN LATERAL (SELECT t.name UNION SELECT e.name FROM core.entity_names e WHERE e.entity_type = 'team' AND e.entity_id = t.id) n(name)
           WHERE t.country_code IS NOT NULL AND t.is_national IS NOT TRUE AND t.merged_into IS NULL
             AND EXISTS (SELECT 1 FROM core.provider_ids p WHERE p.entity_type = 'team' AND p.entity_id = t.id AND p.provider = 'uefa')
             AND NOT EXISTS (SELECT 1 FROM core.provider_ids p WHERE p.entity_type = 'team' AND p.entity_id = t.id AND p.provider = 'pitchapi')"""
    ).fetchall():
        key = club_parts(name)[0]
        if key:
            by_name[key].add(country)
    for team, name in conn.execute(
        """SELECT t.id, t.name FROM core.teams t
           WHERE t.country_code IS NULL AND t.is_national IS NOT TRUE AND t.merged_into IS NULL
             AND EXISTS (SELECT 1 FROM core.provider_ids p WHERE p.entity_type = 'team' AND p.entity_id = t.id AND p.provider = 'pitchapi')"""
    ).fetchall():
        countries = by_name.get(club_parts(name)[0], set())
        if len(countries) == 1:
            written += conn.execute("UPDATE core.teams SET country_code = %s, updated_at = now() WHERE id = %s", (countries.pop(), team)).rowcount
    return written


def reconcile_teams(conn, *, calc_conn=None):
    """A UEFA-only club that a PitchAPI team now names exactly (same country, unique) is
    merged into it: its UEFA id and ranking rows move, the UEFA-only team goes."""
    from .identity import _existing_mig188_team_tables, _mig188_match_slices_for_teams

    club_countries(conn)
    mig188_tables = _existing_mig188_team_tables(conn)
    compact_mig188 = [t for t in mig188_tables if t != "match_actions"]
    merged = 0
    merged_tids: list[int] = []
    dirty_eds: set[int] = set()
    for team, name, country in conn.execute(
        """SELECT t.id, t.name, t.country_code FROM core.teams t
           WHERE EXISTS (SELECT 1 FROM core.provider_ids p WHERE p.entity_type='team' AND p.entity_id=t.id AND p.provider='uefa')
             AND NOT EXISTS (SELECT 1 FROM core.provider_ids p WHERE p.entity_type='team' AND p.entity_id=t.id AND p.provider<>'uefa')"""
    ).fetchall():
        # Every spelling the UEFA rows gave this club: its display name ("Paris") and its
        # official one ("Paris Saint-Germain").
        spellings = {normalize(name)} | {
            n for (n,) in conn.execute(
                f"SELECT n.normalized FROM core.entity_names n WHERE n.entity_type='team' AND n.entity_id=%s AND NOT ({RANKING_SPELLING})", (team,)
            ).fetchall()
        }
        found = set()
        for spelling in spellings - {""}:
            found |= _candidates(conn, country, spelling)
        targets = {
            t for t in found
            if t != team and conn.execute(
                "SELECT 1 FROM core.provider_ids WHERE entity_type='team' AND provider='pitchapi' AND entity_id=%s", (t,)
            ).fetchone()
            and not conn.execute(
                "SELECT 1 FROM core.provider_ids WHERE entity_type='team' AND provider='uefa' AND entity_id=%s", (t,)
            ).fetchone()
        }
        if len(targets) != 1:
            continue
        target = targets.pop()
        for (ed_id,) in conn.execute(
            """SELECT DISTINCT competition_season_id FROM core.matches
               WHERE (home_team_id=%s OR away_team_id=%s) AND competition_season_id IS NOT NULL
               UNION
               SELECT DISTINCT competition_season_id FROM core.team_seasons
               WHERE team_id=%s AND competition_season_id IS NOT NULL""",
            (team, team, team),
        ).fetchall():
            dirty_eds.add(int(ed_id))
        # PN-73 + P1-9 + R2-P1-9: Lock affected core.matches ascending FOR NO KEY UPDATE, then repoint
        # Migration-188 per-match team references ONLY where target participates in core.matches!
        if mig188_tables:
            ma_slices = _mig188_match_slices_for_teams(conn, [team], compact_mig188) if "match_actions" in mig188_tables else {}
            mig_lock_mids: set[int] = {int(m) for ms in ma_slices.values() for m in ms}
            for tbl in compact_mig188:
                for (lm_id,) in conn.execute(
                    f"""SELECT DISTINCT x.match_id
                        FROM core.{tbl} x
                        JOIN core.matches m ON m.season_id = x.season_id AND m.id = x.match_id
                        WHERE x.team_id=%s AND %s IN (m.home_team_id, m.away_team_id)""",
                    (team, target),
                ).fetchall():
                    mig_lock_mids.add(int(lm_id))
            if mig_lock_mids:
                locked_mids = sorted(mig_lock_mids)
                conn.execute(
                    "SELECT id FROM core.matches WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE",
                    (locked_mids,),
                )
                for tbl in compact_mig188:
                    conn.execute(
                        f"""UPDATE core.{tbl} x SET team_id=%s
                            FROM core.matches m
                            WHERE x.season_id = m.season_id AND x.match_id = m.id
                              AND x.match_id = ANY(%s)
                              AND x.team_id=%s AND %s IN (m.home_team_id, m.away_team_id)""",
                        (target, locked_mids, team, target),
                    )
                for sid, mids in ma_slices.items():
                    conn.execute(
                        """UPDATE core.match_actions x SET team_id=%s
                           FROM core.matches m
                           WHERE x.season_id = m.season_id AND x.match_id = m.id
                             AND x.season_id=%s AND x.match_id=ANY(%s) AND x.team_id=%s
                             AND %s IN (m.home_team_id, m.away_team_id)""",
                        (target, sid, mids, team, target),
                    )
        conn.execute("UPDATE core.ranking_rows SET team_id=%s WHERE team_id=%s", (target, team))
        conn.execute("UPDATE core.provider_ids SET entity_id=%s WHERE entity_type='team' AND entity_id=%s", (target, team))
        conn.execute(
            """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, valid_from, valid_to, source)
               SELECT entity_type, %s, name, normalized, kind, valid_from, valid_to, source FROM core.entity_names
               WHERE entity_type='team' AND entity_id=%s ON CONFLICT DO NOTHING""",
            (target, team),
        )
        conn.execute("DELETE FROM core.entity_names WHERE entity_type='team' AND entity_id=%s", (team,))
        # A pointer to the team it is, never a removal (094, identity.py).
        conn.execute("UPDATE core.teams SET merged_into=%s, updated_at=now() WHERE id=%s OR merged_into=%s", (target, team, team))
        try:
            from ..panna import reep as _reep_mod
        except ImportError:
            _reep_mod = None
        _rebind_reep = getattr(_reep_mod, "rebind_reep_links_on_merge", None) if _reep_mod is not None else None
        if _rebind_reep is not None:
            _rebind_reep(conn, "team", int(team), int(target), reason="uefa_team_merged")
        merged_tids.append(int(team))
        merged += 1
    # R2-P0-2: Queue ONLY modern rebuild-safe editions so calculator never wipes <2021/archive/partial standings!
    if dirty_eds and conn.execute("SELECT to_regclass('ops.dirty_scopes') IS NOT NULL").fetchone()[0]:
        from ..panna.reconcile import filter_safe_rebuild_editions

        safe_dirty_eds = filter_safe_rebuild_editions(conn, dirty_eds, agg_conn=calc_conn)
        if safe_dirty_eds:
            conn.execute(
                """INSERT INTO ops.dirty_scopes(scope_kind, player_id, team_id, competition_season_id)
                   SELECT 'competition_season'::ops.scope_kind, NULL::integer, NULL::integer, e
                   FROM unnest(%s::integer[]) AS e
                   ON CONFLICT (scope_kind, player_id, team_id, competition_season_id, cohort_id) DO UPDATE
                   SET revision = ops.dirty_scopes.revision + 1, queued_at = now()""",
                (sorted(safe_dirty_eds),),
            )
    # P0-8: Never commit agg.* deletions on a separate calc_conn while `conn` holds an uncommitted tx!
    import psycopg as _pg
    if calc_conn is not None and merged_tids and conn.info.transaction_status == _pg.pq.TransactionStatus.IDLE:
        from ..panna.reconcile import purge_merged_team_agg

        purge_merged_team_agg(conn, calc_conn, team_ids=merged_tids, dry_run=False, rebuild_historical=False)
    return merged
