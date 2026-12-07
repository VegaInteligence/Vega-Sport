"use client";
// Profile tab of /compte: display name & email, site preferences (#parametres), Fantasy Leagues — the featured
// FPL ID and the other countries' leagues (#fantasy) —, favourites & followed competitions (#favoris), and the
// danger zone's account deletion.
import { useEffect, useState } from "react";
import Link from "next/link";
import { ArrowRight, Check, Lock, XCircle } from "lucide-react";
import { Media } from "../UI.jsx";
import LanguagePicker from "../LanguagePicker.jsx";
import ConsentSettingsLink from "../ConsentSettingsLink.jsx";
import { CompetitionsChoice, CountryChoice, DeleteAction, PAGES, ThemeChoice } from "../AccountParts.jsx";
import { SectionHead } from "./AccountUI.jsx";
import { localizeAuthError } from "../../i18n/domain.js";
import { pluralKey } from "../../i18n/engine.js";
import { useI18n } from "../../i18n/I18nProvider.jsx";

function Favourite({ entry, href }) {
  return (
    <li>
      <Link href={href} prefetch={false}>
        <Media name={entry.name} url={entry.imageUrl} kind={entry.kind === "players" ? "player" : "club"} size={28} />
        <span>{entry.name}</span>
      </Link>
    </li>
  );
}

export default function AccountProfileTab({ page, onSelectTab }) {
  const { t } = useI18n();
  const { f, groups, competitions } = page;
  const empty = !groups.length;

  // Editable display name (Better Auth updateUser).
  const [displayName, setDisplayName] = useState(page.name || "");
  const [nameBusy, setNameBusy] = useState(false);
  const [nameSaved, setNameSaved] = useState(false);
  const [nameError, setNameError] = useState("");

  useEffect(() => {
    setDisplayName(page.name || "");
  }, [page.name]);

  const nameDirty = displayName.trim() !== (page.name || "").trim();

  async function submitName(event) {
    event.preventDefault();
    if (!nameDirty || nameBusy) return;
    setNameBusy(true);
    setNameError("");
    setNameSaved(false);
    const out = await page.saveName(displayName);
    setNameBusy(false);
    if (out.ok) {
      setDisplayName(out.name);
      setNameSaved(true);
    } else {
      setNameError(localizeAuthError(out.error, t) || t("account.profile.nameSaveFailed"));
    }
  }

  const groupTitle = (group) =>
    group.kind === "clubs"
      ? t("nav.clubs")
      : group.kind === "players"
        ? t("nav.players")
        : group.kind === "nations"
          ? t("nav.nations")
          : group.label;

  return (
    <div className="account-stack">
      {/* PROFILE INFORMATION */}
      <section className="account-section" aria-labelledby="account-sec-profile">
        <SectionHead
          id="account-sec-profile"
          title={t("account.profile.sectionTitle")}
          lede={t("account.profile.sectionLede")}
        />
        <form className="account-card" onSubmit={submitName}>
          <div className="account-rows">
            <div className="account-field-row">
              <div className="account-field-meta">
                <label htmlFor="account-display-name" className="account-field-label">
                  {t("account.profile.nameLabel")}
                </label>
                <p className="account-hint">{t("account.profile.nameHint")}</p>
              </div>
              <div className="account-field-control">
                <input
                  id="account-display-name"
                  name="displayName"
                  type="text"
                  className="account-input"
                  maxLength={80}
                  autoComplete="name"
                  value={displayName}
                  placeholder={t("account.profile.namePlaceholder")}
                  onChange={(event) => {
                    setDisplayName(event.target.value);
                    setNameSaved(false);
                    setNameError("");
                  }}
                />
              </div>
            </div>

            <div className="account-field-row">
              <div className="account-field-meta">
                <label htmlFor="account-email-readonly" className="account-field-label">
                  {t("account.profile.emailLabel")}
                </label>
                <p className="account-hint">{t("account.profile.emailHint")}</p>
              </div>
              <div className="account-field-control">
                <span className="account-input-wrap">
                  <input
                    id="account-email-readonly"
                    type="email"
                    className="account-input account-input-readonly"
                    value={page.email}
                    readOnly
                    aria-readonly="true"
                  />
                  <Lock className="account-input-icon" size={14} strokeWidth={1.8} aria-hidden="true" />
                </span>
              </div>
            </div>
          </div>

          <div className="account-card-foot">
            <div className="account-card-foot-status" aria-live="polite">
              {nameError && (
                <p className="account-error" role="alert">
                  {nameError}
                </p>
              )}
              {nameSaved && !nameError && (
                <p className="account-done" role="status">
                  <Check size={14} strokeWidth={2.2} aria-hidden="true" />
                  <span>{t("account.profile.nameSaved")}</span>
                </p>
              )}
            </div>
            <button type="submit" className="account-button" disabled={!nameDirty || nameBusy} data-busy={nameBusy || undefined}>
              {t("account.profile.saveChanges")}
            </button>
          </div>
        </form>
      </section>

      {/* SITE PREFERENCES (#parametres) */}
      <section id="parametres" className="account-section" aria-labelledby="lettre-parametres">
        <SectionHead id="lettre-parametres" title={t("account.settings")} lede={t("account.settingsLede")} />
        <div className="account-card">
          <dl className="account-rows account-pref-rows">
            <div className="account-field-row">
              <dt className="account-field-meta">
                <span className="account-field-label">{t("account.theme")}</span>
                <p className="account-hint">{t("account.profile.themeHint")}</p>
              </dt>
              <dd className="account-field-control">
                <ThemeChoice page={page} />
              </dd>
            </div>
            <div className="account-field-row">
              <dt className="account-field-meta">
                <span className="account-field-label">{t("account.language")}</span>
                <p className="account-hint">{t("account.profile.languageHint")}</p>
              </dt>
              <dd className="account-field-control account-language">
                <LanguagePicker variant="account" id="account-language" />
              </dd>
            </div>
            <div className="account-field-row">
              <dt className="account-field-meta">
                <span className="account-field-label">{t("account.country")}</span>
                <p className="account-hint">{t("account.profile.countryHint")}</p>
              </dt>
              <dd className="account-field-control">
                <CountryChoice page={page} />
              </dd>
            </div>
            <div className="account-field-row">
              <dt className="account-field-meta">
                <span className="account-field-label">{t("footer.cookies")}</span>
                <p className="account-hint">{t("account.profile.cookiesHint")}</p>
              </dt>
              <dd className="account-field-control">
                <ConsentSettingsLink className="account-btn-outline account-btn-sm" />
              </dd>
            </div>
          </dl>
        </div>
      </section>

      {/* FAVOURITES & COMPETITIONS (#favoris) */}
      <section id="favoris" className="account-section" aria-labelledby="lettre-favoris">
        <SectionHead id="lettre-favoris" title={t("account.favourites")} lede={t("account.favouritesLede")} />
        <div className="account-card account-favs-card">
          {groups.map((group) => (
            <div className="lettre-group" key={group.kind}>
              <h3>
                <span>{groupTitle(group)}</span>
                <span className="lettre-count">{group.entries.length + group.more}</span>
              </h3>
              <ul className="account-favourites lettre-names">
                {group.entries.map((entry) => (
                  <Favourite
                    key={`${entry.kind}:${entry.id}`}
                    entry={entry}
                    href={f.href(PAGES[entry.kind], { id: entry.id })}
                  />
                ))}
              </ul>
              {group.more > 0 && (
                <button className="account-btn-ghost account-btn-sm lettre-more" type="button" onClick={() => page.showAll(group.kind)}>
                  {t(pluralKey("account.showMore", group.more), { count: group.more })}
                </button>
              )}
            </div>
          ))}
          {empty && (
            <p className="lettre-empty">
              <span>{t("account.noFavourites")}</span>{" "}
              <Link prefetch={false} className="account-chip-link" href={f.href("/clubs/")}>
                {t("nav.clubs")}
              </Link>{" "}
              <Link prefetch={false} className="account-chip-link" href={f.href("/joueurs/")}>
                {t("nav.players")}
              </Link>{" "}
              <Link prefetch={false} className="account-chip-link" href={f.href("/nations/")}>
                {t("nav.nations")}
              </Link>
            </p>
          )}
          <div className="lettre-group">
            <h3>
              <span>{t("account.competitions")}</span>
              <CompetitionsChoice page={page} />
            </h3>
            {competitions.length ? (
              <ul className="lettre-names">
                {competitions.map((competition) => (
                  <li key={competition.id}>
                    <span>
                      <Media name={competition.name} url={competition.imageUrl} kind="club" size={28} />
                      <span>{competition.name}</span>
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="lettre-quiet">{t("account.allCompetitions")}</p>
            )}
          </div>
        </div>
      </section>

      {/* DANGER ZONE — only with the account API (W2). */}
      {page.sync && (
        <section className="account-section account-danger" aria-labelledby="account-sec-danger">
          <SectionHead
            id="account-sec-danger"
            tone="danger"
            title={t("account.danger.sectionTitle")}
            lede={t("account.danger.sectionSubtitle")}
          />
          <div className="account-card account-danger-card account-data">
            <div className="account-danger-body">
              <div className="account-danger-head">
                <h3>{t("account.danger.confirmHeading")}</h3>
                {page.billing.hasActiveSubscription && (
                  <span className="account-pill account-pill-danger">
                    <XCircle size={12} strokeWidth={2.2} aria-hidden="true" />
                    <span>{t("account.danger.activeSubscriptionBadge")}</span>
                  </span>
                )}
              </div>
              <p className="account-copy">
                {page.billing.hasActiveSubscription
                  ? t("account.danger.activeSubscriptionCopy")
                  : t("account.danger.description")}
              </p>
              {page.billing.hasActiveSubscription && (
                <button type="button" className="account-text-action" onClick={() => onSelectTab?.("billing")}>
                  <span>{t("account.danger.goToBilling")}</span>
                  <ArrowRight size={14} strokeWidth={1.8} aria-hidden="true" />
                </button>
              )}
            </div>
            <DeleteAction page={page} />
          </div>
        </section>
      )}
    </div>
  );
}
