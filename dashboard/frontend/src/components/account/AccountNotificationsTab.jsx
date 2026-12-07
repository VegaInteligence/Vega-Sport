"use client";
// Notifications tab of /compte (#notifications): device push toggle, notification channel matrix
// (Match reports, Weekly digest), live "What you'll actually receive" summary, and transactional note.
import Link from "next/link";
import { Bell, Info } from "lucide-react";
import { ToggleSwitch } from "../AccountParts.jsx";
import { useI18n } from "../../i18n/I18nProvider.jsx";
import { pluralKey } from "../../i18n/engine.js";

export default function AccountNotificationsTab({ page }) {
  const { t } = useI18n();
  const { f, notifications, followedClubsCount } = page;
  const { prefs, devicePush, effective, setChannel, setDevicePush } = notifications;

  const matchReportSummary = () => {
    switch (effective.matchReports) {
      case "no_teams":
        return (
          <>
            {t("account.notif.receiveMatchNoTeams")}{" "}
            <Link prefetch={false} href={f.href("/clubs/")} className="account-link-accent">
              {t("account.notif.followClubLink")}
            </Link>
          </>
        );
      case "push_and_email":
        return t("account.notif.receiveMatchBoth");
      case "push":
        return t("account.notif.receiveMatchPush");
      case "email":
        return t("account.notif.receiveMatchEmail");
      case "push_needs_device":
        return t("account.notif.receiveMatchPushNeedsDevice");
      default:
        return t("account.notif.receiveMatchOff");
    }
  };

  return (
    <section id="notifications" className="account-stack" aria-labelledby="account-sec-notif">
      <div className="account-info-strip" role="note">
        <Info size={15} strokeWidth={1.8} aria-hidden="true" />
        <p>{t("account.notif.rolloutNotice")}</p>
      </div>

      {/* PUSH ON THIS DEVICE */}
      <div className="account-card account-notif-device">
        <div className="account-row-lead">
          <span className="account-row-icon" aria-hidden="true">
            <Bell size={16} strokeWidth={1.7} />
          </span>
          <div>
            <h2 id="account-sec-notif" className="account-row-title">
              {t("account.notif.devicePushTitle")}
            </h2>
            <p className="account-hint">{t("account.notif.devicePushSubtitle")}</p>
          </div>
        </div>
        <ToggleSwitch
          id="account-device-push"
          checked={devicePush}
          onChange={setDevicePush}
          label={t("account.notif.devicePushTitle")}
        />
      </div>

      {/* WHAT YOU GET NOTIFIED ABOUT */}
      <div className="account-card account-notif-card">
        <div className="account-card-titlebar">
          <h3>{t("account.notif.matrixTitle")}</h3>
        </div>
        <div className="account-notif-table" role="table" aria-label={t("account.notif.matrixTitle")}>
          <div className="account-notif-row account-notif-head" role="row">
            <div role="columnheader" aria-hidden="true" />
            <div role="columnheader" className="account-notif-col">
              {t("account.notif.colPush")}
            </div>
            <div role="columnheader" className="account-notif-col">
              {t("account.notif.colEmail")}
            </div>
          </div>

          <div className="account-notif-row" role="row">
            <div role="cell" className="account-notif-desc">
              <p className="account-row-title">{t("account.notif.matchReportsTitle")}</p>
              <p className="account-hint">{t("account.notif.matchReportsDesc")}</p>
              <p className="account-hint account-notif-teamcount">
                {followedClubsCount > 0
                  ? t(pluralKey("account.notif.followingClubs", followedClubsCount), {
                      count: followedClubsCount,
                    })
                  : t("account.notif.followClubHint")}
              </p>
            </div>
            <div role="cell" className="account-notif-col">
              <ToggleSwitch
                checked={prefs.matchReports.push}
                onChange={(value) => setChannel("matchReports", "push", value)}
                label={`${t("account.notif.matchReportsTitle")} — ${t("account.notif.colPush")}`}
              />
            </div>
            <div role="cell" className="account-notif-col">
              <ToggleSwitch
                checked={prefs.matchReports.email}
                onChange={(value) => setChannel("matchReports", "email", value)}
                label={`${t("account.notif.matchReportsTitle")} — ${t("account.notif.colEmail")}`}
              />
            </div>
          </div>

          <div className="account-notif-row" role="row">
            <div role="cell" className="account-notif-desc">
              <p className="account-row-title">{t("account.notif.newsletterTitle")}</p>
              <p className="account-hint">{t("account.notif.newsletterDesc")}</p>
            </div>
            <div role="cell" className="account-notif-col">
              <span className="account-dash" aria-hidden="true">
                —
              </span>
            </div>
            <div role="cell" className="account-notif-col">
              <ToggleSwitch
                checked={prefs.newsletter.email}
                onChange={(value) => setChannel("newsletter", "email", value)}
                label={`${t("account.notif.newsletterTitle")} — ${t("account.notif.colEmail")}`}
              />
            </div>
          </div>
        </div>
      </div>

      {/* WHAT YOU'LL ACTUALLY RECEIVE */}
      <div className="account-card account-notif-card">
        <div className="account-card-titlebar">
          <h3>{t("account.notif.summaryTitle")}</h3>
        </div>
        <div className="account-summary-rows">
          <div className="account-summary-row">
            <p className="account-row-title">{t("account.notif.matchReportsTitle")}</p>
            <p className="account-hint">{matchReportSummary()}</p>
          </div>
          <div className="account-summary-row">
            <p className="account-row-title">{t("account.notif.newsletterTitle")}</p>
            <p className="account-hint">
              {effective.newsletter === "email"
                ? t("account.notif.receiveNewsletterEmail")
                : t("account.notif.receiveNewsletterOff")}
            </p>
          </div>
        </div>
      </div>

      <p className="account-footnote">{t("account.notif.transactionalFootnote")}</p>
    </section>
  );
}
