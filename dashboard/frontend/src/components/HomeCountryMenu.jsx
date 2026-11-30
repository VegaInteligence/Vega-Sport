"use client";
import React, { useEffect, useMemo, useRef, useState } from "react";
import Icon from "./Icon.jsx";
import NationalFlag from "./NationalFlag.jsx";
import {
  countryFlag,
  homeCountryName,
  HOME_COUNTRY_NONE,
} from "../services/home-country.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { localizeCountry } from "../i18n/countries.js";

/**
 * The visitor's country (VI-48): the button and its menu (the header menus' panel), the
 * manifest's countries then « Aucun pays » (none: the cards choose as without a country).
 * A line of the home's preferences panel; the cards follow the choice at once. With `auto` (the account's
 * settings, /compte), « Automatique » leads the menu: no manual choice (""), the detected country applies.
 */
export default function HomeCountryMenu({
  country,
  choice = "",
  countries,
  onChoose,
  id,
  auto = false,
}) {
  const { t, td, lang, locale } = useI18n();
  const [open, setOpen] = useState(false),
    root = useRef(null),
    button = useRef(null),
    panel = useRef(null),
    automatic = auto && !choice,
    countryDisplay = (code, fallback) => {
      if (!code) return fallback || "";
      if (lang === "fr") return fallback || homeCountryName(code);
      const localized = localizeCountry(code, lang);
      return localized && localized !== code ? localized : fallback || homeCountryName(code);
    },
    name = country
      ? countryDisplay(country)
      : automatic
        ? t("account.countryAuto")
        : td("shared.noCountry");
  const sortedCountries = useMemo(() => {
    const items = countries.map((c) => ({
      ...c,
      localizedName: countryDisplay(c.code, c.name),
    }));
    if (lang !== "fr") {
      const collator = new Intl.Collator(locale, { sensitivity: "base" });
      items.sort((a, b) => collator.compare(a.localizedName, b.localizedName));
    }
    return items;
  }, [countries, lang, locale]);
  useEffect(() => {
    if (!open) return undefined;
    panel.current
      ?.querySelector('[aria-checked="true"]')
      ?.scrollIntoView({ block: "nearest" });
    const onPointer = (event) => {
      if (!root.current?.contains(event.target)) setOpen(false);
    };
    const onKey = (event) => {
      if (event.key !== "Escape") return;
      // Inside the preferences dialog, Escape closes the menu only, not the dialog.
      event.preventDefault();
      setOpen(false);
      button.current?.focus();
    };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);
  const choose = (code) => {
    setOpen(false);
    onChoose(code);
  };
  return (
    <div className="home-country-picker" ref={root}>
      <button
        type="button"
        ref={button}
        id={id}
        className="filter-input-wrap home-country-button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={td("shared.countryAria", { name })}
        onClick={() => setOpen((value) => !value)}
      >
        {country && <NationalFlag code={countryFlag(country)} name={name} />}
        <span>{name}</span>
        <Icon name="chevron" className="select-chevron" />
      </button>
      {open && (
        <div
          className="nav-menu-panel home-country-menu"
          role="menu"
          aria-label={t("account.country")}
          ref={panel}
        >
          <div className="nav-menu-list">
            {auto && (
              <button
                type="button"
                role="menuitemradio"
                aria-checked={automatic}
                className="nav-menu-item home-country-auto"
                onClick={() => choose("")}
              >
                <span>{t("account.countryAuto")}</span>
              </button>
            )}
            {sortedCountries.map((c) => (
              <button
                key={c.code}
                type="button"
                role="menuitemradio"
                aria-checked={c.code === country}
                className="nav-menu-item"
                onClick={() => choose(c.code)}
              >
                <NationalFlag code={c.flag} name={c.localizedName} />
                <span>{c.localizedName}</span>
              </button>
            ))}
            <button
              type="button"
              role="menuitemradio"
              aria-checked={!country && choice === HOME_COUNTRY_NONE}
              className="nav-menu-item home-country-none"
              onClick={() => choose(HOME_COUNTRY_NONE)}
            >
              <span>{td("shared.noCountry")}</span>
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
