"use client";
// /compte tabbed account settings shell: monogram hero header, horizontal tab bar
// (Profile, Security, Billing & Subscription, Notifications, AI assistants) with full
// keyboard & #hash anchor support, hosting the modular tab panels.
import { useRef } from "react";
import { Bell, Bot, CreditCard, Lock, User } from "lucide-react";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { accountInitial } from "../services/account-summary.js";
import { ACCOUNT_TABS } from "../services/account-page.js";
import { SignOutButton, SyncNote, UnsavedNotice, useAccountTabs } from "./AccountParts.jsx";
import AccountProfileTab from "./account/AccountProfileTab.jsx";
import AccountSecurityTab from "./account/AccountSecurityTab.jsx";
import AccountBillingTab from "./account/AccountBillingTab.jsx";
import AccountNotificationsTab from "./account/AccountNotificationsTab.jsx";
import AccountAssistantsTab from "./account/AccountAssistantsTab.jsx";

const TAB_META = Object.freeze({
  profile: { Icon: User, labelKey: "account.tab.profile" },
  security: { Icon: Lock, labelKey: "account.tab.security" },
  billing: { Icon: CreditCard, labelKey: "account.tab.billing" },
  notifications: { Icon: Bell, labelKey: "account.tab.notifications" },
  assistants: { Icon: Bot, labelKey: "account.tab.assistants" },
});

export default function AccountLetter({ page }) {
  const { t } = useI18n();
  const { activeTab, selectTab } = useAccountTabs(page.ready);
  const tabRefs = useRef({});
  const monogram = accountInitial(page.user);

  function handleTabKeyDown(event, index) {
    if (event.key !== "ArrowRight" && event.key !== "ArrowLeft" && event.key !== "Home" && event.key !== "End") {
      return;
    }
    event.preventDefault();
    const count = ACCOUNT_TABS.length;
    const nextIndex =
      event.key === "Home"
        ? 0
        : event.key === "End"
          ? count - 1
          : event.key === "ArrowRight"
            ? (index + 1) % count
            : (index - 1 + count) % count;
    const nextTab = ACCOUNT_TABS[nextIndex];
    selectTab(nextTab.id);
    tabRefs.current[nextTab.id]?.focus();
  }

  return (
    <div className="account account-lettre account-shell">
      <header className="account-hero account-header">
        <div className="account-header-top">
          <div className="account-header-identity">
            <span className="account-avatar" aria-hidden="true">
              {monogram}
            </span>
            <div>
              <h1 className="lettre-title account-heading">
                {t("account.title")}
                <span className="brand-dot" aria-hidden="true" />
              </h1>
              <p className="account-subtitle">{t("account.subtitle")}</p>
            </div>
          </div>
          <div className="lettre-who account-header-meta">
            <span className="lettre-address">{page.email}</span>
            <span className="lettre-plan account-pill account-pill-muted">{page.plan}</span>
            <SignOutButton page={page} className="lettre-signout" />
          </div>
        </div>
        <SyncNote page={page} />
        <UnsavedNotice page={page} />
      </header>

      <div className="account-tabs-wrap">
        <div className="account-tabs" role="tablist" aria-label={t("account.tabsAria")}>
          {ACCOUNT_TABS.map((tab, index) => {
            const { Icon, labelKey } = TAB_META[tab.id];
            const selected = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                ref={(el) => {
                  tabRefs.current[tab.id] = el;
                }}
                id={`account-tab-${tab.id}`}
                type="button"
                role="tab"
                aria-selected={selected}
                aria-controls={`account-panel-${tab.id}`}
                tabIndex={selected ? 0 : -1}
                className="account-tab"
                onClick={() => selectTab(tab.id)}
                onKeyDown={(event) => handleTabKeyDown(event, index)}
              >
                <Icon size={15} strokeWidth={1.7} aria-hidden="true" />
                <span>{t(labelKey)}</span>
              </button>
            );
          })}
        </div>
      </div>

      <div
        id={`account-panel-${activeTab}`}
        role="tabpanel"
        aria-labelledby={`account-tab-${activeTab}`}
        className="account-tabpanel"
      >
        {activeTab === "profile" && <AccountProfileTab page={page} onSelectTab={selectTab} />}
        {activeTab === "security" && <AccountSecurityTab page={page} />}
        {activeTab === "billing" && <AccountBillingTab page={page} />}
        {activeTab === "notifications" && <AccountNotificationsTab page={page} />}
        {activeTab === "assistants" && <AccountAssistantsTab />}
      </div>
    </div>
  );
}
