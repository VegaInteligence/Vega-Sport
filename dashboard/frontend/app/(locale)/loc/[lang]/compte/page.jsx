// /compte (VI-38). Accounts off (account-switch.js): the 404 page, as before. Static: the session is read in the
// browser (services/account-state.js).
import { notFound } from "next/navigation";
import AccountPage from "../../../../../src/views/AccountPage.jsx";
import { accountFeatures } from "../../../../../src/services/account-switch.js";
import { localizedPageMetadata } from "../../../../../src/i18n/server.js";
import { DEFAULT_LANGUAGE, normalizeLanguage } from "../../../../../src/i18n/config.js";
import { loadServerExtraMessages } from "../../../../../src/i18n/server-messages.js";
import { I18nExtraSeed } from "../../../../../src/i18n/extra-client.js";

export async function generateMetadata({ params }) {
  const meta = await localizedPageMetadata("account.title", "/compte", "Mon compte", (await params)?.lang);
  return { ...meta, robots: { index: false } };
}

export default async function Page({ params }) {
  if (!accountFeatures().auth) notFound();
  const lang = normalizeLanguage((await params)?.lang) || DEFAULT_LANGUAGE;
  const extra = lang === DEFAULT_LANGUAGE ? null : await loadServerExtraMessages(lang);
  return (
    <>
      {extra && <I18nExtraSeed lang={lang} messages={extra} />}
      <AccountPage />
    </>
  );
}
