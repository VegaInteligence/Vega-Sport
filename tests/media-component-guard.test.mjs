// Mechanical guard (MC-01): every club crest, competition logo, or player portrait
// must render through Media / ClubCrest / PlayerAvatar / AvatarGroup (src/components/UI.jsx)
// using only allowed MEDIA_SIZES and valid kind values ("player" | "club").
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { MEDIA_SIZES } from "../dashboard/frontend/src/services/format.js";

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SCAN_ROOTS = [
  path.join(REPO_ROOT, "dashboard/frontend/src"),
  path.join(REPO_ROOT, "dashboard/frontend/app"),
];

// Explicit allowlist for bare <img> elements outside Media/ClubCrest/PlayerAvatar:
// - primitives: low-level admission/decode wrappers rendered exclusively by Media
// - static-asset: local /branding/vega/ or /celebrations/ artwork (src path verified)
// - trophy-art: competition/honour trophy illustrations
// - report-and-og: generated 1080x1350 report slides & server-side Satori renderers
//   (client hooks in UI.jsx cannot run inside Satori)
const IMG_ALLOWLIST = new Map([
  ["dashboard/frontend/src/components/ApiImage.jsx", { reason: "primitive" }],
  ["dashboard/frontend/src/components/DirectMediaImage.jsx", { reason: "primitive" }],
  [
    "dashboard/frontend/src/components/StatarenaLogo.jsx",
    { reason: "static-asset", srcPattern: /\/branding\/vega\// },
  ],
  [
    "dashboard/frontend/src/components/AccountOnboardingDialog.jsx",
    { reason: "static-asset", srcPattern: /\/branding\/vega\// },
  ],
  [
    "dashboard/frontend/src/views/SignInPage.jsx",
    { reason: "static-asset", srcPattern: /\/branding\/vega\// },
  ],
  [
    "dashboard/frontend/src/components/MessiGoats.jsx",
    { reason: "static-asset", srcPattern: /\/celebrations\// },
  ],
  ["dashboard/frontend/src/components/KnockoutBracket.jsx", { reason: "trophy-art" }],
  ["dashboard/frontend/src/components/NationPages.jsx", { reason: "trophy-art" }],
  ["dashboard/frontend/src/components/PlayerHonours.jsx", { reason: "trophy-art" }],
  ["dashboard/frontend/src/views/ReportPage.jsx", { reason: "report-and-og" }],
  ["dashboard/frontend/src/server/og-cards.jsx", { reason: "report-and-og" }],
  ["dashboard/frontend/src/server/report-cards.jsx", { reason: "report-and-og" }],
]);

const ALLOWED_KINDS = new Set(["player", "club"]);
const ALLOWED_SIZES = new Set(MEDIA_SIZES);

function walkSourceFiles(dir, out = []) {
  if (!fs.existsSync(dir)) return out;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      walkSourceFiles(full, out);
    } else if (entry.isFile() && /\.(js|jsx)$/.test(entry.name)) {
      out.push(full);
    }
  }
  return out;
}

function stripComments(source) {
  return source
    .replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, " "))
    .replace(/(^|[^:\\"'`])\/\/[^\n]*/g, "$1");
}

function relPath(absPath) {
  return path.relative(REPO_ROOT, absPath).split(path.sep).join("/");
}

function lineOf(source, index) {
  return source.slice(0, index).split("\n").length;
}

const ALL_FILES = SCAN_ROOTS.flatMap((root) => walkSourceFiles(root)).sort();

test("MC-01a: no bare <img> tags outside explicit allowlist (crests/logos/portraits must use Media)", () => {
  assert.ok(ALL_FILES.length >= 50, `expected >= 50 frontend files, scanned ${ALL_FILES.length}`);
  const violations = [];
  for (const file of ALL_FILES) {
    const rel = relPath(file);
    const cleaned = stripComments(fs.readFileSync(file, "utf8"));
    const policy = IMG_ALLOWLIST.get(rel);
    for (const match of cleaned.matchAll(/<img\b[^>]*>/gs)) {
      const line = lineOf(cleaned, match.index);
      if (!policy) {
        violations.push(`${rel}:${line} uses bare <img> outside allowlist: ${match[0].replace(/\s+/g, " ").slice(0, 120)}`);
      } else if (policy.srcPattern && !policy.srcPattern.test(match[0])) {
        violations.push(
          `${rel}:${line} bare <img> in ${policy.reason} file does not match ${policy.srcPattern}: ${match[0].replace(/\s+/g, " ").slice(0, 120)}`,
        );
      }
    }
  }
  assert.deepEqual(violations, [], `Bare <img> violations:\n${violations.join("\n")}`);
});

test("MC-01b: every static numeric size and static kind on Media/ClubCrest/PlayerAvatar/AvatarGroup is valid", () => {
  const violations = [];
  let mediaUsages = 0;
  const tagPattern = /<(Media|ClubCrest|PlayerAvatar|AvatarGroup)\b([\s\S]*?)\/?>/g;
  for (const file of ALL_FILES) {
    const rel = relPath(file);
    const cleaned = stripComments(fs.readFileSync(file, "utf8"));
    for (const match of cleaned.matchAll(tagPattern)) {
      mediaUsages++;
      const [, component, attrs] = match;
      const line = lineOf(cleaned, match.index);

      // Static numeric size={N} or size="N"
      const numericSize = attrs.match(/\bsize\s*=\s*(?:\{\s*(\d+(?:\.\d+)?)\s*\}|["'](\d+(?:\.\d+)?)["'])/);
      if (numericSize) {
        const value = Number(numericSize[1] ?? numericSize[2]);
        if (!ALLOWED_SIZES.has(value)) {
          violations.push(
            `${rel}:${line} <${component} size={${value}}> is not in MEDIA_SIZES (${MEDIA_SIZES.join(", ")})`,
          );
        }
      }

      // Static string literal kind="..." or kind={"..."} or kind={'...'}
      const staticKind = attrs.match(/\bkind\s*=\s*(?:["']([^"']+)["']|\{\s*["']([^"']+)["']\s*\})/);
      if (staticKind) {
        const value = staticKind[1] ?? staticKind[2];
        if (!ALLOWED_KINDS.has(value)) {
          violations.push(
            `${rel}:${line} <${component} kind="${value}"> must be "player" or "club"`,
          );
        }
      }
    }
  }
  assert.ok(mediaUsages >= 20, `expected >= 20 Media primitive usages, found ${mediaUsages}`);
  assert.deepEqual(violations, [], `Media prop violations:\n${violations.join("\n")}`);
});

test("MC-01c: RankingDialog uses Media (no bare <img>) and PlayerRanking passes kind=\"player\"", () => {
  const dialogSrc = stripComments(
    fs.readFileSync(path.join(REPO_ROOT, "dashboard/frontend/src/components/RankingDialog.jsx"), "utf8"),
  );
  assert.doesNotMatch(dialogSrc, /<img\b/, "RankingDialog.jsx must not render a bare <img>");
  assert.match(dialogSrc, /<Media\b/, "RankingDialog.jsx must render crests/portraits through <Media>");

  const playerRankingSrc = stripComments(
    fs.readFileSync(path.join(REPO_ROOT, "dashboard/frontend/src/components/PlayerRanking.jsx"), "utf8"),
  );
  assert.match(
    playerRankingSrc,
    /<RankingDialog[\s\S]*?\bkind="player"/,
    'PlayerRanking.jsx must pass kind="player" to RankingDialog',
  );
});
