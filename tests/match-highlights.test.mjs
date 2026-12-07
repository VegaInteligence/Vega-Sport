import test from "node:test";
import assert from "node:assert/strict";
import {
  formatHighlightDuration,
  highlightEmbedUrl,
  highlightThumbnailUrl,
  highlightWatchUrl,
  isPlayableInCountry,
  isoFromHomeCountry,
  selectMatchHighlight,
  youtubeEmbedUrl,
  youtubeThumbnailUrl,
  youtubeWatchUrl,
} from "../dashboard/frontend/src/services/match-highlights.js";

const SAMPLE = [
  {
    channel_key: "fr_dazn_france",
    video_id: "FrDazn00001",
    broadcaster_name: "DAZN France",
    territories: ["FR"],
    language: "fr",
    title: "Real Madrid - Barça (2-1) | Résumé | LALIGA",
    duration_seconds: 312,
    embeddable: true,
    thumbnail_url: "https://i2.ytimg.com/vi/FrDazn00001/hqdefault.jpg",
    region_allowed: ["FR", "MC"],
    region_blocked: null,
    priority: 10,
  },
  {
    channel_key: "gb_sky_sports_pl",
    video_id: "GbSky000002",
    broadcaster_name: "Sky Sports Premier League",
    territories: ["GB", "IE"],
    language: "en",
    title: "Real Madrid 2-1 Barcelona | Highlights",
    duration_seconds: 210,
    embeddable: true,
    thumbnail_url: "https://i.ytimg.com/vi/GbSky000002/hqdefault.jpg",
    region_allowed: ["GB", "IE"],
    region_blocked: null,
    priority: 10,
  },
  {
    channel_key: "es_dazn",
    video_id: "EsDazn00003",
    broadcaster_name: "DAZN España",
    territories: ["ES"],
    language: "es",
    title: "Real Madrid 2-1 FC Barcelona | Resumen",
    duration_seconds: 340,
    embeddable: false,
    thumbnail_url: "https://i.ytimg.com/vi/EsDazn00003/hqdefault.jpg",
    region_allowed: ["ES"],
    region_blocked: null,
    priority: 10,
  },
  {
    channel_key: "global_laliga",
    video_id: "GlLiga00004",
    broadcaster_name: "LALIGA",
    territories: ["GLOBAL"],
    language: "es",
    title: "Real Madrid vs FC Barcelona | Official Highlights",
    duration_seconds: 185,
    embeddable: true,
    thumbnail_url: "https://i.ytimg.com/vi/GlLiga00004/hqdefault.jpg",
    region_allowed: null,
    region_blocked: ["ES"],
    priority: 90,
  },
];

test("MH-1: detected IP country wins over manual homeCountry preference and respects geo-restrictions", () => {
  // User physically in France who set homeCountry=ENG gets DAZN France (and Sky UK is filtered as geo-blocked in FR).
  const res = selectMatchHighlight(SAMPLE, { detectedIso: "FR", homeCountry: "ENG" });
  assert.equal(res.matchedBy, "detected");
  assert.equal(res.territory, "FR");
  assert.equal(res.selected.video_id, "FrDazn00001");
  assert.deepEqual(
    res.options.map((o) => o.video_id),
    ["FrDazn00001", "GlLiga00004"],
    "Only playable options in FR are offered; GB and ES geo-restricted videos are excluded",
  );
});

test("MH-2: falls back to homeCountry when IP country is absent or has no local broadcaster (if not geo-blocked)", () => {
  // No detected IP (e.g. local dev or privacy proxy), user selected FRA.
  const noIp = selectMatchHighlight(SAMPLE, { detectedIso: null, homeCountry: "FRA" });
  assert.equal(noIp.matchedBy, "preference");
  assert.equal(noIp.territory, "FR");
  assert.equal(noIp.selected.video_id, "FrDazn00001");

  // UK home nations (ENG, SCO, WAL) all resolve to GB.
  assert.equal(isoFromHomeCountry("ENG"), "GB");
  assert.equal(isoFromHomeCountry("SCO"), "GB");
  assert.equal(isoFromHomeCountry("WAL"), "GB");
  assert.equal(isoFromHomeCountry("none"), null);

  const sco = selectMatchHighlight(SAMPLE, { detectedIso: null, homeCountry: "SCO" });
  assert.equal(sco.selected.video_id, "GbSky000002");
});

test("MH-3: falls back to GLOBAL official channel when visitor is in an unmapped country", () => {
  const jp = selectMatchHighlight(SAMPLE, { detectedIso: "JP", homeCountry: "" });
  assert.equal(jp.matchedBy, "global");
  assert.equal(jp.territory, "GLOBAL");
  assert.equal(jp.selected.video_id, "GlLiga00004");
});

test("MH-4: excludes GLOBAL fallback when region_blocked in visitor's IP country", () => {
  // In Spain: ES DAZN is allowed, global LALIGA is region_blocked in ES.
  const es = selectMatchHighlight(SAMPLE, { detectedIso: "ES", homeCountry: "" });
  assert.equal(es.selected.video_id, "EsDazn00003");
  assert.equal(es.selected.embeddable, false);
  assert.deepEqual(
    es.options.map((o) => o.video_id),
    ["EsDazn00003"],
  );
  assert.equal(isPlayableInCountry(SAMPLE[3], "ES"), false);
  assert.equal(isPlayableInCountry(SAMPLE[3], "FR"), true);
});

test("MH-5: URL helpers validate video IDs, use youtube-nocookie.com, and normalize thumbnails to i.ytimg.com", () => {
  assert.equal(
    youtubeEmbedUrl("FrDazn00001"),
    "https://www.youtube-nocookie.com/embed/FrDazn00001?autoplay=1&rel=0&modestbranding=1",
  );
  assert.equal(youtubeWatchUrl("FrDazn00001"), "https://www.youtube.com/watch?v=FrDazn00001");
  assert.equal(
    youtubeThumbnailUrl("FrDazn00001", "https://i3.ytimg.com/vi/FrDazn00001/maxresdefault.jpg"),
    "https://i.ytimg.com/vi/FrDazn00001/maxresdefault.jpg",
  );
  assert.equal(
    youtubeThumbnailUrl("FrDazn00001", "https://evil.example/x.jpg"),
    "https://i.ytimg.com/vi/FrDazn00001/hqdefault.jpg",
  );
  assert.equal(youtubeEmbedUrl("../bad"), null);
  assert.equal(youtubeWatchUrl("short"), null);
  assert.equal(formatHighlightDuration(312), "5:12");
  assert.equal(formatHighlightDuration(3665), "1:01:05");
  assert.equal(formatHighlightDuration(0), null);
});

test("MH-6: Priority 4 worldwide fallback serves unblocked official broadcaster while still excluding geo-blocked videos", () => {
  const ligaPortugal = [
    {
      channel_key: "fr_bein_sports",
      video_id: "FrBein00001",
      broadcaster_name: "beIN SPORTS France",
      territories: ["FR"],
      language: "fr",
      title: "Sporting CP 2-1 Benfica | Résumé",
      duration_seconds: 280,
      embeddable: true,
      region_allowed: ["FR", "MC"],
      region_blocked: null,
      priority: 15,
    },
    {
      channel_key: "pt_sport_tv",
      video_id: "PtSportTv02",
      broadcaster_name: "sport tv",
      territories: ["PT"],
      language: "pt",
      title: "Resumo: Sporting CP 2-1 Benfica - Liga Portugal",
      duration_seconds: 320,
      embeddable: true,
      region_allowed: null,
      region_blocked: null,
      priority: 10,
    },
    {
      channel_key: "au_bein_sports",
      video_id: "AuBein00003",
      broadcaster_name: "beIN SPORTS Australia",
      territories: ["AU"],
      language: "en",
      title: "Sporting CP 2-1 Benfica | Highlights",
      duration_seconds: 260,
      embeddable: true,
      region_allowed: null,
      region_blocked: ["PT"],
      priority: 10,
    },
  ];

  // US visitor (lang=en): no US/GLOBAL channel for Liga Portugal -> Priority 4 picks English unblocked
  // broadcaster first, excludes FR geo-restricted video, keeps sport tv as secondary option.
  const us = selectMatchHighlight(ligaPortugal, { detectedIso: "US", homeCountry: "", lang: "en" });
  assert.equal(us.matchedBy, "worldwide");
  assert.equal(us.territory, null);
  assert.equal(us.selected.video_id, "AuBein00003");
  assert.equal(us.selected.matchedTerritory, "AU");
  assert.deepEqual(
    us.options.map((o) => o.video_id),
    ["AuBein00003", "PtSportTv02"],
  );

  // Portuguese-speaking visitor in Japan (lang=pt): prefers Portuguese unblocked broadcaster first.
  const jpPt = selectMatchHighlight(ligaPortugal, { detectedIso: "JP", homeCountry: "", lang: "pt" });
  assert.equal(jpPt.matchedBy, "worldwide");
  assert.equal(jpPt.selected.video_id, "PtSportTv02");

  // Unknown IP (null) with no homeCountry: Priority 4 only allows unrestricted videos (excludes region_allowed & region_blocked).
  const noIp = selectMatchHighlight(ligaPortugal, { detectedIso: null, homeCountry: "", lang: "en" });
  assert.equal(noIp.matchedBy, "worldwide");
  assert.deepEqual(
    noIp.options.map((o) => o.video_id),
    ["PtSportTv02"],
  );

  // When every video is geo-blocked for the visitor, Priority 4 still returns null.
  const blockedOnly = [ligaPortugal[0]];
  const blockedRes = selectMatchHighlight(blockedOnly, { detectedIso: "US", homeCountry: "", lang: "en" });
  assert.equal(blockedRes.selected, null);
  assert.deepEqual(blockedRes.options, []);
});

test("MH-7: language preference breaks ties in bilingual territories and caps worldwide fallback to 3 options", () => {
  const swiss = [
    {
      channel_key: "ch_blue_sport_fr",
      video_id: "ChBlueFr001",
      broadcaster_name: "blue Sport",
      territories: ["CH", "LI"],
      language: "fr",
      title: "YB - Bâle | Résumé",
      duration_seconds: 240,
      embeddable: true,
      region_allowed: ["CH", "LI"],
      region_blocked: null,
      priority: 10,
    },
    {
      channel_key: "ch_blue_sport_de",
      video_id: "ChBlueDe002",
      broadcaster_name: "blue Sport DE",
      territories: ["CH", "LI"],
      language: "de",
      title: "YB - Basel | Zusammenfassung",
      duration_seconds: 240,
      embeddable: true,
      region_allowed: ["CH", "LI"],
      region_blocked: null,
      priority: 10,
    },
  ];

  assert.equal(
    selectMatchHighlight(swiss, { detectedIso: "CH", lang: "de" }).selected.video_id,
    "ChBlueDe002",
  );
  assert.equal(
    selectMatchHighlight(swiss, { detectedIso: "CH", lang: "fr" }).selected.video_id,
    "ChBlueFr001",
  );

  // Worldwide fallback caps options to 3 to keep the switcher uncluttered.
  const manyUnrestricted = ["A", "B", "C", "D", "E"].map((ch, idx) => ({
    channel_key: `ch_${ch}`,
    video_id: `WorldVid00${idx}`,
    broadcaster_name: `Broadcaster ${ch}`,
    territories: ["PT"],
    language: idx === 4 ? "fr" : "pt",
    title: `Match Highlights ${ch}`,
    duration_seconds: 200 + idx,
    embeddable: true,
    region_allowed: null,
    region_blocked: null,
    priority: 10,
  }));
  const capped = selectMatchHighlight(manyUnrestricted, { detectedIso: "US", lang: "fr" });
  assert.equal(capped.matchedBy, "worldwide");
  assert.equal(capped.options.length, 3);
  assert.equal(capped.selected.video_id, "WorldVid004");
});

test("MH-8: multi-platform VK Video, Bilibili, and China external highlights validate origins strictly", () => {
  const vk = {
    channel_key: "ru_okko_vk",
    platform: "vkvideo",
    video_id: "-64854490_456241234",
    embed_url: "https://vkvideo.ru/video_ext.php?oid=-64854490&id=456241234&hash=abcdef123456",
    watch_url: "https://vkvideo.ru/video-64854490_456241234",
    broadcaster_name: "Okko Спорт",
    territories: ["RU"],
    language: "ru",
    title: "Бавария - Дортмунд | Обзор матча",
    duration_seconds: 380,
    embeddable: true,
    thumbnail_url: "https://i.mycdn.me/videoPreview?id=999",
    region_allowed: ["RU"],
    region_blocked: null,
    priority: 10,
  };
  const cn = {
    channel_key: "cn_migu",
    platform: "external",
    video_id: "migu_20261207_001",
    embed_url: null,
    watch_url: "https://www.miguvideo.com/p/detail/123456",
    broadcaster_name: "咪咕视频",
    territories: ["CN"],
    language: "zh",
    title: "阿森纳 vs 切尔西 集锦",
    duration_seconds: 310,
    embeddable: false,
    thumbnail_url: "https://i0.hdslb.com/bfs/archive/abc.jpg",
    region_allowed: ["CN"],
    region_blocked: null,
    priority: 10,
  };
  const evil = {
    ...vk,
    video_id: "-64854490_999999",
    embed_url: "https://evil.example/embed",
    watch_url: "https://evil.example/watch",
    thumbnail_url: "https://evil.example/thumb.jpg",
  };

  assert.equal(highlightEmbedUrl(vk), vk.embed_url);
  assert.equal(highlightWatchUrl(vk), vk.watch_url);
  assert.equal(highlightThumbnailUrl(vk), vk.thumbnail_url);

  assert.equal(highlightEmbedUrl(cn), null);
  assert.equal(highlightWatchUrl(cn), cn.watch_url);
  assert.equal(highlightThumbnailUrl(cn), cn.thumbnail_url);

  assert.equal(highlightEmbedUrl(evil), null);
  assert.equal(highlightWatchUrl(evil), null);
  assert.equal(highlightThumbnailUrl(evil), null);

  const ruRes = selectMatchHighlight([vk, cn, evil], { detectedIso: "RU", lang: "ru" });
  assert.equal(ruRes.matchedBy, "detected");
  assert.equal(ruRes.selected.video_id, vk.video_id);
  assert.equal(ruRes.options.length, 1);

  const cnRes = selectMatchHighlight([vk, cn, evil], { detectedIso: "CN", lang: "en" });
  assert.equal(cnRes.matchedBy, "detected");
  assert.equal(cnRes.selected.video_id, cn.video_id);
});

test("MH-9: unverified RSS videos stay local to their broadcaster territory and never leak via worldwide or cross-border preference", () => {
  const rssFrOnly = [
    {
      channel_key: "fr_dazn_france",
      platform: "youtube",
      video_id: "RssFrDazn01",
      broadcaster_name: "DAZN France",
      territories: ["FR"],
      language: "fr",
      title: "Real Madrid - Barça | Résumé | LALIGA",
      duration_seconds: null,
      embeddable: false,
      region_allowed: null,
      region_blocked: null,
      region_verified: false,
      priority: 10,
    },
  ];

  // Physical visitor in France still gets their local French RSS broadcaster (as external link).
  const fr = selectMatchHighlight(rssFrOnly, { detectedIso: "FR", homeCountry: "", lang: "fr" });
  assert.equal(fr.matchedBy, "detected");
  assert.equal(fr.selected.video_id, "RssFrDazn01");
  assert.equal(fr.selected.embeddable, false);

  // Visitor in US must NOT get an unverified France-only RSS row via Priority 4 worldwide fallback.
  const us = selectMatchHighlight(rssFrOnly, { detectedIso: "US", homeCountry: "", lang: "en" });
  assert.equal(us.selected, null);
  assert.deepEqual(us.options, []);

  // Visitor physically in US with homeCountry=FRA must NOT get an unverified France-only RSS row across borders.
  const usPrefFr = selectMatchHighlight(rssFrOnly, { detectedIso: "US", homeCountry: "FRA", lang: "fr" });
  assert.equal(usPrefFr.selected, null);

  // Visitor with unknown IP (null) and explicit homeCountry=FRA still gets manual preference.
  const unknownIpPrefFr = selectMatchHighlight(rssFrOnly, { detectedIso: null, homeCountry: "FRA", lang: "fr" });
  assert.equal(unknownIpPrefFr.matchedBy, "preference");
  assert.equal(unknownIpPrefFr.selected.video_id, "RssFrDazn01");
});
