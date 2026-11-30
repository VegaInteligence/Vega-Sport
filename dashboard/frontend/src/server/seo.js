import { pages } from "../../../shared/pages.js";

export const SITE_URL = "https://vegasport.vercel.app";
const SHARE_IMAGE = "/branding/vega/share-1200x630.jpg";

const SECTIONS = {
  player: {
    path: "/joueurs",
    title: "Joueurs",
    titles: {
      fr: "Joueurs",
      en: "Players",
      es: "Jugadores",
      de: "Spieler",
      it: "Giocatori",
      nl: "Spelers",
      pt: "Jogadores",
      ru: "Игроки",
    },
    description: "Classements, notes Vega, profils et statistiques détaillées des joueurs de football.",
  },
  club: {
    path: "/clubs",
    title: "Clubs",
    titles: {
      fr: "Clubs",
      en: "Clubs",
      es: "Clubes",
      de: "Klubs",
      it: "Club",
      nl: "Clubs",
      pt: "Clubes",
      ru: "Клубы",
    },
    description: "Analyses, Power Ranking, style de jeu, effectifs et statistiques des clubs européens.",
  },
  match: {
    path: "/matchs",
    title: "Calendrier",
    titles: {
      fr: "Calendrier",
      en: "Calendar",
      es: "Calendario",
      de: "Kalender",
      it: "Calendario",
      nl: "Kalender",
      pt: "Calendário",
      ru: "Календарь",
    },
    description: "Calendrier, scores, expected goals (xG), probabilités et notes individuelles des matchs.",
  },
};

const LEGAL_PATHS = [
  "/confidentialite",
  "/conditions-utilisation",
  "/conditions-generales-de-vente",
];

const EXCLUDED_SITEMAP_PATHS = new Set(["/calendrier", "/rapport"]);

function ogUrl(kind, id, season) {
  const params = new URLSearchParams({ kind, id });
  if (season) params.set("season", season);
  return `/api/og?${params.toString()}`;
}

function playerDescription(seo) {
  const parts = [];
  if (seo.position) parts.push(seo.position);
  if (seo.club) parts.push(seo.club);
  if (seo.grade != null) parts.push(`Note Vega ${Math.round(seo.grade)}`);
  if (seo.matches != null) {
    const statParts = [`${seo.matches} matchs`];
    if (seo.goals != null) statParts.push(`${seo.goals} buts`);
    if (seo.assists != null) statParts.push(`${seo.assists} passes décisives`);
    const stat = statParts.join(", ");
    parts.push(seo.season ? `${stat} en ${seo.season}` : stat);
  }
  return parts.length ? `${parts.join(" · ")}.` : SECTIONS.player.description;
}

function clubDescription(seo) {
  const parts = [];
  if (seo.league) parts.push(seo.league);
  if (seo.played) parts.push(`${seo.wins}V ${seo.draws}N ${seo.losses}D (${seo.points} pts)`);
  if (seo.played) parts.push(`${seo.goalsFor} buts marqués, ${seo.goalsAgainst} encaissés`);
  if (seo.power != null) {
    parts.push(
      seo.powerRank != null ? `Power Ranking #${seo.powerRank} (${seo.power})` : `Power ${seo.power}`,
    );
  }
  return parts.length ? `${parts.join(" · ")}.` : SECTIONS.club.description;
}

function matchDescription(seo) {
  const parts = [];
  if (seo.league) parts.push(seo.round ? `${seo.league} · ${seo.round}` : seo.league);
  if (seo.homeScore != null && seo.awayScore != null) {
    parts.push(`Score ${seo.homeScore}–${seo.awayScore}`);
  } else if (seo.date) {
    parts.push(`Match du ${seo.date}`);
  }
  if (seo.homeXg != null && seo.awayXg != null) {
    parts.push(`xG ${seo.homeXg}–${seo.awayXg}`);
  }
  parts.push("Statistiques complètes, tirs et notes Vega");
  return `${parts.join(" · ")}.`;
}

export function entityMetadata(kind, id, entityReady, lang = "fr") {
  const section = SECTIONS[kind];
  const localizedTitle = section.titles?.[lang] || section.title;
  if (!id || !entityReady?.seo) {
    const canonical = id ? `${section.path}?id=${encodeURIComponent(id)}` : section.path;
    return {
      title: localizedTitle,
      description: section.description,
      alternates: { canonical },
      openGraph: {
        title: `${localizedTitle} — Vega Intelligence`,
        description: section.description,
        url: canonical,
        images: [{ url: SHARE_IMAGE, width: 1200, height: 630, alt: "Vega Intelligence" }],
      },
      twitter: {
        card: "summary_large_image",
        title: `${localizedTitle} — Vega Intelligence`,
        description: section.description,
        images: [SHARE_IMAGE],
      },
    };
  }

  const { seo, season } = entityReady;
  const canonical = `${section.path}?id=${encodeURIComponent(id)}`;
  const image = ogUrl(kind, id, season);
  let title;
  let description;

  if (kind === "player") {
    title = season ? `${seo.name} — Stats ${season}` : `${seo.name} — Joueur`;
    description = playerDescription(seo);
  } else if (kind === "club") {
    title = season ? `${seo.name} — Analyse & stats ${season}` : `${seo.name} — Club`;
    description = clubDescription(seo);
  } else {
    const score =
      seo.homeScore != null && seo.awayScore != null
        ? `${seo.homeName} ${seo.homeScore}–${seo.awayScore} ${seo.awayName}`
        : `${seo.homeName} – ${seo.awayName}`;
    title = seo.league ? `${score} — ${seo.league}` : score;
    description = matchDescription(seo);
  }

  const fullTitle = `${title} — Vega Intelligence`;
  return {
    title,
    description,
    alternates: { canonical },
    openGraph: {
      type: "website",
      locale: "fr_FR",
      siteName: "Vega Intelligence",
      title: fullTitle,
      description,
      url: canonical,
      images: [{ url: image, width: 1200, height: 630, alt: title }],
    },
    twitter: {
      card: "summary_large_image",
      title: fullTitle,
      description,
      images: [image],
    },
  };
}

export function entityJsonLd(kind, id, entityReady) {
  if (!id || !entityReady?.seo) return null;
  const { seo } = entityReady;
  const section = SECTIONS[kind];
  const url = `${SITE_URL}${section.path}?id=${encodeURIComponent(id)}`;

  if (kind === "player") {
    return {
      "@context": "https://schema.org",
      "@type": "Person",
      name: seo.name,
      url,
      ...(seo.position ? { jobTitle: seo.position } : {}),
      ...(seo.imageUrl ? { image: seo.imageUrl } : {}),
      ...(seo.club
        ? {
            memberOf: {
              "@type": "SportsTeam",
              name: seo.club,
              sport: "Football",
            },
          }
        : {}),
    };
  }

  if (kind === "club") {
    return {
      "@context": "https://schema.org",
      "@type": "SportsTeam",
      name: seo.name,
      sport: "Football",
      url,
      ...(seo.imageUrl ? { logo: seo.imageUrl } : {}),
      ...(seo.league
        ? {
            memberOf: {
              "@type": "SportsOrganization",
              name: seo.league,
            },
          }
        : {}),
    };
  }

  const name =
    seo.homeScore != null && seo.awayScore != null
      ? `${seo.homeName} ${seo.homeScore}–${seo.awayScore} ${seo.awayName}`
      : `${seo.homeName} – ${seo.awayName}`;
  const startDate = seo.time
    ? seo.time.includes("T")
      ? seo.time
      : seo.date
        ? `${seo.date}T${seo.time}`
        : seo.time
    : seo.date || null;
  return {
    "@context": "https://schema.org",
    "@type": "SportsEvent",
    name,
    sport: "Football",
    url,
    ...(startDate ? { startDate } : {}),
    homeTeam: { "@type": "SportsTeam", name: seo.homeName, sport: "Football" },
    awayTeam: { "@type": "SportsTeam", name: seo.awayName, sport: "Football" },
    ...(seo.stadium
      ? {
          location: {
            "@type": "StadiumOrArena",
            name: seo.stadium,
          },
        }
      : {}),
  };
}

export function websiteJsonLd() {
  return {
    "@context": "https://schema.org",
    "@type": "WebSite",
    name: "Vega Intelligence",
    url: SITE_URL,
    inLanguage: "fr-FR",
    potentialAction: {
      "@type": "SearchAction",
      target: `${SITE_URL}/joueurs?q={search_term_string}`,
      "query-input": "required name=search_term_string",
    },
  };
}

/** Escape `<` so JSON-LD embedded in `<script type="application/ld+json">` can never close its tag. */
export function safeJsonLd(value) {
  return JSON.stringify(value).replace(/</g, "\\u003c");
}

function normalizeRoutePath(raw) {
  const clean = String(raw || "/").replace(/\/$/, "") || "/";
  return clean;
}

export function buildSitemapEntries({
  baseUrl = SITE_URL,
  clubs = [],
  players = [],
  now = new Date(),
} = {}) {
  const origin = String(baseUrl).replace(/\/$/, "");
  const seen = new Set();
  const entries = [];
  const push = (pathname, priority, changeFrequency) => {
    const full = pathname === "/" ? `${origin}/` : `${origin}${pathname}`;
    if (seen.has(full)) return;
    seen.add(full);
    entries.push({ url: full, lastModified: now, changeFrequency, priority });
  };

  for (const page of pages) {
    const p = normalizeRoutePath(page.path);
    if (EXCLUDED_SITEMAP_PATHS.has(p)) continue;
    push(p, p === "/" ? 1.0 : 0.8, p === "/" ? "hourly" : "daily");
  }
  for (const legal of LEGAL_PATHS) {
    push(legal, 0.3, "monthly");
  }
  for (const club of clubs) {
    const id = club?.id || club?.teamId;
    if (typeof id === "string" && /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(id)) {
      push(`/clubs?id=${encodeURIComponent(id)}`, 0.7, "daily");
    }
  }
  for (const player of players) {
    const id = player?.id || player?.playerId;
    if (typeof id === "string" && /^p_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(id)) {
      push(`/joueurs?id=${encodeURIComponent(id)}`, 0.7, "daily");
    }
  }
  return entries;
}
