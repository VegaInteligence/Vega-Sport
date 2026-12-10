// What a stranger's junk requests cost the read API (security review of 23 November 2026, ported on 10 December
// 2026). No database: the handler is given a reader that records what it is asked.
//
// Failure modes these tests pin, and what is expected:
// - a `generation` that can never be a publication (a leading zero, more than a bigint) was read anyway: the whole read
//   then a 409, or a 503 once the fence's bigint cast failed, and each such value was one more entry of the
//   distribution's cache -> refused (400) before any query on every route that takes one; a canonical value up to
//   9223372036854775807 is read (whether it is the current publication is the base's to say).
import { test } from "node:test";
import assert from "node:assert/strict";
import { createHandler } from "../src/handler.mjs";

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
