"use client";
/* Pair 2: Left = "Style de jeu & Repères" (tabbed 8-axis dual-crest percentile sliders |
 * Season Face-à-face StatRows); Right = "Face aux équipes au profil similaire" (Piste B table). */
import React, { useState } from "react";
import Link from "next/link";
import { useFootballData } from "../hooks/FootballContext.jsx";
import { Card, ClubCrest, Segments } from "./UI.jsx";
import { StatRows } from "./StatRows.jsx";
import { seasonStatRows } from "./MatchContext.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { formatOrdinal } from "../i18n/engine.js";
import { isNumber, number } from "../services/format.js";
import s from "./MatchStyleSection.module.css";

function shortCode(name) {
  if (!name) return "";
  const clean = String(name).trim();
  return clean.length <= 12 ? clean : clean.slice(0, 11) + "…";
}

function tierKey(pct) {
  if (pct < 20) return "veryLeft";
  if (pct < 40) return "leanLeft";
  if (pct <= 60) return "balanced";
  if (pct <= 80) return "leanRight";
  return "veryRight";
}

function formatDelta(val) {
  if (!isNumber(val)) return null;
  const sign = val > 0 ? "+" : val < 0 ? "−" : "±";
  return `${sign}${number(Math.abs(val), 1)}`;
}

/** Left card: 8-axis Style profiles + Season Face-à-face toggle. */
export function StyleAndFaceCard({ match, clubs, style }) {
  const f = useFootballData();
  const { td, lang } = useI18n();
  const hasStyle = Boolean(style?.axes?.length >= 4);
  const hasFace = Boolean(clubs?.home?.matches > 0 || clubs?.away?.matches > 0);
  const [tab, setTab] = useState(hasStyle ? "profiles" : "face");
  const [hoveredAxis, setHoveredAxis] = useState(null);

  if (!hasStyle && !hasFace) return null;

  const activeTab = hasStyle && hasFace ? tab : hasStyle ? "profiles" : "face";
  const clubHref = (team) =>
    f.href("/clubs/", { id: team.id, season: clubs?.value?.season || "", league: match.leagueId || "" });

  const tierLabel = (pct, leftLbl, rightLbl) => {
    const k = tierKey(pct);
    if (k === "balanced") return td("match.preview.styleTier.balanced");
    const sideLbl = k === "veryLeft" || k === "leanLeft" ? leftLbl : rightLbl;
    return td(`match.preview.styleTier.${k}`, { pole: sideLbl });
  };

  return (
    <Card
      title={hasStyle ? td("match.preview.styleTitle") : td("match.preview.faceToFace")}
      className={s.styleCard}
      data-preview="face"
      action={
        hasStyle && hasFace ? (
          <Segments
            label={td("match.preview.styleViewAria")}
            value={activeTab}
            onChange={setTab}
            items={[
              ["profiles", td("match.preview.styleProfilesTab")],
              ["face", td("match.preview.faceToFace")],
            ]}
          />
        ) : null
      }
    >
      {activeTab === "profiles" && hasStyle ? (
        <div className={s.profilesBody}>
          <div className={s.styleMeta}>
            <span className={s.crestLegend}>
              <span>
                <ClubCrest club={match.home} size={16} />
                {shortCode(match.home?.name)}
              </span>
              <span>
                <ClubCrest club={match.away} size={16} />
                {shortCode(match.away?.name)}
              </span>
            </span>
            <span className={s.settledBadge}>
              {style.settled
                ? td("match.preview.styleSettled", { count: style.coveredMatches })
                : td("match.preview.styleSample", { count: style.coveredMatches })}
            </span>
          </div>

          <div className={s.axes}>
            {style.axes.map((ax) => {
              const leftLbl = td(`match.preview.styleAxis.${ax.key}.left`);
              const rightLbl = td(`match.preview.styleAxis.${ax.key}.right`);
              const a = ax.homePct;
              const b = ax.awayPct;
              const lo = Math.min(a, b);
              const hi = Math.max(a, b);
              const mid = (a + b) / 2;
              const leftSide = a <= b ? "home" : "away";
              const rightSide = a <= b ? "away" : "home";
              const isHover = hoveredAxis === ax.key;
              const hOrd = formatOrdinal(a, lang) || `${a}`;
              const aOrd = formatOrdinal(b, lang) || `${b}`;
              const hTip = `${match.home?.name} · ${td("match.preview.percentileValue", { value: hOrd })} — ${tierLabel(a, leftLbl, rightLbl)}`;
              const aTip = `${match.away?.name} · ${td("match.preview.percentileValue", { value: aOrd })} — ${tierLabel(b, leftLbl, rightLbl)}`;
              return (
                <div
                  key={ax.key}
                  className={`${s.axisRow}${isHover ? ` ${s.hl}` : ""}`}
                  onMouseEnter={() => setHoveredAxis(ax.key)}
                  onMouseLeave={() => setHoveredAxis(null)}
                >
                  <span className={s.poleLeft}>{leftLbl}</span>
                  <div className={s.track}>
                    <span
                      className={s.seg}
                      style={{
                        left: `${lo}%`,
                        width: `${Math.max(0, mid - lo)}%`,
                        background: `var(--${leftSide})`,
                      }}
                    />
                    <span
                      className={s.seg}
                      style={{
                        left: `${mid}%`,
                        width: `${Math.max(0, hi - mid)}%`,
                        background: `var(--${rightSide})`,
                      }}
                    />
                    <span className={s.marker} style={{ left: `${a}%` }} title={hTip}>
                      <ClubCrest club={match.home} size={20} />
                    </span>
                    <span className={s.marker} style={{ left: `${b}%` }} title={aTip}>
                      <ClubCrest club={match.away} size={20} />
                    </span>
                  </div>
                  <span className={s.poleRight}>
                    {rightLbl}
                    {isHover && (
                      <small className={s.tierHint}>
                        {a} · {b}
                      </small>
                    )}
                  </span>
                </div>
              );
            })}
          </div>

          <footer className={s.cardFooter}>
            <Link className={s.footerLink} href={clubHref(match.home)} prefetch={false}>
              {td("match.preview.clubProfileLink", { team: shortCode(match.home?.name) })} ›
            </Link>
            <Link className={`${s.footerLink} ${s.footerEnd}`} href={clubHref(match.away)} prefetch={false}>
              {td("match.preview.clubProfileLink", { team: shortCode(match.away?.name) })} ›
            </Link>
          </footer>
        </div>
      ) : (
        <div className={s.faceBody}>
          <StatRows match={match} stats={seasonStatRows(clubs.home, clubs.away)} />
        </div>
      )}
    </Card>
  );
}

/** Right card: "Face aux équipes au profil similaire" (clean Piste B table). */
export function SimilarSidesCard({ match, similarSides }) {
  const { td } = useI18n();
  if (!similarSides || (!similarSides.home?.length && !similarSides.away?.length)) return null;

  const groups = [
    similarSides.home?.length
      ? {
          key: "home",
          team: match.home,
          title: td("match.preview.similarGroup", {
            team: shortCode(match.home?.name),
            rival: shortCode(match.away?.name),
          }),
          rows: similarSides.home,
        }
      : null,
    similarSides.away?.length
      ? {
          key: "away",
          team: match.away,
          title: td("match.preview.similarGroup", {
            team: shortCode(match.away?.name),
            rival: shortCode(match.home?.name),
          }),
          rows: similarSides.away,
        }
      : null,
  ].filter(Boolean);

  return (
    <Card
      title={td("match.preview.similarSidesTitle")}
      className={s.similarCard}
      data-preview="similar"
      action={
        <span className={s.settledBadge}>
          {similarSides.settled
            ? td("match.preview.styleSettled", { count: similarSides.coveredMatches })
            : td("match.preview.styleSample", { count: similarSides.coveredMatches })}
        </span>
      }
    >
      <div className={s.simWrap}>
        <table className={s.simTable}>
          <thead>
            <tr>
              <th scope="col">{td("match.preview.colRivalTrait")}</th>
              <th scope="col" title={td("match.preview.colMatchesTip")}>
                {td("match.preview.colMatchesShort")}
              </th>
              <th scope="col">{td("match.preview.colXgForDelta")}</th>
              <th scope="col">{td("match.preview.colXgAgainstDelta")}</th>
              <th scope="col">{td("match.preview.colPpg")}</th>
            </tr>
          </thead>
          <tbody>
            {groups.map((grp) => (
              <React.Fragment key={grp.key}>
                <tr className={s.groupRow}>
                  <td colSpan={5}>
                    <span className={s.groupLabel}>
                      <ClubCrest club={grp.team} size={16} />
                      {grp.title}
                    </span>
                  </td>
                </tr>
                {grp.rows.map((r) => {
                  const df = formatDelta(r.xgForDelta);
                  const da = formatDelta(r.xgAgainstDelta);
                  return (
                    <tr key={`${grp.key}:${r.trait}`}>
                      <td>{td(`match.preview.trait.${r.trait}`)}</td>
                      <td>{r.matches}</td>
                      <td>
                        {isNumber(r.xgFor) ? number(r.xgFor, 1) : "—"}
                        {df && (
                          <span className={`${s.delta} ${r.xgForDelta >= 0 ? s.dg : s.db}`}>
                            {r.xgForDelta >= 0 ? "▲" : "▼"} {df}
                          </span>
                        )}
                      </td>
                      <td>
                        {isNumber(r.xgAgainst) ? number(r.xgAgainst, 1) : "—"}
                        {da && (
                          <span className={`${s.delta} ${r.xgAgainstDelta <= 0 ? s.dg : s.db}`}>
                            {r.xgAgainstDelta <= 0 ? "▲" : "▼"} {da}
                          </span>
                        )}
                      </td>
                      <td>
                        <b>{isNumber(r.ppg) ? number(r.ppg, 1) : "—"}</b>
                      </td>
                    </tr>
                  );
                })}
              </React.Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
