# Failure Modes — GH #432 / VI-223: Multi-League Official Standings & Weekly Matchweeks

## Problem Summary
Production audit of all 56 `SPORTSCORE_LEAGUES` and 133 active competitions identified six root causes causing MLS and dozens of other competitions to display **« Classement indisponible »** and/or **« Journée non renseignée »**.

---

## Failure Modes & Edge Cases

### GH432-1 — `ORDER BY is_current DESC` without `NULLS LAST` selects stale Opta editions
- **Trigger**: `core.competition_seasons` contains historical Opta-created editions with `is_current IS NULL` alongside a live PitchAPI edition with `is_current = TRUE` (observed in prod on `l_0S1uaf` Süper Lig `2021/2022`, `l_214sqK` Ekstraklasa `2024-2025`, `l_3xwVF2` Super League 1 `2023-2024`, `l_4MU9Yh` 1. liga `2023-2024`).
- **Failure**: PostgreSQL `ORDER BY s.is_current DESC` defaults to `NULLS FIRST`, so `NULL` sorts ahead of `TRUE`. `/api/standings?competition=<id>` (without `&season=`) and `/api/home` country standings pick the old `is_current IS NULL` Vega archive instead of the live 2026/2027 SportScore table, and `CompetitionStandings.jsx` omits `&season=` on the current season.
- **Expected outcome**:
  - `reference.mjs` and `home.mjs` order by `coalesce(is_current, false) DESC`, fixing `/api/standings?competition=<id>` (shared CDN cache key preserved per `tests/match-standings-served.test.mjs`) and `/api/read/home-local` for all leagues.
  - Edge case: if an edition has no `is_current = TRUE` row (all `FALSE` or `NULL`), `season DESC` still selects the newest season (even when the newer edition has `is_current IS NULL` and an older one has `is_current = FALSE`).

### GH432-2 — Non-decomposing Latin characters stripped by NFKD `normalize()` / `_ascii()`
- **Trigger**: Team names containing `ø`/`Ø`, `æ`/`Æ`, `œ`/`Œ`, `ß`, `đ`/`Đ`, `ł`/`Ł`, `ð`/`Ð`, `þ`/`Þ`, `ı` (e.g. `Brøndby IF` vs `Brondby IF`, `Sønderjyske` vs `Sonderjyske` on `l_49Zmno` Superligaen).
- **Failure**: `unicodedata.normalize("NFKD", ...).encode("ascii", "ignore")` drops `ø` completely (`"brndbyif"`, `"snderjyske"`), causing `UNMATCHED_TEAMS` in SportScore linking.
- **Expected outcome**: Explicit character transliteration before NFKD folding maps `ø→o`, `æ→ae`, `œ→oe`, `ß→ss`, `đ→d`, `ł→l`, `ð→d`, `þ→th`, `ı→i` in both `vega/sources/__init__.py:normalize()` and `sportscore.py:_ascii()`.

### GH432-3 — Knockout bracket placeholder teams in `core.team_seasons` break SportScore linking & first-observation roster
- **Trigger**: PitchAPI adds knockout bracket placeholders (`Winner QF 1..4`, `Seattle Sounders FC/Real Salt Lake`, `Orlando City/FC Cincinnati`, etc.) with 0 finished matches into `core.team_seasons` (observed on `l_0eg6C9` MLS `cs=6`).
- **Failure**:
  1. `_closest("Seattle Sounders")` ties between `Seattle Sounders FC` and `Seattle Sounders FC/Real Salt Lake` (both score 8 on `"sounders"`), failing with `UNMATCHED_TEAMS`.
  2. `_first_observation()` includes `Winner QF 1..4` in `expected`, refusing SportScore's 30-club table with `INCOMPLETE_TABLE`.
- **Expected outcome**:
  - Exclude bracket placeholders (`^(?:winner|loser|tbd|tbc|bye)\b` or `"A/B"` slash-joined multi-word club placeholders) ONLY when the team has **0 finished matches** in that edition (never drop a real club that played a match).
  - Real slash names with short prefixes (e.g., `A/S`) or any club with `>= 1` finished match stay untouched.

### GH432-4 — Multi-conference domestic league first observation (`MLS`, `USL Championship`) & reviewed SportScore spellings
- **Trigger**:
  1. Domestic conference leagues where PitchAPI omits `m.group_name` (`l_0eg6C9` MLS `East`+`West`, `l_3yVUAO` USL Championship `Group 1`+`Group 2`) hit `_first_observation()` with `len(proposed) == 2`.
  2. Short/reserve/disambiguated SportScore club names (`Athletic Club`, `CRB AL`, `Al-Ahli Sports Club(Qatar)`, `Qatar Sports Club`, `Ajax Amsterdam U21`, `AZ Alkmaar Youth`, `Jong PSV Eindhoven Youth`, `FC Utrecht Youth`, `FC Oss`, `MVV Maastricht`).
- **Failure**: `_first_observation()` rejects with `UNVERIFIED_TABLE` and `link()` rejects with `UNMATCHED_TEAMS`.
- **Expected outcome**:
  - Explicit `CONFERENCE_LEAGUES = {"l_0eg6C9": 2, "l_3yVUAO": 2}` admitted in `_first_observation()` ONLY when all conference names are non-empty, each conference holds `>= 4` clubs, and conferences form an exact disjoint partition of `expected` (preserving `S12` refusal on non-conference leagues like `l_0S1uaf`).
  - Verified `REVIEWED_SPELLINGS` entries link all 10 audited clubs cleanly.

### GH432-5 — `api.standings` disqualifies valid official SportScore tables during playoffs, and frontend hides single-table Vega fallback during 2h SportScore lag
- **Trigger**:
  1. Grouped/conference official tables (`MLS East/West`, `USL Group 1/2`) compared against flat ungrouped `agg.standings` (`group_name IS NULL`).
  2. Completed uniform regular-season official tables (`min(played) == max(played) == P > 0`, every club in `counted >= P`) after playoffs / hexagonal / unlabelled post-season matches push `core.table_results` past `P` (`Liga MX 17J→18J`, `Canadian Premier League 28J→31J`, `LigaPro Serie A 30J→39J`, `Brasileirão Serie B 38J→40J`).
  3. Plain single-table leagues (`A-League`, `Saudi Pro League`, `Qatar Stars League`, `Brasileirão A/B`, `Eliteserien`, `Allsvenskan`, etc.) falling back to `source="Vega"` during the 2h post-match window before SportScore polls while absent from `SIMPLE_LEAGUES`.
- **Failure**: `api.standings` falls back to flat `source="vega"`, which `CompetitionStandings.jsx` rejects via `plainLeagueTable() === false`, rendering « Classement indisponible ».
- **Expected outcome**:
  - Migration `211_standings_playoff_authority.sql` keeps SportScore qualified when:
    - `officials` has `group_name IS NOT NULL` while `agg.standings` has no `group_name IS NOT NULL` rows; OR
    - `officials` is a uniform completed regular-season table (`min(played) = max(played) > 0`, every club in `counted >= o.played`, at least one club `> o.played`, no missing club) AND independently verified post-season evidence exists: (a) a finished `knockout`/`playoff`/`final` match kicked off strictly after the latest finished `regular`/`group` match with no `regular`/`group`-stage count advancing past `o.played`, OR (b) a completed full named regular season (`>= 4` clubs, `o.played >= 2*(N-1)`, every club's named regular count `= o.played`) followed strictly by unlabelled (`round_id IS NULL`) playoffs with `<= N/2` clubs having upcoming fixtures, OR (c) `count(*) >= 14` clubs all have `o.played >= 2 * (N - 1)`.
  - Preserves ALL 54 existing `test_sportscore_standings.py` cases (`S1..S54`) and `test_classements_plans.py` (`43t`) index pushdown.
  - Pure single-table leagues (zero intra-league playoffs) added to `SIMPLE_LEAGUES` in `competition-standings.js`; split/conference/playoff leagues (including A-League `l_4MPd7x`, Brasileirão B `l_3qUkB8`, Challenger Pro League `l_1pQOHK`) stay excluded from `SIMPLE_LEAGUES`.

### GH432-6 — 78 round-less competitions display « Journée non renseignée » instead of weekly matchweeks
- **Trigger**: Competitions where 0 fixtures carry a `round_name` (MLS 542/542, Allsvenskan 240/240, Women's Super League 182/182, FA Cup 633/633, Coupe de France 160/160, Copa Libertadores, Ukrainian Premier League, etc.).
- **Failure**: `matchdayGroups()` puts all fixtures in a single `unknown` group labelled « Journée non renseignée » with disabled `←`/`→` arrows and explanatory blurb; `navRounds()` filters `unknown` out leaving match detail pages with no round ribbon.
- **Expected outcome**:
  - Add `withWeeklyMatchdays(groups)` in `competition-matchdays.js`: when `groups` has NO named rounds (`groups.every(g => g.key === "unknown")`), partition dated fixtures into competition weeks matching `backend/vega/rounds.py:week_key` (Tuesday 12:00 UTC → next Tuesday 12:00 UTC), labelled `"Semaine du DD/MM/YYYY"` (auto-localized across all 8 locales by `localizeRoundLabel` via `comp.round.weekOf`).
  - Leave competitions with ANY named round 100% unchanged; leave undated matches (no `time_utc` and no `date`) in `unknown`.
  - Wire `withWeeklyMatchdays` in both `MatchdaySchedule.jsx` and `match-nav.js:navRounds()`.
