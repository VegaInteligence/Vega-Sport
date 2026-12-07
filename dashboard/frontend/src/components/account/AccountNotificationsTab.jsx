"use client";
// Notifications tab of /compte (#notifications): the rollout notice, push on this device, the Push / Email matrix
// (match reports, weekly digest), the live « what you will actually receive » preview that follows the followed
// clubs and every switch, and the transactional footnote.
import Link from "next/link";
import { Bell, BellRing, Check, Info, Minus, ShieldCheck } from "lucide-react";
import { ToggleSwitch } from "../AccountParts.jsx";
import { IconTile } from "./AccountUI.jsx";
import { useI18n } from "../../i18n/I18nProvider.jsx";
import { pluralKey } from "../../i18n/engine.js";

/** The channels a summary state delivers through, for its chips. */
const MATCH_CHANNELS = Object.freeze({
  push_and_email: ["push", "email"],
  push: ["push"],
  email: ["email"],
});
/** The states that deliver nothing, said with a dash; push_needs_device is a warning. */
const MATCH_TONE = Object.freeze({
  push_and_email: "on",
  push: "on",
  email: "on",
  push_needs_device: "warn",
});

function SummaryRow({ title, tone, channels, t, children }) {
  return (
    <li className="account-summary-row" data-tone={tone}>
      <span className="account-summary-icon" aria-hidden="true">
        {tone === "on" ? <Check size={13} strokeWidth={2.4} /> : tone === "warn" ? <Info size={13} strokeWidth={2.2} /> : <Minus size={13} strokeWidth={2.4} />}
      </span>
      <div className="account-summary-body">
        <p className="account-row-title">{title}</p>
        <p className="account-hint">{children}</p>
      </div>
      {channels.length > 0 && (
        <span className="account-summary-channels">
          {channels.map((channel) => (
            <span key={channel} className="account-pill account-pill-quiet">
              {t(channel === "push" ? "account.notif.colPush" : "account.notif.colEmail")}
            </span>
          ))}
        </span>
      )}
    </li>
  );
}

export default function AccountNotificationsTab({ page }) {
  const { t } = useI18n();
  const { f, notifications, followedClubsCount, fantasyCount = 0 } = page;
  const { prefs, devicePush, effective, setChannel, setDevicePush } = notifications;
  const pushLabel = t("account.notif.colPush");
  const emailLabel = t("account.notif.colEmail");

  const fantasySummary = () => {
    switch (effective.fantasyDeadline) {
      case "no_fantasy":
        return (
          <>
            {t("account.notif.receiveFantasyNoLeague")}{" "}
            <a href="#fantasy" className="account-link-accent">
              {t("account.notif.linkFantasyLink")}
            </a>
          </>
        );
      case "push_and_email":
        return t("account.notif.receiveFantasyBoth");
      case "push":
        return t("account.notif.receiveFantasyPush");
      case "email":
        return t("account.notif.receiveFantasyEmail");
      case "push_needs_device":
        return t("account.notif.receiveFantasyPushNeedsDevice");
      default:
        return t("account.notif.receiveFantasyOff");
    }
  };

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
      <div className="account-note" role="note">
        <Info size={15} strokeWidth={1.8} aria-hidden="true" />
        <p>{t("account.notif.rolloutNotice")}</p>
      </div>

      {/* PUSH ON THIS DEVICE */}
      <div className="account-card account-device-card" data-on={devicePush ? "true" : undefined}>
        <div className="account-row">
          <IconTile icon={devicePush ? BellRing : Bell} tone={devicePush ? "accent" : undefined} />
          <div className="account-row-body">
            <h2 id="account-sec-notif" className="account-row-title">
              {t("account.notif.devicePushTitle")}
            </h2>
            <p className="account-hint">{t("account.notif.devicePushSubtitle")}</p>
          </div>
          <ToggleSwitch
            id="account-device-push"
            checked={devicePush}
            onChange={setDevicePush}
            label={t("account.notif.devicePushTitle")}
          />
        </div>
      </div>

      {/* WHAT YOU GET NOTIFIED ABOUT */}
      <div className="account-card">
        <div className="account-matrix" role="table" aria-label={t("account.notif.matrixTitle")}>
          <div className="account-matrix-row account-matrix-head" role="row">
            <div role="columnheader" className="account-matrix-title">
              <h3>{t("account.notif.matrixTitle")}</h3>
            </div>
            <div role="columnheader" className="account-matrix-col">
              {pushLabel}
            </div>
            <div role="columnheader" className="account-matrix-col">
              {emailLabel}
            </div>
          </div>

          <div className="account-matrix-row" role="row">
            <div role="cell" className="account-matrix-desc">
              <p className="account-row-title">{t("account.notif.matchReportsTitle")}</p>
              <p className="account-hint">{t("account.notif.matchReportsDesc")}</p>
              <p className="account-matrix-meta" data-empty={followedClubsCount > 0 ? undefined : "true"}>
                {followedClubsCount > 0
                  ? t(pluralKey("account.notif.followingClubs", followedClubsCount), { count: followedClubsCount })
                  : t("account.notif.followClubHint")}
              </p>
            </div>
            <div role="cell" className="account-matrix-col">
              <ToggleSwitch
                checked={prefs.matchReports.push}
                onChange={(value) => setChannel("matchReports", "push", value)}
                label={`${t("account.notif.matchReportsTitle")} — ${pushLabel}`}
              />
            </div>
            <div role="cell" className="account-matrix-col">
              <ToggleSwitch
                checked={prefs.matchReports.email}
                onChange={(value) => setChannel("matchReports", "email", value)}
                label={`${t("account.notif.matchReportsTitle")} — ${emailLabel}`}
              />
            </div>
          </div>

          <div className="account-matrix-row" role="row">
            <div role="cell" className="account-matrix-desc">
              <p className="account-row-title">{t("account.notif.fantasyTitle")}</p>
              <p className="account-hint">{t("account.notif.fantasyDesc")}</p>
              <p className="account-matrix-meta" data-empty={fantasyCount > 0 ? undefined : "true"}>
                {fantasyCount > 0
                  ? t(pluralKey("account.notif.linkedFantasy", fantasyCount), { count: fantasyCount })
                  : t("account.notif.linkFantasyHint")}
              </p>
            </div>
            <div role="cell" className="account-matrix-col">
              <ToggleSwitch
                checked={Boolean(prefs.fantasyDeadline?.push)}
                onChange={(value) => setChannel("fantasyDeadline", "push", value)}
                label={`${t("account.notif.fantasyTitle")} — ${pushLabel}`}
              />
            </div>
            <div role="cell" className="account-matrix-col">
              <ToggleSwitch
                checked={Boolean(prefs.fantasyDeadline?.email)}
                onChange={(value) => setChannel("fantasyDeadline", "email", value)}
                label={`${t("account.notif.fantasyTitle")} — ${emailLabel}`}
              />
            </div>
          </div>

          <div className="account-matrix-row" role="row">
            <div role="cell" className="account-matrix-desc">
              <p className="account-row-title">{t("account.notif.newsletterTitle")}</p>
              <p className="account-hint">{t("account.notif.newsletterDesc")}</p>
            </div>
            <div role="cell" className="account-matrix-col">
              <span className="account-dash" aria-hidden="true">
                —
              </span>
            </div>
            <div role="cell" className="account-matrix-col">
              <ToggleSwitch
                checked={prefs.newsletter.email}
                onChange={(value) => setChannel("newsletter", "email", value)}
                label={`${t("account.notif.newsletterTitle")} — ${emailLabel}`}
              />
            </div>
          </div>
        </div>
      </div>

      {/* WHAT YOU'LL ACTUALLY RECEIVE */}
      <div className="account-card account-summary-card">
        <div className="account-card-head">
          <div>
            <h3>{t("account.notif.summaryTitle")}</h3>
            <p className="account-hint">{t("account.notif.summaryLede")}</p>
          </div>
          <span className="account-dot is-ok is-live" aria-hidden="true" />
        </div>
        <ul className="account-summary" aria-live="polite">
          <SummaryRow
            t={t}
            title={t("account.notif.matchReportsTitle")}
            tone={MATCH_TONE[effective.matchReports] || "off"}
            channels={MATCH_CHANNELS[effective.matchReports] || []}
          >
            {matchReportSummary()}
          </SummaryRow>
          <SummaryRow
            t={t}
            title={t("account.notif.fantasyTitle")}
            tone={MATCH_TONE[effective.fantasyDeadline] || "off"}
            channels={MATCH_CHANNELS[effective.fantasyDeadline] || []}
          >
            {fantasySummary()}
          </SummaryRow>
          <SummaryRow
            t={t}
            title={t("account.notif.newsletterTitle")}
            tone={effective.newsletter === "email" ? "on" : "off"}
            channels={effective.newsletter === "email" ? ["email"] : []}
          >
            {effective.newsletter === "email"
              ? t("account.notif.receiveNewsletterEmail")
              : t("account.notif.receiveNewsletterOff")}
          </SummaryRow>
        </ul>
      </div>

      <p className="account-footnote">
        <ShieldCheck size={14} strokeWidth={1.8} aria-hidden="true" />
        <span>{t("account.notif.transactionalFootnote")}</span>
      </p>
    </section>
  );
}
