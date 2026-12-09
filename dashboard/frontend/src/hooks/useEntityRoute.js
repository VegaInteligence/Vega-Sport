"use client";
/* A player's, a club's or a match's own page says so itself (src/server/entity-route.jsx, `entity`: the route has
 * an id). The path cannot: Vercel renders a static page with its internal path (`/loc/<lang>/joueurs/e/<id>`),
 * `next start` and the browser with the public one (`/joueurs`), so `usePathname()` gives the server and the
 * browser's first render two answers and React raises #418 (tests/e2e/entity-hydration.e2e.mjs). */
import { createContext, useContext } from "react";

export const EntityRouteContext = createContext(false);
export const useEntityRoute = () => useContext(EntityRouteContext);
