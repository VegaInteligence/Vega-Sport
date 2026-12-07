"use client";
// Billing & Subscription tab of /compte (#abonnement): the status banner (canceling / past due / trialing), the
// current subscription read from GET /api/account/billing, and the billing management card ready for the Stripe
// customer portal, with the terms of sale.
import Link from "next/link";
import {
  ArrowUpRight,
  BadgeCheck,
  CalendarClock,
  Crown,
  Gem,
  Settings2,
  ShieldCheck,
  Sparkles,
  TriangleAlert,
  Zap,
} from "lucide-react";
import { IconTile, SectionHead } from "./AccountUI.jsx";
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

const PLAN_ICON = Object.freeze({ free: ShieldCheck, plus: Gem, pro: Sparkles, founder: Crown });

export default function AccountBillingTab({ page }) {
  const { t, formatDate, formatNumber } = useI18n();
  const { billing } = page;
  const endDate = billing.periodEnd ? formatDate(billing.periodEnd) : "";
  const statusTone = STATUS_TONE[billing.status] || "account-pill-muted";
  const PlanIcon = PLAN_ICON[billing.planKey] || ShieldCheck;
  const bannerTone = billing.bannerKind === "trialing" ? "info" : "danger";
  const renewal =
    endDate && (billing.status === "active" || billing.status === "canceling")
      ? billing.status === "canceling"
        ? t("account.billing.accessUntil", { date: endDate })
        : t("account.billing.renewsOn", { date: endDate })
      : "";

  return (
    <section id="abonnement" className="account-stack" aria-labelledby="account-sec-billing">
      {billing.bannerKind && (
        <div className={`account-banner is-${bannerTone}`} role="status">
          <span className="account-banner-icon" aria-hidden="true">
            {bannerTone === "info" ? (
              <Sparkles size={17} strokeWidth={1.8} />
            ) : (
              <TriangleAlert size={17} strokeWidth={1.8} />
            )}
          </span>
          <div className="account-banner-body">
            <h3 className="account-banner-title">{t(`account.billing.banner.${billing.bannerKind}.title`)}</h3>
            <p className="account-banner-copy">
              {endDate
                ? t(`account.billing.banner.${billing.bannerKind}.copyWithDate`, { date: endDate })
                : t(`account.billing.banner.${billing.bannerKind}.copy`)}
            </p>
          </div>
          {billing.portalAvailable && (
            <button type="button" className="account-button account-button-sm">
              {t("account.billing.manageAction")}
            </button>
          )}
        </div>
      )}

      <div className="account-grid-2">
        {/* CURRENT SUBSCRIPTION */}
        <div className="account-col">
          <SectionHead id="account-sec-billing" title={t("account.billing.currentSection")} />
          <div
            className="account-card account-plan-card"
            data-plan={billing.planKey}
            aria-busy={page.billingLoading ? "true" : undefined}
          >
            <div className="account-plan-top">
              <span className="account-plan-badge" aria-hidden="true">
                <PlanIcon size={18} strokeWidth={1.7} />
              </span>
              <span className={`account-pill ${statusTone}`}>{t(`account.billing.status.${billing.status}`)}</span>
            </div>

            <div className="account-plan-body">
              <h3 className="account-plan-name">{page.plan}</h3>
              <p className="account-copy">{t(`account.billing.planDesc.${billing.planKey}`)}</p>
            </div>

            {(billing.trialDaysLeft !== null || renewal || billing.isGranted) && (
              <ul className="account-plan-facts">
                {billing.trialDaysLeft !== null && (
                  <li className="is-warn">
                    <Zap size={14} strokeWidth={2} aria-hidden="true" />
                    <span>
                      {t(pluralKey("account.billing.trialDaysLeft", billing.trialDaysLeft), {
                        count: billing.trialDaysLeft,
                      })}
                    </span>
                  </li>
                )}
                {renewal && (
                  <li>
                    <CalendarClock size={14} strokeWidth={1.8} aria-hidden="true" />
                    <span>{renewal}</span>
                  </li>
                )}
                {billing.isGranted && (
                  <li>
                    <BadgeCheck size={14} strokeWidth={1.8} aria-hidden="true" />
                    <span>{t("account.billing.grantedNote")}</span>
                  </li>
                )}
              </ul>
            )}

            {billing.planKey === "free" && (
              <p className="account-plan-price">
                <strong>{formatNumber(0, { style: "currency", currency: "EUR", maximumFractionDigits: 0 })}</strong>
                <span>{t("account.billing.perMonth")}</span>
              </p>
            )}
          </div>
        </div>

        {/* BILLING MANAGEMENT */}
        <div className="account-col">
          <SectionHead title={t("account.billing.managementSection")} />
          <div className="account-card">
            <div className="account-rows">
              <div className="account-row account-row-stack">
                <IconTile icon={Settings2} />
                <div className="account-row-body">
                  <h3 className="account-row-title">{t("account.billing.settingsTitle")}</h3>
                  <p className="account-hint">{t("account.billing.settingsSubtitle")}</p>
                </div>
                <button
                  type="button"
                  className="account-btn-outline account-btn-sm"
                  disabled={!billing.portalAvailable}
                  aria-describedby="account-billing-note"
                >
                  <span>{t("account.billing.manageAction")}</span>
                  <ArrowUpRight size={14} strokeWidth={1.8} aria-hidden="true" />
                </button>
              </div>
            </div>
            <div className="account-card-foot account-card-foot-note">
              <p id="account-billing-note" className="account-hint">
                {billing.portalAvailable ? t("account.billing.portalReadyNote") : t("account.billing.notOpenYet")}
              </p>
              <Link prefetch={false} href="/conditions-generales-de-vente" className="account-text-action">
                <span>{t("account.billing.termsLink")}</span>
                <ArrowUpRight size={14} strokeWidth={1.8} aria-hidden="true" />
              </Link>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
