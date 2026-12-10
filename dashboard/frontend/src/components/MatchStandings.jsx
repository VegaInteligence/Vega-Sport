import React, { useCallback, useMemo, useState } from "react";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { useResource } from "../services/resources.js";
import {
  matchReadSource,
  matchResourceKey,
  validateMatchPublication,
} from "../services/match-resources.js";
import { seasonSnapshotFixtures } from "../services/season-snapshot-fixtures.js";
import { seasonLabel } from "../services/format.js";
import { competitionLabel } from "../services/competition-selector.js";
import CompetitionStandings from "./CompetitionStandings.jsx";
import { Card, Empty } from "./UI.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";

async function matchFixtures(f, competition, season, { signal } = {}) {
  validateMatchPublication(f.manifest || f.client, {
    leagueId: competition.id,
    season,
  });
  const key = `${competition.id}:${season}`;
  const cached = f.client.fixtures.get(key);
  const scoped = Object.assign(Object.create(f.client), {
    browseMode: "catalog",
    competitionId: competition.id,
    season,
    // Reuse completed fixtures without consuming another page's pending entry.
    fixtures: new Map(cached?.matches ? [[key, cached]] : []),
    catalog: [
      competition,
      ...f.client.catalog.filter((c) => c.id !== competition.id),
    ],
  });
  await scoped.loadFixtures({ signal });
  return seasonSnapshotFixtures(f, scoped, competition, season, { signal });
}

export default function MatchStandings({ match }) {
  const f = useFootballData();
  const { t, td } = useI18n();
  const competition = useMemo(() => {
    const catalog = f.catalog.find((c) => c.id === match.leagueId);
    const entries = f.manifest.seasons.flatMap((s) =>
      s.chunks.flatMap((c) =>
        (c.competitions || []).filter((item) => item.id === match.leagueId),
      ),
    );
    const known =
      catalog ||
      entries[0] ||
      f.data.competitions.find((c) => c.id === match.leagueId);
    return {
      ...known,
      id: match.leagueId,
      name: known?.name || match.league || t("ui.competition"),
      seasons: [
        ...new Set([
          ...(catalog?.seasons || []),
          ...entries.flatMap((c) => c.seasons || []),
        ]),
      ]
        .sort()
        .reverse(),
    };
  }, [
    f.catalog,
    f.manifest,
    f.data.competitions,
    match.leagueId,
    match.league,
  ]);
  const season = match.season;
  // The table is the one the API serves. The season's fixtures are only read when it has
  // none (CompetitionStandings then asks for them), as the competitions page does.
  const scope = `${competition.id}:${season}`;
  const [fixtureScope, setFixtureScope] = useState(null);
  const needFixtures = useCallback(() => setFixtureScope(scope), [scope]);
  const wanted = fixtureScope === scope;
  const fixtures = useResource(
    matchResourceKey(
      f.manifest || f.client,
      "standings",
      { id: competition.id, leagueId: competition.id, season },
      season,
      matchReadSource(f.manifest, f.configured),
    ),
    ({ signal }) => matchFixtures(f, competition, season, { signal }),
    Boolean(wanted && competition.id && season && f.statusKnown),
  );
  if (!competition.id || !season)
    return (
      <Card title={t("competitions.standingsTab")}>
        <Empty>{td("match.missingCompSeason")}</Empty>
      </Card>
    );
  return (
    <Card
      title={competitionLabel(competition)}
      action={<span className="data-source-tag">{season}</span>}
      className="match-standings-card"
    >
      <CompetitionStandings
        competition={competition}
        season={season}
        matches={fixtures.value?.matches || []}
        source={fixtures.value?.source}
        fixturesLoading={wanted && fixtures.loading}
        fixturesError={fixtures.error}
        onRetry={fixtures.retry}
        onNeedFixtures={needFixtures}
        served
        highlightTeams={[match.home, match.away]}
      />
    </Card>
  );
}
