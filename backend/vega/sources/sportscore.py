"""Official league tables of SportScore (sportscore.com widget), as main's
/api/standings source (frontend/src/services/sportscore-standings.js).

SportScore gives the current table of a competition, without a season, and names without ids.
A response replaces the current edition's official table only when it is a whole table of that
edition (docs/calculs/09-audit-2026-11/FAILURE_MODES_SPORTSCORE.md §2): every row valid, every name
designating one team of the edition, no club repeated, no position shared between clubs of
different points, the edition's own results consistent with it (every club with a counted result
there, and organiser corroboration if every club is ahead of the matches kicked off), every club
and every table of the accepted observation still there with what was known of it (a single table
may split exhaustively, and explicit retirement is reviewed in RETIRED_TABLES), every table's
clubs too (a group keeps its clubs; a ranking across groups may change members but never shrinks,
unless a row is reviewed out in RETIRED_ROWS), and no club's played count going down unless the
results attest it. Anything else is refused with its code: the scope fails (sources.run_due), the accepted
table keeps its rows and its date, and the scope is tried again at the content or transport cadence. A name of a club
of the previous or next edition is wrong-season evidence (WRONG_EDITION); a name nothing
designates is missing evidence (UNMATCHED_TEAMS). No row is ever given to a team by elimination.
The first table also needs the league roster or positive evidence of the native group phase.
The writer reads and replaces SportScore's rows without a stage only (OWN).

Each accepted row keeps its basis: the club's results Vega counted when it was observed
(core.table_results, migration 138). api.standings serves SportScore's table, and no other
provider's, until the current results supersede it and a current, adequately covered
Vega table is ready (migration 150). A valid repeat advances the observation time when
the table still qualifies, including a fresh organiser proof for a short Swedish calendar.
"""

from collections import Counter, defaultdict
from datetime import timedelta
import json
import re
import unicodedata
from functools import partial
from urllib.parse import urlencode

from ..models import _is_league
from . import SourceError, _TRANSLITERATE, lock_scope, normalize

URL = "https://sportscore.com/api/widget/standings/"
PERIOD = timedelta(hours=2)
ATOMIC_RUN_STATUS = True

# dashboard/frontend/src/services/sportscore-standings.js (main); a drift test compares them.
LEAGUES = {
    "l_0275VP": "french-ligue-2",
    "l_0aEfof": "united-arab-emirates-adnoc-pro-league",
    "l_0ahLw8": "english-football-league-one",
    "l_0ALvwF": "italian-serie-a",
    "l_0bfbkO": "uefa-champions-league",
    "l_0eg6C9": "united-states-major-league-soccer",
    "l_0ErfuF": "spanish-la-liga",
    "l_0F4I4F": "czech-chance-liga",
    "l_0jy5yE": "italian-serie-b",
    "l_0kSJLz": "romanian-super-liga",
    "l_0Lpz1f": "saudi-professional-league",
    "l_0S1uaf": "turkish-super-league",
    "l_0uqFK8": "norwegian-eliteserien",
    "l_16Sq13": "israel-premier-league",
    "l_1BFfna": "turkish-first-league",
    "l_1D8Xrl": "brazilian-serie-a",
    "l_1dmt9H": "ligapro-serie-a",
    "l_1eJSA7": "ireland-premier-division",
    "l_1Isor4": "bundesliga",
    "l_1LMdEO": "scottish-premiership",
    "l_1pQOHK": "belgian-challenger-pro-league",
    "l_1TTHxD": "iceland-besta-deild-karla",
    "l_1W6idJ": "english-football-league-two",
    "l_1XLtP0": "fifa-world-cup",
    "l_1xXulJ": "categoria-primera-a",
    "l_214sqK": "pko-bank-polski-ekstraklasa",
    "l_2L6d1F": "belgian-pro-league",
    "l_2Mh0jT": "russian-premier-league",
    "l_2tFk9k": "croatian-football-league",
    "l_2WZ2tt": "uefa-europa-conference-league",
    "l_2xBPKk": "serbian-mozzart-bet-superliga",
    "l_38d9HA": "uefa-europa-league",
    "l_3Ci5Cg": "finnish-veikkausliiga",
    "l_3FJFUl": "french-ligue-1",
    "l_3hvsne": "german-bundesliga-2",
    "l_3kyHLd": "spanish-segunda-division",
    "l_3qUkB8": "brazilian-serie-b",
    "l_3UiOcj": "canadian-premier-league",
    "l_3v84VE": "mexico-liga-mx",
    "l_3wr44B": "qatar-stars-league",
    "l_3xwVF2": "greek-super-league",
    "l_3yVUAO": "usl-championship",
    "l_3zsMpo": "austrian-bundesliga",
    "l_45VZuL": "argentine-division-1",
    "l_47077Y": "german-3liga",
    "l_49KZaB": "netherlands-eerste-divisie",
    "l_49Zmno": "danish-superliga",
    "l_4auCPk": "switzerland-challenge-league",
    "l_4d6Bwl": "switzerland-super-league",
    "l_4DWyTT": "english-football-league-championship",
    "l_4H43wr": "netherlands-eredivisie",
    "l_4MPd7x": "australia-a-league",
    "l_4MU9Yh": "slovak-nike-liga",
    "l_4QexZg": "portuguese-primera-liga",
    "l_4V6jPs": "brazilian-campeonato-paulista-a1",
    "l_4WFCIZ": "english-premier-league",
}

# Tables of an accepted observation that a later response may leave out (§2.1, rule 13b), written
# here once reviewed: {(LEAGUES key, season label, table name): "reviewer, date: reason"}. Without an
# entry, a table that disappears while the edition's other tables remain refuses the response, even
# when its clubs all appear elsewhere (the World Cup's ranking of third-placed teams). The pattern of
# snapshot.RETRACTIONS.
RETIRED_TABLES = {}
# Rows a later response may leave out of a table that stays (§2.1, rule 13c), once reviewed:
# {(LEAGUES key, season label, table name, the club's public id): "reviewer, date: reason"}. An
# entry lets that club leave that table of that edition, and nothing else. A refusal's detail names
# the key to review.
RETIRED_ROWS = {}
# A widget answer larger than this is not a league table (it was cut silently before).
MAX_TABLES, MAX_ROWS = 30, 100
# Stored column -> widget key. A row without its rank, matches or points is no standings row;
# the other numbers may be unknown, until they have been known once (MISSING_FIELD).
FIELDS = {"position": "pos", "played": "p", "won": "w", "drawn": "d", "lost": "l",
          "goals_for": "gf", "goals_against": "ga", "points": "pts"}
REQUIRED = ("position", "played", "points")
COLUMNS = ("group_name", "team_id", *FIELDS)
MANAGED_STAGES = frozenset({"regular", "playoffs", "apertura", "clausura"})
# The writer's own rows of an edition: SportScore's single-phase rows (stage IS NULL) and
# verified multi-phase stages (regular / playoffs / apertura / clausura). Rows of another
# provider or of any unmanaged stage are neither read, replaced nor dated here (§2.2).
OWN = "competition_season_id = %s AND source = 'sportscore' AND (stage IS NULL OR stage IN ('regular', 'playoffs', 'apertura', 'clausura'))"
# The counts of a row, never negative; in core.table_results' order, the basis: what Vega counted
# of a club when its row was observed.
RESULTS = ("played", "won", "drawn", "lost", "goals_for", "goals_against")
OUTCOMES = ("won", "drawn", "lost")
NO_RESULT = (0,) * len(RESULTS)
# Not every club can be this far ahead of the matches the edition has kicked off for it: last
# season's final table seen at the next season's start is about thirty ahead, and four leaves
# room for fixtures our calendar lacks (§2.1, rule 11).
SLACK = 4
# The Allsvenskan site uses this season-specific table. Its recent form identifies the
# competition and edition. Read it only when the Swedish primary calendar is too short.
ALLSVENSKAN = "l_1XsMdH"
ALLSVENSKAN_URL = "https://gql.sportomedia.se/graphql"
ALLSVENSKAN_QUERY = """query VerifySeason($year: Int!) {
  standingsForLeague(configLeagueName: "allsvenskan", configSeasonStartYear: $year, type: "total") {
    standings { teamName teamId stats { name value } form { configLeagueName configSeasonStartYear } }
  }
}"""
ALLSVENSKAN_FIELDS = ("gp", "w", "t", "l", "gf", "ga")
# The organiser calls IF Brommapojkarna "BP". Bind that abbreviation to its organiser ID.
ALLSVENSKAN_BP = 25591
PROOF_TTL = PERIOD + timedelta(minutes=5)
_allsvenskan_proof = None
# Captured native schedules of the 2026/27 league phases. Other editions need their own evidence.
UEFA_LEAGUE_PHASES = {"l_0bfbkO": 8, "l_38d9HA": 8, "l_2WZ2tt": 6}
UEFA_LEAGUE_SEASON = "2026/2027"
# Domestic leagues organised into named conferences whose native fixtures carry no m.group_name.
# First-observation admission requires exact disjoint coverage of the league's roster (>= 4 clubs/conference).
CONFERENCE_LEAGUES = {"l_0eg6C9": 2, "l_3yVUAO": 2}
CONTENT_REFUSALS = frozenset({
    "UNEXPECTED_RESPONSE", "INVALID_ROW", "EMPTY_TABLE", "DUPLICATE_GROUP", "DUPLICATE_POSITION",
    "DUPLICATE_ROW", "WRONG_EDITION", "UNMATCHED_TEAMS", "UNVERIFIED_EDITION", "INCOMPLETE_TABLE",
    "UNVERIFIED_TABLE", "MISSING_FIELD", "PLAYED_DECREASED",
})
# The matches of rounds Vega's table counts that the edition has kicked off by an instant, per club.
KICKED_OFF = """SELECT x.team_id, count(*) FROM core.matches m LEFT JOIN core.rounds r ON r.id = m.round_id
  CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) AS x(team_id)
  WHERE m.competition_season_id = %s AND m.kickoff_at <= %s AND m.status <> 'canceled' AND x.team_id IS NOT NULL
    AND coalesce(r.stage, 'regular') IN ('regular', 'group')
  GROUP BY x.team_id"""
# Same check including split/playoff rounds for multi-phase editions carrying stage='playoffs' rows (GH #440 P1 #4).
KICKED_OFF_WITH_PLAYOFFS = """SELECT x.team_id, count(*) FROM core.matches m LEFT JOIN core.rounds r ON r.id = m.round_id
  CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) AS x(team_id)
  WHERE m.competition_season_id = %s AND m.kickoff_at <= %s AND m.status <> 'canceled' AND x.team_id IS NOT NULL
    AND coalesce(r.stage, 'regular') IN ('regular', 'group', 'playoff')
  GROUP BY x.team_id"""
# A row stored before 138 has no basis: it is behind once a counted match finished after it.
# api.standings applies the same rule to such rows.
FINISHED_SINCE = """SELECT EXISTS (
  SELECT 1 FROM core.matches m LEFT JOIN core.rounds r ON r.id = m.round_id
  WHERE m.competition_season_id = %s AND m.first_finished_at > %s AND m.status = 'finished'
    AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL AND coalesce(r.stage, 'regular') IN ('regular', 'group'))"""


def scopes(now):
    return {f"standings:{key}": PERIOD for key in LEAGUES}


def retry_after(code, period, transient):
    return period if code in CONTENT_REFUSALS else min(period, transient)


def _number(row, key, where):
    """A widget number: None when absent, an int when it is one (an integral float too)."""
    value = row.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (isinstance(value, float) and not value.is_integer()):
        raise SourceError("INVALID_ROW", f"{where}: {key}={value!r}")
    return int(value)


def parse(payload, slug):
    """[(group name or None, [row dict])] of a widget response, its empty tables left out;
    SourceError when it is not one: every row named, ranked, with its matches and points."""
    if not isinstance(payload, dict) or payload.get("sport") != "football" or payload.get("competition_slug") != slug \
            or not isinstance(payload.get("tables"), list):
        raise SourceError("UNEXPECTED_RESPONSE")
    if len(payload["tables"]) > MAX_TABLES:
        raise SourceError("INVALID_ROW", f"{len(payload['tables'])} tables")
    tables = []
    for number, table in enumerate(payload["tables"], 1):
        raw = table.get("rows") if isinstance(table, dict) else None
        if not isinstance(table, dict) or not isinstance(raw if raw is not None else [], list):
            raise SourceError("INVALID_ROW", f"table {number} is not a table")
        if len(raw or []) > MAX_ROWS:
            raise SourceError("INVALID_ROW", f"table {number}: {len(raw)} rows")
        rows = []
        for place, row in enumerate(raw or [], 1):
            where = f"table {number} row {place}"
            if not isinstance(row, dict) or not isinstance(row.get("team"), str) or not normalize(row["team"]):
                raise SourceError("INVALID_ROW", f"{where}: no team")
            parsed = {"name": row["team"].strip(), **{field: _number(row, key, where) for field, key in FIELDS.items()}}
            promo = row.get("promo_name").strip() if isinstance(row.get("promo_name"), str) else ""
            if promo:
                parsed["promo_name"] = promo
            unknown = [FIELDS[f] for f in REQUIRED if parsed[f] is None]
            if unknown or parsed["position"] < 1 or any(parsed[f] is not None and parsed[f] < 0 for f in RESULTS):
                raise SourceError("INVALID_ROW", f"{where} ({parsed['name']}): " + (f"no {', '.join(unknown)}" if unknown else "negative value"))
            rows.append(parsed)
        if rows:
            group = table.get("group").strip() if isinstance(table.get("group"), str) else ""
            tables.append((group or None, rows))
    return tables


def _canonical_split_group(promo):
    """Canonicalize SportScore's promo_name spelling variants ('Relegation Playoffs' -> 'Relegation Play-offs')."""
    text = re.sub(r"\s+", " ", (promo or "").strip())
    if not text:
        return ""
    return re.sub(r"\bplayoffs\b", "Play-offs", text, flags=re.IGNORECASE)


def _unpack_table(entry):
    """Normalize a legacy (group, rows) 2-tuple or resolved (stage, group, rows) 3-tuple."""
    return entry if len(entry) == 3 else (None, entry[0], entry[1])


def _slot_key(stage, group, keep_groups):
    """Row-map table slot: str|None for single-phase tables (legacy contract), (stage, group) for multi-phase."""
    if stage is not None:
        return (stage, group)
    return group if keep_groups else None


def _split_slot(slot):
    """Unpack a row-map table slot back into (stage, group_name)."""
    return slot if isinstance(slot, tuple) else (None, slot)


def _edition_finished_matches(conn, edition):
    """Chronological finished scored matches of `edition`: [(ts, home_id, away_id, home_score, away_score)]."""
    return conn.execute(
        """SELECT coalesce(m.kickoff_at, m.match_date::timestamptz) AS ts,
                  m.home_team_id, m.away_team_id, m.home_score, m.away_score
           FROM core.matches m
           WHERE m.competition_season_id = %s AND m.status = 'finished'
             AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
           ORDER BY coalesce(m.kickoff_at, m.match_date::timestamptz), m.id""",
        (edition,),
    ).fetchall()


def _tally_matches(matches, limits, *, min_ts=None, skip_first=None):
    """Compute {team_id: (p, w, d, l, gf, ga, pts)} for each club's first `limits[tid]` matches
    (optionally filtering `ts >= min_ts` or skipping each club's first `skip_first[tid]` matches)."""
    counts = {tid: [0, 0, 0, 0, 0, 0, 0] for tid in limits}
    seen = defaultdict(int)
    for ts, h, a, sh, sa in matches:
        for tid, gf, ga in ((h, sh, sa), (a, sa, sh)):
            if tid not in counts:
                continue
            seen[tid] += 1
            if skip_first is not None and seen[tid] <= skip_first.get(tid, 0):
                continue
            if min_ts is not None and ts < min_ts:
                continue
            st = counts[tid]
            if st[0] >= limits[tid]:
                continue
            st[0] += 1
            st[4] += gf
            st[5] += ga
            if gf > ga:
                st[1] += 1
                st[6] += 3
            elif gf == ga:
                st[2] += 1
                st[6] += 1
            else:
                st[3] += 1
    return {tid: tuple(st) for tid, st in counts.items()}


def _row_matches_stats(row, stats):
    p, w, d, l, gf, ga, pts = stats
    if p != row["played"] or pts != row["points"]:
        return False
    pairs = (("won", w), ("drawn", d), ("lost", l), ("goals_for", gf), ("goals_against", ga))
    return all(row[f] is None or row[f] == val for f, val in pairs)


def _verify_clausura_rows(matches, teams, ap_rows, cl_rows):
    """Positively verify Clausura rows against post-Apertura finished matches in `core.matches`
    (GH #440 P0 #3 & P1 #6): prevents any arbitrary second unnamed full table from being stored as clausura."""
    nonzero = [r for r in cl_rows if r["played"] > 0]
    if not nonzero:
        # Pre-MD1 empty Clausura table: all clubs must be clean zero rows.
        return all(
            all(r[f] in (None, 0) for f in ("played", "won", "drawn", "lost", "goals_for", "goals_against", "points"))
            for r in cl_rows
        )

    # 1) Total finished matches per club must support both Apertura + Clausura played counts (>= 75% of nonzero clubs).
    total_played = Counter()
    per_team_ts = defaultdict(list)
    for ts, h, a, _, _ in matches:
        total_played[h] += 1
        total_played[a] += 1
        per_team_ts[h].append(ts)
        per_team_ts[a].append(ts)

    ap_limits = {teams[r["name"]]: r["played"] for r in ap_rows}
    cl_limits = {teams[r["name"]]: r["played"] for r in cl_rows}
    enough_total = sum(1 for r in nonzero if total_played[teams[r["name"]]] >= ap_limits[teams[r["name"]]] + r["played"])
    min_cl_hits = max(2, (len(nonzero) * 3 + 3) // 4)
    if enough_total < min_cl_hits:
        return False

    # 2) Locate Clausura kickoff boundary using bottom-half Apertura clubs (which played zero Apertura playoff matches),
    #    falling back to per-club skip_first if all clubs qualified.
    sorted_ap = sorted(ap_rows, key=lambda r: r["position"])
    bottom_half = sorted_ap[len(sorted_ap) // 2:]
    cl_starts = []
    for r in bottom_half:
        tid = teams[r["name"]]
        ap_p = ap_limits[tid]
        if len(per_team_ts[tid]) > ap_p:
            cl_starts.append(per_team_ts[tid][ap_p])
    candidates = []
    if cl_starts:
        candidates.append(_tally_matches(matches, cl_limits, min_ts=min(cl_starts)))
    candidates.append(_tally_matches(matches, cl_limits, skip_first=ap_limits))

    best = max(
        sum(1 for r in nonzero if _row_matches_stats(r, comp[teams[r["name"]]]))
        for comp in candidates
    )
    return best >= min_cl_hits


def resolve_phases(tables, *, conn=None, edition=None, teams=None):
    """Resolve provable multi-phase split or Apertura/Clausura tables into [(stage, group, rows)].

    - Single-phase responses (1 table or distinct non-empty groups) stay [(None, group, rows)].
    - Path A (European split leagues: Veikkausliiga, Besta deild, Belgian Pro, etc.):
      One full-roster unnamed base table whose `promo_name` bands match every remaining unnamed
      sub-table 1-to-1 -> [('regular', None, base)] + [('playoffs', canonical_band, sub)...].
    - Path B (Split-calendar Apertura/Clausura leagues: Primera A Colombia):
      Two equal full-roster unnamed tables (+ optional distinct named post-season groups),
      uniquely matched chronologically against `core.matches` first-P finished matches ->
      [('apertura', None, h1), ('clausura', None, h2), ('playoffs', group, ...)].
    - Unprovable unnamed duplicate tables stay (None, None, rows) so `check()` refuses DUPLICATE_GROUP.
    """
    norm = [_unpack_table(entry) for entry in tables]
    if len(norm) <= 1 or len({(stage, group) for stage, group, _ in norm}) == len(norm):
        return norm

    unnamed = [(idx, rows) for idx, (stage, group, rows) in enumerate(norm) if stage is None and group is None]
    named = [(idx, stage, group, rows) for idx, (stage, group, rows) in enumerate(norm) if not (stage is None and group is None)]
    # Named tables (if any) must already have distinct (stage, group) keys.
    if len({(st, g) for _, st, g, _ in named}) != len(named):
        return norm
    if len(unnamed) < 2:
        return norm

    # Path A: 1 full-roster base table + >=2 disjoint unnamed sub-tables matching base promo_name bands 1-to-1.
    max_n = max(len(rows) for _, rows in unnamed)
    bases = [(idx, rows) for idx, rows in unnamed if len(rows) == max_n]
    subs = [(idx, rows) for idx, rows in unnamed if len(rows) < max_n]
    if len(bases) == 1 and len(subs) >= 2 and not named:
        base_rows = bases[0][1]
        base_keys = [normalize(r["name"]) for r in base_rows]
        base_set = set(base_keys)
        if len(base_set) == len(base_rows):
            sub_sets = [{normalize(r["name"]) for r in sub_rows} for _, sub_rows in subs]
            all_sub_union = set().union(*sub_sets) if sub_sets else set()
            if (
                all(len(s) == len(sub_rows) and s.issubset(base_set) for s, (_, sub_rows) in zip(sub_sets, subs))
                and sum(len(s) for s in sub_sets) == len(all_sub_union)
            ):
                promo_bands = defaultdict(set)
                for row in base_rows:
                    band = _canonical_split_group(row.get("promo_name", ""))
                    if band:
                        promo_bands[band].add(normalize(row["name"]))
                claimed = set()
                matched = []
                ok = True
                for (_, sub_rows), sub_set in zip(subs, sub_sets):
                    hits = [band for band, members in promo_bands.items() if members == sub_set]
                    if len(hits) != 1 or hits[0] in claimed:
                        ok = False
                        break
                    claimed.add(hits[0])
                    matched.append(("playoffs", hits[0], sub_rows))
                if ok and len(matched) == len(subs):
                    return [("regular", None, base_rows), *matched]

    # Path B: 2 equal full-roster unnamed half-season tables (+ optional named post-season groups),
    # verified chronologically against core.matches (requires linked teams + DB connection).
    if len(unnamed) == 2 and conn is not None and edition is not None and teams is not None:
        u0_rows, u1_rows = unnamed[0][1], unnamed[1][1]
        if len(u0_rows) == len(u1_rows) >= 4:
            roster0 = {teams[r["name"]] for r in u0_rows}
            roster1 = {teams[r["name"]] for r in u1_rows}
            named_ok = all(
                st is None and g is not None and {teams[r["name"]] for r in n_rows}.issubset(roster0)
                for _, st, g, n_rows in named
            )
            if (
                len(roster0) == len(u0_rows)
                and roster0 == roster1
                and named_ok
                and (all(r["played"] > 0 for r in u0_rows) or all(r["played"] > 0 for r in u1_rows))
            ):
                matches = _edition_finished_matches(conn, edition)
                limits0 = {teams[r["name"]]: r["played"] for r in u0_rows}
                limits1 = {teams[r["name"]]: r["played"] for r in u1_rows}
                h1_0 = _tally_matches(matches, limits0)
                h1_1 = _tally_matches(matches, limits1) if limits1 != limits0 else h1_0

                def h1_score(rows, computed):
                    if not all(row["played"] > 0 for row in rows):
                        return 0
                    return sum(1 for row in rows if _row_matches_stats(row, computed[teams[row["name"]]]))

                s0, s1 = h1_score(u0_rows, h1_0), h1_score(u1_rows, h1_1)
                n_clubs = len(u0_rows)
                min_hits = max(3, (n_clubs * 3 + 3) // 4)
                min_margin = max(2, n_clubs // 4)
                if max(s0, s1) >= min_hits and abs(s0 - s1) >= min_margin:
                    apertura_rows, clausura_rows = (u0_rows, u1_rows) if s0 > s1 else (u1_rows, u0_rows)
                    if _verify_clausura_rows(matches, teams, apertura_rows, clausura_rows):
                        return [
                            ("apertura", None, apertura_rows),
                            ("clausura", None, clausura_rows),
                            *[("playoffs", g, n_rows) for _, _, g, n_rows in named],
                        ]

    return norm


def check(tables):
    """The response's own coherence, before any name is read (§2.1); SourceError otherwise."""
    if not tables:
        raise SourceError("EMPTY_TABLE", "no row")
    unpacked = [_unpack_table(entry) for entry in tables]
    keys = [(stage, group) for stage, group, _ in unpacked]
    if len(unpacked) > 1 and len(set(keys)) != len(keys):
        # Tables without a name are phases the source does not tell apart (FAILURE_MODES.md §43.1):
        # never named by Vega without provenance, never merged.
        if keys.count((None, None)) > 1:
            raise SourceError("DUPLICATE_GROUP", f"{keys.count((None, None))} tables without a name: phases the source does not name")
        dup = next(k for k in keys if keys.count(k) > 1)
        raise SourceError("DUPLICATE_GROUP", "two tables named " + repr(dup[1] if dup[0] is None else f"{dup[0]} / {dup[1]}"))
    stage_counts = Counter(stage for stage, _, _ in unpacked)
    for stage, group, rows in unpacked:
        label = (f"{stage} / {group}" if stage and group else group or stage or "the table")
        seen, ranks = set(), {}
        for row in rows:
            outcomes = [row[field] for field in OUTCOMES if row[field] is not None]
            total = sum(outcomes)
            if total > row["played"] or (len(outcomes) == len(OUTCOMES) and total != row["played"]):
                raise SourceError("INVALID_ROW", f"{label}: {row['name']}: {total} reported results for {row['played']} matches")
            key = normalize(row["name"])
            if key in seen:
                raise SourceError("DUPLICATE_ROW", f"{row['name']} twice in {label}")
            seen.add(key)
            ranks.setdefault(row["position"], []).append(row)
        # Clubs sharing a rank have equal points: the one invariant of every ranking; no
        # tie-break order (difference, goals, head to head) is assumed.
        for position, tied in ranks.items():
            if len({r["points"] for r in tied}) > 1:
                raise SourceError("DUPLICATE_POSITION",
                                  f"position {position} of {label}: {', '.join(r['name'] for r in tied)}, with different points")
        # Tables of a split may continue one numbering (7-12): a single ungrouped table in its stage holds all its ranks.
        if stage_counts[stage] == 1 and group is None and max(ranks) > len(rows):
            raise SourceError("INCOMPLETE_TABLE", f"position {max(ranks)} in a table of {len(rows)} rows")


# Pairs confirmed by the clubs or organisers, bound to the current PitchAPI identity
# and its canonical name. "B" and "U23" do not imply equivalence for other clubs.
REVIEWED_SPELLINGS = {
    # https://www.kaagent.be/nl/nieuws/07-08-2025/jong-kaa-gent-begint-aan-competitie
    # https://sportscore.com/football/team/gent-b/k82rekh3o61repz/
    ("t_1ekXAt", "gentu23"): ("Gent B",),
    # https://www.krcgenk.be/nl/nieuws/5167/maandag-eerste-training-jong-genk
    ("t_48QCy0", "genku23"): ("Jong Genk",),
    # https://rccelta.es/app/uploads/2024/10/RCCelta_CCAA_T23-24_definitiva.pdf
    ("t_4YXkkv", "celtafortuna"): ("Celta Vigo B",),
    # https://liga1.pe/bienvenidos-alianza-udh-y-juan-pablo-ii/
    ("t_1XzLP9", "juanpabloiicollege"): ("Juan Pablo II",),
    # Verified SportScore spellings (GH #432 / VI-223 audit): Brasileirão Serie B, Qatar Stars League, Eerste Divisie.
    ("t_2DbKZ4", "athleticclubmg"): ("Athletic Club",),
    ("t_3rDvcL", "crb"): ("CRB AL",),
    ("t_4AU94D", "alahli"): ("Al-Ahli Sports Club(Qatar)",),
    ("t_1F6pOH", "qatarsc"): ("Qatar Sports Club",),
    ("t_0y7ALv", "ajaxii"): ("Ajax Amsterdam U21",),
    ("t_4KzYeQ", "azii"): ("AZ Alkmaar Youth",),
    ("t_3aIN36", "psvii"): ("Jong PSV Eindhoven Youth",),
    ("t_0euF44", "utrechtii"): ("FC Utrecht Youth",),
    ("t_0bRDMy", "toposs"): ("FC Oss",),
    ("t_4Q3nr6", "mvv"): ("MVV Maastricht",),
    # Verified SportScore spellings (GH #440 / VI-226): Veikkausliiga & Categoría Primera A Colombia.
    ("t_0ZBu62", "turunpalloseura"): ("TPS Turku",),
    ("t_0dvYbV", "kuopionpalloseura"): ("KuPs",),
    ("t_4ZLBuu", "helsinginjalkapalloklubi"): ("HJK Helsinki",),
    ("t_0QtHWr", "deportivoindependientemedellin"): ("Dep.Independiente Medellin",),
    ("t_1WFtlA", "asociaciondeportivocali"): ("Deportivo Cali",),
    ("t_1oYsOc", "adpasto"): ("Deportivo Pasto",),
    ("t_23WHUQ", "deportivopereirafc"): ("Deportivo Pereira",),
    ("t_2e5O8D", "cdpopularjuniorfcsa"): ("Atletico Junior Barranquilla",),
    ("t_3idn4G", "oncecaldassa"): ("Deportiva Once Caldas",),
    ("t_4OJwSC", "clubindependientesantafe"): ("Independiente Santa Fe",),
    ("t_4aSn3l", "clubatleticonacionalsa"): ("Atletico Nacional Medellin",),
}
BRANDED_RESERVES = {"celtafortuna": "reserve-b"}
AGE_GROUP = re.compile(r"\b(?:u(?:nder)?|sub)[ -]*(\d{1,2})s?\b")
SIDE_SUFFIXES = {"b": "reserve-b", "ii": "reserve-b", "c": "reserve-c", "iii": "reserve-c", "iv": "reserve-d",
                 "reserves": "reserve-b", "reserve": "reserve-b", "reserva": "reserve-b", "amateure": "reserve-b",
                 "youth": "youth", "academy": "academy", "juvenil": "youth", "primavera": "primavera"}
CLUB_SUFFIXES = frozenset({"fc", "cf", "sc", "ac", "afc", "fk", "sk", "sv"})
WOMEN_MARKER = r"\b(?:women(?:'?s)?|ladies|feminin[aeo]?s?|femenin[ao]s?|femminil[ei]|frauen|fem|dames)\b|\(\s*[wf]\s*\)|\[\s*[wf]\s*\]"
MEN_MARKER = r"\b(?:men(?:'?s)?|herren|masculin[aeo]?s?|hommes)\b|\(\s*m\s*\)|\[\s*m\s*\]"
SEX_MARKERS = re.compile(f"(?P<women>{WOMEN_MARKER})|(?P<men>{MEN_MARKER})")
AMBIGUOUS_WFC = re.compile(r"\bw\.?f\.?c\b", re.IGNORECASE)


_PLACEHOLDER_PREFIX = re.compile(r"^(?:winner|loser|tbd|tbc|bye)\b", re.IGNORECASE)


def _is_bracket_placeholder(name, peer_names=None):
    """Knockout bracket placeholders inserted into core.team_seasons by PitchAPI
    (e.g. 'Winner QF 1', 'Seattle Sounders FC/Real Salt Lake', 'LAFC/TBD',
    'Italy/Northern Ireland/Wales/Bosnia'), never real clubs like 'FK Bodø/Glimt',
    'FC Biel/Bienne', or 'B/93'.

    When `peer_names` (normalized names of other non-slash teams in the same edition)
    is supplied, a slash-separated name is classified as a placeholder only if any part
    starts with a placeholder token or matches a real club in the same edition.
    """
    text = (name or "").strip()
    if not text:
        return False
    if _PLACEHOLDER_PREFIX.match(text):
        return True
    if "/" not in text:
        return False
    parts = [part.strip() for part in text.split("/")]
    if len(parts) < 2 or any(not part for part in parts):
        return False
    if any(_PLACEHOLDER_PREFIX.match(part) for part in parts):
        return True
    norm_parts = [normalize(part) for part in parts]
    if any(len(part) < 2 for part in norm_parts):
        return False
    if peer_names is not None:
        return any(
            part in peer_names
            or (len(part) >= 5 and any(peer.startswith(part) or part.startswith(peer) for peer in peer_names))
            for part in norm_parts
        )
    # Without edition peer context, require every slash-separated side to be a multi-word club name
    # (excludes single-word city/club slashes like 'FK Bodø/Glimt', 'Bodo/Glimt', 'FC Biel/Bienne', 'B/93').
    return all(len(re.findall(r"[a-zA-Z0-9]+", _ascii(part))) >= 2 for part in parts)


def _placeholder_teams(conn, edition):
    """Team ids of bracket placeholders in `edition` that have zero finished matches."""
    all_rows = conn.execute(
        """WITH candidates AS (
             SELECT ts.team_id FROM core.team_seasons ts WHERE ts.competition_season_id = %s
             UNION
             SELECT x.team_id FROM core.matches m
             CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) AS x(team_id)
             WHERE m.competition_season_id = %s AND x.team_id IS NOT NULL
           )
           SELECT t.id, t.name,
             EXISTS (
               SELECT 1 FROM core.matches m
               WHERE m.competition_season_id = %s AND m.status = 'finished'
                 AND (m.home_team_id = t.id OR m.away_team_id = t.id)
             ) AS has_finished
           FROM candidates c
           JOIN core.teams t ON t.id = c.team_id""",
        (edition, edition, edition),
    ).fetchall()
    peer_names = {
        normalize(team_name)
        for _, team_name, _ in all_rows
        if team_name and "/" not in team_name and not _PLACEHOLDER_PREFIX.match(team_name.strip())
    }
    peer_names.discard("")
    return {
        team_id
        for team_id, team_name, has_finished in all_rows
        if not has_finished and _is_bracket_placeholder(team_name, peer_names=peer_names)
    }


def _ascii(name):
    return unicodedata.normalize("NFKD", (name or "").translate(_TRANSLITERATE)).encode("ascii", "ignore").decode().lower()


def _gender_text(name):
    words = re.sub(r"(?<=[a-z])(?=(?:Women|Men|Ladies)\b)", " ", name or "")
    return _ascii(re.sub(r"\bmänner\b", " men ", words, flags=re.IGNORECASE))


def _gender(name):
    markers = {token.lastgroup for token in SEX_MARKERS.finditer(_gender_text(name))}
    if markers:
        return markers.pop() if len(markers) == 1 else "ambiguous"


def _squad(name):
    # Classify affirmative squad markers. An initial letter or a club's founding year is
    # part of its name, while a separate final B/II or an age group identifies a side.
    separate = re.sub(r"(?<=[a-z])(?=(?:III?|U-?\d+|[BC])\b)", " ", name)
    plain = SEX_MARKERS.sub(" ", _gender_text(separate))
    branded = BRANDED_RESERVES.get(normalize(name))
    if branded:
        return branded
    age = AGE_GROUP.search(plain)
    if age:
        return "u" + age[1]
    plain = re.sub(r"\b(?:[a-z]\.)+[a-z]\.?", lambda form: form[0].replace(".", ""), plain)
    words = re.findall(r"[a-z0-9]+", plain)
    while len(words) > 1 and words[-1] in CLUB_SUFFIXES:
        words.pop()
    if len(words) > 1:
        if words[0] == "jong":
            return "reserve-b"
        return SIDE_SUFFIXES.get(words[-1])


def _spellings(conn, query, args, gender):
    names, spelled, squads, rejected = {}, {}, {}, set()
    for team, canonical, short, alias, provider_key in conn.execute(query, args).fetchall():
        if _gender(canonical) not in (None, gender):
            rejected.update(normalize(s) for s in (canonical, short, alias) if s)
            continue
        squad = squads.setdefault(team, _squad(canonical))
        reviewed = REVIEWED_SPELLINGS.get((provider_key, normalize(canonical)), ())
        reviewed_keys = {normalize(name) for name in reviewed}
        official = {normalize(canonical), normalize(short)} | reviewed_keys
        for spelling in (canonical, short, alias, *reviewed):
            if not spelling:
                continue
            key = normalize(spelling)
            # WFC may be a club's initials or a women's section. In a men's edition an
            # occurrence must already be evidenced by the canonical name or a reviewed spelling.
            ambiguous = gender == "men" and AMBIGUOUS_WFC.search(spelling) and key not in official
            if not ambiguous and _gender(spelling) in (None, gender) and (_squad(spelling) == squad or key in reviewed_keys):
                names.setdefault(team, set()).add(key)
                spelled.setdefault(team, set()).add(spelling)
            else:
                rejected.add(key)
    return names, spelled, squads, rejected


def _edition_teams(conn, edition, gender="men"):
    placeholders = _placeholder_teams(conn, edition)
    if placeholders:
        return _spellings(conn, """SELECT t.id, t.name, t.short_name, n.name, p.provider_key
               FROM core.team_seasons ts JOIN core.teams t ON t.id = ts.team_id
               LEFT JOIN core.entity_names n ON n.entity_type = 'team' AND n.entity_id = t.id
               LEFT JOIN core.provider_ids p ON p.entity_type='team' AND p.provider='pitchapi' AND p.entity_id=t.id AND p.is_current
               WHERE ts.competition_season_id = %s AND NOT (t.id = ANY(%s))""", (edition, sorted(placeholders)), gender)
    return _spellings(conn, """SELECT t.id, t.name, t.short_name, n.name, p.provider_key
           FROM core.team_seasons ts JOIN core.teams t ON t.id = ts.team_id
           LEFT JOIN core.entity_names n ON n.entity_type = 'team' AND n.entity_id = t.id
           LEFT JOIN core.provider_ids p ON p.entity_type='team' AND p.provider='pitchapi' AND p.entity_id=t.id AND p.is_current
           WHERE ts.competition_season_id = %s""", (edition,), gender)


def _neighbour_teams(conn, edition, gender):
    """The teams of the competition's previous and next editions that this edition does not hold:
    a row naming one of them is another season's table."""
    names, _, _, _ = _spellings(conn, """SELECT t.id, t.name, t.short_name, n.name, p.provider_key
           FROM core.competition_seasons e
           JOIN core.competition_seasons o ON o.competition_id = e.competition_id AND o.season_id IN (e.season_id - 1, e.season_id + 1)
           JOIN core.team_seasons ts ON ts.competition_season_id = o.id
           JOIN core.teams t ON t.id = ts.team_id
           LEFT JOIN core.entity_names n ON n.entity_type = 'team' AND n.entity_id = t.id
           LEFT JOIN core.provider_ids p ON p.entity_type='team' AND p.provider='pitchapi' AND p.entity_id=t.id AND p.is_current
           WHERE e.id = %s AND NOT EXISTS (SELECT 1 FROM core.team_seasons x WHERE x.competition_season_id = e.id AND x.team_id = t.id)""",
                          (edition,), gender)
    return names


# Words of a club's official name that say what it is, not which one ("Stade Rennais FC").
FORM_WORDS = {"fc", "cf", "sc", "ac", "as", "af", "afc", "ssc", "ss", "us", "rc", "aj", "ogc", "sco", "sk", "fk", "nk", "bk", "if",
              "sv", "vfb", "vfl", "tsg", "bsc", "cd", "ud", "sd", "rcd", "club", "athletic", "stade", "sporting", "calcio", "de", "del",
              "la", "le", "les", "the", "of", "and", "1", "04", "05", "29", "1899", "1900", "1901", "1907", "1909", "1910", "1913"}


def _tokens(name):
    plain = AGE_GROUP.sub(" ", SEX_MARKERS.sub(" ", _gender_text(name)))
    return {t for t in re.split(r"[^a-z0-9]+", plain) if t and t not in FORM_WORDS and t not in SIDE_SUFFIXES and t != "jong"}


def _closeness(source_tokens, team_tokens):
    """Length of the longest common start of a source word and a team word (4 letters at least)."""
    best = 0
    for s in source_tokens:
        for t in team_tokens:
            n = 0
            while n < min(len(s), len(t)) and s[n] == t[n]:
                n += 1
            if n >= 4 and n > best:
                best = n
    return best


def _exact(wanted, teams):
    """{name: team} of the names one team's known spellings hold (normalized), and no other's."""
    found = {}
    for name in wanted:
        hits = [team for team, keys in teams.items() if normalize(name) in keys]
        if len(hits) == 1:
            found[name] = hits[0]
    return found


def _closest(rows, spelled, squads=None):
    """Distinctive words, over the rows and teams still unpaired: a row takes the team it is
    closest to only when that team is not as close to another row, and no other team ties."""
    words = {name: _tokens(name) for name in rows}
    team_words = {team: [_tokens(name) for name in names] for team, names in spelled.items()}
    source_squads = {name: _squad(name) for name in rows} if squads is not None else {}
    scores = {(name, team): max((_closeness(tokens, variant) for variant in variants), default=0)
              for name, tokens in words.items() for team, variants in team_words.items()
              if squads is None or source_squads[name] == squads[team]}
    found = {}
    while True:
        left = [n for n in rows if n not in found]
        free = [t for t in spelled if t not in found.values()]
        paired = False
        for n in left:
            ranked = sorted(((scores.get((n, t), 0), t) for t in free), reverse=True)
            if not ranked or ranked[0][0] == 0 or (len(ranked) > 1 and ranked[1][0] == ranked[0][0]):
                continue
            team = ranked[0][1]
            if any(scores.get((other, team), 0) >= ranked[0][0] for other in left if other != n):
                continue
            found[n] = team
            paired = True
            break
        if not paired:
            return found


def pair(wanted, teams, spelled):
    """{row name: team id} when every name designates one team, else None; and the names left.
    teams {id: normalized spellings}, spelled {id: spellings}: a known spelling, else the
    distinctive words. A name left over is never given to the team left over."""
    found = _exact(wanted, teams)
    found.update(_closest(set(wanted) - set(found), {t: s for t, s in spelled.items() if t not in found.values()}))
    if len(set(found.values())) != len(found):
        return None, len(wanted)
    missing = len(wanted) - len(found)
    return (found if not missing else None), missing


def link(conn, edition, tables, gender="men"):
    """{row name: team id} of a response, every name designating one team of the edition;
    SourceError WRONG_EDITION, UNMATCHED_TEAMS or DUPLICATE_ROW otherwise."""
    unpacked = [_unpack_table(entry) for entry in tables]
    wanted = {row["name"] for _, _, rows in unpacked for row in rows}
    wrong = sorted(name for name in wanted if _gender(name) not in (None, gender))
    if wrong:
        raise SourceError("UNMATCHED_TEAMS", f"edition {edition} ({gender}): incompatible team names: {', '.join(wrong)}")
    teams, spelled, squads, rejected = _edition_teams(conn, edition, gender)
    found = _exact(wanted, teams)
    others = _neighbour_teams(conn, edition, gender)
    foreign = sorted(name for name in wanted - set(found) if any(normalize(name) in keys for keys in others.values()))
    if foreign:
        raise SourceError("WRONG_EDITION", f"edition {edition}: {', '.join(foreign)}: clubs of the previous or next edition only")
    # A known but contradictory spelling, or an exact homonym, cannot become a match by prefix.
    known = rejected.union(*teams.values())
    unmatched = {name for name in wanted - set(found) if normalize(name) not in known
                 and (gender != "men" or not AMBIGUOUS_WFC.search(name))}
    found.update(_closest(unmatched, {t: s for t, s in spelled.items() if t not in found.values()}, squads))
    unmatched = sorted(wanted - set(found))
    if unmatched:
        raise SourceError("UNMATCHED_TEAMS", f"edition {edition}: not linked: {', '.join(unmatched)}")
    for stage, group, rows in unpacked:
        designated = [found[row["name"]] for row in rows]
        if len(set(designated)) != len(designated):
            twice = next(row["name"] for row in rows if designated.count(found[row["name"]]) > 1)
            label = f"{stage} / {group}" if stage and group else group or stage or "the table"
            raise SourceError("DUPLICATE_ROW", f"edition {edition}: {twice} and another row of {label} are one team")
    return found


def _team_names(conn, teams):
    return dict(conn.execute("SELECT id, name FROM core.teams WHERE id = ANY(%s)", (sorted(teams),)).fetchall())


def _allsvenskan_rows(payload, year):
    """A full season-labelled organiser table, in the fields needed for corroboration."""
    if payload.get("errors"):
        raise ValueError("GraphQL reported an error")
    rows = payload["data"]["standingsForLeague"]["standings"]
    if not isinstance(rows, list) or not 0 < len(rows) <= MAX_ROWS:
        raise ValueError("missing or oversized organiser table")
    teams, totals = set(), {}
    for row in rows:
        name, team, form = row["teamName"], row["teamId"], row["form"]
        if (team, name) == (ALLSVENSKAN_BP, "BP"):
            name = "Brommapojkarna"
        if not isinstance(name, str) or not normalize(name) or name in totals or type(team) is not int or team in teams:
            raise ValueError("missing or repeated organiser identity")
        if not isinstance(form, list) or not form or any(
            (match["configLeagueName"], match["configSeasonStartYear"]) != ("allsvenskan", year) for match in form
        ):
            raise ValueError("organiser match form does not prove the requested season")
        stats = {item["name"]: item["value"] for item in row["stats"]}
        parts = [stats[field] for field in ALLSVENSKAN_FIELDS]
        if len(stats) != len(row["stats"]) or not all(isinstance(p, str) and p.isdecimal() for p in parts):
            raise ValueError("invalid organiser sporting fields")
        teams.add(team)
        totals[name] = tuple(int(p) for p in parts)
    return totals


def _prove_allsvenskan(conn, get, edition, year, fresh, now, *, require_fresh=False):
    """Corroborate the edition and all sporting totals. Return whether this run fetched the proof."""
    global _allsvenskan_proof
    target = {team: tuple(row[field] for field in RESULTS) for (group, team), row in fresh.items() if group is None}
    if len(target) != len(fresh):
        raise SourceError("UNVERIFIED_EDITION", f"edition {edition}: no organiser proof for grouped tables")

    def matches(totals):
        if len(totals) != len(target):
            return False
        teams = link(conn, edition, [(None, [{"name": name} for name in totals])])
        return {teams[name]: numbers for name, numbers in totals.items()} == target

    cached = _allsvenskan_proof
    if not require_fresh and cached and cached[:2] == (edition, year) and cached[2] <= now < cached[2] + PROOF_TTL:
        # A new result cannot reuse the previous organiser table, even inside the TTL.
        try:
            if matches(cached[3]):
                return False
        except SourceError:
            pass
    query = urlencode({"query": ALLSVENSKAN_QUERY, "variables": json.dumps({"year": year})})
    try:
        payload = get(f"{ALLSVENSKAN_URL}?{query}")
    except SourceError as error:
        raise SourceError("ORGANISER_UNAVAILABLE", f"edition {edition}: Allsvenskan {year}: {error.code}") from None
    try:
        if not isinstance(payload, dict):
            raise ValueError("invalid organiser response")
        totals = _allsvenskan_rows(payload, year)
        if not matches(totals):
            raise ValueError("organiser and widget sporting rows differ")
    except (SourceError, KeyError, TypeError, ValueError) as error:
        detail = error.code if isinstance(error, SourceError) else str(error) if isinstance(error, ValueError) else "invalid organiser response"
        raise SourceError("UNVERIFIED_EDITION", f"edition {edition}: Allsvenskan {year}: {detail}") from None
    _allsvenskan_proof = (edition, year, now, totals)
    return True


def qualify(conn, edition, fresh, counted, now, verify):
    """The edition's own results against the response (§2.1, rules 11-12); SourceError otherwise.
    fresh is {(slot, team): row}, counted {team: core.table_results' results}."""
    played = {}
    has_playoffs = any(_split_slot(slot)[0] == "playoffs" for slot, _ in fresh)
    for (_, team), row in fresh.items():
        played[team] = max(played.get(team, 0), row["played"])
    kicked_sql = KICKED_OFF_WITH_PLAYOFFS if has_playoffs else KICKED_OFF
    kicked = dict(conn.execute(kicked_sql, (edition, now)).fetchall())
    ahead = {team: p for team, p in played.items() if p > kicked.get(team, 0) + SLACK}
    fetched_proof = False
    if len(ahead) == len(played):
        if verify is not None:
            fetched_proof = verify()
        else:
            names = _team_names(conn, ahead)
            raise SourceError("WRONG_EDITION", f"edition {edition}: every club ahead of the matches kicked off: "
                              + ", ".join(f"{names[t]} {p} played, {kicked.get(t, 0)} kicked off" for t, p in sorted(ahead.items())))
    absent = sorted(team for team, results in counted.items() if results[0] > 0 and team not in played)
    if absent:
        names = _team_names(conn, absent)
        raise SourceError("INCOMPLETE_TABLE", f"edition {edition}: clubs of Vega's table missing: "
                          + ", ".join(f"{names[t]} ({counted[t][0]} counted)" for t in absent))
    return fetched_proof


def _clubs_by_table(rows):
    """{table name: {team ids}} of {(group, team): row}."""
    out = {}
    for group, team in rows:
        out.setdefault(group, set()).add(team)
    return out


def _group_key(name):
    return normalize(re.sub(r"^(?:group|groupe)\s+", "", (name or "").strip(), flags=re.IGNORECASE))


def _first_observation(conn, key, edition, season, native_label, kind, name, country, tables, linked, members, *, placeholders=frozenset()):
    """Admit only a full roster of a supported, independently evidenced first phase."""
    unpacked = [_unpack_table(entry) for entry in tables]
    multi_phase = any(stage is not None for stage, _, _ in unpacked)
    if multi_phase:
        proposed = {(stage, _group_key(label)): {linked[row["name"]] for row in rows} for stage, label, rows in unpacked}
        if len(proposed) != len(unpacked):
            raise SourceError("UNVERIFIED_TABLE", f"edition {edition}: ambiguous phase/group names")
    else:
        proposed = {_group_key(label): {linked[row["name"]] for row in rows} for _, label, rows in unpacked}
        if len(proposed) != len(unpacked):
            raise SourceError("UNVERIFIED_TABLE", f"edition {edition}: ambiguous group names")
    present = set().union(*proposed.values())

    phases = defaultdict(set)
    groups = defaultdict(set)
    scheduled = Counter()
    for stage, group, team in conn.execute(
        """SELECT coalesce(r.stage, 'regular'), nullif(btrim(m.group_name), ''), x.team_id
           FROM core.matches m LEFT JOIN core.rounds r ON r.id = m.round_id
           CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) x(team_id)
           WHERE m.competition_season_id = %s AND m.status <> 'canceled' AND x.team_id IS NOT NULL""", (edition,)
    ):
        if team in placeholders:
            continue
        phases[stage].add(team)
        if stage in ("regular", "group"):
            scheduled[team] += 1
            if group is not None:
                groups[_group_key(group)].add(team)

    # A registered club is exempt only when independent phase data places it solely in qualifying.
    qualifying_only = phases["qualifying"] - set().union(*(clubs for stage, clubs in phases.items() if stage != "qualifying"))
    expected = members - qualifying_only - set(placeholders)
    if multi_phase:
        base_tables = [roster for (st, g), roster in proposed.items() if st in ("regular", "apertura", "clausura") and g == ""]
        playoff_tables = [roster for (st, _), roster in proposed.items() if st == "playoffs"]
        # Split/Cuadrangulares rounds may carry core.rounds.stage = 'group' (GH #440 P1 #5): allow when
        # playoff_tables are present and every group-stage club belongs to the league roster.
        domestic_league = _is_league(kind, name, country) and (
            not phases["group"] or (bool(playoff_tables) and phases["group"].issubset(expected))
        )
        if not (domestic_league and base_tables and all(roster == expected for roster in base_tables)):
            raise SourceError("UNVERIFIED_TABLE", f"edition {edition}: the multi-phase table does not cover the league roster")
        if any(not roster.issubset(expected) for roster in playoff_tables):
            raise SourceError("UNVERIFIED_TABLE", f"edition {edition}: playoff group holds clubs outside the league roster")
        if playoff_tables and sum(map(len, playoff_tables)) != len(set().union(*playoff_tables)):
            raise SourceError("UNVERIFIED_TABLE", f"edition {edition}: overlapping clubs across playoff groups")
        no_fixtures = not any(phases.values())
        all_zero = all(row[field] in (None, 0) for _, _, rows in unpacked for row in rows for field in (*RESULTS, "points"))
        if present != expected or (set(scheduled) != expected and not (no_fixtures and all_zero)):
            raise SourceError("UNVERIFIED_TABLE", f"edition {edition}: the scheduled phase does not attest the proposed roster")
        return

    if groups:
        known = set().union(*groups.values())
        if sum(map(len, groups.values())) != len(known) or known != expected or known != set(scheduled):
            raise SourceError("UNVERIFIED_TABLE", f"edition {edition}: incomplete or overlapping native groups")
        claimed = set()
        for label, clubs in sorted(groups.items()):
            matches = [label] if label in proposed else [p for p, roster in proposed.items() if p not in groups and roster == clubs]
            if len(matches) != 1 or proposed[matches[0]] != clubs:
                raise SourceError("INCOMPLETE_TABLE", f"edition {edition}: group {label!r} does not cover its native roster")
            claimed.add(matches[0])
        # An additional ranking may only reuse clubs already assigned to the evidenced phase.
        if present != known or any(sum(bool(roster & group) for group in groups.values()) < 2
                                   for label, roster in proposed.items() if label not in claimed):
            raise SourceError("UNVERIFIED_TABLE", f"edition {edition}: another table has no supported native phase")
        return

    uefa_phase = (
        country == "INT-2" and key in UEFA_LEAGUE_PHASES and season == native_label == UEFA_LEAGUE_SEASON
        and len(scheduled) == 36 and set(scheduled.values()) == {UEFA_LEAGUE_PHASES[key]} and not phases["group"]
    )
    domestic_league = _is_league(kind, name, country) and not phases["group"]
    conference_phase = (
        domestic_league
        and key in CONFERENCE_LEAGUES
        and len(proposed) == CONFERENCE_LEAGUES[key]
        and all(bool(label) and len(roster) >= 4 for label, roster in proposed.items())
        and sum(map(len, proposed.values())) == len(present)
    )
    if not ((len(proposed) == 1 and (domestic_league or uefa_phase)) or conference_phase):
        raise SourceError("UNVERIFIED_TABLE", f"edition {edition}: the table's phase or format is unverified")
    absent = expected - present
    if absent:
        names = _team_names(conn, absent)
        raise SourceError("INCOMPLETE_TABLE", f"edition {edition}: clubs of the native roster missing: "
                          + ", ".join(names[team] for team in sorted(absent)))
    no_fixtures = not any(phases.values())
    all_zero = all(row[field] in (None, 0) for _, _, rows in unpacked for row in rows for field in (*RESULTS, "points"))
    if present != expected or (set(scheduled) != expected and not (no_fixtures and all_zero)):
        raise SourceError("UNVERIFIED_TABLE", f"edition {edition}: the scheduled phase does not attest the proposed roster")


def _public_ids(conn, teams):
    """The clubs' public ids (api.public_id's rule), the keys of RETIRED_ROWS."""
    found = dict(conn.execute("""SELECT entity_id, provider_key FROM core.provider_ids
                                 WHERE entity_type = 'team' AND provider = 'pitchapi' AND is_current AND entity_id = ANY(%s)""",
                              (sorted(teams),)).fetchall())
    return {team: found.get(team, f"t_v{team:07d}") for team in teams}


def _stored_has_rank_conflict(stored):
    """True when legacy stored rows already violate check()'s rank invariant (e.g. pre-159 mixed
    Veikkausliiga rows under stage IS NULL), allowing a valid multi-phase observation to self-heal them."""
    by_slot = defaultdict(list)
    for (slot, _), row in stored.items():
        by_slot[slot].append(row)
    for slot, rows in by_slot.items():
        ranks = defaultdict(set)
        for row in rows:
            ranks[row["position"]].add(row["points"])
        if any(len(pts) > 1 for pts in ranks.values()):
            return True
        if len(by_slot) == 1 and _split_slot(slot)[1] is None and max(ranks) > len(rows):
            return True
    return False


def compare(conn, edition, retired, fresh, stored, members, names, counted):
    """The accepted table's knowledge the response keeps (§2.1, rules 13-15); SourceError otherwise.
    retired is the edition's (LEAGUES key, season label); fresh and stored are {(group, team): row}
    (a stored row with its basis), members the edition's teams, names {team: a row name}, counted
    {team: core.table_results' results}."""
    accepted, now = _clubs_by_table(stored), _clubs_by_table(fresh)
    keys = _public_ids(conn, {team for _, team in stored})

    def may_leave(table, team):
        """A club that may leave a table: no longer a team of the edition, or its row reviewed out."""
        return team not in members or (*retired, table, keys[team]) in RETIRED_ROWS

    def listed(teams, table=None):
        shown = _team_names(conn, teams)
        return ", ".join(f"{shown[t]} ({keys[t]})" if table is None else f"{shown[t]} (RETIRED_ROWS key {(*retired, table, keys[t])!r})"
                         for t in sorted(teams))

    # Rule 13: every club of the accepted observation is still somewhere.
    present = {team for _, team in fresh}
    dropped = {team for _, team in stored if team not in present
               and not all(may_leave(table, team) for table, clubs in accepted.items() if team in clubs)}
    if dropped:
        raise SourceError("INCOMPLETE_TABLE", f"edition {edition}: clubs of the accepted table missing: {listed(dropped)}")

    # Legacy rank-conflicted rows (e.g. pre-159 Veikkausliiga mixed rows under stage IS NULL) must be allowed
    # to self-heal once a coherent multi-phase observation arrives (GH #440 P1 #7).
    conflicted_stored = bool(stored) and _stored_has_rank_conflict(stored)

    # Single-phase (stage IS NULL) -> multi-phase transition checked BEFORE generic rename (GH #440 P1 #7)
    # so played-count continuity is enforced against the prior single-phase rows.
    if set(accepted) == {None} and ("regular", None) in now:
        clubs = accepted[None]
        playoff_slots = [slot for slot in now if slot != ("regular", None)]
        if (
            now[("regular", None)] == clubs
            and playoff_slots
            and all(_split_slot(slot)[0] == "playoffs" and now[slot].issubset(clubs) for slot in playoff_slots)
            and sum(len(now[slot]) for slot in playoff_slots) == len(set().union(*(now[slot] for slot in playoff_slots)))
        ):
            if conflicted_stored:
                return
            return _compare_rows(edition, fresh, stored, names, counted, remap={("regular", None): None})
    if set(accepted) == {None} and ("apertura", None) in now and ("clausura", None) in now:
        clubs = accepted[None]
        playoff_slots = [slot for slot in now if slot not in (("apertura", None), ("clausura", None))]
        if (
            now[("apertura", None)] == clubs
            and now[("clausura", None)] == clubs
            and all(_split_slot(slot)[0] == "playoffs" and now[slot].issubset(clubs) for slot in playoff_slots)
            and (not playoff_slots or sum(len(now[slot]) for slot in playoff_slots) == len(set().union(*(now[slot] for slot in playoff_slots))))
        ):
            if conflicted_stored:
                return
            ap_ok = all(fresh[(("apertura", None), team)]["played"] >= stored[(None, team)]["played"] for team in clubs)
            cl_ok = all(fresh[(("clausura", None), team)]["played"] >= stored[(None, team)]["played"] for team in clubs)
            if ap_ok or cl_ok:
                target_slot = ("apertura", None) if ap_ok else ("clausura", None)
                return _compare_rows(edition, fresh, stored, names, counted, remap={target_slot: None})

    # Rule 13b: every accepted table stays, under its name or as the one new table with its clubs.
    kept = {}
    for table, clubs in accepted.items():
        if table in now:
            kept[table] = table
        else:
            same = [t for t, c in now.items() if t not in accepted and c == clubs]
            if len(same) == 1:
                kept[table] = same[0]
    # A single table may split without losing a club or changing its sporting history. Disjoint
    # names or changed memberships alone cannot retire existing groups or a cross-group table.
    if not kept and set(accepted) == {None} and len(now) > 1:
        clubs = accepted[None]
        if (set().union(*now.values()) == clubs and sum(map(len, now.values())) == len(clubs)
                and all(all(stored[(None, team)][field] in (None, row[field]) for field in RESULTS)
                        for (_, team), row in fresh.items())):
            return _compare_rows(edition, fresh, stored, names, counted)
    lost = sorted(
        (t for t in accepted if t not in kept and (*retired, t) not in RETIRED_TABLES),
        key=lambda g: (_split_slot(g)[0] or "", _split_slot(g)[1] or ""),
    )
    if lost:
        raise SourceError("INCOMPLETE_TABLE", f"edition {edition}: tables of the accepted observation missing: " + ", ".join(
            f"{t or 'the table'} ({len(accepted[t])} rows, RETIRED_TABLES key {(*retired, t)!r})" for t in lost))
    # Rule 13c: within a table that stays. A partition table (it owns a club no other accepted table
    # holds: a league table, a group) keeps each of its clubs. A cross table (only clubs another
    # accepted table holds: a ranking across groups) may change members as the competition advances,
    # each club that leaves replaced by one that joins: it never shrinks.
    for table, target in kept.items():
        clubs = accepted[table]
        left = {team for team in clubs - now[target] if not may_leave(table, team)}
        if not left:
            continue
        cross = all(any(team in other for t, other in accepted.items() if t != table) for team in clubs)
        joined = now[target] - clubs
        if not cross or len(left) > len(joined):
            raise SourceError("INCOMPLETE_TABLE", f"edition {edition}: table {table or 'the table'} "
                              f"({'cross' if cross else 'partition'}, {len(clubs)} rows accepted, {len(now[target])} now): "
                              f"{listed(left, table)} left, {len(joined)} joined")
    remap = {target: old for old, target in kept.items() if target != old}
    _compare_rows(edition, fresh, stored, names, counted, remap=remap)


def _compare_rows(edition, fresh, stored, names, counted, *, remap=None):
    """Rules 14-15: each club's row keeps what was known of it, and its played count, unless attested."""
    by_team = {}
    for (group, team), row in stored.items():
        by_team.setdefault(team, row)
    for (group, team), row in fresh.items():
        old_slot = remap.get(group, group) if remap else group
        direct = stored.get((old_slot, team))
        before = direct or by_team.get(team)
        if before is None:
            continue
        lost = [FIELDS[f] for f in FIELDS if before[f] is not None and row[f] is None]
        if lost:
            raise SourceError("MISSING_FIELD", f"edition {edition}: {names[team]}: {', '.join(lost)} no longer given")
        if direct is not None and row["played"] < direct["played"]:
            # A lower count stands when the edition's results attest it: the club's counted matches
            # now (a correction), or at most those since the observation (a phase counted from it).
            counted_now = counted.get(team, NO_RESULT)[0]
            since = counted_now - direct["basis"][0] if direct["basis"] is not None else None
            if row["played"] != counted_now and (since is None or row["played"] > since):
                raise SourceError("PLAYED_DECREASED", f"edition {edition}: {names[team]}: played {direct['played']} -> {row['played']}, "
                                  f"{counted_now} counted" + (f", {since} since the observation" if since is not None else ""))


def _publish(conn, edition):
    conn.execute(
        """INSERT INTO ops.resource_versions(resource_kind, resource_id) VALUES ('competition_season', %s)
           ON CONFLICT (resource_kind, resource_id) DO UPDATE SET version = ops.resource_versions.version + 1, updated_at = now()""",
        (edition,),
    )


def _repeat_state(conn, edition, stored, observed, counted):
    """(clubs whose basis moves, whether the stored rows caught up with the counted results, the shortfall to prove)."""
    if any(row["basis"] is None for row in stored.values()):
        # Rows written before 138 have no basis. A later result requires positive proof.
        moved = {team for _, team in stored}
        caught_up = observed is None or not conn.execute(FINISHED_SINCE, (edition, observed)).fetchone()[0]
    else:
        moved = {team for (_, team), row in stored.items() if row["basis"] != counted.get(team, NO_RESULT)}
        caught_up = all(
            any(all(row[f] is None or row[f] == v for f, v in zip(RESULTS, counted.get(team, NO_RESULT)))
                for (_, t), row in stored.items() if t == team)
            for team in moved)
    shortfall = {row["played"] - counted.get(team, NO_RESULT)[0] for (_, team), row in stored.items()}
    return moved, caught_up, shortfall


def _needs_fresh_proof(state):
    """Whether a repeat moves its observation time only on a fresh organiser proof."""
    _, caught_up, shortfall = state
    return not caught_up and bool(shortfall) and min(shortfall) >= 0 and max(shortfall) > 0


def repeat(conn, edition, stored, observed, counted, now, verify=None, fetched_proof=False):
    """The same table seen again (§2.2): nothing written unless the observation time may move."""
    def renew(teams):
        conn.execute(f"UPDATE core.standings_official SET as_of = %s WHERE {OWN}", (now, edition))
        for team in sorted(teams):
            conn.execute(f"UPDATE core.standings_official SET basis = %s::smallint[] WHERE {OWN} AND team_id = %s",
                         (list(counted.get(team, NO_RESULT)), edition, team))
        if teams:
            _publish(conn, edition)  # api.standings may serve the official table again

    state = _repeat_state(conn, edition, stored, observed, counted)
    moved, caught_up, _ = state
    if not caught_up:
        if verify is None or not _needs_fresh_proof(state):
            return
        if not fetched_proof:
            verify(require_fresh=True)
    renew(moved)


def _current_edition(conn, key):
    return conn.execute(
        """SELECT cs.id, se.label, cs.native_label, se.id, c.kind::text, c.name, c.country_code
           FROM core.provider_ids p JOIN core.competition_seasons cs ON cs.competition_id = p.entity_id
           JOIN core.seasons se ON se.id = cs.season_id
           JOIN core.competitions c ON c.id = cs.competition_id
           WHERE p.entity_type = 'competition' AND p.provider = 'pitchapi' AND p.provider_key = %s AND p.is_current AND cs.is_current""",
        (key,),
    ).fetchone()


def _qualified(conn, edition, tables, gender, now, verify):
    """(teams, resolved tables, fresh rows, counted results, whether a proof was fetched) of the response
    against the native base as it is now: the names' teams, phase resolution, and kicked-off/counted checks."""
    teams = link(conn, edition, tables, gender)
    resolved = resolve_phases(tables, conn=conn, edition=edition, teams=teams)
    check(resolved)
    keep_groups = len(resolved) > 1  # one single-phase table is stored without its name, as before
    fresh = {
        (_slot_key(stage, group, keep_groups), teams[row["name"]]): row
        for stage, group, rows in resolved
        for row in rows
    }
    counted = {team: tuple(results) for team, results in conn.execute(
        "SELECT team_id, results FROM core.table_results(%s)", (edition,)).fetchall()}
    return teams, resolved, fresh, counted, qualify(conn, edition, fresh, counted, now, verify and verify(fresh))


def _stored_rows(conn, edition, now):
    """({(slot, team): stored row with its basis}, the earliest observation) of the edition's own rows."""
    stored, observed = {}, None
    for stage, group, team, *values, basis, as_of in conn.execute(
        f"SELECT stage, {', '.join(COLUMNS)}, basis, as_of FROM core.standings_official WHERE {OWN}", (edition,)
    ).fetchall():
        if as_of is not None and as_of > now:
            raise SourceError("STALE_OBSERVATION", f"edition {edition}: table already observed at {as_of}")
        slot = (stage, group) if stage is not None else group
        stored[(slot, team)] = dict(zip(FIELDS, values), basis=tuple(basis) if basis is not None else None)
        observed = as_of if observed is None or (as_of is not None and as_of < observed) else observed
    return stored, observed


def _no_provider_call(url):
    raise SourceError("PROVIDER_CALL_UNDER_LOCK", url.split("?", 1)[0])


def _needs_db_phase_resolution(tables):
    """True only for Path B candidate: exactly two equal full-roster unnamed tables (+ optional distinct named groups)."""
    norm = [_unpack_table(entry) for entry in tables]
    unnamed = [rows for stage, group, rows in norm if stage is None and group is None]
    if len(unnamed) != 2 or len(unnamed[0]) != len(unnamed[1]) or len(unnamed[0]) < 4:
        return False
    if {normalize(r["name"]) for r in unnamed[0]} != {normalize(r["name"]) for r in unnamed[1]}:
        return False
    named = [(stage, group) for stage, group, _ in norm if not (stage is None and group is None)]
    return len(set(named)) == len(named)


def run(conn, get, scope, now):
    key = scope.split(":", 1)[1]
    slug = LEAGUES[key]
    current = _current_edition(conn, key)
    if current is None:  # not collected (yet): no call
        return 0, 0
    edition, season, native_label, year, kind, name, country = current
    raw_tables = parse(get(URL + "?" + urlencode({"sport": "football", "slug": slug})), slug)
    tables = resolve_phases(raw_tables)
    if not _needs_db_phase_resolution(tables):
        check(tables)
    gender = _gender(name) or "men"

    def organiser(fetch):
        if key != ALLSVENSKAN or native_label != str(year):
            return None
        return lambda fresh: partial(_prove_allsvenskan, conn, fetch, edition, year, fresh, now)

    teams, resolved, fresh, counted, fetched_proof = _qualified(conn, edition, tables, gender, now, organiser(get))
    # A repeat that moves its observation time on a fresh organiser proof gets it now, outside the publication lock
    # (FAILURE_MODES.md §35, 35v): no provider is called under it.
    online = organiser(get)
    if online and not fetched_proof:
        stored, observed = _stored_rows(conn, edition, now)
        if stored and {k: {f: r[f] for f in FIELDS} for k, r in fresh.items()} == {k: {f: r[f] for f in FIELDS} for k, r in stored.items()} \
                and _needs_fresh_proof(_repeat_state(conn, edition, stored, observed, counted)):
            online(fresh)(require_fresh=True)
            fetched_proof = True
    # The upstream request is outside the publication lock. READ COMMITTED then sees the
    # latest publication, including the first insert into an otherwise empty edition.
    lock_scope(conn, "sportscore", scope)
    last_run = conn.execute("""SELECT greatest(last_attempt_at,last_success_at) FROM ops.source_runs
                              WHERE source='sportscore' AND scope=%s""", (scope,)).fetchone()
    if last_run and last_run[0] is not None and last_run[0] >= now:
        raise SourceError("STALE_OBSERVATION", f"edition {edition}: scope already attempted at {last_run[0]}")
    if _current_edition(conn, key) != current:
        raise SourceError("EDITION_CHANGED", f"edition {edition}: the competition changed during the request")
    # The native base may have changed since the qualification (a club's result, a member): the response is qualified
    # again under the lock, as published, with no provider call (FAILURE_MODES.md §35, 35t).
    offline = organiser(_no_provider_call)
    teams, resolved, fresh, counted, _ = _qualified(conn, edition, tables, gender, now, offline)
    verify = offline and offline(fresh)
    stored, observed = _stored_rows(conn, edition, now)
    placeholders = _placeholder_teams(conn, edition)
    members = {team for (team,) in conn.execute("SELECT team_id FROM core.team_seasons WHERE competition_season_id = %s", (edition,))} - placeholders
    if not stored:
        _first_observation(conn, key, edition, season, native_label, kind, name, country, resolved, teams, members, placeholders=placeholders)
    compare(conn, edition, (key, season), fresh, stored, members, {team: row["name"] for (_, team), row in fresh.items()}, counted)
    if {k: {f: r[f] for f in FIELDS} for k, r in fresh.items()} == {k: {f: r[f] for f in FIELDS} for k, r in stored.items()}:
        repeat(conn, edition, stored, observed, counted, now, verify, fetched_proof)
        return 0, 0
    conn.execute(f"DELETE FROM core.standings_official WHERE {OWN}", (edition,))
    for (slot, team), row in sorted(
        fresh.items(),
        key=lambda item: (*(_split_slot(item[0][0])[0] or "", _split_slot(item[0][0])[1] or ""), item[1]["position"], item[0][1]),
    ):
        stage, group = _split_slot(slot)
        conn.execute(
            f"""INSERT INTO core.standings_official(competition_season_id, stage, {', '.join(COLUMNS)}, basis, source, as_of)
                VALUES (%s, %s, %s, %s, {', '.join(['%s'] * len(FIELDS))}, %s::smallint[], 'sportscore', %s)""",
            (edition, stage, group, team, *(row[f] for f in FIELDS), list(counted.get(team, NO_RESULT)), now),
        )
    for _, _, rows in resolved:
        for row in rows:
            conn.execute(
                """INSERT INTO core.entity_names(entity_type, entity_id, name, normalized, kind, source)
                   VALUES ('team', %s, %s, %s, 'source_spelling', 'sportscore') ON CONFLICT DO NOTHING""",
                (teams[row["name"]], row["name"], normalize(row["name"]) or row["name"].lower()),
            )
    _publish(conn, edition)
    return len(fresh), 0
