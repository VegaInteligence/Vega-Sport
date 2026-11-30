"use client";
import "../team-pages.css";
/** /nations/: the national teams ranked by their Vega Elo; /nations/?id=: one nation's page. */
import React from "react";
import { useSearchParams } from "next/navigation";
import Layout from "../components/Layout.jsx";
import { NationIndex, NationProfile } from "../components/NationPages.jsx";
import NationSkeleton from "../components/NationSkeleton.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";

export default function NationsPage() {
  const { t } = useI18n();
  const params = useSearchParams();
  const id = params?.get("id") || "";
  return (
    <Layout
      path="/nations/"
      title={t("nav.nations")}
      hideHeading={Boolean(id)}
      className={id ? "team-page nation-page" : ""}
      performanceComparison={false}
      loader={id ? <NationSkeleton /> : undefined}
    >
      {id ? <NationProfile key={id} id={id} /> : <NationIndex />}
    </Layout>
  );
}
