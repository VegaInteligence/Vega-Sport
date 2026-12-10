import { test } from "node:test";
import assert from "node:assert/strict";
import { createHandler } from "../src/handler.mjs";

const NOW = Date.parse("2026-12-08T12:00:00Z");

function makeHandler({ fixture = null, rows = [] } = {}) {
  const queries = [];
  const read = async (sql, params) => {
    queries.push({ sql, params });
    if (sql.includes("api.match_detail_fixtures")) return fixture ? [fixture] : [];
    if (sql.includes("api.match_highlights")) return rows;
    return [];
  };
  return { handle: createHandler({ read, clock: () => NOW }), queries };
}

test("GET /api/matches/{id}/highlights returns broadcaster highlights with ETag and 304", async () => {
  const fixture = {
    match_id: 42,
    id: "m_AbCd12",
    status: "finished",
    kickoff_at: "2026-12-07T20:00:00Z",
    day: "2026-12-07",
    revision: 7,
  };
  const rows = [
    {
      channel_key: "fr_dazn_france",
      video_id: "dQw4w9WgXcQ",
      broadcaster_name: "DAZN France",
      territories: ["FR"],
      language: "fr",
      title: "Real Madrid - Barça (2-1) | Résumé | LALIGA",
      published_at: "2026-12-07T22:45:00Z",
      duration_seconds: 312,
      embeddable: true,
      thumbnail_url: "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
      region_allowed: ["FR", "MC"],
      region_blocked: null,
      region_verified: true,
      priority: 10,
      fetched_at: "2026-12-07T23:00:00Z",
    },
    {
      channel_key: "global_laliga",
      platform: "youtube",
      video_id: "AbCdEfGhIjK",
      embed_url: null,
      watch_url: null,
      broadcaster_name: "LALIGA",
      territories: ["GLOBAL"],
      language: "es",
      title: "Real Madrid 2-1 Barcelona | Resumen",
      published_at: "2026-12-07T23:10:00Z",
      duration_seconds: 245,
      embeddable: false,
      thumbnail_url: "https://i.ytimg.com/vi/AbCdEfGhIjK/hqdefault.jpg",
      region_allowed: null,
      region_blocked: ["FR", "ES"],
      region_verified: false,
      priority: 90,
      fetched_at: "2026-12-07T23:15:00Z",
    },
    {
      channel_key: "ru_okko_vk",
      platform: "vkvideo",
      video_id: "-64854490_456241234",
      embed_url: "https://vkvideo.ru/video_ext.php?oid=-64854490&id=456241234&hash=abcdef123456",
      watch_url: "https://vkvideo.ru/video-64854490_456241234",
      broadcaster_name: "Okko Спорт",
      territories: ["RU"],
      language: "ru",
      title: "Реал Мадрид — Барселона 2:1 | Обзор матча",
      published_at: "2026-12-07T23:20:00Z",
      duration_seconds: 420,
      embeddable: true,
      thumbnail_url: "https://i.mycdn.me/videoPreview?id=123",
      region_allowed: ["RU"],
      region_blocked: null,
      priority: 10,
      fetched_at: "2026-12-07T23:25:00Z",
    },
  ];
  const { handle } = makeHandler({ fixture, rows });
  const res = await handle(new Request("https://api.test/api/matches/m_AbCd12/highlights"));
  assert.equal(res.status, 200);
  const etag = res.headers.get("etag");
  assert.match(etag, /^W\/"match-highlights-v1-[0-9a-f]{64}"$/);
  assert.match(res.headers.get("cache-control"), /s-maxage=300/);
  const body = await res.json();
  assert.equal(body.data.match_id, "m_AbCd12");
  assert.equal(body.data.highlights.length, 3);
  assert.equal(body.data.highlights[0].platform, "youtube");
  assert.equal(body.data.highlights[0].broadcaster_name, "DAZN France");
  assert.deepEqual(body.data.highlights[0].territories, ["FR"]);
  assert.equal(body.data.highlights[0].embeddable, true);
  assert.equal(body.data.highlights[0].region_verified, true);
  assert.equal(body.data.highlights[1].embeddable, false);
  assert.equal(body.data.highlights[1].region_verified, false);
  assert.deepEqual(body.data.highlights[1].region_blocked, ["FR", "ES"]);
  assert.equal(body.data.highlights[2].platform, "vkvideo");
  assert.match(body.data.highlights[2].embed_url, /^https:\/\/vkvideo\.ru\/video_ext\.php/);

  const notMod = await handle(
    new Request("https://api.test/api/matches/m_AbCd12/highlights", {
      headers: { "If-None-Match": etag },
    }),
  );
  assert.equal(notMod.status, 304);

  const head = await handle(new Request("https://api.test/api/matches/m_AbCd12/highlights", { method: "HEAD" }));
  assert.equal(head.status, 200);
  assert.equal(head.headers.get("etag"), etag);
});

test("GET /api/matches/{id}/highlights returns empty list for upcoming match, 404 for unknown, 400 for bad param", async () => {
  const { handle: hUpcoming, queries } = makeHandler({
    fixture: { match_id: 99, id: "m_UpCo01", status: "not_started", kickoff_at: "2026-12-10T20:00:00Z", day: "2026-12-10", revision: 1 },
  });
  const resUp = await hUpcoming(new Request("https://api.test/api/matches/m_UpCo01/highlights"));
  assert.equal(resUp.status, 200);
  assert.deepEqual((await resUp.json()).data, { match_id: "m_UpCo01", highlights: [] });
  assert.equal(queries.length, 1, "Does not query api.match_highlights for non-finished matches");

  const { handle: hMissing } = makeHandler({ fixture: null });
  assert.equal((await hMissing(new Request("https://api.test/api/matches/m_NoSuch/highlights"))).status, 404);
  assert.equal((await hMissing(new Request("https://api.test/api/matches/m_NoSuch/highlights?country=FR"))).status, 400);
});

test("GET /api/matches/{id}/highlights caches older finished matches for 3600s", async () => {
  const { handle } = makeHandler({
    fixture: { match_id: 55, id: "m_Old001", status: "finished", kickoff_at: "2026-11-01T20:00:00Z", day: "2026-11-01", revision: 3 },
    rows: [],
  });
  const res = await handle(new Request("https://api.test/api/matches/m_Old001/highlights"));
  assert.equal(res.status, 200);
  assert.match(res.headers.get("cache-control"), /s-maxage=3600/);
});
