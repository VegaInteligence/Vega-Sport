import "../../../../../src/match-analysis.css";
import Page from "../../../../../src/views/OverviewPage.jsx";
import { cookies, headers } from "next/headers";
import Providers from "../../../../providers.jsx";
import { prepareHomeBootstrap } from "../../../../../src/server/home-bootstrap.js";
import {
  HOME_STATE_COOKIE,
  decodeHomeState,
} from "../../../../../src/services/home-bootstrap-preferences.js";
import { safeJsonLd, websiteJsonLd } from "../../../../../src/server/seo.js";
import { DEFAULT_LANGUAGE, normalizeLanguage } from "../../../../../src/i18n/config.js";
import { loadMessages, translate } from "../../../../../src/i18n/engine.js";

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

export default async function HomeDynamicPage({ params, searchParams }) {
  const [resolved, values] = await Promise.all([params, searchParams]);
  const search = new URLSearchParams(
    Object.entries(values || {}).flatMap(([key, value]) =>
      Array.isArray(value) ? value.map((item) => [key, item]) : [[key, value]],
    ),
  );
  const saved = decodeHomeState(
    (await cookies()).get(HOME_STATE_COOKIE)?.value,
  );
  const country =
    (await headers()).get("x-vercel-ip-country")?.toUpperCase() || null;
  let bootstrap = null;
  try {
    bootstrap = await prepareHomeBootstrap(
      search,
      saved,
      undefined,
      undefined,
      {
        country: country && !/^(XX|T1)$/.test(country) ? country : null,
      },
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
