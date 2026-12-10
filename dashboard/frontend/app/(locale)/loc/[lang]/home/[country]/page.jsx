import "../../../../../../src/match-analysis.css";
import Page from "../../../../../../src/views/OverviewPage.jsx";
import Providers from "../../../../../providers.jsx";
import { prepareHomeBootstrap } from "../../../../../../src/server/home-bootstrap.js";
import { safeJsonLd, websiteJsonLd } from "../../../../../../src/server/seo.js";
import { DEFAULT_LANGUAGE, normalizeLanguage } from "../../../../../../src/i18n/config.js";
import { loadMessages, translate } from "../../../../../../src/i18n/engine.js";

// ISR-cached default home shell per (lang, visitor country): zero cookies()/headers() bailout.
export const dynamic = "force-static";
export const revalidate = 120;
export const dynamicParams = true;

export function generateStaticParams() {
  return [];
}

export async function generateMetadata({ params }) {
  const lang = normalizeLanguage((await params)?.lang) || DEFAULT_LANGUAGE;
  try {
    const messages = await loadMessages(lang);
    return {
      title: translate(messages, "nav.home"),
      alternates: { canonical: "/" },
    };
  } catch {
    return {
      title: "Vue d’ensemble",
      alternates: { canonical: "/" },
    };
  }
}

export default async function HomeStaticPage({ params }) {
  const resolved = await params;
  const segment = decodeURIComponent(resolved?.country || "");
  const [rawCountry = "", rawFocus = "", rawSeason = ""] = segment.split("~");
  const upperCountry = rawCountry.toUpperCase();
  const country =
    /^[A-Z]{2}$/.test(upperCountry) && !/^(XX|T1)$/.test(upperCountry)
      ? upperCountry
      : null;
  const search = new URLSearchParams();
  if (rawFocus === "europe" || rawFocus === "all") search.set("focus", rawFocus);
  if (/^\d{4}-\d{4}$/.test(rawSeason)) search.set("season", rawSeason.replace("-", "/"));
  let bootstrap = null;
  try {
    bootstrap = await prepareHomeBootstrap(
      search,
      null,
      undefined,
      undefined,
      { country },
    );
  } catch {
    // Ordinary client reader retains its visible retry/error behavior.
  }
  return (
    <>
      <script
        type="application/ld+json"
        dangerouslySetInnerHTML={{ __html: safeJsonLd(websiteJsonLd(resolved?.lang)) }}
      />
      <Providers home bootstrap={bootstrap}>
        <Page />
      </Providers>
    </>
  );
}
