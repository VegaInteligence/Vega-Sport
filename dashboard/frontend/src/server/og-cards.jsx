/**
 * Dedicated 1200 × 630 landscape Open Graph share cards (Satori / next/og).
 * Flexbox-only layout matching Vega dark brand tokens and `report-cards.jsx`.
 */
import React from "react";
import { BRAND_IVORY, WORDMARK } from "../brand-mark.js";
import { mediaInitials } from "../services/format.js";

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

const fr = (value, digits = 0) =>
  value == null || Number.isNaN(Number(value))
    ? "—"
    : Number(value).toLocaleString("fr-FR", {
        minimumFractionDigits: digits,
        maximumFractionDigits: digits,
      });

const MONTHS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."];

const formatDateFr = (iso) => {
  if (!iso || !/^\d{4}-\d{2}-\d{2}/.test(iso)) return iso || "À venir";
  const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
  return `${d} ${MONTHS[m - 1]} ${y}`;
};

const formatRound = (round, league) => {
  if (!round) return league || "Match";
  return /^\d+$/.test(String(round).trim()) ? `Journée ${String(round).trim()}` : String(round);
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
        <div style={{ display: "flex" }}>vegasport.vercel.app</div>
        <div style={{ display: "flex" }}>Vega Intelligence · Sports Analytics</div>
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

export function ogCard(kind, entityReady, images = {}) {
  const seo = entityReady?.seo || {};
  const season = entityReady?.season || seo.season || "";

  if (kind === "player") {
    const sub = [seo.position, seo.club, seo.league].filter(Boolean).join(" · ") || "Joueur";
    const gradeSub =
      seo.powerScore != null && seo.powerRank != null
        ? `Indice ${fr(seo.powerScore, 0)} · #${seo.powerRank} Europe`
        : seo.powerRank != null
          ? `#${seo.powerRank} Europe`
          : "Saison en cours";
    return (
      <Frame kicker={season ? `JOUEUR · ${season}` : "JOUEUR"}>
        <div style={{ display: "flex", alignItems: "center", gap: 28, marginTop: 8 }}>
          <OgMedia src={seo.imageUrl} images={images} size={96} kind="player" name={seo.name} />
          <div style={{ display: "flex", flexDirection: "column", flex: 1 }}>
            <div style={{ display: "flex", fontSize: 54, fontWeight: 700, lineHeight: 1.08 }}>
              {seo.name || "Joueur"}
            </div>
            <div style={{ display: "flex", fontSize: 26, color: MUTED, marginTop: 8 }}>{sub}</div>
          </div>
        </div>
        <div style={{ display: "flex", gap: 22 }}>
          <Tile
            label="Note Vega"
            value={seo.grade != null ? fr(seo.grade, 0) : "—"}
            sub={gradeSub}
            color={gradeColor(seo.grade)}
          />
          <Tile
            label="Buts"
            value={seo.goals != null ? fr(seo.goals, 0) : "—"}
            sub={seo.xg != null ? `${fr(seo.xg, 1)} xG · ${seo.matches ?? 0} m.` : seo.matches != null ? `${seo.matches} matchs` : "Saison"}
            color={INK}
          />
          <Tile
            label="Passes décisives"
            value={seo.assists != null ? fr(seo.assists, 0) : "—"}
            sub={seo.minutes ? `${fr(seo.minutes, 0)} min jouées` : "Saison"}
            color={WIN}
          />
        </div>
      </Frame>
    );
  }

  if (kind === "club") {
    const sub = [seo.league, seo.country].filter(Boolean).join(" · ") || "Club";
    const record =
      seo.played != null ? `${seo.wins ?? 0}-${seo.draws ?? 0}-${seo.losses ?? 0}` : "—";
    return (
      <Frame kicker={season ? `CLUB · ${season}` : "CLUB"}>
        <div style={{ display: "flex", alignItems: "center", gap: 28, marginTop: 8 }}>
          <OgMedia src={seo.imageUrl} images={images} size={96} kind="club" name={seo.name} />
          <div style={{ display: "flex", flexDirection: "column", flex: 1 }}>
            <div style={{ display: "flex", fontSize: 54, fontWeight: 700, lineHeight: 1.08 }}>
              {seo.name || "Club"}
            </div>
            <div style={{ display: "flex", fontSize: 26, color: MUTED, marginTop: 8 }}>{sub}</div>
          </div>
        </div>
        <div style={{ display: "flex", gap: 22 }}>
          <Tile
            label="Power Ranking"
            value={seo.powerRank != null ? `#${seo.powerRank}` : seo.power != null ? fr(seo.power, 0) : "—"}
            sub={seo.power != null ? `${fr(seo.power, 0)} Elo` : "Classement Vega"}
            color={ACCENT}
          />
          <Tile
            label="Bilan V-N-D"
            value={record}
            sub={seo.points != null ? `${seo.points} pts · ${seo.played ?? 0} m.` : "Saison"}
            color={WIN}
          />
          <Tile
            label="Buts pour / contre"
            value={seo.goalsFor != null ? `${seo.goalsFor} / ${seo.goalsAgainst ?? 0}` : "—"}
            sub={seo.xgFor != null ? `${fr(seo.xgFor, 2)} xG / m.` : "Toutes compétitions"}
            color={INK}
          />
        </div>
      </Frame>
    );
  }

  // match
  const hasScore = seo.homeScore != null && seo.awayScore != null;
  const kicker = [seo.league?.toUpperCase(), seo.status === "finished" ? "TERMINÉ" : formatDateFr(seo.date)]
    .filter(Boolean)
    .join(" · ") || "MATCH";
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
              {seo.homeName || "Domicile"}
            </div>
            <div style={{ display: "flex", fontSize: 19, color: MUTED, marginTop: 6 }}>Domicile</div>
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
              {seo.awayName || "Extérieur"}
            </div>
            <div style={{ display: "flex", fontSize: 19, color: MUTED, marginTop: 6 }}>Extérieur</div>
          </div>
          <OgMedia src={seo.awayImageUrl} images={images} size={64} kind="club" name={seo.awayName} />
        </div>
      </div>

      <div style={{ display: "flex", gap: 22 }}>
        <Tile
          label="Expected Goals (xG)"
          value={seo.homeXg != null && seo.awayXg != null ? `${fr(seo.homeXg, 2)} – ${fr(seo.awayXg, 2)}` : "—"}
          sub="Qualité des occasions"
          color={ACCENT}
        />
        <Tile
          label="Compétition"
          value={formatRound(seo.round, seo.league)}
          sub={seo.league || "Vega Intelligence"}
          color={INK}
        />
        <Tile
          label="Lieu / Date"
          value={formatDateFr(seo.date)}
          sub={seo.stadium || "Analyse Vega"}
          color={SOFT}
        />
      </div>
    </Frame>
  );
}
