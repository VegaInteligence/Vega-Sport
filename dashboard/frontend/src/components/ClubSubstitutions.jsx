"use client";
import React from "react";
import { useClubSubstitutions } from "../services/club-substitutions.js";
import { Card } from "./ClubScoutUI.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { pluralKey } from "../i18n/engine.js";
import s from "./ClubScout.module.css";

function localizedSubLine(player, td) {
  const parts = [
    player.goals > 0 && td(pluralKey("club.subs.goal", player.goals), { count: player.goals }),
    player.assists > 0 && td(pluralKey("club.subs.assist", player.assists), { count: player.assists }),
  ].filter(Boolean);
  const entries = td(pluralKey("club.subs.entry", player.entries), { count: player.entries });
  return td("club.subs.subPhrase", { name: player.name, parts: parts.join(", "), entries });
}

/** What followed the club's first change of each match, and its most decisive substitutes. */
export default function ClubSubstitutions({ id, season }) {
  const { td } = useI18n();
  const impact = useClubSubstitutions(season, id);
  if (!impact?.matches) return null;
  const signed = (value) => `${value > 0 ? "+" : ""}${value}`;
  const lost = impact.leading.pointsThen - impact.leading.points;
  const facts = [
    {
      key: "then",
      label: td("club.subs.ptsAtFirst"),
      value: impact.pointsThen,
      note: td(pluralKey("club.subs.ptsAtFirstNote", impact.matches), { count: impact.matches }),
    },
    {
      key: "end",
      label: td("club.subs.ptsAtEnd"),
      value: impact.points,
      note: td("club.subs.ptsAtEndNote", { delta: signed(impact.gained) }),
    },
    {
      key: "behind",
      label: td("club.subs.behindAtFirst"),
      value: impact.behind.matches,
      unit: td(pluralKey("club.subs.matchWord", impact.behind.matches)),
      note: td(pluralKey("club.subs.ptsTaken", impact.behind.points), { count: impact.behind.points }),
    },
    {
      key: "leading",
      label: td("club.subs.leadingAtFirst"),
      value: impact.leading.matches,
      unit: td(pluralKey("club.subs.matchWord", impact.leading.matches)),
      note: td(pluralKey("club.subs.ptsLost", lost), { count: lost }),
    },
  ];
  return (
    <Card
      title={td("club.subs.title")}
      term="Après les changements"
      text={td("club.subs.text")}
    >
      <div className={s.stack}>
        <dl className={s.facts}>
          {facts.map((fact) => (
            <div key={fact.key}>
              <dt>{fact.label}</dt>
              <dd>
                {fact.value} {fact.unit && <small>{fact.unit}</small>}
              </dd>
              <small>{fact.note}</small>
            </div>
          ))}
        </dl>
        <p className={s.note}>
          {impact.minute != null && td("club.subs.avgFirstMin", { minute: impact.minute })}
          {impact.substitutes?.length > 0 &&
            td("club.subs.decisiveSubs", {
              list: impact.substitutes.map((p) => localizedSubLine(p, td)).join(" · "),
            })}
          {td("club.subs.caveat")}
        </p>
      </div>
    </Card>
  );
}
