// What a stranger's junk requests cost the read API (security review of 23 November 2026, ported on 10 December
// 2026). No database: the handler is given a reader that records what it is asked.
//
// Failure modes these tests pin, and what is expected:
// - a `generation` that can never be a publication (a leading zero, more than a bigint) was read anyway: the whole read
//   then a 409, or a 503 once the fence's bigint cast failed, and each such value was one more entry of the
//   distribution's cache -> refused (400) before any query on every route that takes one; a canonical value up to
//   9223372036854775807 is read (whether it is the current publication is the base's to say);
// - /api/fixtures?q=… without a league, a season or two clubs searched every fixture of the base under the 8 s timeout
//   -> refused (400) before any query, HEAD and revalidations included; the site's searches (always a season) and the
//   lists without text are read as before; a search by text runs with a 3 s statement timeout (db.mjs,
//   PLANNER_SETTINGS), a list without text as before (one statement, the session's 8 s).
import { test } from "node:test";
import assert from "node:assert/strict";
import { createHandler } from "../src/handler.mjs";
import { PLANNER_SETTINGS } from "../src/db.mjs";

/** A handler whose reader records each statement with its values and options. */
function counting(answer = () => []) {
  const calls = [];
  const read = async (sql, values = [], options = {}) => {
    calls.push({ sql, values, options });
    return answer(sql, values, options);
  };
  return { calls, handle: createHandler({ read, opsKey: "k".repeat(32) }) };
}
const get = (handle, path, init) => handle(new Request("https://api.test" + path, init));

// Every route that takes `generation`, with what it needs besides: the refusal comes first, whatever follows.
const PINNED = [
  "/api/read/clubs?season=2025/2026",
  "/api/read/players?season=2025/2026",
  "/api/read/home?season=2025/2026",
  "/api/read/home-favourites?season=2025/2026&personalTeams=t_aaaaa1",
  "/api/read/home-local?season=2025/2026&country=FRA",
  "/api/read/player?season=2025/2026&player=p_aaaaa1",
  "/api/read/club?season=2025/2026&team=t_aaaaa1",
  "/api/read/league?season=2025/2026&league=l_3FJFUl&detail=summary",
  "/api/read/discipline?season=2025/2026&player=p_aaaaa1&matches=m_aaaaa1",
  "/api/read/presence?season=2025/2026&player=p_aaaaa1&matches=m_aaaaa1",
  "/api/read/performance?season=2025/2026&appearance=m_aaaaa1:p_aaaaa1",
  "/api/clubs/europe?season=2025/2026",
  "/api/clubs/europe/summary?season=2025/2026",
  "/api/clubs/europe/matches?season=2025/2026&league=l_3FJFUl",
  "/api/fixtures/season?league=l_3FJFUl&season=2025/2026",
];

test("a generation that can never be a publication is refused before any query, on every route that takes one", async () => {
  const { calls, handle } = counting();
  const never = ["007", "0042", "00", "09223372036854775807", "9223372036854775808", "99999999999999999999", "-1", "+1", "1e3", "1.0", " 1", ""];
  for (const path of PINNED)
    for (const generation of never) {
      const response = await get(handle, `${path}&generation=${encodeURIComponent(generation)}`);
      assert.equal(response.status, 400, `${path} generation=${JSON.stringify(generation)}`);
      assert.equal((await response.json()).error.code, "INVALID_PARAMETER", path);
    }
  assert.equal(calls.length, 0, "no statement");
});

test("a canonical generation, the largest bigint included, is read: the base says whether it is the current one", async () => {
  for (const path of PINNED)
    for (const generation of ["0", "7", "1234567890123456789", "9223372036854775807"]) {
      const { calls, handle } = counting();
      const response = await get(handle, `${path}&generation=${generation}`);
      assert.notEqual(response.status, 400, `${path} generation=${generation}`);
      assert.ok(calls.length > 0, `${path} generation=${generation}: read`);
    }
});

const PAGE = [{ version: "7", published_at: null, forecast_ver: "", rows: [] }];

test("a text search of the fixtures needs a league, a season or two clubs: refused before any query", async () => {
  const { calls, handle } = counting(() => PAGE);
  for (const query of ["q=zz", "q=zz&status=played", "q=zz&order=desc&limit=30", "q=zz&from=2025-01-01&to=2025-12-31"])
    for (const init of [{}, { method: "HEAD" }, { headers: { "If-None-Match": 'W/"x"' } }]) {
      const response = await get(handle, `/api/fixtures?${query}`, init);
      assert.equal(response.status, 400, `${query} ${JSON.stringify(init)}`);
    }
  assert.equal(calls.length, 0, "no statement");
  // What the site sends with a search (match-pages.js, calendar-week.js: always a season), and the other scopes.
  for (const query of [
    "season=2025/2026&status=played&order=desc&limit=30&q=lyon",
    "season=2025/2026&status=all&from=2025-09-07&to=2025-09-14&limit=50&leagues=l_3FJFUl,l_4WFCIZ&q=lyon",
    "seasons=2024/2025,2025/2026&q=lyon",
    "league=l_3FJFUl&q=lyon",
    "leagues=l_3FJFUl,l_4WFCIZ&q=lyon",
    "teams=t_aaaaa1,t_aaaaa2&q=lyon",
  ]) {
    calls.length = 0;
    const response = await get(handle, `/api/fixtures?${query}`);
    assert.equal(response.status, 200, query);
    assert.equal(calls.length, 1, query);
  }
  // No text: every list reads as before, with a scope or none.
  for (const query of ["status=played", "from=2025-09-07&to=2025-09-14", "season=2025/2026"])
    assert.equal((await get(handle, `/api/fixtures?${query}`)).status, 200, query);
});

test("a text search of the fixtures runs under the short statement timeout, a list without text does not", async () => {
  assert.equal(PLANNER_SETTINGS.searchTimeout, "statement_timeout = 3000");
  const { calls, handle } = counting(() => PAGE);
  for (const query of ["season=2025/2026&q=lyon", "season=2025/2026", "league=l_3FJFUl&q=Lyon&status=played&order=desc", "teams=t_aaaaa1,t_aaaaa2"])
    assert.equal((await get(handle, `/api/fixtures?${query}`)).status, 200, query);
  assert.deepEqual(calls.map((c) => c.options?.plan ?? []), [["searchTimeout"], [], ["searchTimeout"], []]);
});
