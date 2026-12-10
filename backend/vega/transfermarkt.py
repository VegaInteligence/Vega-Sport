"""Transfermarkt's data in the base: a process of the worker (`--transfermarkt process`) that
reads Transfermarkt's JSON API, the routes the MIT project felipeall/transfermarkt-api (v5)
documents, with a client of its own (seven GETs, the standard library: no dependency).

What it keeps, as typed rows (a response is never stored):
- the players it reads (core.provider_players) and the clubs' squads (core.provider_squads)
  and names (core.provider_clubs);
- for a player linked to one of ours: his market values (core.player_market_values, with the
  club of each valuation) and injuries (core.player_injuries), each kept by its key (the day of
  a valuation; the start and label of an episode) and never deleted: one the provider no longer
  lists keeps its facts and the first day it was missed (absent_since). An empty list when he
  holds some writes nothing (FAILURE_MODES.md §44);
- his suspensions (core.player_suspensions, from /player/{id}/absence, its other absences skipped) the same way, in a
  table of their own: a read of the injuries never marks or refuses because of a suspension, nor the reverse (§59);
- a club-season's squad the same way: a member the provider no longer lists is kept, marked
  absent, and no longer a link candidate; an empty squad when it holds members writes nothing;
- his transfers (core.player_transfers), each kept by its key and never deleted: a move the
  provider no longer lists keeps its facts and the first day it was missed (absent_since). A
  response that cannot be a whole history (a 404 after one, no history, empty lists after a
  completed move, an unusable element, one key with two facts) writes nothing;
- his contracts with our clubs (core.player_contracts), each a dated fact kept; the one the
  provider no longer names is set aside from the day of the change (superseded_on), its observed
  expiry kept (FAILURE_MODES.md §20).

Links (core.provider_ids, how each was made in ops.provider_links):
- the snapshot of 6 July 2026 (player_fact_snapshot.py), as it stands;
- a club: the club of our players' valuations falling inside their spans at one of our teams
  (30 days either side), at least CLUB_VOTES players, at least CLUB_SHARE of the club's and of
  the team's votes, a reserve side never to a first team; two claims make a conflict for a
  person (ops.provider_link_conflicts), never a link;
- a club no vote reaches (its players are not in the snapshot): searched by its name, the
  first SEARCH_CANDIDATES clubs found read with their squad of our club's last season (or the
  year before); linked when one alone has at least SEARCH_MATCHES members whose exact name is
  one of our players of that season, each name the only one on both sides;
- a player: inside a linked club, one of ours and one of the club's squads with the same
  birth date and the same name (or a name token of 3 letters or more), each the only one
  there; a player of ours without a birth date, by the same exact name, the only one on both
  sides in the club, listed by the provider in a season he played for us there (or the year
  before), the provider's birth date, when it gives one, making him 15 to 45 at his matches
  for us (the rule of the Wikidata reader). A link whose provider's birth date differs from
  ours is quarantined: none of its data is shown.

Politeness: one request at a time, INTERVAL seconds apart and a jitter. A refusal (a WAF
challenge, 403, 429) pauses the reader one hour, doubling to a day; a week of refusals, or
GIVE_UP_BLOCKS in a row, stops it until a person clears ops.transfermarkt_state.gave_up_at.
It never tries to pass a challenge. The pause is kept in the base: a restart does not knock
again.

Order: the queue (ops.transfermarkt_reads), the most recent players first (priority 1 = a
player of the season in progress), then each unit when it is due again: a profile read in
batches of a hundred tells when a player's value or club changed, and only then are his
values or transfers read again before their period. Above priority 1, the focus (§59): the
injuries and suspensions of the most used players of a club with a match close at hand are
read daily and first (FOCUS_*).
"""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
import json
import os
import random
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

try:
    from psycopg.errors import DataError, IntegrityError
    WRITE_REFUSED = (DataError, IntegrityError)  # 59aq: what the base refuses of a unit's write, never a dead reader
except ImportError:  # the parsers alone, without a base
    WRITE_REFUSED = ()

from .sources import normalize
from .sources.tm_history import LEAGUES as TM_LEAGUES

BASE = "https://tmapi.transfermarkt.technology"
PROVIDER = "transfermarkt"
AGENT = "football-facts-reader/1.0"
MAX_BYTES = 8 * 1024 * 1024
INTERVAL = float(os.environ.get("V2_TM_INTERVAL") or 2.5)
JITTER = 0.5
BATCH = 100
PAUSE_FIRST, PAUSE_MAX = timedelta(hours=1), timedelta(hours=24)
GIVE_UP_AFTER, GIVE_UP_BLOCKS = timedelta(days=7), 8
SCHEMA_STOP = 20  # unreadable responses in a row: the format changed, the reader stops a day
PLAN_EVERY, LINK_EVERY = timedelta(hours=1), timedelta(hours=24)
CLUB_VOTES, CLUB_SHARE, SPAN_MARGIN = 3, 0.6, 30
SEARCH_CANDIDATES, SEARCH_MATCHES = 3, 5
MIN_TOKEN = 3
MIN_AGE, MAX_AGE = 15, 45
# Within a priority, the kinds in this order. Injuries come right after the profiles and the
# clubs: every player page shows them, and nothing else gives them (16 Nov 2026).
# The suspensions (lot 1 « Blessés et suspendus », FAILURE_MODES.md §59) right after the injuries, for the same reason.
KINDS = ("profile", "club", "injuries", "suspensions", "search", "values", "squad", "transfers")
# Days before a unit is read again, by priority (1 = the season in progress, 2 the one before,
# 3 the one before that, 4 and more older): a profile weekly for a player of the season, the
# values and transfers when the profile says they changed, else monthly; a club's record monthly
# for the two last seasons, its squad's value and age move (16 Nov 2026).
PERIODS = {
    "profile": (7, 30, 90, 365), "values": (30, 90, 365, 365), "transfers": (30, 90, 365, 365),
    "injuries": (7, 30, 90, 365), "suspensions": (7, 30, 90, 365), "squad": (7, 365, 365, 365), "club": (30, 30, 180, 180),
    "search": (30, 90, 365, 365),  # a club not found yet is searched again
}
# A level above priority 1 for the players who count for a match close at hand (FAILURE_MODES.md §59, 59o–59v): the
# FOCUS_PLAYERS most used players (minutes of the season in progress) of each linked club with a match not started in the
# next FOCUS_HORIZON have their FOCUS_KINDS read again FOCUS_PERIOD after their last read; everything else keeps PERIODS.
# At most FOCUS_CLUBS_MAX clubs, the soonest kick-offs first: the focus costs at most 200 x 18 x 2 = 7,200 requests a day,
# under a quarter of the ~31,400 the reader can ask (INTERVAL + JITTER / 2 apart). 80 clubs at first: on a midweek of
# European nights they were all clubs kicking off within two days, and a club playing the day after (PSG, 24 Nov 2026)
# had none of its players' suspensions read (59an).
FOCUS_KINDS = ("injuries", "suspensions")
FOCUS_PLAYERS = 18
FOCUS_HORIZON = timedelta(days=7)
FOCUS_PERIOD = timedelta(days=1)
FOCUS_CLUBS_MAX = 200
# Bounded fairness slice for low-priority (priority=9) reverse-TM reads so priority-1 /quick-search never starves them (P1-10).
LOW_PRIORITY_FAIRNESS_EVERY = 10
LOW_PRIORITY_STARVATION_AGE = timedelta(hours=24)
NOT_FOUND_AGAIN = timedelta(days=90)
# The squad seasons core.provider_squads holds (114: season_year BETWEEN 1900 AND 2100). A season out of it (a club's
# match of 1895 gave « 350:1894 ») is never queued, and one queued before fails without a request (59am): the base's
# refusal had killed the reader eleven times on 24 Nov 2026.
SQUAD_YEARS = (1900, 2100)
SUSPENSION_DAYS_MAX = 32767  # core.player_suspensions.days is a smallint (59ap)
# A search whose chosen club has no record yet: again within a day, its record read by then (FAILURE_MODES.md §45).
SEARCH_UNNAMED_AGAIN = timedelta(days=1)
# The kinds whose 404 is a refusal, not an answer: their reads views (api.player_injury_reads, 160;
# api.player_suspension_reads, 174) serve the last
# accepted read, so a 404 keeps that read's read_at, and a first one leaves the player unknown (FAILURE_MODES.md §46).
NOT_FOUND_REFUSED = frozenset({"injuries", "suspensions"})
# The search's mark while its club has no name: the close retry spent, it comes back at its period (§45.4).
SEARCH_UNNAMED = "CLUB_UNNAMED"
# A failed unit waits 2 ** attempts hours, at most a week; the exponent stops at 8 (256 h) before
# the timedelta is built, which overflows from 35 attempts.
RETRY_MAX, RETRY_EXPONENT_MAX = timedelta(days=7), 8
# The transfers route answered 404: no history known to the provider (FAILURE_MODES.md §20).
HTTP_404 = object()
# Names that are no club: a player without one, retired, unknown or on a break.
NO_CLUB = {"withoutclub", "retired", "unknown", "careerbreak", "vereinslos", "karriereende", "unbekannt", "pause"}
RESERVE = re.compile(r"(?:\b(?:b|c|ii|iii)\b|\bu\s?-?(?:1[5-9]|2[0-3])\b|reserv|youth|juvenil|primavera|jong\b|academy)", re.I)
ILLNESS = re.compile(r"\b(?:ill|illness|flu|virus|covid|corona|infection|fever|cold|sick)\b", re.I)
INJURY = re.compile(r"injur|strain|fractur|broken|tear|torn|ruptur|sprain|bruis|surgery|knock|contusion|problem|pain|inflammat"
                    r"|ligament|muscle|tendon|cartilage|menisc|concussion|dislocat|hernia|achilles|hamstring|groin|calf|thigh", re.I)
TRANSFER_KINDS = {"ACTIVE_LOAN_TRANSFER": "loan", "RETURNED_FROM_PREVIOUS_LOAN": "loan_return", "INTERNAL_TRANSFER": "internal"}


class Blocked(Exception):
    """The provider refused the request: the reader pauses."""

    def __init__(self, reason, status=None, retry_after=None):
        super().__init__(reason)
        self.reason, self.status, self.retry_after = reason, status, retry_after


class Missing(Exception):
    """The provider does not know the entity (404)."""


class Failed(Exception):
    """A request or a response that failed: the unit is tried again later."""

    def __init__(self, code, status=None):
        super().__init__(code)
        self.code, self.status = code, status


# Transport ----------------------------------------------------------------


class _SameHost(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlparse(newurl).hostname != urlparse(req.full_url).hostname:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetcher(timeout=20):
    """fetch(path, params) -> (status, headers, body): one GET, never retried here."""
    opener = build_opener(_SameHost())

    def fetch(path, params=()):
        url = BASE + path + ("?" + urlencode(list(params)) if params else "")
        try:
            with opener.open(Request(url, headers={"Accept": "application/json", "User-Agent": AGENT}), timeout=timeout) as r:
                return r.status, r.headers, r.read(MAX_BYTES + 1)
        except HTTPError as error:
            return error.code, error.headers, (error.read(MAX_BYTES + 1) if error.fp else b"")
        except (URLError, OSError, TimeoutError):
            raise Failed("TRANSPORT_ERROR") from None

    return fetch


def _header(headers, name):
    if headers is None:
        return None
    return headers.get(name) or headers.get(name.lower()) if hasattr(headers, "get") else None


def data_of(status, headers, body):
    """The `data` of a response, or the exception its status says (as the v5 client maps them)."""
    if _header(headers, "x-amzn-waf-action") or (status == 202 and not body):
        raise Blocked("WAF_CHALLENGE", status)
    if status in (403, 429):
        after = _header(headers, "Retry-After")
        raise Blocked(f"HTTP_{status}", status, int(after) if str(after or "").isdigit() else None)
    if status == 404:
        raise Missing()
    if status != 200:
        raise Failed(f"HTTP_{status}", status)
    if len(body) > MAX_BYTES:
        raise Failed("TOO_LARGE", status)
    try:
        payload = json.loads(body)
    except ValueError:
        raise Failed("SCHEMA_CHANGED", status) from None
    if not isinstance(payload, dict) or not payload.get("success") or "data" not in payload:
        raise Failed("SCHEMA_CHANGED", status)
    return payload["data"]


# Reading the responses ------------------------------------------------------


def _day(value):
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _contract_day(value):
    """A calendar date or ISO timestamp in a contract claim, validated in full."""
    if not isinstance(value, str) or not re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}(?:$|T| )", value):
        return None
    try:
        return date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value).date()
    except ValueError:
        return None


def _key(value):
    text = str(value) if value is not None and not isinstance(value, bool) else ""
    return text if re.fullmatch(r"[0-9]{1,10}", text) else None


def _money(money):
    if not isinstance(money, dict) or money.get("value") is None:
        return None
    try:
        value = int(money["value"])
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _container(data, key, kind=list):
    if not isinstance(data, dict):
        raise Failed("SCHEMA_CHANGED")
    value = data.get(key)
    if value is None:
        return kind()
    if not isinstance(value, kind):
        raise Failed("SCHEMA_CHANGED")
    return value


def _obj(value):
    return value if isinstance(value, dict) else {}


def parse_player(record):
    """The facts of a /players record, or None without an id.

    Having both blocks supports the ordinary profile facts. A dated contract additionally
    requires an unambiguous current club, start and expiry. Explicit null supplies no date.
    """
    if not isinstance(record, dict) or not _key(record.get("id")):
        return None
    life = _obj(record.get("lifeDates"))
    attributes = _obj(record.get("attributes"))
    foot = str(_obj(attributes.get("preferredFoot")).get("name") or "").strip().lower()
    height = attributes.get("height")
    height = round(height * 100) if isinstance(height, (int, float)) and not isinstance(height, bool) else None
    assignments = record.get("clubAssignments")
    current = [a for a in assignments if isinstance(a, dict) and a.get("type") == "current"] if isinstance(assignments, list) else []
    spell = current[0] if len(current) == 1 else {}
    club, joined = _key(spell.get("clubId")), _contract_day(spell.get("start"))
    raw_expiry = attributes.get("contractUntil")
    expiry = _contract_day(raw_expiry)
    complete = isinstance(record.get("attributes"), dict) and isinstance(assignments, list)
    dated_contract = complete and club is not None and joined is not None and expiry is not None and joined <= expiry
    undated_assignment = complete and (not current or club is not None) and "contractUntil" in attributes and raw_expiry is None
    contract_issue = None
    if complete and current:
        if "contractUntil" not in attributes:
            contract_issue = "CONTRACT_MISSING"
        elif raw_expiry is not None and not dated_contract:
            contract_issue = "CONTRACT_INVALID"
    value = _obj(record.get("marketValueDetails")).get("current")
    return {
        "complete": complete,
        "dated_contract": dated_contract,
        "undated_assignment": undated_assignment,
        "contract_issue": contract_issue,
        "key": _key(record["id"]),
        "name": record.get("name") if isinstance(record.get("name"), str) else None,
        "birth_date": None if life.get("isDateOfBirthUnknown") else _day(life.get("dateOfBirth")),
        "position": _obj(attributes.get("position")).get("name") or None,
        "height_cm": height if height and 140 <= height <= 220 else None,
        "foot": foot if foot in ("left", "right", "both") else None,
        "contract_until": expiry,
        "club": club,
        "joined_on": joined,
        "value": _money(value),
        "value_on": _day((value or {}).get("determined")) if isinstance(value, dict) else None,
    }


def _squad_age(value):
    try:
        age = round(float(value), 1)
    except (TypeError, ValueError):
        return None
    return age if 14 <= age <= 45 else None


def _size(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 150 else None


def parse_club(record):
    """A club record: its name, country, whether it is a national team, and its squad (the value
    of the squad and of its 18 most valued players, their average age and their number)."""
    if not isinstance(record, dict) or not _key(record.get("id")):
        return None
    base = record.get("baseDetails") or {}
    squad = record.get("squadDetails") if isinstance(record.get("squadDetails"), dict) else {}
    return {"key": _key(record["id"]), "name": record.get("name") if isinstance(record.get("name"), str) else None,
            "country": _key(base.get("countryId")), "national": bool(base.get("isNationalTeam")),
            "squad_value": _money(squad.get("currentMarketValue")), "top18_value": _money(squad.get("top18PlayersMarketValue")),
            "average_age": _squad_age(squad.get("averageAgeDisplay") if squad.get("averageAgeDisplay") is not None else squad.get("averageAge")),
            "squad_size": _size(squad.get("squadSize"))}


def parse_values(data):
    """[(day, value in euros, club key)] of a value history, one per day (the last given)."""
    out = {}
    for entry in _container(data, "history"):
        if not isinstance(entry, dict):
            continue
        money = entry.get("marketValue")
        day, value = _day((money or {}).get("determined") if isinstance(money, dict) else None), _money(money)
        if day and value:
            out[day] = (day, value, _key(entry.get("clubId")))
    return sorted(out.values())


def _free(record):
    """A free transfer: its fee's label says so."""
    fee = _obj(_obj(record.get("details")).get("fee"))
    return str(_obj(fee.get("compact")).get("content") or "").strip().lower() == "free transfer"


def transfer_kind(record):
    kind = _obj(record.get("typeDetails")).get("type") or ""
    if kind == "STANDARD":
        return "free" if _free(record) else "transfer"
    return TRANSFER_KINDS.get(kind)


# The facts a move's record can state; a field it omits or gives as null states nothing. The
# clubs ("from", "to") are written with their canonical club (Reader.move_changes).
MOVE_FACTS = ("date", "season", "from", "to", "kind", "fee", "value", "contract_until")
MOVE_COLUMNS = {"date": "transfer_date", "season": "season_label", "kind": "kind", "fee": "fee_eur",
                "value": "market_value_eur", "contract_until": "contract_until"}


def _move(record, announced):
    """A move's facts as its record states them. The fee is a positive amount, or 0 for a free
    transfer (its label attests it; another 0 is no amount, as for the values). A move of the
    pending list, or marked pending, is announced."""
    details = _obj(record.get("details"))
    display = _obj(details.get("season")).get("display")
    fee = _money(details.get("fee"))
    move = {
        "key": _key(record["id"]), "date": _day(details.get("date")),
        "season": display.strip() if isinstance(display, str) and display.strip() else None,
        "from": _key(_obj(record.get("transferSource")).get("clubId")), "to": _key(_obj(record.get("transferDestination")).get("clubId")),
        "kind": transfer_kind(record), "fee": fee if fee is not None else (0 if _free(record) else None),
        "value": _money(details.get("marketValue")), "contract_until": _day(details.get("contractUntilDate")),
        "pending": announced or bool(details.get("isPending")),
    }
    move["stated"] = frozenset(f for f in MOVE_FACTS if move[f] is not None) | {"pending"}
    return move


def transfer_history(data):
    """The moves of a /transfer/history/player response, one per key, checked whole before
    anything is written; Failed when the response cannot be a whole history: no history object
    or none of its two lists (HISTORY_MISSING), a list or the history of another type
    (SCHEMA_CHANGED), an element without an object or a numeric id (HISTORY_INVALID), one key
    with two different stated facts (HISTORY_CONFLICT). The same move twice is one."""
    if not isinstance(data, dict):
        raise Failed("HISTORY_MISSING" if data is None else "SCHEMA_CHANGED")
    history = data.get("history")
    if history is None:
        raise Failed("HISTORY_MISSING")
    if not isinstance(history, dict):
        raise Failed("SCHEMA_CHANGED")
    lists = {name: history.get(name) for name in ("pending", "terminated")}
    if any(records is not None and not isinstance(records, list) for records in lists.values()):
        raise Failed("SCHEMA_CHANGED")
    if all(records is None for records in lists.values()):
        raise Failed("HISTORY_MISSING")
    moves = {}
    for name, records in lists.items():
        for record in records or []:
            if not isinstance(record, dict) or not _key(record.get("id")):
                raise Failed("HISTORY_INVALID")
            move, seen = _move(record, name == "pending"), moves.get(_key(record["id"]))
            if seen is not None:
                if any(seen[f] != move[f] for f in seen["stated"] & move["stated"]):
                    raise Failed("HISTORY_CONFLICT")
                move = {**seen, **{f: move[f] for f in move["stated"]}, "stated": seen["stated"] | move["stated"]}
            moves[move["key"]] = move
    return list(moves.values())


def parse_transfers(data):
    """The transfers of a history, pending ones included (marked); none for no response."""
    return [] if data is None else transfer_history(data)


def injury_kind(label):
    """injury for a physical label, illness for an illness, None for anything else."""
    text = label or ""
    if ILLNESS.search(text):
        return "illness"
    return "injury" if INJURY.search(text) else None


def parse_injuries(data):
    out = []
    for entry in _container(data, "injuries"):
        if not isinstance(entry, dict):
            continue
        start, end = _day(entry.get("start")), _day(entry.get("end"))
        if start is None:
            continue
        days = (end - start).days + 1 if end else None
        if days is None and isinstance((entry.get("durationDetails") or {}).get("days"), int):
            days = entry["durationDetails"]["days"] + 1
        label = entry.get("name") if isinstance(entry.get("name"), str) else None
        season = entry.get("seasonId")
        out.append({"label": label, "kind": injury_kind(label), "start": start, "end": end, "days": days,
                    "games": entry.get("missedGamesCount") if isinstance(entry.get("missedGamesCount"), int) else None,
                    "season": season if isinstance(season, int) and 1900 <= season <= 2100 else None})
    return out


def is_suspension(name):
    """A suspension of /player/{id}/absence: its name says so (« Yellow card suspension », « Red card suspension »,
    « Indirect card suspension » seen on 24 Nov 2026). The route lists other absences too (national-team call-ups,
    leave): those are no suspension and are read nowhere (FAILURE_MODES.md §59, 59a)."""
    return isinstance(name, str) and "suspension" in name.casefold()


def _count(value):
    """A number of matches as given: an integer of 0 or more (0 stays 0); anything else is unknown (None)."""
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 1000 else None


def parse_suspensions(data):
    """The suspensions of a /player/{id}/absence response (59a, 59b): each one's label, start, end (None: not given, an
    ongoing one's may be), days, matches missed and possible (None: unknown, never 0), Transfermarkt's competition code
    as given and season. An element without an object, a start or a suspension's name is skipped."""
    out = []
    for entry in _container(data, "absences"):
        if not isinstance(entry, dict) or not is_suspension(entry.get("name")):
            continue
        start, end = _day(entry.get("start")), _day(entry.get("end"))
        if start is None:
            continue
        duration = _obj(entry.get("durationDetails")).get("days")
        days = (end - start).days + 1 if end else (duration + 1 if _count(duration) is not None else None)
        if days is not None and not 0 <= days <= SUSPENSION_DAYS_MAX:
            days = None  # 59ap: an end before the start or some 90 years after it gives no duration
        code, season = entry.get("competitionId"), entry.get("seasonId")
        out.append({"label": entry["name"], "start": start, "end": end, "days": days,
                    "games": _count(entry.get("missedGamesCount")), "possible": _count(entry.get("possibleMissingGamesCount")),
                    "competition": code if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9]{1,12}", code) else None,
                    "season": season if isinstance(season, int) and not isinstance(season, bool) and 1900 <= season <= 2100 else None})
    return out


def parse_squad(data):
    out = {}
    for member in _container(data, "squad"):
        if isinstance(member, dict) and _key(member.get("playerId")):
            shirt = member.get("shirtNumber")
            out[_key(member["playerId"])] = shirt if isinstance(shirt, int) and 0 <= shirt < 1000 else None
    return sorted(out.items())


# Links ----------------------------------------------------------------------


def tokens(name):
    return {normalize(part) for part in re.split(r"[\s\-']+", name or "") if len(normalize(part)) >= MIN_TOKEN}


def is_reserve(name):
    return bool(RESERVE.search(name or ""))


def pick_clubs(votes, names, team_names, linked_clubs, linked_teams):
    """votes [(club key, team, players)] -> ({club: (team, players)}, [(club, team, reason)]).
    A club and a team are linked when each is the other's choice: at least CLUB_VOTES players
    and CLUB_SHARE of the club's votes and of the team's; a reserve side is never a first team;
    a club or a team already linked to another makes a conflict."""
    club_total, team_total = Counter(), Counter()
    for club, team, n in votes:
        club_total[club] += n
        team_total[team] += n
    links, conflicts = {}, []
    for club, team, n in sorted(votes, key=lambda v: (-v[2], v[0], v[1])):
        name = names.get(club)
        if name is None or normalize(name) in NO_CLUB or n < CLUB_VOTES:
            continue
        if n < CLUB_SHARE * club_total[club] or n < CLUB_SHARE * team_total[team]:
            continue
        if is_reserve(name) != is_reserve(team_names.get(team)):
            conflicts.append((club, team, "reserve_side"))
            continue
        if linked_clubs.get(club, team) != team or linked_teams.get(team, club) != club:
            conflicts.append((club, team, "already_linked"))
            continue
        if club in links or team in {t for t, _ in links.values()}:
            conflicts.append((club, team, "two_claims"))
            continue
        links[club] = (team, n)
    return links, conflicts


def _age(birth, day):
    return day.year - birth.year - ((day.month, day.day) < (birth.month, birth.day))


def pick_players(ours, theirs):
    """Inside one club: ours [(player, name, short name, birth date, seasons, first day, last
    day)], theirs [(key, name, birth date, seasons)] -> {key: (player, rule)}.
    - the only pair of a birth date with the same name (full or short): club_name_birth;
    - else the only pair of that birth date sharing a name token: club_birth_name_token;
    - a player of ours without a birth date: the same exact name, the only one on both sides
      in the club, the provider listing him in a season he played for us there or the year
      before, the provider's birth date (if any) giving him 15 to 45 at his matches for us:
      club_season_name."""
    def names(*values):
        return {normalize(v) for v in values if v} - {""}

    by_birth_ours, by_birth_theirs = defaultdict(list), defaultdict(list)
    for p in ours:
        if p[3] is not None:
            by_birth_ours[p[3]].append(p)
    for t in theirs:
        if t[2] is not None:
            by_birth_theirs[t[2]].append(t)
    out = {}
    for birth, candidates in by_birth_theirs.items():
        mine = by_birth_ours.get(birth, [])
        pairs = [(t, p) for t in candidates for p in mine if names(t[1]) & names(p[1], p[2])]
        if len(pairs) == 1:
            out[pairs[0][0][0]] = (pairs[0][1][0], "club_name_birth")
        elif not pairs and len(candidates) == 1 and len(mine) == 1 and tokens(candidates[0][1]) & (tokens(mine[0][1]) | tokens(mine[0][2])):
            out[candidates[0][0]] = (mine[0][0], "club_birth_name_token")
    # Without a birth date of ours: the exact name, each the only one of it in the club.
    our, their = {p[0]: p for p in ours}, {t[0]: t for t in theirs}
    ours_by_name, theirs_by_name = defaultdict(set), defaultdict(set)
    for p in ours:
        for n in names(p[1], p[2]):
            ours_by_name[n].add(p[0])
    for t in theirs:
        for n in names(t[1]):
            theirs_by_name[n].add(t[0])
    linked = {p for p, _ in out.values()}
    for n, mine in ours_by_name.items():
        found = theirs_by_name.get(n, set())
        if len(mine) != 1 or len(found) != 1:
            continue
        p, t = our[next(iter(mine))], their[next(iter(found))]
        if p[3] is not None or t[0] in out or p[0] in linked:
            continue
        if not any(y in (s_, s_ - 1) for y in t[3] for s_ in p[4]):
            continue
        if t[2] is not None and not (MIN_AGE <= _age(t[2], p[5]) and _age(t[2], p[6]) <= MAX_AGE):
            continue
        out[t[0]] = (p[0], "club_season_name")
        linked.add(p[0])
    return out


def pick_search(ours, candidates):
    """ours {name: player} (exact names of our club's players of the season, each the only one);
    candidates [(club key, {name: member key})] -> (club key, matches) when one candidate alone
    has at least SEARCH_MATCHES of them, else None."""
    counts = sorted(((sum(1 for n in members if n in ours), club) for club, members in candidates), reverse=True)
    if not counts or counts[0][0] < SEARCH_MATCHES or (len(counts) > 1 and counts[1][0] >= SEARCH_MATCHES):
        return None
    return counts[0][1], counts[0][0]


# The reader -------------------------------------------------------------------


def _utc(clock=None):
    return clock() if clock else datetime.now(timezone.utc)


class Reader:
    def __init__(self, conn, fetch=None, *, interval=INTERVAL, jitter=JITTER, sleep=time.sleep, clock=None, monotonic=time.monotonic, log=print):
        self.conn, self.fetch = conn, fetch or fetcher()
        self.interval, self.jitter, self.sleep, self.clock, self.monotonic, self.log = interval, jitter, sleep, clock, monotonic, log
        self._last = None
        self._schema_errors = 0
        self._high_priority_streak = 0
        self._fairness_last = False
        self._has_reep_links_cache = None
        self.counts = Counter()

    def now(self):
        return _utc(self.clock)

    # Requests -------------------------------------------------------------

    def get(self, path, params=()):
        if self._last is not None:
            self.sleep(max(0.0, self.interval + random.uniform(0, self.jitter) - (self.monotonic() - self._last)))
        self._last = self.monotonic()
        self.counts["requests"] += 1
        self.conn.execute("UPDATE ops.transfermarkt_state SET last_request_at = now(), requests = requests + 1 WHERE id = 1")
        status, headers, body = self.fetch(path, params)
        return data_of(status, headers, body)

    # State ------------------------------------------------------------------

    def state(self):
        return self.conn.execute(
            "SELECT paused_until, blocked_since, blocks_in_row, gave_up_at, last_request_at, planned_at FROM ops.transfermarkt_state WHERE id = 1"
        ).fetchone()

    def blocked(self, error):
        now = self.now()
        _, since, blocks, *_ = self.state()
        pause = min(PAUSE_FIRST * 2 ** blocks, PAUSE_MAX)
        if error.retry_after:
            pause = max(pause, timedelta(seconds=min(error.retry_after, PAUSE_MAX.total_seconds())))
        since = since or now
        give_up = blocks + 1 >= GIVE_UP_BLOCKS or now - since >= GIVE_UP_AFTER
        with self.conn.transaction():
            self.conn.execute("INSERT INTO ops.transfermarkt_blocks(resume_at, http_status, reason) VALUES (%s, %s, %s)",
                              (now + pause, error.status, error.reason))
            self.conn.execute(
                """UPDATE ops.transfermarkt_state SET paused_until = %s, blocked_since = %s, blocks_in_row = blocks_in_row + 1,
                     gave_up_at = CASE WHEN %s THEN %s ELSE gave_up_at END WHERE id = 1""",
                (now + pause, since, give_up, now),
            )
        self.log(f"transfermarkt blocked reason={error.reason} status={error.status} pause_h={pause.total_seconds() / 3600:.1f} gave_up={give_up}", flush=True)

    def cleared(self):
        self.conn.execute("UPDATE ops.transfermarkt_state SET blocks_in_row = 0, blocked_since = NULL WHERE id = 1 AND blocks_in_row > 0")

    # Planning ----------------------------------------------------------------

    def current_season(self):
        return self.conn.execute("SELECT max(season_id) FROM core.matches WHERE status = 'finished'").fetchone()[0]

    def plan(self, *, link=False):
        """Links from the snapshot, clubs and squads (daily, `link`), quarantines, and the units
        of every link and every club met. Pending squad profiles can gain priority in place."""
        now = self.now()
        with self.conn.transaction():
            self.conn.execute("SET LOCAL lock_timeout = '5s'")
            self.seed_snapshot()
            if link:
                self.link_clubs()
                self.link_players()
            self.quarantine()
            queued = self.enqueue(now)
            focused = self.focus(now)
            self.conn.execute("UPDATE ops.transfermarkt_state SET planned_at = %s WHERE id = 1", (now,))
        self.log(f"transfermarkt planned queued={queued} focused={focused} link={link}", flush=True)
        return queued

    def _has_reep_links(self):
        if self._has_reep_links_cache:
            return True
        found = bool(
            self.conn.execute("SELECT to_regclass('ops.reep_links') IS NOT NULL").fetchone()[0]
        )
        if found:
            self._has_reep_links_cache = True
        return found

    def _quarantine_anti_join(self, entity_type, *, key_expr=None, entity_expr=None):
        """SQL predicate excluding key-level AND entity-level quarantines across ops.provider_links and ops.reep_links (P1-10)."""
        if entity_type not in ("player", "team"):
            raise ValueError(entity_type)
        pl_conds, rl_conds = [], []
        if key_expr is not None:
            pl_conds.append(f"_ql_pl.provider_key = {key_expr}")
            rl_conds.append(f"_ql_rl.target_key = {key_expr}")
        if entity_expr is not None:
            pl_conds.append(f"_ql_pl.entity_id = {entity_expr}")
            rl_conds.append(f"_ql_rl.entity_id = {entity_expr}")
        if not pl_conds:
            raise ValueError("key_expr or entity_expr required")
        clause = (
            f"NOT EXISTS ("
            f"SELECT 1 FROM ops.provider_links _ql_pl "
            f"WHERE _ql_pl.entity_type = '{entity_type}' AND _ql_pl.provider = 'transfermarkt' "
            f"AND _ql_pl.quarantined_at IS NOT NULL AND ({' OR '.join(pl_conds)}))"
        )
        if self._has_reep_links():
            clause += (
                f" AND NOT EXISTS ("
                f"SELECT 1 FROM ops.reep_links _ql_rl "
                f"WHERE _ql_rl.entity_type = '{entity_type}' AND _ql_rl.target_provider = 'transfermarkt' "
                f"AND _ql_rl.status = 'quarantined' AND ({' OR '.join(rl_conds)}))"
            )
        return clause

    def _link(self, entity_type, key, entity, rule, evidence=0):
        """Write a link unless the key or the entity already has one or is quarantined (links never move); atomic ON CONFLICT RETURNING."""
        taken = self.conn.execute(
            """SELECT 1 FROM core.provider_ids WHERE entity_type = %s AND provider = %s
               AND (provider_key = %s OR (entity_id = %s AND is_current))""", (entity_type, PROVIDER, key, entity)).fetchone()
        if taken:
            return False
        if entity_type in ("player", "team"):
            q_clause = self._quarantine_anti_join(entity_type, key_expr="%s", entity_expr="%s")
            q_params = (key, entity, key, entity) if "ops.reep_links" in q_clause else (key, entity)
            if not self.conn.execute(f"SELECT {q_clause}", q_params).fetchone()[0]:
                return False
        claimed = self.conn.execute(
            """INSERT INTO core.provider_ids(entity_type, provider, provider_key, entity_id)
               VALUES (%s, %s, %s, %s)
               ON CONFLICT DO NOTHING
               RETURNING entity_id""",
            (entity_type, PROVIDER, key, entity),
        ).fetchone()
        if not claimed:
            return False
        self.conn.execute(
            """INSERT INTO ops.provider_links(entity_type, provider, provider_key, entity_id, rule, evidence) VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT DO NOTHING""", (entity_type, PROVIDER, key, entity, rule, evidence))
        return True

    def seed_snapshot(self):
        rows = self.conn.execute(
            """SELECT o.source_player_id, o.player_id FROM core.player_fact_observations o
               WHERE o.source = 'transfermarkt_snapshot'
                 AND NOT EXISTS (SELECT 1 FROM core.provider_ids i WHERE i.entity_type = 'player' AND i.provider = 'transfermarkt'
                                 AND (i.provider_key = o.source_player_id OR (i.entity_id = o.player_id AND i.is_current)))"""
        ).fetchall()
        return sum(self._link("player", key, player, "snapshot") for key, player in rows)

    def link_clubs(self):
        """A vote: a linked player seen at a provider club while he played for one of our teams
        (within SPAN_MARGIN days of his matches there). He is seen at a club by each valuation
        (the club of its day) and, since 16 Nov 2026, by his profile (his club on the day it was
        read): the profiles are read before the value histories, and a player's current club
        is the same fact as his latest valuation's. A doubted (quarantined) player never votes."""
        player_q = self._quarantine_anti_join("player", key_expr="i.provider_key", entity_expr="i.entity_id")
        votes = self.conn.execute(
            f"""WITH linked AS (
                 SELECT i.entity_id AS player_id, i.provider_key FROM core.provider_ids i
                 WHERE i.entity_type = 'player' AND i.provider = 'transfermarkt' AND i.is_current
                   AND {player_q}),
               spans AS (
                 SELECT s.player_id, s.team_id, s.season_id, min(m.match_date) AS first_day, max(m.match_date) AS last_day
                 FROM core.player_match_stats s
                 JOIN linked l ON l.player_id = s.player_id
                 JOIN core.matches m ON m.id = s.match_id AND m.season_id = s.season_id
                 JOIN core.teams t ON t.id = s.team_id AND t.is_national IS NOT TRUE
                 WHERE s.minutes_played > 0 AND m.match_date IS NOT NULL
                 GROUP BY 1, 2, 3),
               seen AS (
                 SELECT v.player_id, v.provider_club, v.valued_at AS day FROM core.player_market_values v
                 WHERE v.source = 'transfermarkt' AND v.provider_club IS NOT NULL
                 UNION ALL
                 SELECT l.player_id, pp.provider_club, pp.read_on FROM linked l
                 JOIN core.provider_players pp ON pp.provider = 'transfermarkt' AND pp.provider_key = l.provider_key
                 WHERE pp.provider_club IS NOT NULL)
               SELECT o.provider_club, sp.team_id, count(DISTINCT o.player_id)::int
               FROM seen o
               JOIN spans sp ON sp.player_id = o.player_id AND o.day BETWEEN sp.first_day - %s::int AND sp.last_day + %s::int
               JOIN core.provider_clubs c ON c.provider = 'transfermarkt' AND c.provider_key = o.provider_club AND c.is_national IS NOT TRUE
               GROUP BY 1, 2""", (SPAN_MARGIN, SPAN_MARGIN)).fetchall()
        names = dict(self.conn.execute("SELECT provider_key, name FROM core.provider_clubs WHERE provider = 'transfermarkt'").fetchall())
        teams = {team for _, team, _ in votes}
        team_names = dict(self.conn.execute("SELECT id, name FROM core.teams WHERE id = ANY(%s)", (sorted(teams),)).fetchall()) if teams else {}
        linked = self.conn.execute("SELECT provider_key, entity_id FROM core.provider_ids WHERE entity_type = 'team' AND provider = 'transfermarkt' AND is_current").fetchall()
        links, conflicts = pick_clubs(votes, names, team_names, dict(linked), {t: k for k, t in linked})
        written = sum(self._link("team", club, team, "club_votes", n) for club, (team, n) in links.items())
        self.attach_teams()
        for club, team, reason in conflicts:
            self.conn.execute(
                """INSERT INTO ops.provider_link_conflicts(entity_type, provider, provider_key, entity_id, reason) VALUES ('team', %s, %s, %s, %s)
                   ON CONFLICT DO NOTHING""", (PROVIDER, club, team, reason))
        return written

    def attach_teams(self):
        """The values and transfers read before their club was linked: our team set now (excluding quarantined links by key or entity, PN-61, P1-10)."""
        team_q = self._quarantine_anti_join("team", key_expr="i.provider_key", entity_expr="i.entity_id")
        link = f"""FROM core.provider_ids i
                  WHERE i.entity_type = 'team' AND i.provider = 'transfermarkt' AND i.is_current
                    AND {team_q}"""
        return sum(self.conn.execute(sql).rowcount for sql in (
            f"""UPDATE core.player_market_values v SET team_id = i.entity_id {link}
                AND i.provider_key = v.provider_club AND v.source = 'transfermarkt' AND v.team_id IS NULL""",
            f"""UPDATE core.player_transfers t SET from_team_id = i.entity_id {link}
                AND i.provider_key = t.from_provider_club AND t.source = 'transfermarkt' AND t.from_team_id IS NULL""",
            f"""UPDATE core.player_transfers t SET to_team_id = i.entity_id {link}
                AND i.provider_key = t.to_provider_club AND t.source = 'transfermarkt' AND t.to_team_id IS NULL""",
        ))

    def link_players(self):
        team_q = self._quarantine_anti_join("team", key_expr="c.provider_key", entity_expr="c.entity_id")
        player_ent_q = self._quarantine_anti_join("player", entity_expr="p.id")
        player_key_q = self._quarantine_anti_join("player", key_expr="q.player_key")
        ours, theirs = defaultdict(list), defaultdict(list)
        for club, player, name, short, birth, seasons, first, last in self.conn.execute(
            f"""WITH clubs AS (SELECT c.provider_key AS club, c.entity_id AS team FROM core.provider_ids c
                              WHERE c.entity_type = 'team' AND c.provider = 'transfermarkt' AND c.is_current
                                AND {team_q}),
                    played AS (SELECT c.club, s.player_id, array_agg(DISTINCT s.season_id) AS seasons, min(m.match_date) AS first_day,
                                 max(m.match_date) AS last_day
                               FROM core.player_match_stats s JOIN clubs c ON c.team = s.team_id
                               JOIN core.matches m ON m.id = s.match_id AND m.season_id = s.season_id
                               WHERE s.minutes_played > 0 AND m.match_date IS NOT NULL GROUP BY 1, 2)
               SELECT u.club, p.id, p.name, p.short_name, p.birth_date, u.seasons, u.first_day, u.last_day
               FROM played u JOIN core.players p ON p.id = u.player_id
               WHERE NOT EXISTS (SELECT 1 FROM core.provider_ids i WHERE i.entity_type = 'player' AND i.provider = 'transfermarkt'
                                 AND i.entity_id = p.id AND i.is_current)
                 AND {player_ent_q}"""
        ).fetchall():
            ours[club].append((player, name, short, birth, set(seasons), first, last))
        for club, key, name, birth, seasons in self.conn.execute(
            f"""SELECT q.club_key, q.player_key, pp.name, pp.birth_date, array_agg(DISTINCT q.season_year) FROM core.provider_squads q
               JOIN core.provider_ids c ON c.entity_type = 'team' AND c.provider = 'transfermarkt' AND c.provider_key = q.club_key AND c.is_current
               JOIN core.provider_players pp ON pp.provider = q.provider AND pp.provider_key = q.player_key
               WHERE q.provider = 'transfermarkt' AND q.absent_since IS NULL
                 AND {team_q}
                 AND {player_key_q}
                 AND NOT EXISTS (SELECT 1 FROM core.provider_ids i WHERE i.entity_type = 'player' AND i.provider = 'transfermarkt'
                                 AND i.provider_key = q.player_key)
               GROUP BY 1, 2, 3, 4"""
        ).fetchall():
            theirs[club].append((key, name, birth, set(seasons)))
        claims, found = defaultdict(set), {}
        for club in theirs:
            for key, (player, rule) in pick_players(ours.get(club, []), theirs[club]).items():
                claims[key].add(player)
                claims[("player", player)].add(key)
                found[key] = (player, rule)
        # Across clubs, a key claimed for two players, or a player for two keys, links nobody.
        return sum(self._link("player", key, player, rule, 1) for key, (player, rule) in found.items()
                   if len(claims[key]) == 1 and len(claims[("player", player)]) == 1)

    def quarantine(self):
        """A link whose provider's birth date differs from ours: doubted, shown nowhere."""
        q_rows = self.conn.execute(
            """INSERT INTO ops.provider_links(entity_type, provider, provider_key, entity_id, rule, quarantined_at, quarantine_reason)
               SELECT 'player', 'transfermarkt', i.provider_key, i.entity_id, 'unknown', now(), 'birth_date_differs'
               FROM core.provider_ids i
               JOIN core.provider_players pp ON pp.provider = 'transfermarkt' AND pp.provider_key = i.provider_key
               JOIN core.players p ON p.id = i.entity_id
               WHERE i.entity_type = 'player' AND i.provider = 'transfermarkt' AND i.is_current
                 AND pp.birth_date IS NOT NULL AND p.birth_date IS NOT NULL AND pp.birth_date <> p.birth_date
               ON CONFLICT (entity_type, provider, provider_key) DO UPDATE SET quarantined_at = coalesce(ops.provider_links.quarantined_at, now()),
                 quarantine_reason = coalesce(ops.provider_links.quarantine_reason, 'birth_date_differs')
               WHERE ops.provider_links.quarantined_at IS NULL
               RETURNING provider_key"""
        ).fetchall()
        if self._has_reep_links():
            # Universal lock order: ops.provider_links (locked above) -> ops.reep_links in ascending
            # (entity_id, target_provider, target_key) order (matches rebind_reep_links_on_merge!).
            self.conn.execute(
                """WITH targets AS (
                     SELECT rl.entity_type, rl.target_provider, rl.target_key,
                            CASE
                              WHEN coalesce(pl.quarantine_reason, '') ~ '^[a-z_]{1,40}$' THEN pl.quarantine_reason
                              ELSE 'birth_date_differs'
                            END AS q_reason
                     FROM ops.reep_links rl
                     JOIN ops.provider_links pl
                       ON pl.entity_type = rl.entity_type
                      AND pl.provider = rl.target_provider
                      AND pl.provider_key = rl.target_key
                     WHERE rl.entity_type = 'player'
                       AND rl.target_provider = 'transfermarkt'
                       AND rl.status <> 'quarantined'
                       AND pl.quarantined_at IS NOT NULL
                     ORDER BY rl.entity_id, rl.target_provider::text, rl.target_key
                     FOR UPDATE OF rl
                   )
                   UPDATE ops.reep_links rl
                   SET status = 'quarantined',
                       status_reason = t.q_reason,
                       updated_at = now()
                   FROM targets t
                   WHERE rl.entity_type = t.entity_type
                     AND rl.target_provider = t.target_provider
                     AND rl.target_key = t.target_key"""
            )
        return len(q_rows)

    def enqueue(self, now):
        current = self.current_season()
        if current is None:
            return 0
        player_q = self._quarantine_anti_join("player", key_expr="i.provider_key", entity_expr="i.entity_id")
        team_q = self._quarantine_anti_join("team", key_expr="i.provider_key", entity_expr="i.entity_id")
        team_ent_q = self._quarantine_anti_join("team", entity_expr="t.id")
        queued = 0
        # Every linked player, not doubted (by key OR entity): his four units, priority by his last season played.
        queued += self.conn.execute(
            f"""WITH players AS (
                 SELECT i.provider_key, (SELECT max(s.season_id) FROM core.player_match_stats s WHERE s.player_id = i.entity_id AND s.minutes_played > 0) AS last
                 FROM core.provider_ids i
                 WHERE i.entity_type = 'player' AND i.provider = 'transfermarkt' AND i.is_current
                   AND NOT EXISTS (SELECT 1 FROM ops.transfermarkt_reads r WHERE r.kind = 'injuries' AND r.provider_key = i.provider_key)
                   AND {player_q})
               INSERT INTO ops.transfermarkt_reads(kind, provider_key, priority, next_due_at)
               SELECT k.kind, p.provider_key, least(9, greatest(1, %s - coalesce(p.last, %s - 8) + 1)), %s
               FROM players p CROSS JOIN (VALUES ('profile'), ('values'), ('transfers'), ('injuries')) k(kind)
               ON CONFLICT DO NOTHING""", (current, current, now)).rowcount
        # Every linked player, not doubted (by key OR entity), without a suspensions unit (the players queued before 174 included): his
        # suspensions, at his injuries' priority when he has that unit (FAILURE_MODES.md §59, 59l). Its first due time is
        # spread over its period by the player's key (59ah: hashtext, the same key the same offset), so the backlog of
        # the players already linked is read at the injuries' cruising pace, not before every other unit at once.
        queued += self.conn.execute(
            f"""WITH new AS (
                 SELECT i.provider_key, coalesce(
                   (SELECT r.priority FROM ops.transfermarkt_reads r WHERE r.kind = 'injuries' AND r.provider_key = i.provider_key),
                   least(9, greatest(1, %(current)s - coalesce((SELECT max(s.season_id) FROM core.player_match_stats s
                                                               WHERE s.player_id = i.entity_id AND s.minutes_played > 0),
                                                              %(current)s - 8) + 1))) AS priority
                 FROM core.provider_ids i
                 WHERE i.entity_type = 'player' AND i.provider = 'transfermarkt' AND i.is_current
                   AND NOT EXISTS (SELECT 1 FROM ops.transfermarkt_reads r WHERE r.kind = 'suspensions' AND r.provider_key = i.provider_key)
                   AND {player_q})
               INSERT INTO ops.transfermarkt_reads(kind, provider_key, priority, next_due_at)
               SELECT 'suspensions', n.provider_key, n.priority,
                 %(now)s::timestamptz + (abs(hashtext(n.provider_key)::bigint)
                                         %% (86400 * (%(periods)s::int[])[least(n.priority, 4)])) * interval '1 second'
               FROM new n
               ON CONFLICT DO NOTHING""", {"current": current, "now": now, "periods": list(PERIODS["suspensions"])}).rowcount
        # Every linked club, not doubted (by key OR entity): its squads of the seasons the base holds of it, and the year before
        # (a calendar-year league is the provider's year before).
        queued += self.conn.execute(
            f"""WITH seasons AS (SELECT DISTINCT v.team, m.season_id FROM core.matches m
                                CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) v(team))
               INSERT INTO ops.transfermarkt_reads(kind, provider_key, priority, next_due_at)
               SELECT DISTINCT 'squad', i.provider_key || ':' || y.year, least(9, greatest(1, %s - y.year + 1))::smallint, %s::timestamptz
               FROM core.provider_ids i
               JOIN seasons s ON s.team = i.entity_id
               CROSS JOIN LATERAL (VALUES (s.season_id), (s.season_id - 1)) y(year)
               WHERE i.entity_type = 'team' AND i.provider = 'transfermarkt' AND i.is_current AND y.year <= %s AND y.year >= %s
                 AND {team_q}
               ON CONFLICT DO NOTHING""", (current, now, current, SQUAD_YEARS[0])).rowcount
        # Every club of ours no link reached (and not quarantined): its search, priority by its last season.
        queued += self.conn.execute(
            f"""WITH last AS (SELECT v.team, max(m.season_id) AS season FROM core.matches m
                             CROSS JOIN LATERAL (VALUES (m.home_team_id), (m.away_team_id)) v(team) WHERE v.team IS NOT NULL GROUP BY 1)
               INSERT INTO ops.transfermarkt_reads(kind, provider_key, priority, next_due_at)
               SELECT 'search', t.id::text, least(9, greatest(1, %s - l.season + 1))::smallint, %s::timestamptz
               FROM last l JOIN core.teams t ON t.id = l.team AND t.is_national IS NOT TRUE
               WHERE NOT EXISTS (SELECT 1 FROM core.provider_ids i WHERE i.entity_type = 'team' AND i.provider = 'transfermarkt'
                                 AND i.entity_id = t.id AND i.is_current)
                 AND {team_ent_q}
               ON CONFLICT DO NOTHING""", (current, now)).rowcount
        # Every club met (a valuation, a transfer, a squad, a player's club) without a name (not key/entity quarantined).
        club_k_q = self._quarantine_anti_join("team", key_expr="k.club")
        club_ent_q = self._quarantine_anti_join("team", entity_expr="_ql_ci.entity_id")
        queued += self.conn.execute(
            f"""INSERT INTO ops.transfermarkt_reads(kind, provider_key, priority, next_due_at)
               SELECT DISTINCT 'club', k.club, 1, %s::timestamptz FROM (
                 SELECT provider_club AS club FROM core.player_market_values WHERE source = 'transfermarkt' AND provider_club IS NOT NULL
                 UNION SELECT from_provider_club FROM core.player_transfers WHERE source = 'transfermarkt' AND from_provider_club IS NOT NULL
                 UNION SELECT to_provider_club FROM core.player_transfers WHERE source = 'transfermarkt' AND to_provider_club IS NOT NULL
                 UNION SELECT club_key FROM core.provider_squads WHERE provider = 'transfermarkt'
                 UNION SELECT provider_club FROM core.provider_players WHERE provider = 'transfermarkt' AND provider_club IS NOT NULL) k
               WHERE NOT EXISTS (SELECT 1 FROM core.provider_clubs c WHERE c.provider = 'transfermarkt' AND c.provider_key = k.club)
                 AND {club_k_q}
                 AND NOT EXISTS (
                   SELECT 1 FROM core.provider_ids _ql_ci
                   WHERE _ql_ci.entity_type = 'team' AND _ql_ci.provider = 'transfermarkt'
                     AND _ql_ci.provider_key = k.club AND _ql_ci.is_current
                     AND NOT ({club_ent_q})
                 )
               ON CONFLICT DO NOTHING""", (now,)).rowcount
        # Every unread squad profile (not key- or entity-quarantined), at its best squad priority. Keep its original due time
        # and retry state. A completed read (including a recorded 404) keeps its own schedule.
        squad_player_q = self._quarantine_anti_join("player", key_expr="q.player_key")
        squad_player_ent_q = self._quarantine_anti_join("player", entity_expr="_ql_pi.entity_id")
        queued += self.conn.execute(
            f"""INSERT INTO ops.transfermarkt_reads AS queued(kind, provider_key, priority, next_due_at)
               SELECT 'profile', q.player_key, min(least(9, greatest(1, %s - q.season_year + 1)))::smallint, %s::timestamptz
               FROM core.provider_squads q
               WHERE q.provider = 'transfermarkt'
                 AND NOT EXISTS (SELECT 1 FROM core.provider_players pp WHERE pp.provider = 'transfermarkt' AND pp.provider_key = q.player_key)
                 AND {squad_player_q}
                 AND NOT EXISTS (
                   SELECT 1 FROM core.provider_ids _ql_pi
                   WHERE _ql_pi.entity_type = 'player' AND _ql_pi.provider = 'transfermarkt'
                     AND _ql_pi.provider_key = q.player_key AND _ql_pi.is_current
                     AND NOT ({squad_player_ent_q})
                 )
               GROUP BY q.player_key
               ON CONFLICT (kind, provider_key) DO UPDATE SET priority = EXCLUDED.priority
               WHERE queued.read_at IS NULL AND queued.priority > EXCLUDED.priority""", (current, now)).rowcount
        return queued

    def focus(self, now):
        """The daily level above priority 1 (FAILURE_MODES.md §59, 59o–59v): the FOCUS_KINDS units of the FOCUS_PLAYERS
        players with the most minutes of the season in progress at each linked club whose next match not started kicks
        off within FOCUS_HORIZON (at most FOCUS_CLUBS_MAX clubs, the soonest first) carry that kick-off (focus_until);
        every other unit loses it. A healthy unit entering the focus is due again FOCUS_PERIOD after its last read, at
        once when it was never read (59ai: its spread first due time does not hold); a failing one keeps its wait. No unit is added. Returns the units in focus."""
        current = self.current_season()
        team_q = self._quarantine_anti_join("team", key_expr="i.provider_key", entity_expr="i.entity_id")
        player_q = self._quarantine_anti_join("player", key_expr="i.provider_key", entity_expr="i.entity_id")
        rows = [] if current is None else self.conn.execute(
            f"""WITH clubs AS (
                 SELECT i.entity_id AS team, min(m.kickoff_at) AS kickoff
                 FROM core.provider_ids i
                 JOIN core.matches m ON m.home_team_id = i.entity_id OR m.away_team_id = i.entity_id
                 WHERE i.entity_type = 'team' AND i.provider = 'transfermarkt' AND i.is_current
                   AND {team_q}
                   AND m.status = 'not_started' AND m.kickoff_at > %(now)s AND m.kickoff_at <= %(until)s
                 GROUP BY 1 ORDER BY 2, 1 LIMIT %(clubs)s),
               ranked AS (
                 SELECT c.team, c.kickoff, s.player_id,
                   row_number() OVER (PARTITION BY c.team ORDER BY sum(s.minutes_played) DESC, s.player_id) AS rank
                 FROM clubs c
                 JOIN core.player_match_stats s ON s.team_id = c.team AND s.season_id = %(season)s AND s.minutes_played > 0
                 GROUP BY c.team, c.kickoff, s.player_id)
               SELECT i.provider_key, min(r.kickoff)
               FROM ranked r
               JOIN core.provider_ids i ON i.entity_type = 'player' AND i.provider = 'transfermarkt' AND i.entity_id = r.player_id
                 AND i.is_current
               WHERE r.rank <= %(players)s
                 AND {player_q}
               GROUP BY 1""",
            {"now": now, "until": now + FOCUS_HORIZON, "clubs": FOCUS_CLUBS_MAX, "season": current, "players": FOCUS_PLAYERS}).fetchall()
        keys, kickoffs = [k for k, _ in rows], [t for _, t in rows]
        self.conn.execute(
            """UPDATE ops.transfermarkt_reads SET focus_until = NULL
               WHERE focus_until IS NOT NULL AND NOT (kind = ANY(%s) AND provider_key = ANY(%s))""", (list(FOCUS_KINDS), keys))
        self.conn.execute(
            """UPDATE ops.transfermarkt_reads r SET focus_until = f.kickoff,
                 next_due_at = CASE WHEN r.attempts = 0 THEN least(r.next_due_at, coalesce(r.read_at + %(period)s, %(now)s))
                                    ELSE r.next_due_at END
               FROM unnest(%(keys)s::text[], %(kickoffs)s::timestamptz[]) f(key, kickoff)
               WHERE r.kind = ANY(%(kinds)s) AND r.provider_key = f.key
                 AND (r.focus_until IS DISTINCT FROM f.kickoff
                      OR (r.attempts = 0 AND r.next_due_at > coalesce(r.read_at + %(period)s, %(now)s)))""",
            {"period": FOCUS_PERIOD, "now": now, "keys": keys, "kickoffs": kickoffs, "kinds": list(FOCUS_KINDS)})
        return self.conn.execute("SELECT count(*) FROM ops.transfermarkt_reads WHERE focus_until IS NOT NULL").fetchone()[0]

    # Units --------------------------------------------------------------------

    def _low_priority_batch(self, *, starved_only=False):
        """Fetch one bounded fairness slice of due priority-9 units (oldest unread club/profile first, never displaced by refreshes, P1-10)."""
        if starved_only:
            row = self.conn.execute(
                """SELECT kind, provider_key, priority FROM ops.transfermarkt_reads
                   WHERE priority = 9 AND kind IN ('profile', 'club') AND read_at IS NULL
                     AND next_due_at <= now() - %s::interval
                   ORDER BY next_due_at, array_position(ARRAY['profile', 'club']::text[], kind) LIMIT 1""",
                (LOW_PRIORITY_STARVATION_AGE,),
            ).fetchone()
        else:
            row = self.conn.execute(
                """SELECT kind, provider_key, priority FROM ops.transfermarkt_reads
                   WHERE priority = 9 AND next_due_at <= now()
                   ORDER BY (read_at IS NOT NULL),
                            CASE WHEN kind IN ('profile', 'club') THEN 0 ELSE 1 END,
                            next_due_at,
                            array_position(%s::text[], kind) LIMIT 1""",
                (list(KINDS),),
            ).fetchone()
        if row is None:
            return None, []
        kind, key, priority = row
        if kind not in ("profile", "club"):
            return kind, [(key, priority)]
        if starved_only:
            rows = self.conn.execute(
                """SELECT provider_key, priority FROM ops.transfermarkt_reads
                   WHERE kind = %s AND priority = 9 AND read_at IS NULL
                     AND next_due_at <= now() - %s::interval
                   ORDER BY next_due_at LIMIT %s""",
                (kind, LOW_PRIORITY_STARVATION_AGE, BATCH),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """SELECT provider_key, priority FROM ops.transfermarkt_reads
                   WHERE kind = %s AND priority = 9 AND next_due_at <= now()
                   ORDER BY (read_at IS NOT NULL), next_due_at LIMIT %s""",
                (kind, BATCH),
            ).fetchall()
        return kind, rows

    def next_units(self):
        """The next due unit, or for a profile or a club the next due hundred of them. A due unit in focus first (59u).

        Grants a bounded fairness turn to priority-9 reverse-TM reads every LOW_PRIORITY_FAIRNESS_EVERY non-focus
        high-priority dispatches (and once on fresh startup for unread profile/club batches overdue >= LOW_PRIORITY_STARVATION_AGE)
        so priority-1 /quick-search never permanently starves priority-9 reads (P1-10).
        """
        row = self.conn.execute(
            """SELECT kind, provider_key, priority FROM ops.transfermarkt_reads WHERE focus_until > now() AND next_due_at <= now()
               ORDER BY focus_until, next_due_at LIMIT 1""").fetchone()
        if row is not None:
            return row[0], [(row[1], row[2])]

        if self._high_priority_streak >= LOW_PRIORITY_FAIRNESS_EVERY:
            f_kind, f_units = self._low_priority_batch(starved_only=False)
            self._high_priority_streak = 0
            if f_units:
                self._fairness_last = True
                return f_kind, f_units
        elif self._high_priority_streak == 0 and not self._fairness_last:
            f_kind, f_units = self._low_priority_batch(starved_only=True)
            if f_units:
                self._fairness_last = True
                return f_kind, f_units

        row = self.conn.execute(
            """SELECT kind, provider_key, priority FROM ops.transfermarkt_reads WHERE next_due_at <= now()
               ORDER BY priority, array_position(%s::text[], kind), next_due_at LIMIT 1""", (list(KINDS),)).fetchone()
        if row is None:
            return None, []
        kind, key, priority = row
        if priority < 9:
            self._high_priority_streak += 1
            self._fairness_last = False
        else:
            self._high_priority_streak = 0
            self._fairness_last = True
        if kind not in ("profile", "club"):
            return kind, [(key, priority)]
        rows = self.conn.execute(
            """SELECT provider_key, priority FROM ops.transfermarkt_reads WHERE kind = %s AND next_due_at <= now()
               ORDER BY priority, next_due_at LIMIT %s""", (kind, BATCH)).fetchall()
        return kind, rows

    def done(self, kind, key, priority, written, *, status=200, error=None, again=None, accepted=True):
        """The unit's attempt recorded and its next read planned. Not `accepted` (a refusal kept on this schedule): its
        read_at and rows_written stay those of the last accepted read, as after `failed`."""
        now = self.now()
        # A unit in focus read on its ordinary schedule comes back within FOCUS_PERIOD (59r); a given wait (a 404) stays.
        focusable = again is None and kind in FOCUS_KINDS
        if again is None:
            days = PERIODS[kind][min(priority, 4) - 1]
            again = timedelta(days=days)
        self.conn.execute(
            """UPDATE ops.transfermarkt_reads SET read_at = CASE WHEN %s THEN %s ELSE read_at END,
                 next_due_at = CASE WHEN %s AND focus_until > %s THEN least(%s, %s) ELSE %s END,
                 attempts = CASE WHEN %s::text IS NULL THEN 0 ELSE attempts + 1 END, last_http_status = %s, error_code = %s,
                 rows_written = CASE WHEN %s THEN %s ELSE rows_written END WHERE kind = %s AND provider_key = %s""",
            (accepted, now, focusable, now, now + again, now + FOCUS_PERIOD, now + again, error, status, error, accepted, written, kind, key))

    def failed(self, kind, units, error):
        for key, _ in units:
            attempts = self.conn.execute("SELECT attempts FROM ops.transfermarkt_reads WHERE kind = %s AND provider_key = %s", (kind, key)).fetchone()
            wait = min(timedelta(hours=2 ** min(attempts[0] if attempts else 0, RETRY_EXPONENT_MAX)), RETRY_MAX)
            self.conn.execute(
                """UPDATE ops.transfermarkt_reads SET next_due_at = now() + %s, attempts = attempts + 1, last_http_status = %s, error_code = %s
                   WHERE kind = %s AND provider_key = %s""", (wait, error.status, error.code, kind, key))

    def player_of(self, key):
        player_q = self._quarantine_anti_join("player", key_expr="i.provider_key", entity_expr="i.entity_id")
        row = self.conn.execute(
            f"""SELECT i.entity_id FROM core.provider_ids i
                WHERE i.entity_type = 'player' AND i.provider = 'transfermarkt' AND i.provider_key = %s AND i.is_current
                  AND {player_q}""",
            (key,),
        ).fetchone()
        return row[0] if row else None

    def _is_quarantined_club(self, club):
        """Return True when a Transfermarkt club key (or its currently linked team entity) is quarantined across provider_links/reep_links."""
        if club is None:
            return False
        q_key = self._quarantine_anti_join("team", key_expr="%s")
        key_params = (club, club) if "ops.reep_links" in q_key else (club,)
        if not self.conn.execute(f"SELECT {q_key}", key_params).fetchone()[0]:
            return True
        team_q = self._quarantine_anti_join("team", key_expr="i.provider_key", entity_expr="i.entity_id")
        return bool(
            self.conn.execute(
                f"""SELECT 1 FROM core.provider_ids i
                    WHERE i.entity_type = 'team' AND i.provider = 'transfermarkt'
                      AND i.provider_key = %s AND i.is_current
                      AND NOT ({team_q})""",
                (club,),
            ).fetchone()
        )

    def team_of(self, club):
        if club is None:
            return None
        team_q = self._quarantine_anti_join("team", key_expr="i.provider_key", entity_expr="i.entity_id")
        row = self.conn.execute(
            f"""SELECT i.entity_id FROM core.provider_ids i
                WHERE i.entity_type = 'team' AND i.provider = 'transfermarkt' AND i.provider_key = %s AND i.is_current
                  AND {team_q}""",
            (club,),
        ).fetchone()
        return row[0] if row else None

    def read(self, kind, units):
        """Read one unit (a batch for profiles and clubs) and write what it says, with its
        queue row, in one transaction. A refusal pauses the reader; nothing is written."""
        keys = [key for key, _ in units]
        try:
            if kind == "search":
                data = self.fetch_search(int(keys[0]))
            elif kind == "profile":
                data = self.get("/players", [("ids[]", k) for k in keys])
            elif kind == "club":
                data = self.get("/clubs", [("ids[]", k) for k in keys])
            elif kind == "values":
                data = self.get(f"/player/{keys[0]}/market-value-history")
            elif kind == "transfers":
                try:
                    data = self.get(f"/transfer/history/player/{keys[0]}")
                except Missing:
                    data = HTTP_404  # write_transfers decides: an ordinary answer, or a refusal after a history
            elif kind == "injuries":
                data = self.get(f"/player/{keys[0]}/injury")
            elif kind == "suspensions":
                data = self.get(f"/player/{keys[0]}/absence")
            else:
                club, year = keys[0].split(":")
                if not SQUAD_YEARS[0] <= int(year) <= SQUAD_YEARS[1]:
                    raise Failed("SEASON_OUT_OF_RANGE", None)
                data = self.get(f"/club/{club}/squad", [("season", year)])
        except Blocked as error:
            self.blocked(error)
            return "blocked"
        except Missing:
            with self.conn.transaction():
                for key, priority in units:
                    self.done(kind, key, priority, 0, status=404, error="NOT_FOUND", again=NOT_FOUND_AGAIN,
                              accepted=kind not in NOT_FOUND_REFUSED)
            return "missing"
        except Failed as error:
            with self.conn.transaction():
                self.failed(kind, units, error)
            return self._schema(error)
        try:
            with self.conn.transaction():
                self.conn.execute("SET LOCAL lock_timeout = '5s'")
                written = getattr(self, f"write_{kind}")(units, data)
            self._schema_errors = 0
            self.cleared()
            self.counts[kind] += len(units)
            return "ok"
        except Failed as error:
            with self.conn.transaction():
                self.failed(kind, units, error)
            return self._schema(error)
        except WRITE_REFUSED as error:
            # 59aq: the unit's transaction is rolled back; the unit fails and waits, the reader reads on.
            self.log(f"transfermarkt write_refused kind={kind} key={','.join(keys)} sqlstate={error.sqlstate}", flush=True)
            with self.conn.transaction():
                self.failed(kind, units, Failed("WRITE_REFUSED", 200))
            return "failed"

    def _schema(self, error):
        if error.code != "SCHEMA_CHANGED":
            return "failed"
        self._schema_errors += 1
        if self._schema_errors >= SCHEMA_STOP:
            self._schema_errors = 0
            self.blocked(Blocked("SCHEMA_CHANGED", error.status))
        return "schema"

    def fetch_search(self, team):
        """Our club's name searched, the first candidates' squads of its last season (or the
        year before) and their members' records: what write_search decides from. None when
        the club is linked already or has no player of that season."""
        if self.conn.execute("SELECT 1 FROM core.provider_ids WHERE entity_type = 'team' AND provider = 'transfermarkt' AND entity_id = %s AND is_current", (team,)).fetchone():
            return None
        team_ent_q = self._quarantine_anti_join("team", entity_expr="%s")
        q_params = (team, team) if "ops.reep_links" in team_ent_q else (team,)
        if not self.conn.execute(f"SELECT {team_ent_q}", q_params).fetchone()[0]:
            return None
        name, season = self.conn.execute(
            """SELECT t.name, (SELECT max(m.season_id) FROM core.matches m WHERE m.home_team_id = t.id OR m.away_team_id = t.id)
               FROM core.teams t WHERE t.id = %s""", (team,)).fetchone()
        if not name or season is None:
            return None
        found = self.get("/quick-search", [("term", name), ("page", "1")])
        if not isinstance(found, dict) or not isinstance((found.get("result") or {}).get("clubIds", []), list):
            raise Failed("SCHEMA_CHANGED")
        clubs = [k for k in (_key(i) for i in found["result"].get("clubIds") or []) if k][:SEARCH_CANDIDATES]
        squads = []
        for club in clubs:
            for year in (season, season - 1):
                members = parse_squad(self.get(f"/club/{club}/squad", [("season", str(year))]))
                if members:
                    squads.append((club, year, members))
                    break
        keys = sorted({k for _, _, members in squads for k, _ in members})
        records = {}
        for i in range(0, len(keys), BATCH):
            data = self.get("/players", [("ids[]", k) for k in keys[i:i + BATCH]])
            if not isinstance(data, list):
                raise Failed("SCHEMA_CHANGED")
            records.update({p["key"]: p for p in (parse_player(r) for r in data) if p})
        return {"team": team, "season": season, "squads": squads, "players": records}

    # Writes -------------------------------------------------------------------

    def write_search(self, units, data):
        (key, priority), = units
        if data is None:
            self.done("search", key, priority, 0)
            return 0
        today = self.now().date()
        written = 0
        # The same /players records as a profile read's: the same step for each, in ascending
        # core.players.id order so FK FOR KEY SHARE & contract advisory locks match panna/Store (PN-85).
        pids_by_key = {p["key"]: self.player_of(p["key"]) for p in data["players"].values()}
        ordered_players = sorted(
            data["players"].values(),
            key=lambda p: (pids_by_key[p["key"]] is None, pids_by_key[p["key"]] or 0, p["key"]),
        )
        for p in ordered_players:
            written += self.observe(p, today, search_priority=priority, player=pids_by_key[p["key"]])
        for club, year, members in data["squads"]:
            self.squad(club, year, members, today)  # never empty here: fetch_search keeps a squad with members
        # Our players of that season (or the year before), by exact name, each name the only one.
        counts = Counter()
        for name, short in self.conn.execute(
            """SELECT DISTINCT p.name, p.short_name FROM core.player_match_stats s JOIN core.players p ON p.id = s.player_id
               WHERE s.team_id = %s AND s.season_id IN (%s, %s) AND s.minutes_played > 0""", (data["team"], data["season"], data["season"] - 1)).fetchall():
            for n in {normalize(name), normalize(short)} - {""}:
                counts[n] += 1
        ours = {n for n, c in counts.items() if c == 1}
        candidates = []
        for club, _, members in data["squads"]:
            names = Counter(normalize(data["players"][k]["name"]) for k, _ in members if k in data["players"] and data["players"][k]["name"])
            candidates.append((club, {n for n, c in names.items() if c == 1 and n}))
        chosen = pick_search(ours, candidates)
        if chosen:
            # pick_clubs's checks (FAILURE_MODES.md §45): a club the base cannot name yet waits for its record (the squads
            # written above queue it), a reserve is never a first team's (the votes' conflict row).
            found = self.conn.execute("SELECT name FROM core.provider_clubs WHERE provider = 'transfermarkt' AND provider_key = %s",
                                      (chosen[0],)).fetchone()
            club_name = found and found[0]
            team_name = self.conn.execute("SELECT name FROM core.teams WHERE id = %s", (data["team"],)).fetchone()[0]
            if club_name is None or normalize(club_name) in NO_CLUB:
                # One close retry (§45.4): the unit's mark says it was spent; then the search's ordinary period, since
                # /clubs may omit the club or name it nobody for good.
                marked = self.conn.execute("SELECT error_code FROM ops.transfermarkt_reads WHERE kind = 'search' AND provider_key = %s",
                                           (key,)).fetchone()
                spent = marked is not None and marked[0] == SEARCH_UNNAMED
                self.done("search", key, priority, written, error=SEARCH_UNNAMED, again=None if spent else SEARCH_UNNAMED_AGAIN)
                return written
            if is_reserve(club_name) != is_reserve(team_name):
                self.conn.execute(
                    """INSERT INTO ops.provider_link_conflicts(entity_type, provider, provider_key, entity_id, reason) VALUES ('team', %s, %s, %s, %s)
                       ON CONFLICT DO NOTHING""", (PROVIDER, chosen[0], data["team"], "reserve_side"))
            elif self._link("team", chosen[0], data["team"], "club_search_squad", chosen[1]):
                written += 1 + self.attach_teams()
        self.done("search", key, priority, written)
        return written

    def provider_player(self, p, today):
        """Write ordinary profile facts and keep the provenance of the last dated contract."""
        if p["complete"]:
            update = """name = EXCLUDED.name, birth_date = EXCLUDED.birth_date,
                 position = EXCLUDED.position, height_cm = EXCLUDED.height_cm, preferred_foot = EXCLUDED.preferred_foot,
                 market_value_eur = EXCLUDED.market_value_eur, market_value_on = EXCLUDED.market_value_on"""
        else:
            update = ", ".join(f"{c} = coalesce(core.provider_players.{c}, EXCLUDED.{c})" for c in (
                "name", "birth_date", "position", "height_cm", "preferred_foot", "market_value_eur", "market_value_on"))
        values = {**p, "today": today}
        if p["dated_contract"]:
            update += """, contract_until = EXCLUDED.contract_until, provider_club = EXCLUDED.provider_club,
                         joined_on = EXCLUDED.joined_on, read_on = EXCLUDED.read_on"""
        elif p["undated_assignment"]:
            # Club identity can be observed without a measured expiry. Keep an accepted dated
            # tuple together, including the provenance used by the read API.
            update += ", " + ", ".join(
                f"{field} = CASE WHEN core.provider_players.contract_until IS NULL THEN EXCLUDED.{field} ELSE core.provider_players.{field} END"
                for field in ("provider_club", "joined_on", "read_on")
            )
        else:
            values.update(contract_until=None, club=None, joined_on=None)
        self.conn.execute(
            f"""INSERT INTO core.provider_players(provider, provider_key, name, birth_date, position, height_cm, preferred_foot, contract_until,
                 provider_club, joined_on, market_value_eur, market_value_on, read_on)
               VALUES ('transfermarkt', %(key)s, %(name)s, %(birth_date)s, %(position)s, %(height_cm)s, %(foot)s, %(contract_until)s,
                 %(club)s, %(joined_on)s, %(value)s, %(value_on)s, %(today)s)
               ON CONFLICT (provider, provider_key) DO UPDATE SET {update}""",
            values)
        return 1

    def observe(self, p, today, *, search_priority=None, player=...):
        """One /players record, from a profile read or a club search (search_priority, the search
        unit's): what changed since the provider's row is compared first (club, start or expiry:
        the transfers are due now; value: the values), then the row is written, then, for a player
        linked to one of ours, his contracts. A fragment or contract issue from a search makes
        the player's profile due now. Only a dated claim changes contract facts."""
        key = p["key"]
        before = self.conn.execute(
            """SELECT market_value_eur, market_value_on, provider_club, joined_on, contract_until FROM core.provider_players
               WHERE provider = 'transfermarkt' AND provider_key = %s""", (key,)).fetchone()
        written = self.provider_player(p, today)
        if not p["complete"] or p["contract_issue"]:
            if search_priority is not None:
                self.conn.execute(
                    """INSERT INTO ops.transfermarkt_reads(kind, provider_key, priority, next_due_at) VALUES ('profile', %s, %s, now())
                       ON CONFLICT (kind, provider_key) DO UPDATE SET next_due_at = least(ops.transfermarkt_reads.next_due_at, EXCLUDED.next_due_at)""",
                    (key, search_priority))
            if not p["complete"]:
                return written
        if player is ...:
            player = self.player_of(key)
        if player is None:
            return written
        if before is not None and (before[0], before[1]) != (p["value"], p["value_on"]):
            self.conn.execute("UPDATE ops.transfermarkt_reads SET next_due_at = now() WHERE kind = 'values' AND provider_key = %s", (key,))
        if p["dated_contract"]:
            written += self.contract(player, p, today)
        if (before is not None and (p["dated_contract"] or (p["undated_assignment"] and before[4] is None))
                and tuple(before[2:]) != (p["club"], p["joined_on"], p["contract_until"])):
            self.conn.execute("UPDATE ops.transfermarkt_reads SET next_due_at = now() WHERE kind = 'transfers' AND provider_key = %s", (key,))
        return written

    def write_profile(self, units, data):
        if not isinstance(data, list):
            raise Failed("SCHEMA_CHANGED")
        today = self.now().date()
        players = {p["key"]: p for p in (parse_player(r) for r in data) if p}
        priorities = dict(units)
        written = 0
        # PN-85: Process linked players in strictly ascending core.players.id order so FK FOR KEY SHARE
        # and transfermarkt.contracts advisory locks match panna & Store.references lock order.
        pids_by_key = {u[0]: self.player_of(u[0]) for u in units}
        ordered_units = sorted(
            units,
            key=lambda u: (pids_by_key[u[0]] is None, pids_by_key[u[0]] or 0, u[0]),
        )
        for key, priority in ordered_units:
            p = players.get(key)
            if p is None:
                self.done("profile", key, priority, 0, status=404, error="NOT_FOUND", again=NOT_FOUND_AGAIN)
                continue
            written += self.observe(p, today, player=pids_by_key[key])
            if p["contract_issue"]:
                self.failed("profile", [(key, priority)], Failed(p["contract_issue"], 200))
            else:
                self.done("profile", key, priorities[key], 1)
        return written

    def contract(self, player, p, today):
        """The player's contracts after a dated record naming his club, start and expiry.

        Nothing is deleted (FAILURE_MODES.md §20):
        - the record's spell, at one of our clubs with its expiry, is written at (club, start), or
          updated in place when it is the provider's own row; another source's row at that key
          stays as it is;
        - every other contract of the provider not yet set aside is superseded from the record's
          start when that start is later than its own (a move, a renewal; a start to come keeps
          today's contract until then), from today when the record's expiry is still to come
          (back from a loan, a correction); an older record without a current expiry is stale
          and sets nothing aside. A superseded contract keeps its observed end date."""
        joined, until = p["joined_on"], p["contract_until"]
        team = self.team_of(p["club"])
        if team is None and p["club"] is not None and self._is_quarantined_club(p["club"]):
            # Quarantined club: do NOT attach a new contract AND do NOT supersede existing active contracts (P1-10).
            return 0
        current = until >= today
        self.conn.execute("SELECT pg_advisory_xact_lock(hashtext('transfermarkt.contracts'), %s)", (player,))
        held = {(team_id, start): (source, superseded) for team_id, start, source, superseded in self.conn.execute(
            "SELECT team_id, start_date, source::text, superseded_on FROM core.player_contracts WHERE player_id = %s", (player,)).fetchall()}
        observed = (team, joined) if team is not None else None
        written = 0
        if observed is not None:
            if observed not in held:
                written += self.conn.execute(
                    """INSERT INTO core.player_contracts(player_id, team_id, start_date, end_date, source, as_of)
                       VALUES (%s, %s, %s, %s, 'transfermarkt', %s)""", (player, team, joined, until, today)).rowcount
            elif held[observed][0] == PROVIDER:
                # The provider's own fact: its expiry corrected in place; a current claim again.
                written += self.conn.execute(
                    """UPDATE core.player_contracts SET end_date = %s, as_of = %s, updated_at = now(),
                         superseded_on = CASE WHEN %s THEN NULL ELSE superseded_on END
                       WHERE player_id = %s AND team_id = %s AND start_date = %s
                         AND (end_date, as_of, superseded_on) IS DISTINCT FROM (%s, %s, CASE WHEN %s THEN NULL ELSE superseded_on END)""",
                    (until, today, current, player, team, joined, until, today, current)).rowcount
        for (team_id, start), (source, superseded) in held.items():
            if source != PROVIDER or (team_id, start) == observed or (superseded is not None and superseded <= today):
                continue
            day = joined if joined > start else today if current else None
            if day is None or (superseded is not None and superseded <= day):
                continue
            written += self.conn.execute(
                "UPDATE core.player_contracts SET superseded_on = %s, updated_at = now() WHERE player_id = %s AND team_id = %s AND start_date = %s",
                (day, player, team_id, start)).rowcount
        return written

    def write_club(self, units, data):
        if not isinstance(data, list):
            raise Failed("SCHEMA_CHANGED")
        today = self.now().date()
        clubs = {c["key"]: c for c in (parse_club(r) for r in data) if c}
        for key, priority in units:
            c = clubs.get(key)
            if c is None:
                self.done("club", key, priority, 0, status=404, error="NOT_FOUND", again=NOT_FOUND_AGAIN)
                continue
            self.conn.execute(
                """INSERT INTO core.provider_clubs(provider, provider_key, name, country_key, is_national, read_on,
                     squad_value_eur, top18_value_eur, average_age, squad_size)
                   VALUES ('transfermarkt', %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (provider, provider_key) DO UPDATE SET name = EXCLUDED.name, country_key = EXCLUDED.country_key,
                     is_national = EXCLUDED.is_national, read_on = EXCLUDED.read_on, squad_value_eur = EXCLUDED.squad_value_eur,
                     top18_value_eur = EXCLUDED.top18_value_eur, average_age = EXCLUDED.average_age, squad_size = EXCLUDED.squad_size""",
                (key, c["name"], c["country"], c["national"], today, c["squad_value"], c["top18_value"], c["average_age"], c["squad_size"]))
            self.done("club", key, priority, 1)
        return len(clubs)

    def write_values(self, units, data):
        """A player's value history (FAILURE_MODES.md §44). Each listed point is written by its day
        when a fact or its mark differs; a held point the history omits keeps its facts and the
        first day it was missed (absent_since); nothing is deleted. A history without a usable
        point when he holds one is refused (HISTORY_EMPTY), nothing written."""
        (key, priority), = units
        listed = _container(data, "history")
        rows = parse_values(data)
        player = self.player_of(key)
        today = self.now().date()
        written = 0
        if player is not None:
            held = self.conn.execute(
                "SELECT 1 FROM core.player_market_values WHERE player_id = %s AND source = 'transfermarkt' LIMIT 1", (player,)).fetchone()
            if not rows and held:
                raise Failed("HISTORY_EMPTY" if not listed else "HISTORY_INVALID", 200)
            for day, value, club in rows:
                written += self.conn.execute(
                    """INSERT INTO core.player_market_values AS v(player_id, valued_at, value_eur, source, as_of, team_id, provider_club)
                       VALUES (%s, %s, %s, 'transfermarkt', %s, %s, %s)
                       ON CONFLICT (player_id, valued_at, source) DO UPDATE SET value_eur = EXCLUDED.value_eur, as_of = EXCLUDED.as_of,
                         team_id = EXCLUDED.team_id, provider_club = EXCLUDED.provider_club, absent_since = NULL, updated_at = now()
                       WHERE (v.value_eur, v.team_id, v.provider_club, v.absent_since)
                         IS DISTINCT FROM (EXCLUDED.value_eur, EXCLUDED.team_id, EXCLUDED.provider_club, NULL::date)""",
                    (player, day, value, today, self.team_of(club), club)).rowcount
            if rows:
                written += self.conn.execute(
                    """UPDATE core.player_market_values SET absent_since = %s, updated_at = now()
                       WHERE player_id = %s AND source = 'transfermarkt' AND absent_since IS NULL AND NOT (valued_at = ANY(%s))""",
                    (today, player, [day for day, _, _ in rows])).rowcount
        self.done("values", key, priority, written)
        return written

    def write_transfers(self, units, data):
        """A player's transfers after a read (FAILURE_MODES.md §20). Each move the response lists
        is written by its key, in place; a move it no longer lists keeps its facts and the first day
        it was missed (absent_since); nothing is deleted. A response that cannot be a whole history
        raises Failed with its true HTTP status: nothing is written, the unit is tried again later,
        and its read_at and rows_written stay those of the last accepted read. Refused: a 404 when
        the player holds a Transfermarkt move (a first 404 is an ordinary answer), empty lists when
        he holds a completed one, and whatever transfer_history refuses."""
        (key, priority), = units
        try:
            moves = None if data is HTTP_404 else transfer_history(data)
        except Failed as error:
            raise Failed(error.code, error.status or 200) from None
        player = self.player_of(key)
        if player is None:
            self.done("transfers", key, priority, 0, status=404 if moves is None else 200)
            return 0
        # One writer per player at a time: a second reader of the same player waits, then merges.
        self.conn.execute("SELECT pg_advisory_xact_lock(hashtext('transfermarkt.transfers'), %s)", (player,))
        cursor = self.conn.execute(
            """SELECT id, source_key, transfer_date, season_label, from_provider_club, from_team_id, to_provider_club, to_team_id,
                      kind::text AS kind, fee_eur, market_value_eur, contract_until, pending, absent_since, as_of
               FROM core.player_transfers WHERE player_id = %s AND source = 'transfermarkt'""", (player,))
        names = [c.name for c in cursor.description]
        held = [dict(zip(names, row)) for row in cursor.fetchall()]
        if moves is None:
            if held:
                raise Failed("HISTORY_MISSING", 404)
            self.done("transfers", key, priority, 0, status=404)
            return 0
        if not moves and any(not row["pending"] for row in held):
            raise Failed("HISTORY_EMPTY", 200)
        today = self.now().date()
        stored = {row["source_key"]: row for row in held if row["source_key"] is not None}
        for move in moves:
            row = stored.get(move["key"])
            if row is None:
                self.conn.execute(
                    """INSERT INTO core.player_transfers(player_id, transfer_date, from_team_id, to_team_id, kind, fee_eur, source, as_of, source_key,
                         season_label, from_provider_club, to_provider_club, market_value_eur, contract_until, pending)
                       VALUES (%s, %s, %s, %s, %s, %s, 'transfermarkt', %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (player, move["date"], self.team_of(move["from"]), self.team_of(move["to"]), move["kind"], move["fee"], today, move["key"],
                     move["season"], move["from"], move["to"], move["value"], move["contract_until"], move["pending"]))
                continue
            if row["absent_since"] is not None:
                # Listed again: the mark goes, its absence stays (153, FAILURE_MODES.md §35).
                self.conn.execute(
                    """INSERT INTO core.player_transfer_absences(transfer_id, source_key, absent_since, seen_again_on)
                       VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING""", (row["id"], row["source_key"], row["absent_since"], today))
            changes = self.move_changes(row, move, today)
            if changes:
                self.conn.execute(
                    f"UPDATE core.player_transfers SET {', '.join(f'{c} = %s' for c in changes)}, updated_at = now() WHERE id = %s",
                    (*changes.values(), row["id"]))
        self.conn.execute(
            """UPDATE core.player_transfers SET absent_since = %s, updated_at = now()
               WHERE player_id = %s AND source = 'transfermarkt' AND source_key IS NOT NULL AND absent_since IS NULL
                 AND NOT (source_key = ANY(%s))""", (today, player, [move["key"] for move in moves]))
        self.done("transfers", key, priority, len(moves))
        return len(moves)

    def move_changes(self, row, move, today):
        """The columns of the stored move `row` that the record `move` changes. A field the record
        states replaces the stored one, one it omits or gives as null stays. A new club key takes
        its own canonical club or none, never the old key's; the same key keeps the club resolved
        now, else the one attached since. When the kind changes and no fee is stated, the old fee
        goes: it was the fee of another kind of move. A completed move listed as announced is an
        older snapshot: its completed facts stay; it is only no longer absent."""
        if not row["pending"] and move["pending"]:
            new = {"absent_since": None}
        else:
            new = {column: move[field] for field, column in MOVE_COLUMNS.items() if move[field] is not None}
            if move["fee"] is None and move["kind"] is not None and move["kind"] != row["kind"]:
                new["fee_eur"] = None
            for side in ("from", "to"):
                club = move[side]
                if club is None:
                    continue
                team = self.team_of(club)
                new[f"{side}_provider_club"] = club
                if team is not None or club != row[f"{side}_provider_club"] or self._is_quarantined_club(club):
                    new[f"{side}_team_id"] = team
                else:
                    new[f"{side}_team_id"] = row[f"{side}_team_id"]
            new.update(pending=move["pending"], absent_since=None, as_of=today)
        return {column: value for column, value in new.items() if row[column] != value}

    INJURY_FACTS = ("kind", "label", "end_date", "days", "matches_missed", "season_year")

    def write_injuries(self, units, data):
        """A player's injuries (FAILURE_MODES.md §44). An episode is keyed by its start and label;
        inside one start date, one stored and one answered episode left unmatched are the same one
        relabelled. A matched episode keeps its id and is updated when a fact differs; a held one the
        answer omits keeps its facts and the first day it was missed (absent_since); nothing is
        deleted. Refused, nothing written: no usable episode when he holds one (HISTORY_EMPTY), one
        key with two different facts (HISTORY_CONFLICT)."""
        (key, priority), = units
        listed = _container(data, "injuries")
        player = self.player_of(key)
        today = self.now().date()
        if player is None:
            self.done("injuries", key, priority, 0)
            return 0
        answer = {}
        for i in parse_injuries(data):
            facts = {"kind": i["kind"], "label": i["label"], "end_date": i["end"], "days": i["days"],
                     "matches_missed": i["games"], "season_year": i["season"]}
            seen = answer.setdefault((i["start"], i["label"]), facts)
            if seen != facts:
                raise Failed("HISTORY_CONFLICT", 200)
        cursor = self.conn.execute(
            """SELECT id, start_date, kind::text AS kind, label, end_date, days, matches_missed, season_year, absent_since
               FROM core.player_injuries WHERE player_id = %s AND source = 'transfermarkt' ORDER BY id""", (player,))
        names = [c.name for c in cursor.description]
        held = [dict(zip(names, row)) for row in cursor.fetchall()]
        if not answer and held:
            raise Failed("HISTORY_EMPTY" if not listed else "HISTORY_INVALID", 200)
        pairs, free = {}, list(held)
        for k in answer:
            row = next((r for r in free if (r["start_date"], r["label"]) == k), None)
            if row is not None:
                pairs[k] = row
                free.remove(row)
        for start in {k[0] for k in answer if k not in pairs}:
            mine = [k for k in answer if k[0] == start and k not in pairs]
            theirs = [r for r in free if r["start_date"] == start]
            if len(mine) == 1 and len(theirs) == 1:  # the same episode, its label corrected
                pairs[mine[0]] = theirs[0]
                free.remove(theirs[0])
        written = 0
        for (start, _), facts in answer.items():
            row = pairs.get((start, _))
            if row is None:
                written += self.conn.execute(
                    """INSERT INTO core.player_injuries(player_id, kind, label, start_date, end_date, matches_missed, source, as_of, days, season_year)
                       VALUES (%s, %s, %s, %s, %s, %s, 'transfermarkt', %s, %s, %s)""",
                    (player, facts["kind"], facts["label"], start, facts["end_date"], facts["matches_missed"], today, facts["days"],
                     facts["season_year"])).rowcount
            elif row["absent_since"] is not None or any(row[f] != facts[f] for f in self.INJURY_FACTS):
                written += self.conn.execute(
                    """UPDATE core.player_injuries SET kind = %s, label = %s, end_date = %s, days = %s, matches_missed = %s, season_year = %s,
                         as_of = %s, absent_since = NULL, updated_at = now() WHERE id = %s""",
                    (*(facts[f] for f in self.INJURY_FACTS), today, row["id"])).rowcount
        missed = [r["id"] for r in free if r["absent_since"] is None]
        if missed:
            written += self.conn.execute(
                "UPDATE core.player_injuries SET absent_since = %s, updated_at = now() WHERE id = ANY(%s)", (today, missed)).rowcount
        self.done("injuries", key, priority, written)
        return written

    SUSPENSION_FACTS = ("label", "end_date", "days", "matches_missed", "matches_possible", "competition_id", "season_year")

    def competition_of(self, code):
        """Our competition for a Transfermarkt code, only by the mapping the base already has (tm_history.LEAGUES, the
        five leagues' codes to their PitchAPI key): None for another code (CL, EURO) or a league the base does not hold."""
        if code not in TM_LEAGUES:
            return None
        row = self.conn.execute(
            """SELECT entity_id FROM core.provider_ids WHERE entity_type = 'competition' AND provider = 'pitchapi'
               AND provider_key = %s AND is_current""", (TM_LEAGUES[code],)).fetchone()
        return row[0] if row else None

    def write_suspensions(self, units, data):
        """A player's suspensions (FAILURE_MODES.md §59, 59a–59k), in core.player_suspensions alone: the injuries' rows are
        never read nor written here, nor these by write_injuries. As the injuries (§44): a suspension is keyed by its start,
        competition and label; inside one start and competition, one stored and one answered left unmatched are the same
        one relabelled; a matched one keeps its id and is updated when a fact differs; a held one the answer omits keeps its
        facts and the first day it was missed (absent_since); nothing is deleted. Refused, nothing written: no usable
        suspension when he holds one (HISTORY_EMPTY; HISTORY_INVALID when suspensions were listed but none usable), one key
        with two different facts (HISTORY_CONFLICT). The other absences of the route (call-ups, leave) are skipped."""
        (key, priority), = units
        listed = [e for e in _container(data, "absences") if isinstance(e, dict) and is_suspension(e.get("name"))]
        read = parse_suspensions(data)
        player = self.player_of(key)
        today = self.now().date()
        if player is None:
            self.done("suspensions", key, priority, 0)
            return 0
        competitions = {code: self.competition_of(code) for code in {s["competition"] for s in read}}
        answer = {}
        for s in read:
            facts = {"label": s["label"], "end_date": s["end"], "days": s["days"], "matches_missed": s["games"],
                     "matches_possible": s["possible"], "competition_id": competitions[s["competition"]], "season_year": s["season"]}
            seen = answer.setdefault((s["start"], s["competition"], s["label"]), facts)
            if seen != facts:
                raise Failed("HISTORY_CONFLICT", 200)
        cursor = self.conn.execute(
            """SELECT id, start_date, competition_code, label, end_date, days, matches_missed, matches_possible, competition_id,
                      season_year, absent_since
               FROM core.player_suspensions WHERE player_id = %s AND source = 'transfermarkt' ORDER BY id""", (player,))
        names = [c.name for c in cursor.description]
        held = [dict(zip(names, row)) for row in cursor.fetchall()]
        if not answer and held:
            raise Failed("HISTORY_INVALID" if listed else "HISTORY_EMPTY", 200)
        pairs, free = {}, list(held)
        for k in answer:
            row = next((r for r in free if (r["start_date"], r["competition_code"], r["label"]) == k), None)
            if row is not None:
                pairs[k] = row
                free.remove(row)
        for side in {k[:2] for k in answer if k not in pairs}:
            mine = [k for k in answer if k[:2] == side and k not in pairs]
            theirs = [r for r in free if (r["start_date"], r["competition_code"]) == side]
            if len(mine) == 1 and len(theirs) == 1:  # the same suspension, its label corrected
                pairs[mine[0]] = theirs[0]
                free.remove(theirs[0])
        written = 0
        for k, facts in answer.items():
            start, code, _ = k
            row = pairs.get(k)
            if row is None:
                written += self.conn.execute(
                    """INSERT INTO core.player_suspensions(player_id, label, start_date, end_date, days, matches_missed, matches_possible,
                         competition_code, competition_id, season_year, source, as_of)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'transfermarkt', %s)""",
                    (player, facts["label"], start, facts["end_date"], facts["days"], facts["matches_missed"], facts["matches_possible"],
                     code, facts["competition_id"], facts["season_year"], today)).rowcount
            elif row["absent_since"] is not None or any(row[f] != facts[f] for f in self.SUSPENSION_FACTS):
                written += self.conn.execute(
                    f"""UPDATE core.player_suspensions SET {', '.join(f'{f} = %s' for f in self.SUSPENSION_FACTS)},
                          as_of = %s, absent_since = NULL, updated_at = now() WHERE id = %s""",
                    (*(facts[f] for f in self.SUSPENSION_FACTS), today, row["id"])).rowcount
        missed = [r["id"] for r in free if r["absent_since"] is None]
        if missed:
            written += self.conn.execute(
                "UPDATE core.player_suspensions SET absent_since = %s, updated_at = now() WHERE id = ANY(%s)", (today, missed)).rowcount
        self.done("suspensions", key, priority, written)
        return written

    def squad(self, club, year, members, today):
        """A club-season's members (FAILURE_MODES.md §44): each listed one written when its shirt or
        its mark differs (read_on: the day the row last changed); a held one the answer omits kept
        and marked absent from today; nothing deleted. Returns the rows changed."""
        held = {player: (shirt, absent) for player, shirt, absent in self.conn.execute(
            """SELECT player_key, shirt_number, absent_since FROM core.provider_squads
               WHERE provider = 'transfermarkt' AND club_key = %s AND season_year = %s""", (club, year)).fetchall()}
        written = 0
        for player, shirt in members:
            if player not in held:
                written += self.conn.execute(
                    "INSERT INTO core.provider_squads(provider, club_key, season_year, player_key, shirt_number, read_on) VALUES ('transfermarkt', %s, %s, %s, %s, %s)",
                    (club, year, player, shirt, today)).rowcount
            elif held[player] != (shirt, None):
                written += self.conn.execute(
                    """UPDATE core.provider_squads SET shirt_number = %s, absent_since = NULL, read_on = %s
                       WHERE provider = 'transfermarkt' AND club_key = %s AND season_year = %s AND player_key = %s""",
                    (shirt, today, club, year, player)).rowcount
        written += self.conn.execute(
            """UPDATE core.provider_squads SET absent_since = %s, read_on = %s
               WHERE provider = 'transfermarkt' AND club_key = %s AND season_year = %s AND absent_since IS NULL AND NOT (player_key = ANY(%s))""",
            (today, today, club, year, [player for player, _ in members])).rowcount
        return written

    def write_squad(self, units, data):
        (key, priority), = units
        club, year = key.split(":")
        members = parse_squad(data)
        today = self.now().date()
        if not members and self.conn.execute(
                "SELECT 1 FROM core.provider_squads WHERE provider = 'transfermarkt' AND club_key = %s AND season_year = %s LIMIT 1",
                (club, int(year))).fetchone():
            raise Failed("SQUAD_EMPTY", 200)
        self.squad(club, int(year), members, today)
        self.done("squad", key, priority, len(members))
        return len(members)

    # The loop -------------------------------------------------------------------

    def step(self):
        """One thing to do: wait out a pause, plan when due, or read the next unit.
        'gave_up', 'paused', 'planned', 'idle', or the read's outcome."""
        paused_until, _, _, gave_up_at, last_request_at, planned_at = self.state()
        now = self.now()
        if gave_up_at is not None:
            return "gave_up"
        if paused_until is not None and paused_until > now:
            return "paused"
        if self._last is None and last_request_at is not None:
            # After a restart the interval still runs from the last request in the base.
            self._last = self.monotonic() - max(0.0, (now - last_request_at).total_seconds())
        if planned_at is None or now - planned_at >= PLAN_EVERY:
            linked_at = self.conn.execute(
                "SELECT max(linked_at) FROM ops.provider_links WHERE provider = 'transfermarkt' AND rule <> 'snapshot'").fetchone()[0]
            day = planned_at is None or planned_at.date() != now.date() or linked_at is None
            self.plan(link=day)
            return "planned"
        kind, units = self.next_units()
        if not units:
            return "idle"
        return self.read(kind, units)


def run(conn, *, stop, fetch=None, sleep=time.sleep, log=print):
    """The reader's process, until `stop`: a unit at a time; a pause, an idle queue or a
    stop by a person are waited out a minute at a time, the stop checked every second."""
    reader = Reader(conn, fetch, sleep=sleep, log=log)
    log(f"transfermarkt reader started interval={reader.interval}", flush=True)
    said, shown = None, 0
    while not stop():
        outcome = reader.step()
        if outcome in ("gave_up", "paused", "idle"):
            if outcome != said:
                log(f"transfermarkt waiting reason={outcome}", flush=True)
                said = outcome
            for _ in range(60):
                if stop():
                    break
                sleep(1)
            continue
        said = None
        if reader.counts["requests"] >= shown + 100:
            shown = reader.counts["requests"]
            log("transfermarkt progress " + " ".join(f"{k}={reader.counts[k]}" for k in ("requests", *KINDS)), flush=True)
    log("transfermarkt reader stopped", flush=True)
