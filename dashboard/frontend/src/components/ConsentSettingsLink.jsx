"use client";
// The footer's « Cookies » (SiteFooter.jsx, column « Informations »): shows the consent banner again with the
// current choice (Consent.jsx listens to the event).
import { openConsentSettings } from "../services/consent.js";
import { useI18n } from "../i18n/I18nProvider.jsx";

export default function ConsentSettingsLink({ className = "consent-settings-link" }) {
  const { t } = useI18n();
  return (
    <button type="button" className={className} onClick={openConsentSettings}>
      {t("footer.cookies")}
    </button>
  );
}
