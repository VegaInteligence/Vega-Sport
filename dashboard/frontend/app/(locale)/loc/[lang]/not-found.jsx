"use client";
import Link from "next/link";
import SiteFooter from "../../../../src/components/SiteFooter.jsx";
import NotFoundGameLoader from "../../../../src/components/NotFoundGameLoader.jsx";
import { useI18n } from "../../../../src/i18n/I18nProvider.jsx";
export default function NotFound() {
  const { t } = useI18n();
  return (
    <div className="route-error-shell">
      <div className="route-error-body">
        <main className="route-error">
          <span className="eyebrow">404</span>
          <h1>{t("errors.notFoundTitle")}</h1>
          <Link className="button button-primary" href="/" prefetch={false}>
            {t("errors.backOverview")}
          </Link>
          <NotFoundGameLoader />
        </main>
      </div>
      <SiteFooter />
    </div>
  );
}
