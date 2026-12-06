/**
 * The phone's tabs as an app's (GH #422): each tab keeps the page it was left on, and a page
 * opened from a tab stays in that tab.
 *
 * A page is a tab's root when it is one of the sections' list pages with no item open (no `id`):
 * the root lights its own tab. Any other page (a match, a club, a player, a competition, a
 * nation, the account…) belongs to the tab it was opened from; reached by the browser's back or
 * forward buttons, to the tab it was first shown in; opened from outside, to its own section.
 *
 * Kept for the browser tab's session (sessionStorage), per language.
 */
const STORE = "vega:tabs";
const OWNERS_KEPT = 60;
const tabListeners = new Set();

/** Subscribes to explicit tab selections (including same-URL tab switches where no navigation occurs). */
export function subscribeTab(listener) {
  tabListeners.add(listener);
  return () => tabListeners.delete(listener);
}

/** Each tab's root, by section key (navigation.js). */
export const TAB_ROOTS = {
  overview: "/",
  calendar: "/matchs/",
  competitions: "/competitions/",
  teams: "/clubs/",
  players: "/joueurs/",
};

/** The list pages: a tab's root, or one of its other pages shown as a segment. */
const ROOT_PATHS = new Set([
  "/",
  "/matchs",
  "/calendrier",
  "/competitions",
  "/archives",
  "/clubs",
  "/nations",
  "/joueurs",
  "/power-ranking",
  "/classement-joueurs",
]);

const bare = (value = "") => value.replace(/\/+$/, "") || "/";

/** Whether the page shown is a section's list page (its tab's root, or a segment of it). */
export function isRootPage(publicPath, search) {
  const path = bare(publicPath);
  const params = new URLSearchParams(search || "");
  const standingsClub =
    path === "/clubs" &&
    Boolean(
      params.get("clubLeague") &&
      params.get("clubSeason") &&
      params.get("clubTeam"),
    );
  return (
    ROOT_PATHS.has(path) &&
    !params.get("id") &&
    !params.get("m") &&
    !params.get("cdm") &&
    !standingsClub
  );
}

function read(lang) {
  try {
    const value = JSON.parse(window.sessionStorage.getItem(STORE) || "null");
    if (value && value.lang === lang && value.last && value.owners)
      return value;
  } catch {
    // Blocked storage: every tab opens its root.
  }
  return { lang, active: "", last: {}, owners: [] };
}

function write(state) {
  try {
    window.sessionStorage.setItem(STORE, JSON.stringify(state));
  } catch {
    // Private windows: the memory lasts as long as the page.
  }
}

/**
 * Records the page now shown and returns the tab it belongs to.
 * `url` is the address as the browser shows it (path and query), `section` the phone tab its path
 * belongs to (or ""), `root` whether it is a list page, `traversed` whether the browser's back or
 * forward buttons brought it, `external` whether a fresh document was opened directly from outside
 * the app (address bar, bookmark, external link — never inherits a stale `state.active`), and
 * `entryKey` uniquely identifies the current browser history slot so visiting the same detail URL
 * from two different tabs preserves each history entry's originating tab across Back/Forward.
 */
export function visit({
  lang,
  url,
  section,
  root,
  traversed,
  external = false,
  entryKey = "",
}) {
  const state = read(lang);
  const ownerKey = entryKey || url;
  const owned =
    (entryKey && state.owners.find((entry) => entry[0] === entryKey)?.[1]) ||
    (!entryKey
      ? state.owners.find((entry) => entry[0] === url)?.[1]
      : undefined) ||
    (traversed
      ? state.owners.find((entry) => entry[0] === url)?.[1]
      : undefined);
  let active;
  if (root && section) active = section;
  else if (traversed && owned) active = owned;
  else if (external) active = section || "overview";
  else if (state.active) active = state.active;
  else active = section || "overview";
  state.active = active;
  state.last[active] = url;
  state.owners = state.owners.filter((entry) => entry[0] !== ownerKey);
  state.owners.push([ownerKey, active]);
  state.owners = state.owners.slice(-OWNERS_KEPT);
  write(state);
  return active;
}

/** A tab chosen in the bar: the page it opens belongs to it, whatever that page is. */
export function chooseTab(lang, section, entryKey = "") {
  const state = read(lang);
  state.active = section;
  if (entryKey) {
    state.owners = state.owners.filter((entry) => entry[0] !== entryKey);
    state.owners.push([entryKey, section]);
    state.owners = state.owners.slice(-OWNERS_KEPT);
  }
  write(state);
  for (const listener of tabListeners) listener(lang, section);
}

/** The page a tab reopens: the one it was left on, if any. */
export function lastPage(lang, section) {
  return read(lang).last[section] || "";
}
