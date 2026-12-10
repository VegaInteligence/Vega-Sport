"use client";
/* Editorial "Zones d'attaque & failles défensives" duel:
 * Calm, architectural half-pitch comparing one side's attacking-third corridor volume
 * (left / centre / right) against what the opponent concedes per match to each of the 9
 * opposing tactical positions (localized, zero jargon, zero animation slop). */
import React, { useMemo, useState } from "react";
import { Card, ClubCrest, Segments } from "./UI.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { number } from "../services/format.js";
import { computeMatchupModel } from "../services/match-preview-insights.js";
import s from "./MatchupTactique.module.css";

function shortClub(name) {
  if (!name) return "";
  const clean = String(name).trim();
  if (clean.length <= 14) return clean;
  return clean.slice(0, 13) + "…";
}

export default function MatchupTactique({ match, matchup }) {
  const { td } = useI18n();
  const [dir, setDir] = useState("home");
  const [metric, setMetric] = useState("gi");
  const [hoveredLane, setHoveredLane] = useState(null);
  const [pinnedLane, setPinnedLane] = useState(null);

  const available = matchup?.availableMetrics || ["gi"];
  const activeMetric = available.includes(metric) ? metric : available[0] || "gi";

  const model = useMemo(
    () => computeMatchupModel(matchup, dir, activeMetric),
    [matchup, dir, activeMetric],
  );

  if (!model) return null;

  const attTeam = match[model.attSide];
  const defTeam = match[model.defSide];
  const attName = attTeam?.name || "";
  const defName = defTeam?.name || "";
  const activeLane = hoveredLane || pinnedLane;

  const laneLabel = (key) => td(`match.preview.lane.${key}`);
  const laneShort = (key) => td(`match.preview.laneShort.${key}`);
  const laneShortLabel = (key) => td(`match.preview.matchupLaneShortLabel.${key}`);
  const slotLabel = (slot) => td(`match.preview.matchupSlot.${slot}`);
  const statusLabel = (st) => td(`match.preview.matchupStatus.${st}`);
  const metricShort = td(`match.preview.matchupMetric.${activeMetric}`);
  const metricUnit = td(`match.preview.matchupUnit.${activeMetric}`);

  const toggleLane = (laneKey) => {
    setPinnedLane((cur) => (cur === laneKey ? null : laneKey));
  };

  const prim = model.primaryLane;
  const frontSlot = prim.slots[0];
  const frontVal = number(model.values[frontSlot], 2);
  const topShorts = [...new Set(model.top3.map((t) => laneShort(t.laneKey)))].join(" & ");
  const topList = model.top3.map((t) => `${slotLabel(t.slot)} ${number(t.value, 2)}`).join(" · ");

  const dirItems = [
    ["home", td("match.preview.matchupAttackTab", { team: shortClub(match.home?.name) })],
    ["away", td("match.preview.matchupAttackTab", { team: shortClub(match.away?.name) })],
  ];
  const metricItems = available.map((k) => [k, td(`match.preview.matchupMetric.${k}`)]);

  return (
    <Card
      title={td("match.preview.matchupTitle")}
      className={`${s.card}${activeLane ? ` ${s.hasHl}` : ""}`}
      data-preview="matchup"
      data-dir={model.attSide}
      action={
        <div className={s.controls}>
          <Segments
            label={td("match.preview.matchupDirAria")}
            value={dir}
            onChange={(next) => {
              setDir(next);
              setPinnedLane(null);
              setHoveredLane(null);
            }}
            items={dirItems}
          />
          {metricItems.length > 1 && (
            <Segments
              label={td("match.preview.matchupMetricAria")}
              value={activeMetric}
              onChange={setMetric}
              items={metricItems}
            />
          )}
        </div>
      }
    >
      <p className={s.subtitle}>
        {td("match.preview.matchupSubtitle", {
          attack: attName,
          defence: defName,
          unit: metricUnit,
        })}
      </p>

      <div className={s.body} onMouseLeave={() => setHoveredLane(null)}>
        {/* Left: Clean architectural half-pitch with 3 attacking lanes and 9 opposing role tiles */}
        <figure className={s.pitchPanel}>
          <figcaption className={s.pitchHead}>
            <span>
              <i className={s.keyAtt} aria-hidden="true" />
              <ClubCrest club={attTeam} size={16} />
              {td("match.preview.matchupAttackOf", { team: attName })} ·{" "}
              <b>{td("match.preview.matchupActionsCount", { count: number(model.att.total) })}</b>
            </span>
            <span>
              <i className={s.keyDef} aria-hidden="true" />
              {td("match.preview.matchupConcededBy", { team: defName })} · <b>{metricUnit}</b>
              <ClubCrest club={defTeam} size={16} />
            </span>
          </figcaption>

          <div
            className={s.pitch}
            role="group"
            aria-label={td("match.preview.matchupPitchAria", {
              attack: attName,
              defence: defName,
              left: model.att.channels.left.share,
              centre: model.att.channels.centre.share,
              right: model.att.channels.right.share,
              unit: metricUnit,
            })}
          >
            {/* Subtle static half-pitch geometry (lane dividers handled by CSS grid borders) */}
            <svg className={s.pitchLines} viewBox="0 0 480 288" preserveAspectRatio="none" aria-hidden="true">
              <path d="M16 288V12h448v276" />
              <rect x="214" y="4" width="52" height="8" rx="1.5" />
              <rect x="176" y="12" width="128" height="32" />
              <rect x="104" y="12" width="272" height="96" />
              <path d="M192 108a56 56 0 0 0 96 0" />
            </svg>

            <div className={s.lanesGrid}>
              {model.lanes.map((lane) => {
                const isMax = lane.share === model.maxShare;
                const isOn = activeLane === lane.key;
                const tintPct = Math.round(4 + (lane.share / model.maxShare) * 9);
                return (
                  <div
                    key={lane.key}
                    className={`${s.laneCol}${isOn ? ` ${s.on}` : ""}${isMax ? ` ${s.laneMax}` : ""}`}
                    style={{ "--lane-tint": `${tintPct}%` }}
                    onMouseEnter={() => setHoveredLane(lane.key)}
                    onClick={() => toggleLane(lane.key)}
                  >
                    <div className={s.slotStack}>
                      {lane.slots.map((slot) => {
                        const v = model.values[slot];
                        const cls = model.classify(v);
                        const label = slotLabel(slot);
                        const tip = td("match.preview.matchupNodeTip", {
                          slot: label,
                          team: defName,
                          value: number(v, 2),
                          unit: metricUnit,
                        });
                        return (
                          <div
                            key={slot}
                            className={`${s.slotCell} ${s[cls]}`}
                            title={tip}
                          >
                            <span className={s.slotRole}>{label}</span>
                            <b className={s.slotVal}>{number(v, 2)}</b>
                          </div>
                        );
                      })}
                    </div>

                    <div
                      className={s.laneFoot}
                      title={td("match.preview.matchupBadgeTip", {
                        lane: laneLabel(lane.key),
                        team: attName,
                        share: lane.share,
                        actions: number(lane.actions),
                        total: number(model.att.total),
                      })}
                    >
                      <span className={s.laneName}>
                        {laneShortLabel(lane.key)}
                        {isMax && <em className={s.laneArrow} aria-hidden="true">↑</em>}
                      </span>
                      <strong className={s.laneShare}>{lane.share} %</strong>
                      <small className={s.laneCount}>{number(lane.actions)}</small>
                      <span className={s.laneBar} aria-hidden="true">
                        <i style={{ width: `${Math.round((lane.share / model.maxShare) * 100)}%` }} />
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </figure>

        {/* Right: Editorial corridor-by-corridor summary */}
        <div className={s.readout}>
          <div className={s.takeaway}>
            <p>
              {td(`match.preview.matchupPrimary.${prim.status}`, {
                lane: laneLabel(prim.key),
                attack: attName,
                share: prim.share,
                defence: defName,
                value: frontVal,
                metric: metricShort,
                slot: slotLabel(frontSlot),
              })}
            </p>
            <p className={s.takeawaySub}>
              {td(model.aligned ? "match.preview.matchupFlawAligned" : "match.preview.matchupFlawReal", {
                lanes: topShorts,
                defence: defName,
                list: topList,
              })}
            </p>
          </div>

          <div className={s.laneList}>
            {model.lanes.map((lane) => {
              const isOn = activeLane === lane.key;
              return (
                <button
                  key={lane.key}
                  type="button"
                  className={`${s.laneRow}${isOn ? ` ${s.on}` : ""}`}
                  aria-pressed={pinnedLane === lane.key}
                  onMouseEnter={() => setHoveredLane(lane.key)}
                  onFocus={() => setHoveredLane(lane.key)}
                  onBlur={() => setHoveredLane(null)}
                  onClick={() => toggleLane(lane.key)}
                >
                  <span className={s.laneRowTop}>
                    <b>{laneLabel(lane.key)}</b>
                    <span className={s.statusTag} data-status={lane.status}>
                      {statusLabel(lane.status)}
                    </span>
                    <em className={s.rowShare}>
                      {lane.share} % <small>· {number(lane.actions)}</small>
                    </em>
                  </span>

                  <span className={s.rowTrack} aria-hidden="true">
                    <i style={{ width: `${Math.round((lane.share / model.maxShare) * 100)}%` }} />
                  </span>

                  <span className={s.rowConceded}>
                    <small>{td("match.preview.matchupConcededLabel")}</small>
                    <span>
                      {lane.slots.map((slot, idx) => {
                        const cls = model.classify(model.values[slot]);
                        return (
                          <React.Fragment key={slot}>
                            {idx > 0 && " · "}
                            {slotLabel(slot)}{" "}
                            <b className={s[`val_${cls}`]}>{number(model.values[slot], 2)}</b>
                          </React.Fragment>
                        );
                      })}
                    </span>
                  </span>
                </button>
              );
            })}
          </div>

          <p className={s.footnote}>
            {td("match.preview.matchupFootnote", { count: matchup.sampleMatches })}
          </p>
        </div>
      </div>
    </Card>
  );
}
