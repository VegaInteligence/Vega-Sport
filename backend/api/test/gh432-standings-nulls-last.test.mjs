// Failing-first tests for GH #432 / VI-223:
// GH432-1: reference.mjs & home.mjs must use `is_current DESC NULLS LAST` so Opta editions
// with `is_current IS NULL` never outrank live `is_current = TRUE` editions.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

test("GH432-1: reference.mjs and home.mjs order is_current DESC NULLS LAST", () => {
  const refSrc = fs.readFileSync(path.join(root, "src/routes/reference.mjs"), "utf8");
  const homeSrc = fs.readFileSync(path.join(root, "src/routes/home.mjs"), "utf8");

  assert.match(
    refSrc,
    /ORDER BY s\.is_current DESC NULLS LAST\s*,\s*s\.season DESC/,
    "reference.mjs must put NULL is_current rows last so historical Opta editions cannot beat is_current=true",
  );
  assert.match(
    homeSrc,
    /e\.is_current DESC NULLS LAST/,
    "home.mjs country standings query must put NULL is_current rows last",
  );
});
