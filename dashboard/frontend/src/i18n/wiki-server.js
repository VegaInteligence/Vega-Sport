// Server-only 8-language Wiki chrome, metadata, categories, and entry builder (/wiki).
// Imported ONLY by server components (`src/views/WikiPage.jsx`, `app/(locale)/loc/[lang]/wiki/page.jsx`):
// 0 bytes added to client JS chunks on other routes.
import { DEFAULT_LANGUAGE, normalizeLanguage } from "./config.js";
import {
  WIKI_CATEGORY_ORDER,
  WIKI_ENTRIES,
  WIKI_QUICK_QUERIES,
} from "../content/wiki-entries.js";

const WIKI_COPY = Object.freeze({
  fr: {
    metaTitle: "Wiki · Notations & lexique",
    metaDescription:
      "Toutes les notations, notes Vega, métriques attendues (xG, xGOT, xA, xPts), indicateurs tactiques (PPDA, Field tilt) et abréviations expliqués sur Vega Sport.",
    title: "Wiki",
    intro:
      "Toutes les notations, indices et termes de Vega Sport\u00a0: Score Vega, Note /10, xG, xA, xPts, PPDA, Elo et abréviations.",
    statsMeta: "{entries} notions · {categories} catégories",
    searchLabel: "Rechercher une notation ou un terme",
    searchPlaceholder: "Rechercher un terme ou une notation (Score Vega, xG, PPDA, Elo…)",
    clearSearch: "Effacer la recherche",
    allCategories: "Toutes",
    categoriesAria: "Catégories du wiki",
    tocTitle: "Catégories",
    quickLabel: "Accès rapide",
    resultsCountOne: "{count} notion",
    resultsCountOther: "{count} notions",
    resultsFiltered: "{shown} sur {total} notions",
    searchResultsTitle: "Résultats pour « {query} »",
    howToReadLabel: "Comment le lire",
    whereLabel: "Où le voir",
    relatedLabel: "Voir aussi",
    copyLink: "Copier le lien vers {title}",
    copied: "Lien copié",
    emptyTitle: "Aucune notion pour « {query} »",
    emptyHint:
      "Essayez une notation courte (xG, xA, xPts, PPDA, Elo), un classement (Score Vega, Ballon d’Or) ou réinitialisez les filtres.",
    resetFilters: "Tout afficher",
    shortcutHint: "Appuyez sur / pour rechercher",
    referenceNotice: "",
    categories: {
      vega: {
        title: "Notes & classements Vega",
        short: "Notes Vega",
        lead: "Les indices propres à Vega Sport : niveau des joueurs, note de match sur 10, course au Ballon d’Or, Elo et centiles.",
      },
      expected: {
        title: "Métriques attendues",
        short: "xG, xA, xPts",
        lead: "La famille des modèles attendus : qualité des occasions, placement des frappes, création et points attendus.",
      },
      attack: {
        title: "Attaque & finition",
        short: "Attaque",
        lead: "Volume et qualité des tirs, grosses occasions, présence dans la surface et actions menant au tir.",
      },
      passing: {
        title: "Création & jeu de passes",
        short: "Passes & création",
        lead: "Construction, passes clés, progression balle au pied, percussion, sécurité de balle et réseaux de passes.",
      },
      defense: {
        title: "Défense, duels & pressing",
        short: "Défense & pressing",
        lead: "Intensité du pressing (PPDA), domination territoriale (Field tilt), duels, récupérations et valeur des actions.",
      },
      keeper_physical: {
        title: "Gardien & suivi physique",
        short: "Gardien & physique",
        lead: "Buts évités, arrêts, clean sheets, distances de suivi optique, vitesse de pointe et charge de matchs.",
      },
      conventions: {
        title: "Pronostics, conventions & abréviations",
        short: "Repères & sigles",
        lead: "Règles de calcul (/90, absent ≠ zéro), probabilités en direct, cotes justes et abréviations des tableaux.",
      },
    },
  },
  en: {
    metaTitle: "Wiki · Ratings & Glossary",
    metaDescription:
      "Every rating, Vega Score, expected metric (xG, xGOT, xA, xPts), tactical indicator (PPDA, Field tilt) and abbreviation explained on Vega Sport.",
    title: "Wiki",
    intro:
      "Every rating, metric and term used across Vega Sport: Vega Score, Rating /10, xG, xA, xPts, PPDA, Elo and table abbreviations.",
    statsMeta: "{entries} terms · {categories} categories",
    searchLabel: "Search a rating or term",
    searchPlaceholder: "Search a term or notation (Vega Score, xG, PPDA, Elo…)",
    clearSearch: "Clear search",
    allCategories: "All",
    categoriesAria: "Wiki categories",
    tocTitle: "Categories",
    quickLabel: "Quick jump",
    resultsCountOne: "{count} term",
    resultsCountOther: "{count} terms",
    resultsFiltered: "{shown} of {total} terms",
    searchResultsTitle: "Results for “{query}”",
    howToReadLabel: "How to read it",
    whereLabel: "Where it appears",
    relatedLabel: "See also",
    copyLink: "Copy link to {title}",
    copied: "Link copied",
    emptyTitle: "No term matches “{query}”",
    emptyHint:
      "Try a short notation (xG, xA, xPts, PPDA, Elo), a Vega ranking (Vega Score, Ballon d’Or) or reset your filters.",
    resetFilters: "Show all terms",
    shortcutHint: "Press / to search",
    referenceNotice: "",
    categories: {
      vega: {
        title: "Vega Ratings & Rankings",
        short: "Vega Ratings",
        lead: "Vega Sport’s proprietary models: player Vega Score, match rating /10, Ballon d’Or race, Elo and percentiles.",
      },
      expected: {
        title: "Expected Metrics",
        short: "xG, xA, xPts",
        lead: "Expected-value models: shot quality, post-shot placement, chance creation and expected points.",
      },
      attack: {
        title: "Attack & Finishing",
        short: "Attack",
        lead: "Shot volume and quality, big chances, box presence and shot-creating actions.",
      },
      passing: {
        title: "Creation & Passing",
        short: "Passing & Creation",
        lead: "Build-up play, key passes, ball progression, dribbling, ball retention and pass networks.",
      },
      defense: {
        title: "Defence, Duels & Pressing",
        short: "Defence & Pressing",
        lead: "Pressing intensity (PPDA), territorial control (Field tilt), duels, regains and action value.",
      },
      keeper_physical: {
        title: "Goalkeeping & Physical Tracking",
        short: "Keeper & Physical",
        lead: "Goals prevented, saves, clean sheets, optical running distances, top speed and match workload.",
      },
      conventions: {
        title: "Forecasts, Conventions & Abbreviations",
        short: "Guide & Codes",
        lead: "Core calculation rules (/90, missing ≠ zero), live probabilities, fair odds and table abbreviations.",
      },
    },
  },
  es: {
    metaTitle: "Wiki · Notaciones y glosario",
    metaDescription:
      "Todas las notaciones, Puntuación Vega, métricas esperadas (xG, xGOT, xA, xPts), indicadores tácticos (PPDA, Field tilt) y abreviaturas de Vega Sport.",
    title: "Wiki",
    intro:
      "Todas las notaciones, índices y términos de Vega Sport: Puntuación Vega, Nota /10, xG, xA, xPts, PPDA, Elo y abreviaturas.",
    statsMeta: "{entries} términos · {categories} categorías",
    searchLabel: "Buscar una notación o término",
    searchPlaceholder: "Buscar término o notación (Vega Score, xG, PPDA, Elo…)",
    clearSearch: "Borrar búsqueda",
    allCategories: "Todas",
    categoriesAria: "Categorías del wiki",
    tocTitle: "Categorías",
    quickLabel: "Acceso rápido",
    resultsCountOne: "{count} término",
    resultsCountOther: "{count} términos",
    resultsFiltered: "{shown} de {total} términos",
    searchResultsTitle: "Resultados para «{query}»",
    howToReadLabel: "Cómo interpretarlo",
    whereLabel: "Dónde aparece",
    relatedLabel: "Ver también",
    copyLink: "Copiar enlace a {title}",
    copied: "Enlace copiado",
    emptyTitle: "Ningún término coincide con «{query}»",
    emptyHint:
      "Prueba con una abreviatura (xG, xA, xPts, PPDA, Elo) o restablece los filtros.",
    resetFilters: "Mostrar todo",
    shortcutHint: "Pulsa / para buscar",
    referenceNotice:
      "La navegación y las categorías están en español. Las fichas detalladas del glosario se muestran en inglés internacional (con búsqueda en francés e inglés).",
    categories: {
      vega: {
        title: "Notas y rankings Vega",
        short: "Notas Vega",
        lead: "Índices propios de Vega Sport: nivel del jugador, nota de partido /10, Balón de Oro, Elo y percentiles.",
      },
      expected: {
        title: "Métricas esperadas",
        short: "xG, xA, xPts",
        lead: "Modelos de valor esperado: calidad de ocasiones, remates a puerta, creación y puntos esperados.",
      },
      attack: {
        title: "Ataque y definición",
        short: "Ataque",
        lead: "Volumen y calidad de tiros, grandes ocasiones, presencia en el área y acciones previas al disparo.",
      },
      passing: {
        title: "Creación y pases",
        short: "Pases y creación",
        lead: "Construcción, pases clave, progresión, regates, seguridad con balón y redes de pase.",
      },
      defense: {
        title: "Defensa, duelos y presión",
        short: "Defensa y presión",
        lead: "Intensidad de presión (PPDA), dominio territorial (Field tilt), duelos y valor de las acciones.",
      },
      keeper_physical: {
        title: "Portería y seguimiento físico",
        short: "Portero y físico",
        lead: "Goles evitados, paradas, porterías a cero, distancias ópticas, velocidad punta y carga de partidos.",
      },
      conventions: {
        title: "Pronósticos, reglas y abreviaturas",
        short: "Reglas y siglas",
        lead: "Reglas de cálculo (/90, dato ausente ≠ cero), probabilidades en directo, cuotas justas y abreviaturas.",
      },
    },
  },
  de: {
    metaTitle: "Wiki · Kennzahlen & Glossar",
    metaDescription:
      "Alle Kennzahlen, Vega-Wert, Expected-Metriken (xG, xGOT, xA, xPts), Taktikwerte (PPDA, Field tilt) und Abkürzungen auf Vega Sport.",
    title: "Wiki",
    intro:
      "Alle Kennzahlen, Indizes und Begriffe auf Vega Sport: Vega-Wert, Note /10, xG, xA, xPts, PPDA, Elo und Tabellenabkürzungen.",
    statsMeta: "{entries} Begriffe · {categories} Kategorien",
    searchLabel: "Kennzahl oder Begriff suchen",
    searchPlaceholder: "Begriff oder Kürzel suchen (Vega Score, xG, PPDA, Elo…)",
    clearSearch: "Suche leeren",
    allCategories: "Alle",
    categoriesAria: "Wiki-Kategorien",
    tocTitle: "Kategorien",
    quickLabel: "Schnellzugriff",
    resultsCountOne: "{count} Begriff",
    resultsCountOther: "{count} Begriffe",
    resultsFiltered: "{shown} von {total} Begriffen",
    searchResultsTitle: "Ergebnisse für „{query}“",
    howToReadLabel: "So liest man es",
    whereLabel: "Wo es erscheint",
    relatedLabel: "Siehe auch",
    copyLink: "Link zu {title} kopieren",
    copied: "Link kopiert",
    emptyTitle: "Kein Eintrag für „{query}“",
    emptyHint:
      "Probiere ein Kürzel (xG, xA, xPts, PPDA, Elo) oder setze die Filter zurück.",
    resetFilters: "Alle anzeigen",
    shortcutHint: "/ drücken zum Suchen",
    referenceNotice:
      "Navigation und Kategorien sind auf Deutsch. Die ausführlichen Glossareinträge erscheinen auf Englisch (Suche auf Französisch und Englisch möglich).",
    categories: {
      vega: {
        title: "Vega-Noten & Rankings",
        short: "Vega-Noten",
        lead: "Eigene Vega-Modelle: Spieler-Vega-Wert, Spielnote /10, Ballon-d’Or-Rennen, Elo und Perzentile.",
      },
      expected: {
        title: "Expected-Metriken",
        short: "xG, xA, xPts",
        lead: "Erwartungswerte für Chancenqualität, Abschlussplatzierung, Vorlagen und erwartete Punkte.",
      },
      attack: {
        title: "Angriff & Abschluss",
        short: "Angriff",
        lead: "Schussvolumen und -qualität, Großchancen, Strafraumpräsenz und Schussvorbereitungen.",
      },
      passing: {
        title: "Kreation & Passspiel",
        short: "Pässe & Kreation",
        lead: "Spielaufbau, Schlüsselpässe, Raumgewinn, Dribblings, Ballsicherheit und Passnetzwerke.",
      },
      defense: {
        title: "Defensive, Zweikämpfe & Pressing",
        short: "Defensive & Pressing",
        lead: "Pressingintensität (PPDA), Feldüberlegenheit (Field tilt), Zweikämpfe und Aktionswert.",
      },
      keeper_physical: {
        title: "Torwart & Laufdaten",
        short: "Torwart & Physis",
        lead: "Verhinderte Tore, Paraden, Zu-null-Spiele, optische Laufdistanzen, Top-Speed und Belastung.",
      },
      conventions: {
        title: "Prognosen, Regeln & Abkürzungen",
        short: "Regeln & Kürzel",
        lead: "Rechenregeln (/90, fehlend ≠ null), Live-Wahrscheinlichkeiten, faire Quoten und Tabellenkürzel.",
      },
    },
  },
  it: {
    metaTitle: "Wiki · Notazioni e glossario",
    metaDescription:
      "Tutte le notazioni, Punteggio Vega, metriche attese (xG, xGOT, xA, xPts), indicatori tattici (PPDA, Field tilt) e abbreviazioni di Vega Sport.",
    title: "Wiki",
    intro:
      "Tutte le notazioni, gli indici e i termini di Vega Sport: Punteggio Vega, Voto /10, xG, xA, xPts, PPDA, Elo e abbreviazioni.",
    statsMeta: "{entries} voci · {categories} categorie",
    searchLabel: "Cerca una notazione o un termine",
    searchPlaceholder: "Cerca termine o sigla (Vega Score, xG, PPDA, Elo…)",
    clearSearch: "Cancella ricerca",
    allCategories: "Tutte",
    categoriesAria: "Categorie del wiki",
    tocTitle: "Categorie",
    quickLabel: "Accesso rapido",
    resultsCountOne: "{count} voce",
    resultsCountOther: "{count} voci",
    resultsFiltered: "{shown} di {total} voci",
    searchResultsTitle: "Risultati per «{query}»",
    howToReadLabel: "Come leggerlo",
    whereLabel: "Dove compare",
    relatedLabel: "Vedi anche",
    copyLink: "Copia link per {title}",
    copied: "Link copiato",
    emptyTitle: "Nessun termine per «{query}»",
    emptyHint:
      "Prova una sigla breve (xG, xA, xPts, PPDA, Elo) o ripristina i filtri.",
    resetFilters: "Mostra tutto",
    shortcutHint: "Premi / per cercare",
    referenceNotice:
      "Navigazione e categorie sono in italiano. Le schede dettagliate del glossario sono mostrate in inglese internazionale (ricerca attiva in francese e inglese).",
    categories: {
      vega: {
        title: "Voti e classifiche Vega",
        short: "Voti Vega",
        lead: "Gli indici proprietari di Vega Sport: Punteggio Vega, voto partita /10, corsa al Pallone d’Oro, Elo e percentili.",
      },
      expected: {
        title: "Metriche attese",
        short: "xG, xA, xPts",
        lead: "Modelli di valore atteso: qualità delle occasioni, precisione del tiro, creazione e punti attesi.",
      },
      attack: {
        title: "Attacco e finalizzazione",
        short: "Attacco",
        lead: "Volume e qualità dei tiri, grandi occasioni, tocchi in area e azioni da tiro.",
      },
      passing: {
        title: "Creazione e passaggi",
        short: "Passaggi e creazione",
        lead: "Costruzione, passaggi chiave, progressione, dribbling, gestione palla e reti di passaggi.",
      },
      defense: {
        title: "Difesa, duelli e pressing",
        short: "Difesa e pressing",
        lead: "Intensità del pressing (PPDA), dominio territoriale (Field tilt), duelli e valore delle azioni.",
      },
      keeper_physical: {
        title: "Portiere e dati fisici",
        short: "Portiere e fisico",
        lead: "Gol evitati, parate, porte inviolate, distanze ottiche, velocità massima e carico di gare.",
      },
      conventions: {
        title: "Pronostici, regole e abbreviazioni",
        short: "Regole e sigle",
        lead: "Regole di calcolo (/90, dato assente ≠ zero), probabilità live, quote eque e sigle delle tabelle.",
      },
    },
  },
  nl: {
    metaTitle: "Wiki · Notaties & woordenlijst",
    metaDescription:
      "Alle notaties, Vega-score, verwachte statistieken (xG, xGOT, xA, xPts), tactische cijfers (PPDA, Field tilt) en afkortingen op Vega Sport.",
    title: "Wiki",
    intro:
      "Alle notaties, indexen en termen van Vega Sport: Vega-score, Cijfer /10, xG, xA, xPts, PPDA, Elo en tabelafkortingen.",
    statsMeta: "{entries} termen · {categories} categorieën",
    searchLabel: "Zoek een notatie of term",
    searchPlaceholder: "Zoek term of notatie (Vega Score, xG, PPDA, Elo…)",
    clearSearch: "Zoekopdracht wissen",
    allCategories: "Alle",
    categoriesAria: "Wiki-categorieën",
    tocTitle: "Categorieën",
    quickLabel: "Snelkoppelingen",
    resultsCountOne: "{count} term",
    resultsCountOther: "{count} termen",
    resultsFiltered: "{shown} van {total} termen",
    searchResultsTitle: "Resultaten voor “{query}”",
    howToReadLabel: "Hoe te lezen",
    whereLabel: "Waar zichtbaar",
    relatedLabel: "Zie ook",
    copyLink: "Kopieer link naar {title}",
    copied: "Link gekopieerd",
    emptyTitle: "Geen resultaten voor “{query}”",
    emptyHint:
      "Probeer een korte notatie (xG, xA, xPts, PPDA, Elo) of herstel de filters.",
    resetFilters: "Alles tonen",
    shortcutHint: "Druk op / om te zoeken",
    referenceNotice:
      "Navigatie en categorieën zijn in het Nederlands. De uitgebreide definities staan in het Engels (zoeken werkt in het Frans en Engels).",
    categories: {
      vega: {
        title: "Vega-cijfers & ranglijsten",
        short: "Vega-cijfers",
        lead: "De eigen modellen van Vega Sport: Vega-score, wedstrijdcijfer /10, Ballon d’Or-race, Elo en percentielen.",
      },
      expected: {
        title: "Verwachte statistieken",
        short: "xG, xA, xPts",
        lead: "Expected-modellen voor kanskwaliteit, schotplaatsing, creativiteit en verwachte punten.",
      },
      attack: {
        title: "Aanval & afwerking",
        short: "Aanval",
        lead: "Schotvolume en -kwaliteit, grote kansen, balcontacten in de zestien en schotacties.",
      },
      passing: {
        title: "Creatie & passing",
        short: "Passing & creatie",
        lead: "Opbouw, sleutelpasses, progressie, dribbels, balbehoud en passnetwerken.",
      },
      defense: {
        title: "Verdediging, duels & druk zetten",
        short: "Verdediging & druk",
        lead: "Pressingintensiteit (PPDA), veldoverwicht (Field tilt), duels en actiewaarde.",
      },
      keeper_physical: {
        title: "Keeper & fysieke data",
        short: "Keeper & fysiek",
        lead: "Voorkomen doelpunten, reddingen, clean sheets, loopafstanden, topsnelheid en belasting.",
      },
      conventions: {
        title: "Prognoses, regels & afkortingen",
        short: "Regels & codes",
        lead: "Rekenregels (/90, ontbrekend ≠ nul), live winkansen, eerlijke odds en tabelafkortingen.",
      },
    },
  },
  pt: {
    metaTitle: "Wiki · Notações e glossário",
    metaDescription:
      "Todas as notações, Pontuação Vega, métricas esperadas (xG, xGOT, xA, xPts), indicadores táticos (PPDA, Field tilt) e abreviações da Vega Sport.",
    title: "Wiki",
    intro:
      "Todas as notações, índices e termos da Vega Sport: Pontuação Vega, Nota /10, xG, xA, xPts, PPDA, Elo e abreviações.",
    statsMeta: "{entries} termos · {categories} categorias",
    searchLabel: "Pesquisar uma notação ou termo",
    searchPlaceholder: "Pesquisar termo ou sigla (Vega Score, xG, PPDA, Elo…)",
    clearSearch: "Limpar pesquisa",
    allCategories: "Todas",
    categoriesAria: "Categorias do wiki",
    tocTitle: "Categorias",
    quickLabel: "Acesso rápido",
    resultsCountOne: "{count} termo",
    resultsCountOther: "{count} termos",
    resultsFiltered: "{shown} de {total} termos",
    searchResultsTitle: "Resultados para “{query}”",
    howToReadLabel: "Como interpretar",
    whereLabel: "Onde aparece",
    relatedLabel: "Veja também",
    copyLink: "Copiar link para {title}",
    copied: "Link copiado",
    emptyTitle: "Nenhum termo encontrado para “{query}”",
    emptyHint:
      "Tente uma sigla curta (xG, xA, xPts, PPDA, Elo) ou redefina os filtros.",
    resetFilters: "Mostrar tudo",
    shortcutHint: "Pressione / para pesquisar",
    referenceNotice:
      "A navegação e as categorias estão em português. As definições detalhadas são exibidas em inglês internacional (busca disponível em francês e inglês).",
    categories: {
      vega: {
        title: "Notas e rankings Vega",
        short: "Notas Vega",
        lead: "Modelos próprios da Vega Sport: Pontuação Vega, nota por jogo /10, corrida à Bola de Ouro, Elo e percentis.",
      },
      expected: {
        title: "Métricas esperadas",
        short: "xG, xA, xPts",
        lead: "Modelos de valor esperado: qualidade das chances, precisão dos chutes, criação e pontos esperados.",
      },
      attack: {
        title: "Ataque e finalização",
        short: "Ataque",
        lead: "Volume e qualidade de finalizações, grandes chances, presença na área e ações de chute.",
      },
      passing: {
        title: "Criação e passes",
        short: "Passes e criação",
        lead: "Construção, passes decisivos, progressão, dribles, retenção de bola e redes de passe.",
      },
      defense: {
        title: "Defesa, duelos e pressão",
        short: "Defesa e pressão",
        lead: "Intensidade de pressão (PPDA), domínio territorial (Field tilt), duelos e valor das ações.",
      },
      keeper_physical: {
        title: "Goleiro e dados físicos",
        short: "Goleiro e físico",
        lead: "Gols evitados, defesas, jogos sem sofrer gols, distâncias ópticas, velocidade máxima e carga.",
      },
      conventions: {
        title: "Prognósticos, regras e abreviações",
        short: "Regras e siglas",
        lead: "Regras de cálculo (/90, ausente ≠ zero), probabilidades ao vivo, odds justas e siglas das tabelas.",
      },
    },
  },
  ru: {
    metaTitle: "Вики · Обозначения и глоссарий",
    metaDescription:
      "Все обозначения, Балл Vega, ожидаемые метрики (xG, xGOT, xA, xPts), тактические показатели (PPDA, Field tilt) и сокращения на Vega Sport.",
    title: "Вики",
    intro:
      "Все обозначения, индексы и термины Vega Sport: Балл Vega, Оценка /10, xG, xA, xPts, PPDA, Эло и сокращения в таблицах.",
    statsMeta: "{entries} терминов · {categories} разделов",
    searchLabel: "Поиск обозначения или термина",
    searchPlaceholder: "Найти термин или метрику (Vega Score, xG, PPDA, Elo…)",
    clearSearch: "Очистить поиск",
    allCategories: "Все",
    categoriesAria: "Разделы вики",
    tocTitle: "Разделы",
    quickLabel: "Быстрый переход",
    resultsCountOne: "{count} термин",
    resultsCountOther: "{count} терминов",
    resultsFiltered: "{shown} из {total} терминов",
    searchResultsTitle: "Результаты по запросу «{query}»",
    howToReadLabel: "Как читать",
    whereLabel: "Где встречается",
    relatedLabel: "См. также",
    copyLink: "Скопировать ссылку на «{title}»",
    copied: "Ссылка скопирована",
    emptyTitle: "По запросу «{query}» ничего не найдено",
    emptyHint:
      "Попробуйте короткое обозначение (xG, xA, xPts, PPDA, Elo) или сбросьте фильтры.",
    resetFilters: "Показать все",
    shortcutHint: "Нажмите / для поиска",
    referenceNotice:
      "Навигация и разделы переведены на русский язык. Подробные описания терминов приведены на международном английском (поиск работает по французским и английским терминам).",
    categories: {
      vega: {
        title: "Оценки и рейтинги Vega",
        short: "Оценки Vega",
        lead: "Фирменные модели Vega Sport: Балл Vega, оценка матча /10, гонка за Золотой мяч, Эло и процентили.",
      },
      expected: {
        title: "Ожидаемые метрики",
        short: "xG, xA, xPts",
        lead: "Модели ожидаемых значений: качество моментов, точность ударов, созидание и ожидаемые очки.",
      },
      attack: {
        title: "Атака и реализация",
        short: "Атака",
        lead: "Количество и качество ударов, явные моменты, касания в штрафной и действия перед ударом.",
      },
      passing: {
        title: "Созидание и передачи",
        short: "Передачи",
        lead: "Розыгрыш мяча, ключевые пасы, продвижение, дриблинг, контроль мяча и карты передач.",
      },
      defense: {
        title: "Защита, единоборства и прессинг",
        short: "Защита и прессинг",
        lead: "Интенсивность прессинга (PPDA), территориальный перевес (Field tilt), единоборства и ценность действий.",
      },
      keeper_physical: {
        title: "Вратарь и физические данные",
        short: "Вратарь и физика",
        lead: "Предотвращённые голы, сейвы, сухие матчи, оптические дистанции, пиковая скорость и нагрузка.",
      },
      conventions: {
        title: "Прогнозы, правила и сокращения",
        short: "Правила и коды",
        lead: "Правила расчёта (/90, пропуск ≠ ноль), вероятности в реальном времени, честные коэффициенты и коды таблиц.",
      },
    },
  },
});

export function wikiCopy(lang = DEFAULT_LANGUAGE) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  return WIKI_COPY[code] || WIKI_COPY.fr;
}

/** Build the complete, localized payload passed from the Wiki Server Component to WikiExplorer. */
export function buildWikiData(lang = DEFAULT_LANGUAGE) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  const copy = wikiCopy(code);
  const contentLang = code === "fr" ? "fr" : "en";

  const categories = WIKI_CATEGORY_ORDER.map((id, index) => ({
    id,
    number: index + 1,
    title: copy.categories[id].title,
    short: copy.categories[id].short,
    lead: copy.categories[id].lead,
  }));
  const categoryTitleById = Object.fromEntries(
    categories.map((cat) => [cat.id, cat.title]),
  );

  const entries = WIKI_ENTRIES.map((raw) => {
    const body = raw[contentLang] || raw.fr;
    const other = contentLang === "fr" ? raw.en : raw.fr;
    // Include both FR & EN titles in aliases so bilingual searches always match.
    const mergedAliases = [
      ...new Set([...(raw.aliases || []), body.title, other.title]),
    ];
    return {
      id: raw.id,
      category: raw.category,
      categoryLabel: categoryTitleById[raw.category],
      notation: raw.notation,
      title: body.title,
      summary: body.summary,
      howToRead: body.howToRead,
      where: body.where,
      aliases: mergedAliases,
      related: raw.related || [],
    };
  });

  const quickQueries =
    WIKI_QUICK_QUERIES[contentLang] || WIKI_QUICK_QUERIES.fr;

  return {
    lang: code,
    contentLang,
    copy,
    categories,
    entries,
    quickQueries,
  };
}
