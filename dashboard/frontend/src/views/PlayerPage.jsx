import PlayerSeasonProfile from "../components/PlayerSeasonProfile.jsx";
import PlayersPage from "./PlayersPage.jsx";

// The player routes already know they need the profile. Send its code with
// the page, while the directory keeps its smaller entry point.
export default function PlayerPage() {
  return <PlayersPage Profile={PlayerSeasonProfile} />;
}
