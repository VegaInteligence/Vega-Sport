"use client";
/* The teams' colours from the two crests (FAILURE_MODES § 64, § 66). Each crest is read once
 * per page load directly from CloudFront `/data/*` with CORS (`Access-Control-Allow-Origin: *`),
 * with cache-safe CORS retry and `/api/crest/…` same-origin fallback via `crest-loader.js`. */
import { useEffect, useState } from "react";
import { useResolvedMedia } from "../components/MediaContext.jsx";
import { matchColours } from "../services/crest-colours.js";
import { cachedCrestColours, crestTarget } from "../services/crest-loader.js";

/**
 * `--home` / `--away` for a block's style; {} until the crests are read, or without colour. `charts`: the shared
 * charts' colours too, on the block and on `body` (the match page); the home's « choc de la semaine » draws its own
 * charts and leaves them (FAILURE_MODES § 66).
 */
export default function useCrestColours(home, away, { charts = true } = {}) {
  // A provider address resolves to its copy; an address already on the copies' host is kept.
  const homeUrl = crestTarget(useResolvedMedia(home?.imageUrl) || home?.imageUrl)?.direct || "";
  const awayUrl = crestTarget(useResolvedMedia(away?.imageUrl) || away?.imageUrl)?.direct || "";
  const [vars, setVars] = useState({});
  useEffect(() => {
    let live = true;
    Promise.all([cachedCrestColours(homeUrl), cachedCrestColours(awayUrl)]).then(([h, a]) => {
      if (!live) return;
      const colours = matchColours(h, a);
      // The shared charts (Charts.jsx: shot tooltip, cumulative xG) follow the same colours.
      if (charts && Object.keys(colours).length) {
        colours["--chart-home"] = colours["--home"] || "var(--home)";
        colours["--chart-away"] = colours["--away"] || "var(--away)";
      }
      setVars(colours);
    });
    return () => {
      live = false;
    };
  }, [homeUrl, awayUrl, charts]);
  // A shot's tooltip is drawn in document.body, outside the page (HoverCard.jsx): the charts' two
  // colours go there too while the page is open (Codex, § 64).
  useEffect(() => {
    if (!charts) return undefined;
    const style = document.body.style;
    for (const name of ["--chart-home", "--chart-away"])
      if (vars[name]) style.setProperty(name, vars[name]);
    return () => {
      style.removeProperty("--chart-home");
      style.removeProperty("--chart-away");
    };
  }, [vars, charts]);
  return vars;
}
