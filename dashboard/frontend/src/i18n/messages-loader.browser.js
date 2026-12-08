// Browser-only loader for split i18n packs (OPT-5B).
// Fetches static CDN-cached JSON under /i18n/{core,extra}/<lang>.json so non-FR catalogs
// add 0 bytes to `.next/static/chunks/*.js`.
export const loadCorePack = (code) =>
  typeof fetch === "function"
    ? fetch(`/i18n/core/${code}.json`, { credentials: "same-origin" }).then((res) =>
        res.ok ? res.json() : null,
      )
    : Promise.resolve(null);

export const loadExtraPack = (code) =>
  typeof fetch === "function"
    ? fetch(`/i18n/extra/${code}.json`, { credentials: "same-origin" }).then((res) =>
        res.ok ? res.json() : null,
      )
    : Promise.resolve(null);
