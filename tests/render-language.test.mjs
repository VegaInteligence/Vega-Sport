// The language a server render formats and translates with (src/i18n/engine.js), written before the fix.
//
// Found on 10 December 2026: the engine keeps one language for the whole process (`activeLanguage`, read by
// `activeLocale()`, `number()`, `date()` and the engine's `t()`). Only the browser ever sets it, so on the server
// every page formats in French. In production an English /joueurs or /classement-joueurs is served « 84,1 » and
// drawn « 84.1 »: React #418 on 3 loads of 3. German pages hide it (same decimal comma).
//
// Failure modes and expected outcomes:
//  R1 Within a server render, the engine reads the page's language, from the language provider above it:
//     `getActiveLanguage()`, `activeLocale()`, the number formatter's default locale (« 84.1 » in English, « 84,1 »
//     in French, « 1.234 » in German) and the engine's `t()` (the page's messages).
//  R2 The language cannot be the process's, nor anything tied to the code that is running: pages in several
//     languages render at the same time in one process (static generation, ISR, concurrent requests), and React
//     streams them, resuming a suspended part from the callback of the data it waited for. A first fix that kept
//     the language in an AsyncLocalStorage entered by the provider lost it there: the parts resumed from the
//     data's callbacks were written in French again (found by the E2E test on 10 December 2026). Each page, and
//     each of its parts resumed later, keeps its own language.
//  R3 Outside a render (module code, a route, a test, the browser), nothing changes: the process language set by
//     `setActiveLocale` is read, as before; the reader, which can only work during a render, never throws out.
//  R4 Where no reader is installed (the browser, before the provider's module loads), the process language.
//  R5 A part rendered above the language provider reads the process language.
import { test } from "node:test";
import assert from "node:assert/strict";
import React from "../dashboard/node_modules/react/index.js";
import { renderToReadableStream } from "../dashboard/node_modules/react-dom/server.edge.js";

const engine = await import("../dashboard/frontend/src/i18n/engine.js");
const { formatNumber } = await import("../dashboard/frontend/src/model.js");

const h = React.createElement;
const Lang = React.createContext(null);
// The reader the language provider installs on the server (src/i18n/I18nProvider.jsx): its own context's value.
const reader = () => {
  const value = React.use(Lang);
  return value ? { lang: value.lang, messages: value.messages } : null;
};
const EN = { "test.word": "word" };
const DE = { "test.word": "Wort" };
const FR = { "test.word": "mot" };

function Figures({ data }) {
  const value = data ? React.use(data) : 84.1;
  return h("p", null, `${formatNumber(value, 1)}|${formatNumber(1234)}|${engine.t("test.word")}|${engine.getActiveLanguage()}`);
}
const later = (ms) => new Promise((resolve) => setTimeout(() => resolve(84.1), ms));
// A page: several parts suspended on data that arrives later, each resumed from that data's callback.
const page = (lang, messages, steps) =>
  h(Lang.Provider, { value: { lang, messages } }, ...steps.map((ms, i) => h(React.Suspense, { key: i, fallback: "…" }, h(Figures, { data: later(ms) }))));
async function lines(element) {
  const stream = await renderToReadableStream(element);
  await stream.allReady;
  const html = await new Response(stream).text();
  return [...html.matchAll(/<p>([^<]*)<\/p>/g)].map((m) => m[1]);
}

test("R1/R2: each page and each of its parts resumed later keep the page's language, rendered side by side", async () => {
  globalThis.__vegaRenderLanguage = { current: reader };
  try {
    const [en, de, fr] = await Promise.all([
      lines(page("en", EN, [5, 1, 7, 0, 3])),
      lines(page("de", DE, [1, 6, 0, 4, 2])),
      lines(page("fr", FR, [3, 0, 2, 6, 1])),
    ]);
    assert.equal(en.length, 5);
    assert.deepEqual(new Set(en), new Set(["84.1|1,234|word|en"]), en.join(" / "));
    assert.deepEqual(new Set(de), new Set(["84,1|1.234|Wort|de"]), de.join(" / "));
    assert.ok(fr.every((line) => /^84,1\|1\s234\|mot\|fr$/u.test(line)), fr.join(" / "));
  } finally {
    delete globalThis.__vegaRenderLanguage;
  }
});

test("R3: outside a render, the process language, as before; the reader never throws out", async () => {
  globalThis.__vegaRenderLanguage = { current: reader };
  try {
    assert.equal(engine.getActiveLanguage(), "fr");
    assert.equal(formatNumber(84.1, 1), "84,1");
    engine.setActiveLocale("en", EN);
    try {
      assert.equal(engine.getActiveLanguage(), "en");
      assert.match(engine.activeLocale(), /^en/);
      assert.equal(formatNumber(84.1, 1), "84.1");
      assert.equal(engine.t("test.word"), "word");
    } finally {
      engine.setActiveLocale("fr");
    }
  } finally {
    delete globalThis.__vegaRenderLanguage;
  }
});

test("R4/R5: no reader, or a part above the provider: the process language", async () => {
  assert.deepEqual(await lines(page("en", EN, [1])), ["84,1|1 234|test.word|fr"].map((l) => l), "no reader: as before");
  globalThis.__vegaRenderLanguage = { current: reader };
  try {
    assert.deepEqual(await lines(h(Figures, {})), ["84,1|1 234|test.word|fr"], "above the provider");
  } finally {
    delete globalThis.__vegaRenderLanguage;
  }
});
