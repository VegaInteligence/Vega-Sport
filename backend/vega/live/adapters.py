"""One adapter per live provider (doc: "l'ingestor a un adaptateur par fournisseur live ;
le reste du circuit ne change pas si on en change").

Adapters:
- `replay`: plays a recorded feed, for tests and dry runs of the whole circuit;
- `pitchapi`: PitchAPI's push stream `GET /v1/matches/{id}/live/stream` when the plan has it (GH #360 / VI-192),
  polls of `GET /v1/matches/{id}/live` otherwise and as its fallback (GH #348 / VI-191).
"""

from datetime import datetime
import json
from pathlib import Path

from .model import Event, Fixture, LiveAdapter, Snapshot, TeamStats
from .pitchapi_adapter import PitchApiLiveAdapter


def _when(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def snapshot(data):
    """A Snapshot from its JSON form (the replay files, and any adapter that wants it)."""
    return Snapshot(
        status=data["status"], minute=data.get("minute"), minute_added=data.get("minute_added"), period=data.get("period"),
        home_score=data.get("home_score"), away_score=data.get("away_score"),
        events=tuple(Event(**e) for e in data.get("events", [])),
        stats=tuple(TeamStats(side=s["side"], values=s.get("values", {})) for s in data.get("stats", [])),
        is_live=data.get("is_live", True),
        is_stale=data.get("is_stale", False),
        fetched_at=_when(data["fetched_at"]) if data.get("fetched_at") else None,
        age_seconds=data.get("age_seconds"),
    )


class ReplayAdapter(LiveAdapter):
    """Plays a recorded feed: {"fixtures": [...], "snapshots": {key: [snapshot, ...]}}.
    Each poll returns the next snapshot of the match, then keeps the last one."""

    name = "replay"
    explicit_cancellations = True

    def __init__(self, script, provider=None):
        if isinstance(script, (str, Path)):
            script = json.loads(Path(script).read_text())
        self.provider = provider or script.get("provider")
        self.items = [
            Fixture(key=f["key"], kickoff_at=_when(f["kickoff_at"]), home=f["home"], away=f["away"],
                    home_key=f.get("home_key"), away_key=f.get("away_key"))
            for f in script["fixtures"]
        ]
        self.frames = {key: [snapshot(s) for s in frames] for key, frames in script["snapshots"].items()}
        self.played = {}

    def fixtures(self, start, end):
        return [f for f in self.items if start <= f.kickoff_at <= end]

    def poll(self, fixture):
        frames = self.frames.get(fixture.key) or []
        if not frames:
            return None
        i = self.played.get(fixture.key, 0)
        self.played[fixture.key] = min(i + 1, len(frames) - 1)
        return frames[min(i, len(frames) - 1)]


ADAPTERS = {"replay": ReplayAdapter, "pitchapi": PitchApiLiveAdapter}
