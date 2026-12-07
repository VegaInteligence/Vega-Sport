"use client";
// Security tab of /compte (#securite): account security (password change or the OAuth-only note, sign-in methods,
// the GDPR JSON export) beside the live active sessions (this device + sign-out, other devices + revoke).
import { Clock, Download, Fingerprint, KeyRound, Laptop, LogOut, RotateCw, Smartphone, Tablet } from "lucide-react";
import { ExportAction, PasswordAction } from "../AccountParts.jsx";
import { IconTile, SectionHead } from "./AccountUI.jsx";
import { useI18n } from "../../i18n/I18nProvider.jsx";

const DEVICE_ICONS = { mobile: Smartphone, tablet: Tablet, desktop: Laptop };
const deviceIcon = (device) => DEVICE_ICONS[device] || Laptop;

function providerLabel(provider, t) {
  if (provider === "credential") return t("account.security.methodEmailPassword");
  if (provider === "google") return "Google";
  return provider.charAt(0).toUpperCase() + provider.slice(1);
}

export default function AccountSecurityTab({ page }) {
  const { t, formatDate } = useI18n();
  const { sessions } = page;
  const currentDeviceLabel = sessions.current?.parsed?.label || t("account.security.currentDeviceFallback");
  const passwordHint =
    page.password === true
      ? t("account.security.passwordSubtitle")
      : page.password === false
        ? t("account.security.oauthOnlyNote")
        : t("account.security.passwordUnknown");

  return (
    <section id="securite" className="account-grid-2" aria-labelledby="lettre-securite">
      {/* LEFT: ACCOUNT SECURITY */}
      <div className="account-col">
        <SectionHead
          id="lettre-securite"
          title={t("account.security.sectionTitle")}
          lede={t("account.security.sectionLede")}
        />
        <div className="account-card">
          <div className="account-rows">
            <div className="account-row account-row-stack" data-busy={page.password === null ? "true" : undefined}>
              <IconTile icon={KeyRound} />
              <div className="account-row-body">
                <h3 className="account-row-title">{t("account.security.passwordTitle")}</h3>
                <p className="account-hint">{passwordHint}</p>
              </div>
              {page.password === true && <PasswordAction onChanged={sessions.refresh} />}
            </div>

            {page.providers.length > 0 && (
              <div className="account-row account-row-stack">
                <IconTile icon={Fingerprint} />
                <div className="account-row-body">
                  <h3 className="account-row-title">{t("account.security.methodsTitle")}</h3>
                  <div className="account-provider-pills">
                    {page.providers.map((provider) => (
                      <span key={provider} className="account-pill account-pill-quiet">
                        <span className="account-dot is-ok" aria-hidden="true" />
                        {providerLabel(provider, t)}
                      </span>
                    ))}
                  </div>
                </div>
              </div>
            )}

            {page.sync && (
              <div className="account-row account-row-stack account-data">
                <IconTile icon={Download} />
                <div className="account-row-body">
                  <h3 className="account-row-title">{t("account.exportData")}</h3>
                  <p className="account-hint">{t("account.security.exportSubtitle")}</p>
                </div>
                <ExportAction />
              </div>
            )}
          </div>
        </div>
      </div>

      {/* RIGHT: ACTIVE SESSIONS */}
      <div className="account-col">
        <SectionHead title={t("account.sessions.sectionTitle")} lede={t("account.sessions.sectionLede")} />
        <div className="account-card account-sessions-card">
          <div className="account-rows">
            <div className="account-row account-session is-current">
              <IconTile icon={deviceIcon(sessions.current?.parsed?.device)} tone="accent" />
              <div className="account-row-body">
                <p className="account-row-title">{currentDeviceLabel}</p>
                <p className="account-session-status">
                  <span className="account-dot is-ok is-live" aria-hidden="true" />
                  {t("account.sessions.thisDevice")}
                </p>
              </div>
              <button
                type="button"
                className="account-btn-danger-outline account-btn-sm"
                onClick={() => page.leave(false)}
                disabled={page.leaving}
              >
                <LogOut size={14} strokeWidth={1.8} aria-hidden="true" />
                <span>{t("account.signOut")}</span>
              </button>
            </div>

            {!sessions.loaded ? (
              <div className="account-empty" aria-busy="true">
                <span className="account-skeleton-line" aria-hidden="true" />
                <p className="account-hint">{t("account.sessions.loading")}</p>
              </div>
            ) : sessions.error ? (
              <div className="account-empty">
                <p className="account-hint">{t("account.sessions.loadError")}</p>
                <button type="button" className="account-btn-outline account-btn-sm" onClick={sessions.refresh}>
                  <RotateCw size={14} strokeWidth={1.8} aria-hidden="true" />
                  <span>{t("errors.retry")}</span>
                </button>
              </div>
            ) : sessions.others.length === 0 ? (
              <div className="account-empty">
                <span className="account-empty-icon" aria-hidden="true">
                  <Clock size={18} strokeWidth={1.6} />
                </span>
                <p>{t("account.sessions.noOthers")}</p>
              </div>
            ) : (
              sessions.others.map((item) => {
                const label = item.parsed?.label || t("account.sessions.unknownDevice");
                const stamp = item.updatedAt || item.createdAt;
                const formattedDate = stamp ? formatDate(stamp) : "";
                const busy = sessions.busyToken === item.token;
                return (
                  <div key={item.key} className="account-row account-session" data-busy={busy ? "true" : undefined}>
                    <IconTile icon={deviceIcon(item.parsed?.device)} />
                    <div className="account-row-body">
                      <p className="account-row-title">{label}</p>
                      {formattedDate && (
                        <p className="account-hint">{t("account.sessions.lastActive", { date: formattedDate })}</p>
                      )}
                    </div>
                    <button
                      type="button"
                      className="account-btn-outline account-btn-sm"
                      disabled={!item.token || busy || sessions.revokingAll}
                      onClick={() => sessions.revoke(item.token)}
                    >
                      {t("account.sessions.revoke")}
                    </button>
                  </div>
                );
              })
            )}
          </div>

          {(sessions.others.length > 1 || sessions.actionError) && (
            <div className="account-card-foot">
              <div className="account-card-foot-status">
                {sessions.actionError && (
                  <p className="account-error" role="alert">
                    {t("account.sessions.revokeFailed")}
                  </p>
                )}
              </div>
              {sessions.others.length > 1 && (
                <button
                  type="button"
                  className="account-btn-danger-outline account-btn-sm"
                  disabled={sessions.revokingAll}
                  onClick={sessions.revokeOthers}
                >
                  {t("account.sessions.revokeOthers")}
                </button>
              )}
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
