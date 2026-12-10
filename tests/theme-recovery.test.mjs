import test from "node:test";
import assert from "node:assert/strict";
import {
  THEME_KEY,
  applyTheme,
  restoreTheme,
} from "../dashboard/frontend/src/services/local-preferences.js";

function installDom({ stored = null, refuseStorage = false, prefersLight = false, initialTheme = "dark", hasIcon = false, iconHref = "", hasMeta = false, metaContent = "" } = {}) {
  const storage = new Map();
  if (stored !== null) storage.set(THEME_KEY, stored);
  const calls = { favicon: [], themeColor: [], themeWrites: 0 };
  let currentTheme = initialTheme;
  let iconNode = hasIcon
    ? { id: "vega-icon", getAttribute: (name) => (name === "href" ? iconHref : null), href: iconHref }
    : null;
  let metaNode = hasMeta
    ? { id: "vega-theme-color", getAttribute: (name) => (name === "content" ? metaContent : null), content: metaContent }
    : null;

  const dataset = {};
  Object.defineProperty(dataset, "theme", {
    enumerable: true,
    get: () => currentTheme,
    set: (value) => {
      calls.themeWrites++;
      currentTheme = value;
    },
  });

  const localStorageMock = {
    getItem(key) {
      if (refuseStorage) throw new Error("SecurityError");
      return storage.has(key) ? storage.get(key) : null;
    },
    setItem(key, value) {
      if (refuseStorage) throw new Error("SecurityError");
      storage.set(key, String(value));
    },
    removeItem(key) {
      if (refuseStorage) throw new Error("SecurityError");
      storage.delete(key);
    },
  };

  const windowMock = {
    localStorage: localStorageMock,
    matchMedia: (query) => ({
      matches: query.includes("light") ? prefersLight : !prefersLight,
    }),
    __vegaSetFavicon(theme) {
      calls.favicon.push(theme);
      const href = `/branding/vega/icon-${theme === "light" ? "light" : "dark"}.svg?v=5`;
      iconNode = { id: "vega-icon", getAttribute: (name) => (name === "href" ? href : null), href };
    },
    __vegaSetThemeColor(theme) {
      calls.themeColor.push(theme);
      const content = theme === "light" ? "#F6F8FB" : "#0E0F12";
      metaNode = { id: "vega-theme-color", getAttribute: (name) => (name === "content" ? content : null), content };
    },
    dispatchEvent() {},
  };

  const documentMock = {
    documentElement: {
      dataset,
      setAttribute() {},
      removeAttribute() {},
    },
    body: { offsetHeight: 0 },
    getElementById(id) {
      if (id === "vega-icon") return iconNode;
      if (id === "vega-theme-color") return metaNode;
      return null;
    },
  };

  globalThis.window = windowMock;
  globalThis.localStorage = localStorageMock;
  globalThis.document = documentMock;
  globalThis.CustomEvent = class CustomEvent {
    constructor(type, init) {
      this.type = type;
      this.detail = init?.detail;
    }
  };
  globalThis.requestAnimationFrame = (fn) => fn();

  return {
    calls,
    getTheme: () => currentTheme,
    getIcon: () => iconNode,
    getMeta: () => metaNode,
    stripHead: () => {
      currentTheme = "dark";
      iconNode = null;
      metaNode = null;
    },
  };
}

test("GH113-T1: restores stored light theme, favicon and theme-color after document recreation", () => {
  const env = installDom({ stored: "light", prefersLight: false, initialTheme: "dark", hasIcon: false, hasMeta: false });
  const shown = restoreTheme();
  assert.equal(shown, "light");
  assert.equal(env.getTheme(), "light");
  assert.deepEqual(env.calls.favicon, ["light"]);
  assert.deepEqual(env.calls.themeColor, ["light"]);
});

test("GH113-T2: restores stored dark theme and both head tags when stripped", () => {
  const env = installDom({ stored: "dark", prefersLight: true, initialTheme: "dark", hasIcon: false, hasMeta: false });
  const shown = restoreTheme();
  assert.equal(shown, "dark");
  assert.equal(env.getTheme(), "dark");
  assert.deepEqual(env.calls.favicon, ["dark"]);
  assert.deepEqual(env.calls.themeColor, ["dark"]);
});

test("GH113-T3: restores OS light theme when localStorage is refused", () => {
  const env = installDom({ refuseStorage: true, prefersLight: true, initialTheme: "dark", hasIcon: false, hasMeta: false });
  const shown = restoreTheme();
  assert.equal(shown, "light");
  assert.equal(env.getTheme(), "light");
  assert.deepEqual(env.calls.favicon, ["light"]);
  assert.deepEqual(env.calls.themeColor, ["light"]);
});

test("GH113-T4: restores in-memory theme choice after applyTheme when localStorage is refused", () => {
  const env = installDom({ refuseStorage: true, prefersLight: false, initialTheme: "dark", hasIcon: true, iconHref: "/branding/vega/icon-dark.svg?v=5", hasMeta: true, metaContent: "#0E0F12" });
  applyTheme("light");
  assert.equal(env.getTheme(), "light");
  env.calls.favicon.length = 0;
  env.calls.themeColor.length = 0;
  env.stripHead();
  const shown = restoreTheme();
  assert.equal(shown, "light");
  assert.equal(env.getTheme(), "light");
  assert.deepEqual(env.calls.favicon, ["light"]);
  assert.deepEqual(env.calls.themeColor, ["light"]);
});

test("GH113-T5: idempotent no-op when theme, icon and theme-color are already intact", () => {
  const env = installDom({
    stored: "light",
    prefersLight: false,
    initialTheme: "light",
    hasIcon: true,
    iconHref: "/branding/vega/icon-light.svg?v=5",
    hasMeta: true,
    metaContent: "#F6F8FB",
  });
  const shown = restoreTheme();
  assert.equal(shown, "light");
  assert.equal(env.calls.themeWrites, 0);
  assert.deepEqual(env.calls.favicon, []);
  assert.deepEqual(env.calls.themeColor, []);
});
