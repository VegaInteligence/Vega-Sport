import Page from "../src/views/OverviewPage.jsx";
import { cookies, headers } from "next/headers";
import Providers from "./providers.jsx";
import { prepareHomeBootstrap } from "../src/server/home-bootstrap.js";
import {
  HOME_STATE_COOKIE,
  decodeHomeState,
} from "../src/services/home-bootstrap-preferences.js";
import { safeJsonLd, websiteJsonLd } from "../src/server/seo.js";
import { LANG_COOKIE, LANG_HEADER, resolveLanguage } from "../src/i18n/config.js";
import { loadMessages, translate } from "../src/i18n/engine.js";

export async function generateMetadata() {
  try {
    const [cookieStore, headerStore] = await Promise.all([cookies(), headers()]);
    const lang = resolveLanguage({
      cookieLanguage: cookieStore.get(LANG_COOKIE)?.value || headerStore.get(LANG_HEADER) || null,
      ipCountry: headerStore.get("x-vercel-ip-country") || headerStore.get("cf-ipcountry") || null,
      acceptLanguage: headerStore.get("accept-language") || "",
    });
    const messages = await loadMessages(lang);
    return {
      title: `${translate(messages, "nav.home")} — Vega Intelligence`,
      alternates: { canonical: "/" },
    };
  } catch {
    return {
      title: "Vue d’ensemble — Vega Intelligence",
      alternates: { canonical: "/" },
    };
  }
}
export default async function HomePage({ searchParams }) {
  const values = await searchParams;
  const params = new URLSearchParams(
    Object.entries(values || {}).flatMap(([key, value]) =>
      Array.isArray(value) ? value.map((item) => [key, item]) : [[key, value]],
    ),
  );
  const saved = decodeHomeState(
    (await cookies()).get(HOME_STATE_COOKIE)?.value,
  );
  // The visitor's country (VI-48): the hosting's, as /api/visitor-country reads it.
  const country =
    (await headers()).get("x-vercel-ip-country")?.toUpperCase() || null;
  let bootstrap = null;
  try {
    bootstrap = await prepareHomeBootstrap(
      params,
      saved,
      undefined,
      undefined,
      {
        country: country && !/^(XX|T1)$/.test(country) ? country : null,
      },
    );
  } catch {
    // The ordinary client reader retains its visible retry/error behavior.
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
