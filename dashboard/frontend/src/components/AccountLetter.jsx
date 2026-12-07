"use client";
// /compte tabbed account settings shell: the Garamond monogram hero (name, address, plan, sign-out), a sticky
// pill tab bar (Profile, Security, Billing & Subscription, Notifications, AI assistants) whose filled pill slides
// to the chosen tab, with full keyboard & #hash anchor support, hosting the modular tab panels.
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Bell, CreditCard, LockKeyhole, Sparkles, Trophy, UserRound } from "lucide-react";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { accountInitial } from "../services/account-summary.js";
import { ACCOUNT_TABS } from "../services/account-page.js";
import { SignOutButton, SyncNote, UnsavedNotice, useAccountTabs } from "./AccountParts.jsx";
import AccountProfileTab from "./account/AccountProfileTab.jsx";
import AccountFantasySection from "./account/AccountFantasySection.jsx";
import AccountSecurityTab from "./account/AccountSecurityTab.jsx";
import AccountBillingTab from "./account/AccountBillingTab.jsx";
import AccountNotificationsTab from "./account/AccountNotificationsTab.jsx";
import AccountAssistantsTab from "./account/AccountAssistantsTab.jsx";

const TAB_META = Object.freeze({
  profile: { Icon: UserRound, labelKey: "account.tab.profile" },
  fantasy: { Icon: Trophy, labelKey: "account.tab.fantasy" },
  security: { Icon: LockKeyhole, labelKey: "account.tab.security" },
  billing: { Icon: CreditCard, labelKey: "account.tab.billing" },
  notifications: { Icon: Bell, labelKey: "account.tab.notifications" },
  assistants: { Icon: Sparkles, labelKey: "account.tab.assistants" },
});

const useIsoLayoutEffect = typeof window === "undefined" ? useEffect : useLayoutEffect;

/** The filled pill under the chosen tab: measured from the tab, kept in place when the bar resizes. */
function useTabIndicator(listRef, tabRefs, activeTab, lang) {
  const [box, setBox] = useState(null);

  const measure = useCallback(() => {
    const tab = tabRefs.current[activeTab];
    if (!tab || !listRef.current) return;
    setBox({ left: tab.offsetLeft, width: tab.offsetWidth });
  }, [activeTab, listRef, tabRefs]);

  useIsoLayoutEffect(() => {
    measure();
  }, [measure, lang]);

  useEffect(() => {
    const list = listRef.current;
    if (!list || typeof ResizeObserver !== "function") return undefined;
    const observer = new ResizeObserver(() => measure());
    observer.observe(list);
    document.fonts?.ready?.then(() => measure()).catch(() => {});
    return () => observer.disconnect();
  }, [listRef, measure]);

  // On a phone the bar scrolls sideways: bring the chosen tab into view, centred.
  useEffect(() => {
    const list = listRef.current;
    const tab = tabRefs.current[activeTab];
    if (!list || !tab || list.scrollWidth <= list.clientWidth) return;
    const left = Math.max(0, tab.offsetLeft - (list.clientWidth - tab.offsetWidth) / 2);
    const still = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    list.scrollTo({ left, behavior: still ? "auto" : "smooth" });
  }, [activeTab, listRef, tabRefs]);

  return box;
}

export default function AccountLetter({ page }) {
  const { lang, t } = useI18n();
  const { activeTab, selectTab } = useAccountTabs(page.ready);
  const tabRefs = useRef({});
  const listRef = useRef(null);
  const indicator = useTabIndicator(listRef, tabRefs, activeTab, lang);
  const monogram = accountInitial(page.user);
  const name = (page.name || "").trim();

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
              <span>{monogram}</span>
            </span>
            <div className="account-header-copy">
              <h1 className="lettre-title account-heading">
                {t("account.title")}
                <span className="brand-dot" aria-hidden="true" />
              </h1>
              <p className="account-subtitle">{t("account.subtitle")}</p>
              <div className="lettre-who account-header-meta">
                {name && <span className="account-header-name">{name}</span>}
                <span className="lettre-address">{page.email}</span>
                <span className="lettre-plan account-pill account-pill-plan" data-level={page.billing.level}>
                  {page.plan}
                </span>
              </div>
            </div>
          </div>
          <SignOutButton page={page} className="lettre-signout" />
        </div>
        <SyncNote page={page} />
        <UnsavedNotice page={page} />
      </header>

      <div className="account-tabs-wrap" data-secondary-nav="wrap">
        <div
          ref={listRef}
          className="account-tabs"
          role="tablist"
          aria-label={t("account.tabsAria")}
          data-indicator={indicator ? "on" : undefined}
        >
          {indicator && (
            <span
              className="account-tabs-indicator"
              aria-hidden="true"
              style={{ transform: `translateX(${indicator.left}px)`, width: `${indicator.width}px` }}
            />
          )}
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
                <Icon size={15} strokeWidth={1.8} aria-hidden="true" />
                <span>{t(labelKey)}</span>
              </button>
            );
          })}
        </div>
      </div>

      <div
        key={activeTab}
        id={`account-panel-${activeTab}`}
        role="tabpanel"
        aria-labelledby={`account-tab-${activeTab}`}
        className="account-tabpanel"
      >
        {activeTab === "profile" && <AccountProfileTab page={page} onSelectTab={selectTab} />}
        {activeTab === "fantasy" && <AccountFantasySection page={page} />}
        {activeTab === "security" && <AccountSecurityTab page={page} />}
        {activeTab === "billing" && <AccountBillingTab page={page} />}
        {activeTab === "notifications" && <AccountNotificationsTab page={page} />}
        {activeTab === "assistants" && <AccountAssistantsTab page={page} />}
      </div>
    </div>
  );
}
