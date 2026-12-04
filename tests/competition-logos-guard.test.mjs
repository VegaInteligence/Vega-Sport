// Failure modes LG-01, LG-02, LG-05, LG-06 (docs/audits/2026-12-04/competition-logos-and-edition-emblems-failure-modes.md).
// Written BEFORE implementation: enforces 100% official logo coverage across OPEN_CUP_CATALOG, WORLD_CUP_FALLBACK,
// CUP_LABELS, live /api/cups/index propagation, media.vega.invalid direct CloudFront resolution, and AGENTS.md policy.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import cupLogos from "../dashboard/shared/cup-logos.json" with { type: "json" };
import {
  CUP_LABELS,
  OPEN_CUP_CATALOG,
  WORLD_CUP_ARCHIVE_ID,
  WORLD_CUP_FALLBACK,
  WORLD_CUP_ID,
  mergeCupCatalog,
} from "../dashboard/frontend/src/services/cup-catalog.js";
import {
  editionArtworkUrl,
  familyArtworkUrl,
} from "../dashboard/frontend/src/services/competition-artwork.js";
import { acceptedImageSource } from "../dashboard/frontend/src/services/image-source.js";
import {
  directMediaCopy,
  safeResolvedMedia,
} from "../dashboard/frontend/src/services/resolved-media.js";

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const RETIRED_WC_2026_FAMILY_URL =
  "https://img.thesports.com/football/competition/da617cd58cd9cffaae0daec865457fb5.png";
const EXPECTED_CUP_LOGO_KEYS = Object.keys(CUP_LABELS).map((folder) => "open-matchday:" + folder);

test("LG-01/LG-02: every OPEN_CUP_CATALOG entry, WORLD_CUP_FALLBACK, and CUP_LABELS cup carries a valid official logo", () => {
  const logos = cupLogos.logos || {};
  const requiredIds = [
    WORLD_CUP_ID,
    ...OPEN_CUP_CATALOG.map((item) => item.id),
    ...EXPECTED_CUP_LOGO_KEYS,
  ];
  const missing = [];
  for (const id of requiredIds) {
    const entry = logos[id];
    const url = entry?.imageUrl;
    if (!url || !acceptedImageSource(url)) {
      missing.push(`${id} (${url ?? "missing"})`);
      continue;
    }
    assert.notEqual(
      url,
      RETIRED_WC_2026_FAMILY_URL,
      `${id} must not reuse the retired 2026 edition mark as a competition family logo`,
    );
    assert.ok(
      familyArtworkUrl(id, url),
      `${id} logo must survive familyArtworkUrl()`,
    );
  }
  assert.deepEqual(missing, [], `Competitions missing verified logos in cup-logos.json: ${missing.join(", ")}`);

  // Both World Cup family entries share the certified family emblem, while edition slots require edition_emblem.
  assert.equal(logos[WORLD_CUP_ID].imageUrl, logos[WORLD_CUP_ARCHIVE_ID].imageUrl);
  assert.equal(editionArtworkUrl(WORLD_CUP_ID, logos[WORLD_CUP_ID].imageUrl, null), undefined);
  const edRef = `https://media.vega.invalid/sha256/${"1".repeat(64)}.png`;
  assert.equal(
    editionArtworkUrl(WORLD_CUP_ID, logos[WORLD_CUP_ID].imageUrl, {
      imageUrl: edRef,
      role: "edition_emblem",
    }),
    edRef,
  );
});

test("LG-01b: mergeCupCatalog returns a logo for every OPEN_CUP_CATALOG entry, validates cupsIndex URLs, and falls back safely", () => {
  const liveLogo = `https://media.vega.invalid/sha256/${"c".repeat(64)}.png`;
  const validWcLogo = `https://media.vega.invalid/sha256/${"d".repeat(64)}.png`;
  const cupsIndex = {
    cups: [
      { id: "l_v0000240", key: "afcon", format: "results-v1", imageUrl: liveLogo },
      { id: "l_v0000236", key: "copa-libertadores", format: "matches-v1", imageUrl: liveLogo },
      // Untrusted / malformed URLs must NOT clobber verified static logos:
      { id: "l_v0000237", key: "copa-sudamericana", format: "matches-v1", imageUrl: "https://evil.example/fake.png" },
      { id: "l_v0000241", key: "copa-america", format: "results-v1", imageUrl: "   " },
      // Duplicate key where a valid logo appears alongside the retired 2026 mark: valid logo wins, retired mark never leaks:
      { id: "l_v0000064", key: "world-cup-history", format: "matches-v1", imageUrl: validWcLogo },
      { id: "l_v0000064", key: "world-cup-history", format: "matches-v1", imageUrl: RETIRED_WC_2026_FAMILY_URL },
    ],
  };
  const nativeWithRetiredWc = [{ id: WORLD_CUP_ID, name: "World Cup", country: "INT", imageUrl: RETIRED_WC_2026_FAMILY_URL, seasons: ["2026"] }];
  const merged = mergeCupCatalog(nativeWithRetiredWc, null, [], cupsIndex);
  for (const item of [WORLD_CUP_FALLBACK, ...OPEN_CUP_CATALOG]) {
    const found = merged.find((c) => c.id === item.id);
    assert.ok(found, `merged catalog must contain ${item.id}`);
    assert.ok(found.imageUrl && acceptedImageSource(found.imageUrl), `${item.id} must have a valid imageUrl`);
  }
  assert.equal(merged.find((c) => c.id === "nations-results:afcon").imageUrl, liveLogo);
  assert.equal(merged.find((c) => c.id === "open-cup:copa-libertadores").imageUrl, liveLogo);
  assert.equal(
    merged.find((c) => c.id === "open-cup:copa-sudamericana").imageUrl,
    cupLogos.logos["open-cup:copa-sudamericana"].imageUrl,
  );
  assert.equal(
    merged.find((c) => c.id === "nations-results:copa-america").imageUrl,
    cupLogos.logos["nations-results:copa-america"].imageUrl,
  );
  assert.equal(merged.find((c) => c.id === WORLD_CUP_ARCHIVE_ID).imageUrl, validWcLogo);
  // Native l_1XLtP0 carrying the retired 2026 mark falls back to the certified World Cup family logo:
  assert.equal(merged.find((c) => c.id === WORLD_CUP_ID).imageUrl, cupLogos.logos[WORLD_CUP_ID].imageUrl);
});

test("LG-05: directMediaCopy resolves valid media.vega.invalid SHA-256 references directly to CloudFront copies", () => {
  const hash = "b".repeat(64);
  for (const ext of ["png", "jpg", "webp"]) {
    const ref = `https://media.vega.invalid/sha256/${hash}.${ext}`;
    const direct = directMediaCopy(ref);
    assert.equal(
      direct,
      `https://dngp6kh9jx2bl.cloudfront.net/data/sources/v2/images/${hash}.${ext}`,
    );
    assert.equal(safeResolvedMedia(direct), direct);
  }
  for (const bad of [
    `https://media.vega.invalid/sha256/${hash.slice(1)}.png`,
    `https://media.vega.invalid/sha256/${hash.toUpperCase()}.png`,
    `https://media.vega.invalid/sha256/${hash}.jpeg`,
    `https://media.vega.invalid/sha256/${hash}.svg`,
    `https://media.vega.invalid/sha256/${hash}.png?v=1`,
    `https://media.vega.invalid/sha256/${hash}.png?`,
    `https://media.vega.invalid/sha256/${hash}.png#frag`,
    `https://media.vega.invalid/sha256/${hash}.png#`,
    `https://media.vega.invalid:444/sha256/${hash}.png`,
    `https://user:pass@media.vega.invalid/sha256/${hash}.png`,
    `https://media.vega.invalid/other/${hash}.png`,
    `http://media.vega.invalid/sha256/${hash}.png`,
    new URL(`https://media.vega.invalid/sha256/${hash}.png`),
    null,
    undefined,
  ]) {
    assert.equal(directMediaCopy(bad), "", `must reject malformed reference: ${bad}`);
  }
});

test("LG-06: AGENTS.md enshrines the mandatory competition and per-edition logo rule", () => {
  const agents = fs.readFileSync(path.join(REPO_ROOT, "AGENTS.md"), "utf8");
  assert.match(agents, /## Competition & edition logos/i);
  assert.match(agents, /logo_asset_id/);
  assert.match(agents, /emblem_asset_id/);
  assert.match(agents, /vega\.artwork/);
});
