// The language a server render formats and translates with (src/i18n/engine.js), written before the fix.
//
// Found on 10 December 2026: the engine keeps one language for the whole process (`activeLanguage`, read by
// `activeLocale()`, `number()`, `date()` and the engine's `t()`). Only the browser ever sets it, so on the server
// every page formats in French. In production an English /joueurs or /classement-joueurs is served « 84,1 » and
// drawn « 84.1 »: React #418 on 3 loads of 3. German pages hide it (same decimal comma).
//
// Failure modes and expected outcomes:
//  R1 Within a server render, the engine reads the render's language: `getActiveLanguage()`, `activeLocale()`, the
//     number formatter's default locale (« 84.1 » in English, « 84,1 » in French, « 1.234 » in German) and the
//     engine's `t()` (the render's messages).
//  R2 The language cannot be the process's: pages in several languages render at the same time in one process
//     (static generation, ISR, concurrent requests), each with awaits in between. Each render keeps its own
//     language across awaits and timers, whatever the others entered meanwhile.
//  R3 Outside a render (module code, a test, the browser), nothing changes: the process language set by
//     `setActiveLocale` is read, as before.
//  R4 Where the server hook is not installed (the browser, an edge route), entering a language does nothing and
//     throws nothing.
//  R5 A render that enters no language reads the process language (a page above the language provider).
import { test } from "node:test";
import assert from "node:assert/strict";

const engine = await import("../dashboard/frontend/src/i18n/engine.js");
const { formatNumber } = await import("../dashboard/frontend/src/model.js");

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const EN = { "test.word": "word" };
const DE = { "test.word": "Wort" };
const FR = { "test.word": "mot" };

// One render: it enters its language in its own async resource, as the provider does in React's work callback.
const render = (lang, messages, steps) =>
  Promise.resolve().then(async () => {
    engine.enterRenderLanguage(lang, messages);
    const seen = [];
    for (const ms of steps) {
      await pause(ms);
      seen.push({
        lang: engine.getActiveLanguage(),
        locale: engine.activeLocale(),
        decimal: formatNumber(84.1, 1),
        thousands: formatNumber(1234),
        word: engine.t("test.word"),
      });
    }
    return seen;
  });

test("R4: without the server hook, entering a language does nothing and throws nothing", () => {
  const hook = globalThis.__vegaRenderLanguage;
  delete globalThis.__vegaRenderLanguage;
  try {
    assert.doesNotThrow(() => engine.enterRenderLanguage("en", EN));
    assert.equal(engine.getActiveLanguage(), "fr");
  } finally {
    if (hook) globalThis.__vegaRenderLanguage = hook;
  }
});

test("R1/R2: each render keeps its own language across awaits, interleaved with the others", async () => {
  await import("../dashboard/frontend/src/server/render-language.js");
  assert.equal(typeof globalThis.__vegaRenderLanguage?.enter, "function", "the server hook is installed");
  const [en, de, fr] = await Promise.all([
    render("en", EN, [5, 1, 7, 0, 3]),
    render("de", DE, [1, 6, 0, 4, 2]),
    render("fr", FR, [3, 0, 2, 6, 1]),
  ]);
  for (const step of en) assert.deepEqual({ lang: step.lang, decimal: step.decimal, thousands: step.thousands, word: step.word }, { lang: "en", decimal: "84.1", thousands: "1,234", word: "word" });
  for (const step of de) assert.deepEqual({ lang: step.lang, decimal: step.decimal, thousands: step.thousands, word: step.word }, { lang: "de", decimal: "84,1", thousands: "1.234", word: "Wort" });
  for (const step of fr) assert.deepEqual({ lang: step.lang, decimal: step.decimal, word: step.word }, { lang: "fr", decimal: "84,1", word: "mot" });
  assert.ok(en.every((step) => /^en/.test(step.locale)), JSON.stringify(en[0]));
  assert.ok(de.every((step) => /^de/.test(step.locale)));
});

test("R3/R5: outside a render, the process language, as before", async () => {
  await import("../dashboard/frontend/src/server/render-language.js");
  await render("en", EN, [0]);
  assert.equal(engine.getActiveLanguage(), "fr", "a render's language does not leak to the process");
  assert.equal(formatNumber(84.1, 1), "84,1");
  engine.setActiveLocale("en", EN);
  try {
    assert.equal(engine.getActiveLanguage(), "en");
    assert.equal(formatNumber(84.1, 1), "84.1");
    assert.equal(engine.t("test.word"), "word");
    // A render that entered nothing reads the process language.
    const [step] = await Promise.resolve().then(async () => {
      await pause(1);
      return [{ lang: engine.getActiveLanguage(), decimal: formatNumber(84.1, 1) }];
    });
    assert.deepEqual(step, { lang: "en", decimal: "84.1" });
  } finally {
    engine.setActiveLocale("fr");
  }
});
