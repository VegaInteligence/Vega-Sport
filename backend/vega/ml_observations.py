"""Append-only schedule revision and lineup publication/receipt observation helpers.

Implements the observation capture and strict as-of admissibility contract for
`ml_shadow.fixture_schedule_revisions` and `ml_shadow.lineup_observations`
(migration `233_ml_shadow_observations.sql`, GPT-6.3 Astra §12.4).

Key invariants:
- Never invents midnight UTC when a fixture only carries a date (`kickoff_precision='date_only'`).
- Deduplicates unchanged observations by canonical SHA-256 hash (zero writes on repeat syncs).
- Enforces prefix invariance (Gate B): `get_admissible_lineup_as_of(..., deadline_at=T)` depends
  strictly on rows with `received_at <= T` (and `published_at IS NOT NULL AND published_at <= T`
  when `require_published_at=True`). Late arrivals can never alter historical admissibility.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
from typing import Any, Mapping, Sequence
from uuid import UUID

CONFIRMATION_STATUSES = frozenset({"predicted", "probable", "unconfirmed", "confirmed", "unavailable"})
KICKOFF_PRECISIONS = frozenset({"exact", "date_only", "missing"})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc_dt(value: datetime | str | None, *, field_name: str) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        value = parsed
    if not isinstance(value, datetime):
        raise ValueError(f"{field_name} must be a datetime or ISO string (got {type(value).__name__})")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware (naive timestamps are forbidden)")
    return value.astimezone(timezone.utc)


def _ensure_date(value: date | datetime | str | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        return date.fromisoformat(text[:10])
    raise ValueError(f"Invalid match_date value: {value!r}")


def classify_kickoff_precision(
    match_date: date | datetime | str | None,
    scheduled_kickoff_at: datetime | str | None,
) -> tuple[str, date | None, datetime | None]:
    """Return `(kickoff_precision, normalized_date, normalized_utc_kickoff)` without inventing midnight UTC."""
    ko = _ensure_utc_dt(scheduled_kickoff_at, field_name="scheduled_kickoff_at")
    md = _ensure_date(match_date)
    if ko is not None:
        return "exact", md if md is not None else ko.date(), ko
    if md is not None:
        return "date_only", md, None
    return "missing", None, None


def compute_schedule_hash(
    *,
    competition_season_id: int | None,
    status: str,
    match_date: date | None,
    scheduled_kickoff_at: datetime | None,
    kickoff_precision: str,
    home_team_id: int | None,
    away_team_id: int | None,
) -> bytes:
    """Deterministic 32-byte SHA-256 over canonical fixture schedule fields."""
    if kickoff_precision not in KICKOFF_PRECISIONS:
        raise ValueError(f"Invalid kickoff_precision {kickoff_precision!r}")
    payload = {
        "competition_season_id": None if competition_season_id is None else int(competition_season_id),
        "status": str(status).strip(),
        "match_date": match_date.isoformat() if match_date is not None else None,
        "scheduled_kickoff_at": (
            scheduled_kickoff_at.astimezone(timezone.utc).isoformat()
            if scheduled_kickoff_at is not None
            else None
        ),
        "kickoff_precision": kickoff_precision,
        "home_team_id": None if home_team_id is None else int(home_team_id),
        "away_team_id": None if away_team_id is None else int(away_team_id),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).digest()


def canonicalize_player_ids(player_ids: Sequence[int] | None) -> list[int]:
    """Return sorted distinct integer player IDs (order-independent)."""
    if not player_ids:
        return []
    return sorted({int(pid) for pid in player_ids if pid is not None})


def compute_lineup_hash(
    *,
    confirmation_status: str,
    starter_ids: Sequence[int] | None,
    bench_ids: Sequence[int] | None,
) -> bytes:
    """Deterministic 32-byte SHA-256 over canonical lineup status and player sets."""
    if confirmation_status not in CONFIRMATION_STATUSES:
        raise ValueError(f"Invalid confirmation_status {confirmation_status!r}")
    payload = {
        "confirmation_status": confirmation_status,
        "starter_ids": canonicalize_player_ids(starter_ids),
        "bench_ids": canonicalize_player_ids(bench_ids),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).digest()


def record_schedule_revision(
    conn,
    *,
    season_id: int,
    match_id: int,
    competition_season_id: int | None,
    source: str,
    status: str,
    match_date: date | datetime | str | None,
    scheduled_kickoff_at: datetime | str | None,
    home_team_id: int | None,
    away_team_id: int | None,
    observed_at: datetime | None = None,
    received_at: datetime | None = None,
    source_snapshot_id: UUID | str | None = None,
) -> dict[str, Any]:
    """Append a new immutable schedule revision strictly when the schedule hash changed."""
    precision, md, ko = classify_kickoff_precision(match_date, scheduled_kickoff_at)
    src = str(source).strip()
    st = str(status).strip()
    if not src or not st:
        raise ValueError("source and status must be non-empty")
    obs = _ensure_utc_dt(observed_at, field_name="observed_at") or _utc_now()
    rec = _ensure_utc_dt(received_at, field_name="received_at") or obs
    snap_id = UUID(str(source_snapshot_id)) if source_snapshot_id is not None else None
    shash = compute_schedule_hash(
        competition_season_id=competition_season_id,
        status=st,
        match_date=md,
        scheduled_kickoff_at=ko,
        kickoff_precision=precision,
        home_team_id=home_team_id,
        away_team_id=away_team_id,
    )

    for _ in range(4):
        latest = conn.execute(
            """SELECT schedule_revision, schedule_hash
               FROM ml_shadow.fixture_schedule_revisions
               WHERE season_id = %s AND match_id = %s
               ORDER BY schedule_revision DESC
               LIMIT 1""",
            (int(season_id), int(match_id)),
        ).fetchone()
        if latest is not None and bytes(latest[1]) == shash:
            return {
                "inserted": False,
                "schedule_revision": int(latest[0]),
                "kickoff_precision": precision,
                "schedule_hash": shash,
            }
        next_rev = 1 if latest is None else int(latest[0]) + 1
        row = conn.execute(
            """INSERT INTO ml_shadow.fixture_schedule_revisions (
                 season_id, match_id, competition_season_id, schedule_revision,
                 source, status, match_date, scheduled_kickoff_at, kickoff_precision,
                 home_team_id, away_team_id, schedule_hash, observed_at, received_at,
                 source_snapshot_id
               ) VALUES (
                 %s, %s, %s, %s,
                 %s, %s, %s, %s, %s,
                 %s, %s, %s, %s, %s,
                 %s
               )
               ON CONFLICT (season_id, match_id, schedule_revision) DO NOTHING
               RETURNING revision_id, schedule_revision""",
            (
                int(season_id),
                int(match_id),
                None if competition_season_id is None else int(competition_season_id),
                next_rev,
                src,
                st,
                md,
                ko,
                precision,
                None if home_team_id is None else int(home_team_id),
                None if away_team_id is None else int(away_team_id),
                shash,
                obs,
                rec,
                snap_id,
            ),
        ).fetchone()
        if row is not None:
            return {
                "inserted": True,
                "revision_id": int(row[0]),
                "schedule_revision": int(row[1]),
                "kickoff_precision": precision,
                "schedule_hash": shash,
            }
    raise RuntimeError(f"Concurrent revision exhaustion for schedule ({season_id}, {match_id})")


def record_lineup_observation(
    conn,
    *,
    season_id: int,
    match_id: int,
    team_id: int,
    confirmation_status: str,
    starter_ids: Sequence[int] | None,
    bench_ids: Sequence[int] | None,
    source: str = "pitchapi",
    observed_at: datetime | None = None,
    published_at: datetime | None = None,
    received_at: datetime | None = None,
    source_snapshot_id: UUID | str | None = None,
) -> dict[str, Any]:
    """Append a new immutable lineup observation when composition, status, or published_at changes."""
    if confirmation_status not in CONFIRMATION_STATUSES:
        raise ValueError(f"Invalid confirmation_status {confirmation_status!r}")
    src = str(source).strip()
    if not src:
        raise ValueError("source must be non-empty")
    starters = canonicalize_player_ids(starter_ids)
    bench = canonicalize_player_ids(bench_ids)
    lhash = compute_lineup_hash(
        confirmation_status=confirmation_status,
        starter_ids=starters,
        bench_ids=bench,
    )
    obs = _ensure_utc_dt(observed_at, field_name="observed_at") or _utc_now()
    pub = _ensure_utc_dt(published_at, field_name="published_at")
    rec = _ensure_utc_dt(received_at, field_name="received_at") or obs
    snap_id = UUID(str(source_snapshot_id)) if source_snapshot_id is not None else None

    for _ in range(4):
        latest = conn.execute(
            """SELECT source_revision, confirmation_status, lineup_hash, published_at
               FROM ml_shadow.lineup_observations
               WHERE season_id = %s AND match_id = %s AND team_id = %s
               ORDER BY source_revision DESC
               LIMIT 1""",
            (int(season_id), int(match_id), int(team_id)),
        ).fetchone()
        if latest is not None:
            latest_pub = latest[3].astimezone(timezone.utc) if latest[3] is not None else None
            if latest[1] == confirmation_status and bytes(latest[2]) == lhash and latest_pub == pub:
                return {
                    "inserted": False,
                    "source_revision": int(latest[0]),
                    "lineup_hash": lhash,
                }
        next_rev = 1 if latest is None else int(latest[0]) + 1
        row = conn.execute(
            """INSERT INTO ml_shadow.lineup_observations (
                 season_id, match_id, team_id, source_revision, source,
                 observed_at, published_at, received_at, confirmation_status,
                 starter_ids, bench_ids, lineup_hash, source_snapshot_id
               ) VALUES (
                 %s, %s, %s, %s, %s,
                 %s, %s, %s, %s,
                 %s, %s, %s, %s
               )
               ON CONFLICT (season_id, match_id, team_id, source_revision) DO NOTHING
               RETURNING observation_id, source_revision""",
            (
                int(season_id),
                int(match_id),
                int(team_id),
                next_rev,
                src,
                obs,
                pub,
                rec,
                confirmation_status,
                starters,
                bench,
                lhash,
                snap_id,
            ),
        ).fetchone()
        if row is not None:
            return {
                "inserted": True,
                "observation_id": int(row[0]),
                "source_revision": int(row[1]),
                "lineup_hash": lhash,
            }
    raise RuntimeError(f"Concurrent revision exhaustion for lineup ({season_id}, {match_id}, {team_id})")


def _confirmation_status_from_core(confirmed: bool | None, lineup_type: str | None) -> str:
    if confirmed is True:
        return "confirmed"
    ltype = (lineup_type or "").strip().lower()
    if ltype in ("predicted", "probable"):
        return ltype
    if confirmed is False:
        return "unconfirmed"
    return "probable"


def capture_match_lineup_snapshot(
    conn,
    *,
    season_id: int,
    match_id: int,
    source: str = "pitchapi",
    observed_at: datetime | None = None,
    published_at_by_team: Mapping[int, datetime | None] | None = None,
    received_at: datetime | None = None,
    source_snapshot_id: UUID | str | None = None,
) -> list[dict[str, Any]]:
    """Read current `core.lineups` & `core.lineup_players` for `(season_id, match_id)` and append observations."""
    sid = int(season_id)
    mid = int(match_id)
    lineup_rows = conn.execute(
        """SELECT team_id, confirmed, lineup_type
           FROM core.lineups
           WHERE season_id = %s AND match_id = %s
           ORDER BY team_id""",
        (sid, mid),
    ).fetchall()
    if not lineup_rows:
        return []
    player_rows = conn.execute(
        """SELECT team_id, player_id, is_starter
           FROM core.lineup_players
           WHERE season_id = %s AND match_id = %s AND team_id IS NOT NULL
           ORDER BY team_id, player_id""",
        (sid, mid),
    ).fetchall()
    starters_by_team: dict[int, list[int]] = {}
    bench_by_team: dict[int, list[int]] = {}
    for team_id, player_id, is_starter in player_rows:
        tid = int(team_id)
        if is_starter:
            starters_by_team.setdefault(tid, []).append(int(player_id))
        else:
            bench_by_team.setdefault(tid, []).append(int(player_id))

    obs = _ensure_utc_dt(observed_at, field_name="observed_at") or _utc_now()
    rec = _ensure_utc_dt(received_at, field_name="received_at") or obs
    pub_map = published_at_by_team or {}
    results = []
    for team_id, confirmed, lineup_type in lineup_rows:
        tid = int(team_id)
        status = _confirmation_status_from_core(confirmed, lineup_type)
        results.append(
            record_lineup_observation(
                conn,
                season_id=sid,
                match_id=mid,
                team_id=tid,
                source=source,
                confirmation_status=status,
                starter_ids=starters_by_team.get(tid, ()),
                bench_ids=bench_by_team.get(tid, ()),
                observed_at=obs,
                published_at=pub_map.get(tid),
                received_at=rec,
                source_snapshot_id=source_snapshot_id,
            )
        )
    return results


def get_latest_schedule_as_of(
    conn,
    *,
    season_id: int,
    match_id: int,
    as_of: datetime,
) -> dict[str, Any] | None:
    """Return the latest schedule revision received on or before `as_of` (Gate B prefix-invariant)."""
    cutoff = _ensure_utc_dt(as_of, field_name="as_of")
    row = conn.execute(
        """SELECT revision_id, schedule_revision, competition_season_id, source, status,
                  match_date, scheduled_kickoff_at, kickoff_precision,
                  home_team_id, away_team_id, schedule_hash, observed_at, received_at
           FROM ml_shadow.fixture_schedule_revisions
           WHERE season_id = %s AND match_id = %s AND received_at <= %s
           ORDER BY schedule_revision DESC
           LIMIT 1""",
        (int(season_id), int(match_id), cutoff),
    ).fetchone()
    if row is None:
        return None
    return {
        "revision_id": int(row[0]),
        "schedule_revision": int(row[1]),
        "competition_season_id": row[2],
        "source": row[3],
        "status": row[4],
        "match_date": row[5],
        "scheduled_kickoff_at": row[6].astimezone(timezone.utc) if row[6] is not None else None,
        "kickoff_precision": row[7],
        "home_team_id": row[8],
        "away_team_id": row[9],
        "schedule_hash": bytes(row[10]),
        "observed_at": row[11].astimezone(timezone.utc),
        "received_at": row[12].astimezone(timezone.utc),
    }


def get_admissible_lineup_as_of(
    conn,
    *,
    season_id: int,
    match_id: int,
    team_id: int,
    deadline_at: datetime,
    require_published_at: bool = True,
) -> dict[str, Any]:
    """Check strict T-60 as-of confirmed XI admissibility for one side (Gate B prefix-invariant).

    Requires:
    - `received_at <= deadline_at` (a source publication timestamp alone is insufficient if received late).
    - When `require_published_at=True` (default): `published_at IS NOT NULL AND published_at <= deadline_at`.
    - Latest admissible observation has `confirmation_status == 'confirmed'`, 11 distinct starters,
      and zero starter/bench overlap.
    """
    cutoff = _ensure_utc_dt(deadline_at, field_name="deadline_at")
    if require_published_at:
        row = conn.execute(
            """SELECT observation_id, source_revision, source, observed_at, published_at, received_at,
                      confirmation_status, starter_ids, bench_ids, lineup_hash, source_snapshot_id
               FROM ml_shadow.lineup_observations
               WHERE season_id = %s AND match_id = %s AND team_id = %s
                 AND received_at <= %s
                 AND published_at IS NOT NULL
                 AND published_at <= %s
               ORDER BY source_revision DESC
               LIMIT 1""",
            (int(season_id), int(match_id), int(team_id), cutoff, cutoff),
        ).fetchone()
    else:
        row = conn.execute(
            """SELECT observation_id, source_revision, source, observed_at, published_at, received_at,
                      confirmation_status, starter_ids, bench_ids, lineup_hash, source_snapshot_id
               FROM ml_shadow.lineup_observations
               WHERE season_id = %s AND match_id = %s AND team_id = %s
                 AND received_at <= %s
                 AND (published_at IS NULL OR published_at <= %s)
               ORDER BY source_revision DESC
               LIMIT 1""",
            (int(season_id), int(match_id), int(team_id), cutoff, cutoff),
        ).fetchone()

    if row is None:
        return {
            "admissible": False,
            "reason": "NO_OBSERVATION_BY_DEADLINE",
            "confirmation_status": "missing",
            "published_at": None,
            "received_at": None,
            "starter_ids": (),
            "bench_ids": (),
            "lineup_hash": None,
            "source_revision": None,
        }

    starters = tuple(int(p) for p in (row[7] or ()))
    bench = tuple(int(p) for p in (row[8] or ()))
    status = row[6]
    pub = row[4].astimezone(timezone.utc) if row[4] is not None else None
    rec = row[5].astimezone(timezone.utc)

    reason = None
    if status != "confirmed":
        reason = f"NOT_CONFIRMED:{status}"
    elif len(starters) != 11 or len(set(starters)) != 11:
        reason = f"INVALID_STARTER_COUNT:{len(set(starters))}"
    elif not set(starters).isdisjoint(set(bench)):
        reason = "STARTER_BENCH_OVERLAP"

    return {
        "admissible": reason is None,
        "reason": reason,
        "observation_id": int(row[0]),
        "source_revision": int(row[1]),
        "source": row[2],
        "observed_at": row[3].astimezone(timezone.utc),
        "published_at": pub,
        "received_at": rec,
        "confirmation_status": status,
        "starter_ids": starters,
        "bench_ids": bench,
        "lineup_hash": bytes(row[9]),
        "source_snapshot_id": row[10],
    }
