"use client";
// /compte (VI-38, docs/COMPTES_SITE.md section 10): the account and the site's settings on one page, « Lettre »
// (AccountLetter). Signed out, it sends the person to /connexion and back here.
import "../account.css";
import Layout from "../components/Layout.jsx";
import AccountLetter from "../components/AccountLetter.jsx";
import { useAccountPage } from "../components/AccountParts.jsx";
import { Skeleton } from "../components/UI.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";

export default function AccountPage() {
  const page = useAccountPage();
  const { t, td } = useI18n();
  return (
    <Layout path="/compte" title={t("account.title")} hideHeading performanceComparison={false} className="account-page">
      {!page.ready ? <Skeleton label={td("account.loading")} lines={4} /> : <AccountLetter page={page} />}
    </Layout>
  );
}
