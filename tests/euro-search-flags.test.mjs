import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { nationalFlagCode } from "../dashboard/frontend/src/services/national-flags.js";
import {
  buildSearchIndex,
  globalCompetitionCatalog,
  searchIndex,
  searchedEdition,
} from "../dashboard/frontend/src/services/global-search.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

test("the navbar catalogue finds Euro and its editions independently of the active season", () => {
  const catalog = globalCompetitionCatalog([
    { id: "l_abc123", name: "Europa League", country: "UEFA" },
  ]);
  const index = buildSearchIndex({ appearances: [], matches: [] }, catalog);
  const euro = searchIndex(index, "Euro").competitions[0];
  assert.equal(euro.id, "open-cup:euro");
  assert.equal(searchIndex(index, "Euro 2024").competitions[0].id, euro.id);
  assert.equal(searchIndex(index, "Euro2024").competitions[0].id, euro.id);
  assert.equal(searchedEdition(euro, "Euro 2024"), "2024");
  assert.equal(searchedEdition(euro, "Euro2024"), "2024");
  assert.equal(searchedEdition(euro, "Euro 2020"), "2020");
  assert.equal(
    searchIndex(index, "Championnat d'Europe").competitions[0].id,
    euro.id,
  );
  assert.equal(
    searchIndex(index, "European Championship").competitions[0].id,
    euro.id,
  );
  assert.equal(catalog.filter((item) => item.id === euro.id).length, 1);
});

test("all 24 Euro 2024 countries resolve to locally available flags", async () => {
  const countries = [
    "Albania",
    "Austria",
    "Belgium",
    "Croatia",
    "Czech Republic",
    "Denmark",
    "England",
    "France",
    "Georgia",
    "Germany",
    "Hungary",
    "Italy",
    "Netherlands",
    "Poland",
    "Portugal",
    "Romania",
    "Scotland",
    "Serbia",
    "Slovakia",
    "Slovenia",
    "Spain",
    "Switzerland",
    "Turkey",
    "Ukraine",
  ];
  for (const name of countries) {
    const code = nationalFlagCode(name, "2024");
    assert.ok(code, name);
    await fs.access(
      path.join(
        root,
        "dashboard/node_modules/flag-icons/flags/4x3",
        code + ".svg",
      ),
    );
  }
  assert.equal(nationalFlagCode("Espagne", "2024"), "es");
  assert.equal(nationalFlagCode("Géorgie", "2024"), "ge");
  assert.equal(nationalFlagCode("Yugoslavia", "1998"), "yu-1992");
  assert.equal(nationalFlagCode("Serbia and Montenegro", "2006"), "yu-1992");
  // The old editions have their flags too (18 Nov 2026): the star of 1946–1991 here.
  assert.equal(nationalFlagCode("Yugoslavia", "1990"), "yu-1946");
  assert.equal(nationalFlagCode("Yugoslavia", "2018"), null);
  assert.equal(nationalFlagCode("Winner Match 45", "2028"), null);
  assert.equal(nationalFlagCode("Unknown", "2028"), null);
  assert.equal(nationalFlagCode("Spain", "1950"), "es");
});
