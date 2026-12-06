import test from "node:test";
import assert from "node:assert/strict";
import { reactFixtures } from "./react-runtime.mjs";

const { renderSeasonSearch, renderSeasonProfile, preparePlayerHonoursBootstrap } =
  await reactFixtures();
const rows = [
  {
    id: "m_1:p_1",
    playerId: "p_1",
    matchId: "m_1",
    name: "Neymar",
    teamId: "brazil",
    team: "Brazil",
    league: "World Cup",
    date: "2026-07-05",
    positionId: 3,
    minutes: 23,
    goals: 1,
    assists: 0,
    xg: 0.81,
    xa: 0.01,
    grade: 51.2,
    gradeZ: 0.19,
  },
  {
    id: "m_2:p_1",
    playerId: "p_1",
    matchId: "m_2",
    name: "Neymar",
    teamId: "brazil",
    team: "Brazil",
    league: "World Cup",
    date: "2026-06-29",
    positionId: 3,
    minutes: 14,
    goals: 0,
    assists: 0,
    xg: 0.01,
    xa: 0.07,
    grade: 38.4,
    gradeZ: -0.83,
  },
];
const matches = [
  {
    id: "m_1",
    home: { id: "brazil", name: "Brazil", score: 1 },
    away: { id: "norway", name: "Norway", score: 2 },
  },
  {
    id: "m_2",
    home: { id: "portugal", name: "Portugal", score: 1 },
    away: { id: "brazil", name: "Brazil", score: 2 },
  },
];

test("search presents one navigable player for multiple match performances", () => {
  const html = renderSeasonSearch(rows, "neymar");
  assert.match(html, /Joueurs trouvés/);
  assert.equal((html.match(/>Neymar<\/strong>/g) || []).length, 1);
  assert.match(html, /\/joueurs\/?\?id=p_1/);
});

test("season overview shows the scout layout without a detailed statistics shortcut", () => {
  const html = renderSeasonProfile(rows, matches, "p_1");
  assert.match(html, /<h1 class="player-profile-name">Neymar<\/h1>/);
  // One bar above the analysis: season, period and comparison; the season title is gone.
  assert.doesNotMatch(html, /<h2>Saison 2026\/2027<\/h2>/);
  assert.match(html, /role="group" aria-label="Filtres du joueur"/);
  assert.match(html, /aria-expanded="false"[^>]*>[\s\S]{0,400}Période[\s\S]{0,200}Toute la saison/);
  assert.match(html, /Comparer à/);
  // A single competition: no competition pills.
  assert.doesNotMatch(html, /aria-label="Compétition"/);
  // The names are read without their « i » (Hint.jsx) and its no-wrap span.
  const bare = html.replace(/<span class="hint"[^>]*>i<\/span>/g, "").replace(/<span class="term-tail">([^<]*)<\/span>/g, "$1");
  assert.match(bare, /<span>Passes décisives<\/span><strong>0<\/strong>/);
  assert.match(bare, /<h3>Profil statistique<\/h3>/);
  // The role profile sits inside the statistical profile, as level bars only (no gauge).
  assert.doesNotMatch(bare, /<h3>Profil par rôle<\/h3>/);
  assert.match(bare, /<h4[^>]*>Profil par rôle<\/h4>/);
  // The skill scores sit in the same card, beside the radar, as on the club's card.
  assert.doesNotMatch(bare, /<h3>Scores par compétence<\/h3>/);
  assert.match(bare, /<h4[^>]*>Scores par compétence<\/h4>/);
  assert.match(bare, /<h3>Profil de jeu<\/h3>/);
  assert.match(bare, /<h3>Forme récente<\/h3>/);
  // « Contexte d’équipe » was removed from the profile (overview and « Stats avancées »).
  assert.doesNotMatch(bare, /<h3>Contexte d’équipe<\/h3>/);
  // 37 minutes cannot be ranked: the notice replaces percentiles.
  assert.match(html, /37 minutes jouées : les centiles demandent au moins 450/);
  assert.match(html, /aria-label="Note des derniers matchs"/);
  assert.doesNotMatch(html, /Voir les statistiques détaillées/);
  assert.doesNotMatch(html, /Statistiques à afficher|Temps de jeu et note/);
  assert.doesNotMatch(html, /Matchs joués|Dernières performances|>Norway<|>Portugal</);
  assert.doesNotMatch(html, /NaN|Infinity/);
});

test("Messi keeps his portrait and published trophies when filters leave no matches", async () => {
  const id = "p_1mZO3B";
  const bootstrap = await preparePlayerHonoursBootstrap(id, "Lionel Messi", {
    available: true,
    honours: [
      {
        category: "team",
        name: "FIFA World Cup",
        team: "Argentina",
        seasons: ["2022"],
      },
      { category: "individual", name: "Ballon d'Or", seasons: ["2023"] },
    ],
  });
  const html = renderSeasonProfile([], [], id, bootstrap);
  assert.match(html, /Lionel Messi/);
  const portrait = html.match(
    /<span class="player-avatar season-player-portrait(?: [^"]*)?"[^>]*>([\s\S]*?<img[^>]*>)/,
  )?.[1];
  assert.ok(
    portrait,
    "the known portrait remains available without match rows",
  );
  // OPT-1C: above-the-fold hero portrait is eagerly prioritized for LCP.
  assert.match(portrait, /<img[^>]+loading="eager"/);
  assert.match(portrait, /<img[^>]+fetchPriority="high"/i);
  // The portrait's copy is read from the distribution as it is, in the server's HTML
  // already: it takes none of the API's shared budget.
  assert.match(
    portrait,
    /\ssrc="https:\/\/dngp6kh9jx2bl\.cloudfront\.net\/data\/sources\/v2\/images\/[a-f0-9]{64}\.webp"/,
  );
  assert.doesNotMatch(portrait, /api\/assets|_next\/image/);
  assert.match(html, /aria-label="Palmarès de Lionel Messi"/);
  assert.match(html, /\/trophies\/world-cup\.webp/);
  assert.match(html, /\/trophies\/ballon-or\.webp/);
  assert.doesNotMatch(html, /Voir les statistiques détaillées/);
});

test("published trophies remain visible without a player name and an empty result stays empty", async () => {
  const id = "p_123456";
  const bootstrap = await preparePlayerHonoursBootstrap(id, "", {
    available: true,
    honours: [
      {
        category: "team",
        name: "FIFA World Cup",
        team: "Argentina",
        seasons: ["2022"],
      },
    ],
  });
  const html = renderSeasonProfile([], [], id, bootstrap);
  assert.equal((html.match(/class="player-trophy-shelf"/g) || []).length, 1);
  assert.match(html, /aria-label="Palmarès"/);
  assert.match(html, /Coupe du monde/);
  const emptyId = "p_654321";
  const emptyBootstrap = await preparePlayerHonoursBootstrap(emptyId, "", {
    available: false,
  });
  assert.doesNotMatch(
    renderSeasonProfile([], [], emptyId, emptyBootstrap),
    /class="player-trophy-shelf"/,
  );
});

test("unillustrated individual awards remain available without illustrated trophies", async () => {
  const id = "p_123457";
  const bootstrap = await preparePlayerHonoursBootstrap(id, "", {
    available: true,
    displayGroups: [
      {
        group: "Distinctions individuelles",
        items: [{ title: "Prix inconnu", count: 2, years: "2022, 2024" }],
      },
    ],
  });
  const html = renderSeasonProfile([], [], id, bootstrap);
  assert.match(
    html,
    /<details open=""><summary>Autres distinctions \(1\)<\/summary>/,
  );
  assert.match(html, /Prix inconnu × 2 · 2022, 2024/);
  assert.doesNotMatch(html, /class="player-trophy-grid"/);
});

test("Yamal's Liga and Euro are listed in the rail with their club and seasons", async () => {
  const id = "p_2e0FPo";
  const name = "Lamine Yamal";
  const bootstrap = await preparePlayerHonoursBootstrap(id, name, {
    available: true,
    sourceUrl: "https://en.wikipedia.org/wiki/Lamine_Yamal#Honours",
    honours: [
      {
        category: "team",
        name: "La Liga",
        team: "Barcelona",
        seasons: ["2022–23", "2024–25", "2025–26"],
      },
      {
        category: "team",
        name: "UEFA European Championship",
        team: "Spain",
        seasons: ["2024"],
      },
    ],
  });
  const html = renderSeasonProfile(
    [{ ...rows[0], playerId: id, name, teamId: "t_barca", team: "Barcelona" }],
    matches,
    id,
    bootstrap,
  );
  // The palmarès, one row per trophy: art, title, club and seasons, number of titles. § 87: no identity column any
  // more, it is the overview's last band, under the head card.
  const shelf = html.indexOf('aria-label="Palmarès de Lamine Yamal"');
  assert.ok(shelf > html.indexOf('aria-label="Identité du joueur"'));
  assert.ok(shelf > html.indexOf('class="player-honours-band"'));
  assert.ok(html.indexOf('class="player-honours-band"') > 0);
  assert.match(html, /src="\/trophies\/liga-current\.webp"/);
  assert.match(html, /<b>Liga<\/b><small>FC Barcelone · 2025–26, 2024–25, 2022–23<\/small><\/span><em>×3<\/em>/);
  assert.match(html, /src="\/trophies\/euro-modern\.webp"/);
  assert.match(html, /<b>Euro<\/b><small>Espagne · 2024<\/small><\/span><em><\/em>/);
  // The club chip under his name opens the club's page.
  assert.match(html, /<a[^>]+href="\/clubs\/?\?[^"]*id=t_barca[^"]*"[^>]*>[\s\S]{0,300}Barcelona<\/a>/);
  assert.doesNotMatch(html, /Faire défiler les trophées|Trophées suivants/);
  assert.doesNotMatch(
    html,
    /Source du palmarès|Palmarès sur Wikipédia|wikipedia\.org/,
  );
});

test("server profiles use only the honours supplied to their own render", async () => {
  const id = "p_123458";
  const published = await preparePlayerHonoursBootstrap(id, "", {
    available: true,
    honours: [
      {
        category: "team",
        name: "FIFA World Cup",
        team: "Argentina",
        seasons: ["2022"],
      },
    ],
  });
  const empty = await preparePlayerHonoursBootstrap(id, "", {
    available: false,
  });
  const first = renderSeasonProfile([], [], id, published);
  assert.match(first, /class="player-trophy-shelf"/);
  assert.match(first, /Coupe du monde/);
  assert.doesNotMatch(first, /Chargement du palmarès/);
  const second = renderSeasonProfile([], [], id, empty);
  assert.doesNotMatch(second, /player-trophy-shelf|Chargement du palmarès/);
  const unseeded = renderSeasonProfile([], [], id);
  assert.match(unseeded, /Chargement du palmarès/);
  assert.doesNotMatch(unseeded, /player-trophy-shelf|Coupe du monde/);
  assert.equal(renderSeasonProfile([], [], id, published), first);
});

test("overview tiles: true-proportion positions pitch beside a ranked share list, 2-column Vega score", async () => {
  const { readFileSync } = await import("node:fs");
  const multiPosRows = [
    { ...rows[0], id: "m_1:p_2", playerId: "p_2", name: "Kylian Mbappé", positionId: 3, minutes: 240 },
    { ...rows[1], id: "m_2:p_2", playerId: "p_2", name: "Kylian Mbappé", positionId: 84, minutes: 60 },
  ];
  const html = renderSeasonProfile(multiPosRows, matches, "p_2");
  assert.match(html, /class="player-tiles\b/);
  // The pitch is never squished: 105 × 68, the real proportions of a football pitch.
  assert.match(html, /viewBox="0 0 105 68" role="img" aria-label="Postes occupés, attaque vers la droite"/);
  assert.doesNotMatch(html, /viewBox="0 0 105 30"/);
  // Every position lies on the halfway row (y = 50 % of 68).
  const bubbles = [...html.matchAll(/<circle cx="([0-9.]+)" cy="([0-9.]+)" r="([0-9.]+)" fill="var\(--accent\)"/g)];
  assert.equal(bubbles.length, 2);
  assert.ok(bubbles.every(([, , cy]) => Number(cy) === 34));
  // Neighbouring bubbles never overlap.
  const [[, ax, , ar], [, bx, , br]] = bubbles;
  assert.ok(Math.abs(Number(ax) - Number(bx)) > Number(ar) + Number(br));
  // The breakdown beside it: ranked, with the full label on its code and the share.
  const att = html.indexOf('">ATT</b><span>');
  const mo = html.indexOf('">MO</b><span>');
  assert.ok(att > 0 && mo > att, "ATT (80 %) is listed before MO (20 %)");
  assert.match(html, /<i style="width:80%"><\/i>/);
  // Attack direction stays named (the arrow's title; the aria-label for assistive tech).
  assert.match(html, /<title>Sens du jeu →<\/title>/);
  assert.match(html, /<b title="Attaquant">ATT<\/b><span>80[\s\u00a0\u202f]*%/);
  assert.match(html, /<b title="Milieu offensif">MO<\/b><span>20[\s\u00a0\u202f]*%/);
  assert.doesNotMatch(html, /NaN|Infinity/);

  // Goalkeeper bubble (x = 6 %) is pulled in so it never crosses the touchline.
  const gkRows = [
    { ...rows[0], id: "m_1:p_gk", playerId: "p_gk", name: "Mike Maignan", positionId: 11, minutes: 90 },
  ];
  const gkHtml = renderSeasonProfile(gkRows, matches, "p_gk");
  const gkCircle = gkHtml.match(/<circle cx="([0-9.]+)" cy="34" r="([0-9.]+)" fill="var\(--accent\)"/);
  assert.ok(gkCircle, "goalkeeper position bubble renders on the pitch's halfway row");
  const cx = Number(gkCircle[1]);
  const r = Number(gkCircle[2]);
  assert.ok(cx - r >= 1, `goalkeeper bubble left edge (${cx - r}) must stay inside the pitch`);

  // CSS isolates overview tiles (.scoutTiles/.scoutTile) from advanced stats (.tiles/.tile)
  // and gives Score Vega a balanced 2-column grid (.indexRowPair).
  const css = readFileSync(new URL("../dashboard/frontend/src/components/PlayerScout.module.css", import.meta.url), "utf8");
  const rail = readFileSync(new URL("../dashboard/frontend/src/components/PlayerScoutRail.jsx", import.meta.url), "utf8");
  assert.match(css, /\.scoutTiles\s*\{[^}]*repeat\(4,\s*minmax\(0,\s*1fr\)\)/s);
  assert.match(css, /\.indexRowPair\s*\{[^}]*repeat\(2,\s*minmax\(0,\s*1fr\)\)/s);
  assert.match(rail, /s\.scoutTiles/);
  assert.match(rail, /s\.indexRowPair/);
});

test("palmarès renders adaptive ruled trophy grid with editorial heading and header toggle", async () => {
  const twoTrophies = await preparePlayerHonoursBootstrap("p_200001", "Test Two", {
    available: true,
    honours: [
      { category: "team", name: "La Liga", team: "Barcelona", seasons: ["2024–25", "2025–26"] },
      { category: "team", name: "UEFA European Championship", team: "Spain", seasons: ["2024"] },
    ],
  });
  const htmlTwo = renderSeasonProfile([], [], "p_200001", twoTrophies);
  assert.match(htmlTwo, /<h2[^>]*>Palmarès<\/h2>/);
  assert.match(htmlTwo, /3 titres/);
  assert.match(htmlTwo, /data-cols="2"/);

  const sevenTrophies = await preparePlayerHonoursBootstrap("p_200002", "Test Seven", {
    available: true,
    honours: [
      { category: "team", name: "FIFA World Cup", team: "Argentina", seasons: ["2022"] },
      { category: "individual", name: "Ballon d'Or", seasons: ["2023", "2021"] },
      { category: "team", name: "UEFA Champions League", team: "Barcelona", seasons: ["2014–15"] },
      { category: "team", name: "La Liga", team: "Barcelona", seasons: ["2018–19"] },
      { category: "team", name: "Copa del Rey", team: "Barcelona", seasons: ["2020–21"] },
      { category: "team", name: "UEFA Super Cup", team: "Barcelona", seasons: ["2015"] },
      { category: "team", name: "FIFA Club World Cup", team: "Barcelona", seasons: ["2015"] },
    ],
  });
  const htmlSeven = renderSeasonProfile([], [], "p_200002", sevenTrophies);
  assert.match(htmlSeven, /data-cols="3"/);
  assert.match(htmlSeven, /Tout le palmarès \(7\)/);
  assert.ok(
    htmlSeven.indexOf("Tout le palmarès (7)") < htmlSeven.indexOf('data-cols="3"'),
    "expand/collapse control sits in the palmarès header above the ruled grid",
  );
});
