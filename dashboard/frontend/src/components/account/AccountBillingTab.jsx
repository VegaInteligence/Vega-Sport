"use client";
// Billing & Subscription tab of /compte (#abonnement): status banner (canceling/trialing/past_due),
// Current Subscription summary from backend/account, and Billing Management slot ready for Stripe portal.
import Link from "next/link";
import { AlertTriangle, Settings, Shield, Sparkles, Zap } from "lucide-react";
import { useI18n } from "../../i18n/I18nProvider.jsx";
import { pluralKey } from "../../i18n/engine.js";

const STATUS_TONE = Object.freeze({
  founder: "account-pill-accent",
  active: "account-pill-ok",
  granted: "account-pill-accent",
  trialing: "account-pill-warn",
  canceling: "account-pill-danger",
  past_due: "account-pill-danger",
  canceled: "account-pill-muted",
  free: "account-pill-muted",
});

export default function AccountBillingTab({ page }) {
  const { t, formatDate } = useI18n();
  const { billing } = page;
  const endDate = billing.periodEnd ? formatDate(billing.periodEnd) : "";

  const planDescriptionKey = `account.billing.planDesc.${billing.planKey}`;
  const statusLabelKey = `account.billing.status.${billing.status}`;
  const statusTone = STATUS_TONE[billing.status] || "account-pill-muted";

  return (
    <section id="abonnement" className="account-stack" aria-labelledby="account-sec-billing">
      {/* STATUS BANNER (canceling / past_due / trialing) */}
      {billing.bannerKind && (
        <div
          className={`account-banner ${billing.bannerKind === "trialing" ? "account-banner-info" : "account-banner-danger"}`}
          role="status"
        >
          <div className="account-banner-lead">
            {billing.bannerKind === "trialing" ? (
              <Sparkles size={18} strokeWidth={1.8} aria-hidden="true" />
            ) : (
              <AlertTriangle size={18} strokeWidth={1.8} aria-hidden="true" />
            )}
            <div>
              <h3 className="account-banner-title">
                {t(`account.billing.banner.${billing.bannerKind}.title`)}
              </h3>
              <p className="account-banner-copy">
                {endDate
                  ? t(`account.billing.banner.${billing.bannerKind}.copyWithDate`, { date: endDate })
                  : t(`account.billing.banner.${billing.bannerKind}.copy`)}
              </p>
            </div>
          </div>
          {billing.portalAvailable && (
            <button type="button" className="account-button">
              {t("account.billing.manageAction")}
            </button>
          )}
        </div>
      )}

      <div className="account-grid-2">
        {/* LEFT: CURRENT SUBSCRIPTION */}
        <div className="account-col">
          <div className="account-section-head">
            <h2 id="account-sec-billing">{t("account.billing.currentSection")}</h2>
          </div>
          <div className="account-card account-billing-card">
            <div className="account-billing-head">
              <div className="account-billing-plan">
                <span
                  className={`account-plan-badge ${billing.level >= 2 ? "account-plan-badge-active" : ""}`}
                  aria-hidden="true"
                >
                  <Shield size={16} strokeWidth={2} />
                </span>
                <h3>{page.plan}</h3>
              </div>
              <span className={`account-pill ${statusTone}`}>{t(statusLabelKey)}</span>
            </div>

            <p className="account-copy">{t(planDescriptionKey)}</p>

            {billing.trialDaysLeft !== null && (
              <p className="account-billing-trial">
                <Zap size={14} strokeWidth={2} aria-hidden="true" />
                <span>
                  {t(pluralKey("account.billing.trialDaysLeft", billing.trialDaysLeft), {
                    count: billing.trialDaysLeft,
                  })}
                </span>
              </p>
            )}

            {endDate && (billing.status === "active" || billing.status === "canceling") && (
              <p className="account-hint">
                {billing.status === "canceling"
                  ? t("account.billing.accessUntil", { date: endDate })
                  : t("account.billing.renewsOn", { date: endDate })}
              </p>
            )}

            {billing.isGranted && (
              <p className="account-hint">{t("account.billing.grantedNote")}</p>
            )}

            {billing.planKey === "free" && (
              <p className="account-billing-price">
                <strong>€0</strong>
                <span>{t("account.billing.perMonth")}</span>
              </p>
            )}
          </div>
        </div>

        {/* RIGHT: BILLING MANAGEMENT */}
        <div className="account-col">
          <div className="account-section-head">
            <h2>{t("account.billing.managementSection")}</h2>
          </div>
          <div className="account-card account-billing-card">
            <div className="account-row-split">
              <div>
                <h3 className="account-row-title">{t("account.billing.settingsTitle")}</h3>
                <p className="account-hint">{t("account.billing.settingsSubtitle")}</p>
              </div>
              <button
                type="button"
                className="account-btn-outline"
                disabled={!billing.portalAvailable}
                aria-describedby={!billing.portalAvailable ? "account-billing-note" : undefined}
              >
                <Settings size={15} strokeWidth={1.8} aria-hidden="true" />
                <span>{t("account.billing.manageAction")}</span>
              </button>
            </div>

            <div className="account-card-divider-block">
              <p id="account-billing-note" className="account-hint">
                {billing.portalAvailable
                  ? t("account.billing.portalReadyNote")
                  : t("account.billing.notOpenYet")}
              </p>
              <Link prefetch={false} href="/conditions-generales-de-vente" className="account-link account-terms-link">
                {t("account.billing.termsLink")}
              </Link>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
