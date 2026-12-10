"use client";
import "../players-pills.css";
import "../team-pages.css";
/** /nations/: national teams ranked in the Power Ranking Club design; /nations/?id=: one nation's page. */
import React, { useState } from "react";
import { useSearchParams } from "next/navigation";
import { useStaticQuery } from "../hooks/useStaticRender.js";
import Layout from "../components/Layout.jsx";
import Icon from "../components/Icon.jsx";
import SeasonSelect from "../components/SeasonSelect.jsx";
import { NationIndex, NationProfile } from "../components/NationPages.jsx";
import NationSkeleton from "../components/NationSkeleton.jsx";
import RankingSkeleton from "../components/RankingSkeleton.jsx";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";

export default function NationsPage() {
  const f = useFootballData();
  const { t } = useI18n();
  // The directory's static page is made without its query: the index until it has hydrated, then the nation
  // (GH #443). A nation's own page (/nations?id= alone) is made with the id and draws the nation at once; the
  // rest of the address (season, nationView) is never known while it hydrates.
  const params = useStaticQuery(useSearchParams());
  const id = params?.get("id") || "";
  const [query, setQuery] = useState("");
  const seasons = f.manifest?.seasons || [];

  const indexActions = !id ? (
    <div className="home-settings power-bar nations-heading-bar">
      <label className="home-settings-search nations-search">
        <Icon name="search" />
        <input
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder={t("nations.searchPlaceholder")}
          aria-label={t("nations.searchPlaceholder")}
        />
      </label>
      {seasons.length > 1 && (
        <SeasonSelect
          bare
          label={t("home.seasonLabel")}
          value={f.season}
          seasons={seasons.map((s) => s.id)}
          onChange={f.changeSeason}
        />
      )}
    </div>
  ) : null;

  return (
    <Layout
      path="/nations/"
      title={t("nav.nations")}
      hideHeading={Boolean(id)}
      className={id ? "team-page nation-page" : "power-ranking-page nations-index-page"}
      actions={indexActions}
      performanceComparison={false}
      loader={id ? <NationSkeleton /> : <RankingSkeleton kind="power" />}
    >
      {id ? (
        <NationProfile key={id} id={id} />
      ) : (
        <NationIndex query={query} onQueryChange={setQuery} />
      )}
    </Layout>
  );
}
