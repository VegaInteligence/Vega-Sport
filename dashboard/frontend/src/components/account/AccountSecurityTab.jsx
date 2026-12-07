"use client";
// Security tab of /compte (#securite): Account Security (password change, sign-in methods,
// GDPR data export) and Active Sessions (current device + revoke other devices).
import {
  Clock,
  Download,
  KeyRound,
  Laptop,
  Monitor,
  Shield,
  Smartphone,
  Tablet,
} from "lucide-react";
import { ExportAction, PasswordAction } from "../AccountParts.jsx";
import { useI18n } from "../../i18n/I18nProvider.jsx";

function DeviceIcon({ device }) {
  if (device === "mobile") return <Smartphone size={16} strokeWidth={1.7} aria-hidden="true" />;
  if (device === "tablet") return <Tablet size={16} strokeWidth={1.7} aria-hidden="true" />;
  return <Laptop size={16} strokeWidth={1.7} aria-hidden="true" />;
}

export default function AccountSecurityTab({ page }) {
  const { t, formatDate } = useI18n();
  const { sessions } = page;
  const currentDeviceLabel =
    sessions.current?.parsed?.label || t("account.security.currentDeviceFallback");

  return (
    <section id="securite" className="account-grid-2" aria-labelledby="lettre-securite">
      {/* LEFT: ACCOUNT SECURITY */}
      <div className="account-col">
        <div className="account-section-head">
          <Shield size={14} strokeWidth={1.8} aria-hidden="true" />
          <h2 id="lettre-securite">{t("account.security.sectionTitle")}</h2>
        </div>

        <div className="account-card account-security-card">
          {page.password === true ? (
            <div className="account-row-split">
              <div className="account-row-lead">
                <span className="account-row-icon" aria-hidden="true">
                  <KeyRound size={16} strokeWidth={1.7} />
                </span>
                <div>
                  <h3 className="account-row-title">{t("account.security.passwordTitle")}</h3>
                  <p className="account-hint">{t("account.security.passwordSubtitle")}</p>
                </div>
              </div>
              <PasswordAction onChanged={sessions.refresh} />
            </div>
          ) : page.password === false ? (
            <div className="account-row-split">
              <div className="account-row-lead">
                <span className="account-row-icon" aria-hidden="true">
                  <KeyRound size={16} strokeWidth={1.7} />
                </span>
                <div>
                  <h3 className="account-row-title">{t("account.security.passwordTitle")}</h3>
                  <p className="account-hint">{t("account.security.oauthOnlyNote")}</p>
                </div>
              </div>
              <span className="account-pill account-pill-muted">Google</span>
            </div>
          ) : (
            <div className="account-row-split">
              <div className="account-row-lead">
                <span className="account-row-icon" aria-hidden="true">
                  <KeyRound size={16} strokeWidth={1.7} />
                </span>
                <div>
                  <h3 className="account-row-title">{t("account.security.passwordTitle")}</h3>
                  <p className="account-hint">{t("account.security.passwordUnknown")}</p>
                </div>
              </div>
            </div>
          )}

          {page.providers.length > 0 && (
            <div className="account-card-divider-block">
              <span className="account-sublabel">{t("account.security.methodsTitle")}</span>
              <div className="account-provider-pills">
                {page.providers.map((provider) => (
                  <span key={provider} className="account-pill account-pill-muted">
                    {provider === "credential"
                      ? t("account.security.methodEmailPassword")
                      : provider === "google"
                        ? "Google"
                        : provider}
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>

        {page.sync && (
          <div className="account-card account-security-card account-data">
            <div className="account-row-split">
              <div className="account-row-lead">
                <span className="account-row-icon" aria-hidden="true">
                  <Download size={16} strokeWidth={1.7} />
                </span>
                <div>
                  <h3 className="account-row-title">{t("account.exportData")}</h3>
                  <p className="account-hint">{t("account.security.exportSubtitle")}</p>
                </div>
              </div>
              <ExportAction />
            </div>
          </div>
        )}
      </div>

      {/* RIGHT: ACTIVE SESSIONS */}
      <div className="account-col">
        <div className="account-section-head">
          <Monitor size={14} strokeWidth={1.8} aria-hidden="true" />
          <h2>{t("account.sessions.sectionTitle")}</h2>
        </div>

        <div className="account-card account-sessions-card">
          <div className="account-session-row account-session-current">
            <div className="account-session-meta">
              <span className="account-row-icon" aria-hidden="true">
                <DeviceIcon device={sessions.current?.parsed?.device || "desktop"} />
              </span>
              <div>
                <p className="account-session-name">{currentDeviceLabel}</p>
                <p className="account-hint">{t("account.sessions.thisDevice")}</p>
              </div>
            </div>
            <button
              type="button"
              className="account-btn-danger-outline"
              onClick={() => page.leave(false)}
              disabled={page.leaving}
            >
              {t("account.signOut")}
            </button>
          </div>

          {!sessions.loaded ? (
            <div className="account-sessions-empty">
              <p className="account-hint">{t("account.sessions.loading")}</p>
            </div>
          ) : sessions.error ? (
            <div className="account-sessions-empty">
              <p className="account-hint">{t("account.sessions.loadError")}</p>
              <button
                type="button"
                className="account-btn-outline account-btn-sm"
                onClick={sessions.refresh}
              >
                {t("errors.retry")}
              </button>
            </div>
          ) : sessions.others.length === 0 ? (
            <div className="account-sessions-empty">
              <Clock size={20} strokeWidth={1.6} aria-hidden="true" />
              <p>{t("account.sessions.noOthers")}</p>
            </div>
          ) : (
            <div className="account-sessions-list">
              {sessions.others.map((item) => {
                const label = item.parsed?.label || t("account.sessions.unknownDevice");
                const stamp = item.updatedAt || item.createdAt;
                const formattedDate = stamp ? formatDate(stamp) : "";
                return (
                  <div key={item.key} className="account-session-row">
                    <div className="account-session-meta">
                      <span className="account-row-icon" aria-hidden="true">
                        <DeviceIcon device={item.parsed?.device || "desktop"} />
                      </span>
                      <div>
                        <p className="account-session-name">{label}</p>
                        {formattedDate && (
                          <p className="account-hint">
                            {t("account.sessions.lastActive", { date: formattedDate })}
                          </p>
                        )}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="account-btn-outline account-btn-sm"
                      disabled={!item.token || sessions.busyToken === item.token || sessions.revokingAll}
                      onClick={() => sessions.revoke(item.token)}
                    >
                      {t("account.sessions.revoke")}
                    </button>
                  </div>
                );
              })}
              {sessions.others.length > 1 && (
                <div className="account-sessions-foot">
                  <button
                    type="button"
                    className="account-btn-danger-outline account-btn-sm"
                    disabled={sessions.revokingAll}
                    onClick={sessions.revokeOthers}
                  >
                    {t("account.sessions.revokeOthers")}
                  </button>
                </div>
              )}
            </div>
          )}

          {sessions.actionError && (
            <p className="account-error" role="alert">
              {t("account.sessions.revokeFailed")}
            </p>
          )}
        </div>
      </div>
    </section>
  );
}
