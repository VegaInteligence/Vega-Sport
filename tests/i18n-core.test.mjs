import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  SUPPORTED_LANGUAGES,
  LANGUAGE_META,
  LANG_COOKIE,
  LANG_STORAGE_KEY,
  normalizeLanguage,
  browserLanguage,
  countryToLanguage,
  resolveLanguage,
} from "../dashboard/frontend/src/i18n/config.js";
import {
  loadMessages,
  translate,
  formatLocaleDate,
  formatLocaleNumber,
  formatLocalePercent,
  formatOrdinal,
} from "../dashboard/frontend/src/i18n/engine.js";
import {
  toContract,
  fromContract,
  validateContract,
} from "../dashboard/frontend/src/services/user-preferences.js";
import { mergeFirstSignIn, mergeThreeWay } from "../dashboard/frontend/src/services/account-merge.js";
import { EMPTY_RESEARCH } from "../dashboard/frontend/src/services/research-storage.js";
import { canonicalPositionCode } from "../dashboard/frontend/src/services/advanced-filters.js";
import { weekPeriodLabel } from "../dashboard/frontend/src/services/home-insights.js";
import {
  dayTitle,
  dayInSentence,
  shortWeekday,
  weekTitle,
} from "../dashboard/frontend/src/services/calendar-week.js";
import { entityMetadata } from "../dashboard/frontend/src/server/seo.js";
import {
  localizeCountry,
  localizeCompetitionCountry,
} from "../dashboard/frontend/src/i18n/countries.js";
import {
  localizeMetricLabel,
  localizeMetricPreset,
  localizePositionBucket,
} from "../dashboard/frontend/src/i18n/domain.js";
import { SEASON_METRICS } from "../dashboard/frontend/src/services/season-player.js";
import { explain, glossaryTerms } from "../dashboard/frontend/src/services/glossary.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

test("I18N-1a: supports the exact 8 languages with pt-BR and native names", () => {
  assert.deepEqual([...SUPPORTED_LANGUAGES], ["fr", "en", "es", "de", "it", "nl", "pt", "ru"]);
  assert.equal(LANGUAGE_META.pt.locale, "pt-BR");
  assert.equal(LANGUAGE_META.ru.native, "Русский");
  assert.equal(LANG_COOKIE, "vega.lang");
  assert.equal(LANG_STORAGE_KEY, "statarena.language");
  assert.equal(normalizeLanguage("PT-BR"), "pt");
  assert.equal(normalizeLanguage("ru_RU"), "ru");
  assert.equal(normalizeLanguage("ja"), null);
});

test("I18N-1b: priority order Account -> Cookie -> IP country -> EN fallback (FR when no IP header)", () => {
  // Priority 1: Signed-in account beats cookie and IP
  assert.equal(
    resolveLanguage({ accountLanguage: "de", cookieLanguage: "fr", ipCountry: "RU", acceptLanguage: "ru-RU" }),
    "de",
  );
  // Priority 2: Cookie beats IP even when signed out and traveling to Russia
  assert.equal(
    resolveLanguage({ accountLanguage: null, cookieLanguage: "fr", ipCountry: "RU", acceptLanguage: "ru-RU" }),
    "fr",
  );
  // Priority 3: First visit (no account, no cookie) maps IP country -> language
  assert.equal(resolveLanguage({ ipCountry: "AR" }), "es");
  assert.equal(resolveLanguage({ ipCountry: "MX" }), "es");
  assert.equal(resolveLanguage({ ipCountry: "ES" }), "es");
  assert.equal(resolveLanguage({ ipCountry: "BR" }), "pt");
  assert.equal(resolveLanguage({ ipCountry: "PT" }), "pt");
  assert.equal(resolveLanguage({ ipCountry: "DE" }), "de");
  assert.equal(resolveLanguage({ ipCountry: "AT" }), "de");
  assert.equal(resolveLanguage({ ipCountry: "IT" }), "it");
  assert.equal(resolveLanguage({ ipCountry: "NL" }), "nl");
  assert.equal(resolveLanguage({ ipCountry: "RU" }), "ru");
  assert.equal(resolveLanguage({ ipCountry: "KZ" }), "ru");
  assert.equal(resolveLanguage({ ipCountry: "FR" }), "fr");
  assert.equal(resolveLanguage({ ipCountry: "SN" }), "fr");
  assert.equal(resolveLanguage({ ipCountry: "MA" }), "fr");
  assert.equal(resolveLanguage({ ipCountry: "GB" }), "en");
  assert.equal(resolveLanguage({ ipCountry: "US" }), "en");
  // Multilingual countries tie-broken by Accept-Language
  assert.equal(countryToLanguage("BE", "nl-BE,nl;q=0.9,fr;q=0.8"), "nl");
  assert.equal(countryToLanguage("BE", "fr-BE,fr;q=0.9"), "fr");
  assert.equal(countryToLanguage("CH", "de-CH,de;q=0.9"), "de");
  assert.equal(countryToLanguage("CH", "it-CH,it;q=0.9"), "it");
  assert.equal(countryToLanguage("CH", "fr-CH,fr;q=0.9"), "fr");
  assert.equal(countryToLanguage("CA", "fr-CA,fr;q=0.9"), "fr");
  assert.equal(countryToLanguage("CA", "en-CA,en;q=0.9"), "en");
  // Country outside the 8 languages falls back to English
  assert.equal(resolveLanguage({ ipCountry: "JP" }), "en");
  assert.equal(resolveLanguage({ ipCountry: "PL" }), "en");
  assert.equal(resolveLanguage({ ipCountry: "TR" }), "en");
  assert.equal(resolveLanguage({ ipCountry: "SE" }), "en");
  // Absent IP header (local dev / automated tests) keeps French default
  assert.equal(resolveLanguage({}), "fr");
});

// Failure modes of the first visit (no account, no cookie), written before the code (10 December 2026):
//  B1 A French speaker abroad (browser fr, address in the Netherlands) is served Dutch: the country decided alone.
//  B2 A browser in English at a French address is served French: same cause, the other way round.
//  B3 A browser that names none of the 8 languages (ja, zh) must still get the country's language, not a default.
//  B4 The browser's list is ordered by q, not by position; a language refused with q=0 is not a preference.
//  B5 A choice already made (account, cookie) must keep beating the browser.
//  B6 Without any country header (local runs, the whole E2E suite) the answer stays French whatever the browser,
//     so the suite's pages do not change language with the machine that runs them.
//  B7 A country header the hosting could not fill (XX, T1) still lets the browser decide.
test("I18N-1c: on a first visit the browser's language comes before the address's country", () => {
  // B1, B2
  assert.equal(resolveLanguage({ ipCountry: "NL", acceptLanguage: "fr-FR,fr;q=0.9,en;q=0.8" }), "fr");
  assert.equal(resolveLanguage({ ipCountry: "FR", acceptLanguage: "en-US,en;q=0.9" }), "en");
  assert.equal(resolveLanguage({ ipCountry: "US", acceptLanguage: "pt-BR,pt;q=0.9,en;q=0.8" }), "pt");
  // B3
  assert.equal(resolveLanguage({ ipCountry: "NL", acceptLanguage: "ja,zh-CN;q=0.9" }), "nl");
  assert.equal(resolveLanguage({ ipCountry: "JP", acceptLanguage: "ja" }), "en");
  assert.equal(resolveLanguage({ ipCountry: "JP", acceptLanguage: "ja,fr;q=0.5" }), "fr");
  assert.equal(resolveLanguage({ ipCountry: "DE", acceptLanguage: "*" }), "de");
  assert.equal(resolveLanguage({ ipCountry: "DE", acceptLanguage: "" }), "de");
  // B4
  assert.equal(resolveLanguage({ ipCountry: "FR", acceptLanguage: "en;q=0.5,es;q=0.9" }), "es");
  assert.equal(resolveLanguage({ ipCountry: "US", acceptLanguage: "fr;q=0,nl" }), "nl");
  assert.equal(resolveLanguage({ ipCountry: "IT", acceptLanguage: "fr;q=0" }), "it");
  // B5
  assert.equal(resolveLanguage({ cookieLanguage: "fr", ipCountry: "NL", acceptLanguage: "ru-RU,ru;q=0.9" }), "fr");
  assert.equal(
    resolveLanguage({ accountLanguage: "de", cookieLanguage: "fr", ipCountry: "NL", acceptLanguage: "ru-RU" }),
    "de",
  );
  // B6
  assert.equal(resolveLanguage({ acceptLanguage: "en-US,en;q=0.9" }), "fr");
  assert.equal(resolveLanguage({ ipCountry: "", acceptLanguage: "de-DE" }), "fr");
  assert.equal(resolveLanguage({ ipCountry: null, acceptLanguage: "de-DE" }), "fr");
  // B7
  assert.equal(resolveLanguage({ ipCountry: "XX", acceptLanguage: "de-DE,de;q=0.9" }), "de");
  assert.equal(resolveLanguage({ ipCountry: "XX", acceptLanguage: "" }), "fr");
  // The same reading of a browser's own list (navigator.languages), for the page once loaded
  assert.equal(browserLanguage(["ja-JP", "fr-CA", "en"]), "fr");
  assert.equal(browserLanguage(["ja-JP", "zh"]), null);
  assert.equal(browserLanguage([]), null);
  assert.equal(browserLanguage("nl-BE,nl;q=0.9,fr;q=0.8"), "nl");
  assert.equal(browserLanguage(undefined), null);
});

test("I18N-2: all 8 locale message catalogs have 100% key and placeholder parity", async () => {
  const catalogs = Object.fromEntries(
    await Promise.all(SUPPORTED_LANGUAGES.map(async (lang) => [lang, await loadMessages(lang)])),
  );
  const frKeys = Object.keys(catalogs.fr).sort();
  assert.ok(frKeys.length >= 60, `Expected at least 60 core message keys, got ${frKeys.length}`);
  const placeholders = (str) => [...str.matchAll(/\{([a-zA-Z0-9_]+)\}/g)].map((m) => m[1]).sort();

  for (const lang of SUPPORTED_LANGUAGES) {
    const dict = catalogs[lang];
    const keys = Object.keys(dict).sort();
    const missing = frKeys.filter((k) => !(k in dict));
    const extra = keys.filter((k) => !(k in catalogs.fr));
    assert.deepEqual(missing, [], `Missing keys in ${lang}: ${missing.join(", ")}`);
    assert.deepEqual(extra, [], `Extra keys in ${lang}: ${extra.join(", ")}`);
    for (const key of frKeys) {
      assert.equal(typeof dict[key], "string", `${lang}.${key} must be a string`);
      assert.ok(dict[key].trim().length > 0, `${lang}.${key} must be non-empty`);
      assert.deepEqual(
        placeholders(dict[key]),
        placeholders(catalogs.fr[key]),
        `Placeholder mismatch on ${lang}.${key}`,
      );
    }
  }
});

test("I18N-3: translate interpolation and Intl locale formatting work across locales", async () => {
  const en = await loadMessages("en");
  const ru = await loadMessages("ru");
  assert.equal(translate({ greeting: "Hello {name} ({count})" }, "greeting", { name: "Vega", count: 3 }), "Hello Vega (3)");
  assert.equal(translate(en, "nav.home"), "Overview");
  assert.equal(translate(ru, "nav.home"), "Обзор");
  assert.match(formatLocaleNumber(12480.5, "en", { maximumFractionDigits: 1 }), /12,480\.5/);
  assert.match(formatLocaleNumber(12480.5, "pt", { maximumFractionDigits: 1 }), /12\.480,5/);
  assert.ok(formatLocaleDate("2026-11-30", "en").includes("2026"));
  assert.ok(formatLocaleDate("2026-11-30", "ru").includes("2026"));
  assert.ok(formatLocalePercent(48.2, "en").includes("48.2"));
});

test("I18N-4: preferences contract v1 & account-merge carry language cleanly and stay backwards-compatible", () => {
  const legacy = validateContract({ v: 1, focus: "europe" });
  assert.equal(legacy.language, null);
  const invalid = validateContract({ v: 1, language: "ja" });
  assert.equal(invalid.language, null);

  const contract = toContract({ preferences: {}, research: EMPTY_RESEARCH, theme: "dark", competition: null, language: "pt" });
  assert.equal(contract.language, "pt");
  assert.equal(fromContract(contract).language, "pt");

  const { contract: mergedFirst } = mergeFirstSignIn(
    validateContract({ v: 1, language: "de" }),
    validateContract({ v: 1, language: "fr" }),
  );
  assert.equal(mergedFirst.language, "de");

  const { contract: mergedFallback } = mergeFirstSignIn(
    validateContract({ v: 1, language: null }),
    validateContract({ v: 1, language: "es" }),
  );
  assert.equal(mergedFallback.language, "es");

  const threeWay = mergeThreeWay(
    validateContract({ v: 1, language: "fr" }),
    validateContract({ v: 1, language: "ru" }),
    validateContract({ v: 1, language: "fr" }),
  );
  assert.equal(threeWay.language, "ru");
});

test("I18N-5: Cyrillic web and server font files exist and fonts.css declares Cyrillic unicode-range", () => {
  for (const rel of [
    "dashboard/frontend/public/fonts/inter-cyrillic.woff2",
    "dashboard/frontend/public/fonts/eb-garamond-cyrillic.woff2",
    "dashboard/frontend/src/server/fonts/inter-cyrillic-400-normal.woff",
    "dashboard/frontend/src/server/fonts/inter-cyrillic-700-normal.woff",
  ]) {
    assert.ok(existsSync(path.join(ROOT, rel)), `Missing Cyrillic font asset: ${rel}`);
  }
  const css = readFileSync(path.join(ROOT, "dashboard/frontend/src/fonts.css"), "utf8");
  assert.match(css, /inter-cyrillic\.woff2/);
  assert.match(css, /eb-garamond-cyrillic\.woff2/);
  assert.match(css, /U\+0400-045F/i);
});

test("I18N-6: Lot 0 position codes stabilize line matching independently of display language", () => {
  assert.equal(canonicalPositionCode("Gardien"), "G");
  assert.equal(canonicalPositionCode("G"), "G");
  assert.equal(canonicalPositionCode("Défenseur"), "D");
  assert.equal(canonicalPositionCode("D"), "D");
  assert.equal(canonicalPositionCode("Milieu"), "M");
  assert.equal(canonicalPositionCode("Milieu offensif"), "M");
  assert.equal(canonicalPositionCode("M"), "M");
  assert.equal(canonicalPositionCode("Attaquant"), "A");
  assert.equal(canonicalPositionCode("A"), "A");
});

test("I18N-7: formatOrdinal handles all 8 languages and Satori OG/report routes load Cyrillic fonts", () => {
  assert.equal(formatOrdinal(1, "fr"), "1er");
  assert.equal(formatOrdinal(2, "fr"), "2e");
  assert.equal(formatOrdinal(1, "en"), "1st");
  assert.equal(formatOrdinal(2, "en"), "2nd");
  assert.equal(formatOrdinal(3, "en"), "3rd");
  assert.equal(formatOrdinal(11, "en"), "11th");
  assert.equal(formatOrdinal(21, "en"), "21st");
  assert.equal(formatOrdinal(4, "es"), "4º");
  assert.equal(formatOrdinal(4, "de"), "4.");
  assert.equal(formatOrdinal(4, "it"), "4º");
  assert.equal(formatOrdinal(4, "nl"), "4e");
  assert.equal(formatOrdinal(4, "pt"), "4º");
  assert.equal(formatOrdinal(4, "ru"), "4-е");
  for (const lang of SUPPORTED_LANGUAGES) {
    const label = weekPeriodLabel({ start: "2026-11-23", end: "2026-11-29" }, lang);
    assert.ok(label.length > 0, `weekPeriodLabel(${lang}) must be non-empty`);
    assert.ok(
      !/[\u00a0\u2009\u202f]/.test(label),
      `weekPeriodLabel(${lang}) must normalize ICU whitespace for SSR/client hydration parity: ${JSON.stringify(label)}`,
    );
  }
  for (const rel of [
    "dashboard/frontend/app/api/og/route.jsx",
    "dashboard/frontend/app/api/rapport/image/route.jsx",
  ]) {
    const src = readFileSync(path.join(ROOT, rel), "utf8");
    assert.match(src, /inter-cyrillic-400-normal/, `${rel} must load Cyrillic 400 WOFF`);
    assert.match(src, /inter-cyrillic-700-normal/, `${rel} must load Cyrillic 700 WOFF`);
  }
});

test("I18N-8: directory metadata and calendar-week date formatters localize across all 8 languages without ICU thin-space drift", () => {
  assert.equal(entityMetadata("player", null, null).title, "Joueurs");
  assert.equal(entityMetadata("player", null, null, "en").title, "Players");
  assert.equal(entityMetadata("player", null, null, "ru").title, "Игроки");
  assert.equal(entityMetadata("club", null, null, "de").title, "Klubs");
  assert.equal(entityMetadata("match", null, null, "ru").title, "Календарь");

  for (const lang of SUPPORTED_LANGUAGES) {
    const samples = [
      dayTitle("2026-11-27", "2026-11-26", lang),
      dayTitle("2026-11-26", "2026-11-26", lang),
      dayInSentence("2026-12-02", lang),
      shortWeekday("2026-11-27", lang),
      weekTitle({ start: "2026-11-23", end: "2026-11-29" }, lang),
    ];
    for (const s of samples) {
      assert.ok(s.length > 0, `calendar-week (${lang}) produced empty label`);
      assert.ok(
        !/[\u00a0\u2009\u202f]/.test(s),
        `calendar-week (${lang}) must normalize ICU whitespace: ${JSON.stringify(s)}`,
      );
    }
  }

  for (const rel of [
    "dashboard/frontend/app/(locale)/loc/[lang]/competitions/page.jsx",
    "dashboard/frontend/app/(locale)/loc/[lang]/classement-joueurs/page.jsx",
    "dashboard/frontend/app/(locale)/loc/[lang]/power-ranking/page.jsx",
    "dashboard/frontend/app/(locale)/loc/[lang]/nations/page.jsx",
    "dashboard/frontend/app/(locale)/loc/[lang]/archives/page.jsx",
  ]) {
    const src = readFileSync(path.join(ROOT, rel), "utf8");
    assert.match(src, /export async function generateMetadata/, `${rel} must export localized generateMetadata`);
  }
});

test("I18N-9: countries, SEASON_METRICS, presets, and position buckets localize cleanly across all 8 languages", async () => {
  assert.equal(localizeCountry("Espagne", "fr"), "Espagne");
  assert.equal(localizeCountry("ESP", "en"), "Spain");
  assert.equal(localizeCountry("Espagne", "ru"), "Испания");
  assert.equal(localizeCountry("ENG", "ru"), "Англия");
  assert.equal(localizeCountry("Angleterre", "en"), "England");
  assert.equal(localizeCountry("UEFA", "ru"), "Европа");
  assert.equal(
    localizeCompetitionCountry({ id: "l_laliga", name: "LaLiga", country: "ESP" }, "ru"),
    "Испания",
  );
  assert.equal(
    localizeCompetitionCountry({ id: "l_laliga", name: "LaLiga", country: "ESP" }, "fr"),
    "Espagne",
  );

  for (const lang of SUPPORTED_LANGUAGES) {
    const messages = await loadMessages(lang);
    const t = (key, vars) => translate(messages, key, vars);
    for (const [metricKey, def] of Object.entries(SEASON_METRICS)) {
      const label = localizeMetricLabel(metricKey, t, def.label);
      assert.ok(label && !label.startsWith("metrics."), `Missing metrics.${metricKey} in ${lang}`);
      if (lang === "fr") assert.equal(label, def.label);
    }
    for (const preset of ["overview", "attack", "creation", "defence", "keeper"]) {
      const label = localizeMetricPreset(preset, t);
      assert.ok(label && !label.startsWith("metrics.preset."), `Missing metrics.preset.${preset} in ${lang}`);
    }
    for (const pos of ["Gardien", "Défenseur", "Milieu", "Milieu offensif", "Attaquant"]) {
      const label = localizePositionBucket(pos, t);
      assert.ok(label && !label.startsWith("metrics.position."), `Missing position bucket ${pos} in ${lang}`);
      if (lang !== "fr") {
        assert.notEqual(label, pos, `Position ${pos} should be translated in ${lang}`);
      }
    }
  }
});

test("I18N-10: all 7 static glossary JSON files have 100% key parity, clean prose, and localized suffix handling", () => {
  const canonicalKeys = glossaryTerms();
  assert.ok(canonicalKeys.length >= 250);
  for (const lang of SUPPORTED_LANGUAGES.filter((l) => l !== "fr")) {
    const file = path.join(ROOT, `dashboard/frontend/public/i18n/glossary/${lang}.json`);
    assert.ok(existsSync(file), `Missing glossary JSON: ${file}`);
    const parsed = JSON.parse(readFileSync(file, "utf8"));
    assert.ok(parsed.terms && typeof parsed.terms === "object", `${lang} glossary missing terms`);
    assert.ok(parsed.suffixes && typeof parsed.suffixes === "object", `${lang} glossary missing suffixes`);
    for (const suffix of [" / match", " / 90 min", " /90"]) {
      assert.ok(typeof parsed.suffixes[suffix] === "string" && parsed.suffixes[suffix].trim().length > 0, `${lang} missing suffix ${suffix}`);
    }
    const missing = canonicalKeys.filter((k) => !(k in parsed.terms));
    const extra = Object.keys(parsed.terms).filter((k) => !canonicalKeys.includes(k));
    assert.deepEqual(missing, [], `${lang} glossary missing keys`);
    assert.deepEqual(extra, [], `${lang} glossary extra keys`);
    for (const [k, text] of Object.entries(parsed.terms)) {
      assert.ok(typeof text === "string" && text.trim().length > 0, `${lang} glossary empty value for ${k}`);
      assert.ok(text.length <= 220, `${lang} glossary too long (${text.length}) for ${k}`);
      assert.doesNotMatch(text, /[=×∑Σ]/, `${lang} glossary formula symbol in ${k}`);
    }
    const perMatch = explain("Tirs / match", parsed);
    assert.ok(perMatch && perMatch.endsWith(parsed.suffixes[" / match"]), `${lang} suffix match failed: ${perMatch}`);
    assert.notEqual(perMatch, explain("Tirs / match"), `${lang} must differ from French`);
  }
});

// Failure modes & expected outcomes for the zero-bloat detail i18n namespace (Lot B3b):
//  D1 details-fr.js and all 7 public/i18n/details/{en,es,de,it,nl,pt,ru}.json files must exist,
//     parse as flat string dictionaries, and share 100% identical key and {placeholder} sets.
//  D2 loadServerDetails(lang) resolves French from details-fr.js and each non-FR language from
//     public/i18n/details/<lang>.json; translateDetail() interpolates {vars} and falls back cleanly.
//  D3 Zero missing static t("...") or td("...") keys across dashboard/frontend/{src,app}.
//  D4 details-server.js must never be imported by any "use client" module (0 client JS bytes).
test("I18N-11: zero-bloat detail i18n JSON packs have 100% parity, zero missing static keys, and strict server-only boundary", async () => {
  const detailsFr = (await import("../dashboard/frontend/src/i18n/details-fr.js")).default;
  const { loadServerDetails } = await import("../dashboard/frontend/src/i18n/details-server.js");
  const { translateDetail } = await import("../dashboard/frontend/src/i18n/details-client.js");
  const frMessages = (await import("../dashboard/frontend/src/i18n/messages/fr.js")).default;

  const frKeys = Object.keys(detailsFr).sort();
  assert.ok(frKeys.length > 0, "details-fr.js must contain detail keys");
  const placeholders = (str) => [...String(str).matchAll(/\{([a-zA-Z0-9_]+)\}/g)].map((m) => m[1]).sort();

  for (const lang of SUPPORTED_LANGUAGES) {
    const loaded = await loadServerDetails(lang);
    assert.ok(loaded && typeof loaded === "object", `loadServerDetails(${lang}) failed`);
    if (lang === "fr") {
      assert.deepEqual(Object.keys(loaded).sort(), frKeys);
      continue;
    }
    const file = path.join(ROOT, `dashboard/frontend/public/i18n/details/${lang}.json`);
    assert.ok(existsSync(file), `Missing detail JSON: ${file}`);
    const parsed = JSON.parse(readFileSync(file, "utf8"));
    const keys = Object.keys(parsed).sort();
    assert.deepEqual(keys, frKeys, `${lang} details JSON key mismatch vs details-fr.js`);
    for (const k of frKeys) {
      assert.ok(typeof parsed[k] === "string" && parsed[k].trim().length > 0, `${lang} details empty value for ${k}`);
      assert.deepEqual(
        placeholders(parsed[k]),
        placeholders(detailsFr[k]),
        `${lang} details placeholder mismatch for ${k}`,
      );
    }
    assert.deepEqual(loaded, parsed, `loadServerDetails(${lang}) must match public/i18n/details/${lang}.json`);
  }

  // Fallback and interpolation contract
  assert.equal(translateDetail({ "sample.x": "Hello {name}" }, "sample.x", { name: "Vega" }), "Hello Vega");
  assert.equal(translateDetail({}, "nonexistent.key"), "nonexistent.key");

  // Walk frontend sources for static t("...") / td("...") missing keys and server-only boundary
  const walk = (dir) =>
    readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) return entry.name === "messages" ? [] : walk(full);
      return /\.(js|jsx|mjs)$/.test(entry.name) ? [full] : [];
    });
  const missingT = [];
  const missingTd = [];
  const badServerImports = [];
  for (const file of [
    ...walk(path.join(ROOT, "dashboard/frontend/src")),
    ...walk(path.join(ROOT, "dashboard/frontend/app")),
  ]) {
    const src = readFileSync(file, "utf8");
    const rel = path.relative(ROOT, file);
    if (/^["']use client["']/.test(src.trimStart()) && /details-server/.test(src)) {
      badServerImports.push(rel);
    }
    for (const m of src.matchAll(/\b(?:t|tr)\(\s*["']([a-zA-Z0-9_.-]+)["']/g)) {
      const key = m[1];
      if (key.includes(".") && !(key in frMessages)) missingT.push(`${rel}:${key}`);
    }
    for (const m of src.matchAll(/\btd\(\s*["']([a-zA-Z0-9_.-]+)["']/g)) {
      const key = m[1];
      if (key.includes(".") && !(key in detailsFr)) missingTd.push(`${rel}:${key}`);
    }
  }
  assert.deepEqual(badServerImports, [], `Client files must not import details-server.js: ${badServerImports}`);
  assert.deepEqual(missingT, [], `Missing static t() keys: ${missingT}`);
  assert.deepEqual(missingTd, [], `Missing static td() keys: ${missingTd}`);
});
