/**
 * Dedicated 1200 × 630 landscape Open Graph share cards (Satori / next/og).
 * Flexbox-only layout matching Vega dark brand tokens and `report-cards.jsx`.
 */
import React from "react";
import { BRAND_IVORY, WORDMARK } from "../brand-mark.js";
import { BRAND_NAME, BRAND_TAGLINE_EN, SITE_HOST } from "../brand-config.js";
import { mediaInitials } from "../services/format.js";
import { cardCopy, cardDate, cardFormat, cardNumber, cardPosition } from "../i18n/cards-server.js";
import { localizeCountry } from "../i18n/countries.js";

export const WIDTH = 1200;
export const HEIGHT = 630;

const BG = "#06080C";
const PANEL = "#0F141C";
const LINE = "#1F2835";
const INK = "#F4F7FB";
const MUTED = "#8C97A8";
const SOFT = "#C9D3E0";
const ACCENT = "#3C96E7";
const WARM = "#F08A4B";
const WIN = "#3FB97A";

const MARK_HEIGHT = 40;

const formatRound = (round, league, copy) => {
  if (!round) return league || copy.matchFallback;
  return /^\d+$/.test(String(round).trim())
    ? cardFormat(copy.round, { round: String(round).trim() })
    : String(round);
};

const gradeColor = (g) => (g == null ? MUTED : g >= 70 ? ACCENT : g < 30 ? WARM : SOFT);

/**
 * Server-side Satori Media renderer following dashboard/frontend/AGENTS.md:
 * - Official scale sizes only (64 / 96 px for OG headers)
 * - `kind="player"` (round, cover, person initials) vs `kind="club"` (square, contain)
 * - Shared `mediaInitials()` from `src/services/format.js`; neutral empty shell when no letter/digit.
 * Client `Media` (`src/components/UI.jsx`) uses `"use client"` hooks and cannot run inside Satori.
 */
function OgMedia({ src, images, size, kind, name }) {
  const person = kind === "player";
  const data = src && images?.[src];
  const radius = person ? size / 2 : 16;
  if (data) {
    return (
      <img
        src={data}
        width={size}
        height={size}
        style={{
          width: size,
          height: size,
          borderRadius: radius,
          objectFit: person ? "cover" : "contain",
          background: PANEL,
          border: `2px solid ${LINE}`,
        }}
      />
    );
  }
  const letters = mediaInitials(name || "", { person });
  return (
    <div
      style={{
        display: "flex",
        width: size,
        height: size,
        borderRadius: radius,
        background: PANEL,
        border: `2px solid ${LINE}`,
        alignItems: "center",
        justifyContent: "center",
        color: INK,
        fontSize: Math.round(size * 0.34),
        fontWeight: 700,
      }}
    >
      {letters}
    </div>
  );
}

function Tile({ label, value, sub, color = INK }) {
  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        flex: 1,
        background: PANEL,
        border: `1px solid ${LINE}`,
        borderRadius: 22,
        padding: "22px 26px",
      }}
    >
      <div style={{ display: "flex", fontSize: 20, color: MUTED }}>{label}</div>
      <div
        style={{
          display: "flex",
          fontSize: 44,
          fontWeight: 700,
          color,
          marginTop: 4,
          lineHeight: 1.05,
        }}
      >
        {value}
      </div>
      {sub ? (
        <div style={{ display: "flex", fontSize: 19, color: MUTED, marginTop: 6 }}>
          {sub}
        </div>
      ) : null}
    </div>
  );
}

function Frame({ kicker, children }) {
  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        justifyContent: "space-between",
        width: WIDTH,
        height: HEIGHT,
        background: BG,
        color: INK,
        fontFamily: "Inter",
        padding: "44px 56px 36px",
      }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <div style={{ display: "flex", alignItems: "center" }}>
          <svg
            width={Math.round((MARK_HEIGHT * WORDMARK.width) / WORDMARK.height)}
            height={MARK_HEIGHT}
            viewBox={`0 0 ${WORDMARK.width} ${WORDMARK.height}`}
          >
            <path d={WORDMARK.letters} fill={BRAND_IVORY} />
            <path d={WORDMARK.sign} fill={BRAND_IVORY} />
          </svg>
        </div>
        <div
          style={{
            display: "flex",
            padding: "8px 18px",
            borderRadius: 999,
            background: PANEL,
            border: `1px solid ${LINE}`,
            color: SOFT,
            fontSize: 19,
            fontWeight: 700,
            letterSpacing: "0.04em",
          }}
        >
          {kicker}
        </div>
      </div>

      <div style={{ display: "flex", flexDirection: "column", flexGrow: 1, justifyContent: "space-between", marginTop: 28, marginBottom: 22 }}>
        {children}
      </div>

      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          borderTop: `1px solid ${LINE}`,
          paddingTop: 16,
          fontSize: 19,
          color: MUTED,
        }}
      >
        <div style={{ display: "flex" }}>{SITE_HOST}</div>
        <div style={{ display: "flex" }}>{`${BRAND_NAME} · ${BRAND_TAGLINE_EN}`}</div>
      </div>
    </div>
  );
}

export function ogCardImages(kind, entityReady) {
  const seo = entityReady?.seo || {};
  if (kind === "match") {
    return [seo.homeImageUrl, seo.awayImageUrl].filter(Boolean);
  }
  return [seo.imageUrl].filter(Boolean);
}

export function ogCard(kind, entityReady, images = {}, lang = "fr") {
  const seo = entityReady?.seo || {};
  const season = entityReady?.season || seo.season || "";
  const copy = cardCopy(lang);
  const num = (value, digits = 0) => cardNumber(value, digits, lang);

  if (kind === "player") {
    const sub = [cardPosition(seo.position, lang), seo.club, seo.league].filter(Boolean).join(" · ") || copy.playerFallback;
    const hasScore = seo.powerScore != null;
    const tileLabel = hasScore ? copy.vegaScore : copy.matchGrade;
    const tileValue = hasScore
      ? num(seo.powerScore, 0)
      : seo.grade != null
        ? num(Math.round(seo.grade) / 10, 1)
        : "—";
    const tileColor = gradeColor(hasScore ? seo.powerScore : seo.grade);
    const gradeSub =
      hasScore && seo.powerRank != null
        ? cardFormat(copy.rankEurope, { rank: seo.powerRank })
        : copy.currentSeason;
    return (
      <Frame kicker={season ? `${copy.playerKicker} · ${season}` : copy.playerKicker}>
        <div style={{ display: "flex", alignItems: "center", gap: 28, marginTop: 8 }}>
          <OgMedia src={seo.imageUrl} images={images} size={96} kind="player" name={seo.name} />
          <div style={{ display: "flex", flexDirection: "column", flex: 1 }}>
            <div style={{ display: "flex", fontSize: 54, fontWeight: 700, lineHeight: 1.08 }}>
              {seo.name || copy.playerFallback}
            </div>
            <div style={{ display: "flex", fontSize: 26, color: MUTED, marginTop: 8 }}>{sub}</div>
          </div>
        </div>
        <div style={{ display: "flex", gap: 22 }}>
          <Tile
            label={tileLabel}
            value={tileValue}
            sub={gradeSub}
            color={tileColor}
          />
          <Tile
            label={copy.goals}
            value={seo.goals != null ? num(seo.goals, 0) : "—"}
            sub={
              seo.xg != null
                ? `${num(seo.xg, 1)} xG · ${cardFormat(copy.matchesShort, { count: seo.matches ?? 0 })}`
                : seo.matches != null
                  ? cardFormat(copy.matchesLong, { count: seo.matches })
                  : copy.season
            }
            color={INK}
          />
          <Tile
            label={copy.assists}
            value={seo.assists != null ? num(seo.assists, 0) : "—"}
            sub={seo.minutes ? cardFormat(copy.minPlayed, { count: num(seo.minutes, 0) }) : copy.season}
            color={WIN}
          />
        </div>
      </Frame>
    );
  }

  if (kind === "club") {
    const sub = [seo.league, seo.country ? localizeCountry(seo.country, lang) : null].filter(Boolean).join(" · ") || copy.clubFallback;
    const record =
      seo.played != null ? `${seo.wins ?? 0}-${seo.draws ?? 0}-${seo.losses ?? 0}` : "—";
    return (
      <Frame kicker={season ? `${copy.clubKicker} · ${season}` : copy.clubKicker}>
        <div style={{ display: "flex", alignItems: "center", gap: 28, marginTop: 8 }}>
          <OgMedia src={seo.imageUrl} images={images} size={96} kind="club" name={seo.name} />
          <div style={{ display: "flex", flexDirection: "column", flex: 1 }}>
            <div style={{ display: "flex", fontSize: 54, fontWeight: 700, lineHeight: 1.08 }}>
              {seo.name || copy.clubFallback}
            </div>
            <div style={{ display: "flex", fontSize: 26, color: MUTED, marginTop: 8 }}>{sub}</div>
          </div>
        </div>
        <div style={{ display: "flex", gap: 22 }}>
          <Tile
            label={copy.powerRanking}
            value={seo.powerRank != null ? `#${seo.powerRank}` : seo.power != null ? num(seo.power, 0) : "—"}
            sub={seo.power != null ? `${num(seo.power, 0)} Elo` : copy.vegaRanking}
            color={ACCENT}
          />
          <Tile
            label={copy.recordWdl}
            value={record}
            sub={
              seo.points != null
                ? `${seo.points} pts · ${cardFormat(copy.matchesShort, { count: seo.played ?? 0 })}`
                : copy.season
            }
            color={WIN}
          />
          <Tile
            label={copy.goalsForAgainst}
            value={seo.goalsFor != null ? `${seo.goalsFor} / ${seo.goalsAgainst ?? 0}` : "—"}
            sub={seo.xgFor != null ? `${num(seo.xgFor, 2)} xG / m.` : copy.allComps}
            color={INK}
          />
        </div>
      </Frame>
    );
  }

  // match
  const hasScore = seo.homeScore != null && seo.awayScore != null;
  const kicker =
    [seo.league?.toUpperCase(), seo.status === "finished" ? copy.finished : cardDate(seo.date, lang)]
      .filter(Boolean)
      .join(" · ") || copy.matchKicker;
  const teamFontSize = (name) => (String(name || "").length > 17 ? 28 : 34);
  return (
    <Frame kicker={kicker}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 24,
          marginTop: 12,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 18, flex: 1, minWidth: 0 }}>
          <OgMedia src={seo.homeImageUrl} images={images} size={64} kind="club" name={seo.homeName} />
          <div style={{ display: "flex", flexDirection: "column", flex: 1, minWidth: 0 }}>
            <div style={{ display: "flex", fontSize: teamFontSize(seo.homeName), fontWeight: 700, lineHeight: 1.12 }}>
              {seo.homeName || copy.home}
            </div>
            <div style={{ display: "flex", fontSize: 19, color: MUTED, marginTop: 6 }}>{copy.home}</div>
          </div>
        </div>

        <div
          style={{
            display: "flex",
            flexShrink: 0,
            padding: "16px 30px",
            borderRadius: 22,
            background: PANEL,
            border: `2px solid ${hasScore ? ACCENT : LINE}`,
            fontSize: 50,
            fontWeight: 700,
            color: INK,
          }}
        >
          {hasScore ? `${seo.homeScore} – ${seo.awayScore}` : "VS"}
        </div>

        <div style={{ display: "flex", alignItems: "center", justifyContent: "flex-end", gap: 18, flex: 1, minWidth: 0 }}>
          <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", flex: 1, minWidth: 0 }}>
            <div style={{ display: "flex", fontSize: teamFontSize(seo.awayName), fontWeight: 700, lineHeight: 1.12, textAlign: "right" }}>
              {seo.awayName || copy.away}
            </div>
            <div style={{ display: "flex", fontSize: 19, color: MUTED, marginTop: 6 }}>{copy.away}</div>
          </div>
          <OgMedia src={seo.awayImageUrl} images={images} size={64} kind="club" name={seo.awayName} />
        </div>
      </div>

      <div style={{ display: "flex", gap: 22 }}>
        <Tile
          label={copy.xgLabel}
          value={seo.homeXg != null && seo.awayXg != null ? `${num(seo.homeXg, 2)} – ${num(seo.awayXg, 2)}` : "—"}
          sub={copy.chanceQuality}
          color={ACCENT}
        />
        <Tile
          label={copy.competition}
          value={formatRound(seo.round, seo.league, copy)}
          sub={seo.league || BRAND_NAME}
          color={INK}
        />
        <Tile
          label={copy.venueDate}
          value={cardDate(seo.date, lang)}
          sub={seo.stadium || copy.vegaAnalysis}
          color={SOFT}
        />
      </div>
    </Frame>
  );
}
