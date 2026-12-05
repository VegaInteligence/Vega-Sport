// Mechanical guard (dot_claude MC-04): bans FakeBadge, /maquettes routes,
// public/demo/* imports, visible "Source :" labels, and upstream provider names
// in visible UI strings / i18n dictionaries (excluding legal licences page).
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const FRONTEND_SRC = path.join(REPO_ROOT, "dashboard/frontend/src");
const FRONTEND_APP = path.join(REPO_ROOT, "dashboard/frontend/app");

const requireDashboard = createRequire(path.join(REPO_ROOT, "dashboard/package.json"));
const babel = requireDashboard("next/dist/compiled/babel/core");

// Only the legal terms / licences page may name upstream data providers in visible UI copy.
const LEGAL_LICENCE_FILES = new Set([
  "dashboard/frontend/src/content/legal-terms.jsx",
]);

const PROVIDER_PATTERN =
  "\\b(pitchapi|pannadata|thesports|sportscore|openfootball|openligadb|transfermarkt|understat|fbref|opta|wikidata|sportsapi)\\b";
const PROVIDER_WORD_RE = new RegExp(PROVIDER_PATTERN, "i");
const PROVIDER_WORD_GLOBAL_RE = new RegExp(PROVIDER_PATTERN, "gi");

const UI_TEXT_ATTRS = new Set(["title", "aria-label", "placeholder", "alt"]);

function walkFiles(dir, extRe, out = []) {
  if (!fs.existsSync(dir)) return out;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      walkFiles(full, extRe, out);
    } else if (entry.isFile() && extRe.test(entry.name)) {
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

function walkAst(node, visit) {
  if (!node || typeof node !== "object") return;
  visit(node);
  for (const key of Object.keys(node)) {
    if (key === "loc" || key === "start" || key === "end" || key === "tokens" || key === "comments") continue;
    const child = node[key];
    if (Array.isArray(child)) {
      for (const item of child) walkAst(item, visit);
    } else if (child && typeof child === "object" && typeof child.type === "string") {
      walkAst(child, visit);
    }
  }
}

function checkVisibleText(violations, rel, line, kind, text) {
  const trimmed = text.trim();
  if (!trimmed) return;
  if (/\bSource\s*:/.test(trimmed)) {
    violations.push(`${rel}:${line} ${kind} contains 'Source :': ${trimmed.slice(0, 80)}`);
  }
  const prov = trimmed.match(PROVIDER_WORD_RE);
  if (prov) {
    violations.push(`${rel}:${line} ${kind} mentions provider '${prov[0]}': ${trimmed.slice(0, 80)}`);
  }
}

const CODE_FILES = [
  ...walkFiles(FRONTEND_SRC, /\.(js|jsx)$/),
  ...walkFiles(FRONTEND_APP, /\.(js|jsx)$/),
].sort();

const I18N_FILES = walkFiles(path.join(FRONTEND_SRC, "i18n"), /\.(js|jsx|json)$/).sort();

test("UI-HYGIENE-1: no FakeBadge, /maquettes routes, or public/demo/* references in frontend", () => {
  assert.ok(CODE_FILES.length >= 50, `expected >= 50 frontend files, found ${CODE_FILES.length}`);
  const violations = [];
  const patterns = [
    { name: "FakeBadge", re: /\bFakeBadge\b/g },
    { name: "/maquettes", re: /\/maquettes\b/gi },
    { name: "public/demo", re: /(?:public\/demo\/|["'`]\/demo\/[^"'`]*\.json["'`])/gi },
  ];
  for (const file of CODE_FILES) {
    const rel = relPath(file);
    const cleaned = stripComments(fs.readFileSync(file, "utf8"));
    for (const { name, re } of patterns) {
      for (const match of cleaned.matchAll(re)) {
        violations.push(`${rel}:${lineOf(cleaned, match.index)} contains banned ${name}: ${match[0]}`);
      }
    }
  }
  assert.deepEqual(violations, [], `UI prototype/demo leaks:\n${violations.join("\n")}`);
});

test("UI-HYGIENE-2: no visible 'Source :' labels or provider names in i18n dictionaries", () => {
  assert.ok(I18N_FILES.length >= 10, `expected >= 10 i18n files, found ${I18N_FILES.length}`);
  const violations = [];
  for (const file of I18N_FILES) {
    const rel = relPath(file);
    const raw = fs.readFileSync(file, "utf8");
    const cleaned = file.endsWith(".json") ? raw : stripComments(raw);
    for (const match of cleaned.matchAll(/\bSource\s*:/g)) {
      violations.push(`${rel}:${lineOf(cleaned, match.index)} contains visible 'Source :' label`);
    }
    for (const match of cleaned.matchAll(PROVIDER_WORD_GLOBAL_RE)) {
      violations.push(`${rel}:${lineOf(cleaned, match.index)} mentions upstream provider '${match[0]}'`);
    }
  }
  assert.deepEqual(violations, [], `i18n source-mention leaks:\n${violations.join("\n")}`);
});

test("UI-HYGIENE-3: no visible 'Source :' labels or provider names in JSX text/attributes outside legal licences", () => {
  const uiFiles = CODE_FILES.filter((file) => {
    const rel = relPath(file);
    if (LEGAL_LICENCE_FILES.has(rel)) return false;
    return (
      rel.startsWith("dashboard/frontend/src/components/") ||
      rel.startsWith("dashboard/frontend/src/views/") ||
      rel.startsWith("dashboard/frontend/src/content/") ||
      rel.startsWith("dashboard/frontend/app/")
    );
  });
  assert.ok(uiFiles.length >= 40, `expected >= 40 UI component/view/app files, found ${uiFiles.length}`);

  const violations = [];
  for (const file of uiFiles) {
    const rel = relPath(file);
    const raw = fs.readFileSync(file, "utf8");
    const ast = babel.parseSync(raw, {
      filename: file,
      parserOpts: { sourceType: "module", plugins: ["jsx"] },
      babelrc: false,
      configFile: false,
    });

    walkAst(ast, (node) => {
      if (node.type === "JSXText") {
        checkVisibleText(violations, rel, node.loc?.start.line ?? 0, "JSX text", node.value);
      } else if (node.type === "JSXAttribute") {
        const attrName =
          node.name?.type === "JSXIdentifier" ? node.name.name : null;
        if (!attrName || !UI_TEXT_ATTRS.has(attrName)) return;
        const val = node.value;
        if (val?.type === "StringLiteral") {
          checkVisibleText(violations, rel, val.loc?.start.line ?? 0, `JSX ${attrName}`, val.value);
        } else if (val?.type === "JSXExpressionContainer" && val.expression?.type === "StringLiteral") {
          checkVisibleText(
            violations,
            rel,
            val.expression.loc?.start.line ?? 0,
            `JSX ${attrName}`,
            val.expression.value,
          );
        } else if (val?.type === "JSXExpressionContainer" && val.expression?.type === "TemplateLiteral") {
          for (const q of val.expression.quasis) {
            checkVisibleText(
              violations,
              rel,
              q.loc?.start.line ?? 0,
              `JSX ${attrName}`,
              q.value.cooked ?? q.value.raw,
            );
          }
        }
      } else if (node.type === "JSXElement" || node.type === "JSXFragment") {
        // Direct string literal rendered as JSX child: <p>{"Source : PitchAPI"}</p>
        for (const child of node.children || []) {
          if (child.type === "JSXExpressionContainer" && child.expression?.type === "StringLiteral") {
            checkVisibleText(
              violations,
              rel,
              child.expression.loc?.start.line ?? 0,
              "JSX child string",
              child.expression.value,
            );
          }
        }
      }
    });
  }

  assert.deepEqual(violations, [], `Visible UI provider/source leaks:\n${violations.join("\n")}`);
});
