/**
 * The six images of a report (1080 × 1350, for a thread on X): JSX for next/og (Satori:
 * flexbox only, every block with more than one child in display: flex). `report` comes
 * from report-data.js; `images` maps an image URL to a data URL fetched beforehand (an
 * image that could not be read is drawn as initials).
 */
import React from "react";
import { SITE_HOST } from "../brand-config.js";
import { badgeOverflow, placeBadges } from "../services/curve-badges.js";
import { REPORT_TITLES } from "../services/reports.js";
import { matchGradeForDisplay } from "../services/grades.js";
import { BRAND_IVORY, WORDMARK } from "../brand-mark.js";
import {
  cardCopy,
  cardDate,
  cardFormat,
  cardMatchStat,
  cardNumber,
  cardOrdinal,
  cardPhase,
  cardPosition,
  cardResultLetter,
} from "../i18n/cards-server.js";
import { localizeCountry } from "../i18n/countries.js";

export const WIDTH = 1080, HEIGHT = 1350;
const BG = "#06080C", PANEL = "#0F141C", LINE = "#1F2835", INK = "#F4F7FB", MUTED = "#8C97A8", SOFT = "#C9D3E0";
const ACCENT = "#3C96E7", WARM = "#F08A4B", WIN = "#3FB97A", DRAW = "#8C97A8", LOSS = "#E5555A";
// The wordmark « Vega* » at the top of every card, in the logo's ivory (src/brand-mark.js).
const MARK_HEIGHT = 58;

export const TITLES = REPORT_TITLES;

const fr = (value, digits = 0, lang = "fr") => cardNumber(value, digits, lang);
const day = (iso, lang = "fr") => (iso ? cardDate(iso, lang) : "");
const money = (eur, lang = "fr") => {
  if (eur == null) return "—";
  const copy = cardCopy(lang);
  return eur >= 1e6
    ? `${fr(eur / 1e6, eur % 1e6 && eur < 1e7 ? 1 : 0, lang)} ${copy.moneyM}`
    : `${fr(eur / 1e3, 0, lang)} ${copy.moneyK}`;
};
/** A probability in percent as shown: never 0 or 100 when it is not exactly so. */
const chance = (x, lang = "fr") => (x == null ? "—" : x > 0 && x < 0.5 ? "< 1 %" : x >= 99.5 && x < 100 ? "> 99 %" : `${fr(x, 0, lang)} %`);
const gradeColor = (g) => (g == null ? MUTED : g >= 70 ? ACCENT : g < 30 ? WARM : SOFT);
const resultColor = (r) => (r === "V" ? WIN : r === "D" ? LOSS : DRAW);
const initials = (name) => (name || "?").split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join("").toUpperCase();

function Img({ src, images, size, round = true, name }) {
  const data = src && images?.[src];
  if (data)
    return <img src={data} width={size} height={size} style={{ width: size, height: size, borderRadius: round ? size / 2 : 12, objectFit: "cover", background: PANEL }} />;
  return (
    <div style={{ display: "flex", width: size, height: size, borderRadius: round ? size / 2 : 12, background: PANEL, border: `2px solid ${LINE}`,
      alignItems: "center", justifyContent: "center", color: MUTED, fontSize: Math.round(size / 3), fontWeight: 700 }}>
      {initials(name)}
    </div>
  );
}

function Pill({ value, size = 34, lang = "fr", scale = 100 }) {
  const shown =
    value == null
      ? "—"
      : scale === 10
        ? fr(Math.round(value) / 10, 1, lang)
        : fr(value, 0, lang);
  return (
    <div style={{ display: "flex", padding: `${Math.round(size / 4)}px ${Math.round(size / 2)}px`, borderRadius: 999, border: `2px solid ${gradeColor(value)}`,
      color: gradeColor(value), fontSize: size, fontWeight: 700 }}>
      {shown}
    </div>
  );
}

function Frame({ report, n, children, subtitle, lang = "fr" }) {
  const copy = cardCopy(lang);
  const title = copy.reportTitles?.[report.kind]?.[n - 1] || TITLES[report.kind][n - 1];
  return (
    <div style={{ display: "flex", flexDirection: "column", width: WIDTH, height: HEIGHT, background: BG, color: INK, fontFamily: "Inter", padding: "60px 72px 48px" }}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <div style={{ display: "flex", alignItems: "center" }}>
          <svg width={Math.round((MARK_HEIGHT * WORDMARK.width) / WORDMARK.height)} height={MARK_HEIGHT} viewBox={`0 0 ${WORDMARK.width} ${WORDMARK.height}`}>
            <path d={WORDMARK.letters} fill={BRAND_IVORY} />
            <path d={WORDMARK.sign} fill={BRAND_IVORY} />
          </svg>
        </div>
        <div style={{ display: "flex", fontSize: 26, color: MUTED }}>{report.title}</div>
      </div>
      <div style={{ display: "flex", flexDirection: "column", marginTop: 44 }}>
        <div style={{ display: "flex", fontSize: 64, fontWeight: 700, lineHeight: 1.05 }}>{title}</div>
        {subtitle ? <div style={{ display: "flex", fontSize: 28, color: MUTED, marginTop: 14 }}>{subtitle}</div> : null}
      </div>
      <div style={{ display: "flex", flexDirection: "column", flexGrow: 1, marginTop: 40 }}>{children}</div>
      <div style={{ display: "flex", justifyContent: "space-between", borderTop: `2px solid ${LINE}`, paddingTop: 22, fontSize: 22, color: MUTED }}>
        <div style={{ display: "flex" }}>{SITE_HOST}</div>
        <div style={{ display: "flex" }}>{cardFormat(copy.dataAsOf, { n, date: day(report.generatedAt, lang) })}</div>
      </div>
    </div>
  );
}

function Tile({ label, value, sub, color = INK, width = 296 }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", width, padding: "26px 28px", background: PANEL, borderRadius: 24, marginBottom: 22 }}>
      <div style={{ display: "flex", fontSize: 24, color: MUTED }}>{label}</div>
      <div style={{ display: "flex", fontSize: 64, fontWeight: 700, color, marginTop: 6 }}>{value}</div>
      {sub ? <div style={{ display: "flex", fontSize: 22, color: MUTED, marginTop: 4 }}>{sub}</div> : null}
    </div>
  );
}

function Tiles({ items, width }) {
  return (
    <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between" }}>
      {items.map((item) => <Tile key={item.label} width={width} {...item} />)}
    </div>
  );
}

function Empty({ text }) {
  return <div style={{ display: "flex", flexGrow: 1, alignItems: "center", justifyContent: "center", fontSize: 34, color: MUTED, textAlign: "center" }}>{text}</div>;
}

function HBar({ label, value, text, color = ACCENT, max = 100 }) {
  const share = Math.max(0, Math.min(1, (value ?? 0) / max));
  return (
    <div style={{ display: "flex", flexDirection: "column", marginBottom: 30 }}>
      <div style={{ display: "flex", justifyContent: "space-between", fontSize: 30 }}>
        <div style={{ display: "flex" }}>{label}</div>
        <div style={{ display: "flex", fontWeight: 700, color }}>{text}</div>
      </div>
      <div style={{ display: "flex", height: 22, borderRadius: 11, background: PANEL, marginTop: 12 }}>
        <div style={{ display: "flex", width: `${Math.round(share * 100)}%`, height: 22, borderRadius: 11, background: color }} />
      </div>
    </div>
  );
}

/** One line of a match: date, opponent, score, and what the line is about. */
function MatchRow({ left, middle, right, color }) {
  return (
    <div style={{ display: "flex", alignItems: "center", padding: "18px 0", borderBottom: `2px solid ${LINE}` }}>
      <div style={{ display: "flex", width: 170, flexShrink: 0, fontSize: 24, color: MUTED }}>{left}</div>
      <div style={{ display: "flex", flexGrow: 1, fontSize: 30 }}>{middle}</div>
      <div style={{ display: "flex", fontSize: 30, fontWeight: 700, color: color || INK }}>{right}</div>
    </div>
  );
}

// Player -----------------------------------------------------------------------

function playerCard(r, n, images, lang = "fr") {
  const p = r.player, s = r.seasonStats, power = r.power;
  const copy = cardCopy(lang);
  const num = (v, d = 0) => fr(v, d, lang);
  if (n === 1)
    return (
      <Frame report={r} n={n} lang={lang} subtitle={[p.team?.name, p.team?.league].filter(Boolean).join(" · ")}>
        <div style={{ display: "flex", alignItems: "center" }}>
          <Img src={p.imageUrl} images={images} size={280} name={p.name} />
          <div style={{ display: "flex", flexDirection: "column", marginLeft: 48 }}>
            <div style={{ display: "flex", fontSize: 56, fontWeight: 700 }}>{p.name}</div>
            <div style={{ display: "flex", fontSize: 30, color: SOFT, marginTop: 10 }}>
              {[
                cardPosition(p.position, lang),
                p.age != null ? cardFormat(copy.ageYears, { age: p.age }) : null,
                p.country ? localizeCountry(p.country, lang) : null,
              ].filter(Boolean).join(" · ")}
            </div>
            {p.contractUntil ? <div style={{ display: "flex", fontSize: 26, color: MUTED, marginTop: 8 }}>{cardFormat(copy.contractUntil, { year: p.contractUntil.slice(0, 4) })}</div> : null}
          </div>
        </div>
        <div style={{ display: "flex", flexDirection: "column", marginTop: 56, padding: "36px 40px", background: PANEL, borderRadius: 28 }}>
          <div style={{ display: "flex", fontSize: 28, color: MUTED }}>{copy.seasonVegaScore}</div>
          <div style={{ display: "flex", alignItems: "flex-end", marginTop: 6 }}>
            <div style={{ display: "flex", fontSize: 150, fontWeight: 700, color: ACCENT, lineHeight: 1 }}>{power?.score != null ? num(power.score, 0) : "—"}</div>
            <div style={{ display: "flex", fontSize: 40, color: MUTED, marginLeft: 12, marginBottom: 18 }}>/100</div>
          </div>
          <div style={{ display: "flex", fontSize: 30, marginTop: 14 }}>
            {power
              ? cardFormat(copy.rankVegaAndPos, {
                  rank: cardOrdinal(power.rank, lang),
                  roleRank: cardOrdinal(power.roleRank, lang),
                  prov: power.provisional ? copy.provisionalSuffix : "",
                })
              : copy.unrankedYet}
          </div>
        </div>
        <div style={{ display: "flex", justifyContent: "space-between", marginTop: 36 }}>
          {[[copy.matchesLabel, num(s.matches)], [copy.minutesLabel, num(s.minutes)], [copy.goals, num(s.totals.goals)], [copy.assists, num(s.totals.assists)]].map(([label, value]) => (
            <div key={label} style={{ display: "flex", flexDirection: "column", alignItems: "center", width: 220 }}>
              <div style={{ display: "flex", fontSize: 56, fontWeight: 700 }}>{value}</div>
              <div style={{ display: "flex", fontSize: 24, color: MUTED }}>{label}</div>
            </div>
          ))}
        </div>
      </Frame>
    );
  if (n === 2)
    return (
      <Frame report={r} n={n} lang={lang} subtitle={`${r.season} · ${copy.allComps} · ${num(s.minutes)} ${copy.minUnit}`}>
        <Tiles width={452} items={[
          { label: copy.goals, value: num(s.totals.goals), sub: `${num(s.per90.goals, 2)} ${copy.per90Min}` },
          { label: copy.assists, value: num(s.totals.assists), sub: `${num(s.per90.assists, 2)} ${copy.per90Min}` },
          { label: "xG", value: num(s.totals.xg, 1), sub: `${num(s.per90.xg, 2)} ${copy.per90Min}` },
          { label: "xA", value: num(s.totals.xa, 1), sub: `${num(s.per90.xa, 2)} ${copy.per90Min}` },
          { label: copy.shotsOnTargetPair, value: `${num(s.totals.shots)} (${num(s.totals.shotsOnTarget)})`, sub: `${num(s.per90.shots, 1)} ${copy.per90Min}` },
          { label: copy.vegaScore, value: power?.score == null ? "—" : num(power.score, 0), sub: power?.score == null ? copy.unrankedYet : "/100", color: gradeColor(power?.score) },
        ]} />
      </Frame>
    );
  if (n === 3)
    return (
      <Frame report={r} n={n} lang={lang} subtitle={power ? cardFormat(copy.rolePercentileSub, { count: num(power.roleCount) }) : ""}>
        {power?.blocks?.length ? power.blocks.map((b) => (
          <HBar key={b.key} label={cardPhase(b.label, lang)} value={b.percentile} text={b.percentile == null ? "—" : cardFormat(copy.percentileSuffix, { ordinal: cardOrdinal(Math.round(b.percentile), lang), value: num(b.percentile, 0) })}
            color={b.percentile >= 80 ? ACCENT : b.percentile < 30 ? WARM : SOFT} />
        )) : <Empty text={copy.profileUnavailable} />}
      </Frame>
    );
  if (n === 4) {
    const rows = r.last;
    return (
      <Frame report={r} n={n} lang={lang} subtitle={copy.last10Sub}>
        {rows.length ? (
          <div style={{ display: "flex", flexDirection: "column" }}>
            {rows.map((a) => (
              <div key={a.matchId} style={{ display: "flex", alignItems: "center", marginBottom: 20 }}>
                <div style={{ display: "flex", width: 330, flexShrink: 0, fontSize: 26, overflow: "hidden", whiteSpace: "nowrap" }}>{`${a.home ? "" : "@ "}${a.opponent || "?"}`}</div>
                <div style={{ display: "flex", width: 90, flexShrink: 0, fontSize: 24, color: resultColor(a.result) }}>{a.score || ""}</div>
                <div style={{ display: "flex", flexGrow: 1, flexBasis: 0, minWidth: 0, height: 34, background: PANEL, borderRadius: 10, marginRight: 16 }}>
                  <div style={{ display: "flex", width: `${Math.max(2, Math.round(a.grade ?? 0))}%`, height: 34, borderRadius: 10, background: gradeColor(a.grade) }} />
                </div>
                <div style={{ display: "flex", width: 80, flexShrink: 0, justifyContent: "flex-end", fontSize: 30, fontWeight: 700, color: gradeColor(a.grade) }}>{a.grade == null ? "—" : num(a.grade, 0)}</div>
              </div>
            ))}
          </div>
        ) : <Empty text={copy.noGradedSeason} />}
      </Frame>
    );
  }
  if (n === 5) {
    const history = r.values.history;
    if (history.length < 2)
      return <Frame report={r} n={n} lang={lang}><Empty text={copy.noValuation} /></Frame>;
    // The clubs he joined float above the curve at the date of each transfer, as on the player
    // page: a badge of 52 px on a stem; the panel grows by what a stack of badges needs.
    const clubs = r.values.clubs || [], radius = 26, side = clubs.length ? radius + 6 : 10;
    const w = 936, plot = 560, times = history.map((v) => Date.parse(v.date)), max = Math.max(...history.map((v) => v.valueEur));
    const t0 = Math.min(...times), last = Math.max(...times), t1 = Math.max(last, ...clubs.map((c) => Date.parse(c.at)));
    const x = (t) => ((t - t0) / Math.max(1, t1 - t0)) * (w - 2 * side) + side, rise = (v) => (v / max) * (plot - 60);
    const loose = placeBadges(history.map((v, i) => ({ x: x(times[i]), y: plot - 20 - rise(v.valueEur) })), clubs.map((c) => ({ x: x(Date.parse(c.at)) })),
      { radius, gap: 12, margin: 4, spacing: 6 });
    const lift = Math.min(150, Math.ceil(badgeOverflow(loose, radius, 10))), h = plot + lift;
    const y = (v) => h - 20 - rise(v);
    const spots = loose.map((spot) => ({ x: spot.x, y: Math.max(radius + 4, spot.y + lift), footY: spot.footY + lift }));
    const path = history.map((v, i) => `${i ? "L" : "M"} ${x(times[i]).toFixed(1)} ${y(v.valueEur).toFixed(1)}`).join(" ");
    return (
      <Frame report={r} n={n} lang={lang} subtitle={cardFormat(copy.valuationsSince, { count: history.length, year: history[0].date.slice(0, 4) })}>
        <div style={{ display: "flex", alignItems: "flex-end" }}>
          <div style={{ display: "flex", fontSize: 110, fontWeight: 700, color: ACCENT }}>{money(r.values.current?.valueEur, lang)}</div>
          <div style={{ display: "flex", fontSize: 28, color: MUTED, marginLeft: 20, marginBottom: 22 }}>{day(r.values.current?.date, lang)}</div>
        </div>
        <div style={{ display: "flex", position: "relative", width: w, height: h, marginTop: 30, background: PANEL, borderRadius: 24 }}>
          <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`}>
            <path d={`${path} L ${x(last).toFixed(1)} ${h - 20} L ${x(t0).toFixed(1)} ${h - 20} Z`} fill="rgba(60,150,231,0.18)" />
            <path d={path} stroke={ACCENT} strokeWidth="6" fill="none" />
            {t1 > last ? <path d={`M ${x(last).toFixed(1)} ${y(history.at(-1).valueEur).toFixed(1)} L ${x(t1).toFixed(1)} ${y(history.at(-1).valueEur).toFixed(1)}`} stroke={ACCENT} strokeWidth="6" strokeDasharray="4 14" fill="none" /> : null}
            {spots.map((spot, i) => <path key={`s${i}`} d={`M ${spot.x.toFixed(1)} ${spot.footY.toFixed(1)} L ${spot.x.toFixed(1)} ${(spot.y + radius).toFixed(1)}`} stroke={ACCENT} strokeWidth="2" fill="none" />)}
            {spots.map((spot, i) => <circle key={`f${i}`} cx={spot.x} cy={spot.footY} r="8" fill={PANEL} stroke={ACCENT} strokeWidth="4" />)}
          </svg>
          {spots.map((spot, i) => {
            const data = clubs[i].imageUrl && images?.[clubs[i].imageUrl];
            return (
              <div key={`b${i}`} style={{ display: "flex", position: "absolute", left: spot.x - radius, top: spot.y - radius, width: 2 * radius, height: 2 * radius, borderRadius: radius,
                background: BG, border: `2px solid ${ACCENT}`, alignItems: "center", justifyContent: "center", color: SOFT, fontSize: 18, fontWeight: 700 }}>
                {data ? <img src={data} width={34} height={34} style={{ width: 34, height: 34, objectFit: "contain" }} /> : initials(clubs[i].name)}
              </div>
            );
          })}
        </div>
        <div style={{ display: "flex", justifyContent: "space-between", fontSize: 24, color: MUTED, marginTop: 14 }}>
          <div style={{ display: "flex" }}>{history[0].date.slice(0, 4)}</div>
          <div style={{ display: "flex" }}>{`${copy.maxLabel} ${money(max, lang)}`}</div>
          <div style={{ display: "flex" }}>{history.at(-1).date.slice(0, 4)}</div>
        </div>
      </Frame>
    );
  }
  return (
    <Frame report={r} n={n} lang={lang} subtitle={copy.best3Sub}>
      {r.best.length ? r.best.map((a, i) => (
        <div key={a.matchId} style={{ display: "flex", alignItems: "center", padding: "30px 34px", background: PANEL, borderRadius: 26, marginBottom: 26 }}>
          <div style={{ display: "flex", fontSize: 64, fontWeight: 700, color: MUTED, width: 70 }}>{String(i + 1)}</div>
          <div style={{ display: "flex", flexDirection: "column", flexGrow: 1 }}>
            <div style={{ display: "flex", fontSize: 34, fontWeight: 700 }}>{`${a.home ? copy.vsWord : copy.atWord} ${a.opponent || "?"} · ${a.score || ""}`}</div>
            <div style={{ display: "flex", fontSize: 24, color: MUTED, marginTop: 6 }}>{`${day(a.date, lang)} · ${a.league || ""}`}</div>
            <div style={{ display: "flex", fontSize: 26, color: SOFT, marginTop: 10 }}>
              {`${cardFormat(copy.goalsShort, { count: a.goals })} · ${cardFormat(copy.assistsShort, { count: a.assists })} · ${num(a.xg, 2)} xG · ${cardFormat(copy.shotsShort, { count: a.shots })} · ${a.minutes} ${copy.minUnit}`}
            </div>
          </div>
          <Pill value={a.grade} size={44} lang={lang} />
        </div>
      )) : <Empty text={copy.noGradedSeason} />}
    </Frame>
  );
}

// Club -------------------------------------------------------------------------

function clubCard(r, n, images, lang = "fr") {
  const c = r.club, rec = r.record;
  const copy = cardCopy(lang);
  const num = (v, d = 0) => fr(v, d, lang);
  if (n === 1)
    return (
      <Frame report={r} n={n} lang={lang} subtitle={[c.league, r.season].filter(Boolean).join(" · ")}>
        <div style={{ display: "flex", alignItems: "center" }}>
          <Img src={c.imageUrl} images={images} size={240} round={false} name={c.name} />
          <div style={{ display: "flex", flexDirection: "column", marginLeft: 48 }}>
            <div style={{ display: "flex", fontSize: 60, fontWeight: 700 }}>{c.name}</div>
            <div style={{ display: "flex", fontSize: 30, color: SOFT, marginTop: 10 }}>
              {r.outlook
                ? cardFormat(copy.clubLeagueRank, {
                    rank: cardOrdinal(r.outlook.position, lang),
                    league: c.league || copy.clubDefaultLeague,
                    pts: r.outlook.points,
                  })
                : c.league || ""}
            </div>
          </div>
        </div>
        <div style={{ display: "flex", flexDirection: "column", marginTop: 56, padding: "36px 40px", background: PANEL, borderRadius: 28 }}>
          <div style={{ display: "flex", fontSize: 28, color: MUTED }}>{copy.clubVegaScore}</div>
          <div style={{ display: "flex", alignItems: "flex-end", marginTop: 6 }}>
            <div style={{ display: "flex", fontSize: 150, fontWeight: 700, color: ACCENT, lineHeight: 1 }}>{r.power?.score != null ? num(r.power.score, 0) : "—"}</div>
            <div style={{ display: "flex", fontSize: 40, color: MUTED, marginLeft: 12, marginBottom: 18 }}>/100</div>
          </div>
          <div style={{ display: "flex", fontSize: 30, marginTop: 14 }}>
            {r.power
              ? cardFormat(copy.clubPowerLine, {
                  rank: cardOrdinal(r.power.rank, lang),
                  ranking: copy.powerRanking,
                  elo: num(r.power.elo),
                  delta: `${r.power.eloChange >= 0 ? "+" : ""}${num(r.power.eloChange)}`,
                })
              : copy.clubOutsideTop200}
          </div>
        </div>
        <div style={{ display: "flex", justifyContent: "space-between", marginTop: 36 }}>
          {[[copy.matchesLabel, num(rec.matches)], [copy.recordWdl, `${rec.wins}-${rec.draws}-${rec.losses}`], [copy.goals, `${rec.goalsFor}-${rec.goalsAgainst}`], ["xG", `${num(rec.xgFor, 0)}-${num(rec.xgAgainst, 0)}`]].map(([label, value]) => (
            <div key={label} style={{ display: "flex", flexDirection: "column", alignItems: "center", width: 220 }}>
              <div style={{ display: "flex", fontSize: 50, fontWeight: 700 }}>{value}</div>
              <div style={{ display: "flex", fontSize: 24, color: MUTED }}>{label}</div>
            </div>
          ))}
        </div>
      </Frame>
    );
  if (n === 2)
    return (
      <Frame report={r} n={n} lang={lang} subtitle={copy.allComps}>
        <div style={{ display: "flex", marginBottom: 26 }}>
          {r.form.map((m) => (
            <div key={m.id} style={{ display: "flex", width: 76, height: 76, marginRight: 14, borderRadius: 16, background: resultColor(m.result), alignItems: "center",
              justifyContent: "center", fontSize: 36, fontWeight: 700, color: BG }}>{cardResultLetter(m.result, lang)}</div>
          ))}
        </div>
        {r.form.slice().reverse().slice(0, 8).map((m) => (
          <MatchRow key={m.id} left={day(m.date, lang)} middle={`${m.home ? "" : "@ "}${m.opponent.name || "?"}`} right={`${m.scored}-${m.conceded}`} color={resultColor(m.result)} />
        ))}
      </Frame>
    );
  if (n === 3) {
    const rows = r.form;
    const max = Math.max(1, ...rows.map((m) => Math.max(m.xgFor ?? 0, m.xgAgainst ?? 0)));
    return (
      <Frame report={r} n={n} lang={lang} subtitle={`${copy.season} : ${num(rec.xgFor, 1)} xG / ${num(rec.xgAgainst, 1)} xG · ${rec.goalsFor} / ${rec.goalsAgainst}`}>
        {rows.map((m) => (
          <div key={m.id} style={{ display: "flex", alignItems: "center", marginBottom: 18 }}>
            <div style={{ display: "flex", width: 300, flexShrink: 0, fontSize: 24, overflow: "hidden", whiteSpace: "nowrap" }}>{`${m.home ? "" : "@ "}${m.opponent.name || "?"}`}</div>
            <div style={{ display: "flex", flexDirection: "column", flexGrow: 1 }}>
              <div style={{ display: "flex", height: 18, width: `${Math.round(((m.xgFor ?? 0) / max) * 100)}%`, background: ACCENT, borderRadius: 9 }} />
              <div style={{ display: "flex", height: 18, width: `${Math.round(((m.xgAgainst ?? 0) / max) * 100)}%`, background: WARM, borderRadius: 9, marginTop: 6 }} />
            </div>
            <div style={{ display: "flex", width: 150, flexShrink: 0, justifyContent: "flex-end", fontSize: 26, fontWeight: 700 }}>{`${num(m.xgFor, 1)} – ${num(m.xgAgainst, 1)}`}</div>
          </div>
        ))}
        <div style={{ display: "flex", fontSize: 24, color: MUTED, marginTop: 10 }}>
          <div style={{ display: "flex", width: 22, height: 22, background: ACCENT, borderRadius: 6, marginRight: 10 }} />
          <div style={{ display: "flex", marginRight: 30 }}>{copy.xgFor}</div>
          <div style={{ display: "flex", width: 22, height: 22, background: WARM, borderRadius: 6, marginRight: 10 }} />
          <div style={{ display: "flex" }}>{copy.xgAgainst}</div>
        </div>
      </Frame>
    );
  }
  if (n === 4)
    return (
      <Frame report={r} n={n} lang={lang} subtitle={copy.matchGrade}>
        {r.top.length ? r.top.map((p, i) => (
          <div key={p.id} style={{ display: "flex", alignItems: "center", padding: "20px 0", borderBottom: `2px solid ${LINE}` }}>
            <div style={{ display: "flex", width: 56, fontSize: 36, fontWeight: 700, color: MUTED }}>{String(i + 1)}</div>
            <Img src={p.imageUrl} images={images} size={96} name={p.name} />
            <div style={{ display: "flex", flexDirection: "column", flexGrow: 1, marginLeft: 26 }}>
              <div style={{ display: "flex", fontSize: 34, fontWeight: 700 }}>{p.name}</div>
              <div style={{ display: "flex", fontSize: 24, color: MUTED, marginTop: 4 }}>{`${cardFormat(copy.matchesLong, { count: p.matches })} · ${num(p.minutes)} ${copy.minUnit} · ${cardFormat(copy.goalsShort, { count: p.goals })} · ${cardFormat(copy.assistsShort, { count: p.assists })}`}</div>
            </div>
            <Pill value={p.grade} scale={10} lang={lang} />
          </div>
        )) : <Empty text={copy.notEnoughGraded} />}
      </Frame>
    );
  if (n === 5) {
    const o = r.outlook;
    if (!o) return <Frame report={r} n={n} lang={lang}><Empty text={copy.noProjection} /></Frame>;
    return (
      <Frame report={r} n={n} lang={lang} subtitle={cardFormat(copy.simsSub, { league: c.league, played: o.played, replays: num(o.replays) })}>
        <Tiles width={452} items={[
          { label: copy.projectedPoints, value: num(o.projectedPoints, 0), sub: cardFormat(copy.ptsRankSub, { points: o.points, position: o.position }) },
          { label: copy.champion, value: chance(o.title, lang), color: ACCENT },
          { label: copy.top4, value: chance(o.top4, lang) },
          { label: copy.relegation, value: chance(o.relegation, lang), color: o.relegation >= 20 ? WARM : INK, sub: copy.bottom3 },
        ]} />
      </Frame>
    );
  }
  return (
    <Frame report={r} n={n} lang={lang} subtitle={copy.vegaAnalysis}>
      {r.upcoming.length ? r.upcoming.map((m) => (
        <div key={m.id} style={{ display: "flex", flexDirection: "column", padding: "28px 32px", background: PANEL, borderRadius: 24, marginBottom: 24 }}>
          <div style={{ display: "flex", alignItems: "center" }}>
            <Img src={m.opponentImageUrl} images={images} size={72} round={false} name={m.opponent} />
            <div style={{ display: "flex", flexDirection: "column", marginLeft: 22 }}>
              <div style={{ display: "flex", fontSize: 34, fontWeight: 700 }}>{`${m.home ? "" : "@ "}${m.opponent || "?"}`}</div>
              <div style={{ display: "flex", fontSize: 24, color: MUTED }}>{`${day(m.date, lang)} · ${m.league || ""}`}</div>
            </div>
          </div>
          {m.win != null ? (
            <div style={{ display: "flex", marginTop: 22, height: 54, borderRadius: 12 }}>
              {[[copy.winLabel, m.win, WIN], [copy.drawLabel, m.draw, DRAW], [copy.lossLabel, m.loss, LOSS]].map(([label, value, color]) => (
                <div key={label} style={{ display: "flex", width: `${Math.max(value, 8)}%`, background: color, alignItems: "center", justifyContent: "center", fontSize: 24, fontWeight: 700, color: BG }}>
                  {`${value} %`}
                </div>
              ))}
            </div>
          ) : <div style={{ display: "flex", marginTop: 16, fontSize: 24, color: MUTED }}>{copy.noForecastYet}</div>}
        </div>
      )) : <Empty text={copy.noScheduledMatches} />}
    </Frame>
  );
}

// Match ------------------------------------------------------------------------

function matchCard(r, n, images, lang = "fr") {
  const m = r.match;
  const copy = cardCopy(lang);
  const num = (v, d = 0) => fr(v, d, lang);
  const header = (
    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 34 }}>
      <div style={{ display: "flex", alignItems: "center" }}>
        <Img src={m.home.imageUrl} images={images} size={64} round={false} name={m.home.name} />
        <div style={{ display: "flex", fontSize: 30, fontWeight: 700, marginLeft: 16 }}>{m.home.name}</div>
      </div>
      <div style={{ display: "flex", alignItems: "center" }}>
        <div style={{ display: "flex", fontSize: 30, fontWeight: 700, marginRight: 16 }}>{m.away.name}</div>
        <Img src={m.away.imageUrl} images={images} size={64} round={false} name={m.away.name} />
      </div>
    </div>
  );
  if (n === 1)
    return (
      <Frame report={r} n={n} lang={lang} subtitle={[m.league, m.round ? cardFormat(copy.round, { round: m.round }) : null, day(m.date, lang)].filter(Boolean).join(" · ")}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginTop: 30 }}>
          {[m.home, m.away].map((side, i) => (
            <div key={i} style={{ display: "flex", flexDirection: "column", alignItems: "center", width: 330 }}>
              <Img src={side.imageUrl} images={images} size={220} round={false} name={side.name} />
              <div style={{ display: "flex", fontSize: 38, fontWeight: 700, marginTop: 24, textAlign: "center" }}>{side.name}</div>
            </div>
          ))}
        </div>
        <div style={{ display: "flex", justifyContent: "center", fontSize: 190, fontWeight: 700, marginTop: 30 }}>
          {m.home.score == null ? "–" : `${m.home.score} – ${m.away.score}`}
        </div>
        <div style={{ display: "flex", justifyContent: "center", fontSize: 32, color: MUTED, marginTop: 10 }}>
          {r.xg ? `xG ${num(r.xg.home, 2)} – ${num(r.xg.away, 2)}` : ""}
        </div>
        <div style={{ display: "flex", justifyContent: "center", fontSize: 26, color: MUTED, marginTop: 30 }}>{[m.stadium, m.referee ? `${m.referee}` : null].filter(Boolean).join(" · ")}</div>
      </Frame>
    );
  if (n === 2)
    return (
      <Frame report={r} n={n} lang={lang}>
        {header}
        {r.stats.length ? r.stats.slice(0, 9).map((s) => {
          const total = (s.home ?? 0) + (s.away ?? 0) || 1;
          const text = (v) => (s.format === "decimal" ? num(v, 2) : s.format === "percent" ? `${num(v)} %` : num(v));
          return (
            <div key={s.key} style={{ display: "flex", flexDirection: "column", marginBottom: 22 }}>
              <div style={{ display: "flex", justifyContent: "space-between", fontSize: 30 }}>
                <div style={{ display: "flex", fontWeight: 700 }}>{text(s.home)}</div>
                <div style={{ display: "flex", color: MUTED }}>{cardMatchStat(s.label, lang)}</div>
                <div style={{ display: "flex", fontWeight: 700 }}>{text(s.away)}</div>
              </div>
              <div style={{ display: "flex", height: 16, marginTop: 8, borderRadius: 8, background: PANEL }}>
                <div style={{ display: "flex", width: `${Math.round(((s.home ?? 0) / total) * 100)}%`, background: ACCENT, borderRadius: 8 }} />
                <div style={{ display: "flex", flexGrow: 1 }} />
                <div style={{ display: "flex", width: `${Math.round(((s.away ?? 0) / total) * 100)}%`, background: WARM, borderRadius: 8 }} />
              </div>
            </div>
          );
        }) : <Empty text={copy.statsUnavailable} />}
      </Frame>
    );
  if (n === 3) {
    const pts = r.timeline;
    if (pts.length < 2) return <Frame report={r} n={n} lang={lang}><Empty text={copy.timelineUnavailable} /></Frame>;
    const w = 936, h = 640, last = Math.max(...pts.map((p) => p.minute), 90);
    const x = (minute) => (minute / last) * w;
    const band = (from, to) => {
      const top = pts.map((p) => `${x(p.minute).toFixed(1)} ${(h * to(p)).toFixed(1)}`);
      const bottom = pts.slice().reverse().map((p) => `${x(p.minute).toFixed(1)} ${(h * from(p)).toFixed(1)}`);
      return `M ${top.join(" L ")} L ${bottom.join(" L ")} Z`;
    };
    return (
      <Frame report={r} n={n} lang={lang} subtitle={copy.winProbSub}>
        {header}
        <div style={{ display: "flex", background: PANEL, borderRadius: 20 }}>
          <svg width={w} height={h} viewBox={`0 0 ${w} ${h}`}>
            <path d={band(() => 0, (p) => p.home)} fill={ACCENT} />
            <path d={band((p) => p.home, (p) => p.home + p.draw)} fill="#2A3342" />
            <path d={band((p) => p.home + p.draw, () => 1)} fill={WARM} />
            {r.events.filter((e) => e.kind === "goal").map((e, i) => (
              <path key={i} d={`M ${x(Math.min(e.minute, last)).toFixed(1)} 0 L ${x(Math.min(e.minute, last)).toFixed(1)} ${h}`} stroke={INK} strokeWidth="3" strokeDasharray="10 8" />
            ))}
          </svg>
        </div>
        <div style={{ display: "flex", justifyContent: "space-between", fontSize: 24, color: MUTED, marginTop: 14 }}>
          <div style={{ display: "flex" }}>{`${r.before?.home ?? "—"} % · ${r.before?.draw ?? "—"} % · ${r.before?.away ?? "—"} %`}</div>
          <div style={{ display: "flex" }}>{copy.dashedGoals}</div>
        </div>
      </Frame>
    );
  }
  if (n === 4)
    return (
      <Frame report={r} n={n} lang={lang} subtitle={copy.matchGrade}>
        {[["home", m.home], ["away", m.away]].map(([side, team]) => (
          <div key={side} style={{ display: "flex", flexDirection: "column", marginBottom: 30 }}>
            <div style={{ display: "flex", alignItems: "center", marginBottom: 12 }}>
              <Img src={team.imageUrl} images={images} size={52} round={false} name={team.name} />
              <div style={{ display: "flex", fontSize: 30, fontWeight: 700, marginLeft: 14 }}>{team.name}</div>
            </div>
            {r.best[side].map((p) => (
              <div key={p.id} style={{ display: "flex", alignItems: "center", padding: "14px 0", borderBottom: `2px solid ${LINE}` }}>
                <Img src={p.imageUrl} images={images} size={72} name={p.name} />
                <div style={{ display: "flex", flexDirection: "column", flexGrow: 1, marginLeft: 20 }}>
                  <div style={{ display: "flex", fontSize: 30, fontWeight: 700 }}>{p.name}</div>
                  <div style={{ display: "flex", fontSize: 22, color: MUTED }}>
                    {[
                      cardPosition(p.position, lang),
                      `${p.minutes} ${copy.minUnit}`,
                      p.goals ? cardFormat(copy.goalsShort, { count: p.goals }) : null,
                      p.assists ? cardFormat(copy.assistsShort, { count: p.assists }) : null,
                    ].filter(Boolean).join(" · ")}
                  </div>
                </div>
                <Pill value={matchGradeForDisplay(p)} size={30} scale={10} lang={lang} />
              </div>
            ))}
          </div>
        ))}
      </Frame>
    );
  if (n === 5) {
    const b = r.before;
    if (!b) return <Frame report={r} n={n} lang={lang}><Empty text={copy.noMatchForecast} /></Frame>;
    const result = m.home.score == null ? null : m.home.score > m.away.score ? "home" : m.home.score < m.away.score ? "away" : "draw";
    return (
      <Frame report={r} n={n} lang={lang} subtitle={copy.vegaAnalysis}>
        {header}
        {[["home", m.home.name, ACCENT], ["draw", copy.drawLabel, SOFT], ["away", m.away.name, WARM]].map(([key, label, color]) => (
          <HBar key={key} label={`${label}${result === key ? " ✓" : ""}`} value={b[key]} text={`${b[key]} %`} color={color} />
        ))}
        <div style={{ display: "flex", flexDirection: "column", marginTop: 20, padding: "28px 32px", background: PANEL, borderRadius: 24 }}>
          <div style={{ display: "flex", fontSize: 28, color: MUTED }}>{copy.matchFallback}</div>
          <div style={{ display: "flex", fontSize: 48, fontWeight: 700, marginTop: 6 }}>{m.home.score == null ? copy.upcoming : `${m.home.score} – ${m.away.score}`}</div>
          {r.xg ? <div style={{ display: "flex", fontSize: 26, color: MUTED, marginTop: 6 }}>{`xG ${num(r.xg.home, 2)} – ${num(r.xg.away, 2)}`}</div> : null}
        </div>
      </Frame>
    );
  }
  const p = r.playerOfMatch;
  if (!p) return <Frame report={r} n={n} lang={lang}><Empty text={copy.noMatchGrades} /></Frame>;
  const grade = matchGradeForDisplay(p);
  return (
    <Frame report={r} n={n} lang={lang} subtitle={copy.bestMatchGrade}>
      <div style={{ display: "flex", flexDirection: "column", alignItems: "center", marginTop: 20 }}>
        <Img src={p.imageUrl} images={images} size={320} name={p.name} />
        <div style={{ display: "flex", fontSize: 60, fontWeight: 700, marginTop: 34 }}>{p.name}</div>
        <div style={{ display: "flex", fontSize: 30, color: SOFT, marginTop: 10 }}>{[p.team, cardPosition(p.position, lang)].filter(Boolean).join(" · ")}</div>
        <div style={{ display: "flex", alignItems: "flex-end", marginTop: 40 }}>
          <div style={{ display: "flex", fontSize: 160, fontWeight: 700, color: gradeColor(grade), lineHeight: 1 }}>{num(grade, 0)}</div>
          <div style={{ display: "flex", fontSize: 40, color: MUTED, marginLeft: 12, marginBottom: 20 }}>/100</div>
        </div>
        <div style={{ display: "flex", fontSize: 30, color: SOFT, marginTop: 24 }}>
          {`${p.minutes} ${copy.minUnit} · ${cardFormat(copy.goalsShort, { count: p.goals })} · ${cardFormat(copy.assistsShort, { count: p.assists })}`}
        </div>
      </div>
    </Frame>
  );
}

export function card(report, n, images = {}, lang = "fr") {
  if (report.kind === "player") return playerCard(report, n, images, lang);
  if (report.kind === "club") return clubCard(report, n, images, lang);
  return matchCard(report, n, images, lang);
}

/** The image URLs a card draws (fetched beforehand by the route). */
export function cardImages(report, n) {
  if (report.kind === "player") return n === 1 ? [report.player.imageUrl] : n === 5 ? (report.values.clubs || []).map((c) => c.imageUrl) : [];
  if (report.kind === "club")
    return n === 1 ? [report.club.imageUrl] : n === 4 ? report.top.map((p) => p.imageUrl) : n === 6 ? report.upcoming.map((m) => m.opponentImageUrl) : [];
  const m = report.match, teams = [m.home.imageUrl, m.away.imageUrl];
  if (n === 4) return [...teams, ...report.best.home.map((p) => p.imageUrl), ...report.best.away.map((p) => p.imageUrl)];
  if (n === 6) return report.playerOfMatch ? [report.playerOfMatch.imageUrl] : [];
  return teams;
}
