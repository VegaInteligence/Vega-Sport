// Node / server-side ESM loader for split i18n packs (OPT-5B).
// Browser builds resolve `#i18n-loader` to `messages-loader.browser.js` (0 JS chunks for non-FR locales).
export const loadCorePack = (code) =>
  import(`./messages-core/${code}.js`).then((m) => m.default);

export const loadExtraPack = (code) =>
  import(`./messages-extra/${code}.js`).then((m) => m.default);
