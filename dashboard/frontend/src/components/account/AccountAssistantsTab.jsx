"use client";
// AI Assistants tab of /compte (#assistants): MCP connections (Claude, ChatGPT),
// Vega-Sport analytics tools by plan (Free / Plus / Pro), and copyable starter prompts.
import { useState } from "react";
import { Bot, Check, Copy, Sparkles } from "lucide-react";
import {
  AI_CONNECTIONS,
  AI_STARTER_PROMPT_KEYS,
  AI_TOOLS_BY_PLAN,
} from "../../services/account-page.js";
import { useI18n } from "../../i18n/I18nProvider.jsx";

function AssistantBadgeIcon({ id }) {
  if (id === "claude") {
    return (
      <span className="account-ai-logo account-ai-logo-claude" aria-hidden="true">
        <Sparkles size={16} strokeWidth={1.8} />
      </span>
    );
  }
  return (
    <span className="account-ai-logo account-ai-logo-chatgpt" aria-hidden="true">
      <Bot size={16} strokeWidth={1.8} />
    </span>
  );
}

export default function AccountAssistantsTab() {
  const { t } = useI18n();
  const [copiedKey, setCopiedKey] = useState("");

  async function copyPrompt(key, text) {
    try {
      await navigator.clipboard?.writeText(text);
      setCopiedKey(key);
      window.setTimeout(() => {
        setCopiedKey((current) => (current === key ? "" : current));
      }, 1800);
    } catch {}
  }

  return (
    <section id="assistants" className="account-grid-2" aria-labelledby="account-sec-ai">
      {/* LEFT COLUMN: CONNECTIONS + TOOLS BY PLAN */}
      <div className="account-col">
        <div className="account-card account-list-card">
          <div className="account-card-titlebar account-card-titlebar-split">
            <h2 id="account-sec-ai">{t("account.ai.connectionsTitle")}</h2>
            <span className="account-pill account-pill-muted">{t("account.ai.comingSoon")}</span>
          </div>
          <div className="account-ai-connections">
            {AI_CONNECTIONS.map((connector) => (
              <div key={connector.id} className="account-ai-conn-row">
                <div className="account-row-lead">
                  <AssistantBadgeIcon id={connector.id} />
                  <div>
                    <p className="account-row-title">{connector.name}</p>
                    <p className="account-hint">{t("account.ai.notConnected")}</p>
                  </div>
                </div>
                <button
                  type="button"
                  className="account-btn-outline account-btn-sm"
                  disabled={connector.status !== "ready"}
                >
                  {t("account.ai.connectAction")}
                </button>
              </div>
            ))}
          </div>
          <p className="account-ai-note">{t("account.ai.connectionsNote")}</p>
        </div>

        <div className="account-card account-list-card">
          <div className="account-card-titlebar">
            <h3>{t("account.ai.toolsTitle")}</h3>
          </div>
          <table className="account-tools-table">
            <thead>
              <tr>
                <th scope="col">{t("account.ai.colTool")}</th>
                <th scope="col" className="account-tools-tier">
                  {t("account.plan.free")}
                </th>
                <th scope="col" className="account-tools-tier">
                  {t("account.plan.plus")}
                </th>
                <th scope="col" className="account-tools-tier">
                  {t("account.plan.pro")}
                </th>
              </tr>
            </thead>
            <tbody>
              {AI_TOOLS_BY_PLAN.map((tool) => (
                <tr key={tool.key}>
                  <td>{t(`account.ai.tool.${tool.key}`)}</td>
                  <td className="account-tools-tier">
                    {tool.free ? (
                      <Check size={15} strokeWidth={2} aria-label={t("account.ai.included")} />
                    ) : (
                      <span className="account-dash" aria-label={t("account.ai.notIncluded")}>
                        —
                      </span>
                    )}
                  </td>
                  <td className="account-tools-tier">
                    {tool.plus ? (
                      <Check size={15} strokeWidth={2} aria-label={t("account.ai.included")} />
                    ) : (
                      <span className="account-dash" aria-label={t("account.ai.notIncluded")}>
                        —
                      </span>
                    )}
                  </td>
                  <td className="account-tools-tier">
                    {tool.pro ? (
                      <Check size={15} strokeWidth={2} aria-label={t("account.ai.included")} />
                    ) : (
                      <span className="account-dash" aria-label={t("account.ai.notIncluded")}>
                        —
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* RIGHT COLUMN: TRY THESE FIRST */}
      <div className="account-col">
        <div className="account-card account-list-card">
          <div className="account-card-titlebar">
            <h3>{t("account.ai.promptsTitle")}</h3>
          </div>
          <ul className="account-prompt-list">
            {AI_STARTER_PROMPT_KEYS.map((key) => {
              const promptText = t(key);
              const isCopied = copiedKey === key;
              return (
                <li key={key} className="account-prompt-row">
                  <span className="account-prompt-text">{promptText}</span>
                  <button
                    type="button"
                    className={`account-copy-btn${isCopied ? " is-copied" : ""}`}
                    aria-label={isCopied ? t("account.ai.copiedAria") : t("account.ai.copyAria")}
                    onClick={() => copyPrompt(key, promptText)}
                  >
                    {isCopied ? (
                      <Check size={15} strokeWidth={2} aria-hidden="true" />
                    ) : (
                      <Copy size={15} strokeWidth={1.7} aria-hidden="true" />
                    )}
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
      </div>
    </section>
  );
}
