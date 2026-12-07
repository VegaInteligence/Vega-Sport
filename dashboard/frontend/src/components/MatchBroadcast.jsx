"use client";
/**
 * TV & streaming broadcasters for upcoming and live matches.
 *
 * Exports:
 *   - `MatchBroadcastStrip`: compact centered row for the match scoreboard header.
 *   - `MatchBroadcastCard`: dedicated card for Avant-match (`MatchPreview`) and Live (`MatchLive`).
 *
 * Both share the active country state via `useBroadcastCountry` (auto-detected / saved
 * homeCountry + inline session switcher) and render their country menu in a document.body
 * portal so `.match-scoreboard { overflow: hidden }` never clips the dropdown.
 */
import React, { useEffect, useId, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import Icon from "./Icon.jsx";
import NationalFlag from "./NationalFlag.jsx";
import { Card } from "./UI.jsx";
import useBroadcastCountry from "../hooks/useBroadcastCountry.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeCountry } from "../i18n/countries.js";
import {
  broadcastCountryFlag,
  resolveMatchBroadcasters,
} from "../services/broadcasters.js";
import s from "./MatchBroadcast.module.css";

const QUICK_COUNTRY_ORDER = ["FRA", "GBR", "USA", "ESP", "GER", "ITA", "RUS"];

function countryDisplayName(code, lang) {
  if (!code) return "";
  return localizeCountry(code, lang) || code;
}

function channelNote(channel, t) {
  if (!channel?.noteKey) return "";
  const key = `broadcast.note.${channel.noteKey}`;
  const text = t(key);
  return text === key ? "" : text;
}

function channelKindLabel(channel, t) {
  const key = `broadcast.kind.${channel?.kind || "tv"}`;
  const text = t(key);
  return text === key ? "" : text;
}

/** Inline country switcher button + viewport-clamped portal popover with channel preview. */
export function BroadcastCountryMenu({
  match,
  country,
  autoCountry,
  isOverride,
  availableCountries,
  onSelect,
  onReset,
}) {
  const { t, lang, locale } = useI18n();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [pos, setPos] = useState(null);
  const buttonRef = useRef(null);
  const popoverRef = useRef(null);
  const searchRef = useRef(null);
  const menuId = useId();

  const activeName = countryDisplayName(country, lang);
  const autoName = countryDisplayName(autoCountry, lang);
  const activeFlag = broadcastCountryFlag(country);

  const items = useMemo(() => {
    const collator = new Intl.Collator(locale, { sensitivity: "base" });
    return (availableCountries || [])
      .map((code) => {
        const res = resolveMatchBroadcasters(match, code);
        const name = countryDisplayName(code, lang);
        const preview = (res?.channels || []).map((c) => c.name).join(", ");
        return {
          code,
          name,
          flag: broadcastCountryFlag(code),
          preview,
        };
      })
      .sort((a, b) => collator.compare(a.name, b.name));
  }, [availableCountries, match, lang, locale]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return items;
    return items.filter(
      (item) =>
        item.name.toLowerCase().includes(q) ||
        item.code.toLowerCase().includes(q) ||
        item.preview.toLowerCase().includes(q),
    );
  }, [items, query]);

  useEffect(() => {
    if (!open) {
      setQuery("");
      return undefined;
    }
    const updatePosition = () => {
      const btn = buttonRef.current;
      if (!btn) return;
      const rect = btn.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      const width = Math.min(320, vw - 24);
      const estimatedHeight = Math.min(360, vh - 32);
      const left = Math.max(12, Math.min(rect.left + rect.width / 2 - width / 2, vw - width - 12));
      const spaceBelow = vh - rect.bottom - 12;
      const openAbove = spaceBelow < 220 && rect.top > spaceBelow;
      const top = openAbove
        ? Math.max(12, rect.top - Math.min(estimatedHeight, rect.top - 12) - 6)
        : Math.min(rect.bottom + 6, vh - 120);
      const maxHeight = openAbove
        ? Math.min(360, Math.max(160, rect.top - top - 6))
        : Math.min(360, Math.max(160, vh - top - 12));
      setPos({ top, left, maxHeight });
    };
    updatePosition();
    const raf = requestAnimationFrame(() => {
      searchRef.current?.focus();
    });
    const onPointer = (event) => {
      if (
        buttonRef.current?.contains(event.target) ||
        popoverRef.current?.contains(event.target)
      ) {
        return;
      }
      setOpen(false);
    };
    const onKey = (event) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      setOpen(false);
      buttonRef.current?.focus();
    };
    window.addEventListener("resize", updatePosition);
    window.addEventListener("scroll", updatePosition, true);
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener("resize", updatePosition);
      window.removeEventListener("scroll", updatePosition, true);
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const choose = (code) => {
    setOpen(false);
    if (code === null) onReset();
    else onSelect(code);
  };

  const popover =
    open && pos && typeof document !== "undefined"
      ? createPortal(
          <div
            ref={popoverRef}
            id={menuId}
            className={s.popover}
            role="dialog"
            aria-label={t("broadcast.countryListAria")}
            style={{ top: pos.top, left: pos.left, maxHeight: pos.maxHeight }}
          >
            {items.length >= 8 && (
              <div className={s.searchWrap}>
                <Icon name="search" className={s.searchIcon} />
                <input
                  ref={searchRef}
                  type="search"
                  className={s.searchInput}
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder={t("broadcast.searchCountry")}
                  aria-label={t("broadcast.searchCountry")}
                  autoComplete="off"
                  spellCheck="false"
                />
              </div>
            )}
            <div className={s.menuList} role="menu" aria-label={t("broadcast.countryListAria")}>
              {isOverride && autoCountry && !query.trim() && (
                <button
                  type="button"
                  role="menuitemradio"
                  aria-checked={false}
                  className={`${s.menuItem} ${s.menuAuto}`}
                  onClick={() => choose(null)}
                >
                  <span className={s.menuCountry}>
                    <Icon name="reset" className={s.searchIcon} />
                    <span>{t("broadcast.autoCountry", { country: autoName })}</span>
                  </span>
                </button>
              )}
              {filtered.map((item) => (
                <button
                  key={item.code}
                  type="button"
                  role="menuitemradio"
                  aria-checked={item.code === country}
                  className={s.menuItem}
                  onClick={() => choose(item.code)}
                >
                  <span className={s.menuCountry}>
                    {item.flag && (
                      <NationalFlag code={item.flag} name={item.name} className={s.flag} />
                    )}
                    <span className={s.menuCountryName}>{item.name}</span>
                  </span>
                  {item.preview && <span className={s.menuPreview}>{item.preview}</span>}
                </button>
              ))}
              {!filtered.length && (
                <p className={s.menuEmpty}>{t("broadcast.noResults")}</p>
              )}
            </div>
          </div>,
          document.body,
        )
      : null;

  return (
    <span className={s.picker}>
      <button
        ref={buttonRef}
        type="button"
        className={s.countryBtn}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={t("broadcast.changeCountryAria", { country: activeName })}
        onClick={() => setOpen((v) => !v)}
      >
        {activeFlag && (
          <NationalFlag code={activeFlag} name={activeName} className={s.flag} />
        )}
        <span>{activeName}</span>
        <Icon name="chevron" className={s.chevron} />
      </button>
      {popover}
    </span>
  );
}

/** Compact broadcaster bar rendered inside the match scoreboard for upcoming & live games. */
export function MatchBroadcastStrip({ match }) {
  const { t, lang } = useI18n();
  const { country, autoCountry, isOverride, setCountry, resetCountry } =
    useBroadcastCountry();
  const resolved = useMemo(
    () => resolveMatchBroadcasters(match, country),
    [match, country],
  );
  if (!resolved) return null;
  const countryName = countryDisplayName(resolved.country || country, lang);

  return (
    <div
      className={s.strip}
      data-match-broadcast="strip"
      data-country={resolved.country || country}
      aria-label={t("broadcast.watchIn", { country: countryName })}
    >
      <span className={s.stripLead}>
        <BroadcastCountryMenu
          match={match}
          country={resolved.country || country}
          autoCountry={autoCountry}
          isOverride={isOverride}
          availableCountries={resolved.availableCountries}
          onSelect={setCountry}
          onReset={resetCountry}
        />
      </span>
      <span className={s.stripDivider} aria-hidden="true" />
      {resolved.channels.length > 0 ? (
        <ul className={s.stripChannels}>
          {resolved.channels.map((ch) => {
            const note = channelNote(ch, t);
            const inner = (
              <>
                <i
                  className={s.dot}
                  style={{ "--ch-accent": ch.accent }}
                  aria-hidden="true"
                />
                <span>{ch.name}</span>
                {note && <span className={s.stripNote}>· {note}</span>}
              </>
            );
            return (
              <li key={ch.id}>
                {ch.url ? (
                  <a
                    href={ch.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className={s.stripChip}
                  >
                    {inner}
                  </a>
                ) : (
                  <span className={s.stripChip}>{inner}</span>
                )}
              </li>
            );
          })}
        </ul>
      ) : (
        <span className={s.stripUnavailable}>
          {t("broadcast.unavailable", { country: countryName })}
        </span>
      )}
    </div>
  );
}

/** Detailed broadcaster card rendered inside Avant-match (MatchPreview) and Live (MatchLive). */
export function MatchBroadcastCard({ match }) {
  const { t, lang } = useI18n();
  const { country, autoCountry, isOverride, setCountry, resetCountry } =
    useBroadcastCountry();
  const resolved = useMemo(
    () => resolveMatchBroadcasters(match, country),
    [match, country],
  );
  if (!resolved) return null;

  const activeCountry = resolved.country || country;
  const countryName = countryDisplayName(activeCountry, lang);
  const precisionText = resolved.precision
    ? t(`broadcast.precision.${resolved.precision}`, { country: countryName })
    : null;

  const quickCountries = QUICK_COUNTRY_ORDER.filter(
    (code) => code !== activeCountry && resolved.availableCountries.includes(code),
  ).slice(0, 5);

  return (
    <Card
      title={t("broadcast.title")}
      data-match-broadcast="card"
      data-country={activeCountry}
      action={
        <BroadcastCountryMenu
          match={match}
          country={activeCountry}
          autoCountry={autoCountry}
          isOverride={isOverride}
          availableCountries={resolved.availableCountries}
          onSelect={setCountry}
          onReset={resetCountry}
        />
      }
    >
      <div className={s.cardBody}>
        {resolved.channels.length > 0 ? (
          <>
            {precisionText && <p className={s.precision}>{precisionText}</p>}
            <ul className={s.channels}>
              {resolved.channels.map((ch) => {
                const kind = channelKindLabel(ch, t);
                const note = channelNote(ch, t);
                const meta = [kind, note].filter(Boolean).join(" · ");
                const content = (
                  <>
                    <i
                      className={s.dot}
                      style={{ "--ch-accent": ch.accent }}
                      aria-hidden="true"
                    />
                    <span className={s.channelText}>
                      <span className={s.channelName}>{ch.name}</span>
                      {meta && <span className={s.channelMeta}>{meta}</span>}
                    </span>
                    {ch.url && (
                      <Icon name="external" className={s.externalIcon} />
                    )}
                  </>
                );
                return (
                  <li key={ch.id} className={s.channelItem}>
                    {ch.url ? (
                      <a
                        href={ch.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className={s.channelCard}
                      >
                        {content}
                      </a>
                    ) : (
                      <span className={s.channelCard}>{content}</span>
                    )}
                  </li>
                );
              })}
            </ul>
          </>
        ) : (
          <div className={s.unavailableBox}>
            <p className={s.unavailableText}>
              {t("broadcast.unavailable", { country: countryName })}
            </p>
            {quickCountries.length > 0 && (
              <div className={s.quickCountries}>
                <span className={s.quickLabel}>
                  {t("broadcast.otherCountries")}
                </span>
                {quickCountries.map((code) => {
                  const name = countryDisplayName(code, lang);
                  const flag = broadcastCountryFlag(code);
                  return (
                    <button
                      key={code}
                      type="button"
                      className={s.quickBtn}
                      onClick={() => setCountry(code)}
                    >
                      {flag && (
                        <NationalFlag
                          code={flag}
                          name={name}
                          className={s.flag}
                        />
                      )}
                      <span>{name}</span>
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </div>
    </Card>
  );
}
