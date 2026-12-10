import test from "node:test";
import assert from "node:assert/strict";
import { readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { STATIC_PAGES, routeExists } from "../dashboard/frontend/src/services/route-data.js";

const app = fileURLToPath(
  new URL("../dashboard/frontend/app/", import.meta.url),
);
/** Every public URL the app directory serves as a page (route groups and internal `loc/[lang]` prefixes stripped). */
const pageRoutes = [
  ...new Set(
    readdirSync(app, { recursive: true })
      .map((file) => file.split(/[\\/]/))
      .filter((parts) => parts.at(-1) === "page.jsx")
      .map((parts) => {
        const clean = parts.slice(0, -1).filter((part) => !/^\(.*\)$/.test(part));
        // Strip internal locale segment `loc/[lang]`.
        const rel = clean[0] === "loc" && clean[1] === "[lang]" ? clean.slice(2) : clean;
        if (rel.some((part) => part.startsWith("[...")) || rel[0] === "not-found-page") return null;
        if (rel[0] === "home" || rel[0] === "home-dynamic" || rel[0] === "home-shell") return "/";
        // Entity ISR (`/e/[id]`), soft-nav shell (`/s`), and dynamic override (`/d`) map to their public directory route.
        const pub =
          rel.length >= 2 && (rel[1] === "e" || rel[1] === "d" || rel[1] === "s")
            ? [rel[0]]
            : rel;
        return "/" + pub.join("/");
      })
      .filter(Boolean),
  ),
];

test("every page of the app directory keeps its data providers", (t) => {
  assert.ok(pageRoutes.includes("/") && pageRoutes.includes("/clubs"));
  // /connexion and /compte are pages only with accounts on (account-switch.js); off, they are the 404 page.
  const saved = process.env.NEXT_PUBLIC_VEGA_ACCOUNTS;
  process.env.NEXT_PUBLIC_VEGA_ACCOUNTS = "1";
  t.after(() => {
    if (saved === undefined) delete process.env.NEXT_PUBLIC_VEGA_ACCOUNTS;
    else process.env.NEXT_PUBLIC_VEGA_ACCOUNTS = saved;
  });
  for (const route of pageRoutes.filter((route) => !STATIC_PAGES.has(route)))
    for (const suffix of route === "/" ? [""] : ["", "/"])
      assert.equal(
        routeExists(route + suffix),
        true,
        `${route}: add it to routeExists, or it renders without its data`,
      );
});

// The legal pages (/confidentialite, /conditions-utilisation, /conditions-generales-de-vente) and /wiki
// are static content pages: they render outside the data providers, so the server's HTML carries the
// whole page and nothing waits for the football API or depends on the account switch.
test("the static pages render without the data providers, with accounts on or off", (t) => {
  assert.deepEqual([...STATIC_PAGES].sort(), ["/conditions-generales-de-vente", "/conditions-utilisation", "/confidentialite", "/wiki"]);
  for (const route of STATIC_PAGES)
    assert.ok(pageRoutes.includes(route), `${route}: no page.jsx in the app directory`);
  const saved = process.env.NEXT_PUBLIC_VEGA_ACCOUNTS;
  t.after(() => {
    if (saved === undefined) delete process.env.NEXT_PUBLIC_VEGA_ACCOUNTS;
    else process.env.NEXT_PUBLIC_VEGA_ACCOUNTS = saved;
  });
  for (const accounts of ["1", "0"]) {
    process.env.NEXT_PUBLIC_VEGA_ACCOUNTS = accounts;
    for (const route of STATIC_PAGES)
      for (const suffix of ["", "/"])
        assert.equal(routeExists(route + suffix), false, `${route + suffix} (accounts ${accounts})`);
  }
});

test("an unmatched URL shows the 404 page without the data providers", () => {
  for (const path of [
    "/cette-page-nexiste-pas",
    "/cette-page-nexiste-pas/",
    "/clubs/inconnu",
    "/joueurs/matchs/inconnu",
    "/maquette",
    "/_not-found",
  ])
    assert.equal(routeExists(path), false, path);
});
