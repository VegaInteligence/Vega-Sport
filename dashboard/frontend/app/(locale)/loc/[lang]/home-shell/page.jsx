import "../../../../../src/match-analysis.css";
import Page from "../../../../../src/views/OverviewPage.jsx";
import Providers from "../../../../providers.jsx";
import { DEFAULT_LANGUAGE, normalizeLanguage } from "../../../../../src/i18n/config.js";
import { loadMessages, translate } from "../../../../../src/i18n/engine.js";

// Build-time static shell for client-side soft navigations (`RSC: 1`) back to `/`:
// instant CDN edge HIT (~5-10 KB, zero manifest re-serialization, zero serverless wait).
// It brings no server data, so the page goes through `Providers home` without a bootstrap: its BootstrapSeed shows
// the loading page until the layout's FootballProvider holds the manifest. That provider renders its children before
// it (`passthroughWhileBootstrapping`: `/` counts as bootstrapped), and a link from a page outside the data providers
// (legal pages, Wiki, 404) mounts it with the click (tests/e2e/home-soft-navigation.e2e.mjs).
export const dynamic = "force-static";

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

export default function HomeShellPage() {
  return (
    <Providers home>
      <Page />
    </Providers>
  );
}
