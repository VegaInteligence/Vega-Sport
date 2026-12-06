"use client";
import { Skeleton } from "./UI.jsx";
import React, { useState } from "react";
import { useResource } from "../services/resources.js";
import { playerHonoursResource } from "../services/player-honours.js";
import { trophyArt } from "../services/trophy-art.js";
import Icon from "./Icon.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import { localizeHonourGroup } from "../i18n/details-client.js";
import st from "./PlayerHonours.module.css";

export function usePlayerHonours(id, name) {
  const enabled = /^p_(?:[A-Za-z0-9]{6}|v\d{7})$/.test(id || "");
  const result = useResource(...playerHonoursResource(id, name), enabled);
  return enabled ? result : { ...result, loading: false };
}

/** Full-width editorial palmarès: ruled trophy specimen grid (studio art, title,
 *  team/seasons, tabular count), on-demand expansion past `limit`, and a quiet
 *  disclosure ledger for unillustrated individual awards. */
export default function PlayerHonours({ name, result, limit = 6 }) {
  const { td } = useI18n();
  const [all, setAll] = useState(false);
  const groups = result.value?.groups || [];
  const otherAwards = groups
    .filter(({ group }) => group === "Distinctions individuelles")
    .flatMap(({ items }) => items.filter((item) => !trophyArt(item)));
  const trophies = groups.flatMap(({ group, items }) =>
    items.flatMap((item) => {
      const image = trophyArt(item);
      // Individual awards without art are listed under « Autres distinctions ».
      if (!image && group === "Distinctions individuelles") return [];
      return [{ ...item, image, group, key: `${group}:${item.title}` }];
    }),
  );
  if (!trophies.length && !otherAwards.length) {
    if (result.loading)
      return (
        <Skeleton data-page-loading="" className="player-trophy-loading" label={td("player.honours.loading")} />
      );
    return null;
  }
  const titles = trophies.reduce((sum, item) => sum + (item.count || 1), 0);
  const shown = all ? trophies : trophies.slice(0, limit);
  const cols =
    shown.length === 1 ? "1" : shown.length === 2 || shown.length === 4 ? "2" : "3";
  return (
    <section
      className="player-trophy-shelf"
      aria-label={name ? td("player.honours.ariaOf", { name }) : td("player.honours.title")}
    >
      <header className={st.head}>
        <div className={st.heading}>
          <h2 className={st.title}>{td("player.honours.title")}</h2>
          {titles > 0 && (
            <span className={st.count}>
              {td(pluralKey("player.honours.titles", titles), { count: titles })}
            </span>
          )}
        </div>
        {trophies.length > limit && (
          <button
            type="button"
            className={st.more}
            aria-expanded={all}
            onClick={() => setAll((open) => !open)}
          >
            {all ? td("player.honours.collapse") : td("player.honours.expand", { count: trophies.length })}
          </button>
        )}
      </header>
      {shown.length > 0 && (
        <ul className={st.list} data-cols={cols}>
          {shown.map((item) => {
            const meta = `${localizeHonourGroup(item.group, td)}${item.years ? ` · ${item.years}` : ""}`;
            return (
              <li key={item.key}>
                <span
                  className={item.image ? st.art : `${st.art} ${st.artFallback}`}
                  aria-hidden="true"
                >
                  {item.image ? (
                    <img src={item.image} alt="" loading="lazy" decoding="async" />
                  ) : (
                    <Icon name="trophy" />
                  )}
                </span>
                <span className={st.what} title={meta}>
                  <b>{item.title}</b>
                  <small>{meta}</small>
                </span>
                <em>{item.count > 1 ? `×${item.count}` : ""}</em>
              </li>
            );
          })}
        </ul>
      )}
      {otherAwards.length > 0 && (
        <details className={st.others} open={!trophies.length}>
          <summary>{td("player.honours.otherAwards", { count: otherAwards.length })}</summary>
          <ul>
            {otherAwards.map((item, index) => (
              <li key={`${item.title}:${index}`}>
                {item.title}
                {item.count > 1 ? ` × ${item.count}` : ""}
                {item.years ? ` · ${item.years}` : ""}
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
