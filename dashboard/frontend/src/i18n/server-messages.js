// Server-only core & extra i18n dictionary loader (OPT-5B).
// Mirrors details-server.js: imported ONLY by Server Components / metadata helpers,
// adding 0 bytes to client JS bundles while reading static public/i18n/{core,extra}/*.json.
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { DEFAULT_LANGUAGE, normalizeLanguage } from "./config.js";
import frCoreMessages from "./messages-core/fr.js";
import frExtraMessages from "./messages-extra/fr.js";

const coreCache = new Map([["fr", frCoreMessages]]);
const extraCache = new Map([["fr", frExtraMessages]]);
const MODULE_DIR = path.dirname(fileURLToPath(import.meta.url));

async function readPackJson(kind, code) {
  const candidates = [
    path.join(process.cwd(), "public/i18n", kind, `${code}.json`),
    path.join(process.cwd(), "frontend/public/i18n", kind, `${code}.json`),
    path.join(process.cwd(), "dashboard/frontend/public/i18n", kind, `${code}.json`),
    path.resolve(MODULE_DIR, "../../public/i18n", kind, `${code}.json`),
  ];
  for (const candidate of candidates) {
    try {
      const raw = await readFile(/*turbopackIgnore: true*/ candidate, "utf8");
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") return parsed;
    } catch {}
  }
  return null;
}

export async function loadServerCoreMessages(lang) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  if (code === DEFAULT_LANGUAGE) return frCoreMessages;
  if (coreCache.has(code)) return coreCache.get(code);
  const loaded = await readPackJson("core", code);
  if (loaded) {
    coreCache.set(code, loaded);
    return loaded;
  }
  return frCoreMessages;
}

export async function loadServerExtraMessages(lang) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  if (code === DEFAULT_LANGUAGE) return frExtraMessages;
  if (extraCache.has(code)) return extraCache.get(code);
  const loaded = await readPackJson("extra", code);
  if (loaded) {
    extraCache.set(code, loaded);
    return loaded;
  }
  return frExtraMessages;
}

export async function loadServerMessages(lang) {
  const [core, extra] = await Promise.all([
    loadServerCoreMessages(lang),
    loadServerExtraMessages(lang),
  ]);
  return { ...core, ...extra };
}
