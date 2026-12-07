#!/usr/bin/env node
/**
 * Semi-annual TV broadcast rights audit generator.
 *
 * Reads `RIGHTS_CYCLES` & `RIGHTS_REVIEWED_AT` from `dashboard/frontend/src/services/broadcasters.js`
 * and produces a structured GitHub Issue title + Markdown checklist flagging expired contracts,
 * deals expiring/transitioning within the next 8 months, and key market spot-checks.
 *
 * Usage:
 *   node dashboard/scripts/broadcast-rights-audit.mjs
 *   node dashboard/scripts/broadcast-rights-audit.mjs --date 2026-12-26 --window winter --json
 */
import { pathToFileURL } from "node:url";
import { auditBroadcastRights } from "../frontend/src/services/broadcasters.js";

const KEY_MARKETS = [
  ["FRA", "France (Ligue 1, UCL/UEL/UECL, Premier League, LaLiga, Serie A, Bundesliga, Coupe de France)"],
  ["RUS", "Russie (UCL/UEL/UECL, Ligue 1, Bundesliga, LaLiga, Serie A, RPL)"],
  ["GBR", "Royaume-Uni (Premier League, UCL/UEL/UECL, FA Cup, EFL Cup, LaLiga, Serie A, Ligue 1)"],
  ["ESP", "Espagne (LaLiga, UCL/UEL/UECL, Premier League, Copa del Rey)"],
  ["GER", "Allemagne (Bundesliga Sky/DAZN créneaux, UCL/UEL/UECL, DFB-Pokal, Premier League)"],
  ["ITA", "Italie (Serie A, UCL/UEL/UECL, Coppa Italia, Premier League)"],
  ["USA", "États-Unis (Premier League, UCL/UEL/UECL, LaLiga, Bundesliga, Serie A, Ligue 1, MLS)"],
  ["MENA", "MENA (beIN Sports Europe/UEFA, SSC / Shahid Saudi Pro League)"],
];

export function detectReviewWindow(isoDate, explicit = "") {
  if (explicit === "winter" || explicit === "preseason" || explicit === "manual") {
    return explicit;
  }
  const month = Number(String(isoDate || "").slice(5, 7));
  if (month === 12 || month === 1) return "winter";
  if (month === 7 || month === 8) return "preseason";
  return "manual";
}

function windowDisplay(kind) {
  if (kind === "winter") return "Trêve hivernale (Noël)";
  if (kind === "preseason") return "Reprise de saison";
  return "Audit manuel";
}

function formatCycleLine(item) {
  const scope = item.country === "_global" ? "Global" : item.country;
  return `- [ ] **${item.competition}** (${scope}) — \`${item.holders}\` · échéance \`${item.validThrough}\` — ${item.notes}`;
}

export function buildBroadcastAuditReport({
  date = new Date().toISOString().slice(0, 10),
  windowKind = "",
  horizonDays = 240,
} = {}) {
  const audit = auditBroadcastRights(date, { horizonDays });
  const kind = detectReviewWindow(audit.referenceDate, windowKind);
  const year = audit.referenceDate.slice(0, 4);
  const label = windowDisplay(kind);
  const title = `Revue semestrielle des droits TV — ${label} ${year}`;

  const lines = [
    `## ${title}`,
    "",
    `Revue planifiée du registre des diffuseurs TV/streaming ([broadcasters.js](dashboard/frontend/src/services/broadcasters.js)) — exécutée le **${audit.referenceDate}**.`,
    "",
    "| Indicateur | Valeur |",
    "| --- | --- |",
    `| Saison configurée (\`RIGHTS_SEASON\`) | \`${audit.season}\` |`,
    `| Dernière révision (\`RIGHTS_REVIEWED_AT\`) | \`${audit.reviewedAt}\`${audit.daysSinceReview !== null ? ` (il y a ${audit.daysSinceReview} jours${audit.stale ? " — **> 6 mois**" : ""})` : ""} |`,
    `| Couverture | ${audit.stats.competitionsCount} compétitions · ${audit.stats.countriesCount} pays · ${audit.stats.channelsCount} diffuseurs |`,
    `| Contrats suivis | ${audit.expired.length} expiré(s) · ${audit.expiringSoon.length} expirant sous ${audit.horizonDays} j · ${audit.active.length} actifs |`,
    "",
  ];

  if (audit.expired.length > 0) {
    lines.push("### Action immédiate — Droits expirés ou basculés", "");
    for (const item of audit.expired) lines.push(formatCycleLine(item));
    lines.push("");
  }

  lines.push(`### Échéances dans les ${audit.horizonDays} prochains jours`, "");
  if (audit.expiringSoon.length > 0) {
    for (const item of audit.expiringSoon) lines.push(formatCycleLine(item));
  } else {
    lines.push("_Aucun contrat suivi n'arrive à échéance dans cette fenêtre._");
  }
  lines.push("");

  lines.push("### Spot-check des marchés clés", "");
  for (const [code, desc] of KEY_MARKETS) {
    lines.push(`- [ ] **${code}** — ${desc}`);
  }
  lines.push("");

  lines.push(
    "### Procédure de mise à jour",
    "",
    "1. Mettre à jour `COMPETITION_RIGHTS`, `RIGHTS_CYCLES`, `RIGHTS_SEASON` (si nouvelle saison) et `RIGHTS_REVIEWED_AT` dans `dashboard/frontend/src/services/broadcasters.js`.",
    "2. Adapter ou ajouter les cas correspondants dans `tests/match-broadcasters.test.mjs`.",
    "3. Vérifier localement :",
    "   ```bash",
    "   node --test tests/match-broadcasters.test.mjs tests/i18n-core.test.mjs",
    "   (cd dashboard && bun run build)",
    "   ```",
    "4. Fermer cette issue une fois la PR fusionnée et déployée sur Vercel.",
    "",
  );

  return {
    title,
    windowKind: kind,
    audit,
    body: lines.join("\n"),
  };
}

function parseArgs(argv) {
  const out = { date: undefined, windowKind: "", horizonDays: 240, mode: "markdown" };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--date" && argv[i + 1]) out.date = argv[++i];
    else if (arg === "--window" && argv[i + 1]) out.windowKind = argv[++i];
    else if (arg === "--horizon" && argv[i + 1]) out.horizonDays = Number(argv[++i]) || 240;
    else if (arg === "--json") out.mode = "json";
    else if (arg === "--title-only") out.mode = "title";
    else if (arg === "--body-only") out.mode = "body";
  }
  return out;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const opts = parseArgs(process.argv.slice(2));
  const report = buildBroadcastAuditReport(opts);
  if (opts.mode === "json") {
    process.stdout.write(JSON.stringify(report, null, 2) + "\n");
  } else if (opts.mode === "title") {
    process.stdout.write(report.title + "\n");
  } else {
    process.stdout.write(report.body + "\n");
  }
}
