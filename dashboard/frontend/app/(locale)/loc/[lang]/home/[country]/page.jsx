import Page from "../../../../../../src/views/OverviewPage.jsx";
import Providers from "../../../../../providers.jsx";
import { prepareHomeBootstrap } from "../../../../../../src/server/home-bootstrap.js";
import { safeJsonLd, websiteJsonLd } from "../../../../../../src/server/seo.js";
import { DEFAULT_LANGUAGE, normalizeLanguage } from "../../../../../../src/i18n/config.js";
import { loadMessages, translate } from "../../../../../../src/i18n/engine.js";

// ISR-cached default home shell per (lang, visitor country): zero cookies()/headers() bailout.
export const dynamic = "force-static";
export const revalidate = 60;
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
  const rawCountry = ((await params)?.country || "").toUpperCase();
  const country = /^[A-Z]{2}$/.test(rawCountry) && !/^(XX|T1)$/.test(rawCountry) ? rawCountry : null;
  let bootstrap = null;
  try {
    bootstrap = await prepareHomeBootstrap(
      new URLSearchParams(),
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
        dangerouslySetInnerHTML={{ __html: safeJsonLd(websiteJsonLd()) }}
      />
      <Providers home bootstrap={bootstrap}>
        <Page />
      </Providers>
    </>
  );
}
