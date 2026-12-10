"""The typed shapes of live data (doc "Live", "Tables temporaires": typed attributes, the
core ids once linked, a revision on everything).

A provider adapter turns its feed into these; the ingestor stores them in DynamoDB
(store.py), broadcasts each revision (broadcast.py) and hands the match over to core
family by family (handoff.py). Nothing here is written to core.
"""

from dataclasses import dataclass, field
from datetime import datetime

STATUSES = ("scheduled", "in_play", "half_time", "finished", "abandoned")
ABANDONED_REASONS = ("postponed", "canceled", "awarded", "abandoned")
EVENT_TYPES = ("goal", "own_goal", "penalty_goal", "missed_penalty", "yellow_card", "red_card", "substitution", "var")
GOAL_TYPES = ("goal", "own_goal", "penalty_goal")
PERIODS = ("first_half", "second_half", "extra_time", "penalties")
SIDES = ("home", "away")
# live_team_stats (doc): what a provider may give per team for the whole match (PL-70).
TEAM_STATS = (
    "possession_pct",
    "xg",
    "total_shots",
    "shots_on_target",
    "shots_off_target",
    "blocked_shots",
    "shots_inside_box",
    "big_chances",
    "keeper_saves",
    "offsides",
    "passes",
    "accurate_passes",
    "corners",
    "fouls",
    "yellow_cards",
    "red_cards",
)
# The families the site moves from live to core one by one (doc: score, events, stats).
FAMILIES = ("score", "events", "stats")


class LiveError(ValueError):
    """A live value outside its type: the update is refused, the feed goes on."""


def _number(value, top=300):
    return value is None or (isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= top)


@dataclass(frozen=True)
class Fixture:
    """A provider match, before it is linked to its core match."""

    key: str
    kickoff_at: datetime
    home: str
    away: str
    home_key: str | None = None
    away_key: str | None = None
    match_id: int | None = None
    home_canon_id: int | None = None
    away_canon_id: int | None = None
    core_source: str | None = None
    is_neutral: bool = False
    is_current_season: bool = True
    core_status: str | None = None
    competition_tier: int | None = None
    competition_kind: str | None = None
    competition_country: str | None = None
    competition_key: str | None = None


@dataclass(frozen=True)
class Event:
    """One event of the feed. provider_event_id identifies it across corrections: a goal
    cancelled by VAR or a changed card comes back with the same id and is_cancelled or
    new values, and becomes a new revision of the same event, never a new event."""

    provider_event_id: str
    event_type: str
    minute: int | None
    # The side the event counts for: for a goal of any kind, own goal included, the side
    # whose score it raises (as core credits goals, and as handoff.discrepancies compares
    # them); for a card or a change, the player's side. The site draws a live match's
    # probabilities from these and the score (shared/inplay.js), and draws nothing when
    # the goals do not give the score.
    side: str | None
    minute_added: int | None = None
    period: str | None = None
    player_key: str | None = None
    related_player_key: str | None = None  # the assist, or the player coming off
    player_name: str | None = None
    related_player_name: str | None = None
    is_cancelled: bool = False
    # Internal-only normalizer hint: True only for an ambiguous penalty event (neither score nor missed/saved detail).
    unclassified_penalty: bool = False

    def __post_init__(self):
        _check(isinstance(self.provider_event_id, str) and 0 < len(self.provider_event_id) <= 80, "event id")
        _check(self.event_type in EVENT_TYPES, "event type")
        _check(self.side is None or self.side in SIDES, "event side")
        _check(self.period is None or self.period in PERIODS, "event period")
        _check(isinstance(self.is_cancelled, bool), "event cancelled")
        _check(isinstance(self.unclassified_penalty, bool), "event unclassified_penalty")
        _check(_number(self.minute) and _number(self.minute_added), "event minute")


@dataclass(frozen=True)
class TeamStats:
    side: str
    values: dict = field(default_factory=dict)

    def __post_init__(self):
        _check(self.side in SIDES, "stats side")
        for key, value in self.values.items():
            _check(key in TEAM_STATS, "stats key")
            _check(value is None or (isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 2000), "stats value")


@dataclass(frozen=True)
class Snapshot:
    """What the provider says now about one match: the whole state, not a delta."""

    status: str
    minute: int | None = None
    minute_added: int | None = None
    period: str | None = None
    home_score: int | None = None
    away_score: int | None = None
    events: tuple = ()
    stats: tuple = ()
    is_live: bool = True
    is_stale: bool = False
    fetched_at: datetime | None = None
    age_seconds: int | None = None
    home_penalty_score: int | None = None
    away_penalty_score: int | None = None
    is_suspended: bool = False
    status_reason: str | None = None

    def __post_init__(self):
        _check(self.status in STATUSES, "status")
        _check(self.period is None or self.period in PERIODS, "period")
        for value in (
            self.minute,
            self.minute_added,
            self.home_score,
            self.away_score,
            self.home_penalty_score,
            self.away_penalty_score,
        ):
            _check(_number(value), "state number")
        _check(isinstance(self.is_suspended, bool), "snapshot is_suspended")
        _check(self.status_reason is None or self.status_reason in ABANDONED_REASONS, "snapshot status_reason")
        _check(isinstance(self.is_live, bool), "snapshot is_live")
        _check(isinstance(self.is_stale, bool), "snapshot is_stale")
        _check(
            self.fetched_at is None
            or (isinstance(self.fetched_at, datetime) and self.fetched_at.tzinfo is not None),
            "snapshot fetched_at",
        )
        _check(
            self.age_seconds is None
            or (isinstance(self.age_seconds, int) and not isinstance(self.age_seconds, bool) and self.age_seconds >= 0),
            "snapshot age_seconds",
        )
        _check(len({e.provider_event_id for e in self.events}) == len(self.events), "event id unique")


def _check(ok, what):
    if not ok:
        raise LiveError(what)


class LiveAdapter:
    """Base interface for live feed adapters."""

    name = "base"
    provider = None
    explicit_cancellations = True
    auth_failed = False

    def fixtures(self, start, end):
        """The provider's matches kicking off between start and end ([Fixture])."""
        raise NotImplementedError

    def poll(self, fixture):
        """The match as the provider sees it now (Snapshot)."""
        raise NotImplementedError

    def poll_due(self, state, now, **kwargs):
        return True

    def next_poll_at(self, state, now, **kwargs):
        return now

    def refresh_tracked(self, conn, match_ids):
        return None

    def set_context(self, **kwargs):
        return None

    def close(self):
        return None
