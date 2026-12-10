// FAILURE_MODES.md §22 (C6), written before the code: the club hero's plain image (ClubScoutUI.jsx Picture, Crest)
// goes through the site's checked resolver like Media: a Vega reference is never fetched from its reserved host, an
// image the gate refuses shows the initials.
// Avatar rules (20 Nov 2026, preview): Picture and Crest are now Media itself. These tests check that they hand
// Media the club's name and source, and that Media's own resolver and initials keep the guarantees above
// (Media's rendering is covered by media-assets.test.mjs).
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import * as format from "../dashboard/frontend/src/services/format.js";
import { resolveI18nStub } from "./support/render-component.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const requireLocal = createRequire(path.join(root, "dashboard/package.json"));
const React = requireLocal("react");
const { renderToStaticMarkup } = requireLocal("react-dom/server");
const babel = requireLocal("next/dist/compiled/babel/core");
const preset = requireLocal("next/dist/compiled/babel/preset-react");
const commonjs = requireLocal("next/dist/compiled/babel/plugin-transform-modules-commonjs");
const h = React.createElement;

async function loadUI() {
  const filename = path.join(root, "dashboard/frontend/src/components/ClubScoutUI.jsx");
  const code = babel.transformSync(await fs.readFile(filename, "utf8"), {
    presets: [[preset, { runtime: "classic" }]], plugins: [commonjs], babelrc: false, configFile: false, filename,
  }).code;
  const stubs = {
    "./Hint.jsx": { Hint: () => null, Term: ({ children }) => children },
    "../services/glossary.js": { explain: () => null },
    react: React,
    "next/link": { __esModule: true, default: ({ children, ...props }) => h("a", props, children) },
    "./Icon.jsx": { __esModule: true, default: () => null },
    "./ClubSkeleton.jsx": { __esModule: true, default: () => null },
    "./UI.jsx": {
      Skeleton: () => null,
      Media: ({ name, url, kind, label }) =>
        h("span", { "data-media": JSON.stringify({ name, url: url ?? null, kind, label: label ?? null }) }),
    },
    "./PhoneFold.jsx": { useCardFold: () => ({ section: {}, head: {}, part: "", button: null, wrap: (c) => c }) },
    "../hooks/FootballContext.jsx": { useFootball: () => null },
    "./PlayerScoutCharts.jsx": { PercentileBar: () => null, toneVar: () => "" },
    "./RankingDialog.jsx": { RankingTrigger: () => null },
    "../services/club-scout.js": { METRICS: {}, SITUATION_LABELS: {}, STYLE_AXES: [], formatMetric: String, rolling: () => [] },
    "../services/club-supported.js": {},
    "../services/format.js": format,
    "../services/grades.js": await import("../dashboard/frontend/src/services/grades.js"),
    "./ClubScout.module.css": { __esModule: true, default: new Proxy({}, { get: (_, name) => String(name) }) },
  };
  const mod = { exports: {} };
  vm.runInThisContext("(function(require,module,exports){" + code + "\n})", { filename })(
    (name) => {
      if (name in stubs) return stubs[name];
      const i18n = resolveI18nStub(name);
      if (i18n) return i18n;
      throw new Error("Unexpected import: " + name);
    },
    mod,
    mod.exports,
  );
  return mod.exports;
}

const REFERENCE = `https://media.vega.invalid/sha256/${"a".repeat(64)}.png`;

test("the club hero's crest resolves a Vega reference through /api/assets, never its reserved host", async () => {
  const { Crest } = await loadUI();
  const html = renderToStaticMarkup(h(Crest, { club: { name: "Churchill Brothers", imageUrl: REFERENCE } }));
  assert.ok(html.includes(JSON.stringify(REFERENCE).replaceAll('"', "&quot;")), html);
  const src = format.mediaImageSource(REFERENCE);
  assert.ok(src.includes(`/api/assets?url=${encodeURIComponent(REFERENCE)}`), src);
  assert.ok(!src.startsWith("https://media.vega.invalid"), src);
});

// VI-30 V19 (FAILURE_MODES_VI30.md, written before the code): a failure belongs to one source. Picture is keyed by its
// url, as Media is, so a new url starts a new attempt instead of keeping the previous one's initials.
test("a new url is a new attempt: Picture's attempt is keyed by its source", async () => {
  const { Picture } = await loadUI();
  const other = `https://media.vega.invalid/sha256/${"b".repeat(64)}.png`;
  let first, second;
  assert.doesNotThrow(() => {
    first = Picture({ name: "Churchill Brothers", url: REFERENCE });
    second = Picture({ name: "Churchill Brothers", url: other });
  }, "Picture must only wrap its keyed attempt (no hook of its own)");
  assert.equal(first.type, second.type);
  assert.deepEqual([first.key, second.key], [REFERENCE, other]);
  assert.equal(Picture({ name: "Churchill Brothers" }).key, "");
  // The markup is the same as before.
  assert.equal(renderToStaticMarkup(h(Picture, { name: "Churchill Brothers", url: REFERENCE })),
    renderToStaticMarkup(h(Picture, { name: "Churchill Brothers", url: REFERENCE, className: "crest" })));
});

test("a provider image goes the same way; a refused source shows the initials", async () => {
  const { Crest } = await loadUI();
  const pitch = renderToStaticMarkup(h(Crest, { club: { name: "Arsenal", imageUrl: "https://cdn.pitchapi.dev/images/teams/a.png" } }));
  assert.ok(pitch.includes("cdn.pitchapi.dev/images/teams/a.png"), pitch);
  assert.ok(format.mediaImageSource("https://cdn.pitchapi.dev/images/teams/a.png").includes("/api/assets?url=https%3A%2F%2Fcdn.pitchapi.dev%2Fimages%2Fteams%2Fa.png"));
  for (const url of ["https://evil.example/x.png", "javascript:alert(1)", `${REFERENCE}?x=1`, undefined])
    assert.equal(format.mediaImageSource(url), "", String(url));
  assert.equal(format.mediaInitials("Churchill Brothers"), "CB");
});
