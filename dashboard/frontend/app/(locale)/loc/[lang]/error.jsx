"use client";
import SiteFooter from "../../../../src/components/SiteFooter.jsx";
import { useI18n } from "../../../../src/i18n/I18nProvider.jsx";
export default function ErrorPage({ reset }) {
  const { t } = useI18n();
  return (
    <div className="route-error-shell">
      <div className="route-error-body">
        <main className="route-error">
          <h1>{t("errors.loadFailed")}</h1>
          <button className="button button-primary" onClick={reset}>
            {t("errors.retry")}
          </button>
        </main>
      </div>
      <SiteFooter />
    </div>
  );
}
