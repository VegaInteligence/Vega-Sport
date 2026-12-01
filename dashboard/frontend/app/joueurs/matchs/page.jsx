import Page from "../../../src/views/PlayerMatchesPage.jsx";
import { getServerLanguage } from "../../../src/i18n/server.js";

const TITLES = Object.freeze({
  fr: "Matchs du joueur",
  en: "Player matches",
  es: "Partidos del jugador",
  de: "Spiele des Spielers",
  it: "Partite del giocatore",
  nl: "Wedstrijden van de speler",
  pt: "Jogos do jogador",
  ru: "Матчи игрока",
});

export async function generateMetadata() {
  const lang = await getServerLanguage();
  return {
    title: TITLES[lang] || TITLES.fr,
    alternates: { canonical: "/joueurs/matchs" },
  };
}
export default Page;
