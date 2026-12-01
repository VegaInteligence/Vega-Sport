"use client";
// The site's frame for the static pages (route-data.js STATIC_PAGES): header, footer and the phone's tab bar,
// as the loading page draws them, without the data providers. Links are plain paths.
import { useEffect } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import SiteHeader from "./SiteHeader.jsx";
import SiteFooter from "./SiteFooter.jsx";
import TabBar from "./TabBar.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";

const plainHref = (page) => page;

export default function LegalShell({ path, lang, children }) {
  const { lang: activeLang, t } = useI18n();
  const router = useRouter();

  useEffect(() => {
    if (lang && activeLang && activeLang !== lang) {
      router.refresh();
    }
  }, [activeLang, lang, router]);

  return (
    <>
      <Link prefetch={false} className="skip-link" href="#main">
        {t("common.skipToContent")}
      </Link>
      <div className="app-shell">
        <SiteHeader path={path} href={plainHref} />
        <main id="main" className="workspace legal-workspace">
          {children}
        </main>
        <SiteFooter href={plainHref} path={path} />
        <TabBar path={path} href={plainHref} />
      </div>
    </>
  );
}
