// Shared domain label translators for metrics, presets, and position buckets (#111 / VI-62).
import { SEASON_METRICS } from "../services/season-player.js";

const POSITION_BUCKET_KEYS = Object.freeze({
  gardien: "metrics.position.goalkeeper",
  "gardien de but": "metrics.position.goalkeeper",
  goalkeeper: "metrics.position.goalkeeper",
  "défenseur": "metrics.position.defender",
  defenseur: "metrics.position.defender",
  defender: "metrics.position.defender",
  "défenseur central": "ranking.position.centre_back",
  "defenseur central": "ranking.position.centre_back",
  centre_back: "ranking.position.centre_back",
  "latéral": "ranking.position.full_back",
  lateral: "ranking.position.full_back",
  "latéral / piston": "ranking.position.full_back",
  "lateral / piston": "ranking.position.full_back",
  full_back: "ranking.position.full_back",
  milieu: "metrics.position.midfielder",
  midfielder: "metrics.position.midfielder",
  "milieu défensif": "ranking.position.defensive_midfielder",
  "milieu defensif": "ranking.position.defensive_midfielder",
  defensive_midfielder: "ranking.position.defensive_midfielder",
  "milieu central": "ranking.position.central_midfielder",
  central_midfielder: "ranking.position.central_midfielder",
  "milieu offensif": "metrics.position.attacking_midfielder",
  attacking_midfielder: "metrics.position.attacking_midfielder",
  ailier: "ranking.position.winger",
  "ailier / milieu offensif": "ranking.position.winger",
  winger: "ranking.position.winger",
  attaquant: "metrics.position.forward",
  forward: "metrics.position.forward",
  "avant-centre": "ranking.position.centre_forward",
  centre_forward: "ranking.position.centre_forward",
});

/** Translates a SEASON_METRICS / SCOUT_METRICS key via `metrics.<key>`. */
export function localizeMetricLabel(key, t, fallback) {
  if (!key) return fallback || "";
  const msgKey = `metrics.${key}`;
  const translated = t(msgKey);
  if (translated && translated !== msgKey) return translated;
  return fallback || SEASON_METRICS[key]?.label || key;
}

/** Translates a METRIC_PRESETS id (`overview`, `attack`, `creation`, `defence`, `keeper`). */
export function localizeMetricPreset(id, t, fallback) {
  if (!id) return fallback || "";
  const msgKey = `metrics.preset.${id}`;
  const translated = t(msgKey);
  return translated && translated !== msgKey ? translated : fallback || id;
}

/** Translates French or raw position bucket labels (`Attaquant`, `Milieu offensif`, `Défenseur`, etc.). */
export function localizePositionBucket(position, t) {
  if (!position || position === "—") return position || "";
  const key = POSITION_BUCKET_KEYS[String(position).trim().toLowerCase()];
  if (!key) return position;
  const translated = t(key);
  return translated && translated !== key ? translated : position;
}
