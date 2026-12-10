// Server-only detail dictionary loader (#111 / VI-62).
// Imported ONLY by server components (app/layout.jsx): 0 bytes added to client JS chunks.
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { DEFAULT_LANGUAGE, normalizeLanguage } from "./config.js";
import detailsFr from "./details-fr.js";

const cache = new Map([["fr", detailsFr]]);
const MODULE_DIR = path.dirname(fileURLToPath(import.meta.url));

async function readDetailJson(code) {
  const candidates = [
    path.join(process.cwd(), "public/i18n/details", `${code}.json`),
    path.join(process.cwd(), "frontend/public/i18n/details", `${code}.json`),
    path.join(process.cwd(), "dashboard/frontend/public/i18n/details", `${code}.json`),
    path.resolve(MODULE_DIR, "../../public/i18n/details", `${code}.json`),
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

export async function loadServerDetails(lang) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  if (code === DEFAULT_LANGUAGE) return detailsFr;
  if (cache.has(code)) return cache.get(code);
  const loaded = await readDetailJson(code);
  if (loaded) {
    cache.set(code, loaded);
    return loaded;
  }
  return detailsFr;
}
