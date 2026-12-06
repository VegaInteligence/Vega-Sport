// MAQUETTE v2 — onglet Matchs par jour (GH #436 / VI-224) : réorganise le DOM de /matchs/ pour l'avant/après.
// Injecté par Playwright avec mobile-matchs-maquette.css ; aucune donnée inventée, sauf l'état replié choisi.
(({ variant = "a", collapse = [] } = {}) => {
  const main = document.querySelector("#main");
  main.classList.add("mk", `mk-${variant}`);
  const svg = (d) => `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${d}"/></svg>`;
  const h1 = main.querySelector("h1.page-title");
  if (h1) h1.textContent = "Matchs";
  const nav = main.querySelector(".calendar-nav");
  const saved = main.querySelector(".calendar-saved");
  const live = main.querySelectorAll('.calendar-row[data-state="live"]').length;
  const chips = document.createElement("div");
  chips.className = "mk-chips";
  chips.innerHTML = `<button class="mk-chip" aria-pressed="true">Tous</button><button class="mk-chip" aria-pressed="false"${live ? "" : " disabled"}><i class="mk-dot"></i>En direct${live ? ` (${live})` : ""}</button>`;
  if (saved) {
    const a = document.createElement("a");
    a.className = "mk-chip mk-saved";
    a.href = saved.getAttribute("href");
    a.textContent = "Mes matchs";
    chips.append(a);
  }
  nav?.append(chips);
  main.querySelectorAll(".calendar-group").forEach((group, index) => {
    const head = group.querySelector(".calendar-group-head");
    const count = document.createElement("span");
    count.className = "mk-count";
    count.textContent = group.querySelectorAll(".calendar-row").length;
    head.querySelector(".calendar-group-name").after(count);
    const fold = document.createElement("span");
    fold.className = "mk-fold";
    fold.innerHTML = svg("m6 9 6 6 6-6");
    const open = document.createElement("span");
    open.className = "mk-open";
    open.innerHTML = svg("m9 18 6-6-6-6");
    head.append(fold, open);
    if (collapse.includes(index)) group.classList.add("mk-collapsed");
  });
  if (variant !== "b") return;
  main.querySelectorAll(".calendar-row").forEach((row) => {
    const state = row.dataset.state;
    const mid = row.querySelector(".calendar-mid");
    const forecast = row.querySelector(".list-forecast");
    const note = row.querySelector(".calendar-note");
    const sides = [...row.querySelectorAll(".calendar-team")];
    const clock = document.createElement("span");
    clock.className = "mk-clock";
    const right = document.createElement("span");
    right.className = "mk-right";
    if (state === "over" || state === "live") {
      const score = (mid.querySelector(".calendar-live-score") || mid).textContent.split("–").map((s) => s.trim());
      clock.textContent = state === "live" ? mid.querySelector(".calendar-live-clock")?.textContent || "Direct" : "Terminé";
      clock.classList.add(state === "live" ? "is-live" : "is-over");
      right.innerHTML = score.map((s, i) => `<span class="${sides[i]?.classList.contains("is-lost") ? "is-lost" : ""}">${s}</span>`).join("");
    } else {
      clock.textContent = mid.textContent.trim();
    }
    const teams = document.createElement("span");
    teams.className = "mk-teams";
    for (const side of sides) {
      const line = document.createElement("span");
      line.className = `mk-team${side.classList.contains("is-win") ? " is-win" : ""}${side.classList.contains("is-lost") ? " is-lost" : ""}`;
      const crest = side.querySelector(".crest");
      if (crest) line.append(crest);
      line.append(side.querySelector(".calendar-team-name"));
      teams.append(line);
    }
    row.replaceChildren(...[clock, teams, right, forecast, note].filter(Boolean));
    row.classList.add("mk-row");
  });
})
