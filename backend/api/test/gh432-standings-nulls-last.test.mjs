// Failing-first tests for GH #432 / VI-223:
// GH432-1: reference.mjs & home.mjs must use `is_current DESC NULLS LAST` so Opta editions
// with `is_current IS NULL` never outrank live `is_current = TRUE` editions.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

test("GH432-1: reference.mjs and home.mjs order coalesce(is_current, false) DESC so NULL never beats TRUE or newer seasons", () => {
  const refSrc = fs.readFileSync(path.join(root, "src/routes/reference.mjs"), "utf8");
  const homeSrc = fs.readFileSync(path.join(root, "src/routes/home.mjs"), "utf8");

  assert.match(
    refSrc,
    /ORDER BY coalesce\(s\.is_current\s*,\s*false\) DESC\s*,\s*s\.season DESC/,
    "reference.mjs must treat NULL is_current as false so Opta editions cannot beat is_current=true and newer NULL editions beat older false editions",
  );
  assert.match(
    homeSrc,
    /coalesce\(e\.is_current\s*,\s*false\) DESC/,
    "home.mjs country standings query must treat NULL is_current as false",
  );
});
