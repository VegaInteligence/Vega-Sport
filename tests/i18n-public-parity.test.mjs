import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

import { SUPPORTED_LANGUAGES } from "../dashboard/frontend/src/i18n/config.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const FRONTEND = path.join(ROOT, "dashboard/frontend");
const SPLIT_PACKS = ["core", "extra"];

function isPlainObject(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

/**
 * Verifies exact 1-to-1 parity between JS source dictionaries (`src/i18n/messages-{core,extra}/*.js`)
 * and their mirrored static JSON files (`public/i18n/{core,extra}/*.json`).
 *
 * When a split pack exists in either location, both directories must exist, cover the exact
 * `SUPPORTED_LANGUAGES` set with zero orphan files, and carry identical keys and values.
 */
async function assertSplitPackParity(frontendDir, languages = SUPPORTED_LANGUAGES) {
  const expectedLangs = [...languages].sort();
  const expectedJs = expectedLangs.map((lang) => `${lang}.js`);
  const expectedJson = expectedLangs.map((lang) => `${lang}.json`);

  for (const pack of SPLIT_PACKS) {
    const jsDir = path.join(frontendDir, "src/i18n", `messages-${pack}`);
    const jsonDir = path.join(frontendDir, "public/i18n", pack);
    const hasJs = existsSync(jsDir);
    const hasJson = existsSync(jsonDir);

    assert.equal(
      hasJs,
      hasJson,
      `Asymmetric i18n "${pack}" split pack: src/i18n/messages-${pack} (${hasJs}) vs public/i18n/${pack} (${hasJson})`,
    );
    if (!hasJs && !hasJson) continue;

    const actualJs = readdirSync(jsDir)
      .filter((name) => name.endsWith(".js"))
      .sort();
    const actualJson = readdirSync(jsonDir)
      .filter((name) => name.endsWith(".json"))
      .sort();

    assert.deepEqual(actualJs, expectedJs, `src/i18n/messages-${pack} locale files mismatch`);
    assert.deepEqual(actualJson, expectedJson, `public/i18n/${pack} locale JSON files mismatch`);

    for (const lang of expectedLangs) {
      const jsPath = path.join(jsDir, `${lang}.js`);
      const jsonPath = path.join(jsonDir, `${lang}.json`);
      const mod = await import(`${pathToFileURL(jsPath).href}?parity=${Date.now()}-${Math.random()}`);
      const jsDict = mod.default;
      const jsonDict = JSON.parse(readFileSync(jsonPath, "utf8"));

      assert.ok(isPlainObject(jsDict), `src/i18n/messages-${pack}/${lang}.js must default-export a plain object`);
      assert.ok(isPlainObject(jsonDict), `public/i18n/${pack}/${lang}.json must contain a JSON object`);

      const jsKeys = Object.keys(jsDict).sort();
      const jsonKeys = Object.keys(jsonDict).sort();
      assert.deepEqual(
        jsonKeys,
        jsKeys,
        `Key drift between public/i18n/${pack}/${lang}.json and src/i18n/messages-${pack}/${lang}.js`,
      );
      assert.deepStrictEqual(
        jsonDict,
        jsDict,
        `Value drift between public/i18n/${pack}/${lang}.json and src/i18n/messages-${pack}/${lang}.js`,
      );
    }
  }
}

test("I18N-PARITY-1: public/i18n JSON packs mirror JS sources with exact parity", async () => {
  await assertSplitPackParity(FRONTEND, SUPPORTED_LANGUAGES);

  // Also lock parity for existing public/i18n/details/fr.json <-> src/i18n/details-fr.js
  // and verify clean locale JSON sets in public/i18n/{details,glossary}.
  const allLangFiles = [...SUPPORTED_LANGUAGES]
    .sort()
    .map((lang) => `${lang}.json`);
  const nonFrFiles = SUPPORTED_LANGUAGES.filter((lang) => lang !== "fr")
    .sort()
    .map((lang) => `${lang}.json`);

  for (const [staticPack, expectedFiles] of [
    ["details", allLangFiles],
    ["glossary", nonFrFiles],
  ]) {
    const dir = path.join(FRONTEND, "public/i18n", staticPack);
    assert.ok(existsSync(dir), `Missing public/i18n/${staticPack}`);
    const files = readdirSync(dir)
      .filter((name) => name.endsWith(".json"))
      .sort();
    assert.deepEqual(files, expectedFiles, `Unexpected locale JSON set in public/i18n/${staticPack}`);
    for (const file of files) {
      const parsed = JSON.parse(readFileSync(path.join(dir, file), "utf8"));
      assert.ok(isPlainObject(parsed), `public/i18n/${staticPack}/${file} must parse to an object`);
    }
  }

  const detailsFrJs = (await import("../dashboard/frontend/src/i18n/details-fr.js")).default;
  const detailsFrJson = JSON.parse(readFileSync(path.join(FRONTEND, "public/i18n/details/fr.json"), "utf8"));
  assert.deepStrictEqual(
    detailsFrJson,
    detailsFrJs,
    "Parity drift between public/i18n/details/fr.json and src/i18n/details-fr.js",
  );
});

test("I18N-PARITY-2: parity checker catches value drift, key drift, missing JSON, orphan files, and asymmetric packs", async () => {
  const langs = ["fr", "en"];

  const makeFixture = () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "vega-i18n-parity-"));
    writeFileSync(path.join(root, "package.json"), JSON.stringify({ type: "module" }));
    for (const pack of SPLIT_PACKS) {
      mkdirSync(path.join(root, "src/i18n", `messages-${pack}`), { recursive: true });
      mkdirSync(path.join(root, "public/i18n", pack), { recursive: true });
      for (const lang of langs) {
        const dict = { [`${pack}.title`]: `${pack}-${lang}`, [`${pack}.cta`]: `Go {name}` };
        writeFileSync(
          path.join(root, "src/i18n", `messages-${pack}`, `${lang}.js`),
          `export default ${JSON.stringify(dict, null, 2)};\n`,
        );
        writeFileSync(path.join(root, "public/i18n", pack, `${lang}.json`), JSON.stringify(dict));
      }
    }
    return root;
  };

  // 1. Clean matching fixture passes.
  const okDir = makeFixture();
  try {
    await assertSplitPackParity(okDir, langs);
  } finally {
    rmSync(okDir, { recursive: true, force: true });
  }

  // 2. Single translated value drift in JS vs public JSON fails.
  const valDriftDir = makeFixture();
  try {
    writeFileSync(
      path.join(valDriftDir, "public/i18n/core/en.json"),
      JSON.stringify({ "core.title": "STALE", "core.cta": "Go {name}" }),
    );
    await assert.rejects(() => assertSplitPackParity(valDriftDir, langs), /Value drift/);
  } finally {
    rmSync(valDriftDir, { recursive: true, force: true });
  }

  // 3. Key added to JS without updating public JSON fails.
  const keyDriftDir = makeFixture();
  try {
    writeFileSync(
      path.join(keyDriftDir, "src/i18n/messages-extra/fr.js"),
      `export default ${JSON.stringify({ "extra.title": "extra-fr", "extra.cta": "Go {name}", "extra.newKey": "New" })};\n`,
    );
    await assert.rejects(() => assertSplitPackParity(keyDriftDir, langs), /Key drift/);
  } finally {
    rmSync(keyDriftDir, { recursive: true, force: true });
  }

  // 4. Missing public JSON for one locale fails.
  const missingJsonDir = makeFixture();
  try {
    rmSync(path.join(missingJsonDir, "public/i18n/extra/en.json"));
    await assert.rejects(() => assertSplitPackParity(missingJsonDir, langs), /locale JSON files mismatch/);
  } finally {
    rmSync(missingJsonDir, { recursive: true, force: true });
  }

  // 5. Orphan locale JSON file fails.
  const orphanDir = makeFixture();
  try {
    writeFileSync(path.join(orphanDir, "public/i18n/core/xx.json"), "{}");
    await assert.rejects(() => assertSplitPackParity(orphanDir, langs), /locale JSON files mismatch/);
  } finally {
    rmSync(orphanDir, { recursive: true, force: true });
  }

  // 6. Asymmetric split directories (JS pack without public JSON mirror) fails.
  const asymDir = makeFixture();
  try {
    rmSync(path.join(asymDir, "public/i18n/extra"), { recursive: true, force: true });
    await assert.rejects(() => assertSplitPackParity(asymDir, langs), /Asymmetric i18n "extra" split pack/);
  } finally {
    rmSync(asymDir, { recursive: true, force: true });
  }
});
