"use client";
/* A detail page's actions in the phone's top bar (GH #422, mock-up docs/maquettes/mobile-densite-avant-apres.png,
 * validated 6 Dec 2026, after the prototype docs/maquettes/mobile-app-a-b.html): the bookmark, compare and
 * report of a club, a nation, a player or a match sit as icons in the top bar's glass capsule, where search and
 * the account sit on a tab's root. The page keeps its own buttons for wider screens; phone CSS (app-shell.css)
 * shows one or the other.
 *
 * The top bar renders <TopBarSlot />; a page renders <TopBarActions>…</TopBarActions> anywhere in its tree, and
 * its children are drawn in the slot through a portal. The slot is kept in a tiny store, so a page mounted
 * before or after the bar finds it either way. */
import { createPortal } from "react-dom";
import { useCallback, useSyncExternalStore } from "react";

let slot = null;
const listeners = new Set();
const subscribe = (listener) => {
  listeners.add(listener);
  return () => listeners.delete(listener);
};
const read = () => slot;
const readOnServer = () => null;
const setSlot = (node) => {
  if (slot === node) return;
  slot = node;
  listeners.forEach((listener) => listener());
};

/** Where the page's actions are drawn: rendered once, by the top bar. */
export function TopBarSlot() {
  const ref = useCallback((node) => {
    setSlot(node);
    // Cleared on unmount, unless a newer bar's slot already replaced it.
    return () => {
      if (slot === node) setSlot(null);
    };
  }, []);
  return <span ref={ref} className="topbar-page-actions" />;
}

/** The page's actions, drawn in the top bar's slot (nothing until the slot exists). */
export default function TopBarActions({ children }) {
  const target = useSyncExternalStore(subscribe, read, readOnServer);
  return target ? createPortal(children, target) : null;
}
