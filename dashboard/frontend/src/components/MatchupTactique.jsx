"use client";
/* Original Vega Sport "Matchup tactique" — unified half-pitch duel combining attacking-third
 * corridor ribbons (Layer 1) with opposing 9-slot defensive vulnerability rings (Layer 2)
 * and a right-hand corridor clash readout with cross-highlighting and pulse locators. */
import React, { useId, useMemo, useState } from "react";
import { Card, ClubCrest, Segments } from "./UI.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { number } from "../services/format.js";
import { computeMatchupModel, MATCHUP_SLOTS } from "../services/match-preview-insights.js";
import s from "./MatchupTactique.module.css";

const NODE_XY = {
  LW: [86, 86],
  CF: [230, 86],
  RW: [374, 86],
  CAM: [136, 178],
  CDM: [230, 178],
  CM: [324, 178],
  LB: [86, 244],
  CB: [230, 244],
  RB: [374, 244],
};

const METRIC_LABEL = {
  gi: "GI",
  xg: "xG",
  xt: "xT",
};

function shortClub(name) {
  if (!name) return "";
  const clean = String(name).trim();
  if (clean.length <= 14) return clean;
  return clean.slice(0, 13) + "…";
}

export default function MatchupTactique({ match, matchup }) {
  const { td } = useI18n();
  const gradId = useId();
  const [dir, setDir] = useState("home");
  const [metric, setMetric] = useState("gi");
  const [hoveredLane, setHoveredLane] = useState(null);
  const [pinnedLane, setPinnedLane] = useState(null);
  const [pulsedSlot, setPulsedSlot] = useState(null);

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
  const statusLabel = (st) => td(`match.preview.matchupStatus.${st}`);
  const metricUnit = td(`match.preview.matchupUnit.${activeMetric}`);
  const metricShort = METRIC_LABEL[activeMetric] || activeMetric.toUpperCase();

  const triggerPulse = (slot) => {
    setPulsedSlot(null);
    if (typeof window !== "undefined") {
      window.requestAnimationFrame(() => setPulsedSlot(slot));
      window.setTimeout(() => setPulsedSlot((cur) => (cur === slot ? null : cur)), 1900);
    }
  };

  const toggleLane = (laneKey, slot = null) => {
    setPinnedLane((cur) => (slot ? laneKey : cur === laneKey ? null : laneKey));
    if (slot) triggerPulse(slot);
  };

  const prim = model.primaryLane;
  const frontSlot = prim.slots[0];
  const frontVal = number(model.values[frontSlot], 2);
  const topShorts = [...new Set(model.top3.map((t) => laneShort(t.laneKey)))].join(" & ");
  const topList = model.top3.map((t) => `${number(t.value, 2)} (${t.slot})`).join(" · ");

  const dirItems = [
    ["home", `${shortClub(match.home?.name)} → ${shortClub(match.away?.name)}`],
    ["away", `${shortClub(match.away?.name)} → ${shortClub(match.home?.name)}`],
  ];
  const metricItems = available.map((k) => [k, METRIC_LABEL[k] || k.toUpperCase()]);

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
      <div
        className={s.body}
        onMouseLeave={() => setHoveredLane(null)}
      >
        <figure className={s.pitchWrap}>
          <figcaption className={s.caption}>
            <span>
              <ClubCrest club={attTeam} size={16} />
              {td("match.preview.matchupAttackOf", { team: attName })} ·{" "}
              <b>{td("match.preview.matchupActionsCount", { count: model.att.total })}</b>
            </span>
            <span>
              {td("match.preview.matchupDefenceOf", { team: defName })} · <b>{metricUnit}</b>
              <ClubCrest club={defTeam} size={16} />
            </span>
          </figcaption>

          <svg
            className={s.svg}
            viewBox="0 0 460 320"
            role="img"
            aria-label={td("match.preview.matchupPitchAria", {
              attack: attName,
              defence: defName,
              left: model.att.channels.left.share,
              centre: model.att.channels.centre.share,
              right: model.att.channels.right.share,
              unit: metricUnit,
            })}
          >
            <defs>
              <linearGradient id={gradId} x1="0" y1="1" x2="0" y2="0">
                <stop offset="0%" stopColor={`var(--${model.attSide})`} stopOpacity="0.95" />
                <stop offset="100%" stopColor={`var(--${model.attSide})`} stopOpacity="0.28" />
              </linearGradient>
            </defs>

            <rect className={s.pitchBg} width="460" height="320" rx="16" />

            {model.lanes.map((lane) => (
              <rect
                key={`bg-${lane.key}`}
                className={`${s.laneBg}${activeLane === lane.key ? ` ${s.on}` : ""}`}
                x={14 + lane.index * 144}
                y="14"
                width="144"
                height="306"
              />
            ))}

            {/* Half-pitch regulation markings */}
            <g className={s.markings}>
              <path d="M14 320V14h432v306" />
              <rect x="206.75" y="6" width="46.5" height="8" rx="1.5" />
              <rect x="172" y="14" width="116" height="35" />
              <rect x="102" y="14" width="256" height="105" />
              <path d="M183.8 119a58 58 0 0 0 92.4 0" />
              <path d="M14 20a6 6 0 0 0 6-6M440 14a6 6 0 0 0 6 6" />
              <circle className={s.penDot} cx="230" cy="84" r="2" />
            </g>
            <line className={s.guide} x1="158" y1="14" x2="158" y2="320" />
            <line className={s.guide} x1="302" y1="14" x2="302" y2="320" />

            {/* Layer 1: Attacking channel flow ribbons */}
            {model.lanes.map((lane) => {
              const r = lane.share / model.maxShare;
              const hb = 12 + 30 * r;
              const ht = Math.max(7, hb * 0.38);
              const cx = lane.x;
              const op = Number((0.22 + 0.42 * Math.pow(r, 1.5)).toFixed(2));
              const pathD = `M${cx - hb} 318Q${cx - hb * 0.92} 190 ${cx - ht} 70L${cx - ht - 9} 70L${cx} 32L${cx + ht + 9} 70L${cx + ht} 70Q${cx + hb * 0.92} 190 ${cx + hb} 318Z`;
              return (
                <g
                  key={`rib-${lane.key}`}
                  className={`${s.ribbon}${activeLane === lane.key ? ` ${s.on}` : ""}`}
                >
                  <path d={pathD} fill={`url(#${gradId})`} fillOpacity={op} />
                  <path className={s.flow} d={`M${cx} 310V58`} />
                </g>
              );
            })}

            {/* Corridor hit areas */}
            {model.lanes.map((lane) => (
              <rect
                key={`hit-${lane.key}`}
                className={s.laneHit}
                x={14 + lane.index * 144}
                y="14"
                width="144"
                height="306"
                onMouseEnter={() => setHoveredLane(lane.key)}
                onClick={() => toggleLane(lane.key)}
              />
            ))}

            {/* Layer 2: Opposing 9-slot defensive vulnerability nodes */}
            {MATCHUP_SLOTS.map((slot) => {
              const [cx, cy] = NODE_XY[slot];
              const v = model.values[slot];
              const cls = model.classify(v);
              const ratio = model.max > 0 ? v / model.max : 0;
              const lane = model.lanes.find((l) => l.slots.includes(slot));
              const laneKey = lane?.key || "centre";
              const tip = td("match.preview.matchupNodeTip", {
                slot,
                team: defName,
                value: number(v, 2),
                unit: metricUnit,
              });
              return (
                <g
                  key={slot}
                  className={`${s.node} ${s[cls]}${activeLane === laneKey ? ` ${s.on}` : ""}${pulsedSlot === slot ? ` ${s.pulse}` : ""}`}
                  tabIndex={0}
                  role="button"
                  aria-label={tip}
                  onMouseEnter={() => setHoveredLane(laneKey)}
                  onFocus={() => setHoveredLane(laneKey)}
                  onBlur={() => setHoveredLane(null)}
                  onClick={() => toggleLane(laneKey, slot)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      toggleLane(laneKey, slot);
                    }
                  }}
                >
                  <title>{tip}</title>
                  {cls === "hot" && (
                    <circle className={s.halo} cx={cx} cy={cy} r={(21 + 10 * ratio).toFixed(1)} />
                  )}
                  <circle className={s.ring} cx={cx} cy={cy} r="20" />
                  <text className={s.nodePos} x={cx} y={cy - 3}>
                    {slot}
                  </text>
                  <text className={s.nodeVal} x={cx} y={cy + 11}>
                    {number(v, 2)}
                  </text>
                </g>
              );
            })}

            {/* Base volume pill badges */}
            {model.lanes.map((lane) => {
              const isMax = lane.share === model.maxShare;
              const tip = td("match.preview.matchupBadgeTip", {
                lane: laneLabel(lane.key),
                team: attName,
                share: lane.share,
                actions: lane.actions,
                total: model.att.total,
              });
              return (
                <g
                  key={`badge-${lane.key}`}
                  className={`${s.badge}${isMax ? ` ${s.badgeMax}` : ""}${activeLane === lane.key ? ` ${s.on}` : ""}`}
                  onMouseEnter={() => setHoveredLane(lane.key)}
                  onClick={() => toggleLane(lane.key)}
                >
                  <title>{tip}</title>
                  <rect x={lane.x - 52} y="279" width="104" height="27" rx="13.5" />
                  <text x={lane.x} y="297" textAnchor="middle">
                    <tspan className={s.badgePct}>{lane.share} %</tspan>
                    <tspan className={s.badgeAct} dx="6">
                      {lane.actions}
                    </tspan>
                  </text>
                </g>
              );
            })}
          </svg>

          <div className={s.axisRow} aria-hidden="true">
            <span>{laneLabel("left")}</span>
            <span>{laneLabel("centre")}</span>
            <span>{laneLabel("right")}</span>
          </div>
        </figure>

        {/* Right column: Tactical lane clash breakdown */}
        <div className={s.readout}>
          <div className={s.readHead}>
            <span className={s.subHeading}>{td("match.preview.matchupReadoutTitle")}</span>
            <span className={s.hint}>{td("match.preview.matchupHint")}</span>
          </div>

          <div className={s.verdictBox}>
            <p data-status={prim.status}>
              <i aria-hidden="true" />
              <span>
                {td(`match.preview.matchupPrimary.${prim.status}`, {
                  lane: laneLabel(prim.key),
                  attack: attName,
                  share: prim.share,
                  defence: defName,
                  value: frontVal,
                  metric: metricShort,
                  slot: frontSlot,
                })}
              </span>
            </p>
            <p data-status="open">
              <i aria-hidden="true" />
              <span>
                {td(model.aligned ? "match.preview.matchupFlawAligned" : "match.preview.matchupFlawReal", {
                  lanes: topShorts,
                  defence: defName,
                  list: topList,
                })}
              </span>
            </p>
          </div>

          <div className={s.laneRows}>
            {model.lanes.map((lane) => (
              <button
                key={lane.key}
                type="button"
                className={`${s.laneRow}${activeLane === lane.key ? ` ${s.on}` : ""}`}
                aria-pressed={pinnedLane === lane.key}
                onMouseEnter={() => setHoveredLane(lane.key)}
                onFocus={() => setHoveredLane(lane.key)}
                onBlur={() => setHoveredLane(null)}
                onClick={() => toggleLane(lane.key)}
              >
                <span className={s.laneRowHead}>
                  <b>{laneLabel(lane.key)}</b>
                  {lane.underused && <small>{td("match.preview.matchupUnderused")}</small>}
                  <span className={s.statusPill} data-status={lane.status}>
                    {statusLabel(lane.status)}
                  </span>
                </span>

                <span className={s.meter}>
                  <span className={s.meterTop}>
                    <span>{td("match.preview.matchupAttackShort", { team: shortClub(attName) })}</span>
                    <em>
                      {lane.share} % <small>· {lane.actions}</small>
                    </em>
                  </span>
                  <span className={s.meterTrack}>
                    <i
                      style={{
                        width: `${(lane.share / model.maxShare) * 100}%`,
                        background: `var(--${model.attSide})`,
                      }}
                    />
                  </span>
                </span>

                <span className={s.meter}>
                  <span className={s.meterTop}>
                    <span>{td("match.preview.matchupDefenceShort", { team: shortClub(defName) })}</span>
                    <em>
                      {lane.slots.map((slot, idx) => {
                        const cls = model.classify(model.values[slot]);
                        return (
                          <React.Fragment key={slot}>
                            {idx > 0 && " · "}
                            {slot}{" "}
                            <b className={s[`val_${cls}`]}>{number(model.values[slot], 2)}</b>
                          </React.Fragment>
                        );
                      })}
                    </em>
                  </span>
                  <span className={s.meterTrack}>
                    <i
                      data-status={lane.status}
                      className={s.vulnFill}
                      style={{ width: `${Math.min(100, Math.round(lane.vuln * 100))}%` }}
                    />
                  </span>
                </span>
              </button>
            ))}
          </div>

          <div className={s.topExposed}>
            <span className={s.topLabel}>{td("match.preview.matchupTopExposed")}</span>
            <div className={s.topList}>
              {model.top3.map((item, idx) => (
                <button
                  key={item.slot}
                  type="button"
                  className={s.zoneBtn}
                  onMouseEnter={() => setHoveredLane(item.laneKey)}
                  onClick={() => toggleLane(item.laneKey, item.slot)}
                  title={td("match.preview.matchupLocateZone", { slot: item.slot })}
                >
                  <span className={s.zoneRank}>{idx + 1}</span>
                  <span>{item.slot}</span>
                  <b>{number(item.value, 2)}</b>
                </button>
              ))}
            </div>
          </div>
        </div>
      </div>

      <footer className={s.footer}>
        <span className={s.legendItem}>
          <svg width="24" height="10" viewBox="0 0 24 10" aria-hidden="true">
            <path d="M1 8L19 5L1 2Z" fill={`var(--${model.attSide})`} fillOpacity="0.6" />
          </svg>
          {td("match.preview.matchupLegAttack")}
        </span>
        <span className={s.legendItem}>
          <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
            <circle cx="7" cy="7" r="5" fill="var(--danger)" fillOpacity="0.18" stroke="var(--danger)" strokeWidth="1.8" />
          </svg>
          {td("match.preview.matchupLegExposed")}
        </span>
        <span className={s.legendItem}>
          <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
            <circle cx="7" cy="7" r="5" fill="none" stroke="var(--muted-light)" strokeDasharray="2.2 2.2" strokeWidth="1.4" />
          </svg>
          {td("match.preview.matchupLegLocked")}
        </span>
        <span className={s.sample}>
          {td("match.preview.matchupSample", { count: matchup.sampleMatches })}
        </span>
      </footer>
    </Card>
  );
}
