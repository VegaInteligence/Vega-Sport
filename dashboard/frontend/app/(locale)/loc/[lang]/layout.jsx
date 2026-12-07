import { Suspense } from "react";
import Providers from "../../../providers.jsx";
import ShellFallback from "../../../shell-fallback.jsx";
import { homeBootstrapGuardScript } from "../../../../src/services/home-bootstrap-preferences.js";
import { apiUrl } from "../../../../src/data-url.js";
import { routeSkeletonScript } from "../../../../src/services/route-skeleton.js";
import {
  DEFAULT_LANGUAGE,
  LANGUAGE_META,
  SUPPORTED_LANGUAGES,
  normalizeLanguage,
} from "../../../../src/i18n/config.js";
import { translate } from "../../../../src/i18n/engine.js";
import { loadServerCoreMessages } from "../../../../src/i18n/server-messages.js";
import { I18nProvider } from "../../../../src/i18n/I18nProvider.jsx";
import {
  BRAND_NAME,
  BRAND_PRODUCT_NAME,
  BRAND_SHARE_IMAGE,
  BRAND_TITLE_TEMPLATE,
  SITE_URL,
} from "../../../../src/brand-config.js";
import "../../../../src/brand-tokens.css";
import "../../../../src/fonts.css";
import "../../../../src/theme.css";
import "../../../../src/styles.css";
import "../../../../src/analysis.css";
import "../../../../src/national-flags.css";
import "../../../../src/phone.css";
import "../../../../src/navigation.css";
import "../../../../src/app-shell.css";
import "../../../../src/phone-density.css";
import "../../../../src/filter-bar.css";
import "../../../../src/skeletons.css";
// Consent: the Vercel measurement waits for « Accepter » in Europe (src/services/consent.js).
import Consent from "../../../../src/components/Consent.jsx";
import ThemeRecovery from "../../../../src/components/ThemeRecovery.jsx";
import "../../../../src/consent.css";

// Raised with every new drawing of the icon, so no browser keeps the old one.
const faviconVersion = 5;
// The colour the browser gives its own bars: the page's background in each theme (--bg, theme.css).
const themeColors = { dark: "#0E0F12", light: "#F6F8FB" };
const themeScript = `var t="dark",s=null,q=null;try{s=localStorage.getItem("statarena.theme")}catch{}try{q=window.matchMedia("(prefers-color-scheme: light)")}catch{}if(s==="light"||s==="dark")t=s;else if(q&&q.matches)t="light";try{document.documentElement.dataset.theme=t}catch{}try{window.__vegaSetFavicon=function(theme){var link=document.getElementById("vega-icon");if(!link){link=document.createElement("link");link.id="vega-icon";link.rel="icon";link.type="image/svg+xml";link.setAttribute("sizes","any");document.head.appendChild(link)}link.href="/branding/vega/icon-"+(theme==="light"?"light":"dark")+".svg?v=${faviconVersion}"};window.__vegaSetFavicon(t)}catch{}try{window.__vegaSetThemeColor=function(theme){var meta=document.getElementById("vega-theme-color")||document.createElement("meta");meta.id="vega-theme-color";meta.name="theme-color";meta.content=theme==="light"?"${themeColors.light}":"${themeColors.dark}";if(!meta.parentNode)document.head.appendChild(meta)};window.__vegaSetThemeColor(t)}catch{}try{q.addEventListener("change",function(){var c=null;try{c=localStorage.getItem("statarena.theme")}catch{}if(c!=="light"&&c!=="dark"&&c!=="system")c=window.__vegaThemeChoice;if(c==="light"||c==="dark")return;var n=q.matches?"light":"dark",r=document.documentElement;if(r.dataset.theme===n)return;r.dataset.theme=n;window.__vegaSetFavicon(n);window.__vegaSetThemeColor(n);window.dispatchEvent(new CustomEvent("vega:theme",{detail:n}))})}catch{}`;

export const dynamicParams = true;

export function generateStaticParams() {
  return SUPPORTED_LANGUAGES.map((lang) => ({ lang }));
}

export async function generateMetadata({ params }) {
  const raw = (await params)?.lang;
  const lang = normalizeLanguage(raw) || DEFAULT_LANGUAGE;
  const messages = await loadServerCoreMessages(lang);
  const title = translate(messages, "meta.title");
  const description = translate(messages, "meta.description");
  const ogLocale = LANGUAGE_META[lang].ogLocale;
  return {
    metadataBase: new URL(SITE_URL),
    applicationName: BRAND_NAME,
    title: { default: title, template: BRAND_TITLE_TEMPLATE },
    description,
    manifest: "/manifest.webmanifest",
    icons: {
      apple: [{ url: "/api/vega-image?kind=icon&size=180", sizes: "180x180" }],
    },
    openGraph: {
      type: "website",
      locale: ogLocale,
      siteName: BRAND_NAME,
      title,
      description,
      images: [
        {
          url: BRAND_SHARE_IMAGE,
          width: 1200,
          height: 630,
          alt: BRAND_PRODUCT_NAME,
        },
      ],
    },
    twitter: {
      card: "summary_large_image",
      title,
      description,
      images: [BRAND_SHARE_IMAGE],
    },
  };
}

export const viewport = {
  colorScheme: "dark light",
  viewportFit: "cover",
};

const apiOrigin = (() => {
  try {
    return new URL(apiUrl("/api/status")).origin;
  } catch {
    return "";
  }
})();

export default async function LocaleRootLayout({ params, children }) {
  const raw = (await params)?.lang;
  const lang = normalizeLanguage(raw) || DEFAULT_LANGUAGE;
  // Omit initialMessages on FR (already bundled client-side in I18nProvider) and pass ONLY
  // core global messages for non-FR locales (route-only extra & detail packs stay off root HTML).
  const initialMessages = lang === "fr" ? undefined : await loadServerCoreMessages(lang);
  return (
    <html lang={lang} data-theme="dark" suppressHydrationWarning>
      <head>
        <script
          id="vega-home-scope"
          dangerouslySetInnerHTML={{ __html: homeBootstrapGuardScript }}
        />
        {/* The reads go to the API's distribution: open both CORS (fetch) and no-CORS (images) connections. */}
        {apiOrigin && (
          <link rel="preconnect" href={apiOrigin} crossOrigin="anonymous" />
        )}
        {apiOrigin && <link rel="preconnect" href={apiOrigin} />}
        <link
          rel="preload"
          href="/fonts/inter-latin.woff2"
          as="font"
          type="font/woff2"
          crossOrigin="anonymous"
        />
        {lang === "ru" && (
          <link
            rel="preload"
            href="/fonts/inter-cyrillic.woff2"
            as="font"
            type="font/woff2"
            crossOrigin="anonymous"
          />
        )}
        {/* Item pages open on their skeleton, not the logo (services/route-skeleton.js). */}
        <script
          id="vega-route"
          dangerouslySetInnerHTML={{ __html: routeSkeletonScript }}
        />
        <noscript>
          <link
            rel="icon"
            href={`/branding/vega/favicon.svg?v=${faviconVersion}`}
            type="image/svg+xml"
            sizes="any"
          />
          <meta name="theme-color" content={themeColors.dark} />
        </noscript>
        <script
          id="vega-theme"
          dangerouslySetInnerHTML={{ __html: themeScript }}
        />
      </head>
      <body>
        <I18nProvider
          initialLang={lang}
          initialSource="route"
          {...(initialMessages ? { initialMessages } : {})}
        >
          <ThemeRecovery />
          <Consent />
          <Suspense fallback={<ShellFallback />}>
            <Providers>{children}</Providers>
          </Suspense>
        </I18nProvider>
      </body>
    </html>
  );
}
