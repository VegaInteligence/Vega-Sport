"use client";
// Profile tab of /compte: display name & email, site preferences (#parametres), Fantasy Leagues — the featured
// FPL ID and the other countries' leagues (#fantasy) —, favourites & followed competitions (#favoris), and the
// danger zone's account deletion.
import { useEffect, useId, useMemo, useState } from "react";
import Link from "next/link";
import { ArrowRight, Check, ChevronDown, CircleHelp, Globe, Lock, XCircle } from "lucide-react";
import { Media } from "../UI.jsx";
import LanguagePicker from "../LanguagePicker.jsx";
import ConsentSettingsLink from "../ConsentSettingsLink.jsx";
import { CompetitionsChoice, CountryChoice, DeleteAction, PAGES, ThemeChoice } from "../AccountParts.jsx";
import { SectionHead } from "./AccountUI.jsx";
import { FANTASY_BY_ID, orderedSecondaryFantasyProviders } from "../../services/fantasy-leagues.js";
import { localizeCountry } from "../../i18n/countries.js";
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

/** A saved / failed line under a fantasy form. */
function Feedback({ error, saved, children }) {
  if (error)
    return (
      <p className="account-error account-feedback" role="alert">
        {error}
      </p>
    );
  if (!saved) return null;
  return (
    <p className="account-done account-feedback" role="status">
      <Check size={14} strokeWidth={2.2} aria-hidden="true" />
      <span>{children}</span>
    </p>
  );
}

function FantasyProviderRow({ provider, linkedId, onSave, onRemove, lang, t }) {
  const [draft, setDraft] = useState(linkedId || "");
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  const inputId = useId();

  useEffect(() => {
    setDraft(linkedId || "");
  }, [linkedId]);

  const dirty = draft.trim() !== (linkedId || "");

  function handleSubmit(event) {
    event.preventDefault();
    setError("");
    setSaved(false);
    const result = onSave(provider.id, draft);
    if (!result.ok) {
      setError(t("account.fantasy.invalidId"));
      return;
    }
    setDraft(result.id);
    setSaved(true);
  }

  return (
    <li className="account-league" data-linked={linkedId ? "true" : undefined}>
      <span className="account-league-code" aria-hidden="true">
        {provider.country}
      </span>
      <div className="account-league-meta">
        <div className="account-league-head">
          <label htmlFor={inputId} className="account-league-name">
            {provider.shortName}
          </label>
          {linkedId ? (
            <span className="account-pill account-pill-ok">
              <Check size={12} strokeWidth={2.4} aria-hidden="true" />
              {t("account.fantasy.linkedBadge")}
            </span>
          ) : provider.syncStatus === "ready" ? (
            <span className="account-pill account-pill-accent">{t("account.fantasy.syncReadyBadge")}</span>
          ) : (
            <span className="account-pill account-pill-muted">{t("account.fantasy.syncPlannedBadge")}</span>
          )}
        </div>
        <p className="account-hint">
          {provider.name} · {provider.competition} · {localizeCountry(provider.country, lang)}
        </p>
      </div>
      <form className="account-league-form" onSubmit={handleSubmit} noValidate>
        <input
          id={inputId}
          type="text"
          className="account-input account-input-sm"
          value={draft}
          onChange={(event) => {
            setDraft(event.target.value);
            setError("");
            setSaved(false);
          }}
          placeholder={t("account.fantasy.teamPlaceholder", { example: provider.placeholder })}
          aria-invalid={error ? "true" : undefined}
          autoComplete="off"
          spellCheck="false"
        />
        <button type="submit" className="account-btn-outline account-btn-sm" disabled={!draft.trim() || !dirty}>
          {t("account.save")}
        </button>
        {linkedId && (
          <button
            type="button"
            className="account-btn-ghost account-btn-sm"
            onClick={() => {
              onRemove(provider.id);
              setDraft("");
              setError("");
              setSaved(false);
            }}
          >
            {t("account.fantasy.disconnect")}
          </button>
        )}
      </form>
      <Feedback error={error} saved={saved}>
        {t("account.fantasy.savedStatus")}
      </Feedback>
    </li>
  );
}

export default function AccountProfileTab({ page, onSelectTab }) {
  const { lang, t } = useI18n();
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

  // The featured FPL ID, then the other countries' leagues behind a disclosure.
  const fpl = FANTASY_BY_ID.fpl;
  const linkedFpl = page.fantasy.links.fpl || "";
  const [fplDraft, setFplDraft] = useState(linkedFpl);
  const [fplError, setFplError] = useState("");
  const [fplSaved, setFplSaved] = useState(false);
  const [fplHelpOpen, setFplHelpOpen] = useState(false);
  const [otherLeaguesOpen, setOtherLeaguesOpen] = useState(false);

  useEffect(() => {
    setFplDraft(linkedFpl);
  }, [linkedFpl]);

  const secondaryProviders = useMemo(
    () => orderedSecondaryFantasyProviders({ country: f.preferences.homeCountry || "", lang }),
    [f.preferences.homeCountry, lang],
  );
  const linkedSecondaryCount = secondaryProviders.filter((p) => Boolean(page.fantasy.links[p.id])).length;

  function submitFpl(event) {
    event.preventDefault();
    setFplError("");
    setFplSaved(false);
    const result = page.fantasy.saveLink("fpl", fplDraft);
    if (!result.ok) {
      setFplError(t("account.fantasy.fplInvalid"));
      return;
    }
    setFplDraft(result.id);
    setFplSaved(true);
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

      {/* FANTASY LEAGUES (FPL ID + multi-country) */}
      <section id="fantasy" className="account-section" aria-labelledby="account-sec-fantasy">
        <SectionHead
          id="account-sec-fantasy"
          title={t("account.fantasy.sectionTitle")}
          lede={t("account.fantasy.sectionLede")}
        />
        <div className="account-card">
          <div className="account-rows">
            <div className="account-field-row account-field-row-top">
              <div className="account-field-meta">
                <div className="account-fantasy-title">
                  <span className="account-league-code is-featured" aria-hidden="true">
                    {fpl.country}
                  </span>
                  <label htmlFor="account-fpl-id" className="account-field-label">
                    {t("account.fantasy.fplTitle")}
                  </label>
                  {linkedFpl && (
                    <span className="account-pill account-pill-ok">
                      <Check size={12} strokeWidth={2.4} aria-hidden="true" />#{linkedFpl}
                    </span>
                  )}
                </div>
                <p className="account-hint">{t("account.fantasy.fplSubtitle")}</p>
              </div>
              <div className="account-field-control account-fantasy-control">
                <p className="account-copy">{t("account.fantasy.fplDescription")}</p>
                <form className="account-inline-form" onSubmit={submitFpl} noValidate>
                  <input
                    id="account-fpl-id"
                    name="fplId"
                    type="text"
                    inputMode="numeric"
                    className="account-input"
                    value={fplDraft}
                    placeholder={t("account.fantasy.fplPlaceholder", { example: fpl.placeholder })}
                    aria-invalid={fplError ? "true" : undefined}
                    autoComplete="off"
                    spellCheck="false"
                    onChange={(event) => {
                      setFplDraft(event.target.value);
                      setFplError("");
                      setFplSaved(false);
                    }}
                  />
                  <button
                    type="submit"
                    className="account-button"
                    disabled={!fplDraft.trim() || fplDraft.trim() === linkedFpl}
                  >
                    {t("account.fantasy.syncAction")}
                  </button>
                  {linkedFpl && (
                    <button
                      type="button"
                      className="account-btn-ghost"
                      onClick={() => {
                        page.fantasy.removeLink("fpl");
                        setFplDraft("");
                        setFplError("");
                        setFplSaved(false);
                      }}
                    >
                      {t("account.fantasy.disconnect")}
                    </button>
                  )}
                </form>
                <Feedback error={fplError} saved={fplSaved}>
                  {t("account.fantasy.fplSaved", { id: linkedFpl })}
                </Feedback>
                <button
                  type="button"
                  className="account-help-trigger"
                  aria-expanded={fplHelpOpen}
                  aria-controls="account-fpl-help"
                  onClick={() => setFplHelpOpen((open) => !open)}
                >
                  <CircleHelp size={14} strokeWidth={1.8} aria-hidden="true" />
                  <span>{t("account.fantasy.findIdQuestion")}</span>
                </button>
                {fplHelpOpen && (
                  <p id="account-fpl-help" className="account-help-box">
                    {t("account.fantasy.findIdAnswer")}
                  </p>
                )}
              </div>
            </div>

            <div className="account-disclosure" data-open={otherLeaguesOpen ? "true" : undefined}>
              <button
                type="button"
                className="account-disclosure-toggle"
                aria-expanded={otherLeaguesOpen}
                aria-controls="account-other-leagues"
                onClick={() => setOtherLeaguesOpen((open) => !open)}
              >
                <span className="account-disclosure-label">
                  <Globe size={16} strokeWidth={1.7} aria-hidden="true" />
                  <span>{t("account.fantasy.otherLeaguesTitle")}</span>
                  {linkedSecondaryCount > 0 && (
                    <span className="account-pill account-pill-ok">{linkedSecondaryCount}</span>
                  )}
                </span>
                <span className="account-disclosure-side">
                  <span className="account-hint">{t("account.fantasy.otherLeaguesHint")}</span>
                  <ChevronDown className="account-chevron" size={16} strokeWidth={1.8} aria-hidden="true" />
                </span>
              </button>
              {otherLeaguesOpen && (
                <ul id="account-other-leagues" className="account-league-list">
                  {secondaryProviders.map((provider) => (
                    <FantasyProviderRow
                      key={provider.id}
                      provider={provider}
                      linkedId={page.fantasy.links[provider.id] || ""}
                      onSave={page.fantasy.saveLink}
                      onRemove={page.fantasy.removeLink}
                      lang={lang}
                      t={t}
                    />
                  ))}
                </ul>
              )}
            </div>
          </div>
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
