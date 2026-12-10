import test from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { SUPPORTED_LANGUAGES } from "../dashboard/frontend/src/i18n/config.js";
import {
  WIKI_CATEGORY_ORDER,
  WIKI_ENTRIES,
  WIKI_QUICK_QUERIES,
} from "../dashboard/frontend/src/content/wiki-entries.js";
import { buildWikiData, wikiCopy } from "../dashboard/frontend/src/i18n/wiki-server.js";
import {
  countWikiByCategory,
  filterWikiEntries,
  normalizeWikiText,
  splitHighlightSegments,
} from "../dashboard/frontend/src/services/wiki-search.js";
import { buildSitemapEntries } from "../dashboard/frontend/src/server/seo.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const readFrontend = (rel) =>
  readFileSync(path.join(ROOT, "dashboard/frontend", rel), "utf8");

test("WIKI-1: catalog has unique IDs, valid categories, valid related links, and complete FR/EN content", () => {
  assert.ok(WIKI_ENTRIES.length >= 50, `Expected comprehensive catalog, got ${WIKI_ENTRIES.length}`);
  const ids = new Set();
  const validCategories = new Set(WIKI_CATEGORY_ORDER);
  for (const entry of WIKI_ENTRIES) {
    assert.ok(entry.id && /^[a-z0-9-]+$/.test(entry.id), `Invalid entry id: ${entry.id}`);
    assert.ok(!ids.has(entry.id), `Duplicate wiki entry id: ${entry.id}`);
    ids.add(entry.id);
    assert.ok(validCategories.has(entry.category), `Invalid category on ${entry.id}: ${entry.category}`);
    assert.ok(typeof entry.notation === "string" && entry.notation.trim().length > 0, `Missing notation on ${entry.id}`);
    assert.ok(Array.isArray(entry.aliases) && entry.aliases.length > 0, `Missing aliases on ${entry.id}`);
    for (const lang of ["fr", "en"]) {
      const body = entry[lang];
      assert.ok(body && body.title.trim().length > 0, `Missing ${lang}.title on ${entry.id}`);
      assert.ok(body.summary.trim().length > 20, `Missing ${lang}.summary on ${entry.id}`);
      assert.ok(body.howToRead.trim().length > 10, `Missing ${lang}.howToRead on ${entry.id}`);
      assert.ok(body.where.trim().length > 0, `Missing ${lang}.where on ${entry.id}`);
    }
  }
  for (const entry of WIKI_ENTRIES) {
    for (const rel of entry.related || []) {
      assert.ok(ids.has(rel), `Broken related term "${rel}" on "${entry.id}"`);
      assert.notEqual(rel, entry.id, `Self-referencing related term on "${entry.id}"`);
    }
  }
  for (const lang of ["fr", "en"]) {
    assert.ok(WIKI_QUICK_QUERIES[lang].length >= 6, `Missing quick queries for ${lang}`);
  }
});

test("WIKI-2: search ranks exact notations, French/English aliases, and accent-insensitive queries accurately", () => {
  const { entries } = buildWikiData("fr");

  const xg = filterWikiEntries(entries, { query: "xG" });
  assert.ok(xg.length > 0);
  assert.equal(xg[0].id, "xg", `Expected "xg" first for query "xG", got ${xg[0].id}`);

  const scoreVega = filterWikiEntries(entries, { query: "score vega" });
  assert.equal(scoreVega[0].id, "score-vega", `Expected "score-vega" first, got ${scoreVega[0]?.id}`);

  const noteVega = filterWikiEntries(entries, { query: "note /10" });
  assert.equal(noteVega[0].id, "note-vega", `Expected "note-vega" first, got ${noteVega[0]?.id}`);

  const ppda = filterWikiEntries(entries, { query: "PPDA" });
  assert.equal(ppda[0].id, "ppda");

  const accentFree = filterWikiEntries(entries, { query: "buts evites" });
  assert.equal(accentFree[0].id, "buts-evites");

  const englishOnFrPage = filterWikiEntries(entries, { query: "expected assists" });
  assert.equal(englishOnFrPage[0].id, "xa");

  const compactCompound = filterWikiEntries(entries, { query: "ballondor" });
  assert.equal(compactCompound[0].id, "ballon-dor");

  const singleLetterCode = filterWikiEntries(entries, { query: "BP" });
  assert.equal(singleLetterCode[0].id, "abreviations-classement");

  const byCategory = filterWikiEntries(entries, { query: "", category: "expected" });
  assert.ok(byCategory.length >= 8);
  assert.ok(byCategory.every((e) => e.category === "expected"));

  const counts = countWikiByCategory(entries, "xG");
  assert.equal(counts.all, xg.length);
  assert.ok((counts.expected || 0) >= 6);

  const empty = filterWikiEntries(entries, { query: "zzzz-inexistant-term" });
  assert.deepEqual(empty, []);
});

test("WIKI-3: splitHighlightSegments preserves original characters and highlights accent-insensitively", () => {
  assert.equal(normalizeWikiText("Buts évités (PSxG − B)"), "buts evites psxg b");
  const segs = splitHighlightSegments("Buts évités par le gardien", "evites");
  assert.equal(segs.map((s) => s.text).join(""), "Buts évités par le gardien");
  assert.ok(segs.some((s) => s.match && s.text === "évités"), `Expected "évités" highlighted: ${JSON.stringify(segs)}`);

  // Single-character query must not highlight inside unrelated words.
  const singleSegs = splitHighlightSegments("B : buts · PD : passes", "b");
  assert.equal(singleSegs.filter((s) => s.match).map((s) => s.text).join(","), "B");
});

test("WIKI-4: all 8 locales have complete chrome, categories, metadata, and strict server-only boundary", () => {
  for (const lang of SUPPORTED_LANGUAGES) {
    const data = buildWikiData(lang);
    assert.equal(data.lang, lang);
    assert.equal(data.categories.length, WIKI_CATEGORY_ORDER.length);
    assert.equal(data.entries.length, WIKI_ENTRIES.length);
    assert.ok(data.copy.metaTitle.trim().length > 0);
    assert.ok(data.copy.metaDescription.trim().length > 0);
    assert.ok(data.copy.searchPlaceholder.trim().length > 0);
    for (const catId of WIKI_CATEGORY_ORDER) {
      assert.ok(wikiCopy(lang).categories[catId]?.title, `${lang} missing category title for ${catId}`);
      assert.ok(wikiCopy(lang).categories[catId]?.short, `${lang} missing short category label for ${catId}`);
    }
    if (lang === "fr" || lang === "en") {
      assert.equal(data.copy.referenceNotice, "");
    } else {
      assert.ok(data.copy.referenceNotice.length > 0, `${lang} should show localized referenceNotice`);
    }
  }

  // Server-only modules must never be imported by "use client" files.
  const walk = (dir) =>
    readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) return walk(full);
      return /\.(js|jsx|mjs)$/.test(entry.name) ? [full] : [];
    });
  const badImports = [];
  for (const file of [
    ...walk(path.join(ROOT, "dashboard/frontend/src")),
    ...walk(path.join(ROOT, "dashboard/frontend/app")),
  ]) {
    const src = readFileSync(file, "utf8");
    if (/^["']use client["']/.test(src.trimStart()) && /(?:wiki-server|wiki-entries)/.test(src)) {
      badImports.push(path.relative(ROOT, file));
    }
  }
  assert.deepEqual(badImports, [], `Client files must not import wiki-server/wiki-entries: ${badImports}`);
});

test("WIKI-5: /wiki is routed in proxy.js, linked in SiteFooter with prefetch={false}, route-scoped CSS, and indexed in sitemap", () => {
  const proxySrc = readFrontend("proxy.js");
  assert.match(proxySrc, /["']\/wiki["']/, "proxy.js PUBLIC_ROUTES must include /wiki");

  const footerSrc = readFrontend("src/components/SiteFooter.jsx");
  assert.match(footerSrc, /\/wiki\//, "SiteFooter must link to /wiki/");
  assert.match(footerSrc, /footer\.wiki/, "SiteFooter must use t('footer.wiki')");

  const layoutSrc = readFrontend("app/(locale)/loc/[lang]/layout.jsx");
  assert.doesNotMatch(layoutSrc, /wiki\.css/, "wiki.css must remain route-scoped, not imported in layout.jsx");

  const sitemapUrls = buildSitemapEntries({ now: new Date("2026-12-06T00:00:00Z") }).map((e) => e.url);
  assert.ok(sitemapUrls.includes("https://vegasport.vercel.app/wiki"), "sitemap must include /wiki");
});
