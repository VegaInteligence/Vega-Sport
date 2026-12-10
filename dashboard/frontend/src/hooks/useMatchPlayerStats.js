import useMatchSection from "./useMatchSection.js";

export default function useMatchPlayerStats(match, enabled = true) {
  const display = useMatchSection(match, "players/display", enabled);
  // Older deployments and archived match snapshots can still serve the base family.
  const base = useMatchSection(match, "players", enabled && Boolean(display.error));
  return display.error ? base : display;
}
