"use client";
// /compte (VI-38, docs/COMPTES_SITE.md section 10): the account and the site's settings on one page, « Lettre »
// (AccountLetter). Signed out, it sends the person to /connexion and back here.
import "../account.css";
import Layout from "../components/Layout.jsx";
import AccountLetter from "../components/AccountLetter.jsx";
import { useAccountPage } from "../components/AccountParts.jsx";
import { Skeleton } from "../components/UI.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { useI18nExtra } from "../i18n/extra-client.js";

export default function AccountPage() {
  useI18nExtra();
  const page = useAccountPage();
  const { t } = useI18n();
  return (
    <Layout path="/compte" title={t("account.title")} hideHeading performanceComparison={false} className="account-page">
      {!page.ready ? <Skeleton label={t("account.loading")} lines={4} /> : <AccountLetter page={page} />}
    </Layout>
  );
}
