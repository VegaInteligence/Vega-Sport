# Failure Modes — GH #404 / VI-212 (MatchNav Round Inference & Finished Provisional Match UX)

Documented strictly **before** implementation per `AGENTS.md`.

## Part 1 — Sequential Round Inference (`match-nav.js` & `MatchdaySchedule.jsx`)

- **GH404-01 (Future advance round steals upcoming fixtures & aborts inference)**:
  - *Scenario*: A 20-club league (e.g., LaLiga `2026/2027`) has named rounds `1..15` (`J15` partial: 4 played, 6 upcoming) plus named future advance round `23` (2 Supercopa fixtures played early on Dec 2, remaining 8 scheduled on Feb 7), while `J16..J22` and `J24..J38` are unnamed (`round_name: null`).
  - *Previous failure*: `inferRounds()` called `fill()` across all partial named groups (including `J23`) before inferring `J16..J22`. `J23` stole 6 `J16` matches, broke `seen.size !== clubs.size` on `J16`, aborted inference for 222/380 matches, and displayed `J15 → J23` directly adjacent in `MatchNav` and `MatchdaySchedule`.
  - *Expected outcome*: `inferRounds()` iterates round numbers sequentially `n = 1 .. 2 * (clubs.size - 1)` and only fills partial rounds `k <= n`. All 38 rounds (`J1..J38`, 380/380 matches) are reconstructed with every fixture in its true round (`J15 → J16 → ... → J22 → J23 → J24 → ... → J38`), `J23` contains its 2 Dec 2 fixtures + its 8 Feb 7 fixtures, and `navPosition()` around `J23` shows `J22` before it (never `J15`).

- **GH404-02 (Ambiguous intermediate round with a future named advance round must NOT let the future round steal)**:
  - *Scenario*: Same league with named `J1..J15` and named `J23` (2 matches), EXCEPT `J16` is disrupted (e.g. a `J17` match moved into `J16`, breaking `seen.size === clubs.size` at `n = 16`).
  - *Failure risk*: If `fillUpTo(maxRounds)` ran unconditionally after `break`, `J23` would still steal matches from un-inferred `J16` in `rest`!
  - *Expected outcome*: Inference stops cleanly at `n = 16`; `J1..J15` are complete, `J23` retains ONLY its 2 true named fixtures (zero stolen matches), and all remaining matches stay in `unknown`.

- **GH404-03 (Postponed earlier round still fills once its rescheduled slot surfaces; raw fixture shape supported)**:
  - *Scenario*: A match from `J5` is postponed between `J12` and `J13`, AND fixtures arrive in raw API shape (`home_team`, `away_team`, `time_utc`) as passed by `MatchdaySchedule.jsx` (in addition to `navMatch` shape `home`, `away`, `timeUtc`).
  - *Expected outcome*: `J5` receives its postponed match as soon as `n = 12` completes; `inferRounds()` works identically for both `navMatch` and raw API fixture rows so Competition schedules (`MatchdaySchedule.jsx`) also resolve `J15 → J16` without jumping to `J23`.

- **GH404-04 (Future named round > `maxRounds` or non-league / cup rounds never dropped or corrupted)**:
  - *Scenario*: Cup/European knockout rounds (`1/8`, `Qualifying`) or playoff rounds or an out-of-range named round.
  - *Expected outcome*: Non-league/playoff rounds pass through untouched; no named match is ever lost.

## Part 2 — Finished Provisional Match Convention & Core Handoff (`match-live.js`, `live-client.js`, `MatchDetail.jsx`, `MatchLive.jsx`)

- **GH404-05 (Finished / abandoned provisional match must NEVER display a `Direct` tab)**:
  - *Scenario*: Live feed reports `status: "finished"` (or `"abandoned"`) while `families.score !== "core"` (e.g. `m_11rrz2` Man Utd 3–0 Coventry or any match during the 5–12 min post-whistle core collection window).
  - *Previous failure*: `liveMatchViews()` unconditionally emitted `["live", "match.tab.live", "activity"]` (`Direct`).
  - *Expected outcome*:
    - While `in_play` / `half_time` / `suspended`: tab 0 stays `["live", "match.tab.live", "activity"]` (`Direct`).
    - When `live.status === "finished" || live.status === "abandoned"` and `overview` is not unlocked (`!hasEvents`): tab 0 is `["live", "match.tab.summary", "activity"]` (`Résumé`).
    - When `live.status === "finished" || live.status === "abandoned"` and `overview` IS unlocked (`hasEvents`, rare partial handoff): tab 0 is `["live", "match.liveFeedTitle", "activity"]` (`Fil du match`) — zero duplicate `Résumé` tabs, zero `Direct` tab, and tab keys stay backward-compatible with `PL-76`.

- **GH404-06 (Finished provisional `MatchLive` and `MatchDetail` scoreboard drop live visual markers)**:
  - *Scenario*: Rendering `MatchLive` and `MatchDetail` when `live.status === "finished"` or `"abandoned"` (`tone === "over"`).
  - *Previous failure*: `MatchLive` rendered the live indicator dot `<i aria-hidden="true" />` next to `Terminé`; `MatchDetail` omitted `is-finished` on `.match-status` and kept `data-live=""` on `.scoreboard-score`.
  - *Expected outcome*: `MatchLive` omits `<i />` when `status.tone === "over"` and marks `data-live-tone="over"`; `MatchDetail` sets `is-finished` on `.match-status`, omits `data-live` on `.scoreboard-score`, and avoids 15 s live-clock polling while `tone === "over"`.

- **GH404-07 (Post-4.5h single-shot provisional fallback retains `3–0` score until core arrives within 72h)**:
  - *Scenario*: `match.status === "not_started"` (non-terminal in core) and `now` is between `kickoff + 4.5h` and `kickoff + 72h` (e.g. `m_11rrz2` at `KO + 4h35`, while DynamoDB retains the provisional record up to `KEEP_AT_MOST = 72h`).
  - *Previous failure*: `isLiveWindow()` turned `false` at `KO + 4h30`, causing `MatchDetail` to lose the provisional `3–0` score/events/stats and show `Score en cours de collecte · – – –`.
  - *Expected outcome*: `isProvisionalFallbackWindow(match, now)` is true strictly on `(kickoff + LIVE_SPAN_MS, kickoff + PROVISIONAL_SPAN_MS]` for valid non-terminal matches; `MatchDetail` executes a single abort-safe `readLive(id)` (no WebSocket, no 30 s timer), accepts only terminal provisional records (`finished` / `abandoned`), and passes that state to `MatchNav` too. A 404 or non-terminal response ends cleanly after 1 request.

- **GH404-08 (Seamless in-place core `/summary` refresh upon `families.score === "core"` handoff)**:
  - *Scenario*: User has `MatchDetail` open on a live or provisional-finished match (`match.status === "not_started"`). Live state updates to `status: "finished", families: { score: "core", events: "core", stats: "core" }`.
  - *Previous failure*: `running` turned `false`, `liveState` became `null`, scoreboard displayed `"Score en cours de collecte"`, and `MatchDetail` remained stuck on the stale `not_started` `match` object until manual page reload.
  - *Expected outcome*: Scoreboard immediately shows `Terminé` (`t("common.finished")`) + `is-finished` (never `"Score en cours de collecte"`), and `MatchDetail` performs a bounded, abort-safe `loadRemoteMatch()` refresh (with 1 delayed retry past CloudFront's 15 s `/summary` cache if still `not_started`) to upgrade `effectiveMatch` in-place to the full finished core match.

- **GH404-09 (Core `/summary` refresh isolation on match navigation)**:
  - *Scenario*: User navigates from match A (refresh in flight) to match B before A's summary refresh resolves.
  - *Expected outcome*: In-flight refresh for A is aborted and any stale resolved payload is gated on `refreshedMatch.id === match.id` so A's data can never bleed into B.
