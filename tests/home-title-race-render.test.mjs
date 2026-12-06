import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { defaultI18nStub } from "./support/render-component.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const requireLocal = createRequire(path.join(root, "dashboard/package.json"));
const React = requireLocal("react");
const { renderToStaticMarkup } = requireLocal("react-dom/server");
const babel = requireLocal("next/dist/compiled/babel/core");
const preset = requireLocal("next/dist/compiled/babel/preset-react");
const commonjs = requireLocal("next/dist/compiled/babel/plugin-transform-modules-commonjs");
const h = React.createElement;
const src = (file) => import(path.join(root, "dashboard/frontend/src", file));

async function loadHomeSeason() {
  const stubs = {
    react: React,
    "next/link": {
      __esModule: true,
      default: ({ href, prefetch: _p, children, ...rest }) =>
        h("a", { href, ...rest }, children),
    },
    "./Icon.jsx": {
      __esModule: true,
      default: ({ name }) => h("svg", { "data-icon": name }),
    },
    "./PhoneFold.jsx": {
      usePhoneFold: () => ({ fold: {}, toggle: {} }),
      PhoneFoldToggle: () => null,
    },
    "./BallonDorIcon.jsx": { __esModule: true, default: () => null },
    "./UI.jsx": {
      AvatarGroup: () => null,
      Media: ({ name }) => h("img", { alt: name }),
    },
    "../hooks/FootballContext.jsx": {
      useFootballData: () => ({
        href: (url, params = {}) => url + "?" + new URLSearchParams(params),
      }),
    },
    "../services/format.js": await src("services/format.js"),
    "../services/fixtures.js": await src("services/fixtures.js"),
    "../services/home-insights.js": await src("services/home-insights.js"),
    "./HomeCommon.jsx": {
      ChartTip: ({ children }) => h("div", { className: "home-tip" }, children),
      countdown: () => "",
      fixtureHref: () => "/matchs",
      FormDots: ({ form }) => h("span", { className: "form-dots" }, (form || []).join("")),
      Kicker: ({ children }) => h("span", { className: "kicker" }, children),
      lastName: (n) => n,
      ordinal: (n) => String(n),
      relativeDay: () => "",
    },
    "../i18n/I18nProvider.jsx": defaultI18nStub,
  };
  const filename = path.join(root, "dashboard/frontend/src/components/HomeSeason.jsx");
  const source = await fs.readFile(filename, "utf8");
  const compiled = babel.transformSync(source, {
    presets: [[preset, { runtime: "classic" }]],
    plugins: [commonjs],
    babelrc: false,
    configFile: false,
    filename,
  }).code;
  const mod = { exports: {} };
  vm.runInThisContext("(function(require,module,exports){" + compiled + "\n})", { filename })(
    (name) => {
      if (!(name in stubs)) throw Error("Unexpected import " + name);
      return stubs[name];
    },
    mod,
    mod.exports,
  );
  return { exports: mod.exports, source };
}

const makeCumulative = (len, last) =>
  Array.from({ length: len }, (_, i) => Math.round(((i + 1) / len) * last));

const competitions = new Map([
  ["l_0ErfuF", { id: "l_0ErfuF", name: "LaLiga", imageUrl: "" }],
  ["l_4WFCIZ", { id: "l_4WFCIZ", name: "Premier League", imageUrl: "" }],
]);

test("TitleRace omits played-count badges and uneven note when all top-6 clubs have the same match count", async () => {
  const { exports: { TitleRace } } = await loadHomeSeason();
  const evenTable = {
    leagueId: "l_4WFCIZ",
    played: 14,
    rows: [
      { id: "t1", rank: 1, name: "Arsenal FC", points: 31, form: ["W", "D", "D", "D", "D"], cumulative: makeCumulative(14, 31) },
      { id: "t2", rank: 2, name: "Manchester City FC", points: 27, form: ["L", "D", "D", "W", "D"], cumulative: makeCumulative(14, 27) },
      { id: "t3", rank: 3, name: "Liverpool FC", points: 25, form: ["W", "W", "D", "W", "L"], cumulative: makeCumulative(14, 25) },
      { id: "t4", rank: 4, name: "Brighton", points: 24, form: ["W", "L", "L", "D", "D"], cumulative: makeCumulative(14, 24) },
      { id: "t5", rank: 5, name: "Leeds United FC", points: 23, form: ["W", "W", "W", "L", "W"], cumulative: makeCumulative(14, 23) },
      { id: "t6", rank: 6, name: "Brentford FC", points: 22, form: ["L", "W", "W", "D", "D"], cumulative: makeCumulative(14, 22) },
    ],
  };
  const html = renderToStaticMarkup(h(TitleRace, { tables: [evenTable], competitions, initial: "l_4WFCIZ" }));
  assert.doesNotMatch(html, /home-race-note/);
  assert.doesNotMatch(html, /is-behind/);
  assert.doesNotMatch(html, /14 m\./);
});

test("TitleRace surfaces match counts and uneven caption when clubs have different matches played (e.g. LaLiga 14–16)", async () => {
  const { exports: { TitleRace }, source } = await loadHomeSeason();
  const unevenTable = {
    leagueId: "l_0ErfuF",
    played: 16,
    rows: [
      { id: "t_fcb", rank: 1, name: "FC Barcelona", points: 45, form: ["W", "W", "W", "W", "W"], cumulative: makeCumulative(16, 45) },
      { id: "t_rma", rank: 2, name: "Real Madrid CF", points: 37, form: ["W", "W", "L", "W", "D"], cumulative: makeCumulative(16, 37) },
      { id: "t_atm", rank: 3, name: "Club Atlético de Madrid", points: 34, form: ["L", "W", "W", "L", "L"], cumulative: makeCumulative(16, 34) },
      { id: "t_bet", rank: 4, name: "Real Betis Balompié", points: 30, form: ["W", "W", "D", "L", "W"], cumulative: makeCumulative(15, 30) },
      { id: "t_sev", rank: 5, name: "Sevilla FC", points: 22, form: ["W", "L", "D", "D", "W"], cumulative: makeCumulative(14, 22) },
      { id: "t_rso", rank: 6, name: "Real Sociedad de Fútbol", points: 22, form: ["W", "L", "L", "L", "L"], cumulative: makeCumulative(16, 22) },
    ],
  };
  const html = renderToStaticMarkup(h(TitleRace, { tables: [unevenTable], competitions, initial: "l_0ErfuF" }));
  assert.match(html, /<p class="home-race-note">Par matchs joués · de 14 à 16 matchs disputés<\/p>/);
  assert.equal((html.match(/>16 m\.<\/small>/g) || []).length, 4);
  assert.equal((html.match(/class="is-behind" title="Matchs joués : 15">15 m\.<\/small>/g) || []).length, 1);
  assert.equal((html.match(/class="is-behind" title="Matchs joués : 14">14 m\.<\/small>/g) || []).length, 1);
  assert.equal((html.match(/class="is-behind"/g) || []).length, 2);
  // Hover marker must never float past a team's actual played curve.
  assert.match(source, /day && day <= t\.cumulative\.length/);
});
