"use client";

import React, { useEffect, useMemo, useRef, useState } from "react";
import Icon from "./Icon.jsx";
import SettingsPicker from "./SettingsPicker.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";

const fold = (text = "") =>
  String(text)
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .trim();

function SelectPane({
  label,
  value,
  options,
  groups,
  searchable,
  searchPlaceholder,
  onChange,
  close,
}) {
  const { t } = useI18n();
  const [query, setQuery] = useState("");
  const activeRef = useRef(null);
  const needle = fold(query);

  useEffect(() => {
    const node = activeRef.current;
    if (!node) return;
    node.scrollIntoView({ block: "nearest" });
    if (!searchable) node.focus({ preventScroll: true });
  }, [searchable]);

  const matches = (option) => !needle || fold(option.label).includes(needle);
  const filteredStandalone = useMemo(
    () => (options || []).filter(matches),
    [options, needle],
  );
  const filteredGroups = useMemo(
    () =>
      (groups || [])
        .map((group) => ({
          ...group,
          options: (group.options || []).filter(matches),
        }))
        .filter((group) => group.options.length > 0),
    [groups, needle],
  );
  const hasMatches =
    filteredStandalone.length > 0 || filteredGroups.length > 0;

  const renderOption = (option) => {
    const active = String(option.value) === String(value);
    return (
      <button
        key={String(option.value)}
        ref={active ? activeRef : undefined}
        type="button"
        className="select-pill-option"
        data-value={String(option.value)}
        aria-pressed={active}
        disabled={Boolean(option.disabled)}
        onClick={() => {
          onChange(option.value);
          close();
        }}
      >
        <span>{option.label}</span>
        {active && <Icon name="check" className="select-pill-check" />}
      </button>
    );
  };

  return (
    <div className="select-pill-pane">
      {searchable && (
        <label className="home-settings-search select-pill-search">
          <Icon name="search" />
          <input
            type="search"
            value={query}
            placeholder={searchPlaceholder || t("nav.search")}
            aria-label={label}
            autoComplete="off"
            spellCheck="false"
            onChange={(event) => setQuery(event.target.value)}
          />
        </label>
      )}
      <div className="select-pill-list" role="group" aria-label={label}>
        {filteredStandalone.length > 0 && (
          <div className="select-pill-options">
            {filteredStandalone.map(renderOption)}
          </div>
        )}
        {filteredGroups.map((group) => (
          <div key={group.key || group.label} className="select-pill-group">
            <p className="home-settings-decade-title">{group.label}</p>
            <div className="select-pill-options">
              {group.options.map(renderOption)}
            </div>
          </div>
        ))}
        {!hasMatches && <p className="home-settings-empty">{t("ui.noItems")}</p>}
      </div>
    </div>
  );
}

/**
 * Unified dropdown pill built on SettingsPicker (FAILURE_MODES § 90.3).
 * Replaces native <select> with the site's 22 px borderless dialog (bottom sheet on phone)
 * and automatic accent-insensitive filtering when there are more than 8 options.
 */
export default function SelectPill({
  label,
  value,
  options = [],
  groups = [],
  onChange,
  icon,
  controlId,
  searchable,
  searchPlaceholder,
  className = "",
  bare = false,
  display,
  disabled = false,
}) {
  const flatOptions = useMemo(
    () => [
      ...(options || []),
      ...(groups || []).flatMap((group) => group.options || []),
    ],
    [options, groups],
  );
  const current =
    flatOptions.find((option) => String(option.value) === String(value)) ||
    flatOptions[0];
  const isSearchable =
    searchable !== undefined ? Boolean(searchable) : flatOptions.length > 8;

  return (
    <SettingsPicker
      pane="select"
      icon={icon}
      label={label}
      text={current?.label ?? ""}
      display={display}
      disabled={disabled}
      controlId={controlId}
      value={value}
      optionCount={flatOptions.length}
      className={`select-pill ${className}`.trim()}
      bare={bare}
    >
      {(close) => (
        <SelectPane
          label={label}
          value={value}
          options={options}
          groups={groups}
          searchable={isSearchable}
          searchPlaceholder={searchPlaceholder}
          onChange={onChange}
          close={close}
        />
      )}
    </SettingsPicker>
  );
}
