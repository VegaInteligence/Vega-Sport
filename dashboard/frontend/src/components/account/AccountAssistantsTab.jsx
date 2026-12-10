"use client";
// AI assistants tab of /compte (#assistants): the Claude & ChatGPT MCP connectors (coming soon / ready seam), the
// Vega Sport tools by plan (Free / Plus / Pro, the reader's plan marked), and copyable starter prompts.
import { useEffect, useRef, useState } from "react";
import { Check, Copy, Minus } from "lucide-react";
import { AI_CONNECTIONS, AI_STARTER_PROMPT_KEYS, AI_TOOLS_BY_PLAN } from "../../services/account-page.js";
import { AssistantMark } from "./AccountUI.jsx";
import { useI18n } from "../../i18n/I18nProvider.jsx";

const TIERS = Object.freeze(["free", "plus", "pro"]);
/** The column of the reader's plan: a founder has every tool, as Pro. */
const tierOf = (planKey) => (planKey === "founder" ? "pro" : TIERS.includes(planKey) ? planKey : "free");

export default function AccountAssistantsTab({ page }) {
  const { t } = useI18n();
  const [copiedKey, setCopiedKey] = useState("");
  const timer = useRef(0);
  const currentTier = tierOf(page?.billing?.planKey);
  const anyComingSoon = AI_CONNECTIONS.some((connector) => connector.status !== "ready");

  useEffect(() => () => window.clearTimeout(timer.current), []);

  async function copyPrompt(key, text) {
    try {
      await navigator.clipboard?.writeText(text);
      setCopiedKey(key);
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => setCopiedKey(""), 1800);
    } catch {}
  }

  return (
    <section id="assistants" className="account-grid-2 account-grid-ai" aria-labelledby="account-sec-ai">
      <div className="account-col">
        {/* CONNECTIONS */}
        <div className="account-card">
          <div className="account-card-head">
            <h2 id="account-sec-ai">{t("account.ai.connectionsTitle")}</h2>
            {anyComingSoon && <span className="account-pill account-pill-accent">{t("account.ai.comingSoon")}</span>}
          </div>
          <div className="account-rows">
            {AI_CONNECTIONS.map((connector) => {
              const ready = connector.status === "ready";
              return (
                <div key={connector.id} className="account-row account-connector" data-ready={ready ? "true" : undefined}>
                  <AssistantMark id={connector.id} />
                  <div className="account-row-body">
                    <p className="account-row-title">{connector.name}</p>
                    <p className="account-connector-status">
                      <span className="account-dot" aria-hidden="true" />
                      {t("account.ai.notConnected")}
                    </p>
                  </div>
                  <button type="button" className="account-btn-outline account-btn-sm" disabled={!ready}>
                    {t("account.ai.connectAction")}
                  </button>
                </div>
              );
            })}
          </div>
          <p className="account-card-foot account-card-foot-note account-hint">{t("account.ai.connectionsNote")}</p>
        </div>

        {/* TOOLS BY PLAN */}
        <div className="account-card">
          <div className="account-card-head">
            <h3>{t("account.ai.toolsTitle")}</h3>
          </div>
          <div className="account-table-scroll">
            <table className="account-tools-table" data-current={currentTier}>
              <thead>
                <tr>
                  <th scope="col">{t("account.ai.colTool")}</th>
                  {TIERS.map((tier) => (
                    <th key={tier} scope="col" className="account-tools-tier" data-tier={tier}>
                      <span className="account-tools-tier-name">{t(`account.plan.${tier}`)}</span>
                      {tier === currentTier && <span className="account-tools-yours">{t("account.ai.yourPlan")}</span>}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {AI_TOOLS_BY_PLAN.map((tool) => (
                  <tr key={tool.key}>
                    <th scope="row">{t(`account.ai.tool.${tool.key}`)}</th>
                    {TIERS.map((tier) => (
                      <td key={tier} className="account-tools-tier" data-tier={tier}>
                        {tool[tier] ? (
                          <span className="account-tools-yes" role="img" aria-label={t("account.ai.included")}>
                            <Check size={12} strokeWidth={2.6} aria-hidden="true" />
                          </span>
                        ) : (
                          <span className="account-tools-no" role="img" aria-label={t("account.ai.notIncluded")}>
                            <Minus size={12} strokeWidth={2} aria-hidden="true" />
                          </span>
                        )}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      {/* TRY THESE FIRST */}
      <div className="account-col account-col-sticky">
        <div className="account-card">
          <div className="account-card-head">
            <div>
              <h3>{t("account.ai.promptsTitle")}</h3>
              <p className="account-hint">{t("account.ai.promptsLede")}</p>
            </div>
          </div>
          <ul className="account-prompts">
            {AI_STARTER_PROMPT_KEYS.map((key) => {
              const promptText = t(key);
              const copied = copiedKey === key;
              return (
                <li key={key}>
                  <button
                    type="button"
                    className="account-prompt"
                    data-copied={copied ? "true" : undefined}
                    title={t("account.ai.copyAria")}
                    onClick={() => copyPrompt(key, promptText)}
                  >
                    <span className="account-prompt-text">{promptText}</span>
                    <span className="account-prompt-icon" aria-hidden="true">
                      {copied ? <Check size={14} strokeWidth={2.4} /> : <Copy size={14} strokeWidth={1.8} />}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
          <p className="account-visually-hidden" role="status" aria-live="polite">
            {copiedKey ? t("account.ai.copiedAria") : ""}
          </p>
        </div>
      </div>
    </section>
  );
}
