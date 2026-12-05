# Failure Modes — GH #417 / VI-217 (Live Suspended/Shootout/StatusReason, Read API Season Labels & Parity, Live Clock/Timeline)

Documented before writing tests or production code (per `AGENTS.md`).

## Live Pipeline (`backend/vega/live/`, `backend/api/src/live.mjs`, `infra/aws/live-index.mjs`)

### PL-79: Live `suspended` indicator lost during normalization & silent-feed core sync
- **Failure mode**: `normalize_live_snapshot()` maps PitchAPI `status="suspended"` to `status="in_play", period=None`, dropping the suspension state. `ingestor._refresh_tracked()` only writes `core_status` as a non-revision watermark, never bumping revision or broadcasting. Consequently, a suspended match ticks forward as `En direct · 58'` on all clients.
- **Expected**:
  - `Snapshot.is_suspended: bool = False` (additive; `STATUSES`, `SETTLED_STATUSES`, `stream_eligible`, pre-warm arbitration untouched — preserving PL-06/PL-25/PL-47/PL-50).
  - Fresh frames set `suspended = snap.is_suspended` (forced `False` on `scheduled`/`finished`/`abandoned`); stale/undated frames never mutate `suspended`.
  - `_refresh_tracked()` sets `suspended = (core_status == "suspended")` only when `last_fresh_at` is absent or older than 180 s (silent feed) and status is non-terminal (`not in ("finished", "abandoned")`), going through lease + `write_round` + revision bump + broadcast.
  - StateTable omits `suspended` when false (zero revision churn on existing rows); DynamoDB `SCORE_PROJECTION` projects `#susp` (`"#susp": "suspended"` — safe against reserved words); unified state broadcast helper includes `suspended`; `liveBody` & `scoreItem` expose `suspended: Boolean(state.suspended)`.

### PL-80: Live penalty shootout scores omitted or not bumping revision
- **Failure mode**: `normalize_live_snapshot()` ignores `score_penalty_home`/`score_penalty_away`; `ingestor.py` neither derives nor persists shootout totals on `StateTable`, so a shootout-only delta (`0–1 -> 0–2` at `1–1`) produces zero revision bump and zero AppSync broadcast. Core handoff reads `home_penalty_score`/`away_penalty_score` (`handoff.py:89`) but does not propagate them into live state. `/live/scores`, `/live/matches/{id}`, and `live-client.js` omit `penalties`.
- **Expected**:
  - `Snapshot.home_penalty_score` / `Snapshot.away_penalty_score` parsed as optional integers (`0..300`, NEVER added to `STREAM_REQUIRED_KEYS`), swapped coherently when `flipped=True`.
  - Ingestor adopts explicit frame pairs when both are integers (preserving `0` vs `None`), else derives from non-cancelled `penalty_goal` events with `period == "penalties"` when shootout kicks exist (or `period == "penalties"`). Null never overwrites non-null during play/finished; stale frames never decrease penalty scores; `scheduled` clears them to `None`; shootout-only delta bumps revision and broadcasts via AppSync.
  - Core handoff copies non-null core `penalty_score` into `home_penalty_score`/`away_penalty_score` when `"score"` is owned by core (without adding penalties to discrepancy checks), bumping revision & broadcasting updated state.
  - `SCORE_PROJECTION` includes `home_penalty_score, away_penalty_score`; `liveBody` & `scoreItem` expose `penalties: { home, away } | null` (with event fallback on `liveBody` for pre-deploy rows).

### PL-81 (`L1` + `L4`): Postponed/canceled/awarded shown as "Arrêté" and polling indefinitely
- **Failure mode**: PitchAPI `postponed`/`canceled`/`cancelled`/`awarded` and core settled statuses all collapse to `status="abandoned"` with no reason (`m_0WtDbV` shows `"Arrêté"` instead of `"Reporté"`). Furthermore, `handoff.families(view)` only includes `"score"` when `view["score"] is not None` (`status == "finished"`), so settled non-finished matches keep `families.score == "live"` forever and clients keep polling.
- **Expected**:
  - `Snapshot.status_reason: str | None = None` (`"postponed" | "canceled" | "awarded" | "abandoned"` when `status == "abandoned"`, normalizing `"cancelled"` → `"canceled"`). Core settled transitions in `_refresh_tracked()` / `_check_handoff()` also record `status_reason` from `core_status` when absent or superseded by core.
  - StateTable stores `status_reason` only when `status == "abandoned"` and non-null; `SCORE_PROJECTION`, AppSync state payload, `liveBody`, and `scoreItem` expose `statusReason: state.status_reason ?? null`.
  - `handoff.families(view)` includes `"score"` when `view["score"] is not None or view.get("status") in SETTLED_STATUSES` so settled postponed/canceled/awarded/abandoned rows settle cleanly with `families.score == "core"`.

### PL-82 (`L2`): Rescheduled fixture stuck permanently on finalized `abandoned` live row
- **Failure mode**: A single fresh `postponed`/`abandoned` frame sets `live_finalized = True` (`ingestor.py:2655`). When the match is later rescheduled back to `not_started`/`in_play`/`suspended` in core (`m_2UmhlF` in prod), `_refresh_tracked()` only conditionally deletes `status == "scheduled"` rows, leaving the match stuck as `abandoned` until TTL expiry and blocking re-tracking.
- **Expected**:
  - `store.delete_unplayed_abandoned_state(match, *, owner, revision, now)` conditionally deletes a live row ONLY when `status == "abandoned"`, `home_score` and `away_score` are absent/null, and revision + ingestor lease match.
  - In `_refresh_tracked()`, when `state["status"] == "abandoned"`, `state.get("live_finalized")`, `home_score is None and away_score is None`, `not active_events`, and `core_status in ("not_started", "in_play", "suspended")`, delete the stale row and evict in-memory caches so discovery tracks the rescheduled fixture cleanly.

## Read API (`backend/api/src/routes/matches.mjs`, `reference.mjs`, `cups.mjs`)

### R1 / R1b / R1c: Season label 400 rejections, ready/pending `native_season` mismatch & native cup shootout drop
- **Failure mode R1**: `/api/fixtures`, `/api/fixtures/season`, `/api/standings`, `/api/matchdays`, and `/api/cup-snapshot` validate `season` with `/^\d{4}(?:\/\d{4})?$/`, returning HTTP 400 on 23+ real `native_label` values emitted by the API itself (`2025 Morocco`, `2023 Cote d'Ivoire`, `2026 Canada-Mexico-United States`, `Intl_Friendlies_2026`, `2026-2027`), even though every SQL query already matches `season = $2 OR native_label = $2`.
- **Failure mode R1b**: `summaryMatch` ready branch (`matches.mjs:463`) returns `f.season` while `fixture()` (`:163`), `navFixture()` (`:285`), and pending `summaryMatch` (`:416`) return `f.native_season ?? f.season`, flipping MLS editions between `2026` and `2026/2027`.
- **Failure mode R1c**: `nativeSnapshot()` (`cups.mjs:252`) omits `score_penalty_home` and `score_penalty_away` even though `fixture(row)` provides them, stripping shootout results from native knockout brackets.
- **Expected**:
  - Shared `SEASON_LABEL = /^(?=.*\d{4})[A-Za-z0-9](?:[A-Za-z0-9/_ '.-]{0,62}[A-Za-z0-9])?$/` applied to all 5 edition-aware reads (rejecting `"bad"`, empty strings, control/SQL chars while accepting all canonical + native season labels).
  - `summaryMatch` ready branch returns `season: f.native_season ?? f.season`.
  - `nativeSnapshot()` includes `score_penalty_home: f.score_penalty_home, score_penalty_away: f.score_penalty_away`.

## Frontend (`dashboard/frontend/src/`)

### R2 + Live Suspended / Shootout / StatusReason Display
- **Failure mode**: Core `suspended` matches (`m_v0801483` `1–2`, `m_v0801484` `1–0`) render as `"upcoming, time TBD, no score"` on Calendar and as unlabeled final scores in `MatchLink` / `MatchNav` / `ClubScoutTabs` / `MatchDetail`. Live `suspended`, `statusReason`, and `penalties` are dropped by `live-client.js` and `match-live.js`.
- **Expected**:
  - `applyLive` preserves `suspended`, `statusReason`, and `penalties` (including explicit `null`/`false` clears).
  - `liveStatus` & `liveTickState` render `suspended` as calm `tone: "pause"` (`"Interrompu"` + frozen minute), map `statusReason` (`postponed` → `"Reporté"`, `canceled` → `"Annulé"`, `awarded` → `"Forfait"`, default `"Arrêté"`), and return `penalties: [home, away] | null`.
  - `liveShootout` uses authoritative `live.penalties` when kick events are absent/partial.
  - Core `suspended` fixtures display `"Interrompu"` and retain their partial score cleanly across Calendar, MatchDetail, MatchNav, MatchLink, ClubScoutTabs, and HomeMatchday; live `penalties` render `(h–a t.a.b.)` / winner before core handoff.

### CLK-1: Live clock jumps backward in stoppage time (`93' -> 90'`)
- **Failure mode**: `effectiveLiveMinute()` computes `Math.min(ceiling, live.minute + elapsedMin)` where `ceiling = 90` in `second_half`. If a provider reports `minute: 93, minuteAdded: null`, 60 s later `Math.min(90, 94) = 90` rewinds the clock from `93’` to `90’`.
- **Expected**: Freeze extrapolation whenever `live.suspended === true` OR `live.minute >= ceiling` (returning `{ minute: live.minute, minuteAdded: null, stale }`).

### TL-1: `liveFeed` fabricates `"Mi-temps 0–0"` and `"Fin du match 0–0"`
- **Failure mode**: At half-time with authoritative `live.score = { home: 2, away: 1 }` and zero events, `tally(first)` returns `"0–0"`, rendering `"Mi-temps 0–0"`. On a finished snapshot with `{ home: null, away: null }`, `liveFeed` renders `"Fin du match 0–0"`.
- **Expected**: At `status === "half_time"`, prefer authoritative `live.score` when both sides are integers (never fabricating `0–0` against a non-zero score); if a match is past half-time with zero first-half events and unknown/contradictory score, omit `score` unless events account for `0–0` or `status === "half_time"` gives the score; on `status === "finished"`, emit `score` ONLY when both `live.score.home` and `live.score.away` are valid integers (omit otherwise).
