"use client";
// Worldwide Fantasy Leagues hub on /compte (#fantasy):
// - Featured Fantasy Premier League live API sync card
// - All-countries hub (28+ leagues from USA to France, Spain, Germany, Italy, Portugal,
//   Brazil, Argentina, Mexico, Saudi Arabia, Norway, Sweden, Netherlands, Belgium, etc.)
// - Live API sync (FPL, Cartola FC with team search, Liga Portugal, Saudi Pro League,
//   Eliteserien, Allsvenskan, public Fantrax leagues with team picker)
// - Interactive Squad Builder + Bulk Roster Paste Importer for private-API leagues
//   (MLS Fantasy, MPG, LaLiga Fantasy, Biwenger, Bundesliga Fantasy, Kickbase,
//   Fantacalcio, Scorito, UCL Fantasy, Gran DT, Liga MX, etc.)
import "../../fantasy-club.css";
import { useEffect, useId, useMemo, useState } from "react";
import Link from "next/link";
import {
  Bookmark,
  Check,
  CircleCheck,
  CircleHelp,
  ClipboardPaste,
  Copy,
  ExternalLink,
  GripVertical,
  Loader2,
  MousePointerClick,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
  Users,
  X,
} from "lucide-react";
import { Media } from "../UI.jsx";
import NationalFlag from "../NationalFlag.jsx";
import { SectionHead } from "./AccountUI.jsx";
import {
  FANTASY_BY_ID,
  FANTASY_REGIONS,
  filterFantasyProviders,
  orderedSecondaryFantasyProviders,
} from "../../services/fantasy-leagues.js";
import { buildBookmarkletCode, parseImportedRosterParam } from "../../services/fantasy-squads.js";
import { resolveFantasyRoster, searchCartolaTeams } from "../../services/fantasy-client.js";
import { searchIdentities } from "../../services/global-search-client.js";
import { countryFlag } from "../../services/home-country.js";
import { localizeCountry } from "../../i18n/countries.js";
import { useI18n } from "../../i18n/I18nProvider.jsx";

function Feedback({ error, saved, children }) {
  if (error) {
    return (
      <p className="account-error account-feedback" role="alert">
        {error}
      </p>
    );
  }
  if (!saved) return null;
  return (
    <p className="account-done account-feedback" role="status">
      <Check size={14} strokeWidth={2.2} aria-hidden="true" />
      <span>{children}</span>
    </p>
  );
}

function localizeSyncError(code, t, fallbackKey = "account.fantasy.syncFailed") {
  if (code === "INVALID_ID") return t("account.fantasy.invalidId");
  if (code === "TEAM_NOT_FOUND") return t("account.fantasy.teamNotFound");
  if (code === "PICKS_UNAVAILABLE") return t("account.fantasy.picksUnavailable");
  if (code === "EMPTY_ROSTER") return t("account.fantasy.pasteEmpty");
  return t(fallbackKey);
}

function CountryBadge({ code, featured = false }) {
  const flag = countryFlag(code);
  return (
    <span className={`account-league-code${featured ? " is-featured" : ""}`} aria-hidden="true">
      {flag && <NationalFlag code={flag} name={code} className="account-league-flag" />}
      <span>{code}</span>
    </span>
  );
}

/** Synced squad summary & player chip strip shown under any linked & populated fantasy team. */
function SyncedSquadPanel({ provider, squad, f, syncing, onRefresh, onEdit, t }) {
  const [expanded, setExpanded] = useState(false);
  if (!squad || !squad.players?.length) return null;
  const matched = squad.players.filter((p) => p.matched);
  const shown = expanded ? squad.players : squad.players.slice(0, 8);
  const moreCount = squad.players.length - shown.length;

  return (
    <div className="account-squad-panel">
      <div className="account-squad-head">
        <div className="account-squad-meta">
          <strong className="account-squad-name">{squad.teamName}</strong>
          <span className="account-squad-stats">
            {squad.managerName && <span>{squad.managerName}</span>}
            {squad.gameweek != null && (
              <span>{t("account.fantasy.gameweekShort", { gw: squad.gameweek })}</span>
            )}
            {squad.totalPoints != null && (
              <span>{t("account.fantasy.pointsShort", { pts: squad.totalPoints.toLocaleString() })}</span>
            )}
            {squad.overallRank != null && (
              <span>#{squad.overallRank.toLocaleString()}</span>
            )}
            <span className="account-pill account-pill-ok">
              {t("account.fantasy.matchedCount", {
                matched: matched.length,
                total: squad.players.length,
              })}
            </span>
          </span>
        </div>
        <div className="account-squad-actions">
          {provider.syncMode === "live_api" && onRefresh && (
            <button
              type="button"
              className="account-btn-outline account-btn-sm"
              onClick={onRefresh}
              disabled={syncing}
            >
              <RefreshCw
                size={13}
                strokeWidth={2}
                className={syncing ? "account-spin" : undefined}
                aria-hidden="true"
              />
              <span>{t("account.fantasy.refreshAction")}</span>
            </button>
          )}
          {onEdit && (
            <button type="button" className="account-btn-outline account-btn-sm" onClick={onEdit}>
              <Users size={13} strokeWidth={2} aria-hidden="true" />
              <span>{t("account.fantasy.editSquadAction")}</span>
            </button>
          )}
          {matched.length > 0 && (
            <>
              <Link
                prefetch={false}
                href={f.href("/clubs/", { clubsView: "fantasy" })}
                className="account-btn-outline account-btn-sm"
              >
                <span>{t("fantasyClub.analyzeClub")}</span>
              </Link>
              <Link
                prefetch={false}
                href={f.href("/joueurs/", { playersView: "lists" })}
                className="account-btn-ghost account-btn-sm"
              >
                <span>{t("account.fantasy.openWatchlist")}</span>
              </Link>
            </>
          )}
        </div>
      </div>

      <ul className="account-squad-chips">
        {shown.map((p, idx) => {
          const key = p.vegaPlayerId || `${p.externalId || p.name}-${idx}`;
          const label = p.vegaPlayerName || p.webName || p.name;
          const content = (
            <>
              {p.vegaImageUrl && (
                <Media name={label} url={p.vegaImageUrl} kind="player" size={20} className="account-squad-avatar" />
              )}
              <span className="account-squad-player-name">{label}</span>
              {p.isCaptain && <span className="account-squad-cap" title={t("account.fantasy.captainLabel")}>C</span>}
              {p.isBench && <span className="account-squad-bench">{t("account.fantasy.benchShort")}</span>}
            </>
          );
          return (
            <li
              key={key}
              className="account-squad-chip"
              data-matched={p.matched ? "true" : "false"}
              data-bench={p.isBench ? "true" : undefined}
              title={p.clubName || undefined}
            >
              {p.vegaPlayerId ? (
                <Link prefetch={false} href={f.href("/joueurs/", { id: p.vegaPlayerId })}>
                  {content}
                </Link>
              ) : (
                <span>{content}</span>
              )}
            </li>
          );
        })}
        {moreCount > 0 && (
          <li>
            <button
              type="button"
              className="account-squad-more"
              onClick={() => setExpanded(true)}
            >
              +{moreCount}
            </button>
          </li>
        )}
        {expanded && squad.players.length > 8 && (
          <li>
            <button
              type="button"
              className="account-squad-more"
              onClick={() => setExpanded(false)}
            >
              {t("account.fantasy.showLess")}
            </button>
          </li>
        )}
      </ul>
    </div>
  );
}

/** Inline Search + Paste Squad Builder for non-public-API countries (USA MLS, France MPG, Spain LaLiga, etc.). */
function SquadImportBuilder({ provider, teamId, existingSquad, season, onSave, onClose, t }) {
  const [tab, setTab] = useState("search");
  const [copiedBookmarklet, setCopiedBookmarklet] = useState(false);
  const bookmarkletHref = useMemo(() => {
    const origin = typeof window !== "undefined" ? window.location.origin : "https://vegasport.app";
    return buildBookmarkletCode(origin, provider.id);
  }, [provider.id]);
  const [players, setPlayers] = useState(() => existingSquad?.players || []);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState([]);
  const [searching, setSearching] = useState(false);
  const [pasteText, setPasteText] = useState("");
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState("");
  const [unmatched, setUnmatched] = useState([]);

  useEffect(() => {
    const q = searchQuery.trim();
    if (q.length < 2) {
      setSearchResults([]);
      setSearching(false);
      return undefined;
    }
    let active = true;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      setSearching(true);
      try {
        const res = await searchIdentities(q, season || "2026/2027", { signal: controller.signal });
        if (active) setSearchResults(res.players || []);
      } catch {
        if (active) setSearchResults([]);
      } finally {
        if (active) setSearching(false);
      }
    }, 240);
    return () => {
      active = false;
      clearTimeout(timer);
      controller.abort();
    };
  }, [searchQuery, season]);

  function addPickedPlayer(cand) {
    if (!cand?.id) return;
    if (players.some((p) => p.vegaPlayerId === cand.id)) return;
    if (players.length >= 30) return;
    setPlayers((prev) => [
      ...prev,
      {
        externalId: cand.id,
        name: cand.name,
        webName: cand.name,
        clubName: cand.meta || "",
        position: "",
        isCaptain: prev.length === 0,
        isViceCaptain: false,
        isBench: false,
        vegaPlayerId: cand.id,
        vegaPlayerName: cand.name,
        vegaImageUrl: cand.imageUrl || "",
        vegaTeamId: "",
        matched: true,
      },
    ]);
    setSearchQuery("");
    setSearchResults([]);
    setError("");
  }

  function removePlayer(index) {
    setPlayers((prev) => prev.filter((_, i) => i !== index));
  }

  function toggleCaptain(index) {
    setPlayers((prev) =>
      prev.map((p, i) => ({ ...p, isCaptain: i === index ? !p.isCaptain : false })),
    );
  }

  async function handlePasteImport() {
    setError("");
    setUnmatched([]);
    if (!pasteText.trim()) {
      setError(t("account.fantasy.pasteEmpty"));
      return;
    }
    setImporting(true);
    const res = await resolveFantasyRoster({
      providerId: provider.id,
      text: pasteText,
      season: season || "2026/2027",
    });
    setImporting(false);
    if (!res.ok) {
      setError(localizeSyncError(res.code, t, "account.fantasy.pasteFailed"));
      return;
    }
    const matched = res.players.filter((p) => p.matched);
    const missed = res.players.filter((p) => !p.matched).map((p) => p.name);
    setUnmatched(missed);
    if (matched.length) {
      setPlayers((prev) => {
        const next = [...prev];
        for (const p of matched) {
          if (next.length >= 30) break;
          if (!next.some((x) => x.vegaPlayerId === p.vegaPlayerId)) next.push(p);
        }
        return next;
      });
      setPasteText("");
      setTab("search");
    } else {
      setError(t("account.fantasy.noPlayersMatched"));
    }
  }

  async function handleSaveSquad() {
    if (!players.length) {
      setError(t("account.fantasy.emptySquadSave"));
      return;
    }
    // Enrich any search-picked players missing vegaTeamId via server resolver so fixture badges light up too.
    const needsClubIds = players.filter((p) => p.vegaPlayerId && !p.vegaTeamId);
    let finalPlayers = players;
    if (needsClubIds.length) {
      setImporting(true);
      const res = await resolveFantasyRoster({
        providerId: provider.id,
        names: needsClubIds.map((p) => p.vegaPlayerName || p.name),
        season: season || "2026/2027",
      });
      setImporting(false);
      if (res.ok && Array.isArray(res.players)) {
        const teamByPlayerId = new Map(
          res.players.filter((p) => p.vegaPlayerId && p.vegaTeamId).map((p) => [p.vegaPlayerId, p.vegaTeamId]),
        );
        finalPlayers = players.map((p) => ({
          ...p,
          vegaTeamId: p.vegaTeamId || teamByPlayerId.get(p.vegaPlayerId) || "",
        }));
      }
    }
    onSave(finalPlayers);
  }

  return (
    <div className="account-builder">
      <div className="account-builder-head">
        <div className="account-choice account-builder-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={tab === "search"}
            aria-pressed={tab === "search"}
            onClick={() => setTab("search")}
          >
            <Search size={13} strokeWidth={2} aria-hidden="true" />
            <span>{t("account.fantasy.tabSearch")}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "paste"}
            aria-pressed={tab === "paste"}
            onClick={() => setTab("paste")}
          >
            <ClipboardPaste size={13} strokeWidth={2} aria-hidden="true" />
            <span>{t("account.fantasy.tabPaste")}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "bookmarklet"}
            aria-pressed={tab === "bookmarklet"}
            onClick={() => setTab("bookmarklet")}
          >
            <MousePointerClick size={13} strokeWidth={2} aria-hidden="true" />
            <span>{t("account.fantasy.tabBookmarklet")}</span>
          </button>
        </div>
        <button type="button" className="account-btn-ghost account-btn-sm" onClick={onClose}>
          <X size={14} strokeWidth={2} aria-hidden="true" />
        </button>
      </div>

      {tab === "search" ? (
        <div className="account-builder-search">
          <div className="account-input-wrap">
            <input
              type="search"
              className="account-input account-input-sm"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder={t("account.fantasy.searchPlayerPlaceholder")}
              autoComplete="off"
            />
            {searching && <Loader2 size={14} className="account-input-icon account-spin" aria-hidden="true" />}
          </div>
          {searchResults.length > 0 && (
            <ul className="account-builder-results">
              {searchResults.map((cand) => {
                const added = players.some((p) => p.vegaPlayerId === cand.id);
                return (
                  <li key={cand.id}>
                    <button
                      type="button"
                      className="account-builder-result"
                      disabled={added}
                      onClick={() => addPickedPlayer(cand)}
                    >
                      <Media name={cand.name} url={cand.imageUrl} kind="player" size={24} />
                      <span className="account-builder-result-copy">
                        <strong>{cand.name}</strong>
                        {cand.meta && <small>{cand.meta}</small>}
                      </span>
                      <span className="account-builder-add">
                        {added ? <Check size={13} strokeWidth={2.4} /> : <Plus size={14} strokeWidth={2} />}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      ) : tab === "paste" ? (
        <div className="account-builder-paste">
          <textarea
            className="account-textarea"
            rows={4}
            value={pasteText}
            onChange={(e) => setPasteText(e.target.value)}
            placeholder={t("account.fantasy.pastePlaceholder")}
          />
          <div className="account-builder-paste-bar">
            <span className="account-hint">{t("account.fantasy.pasteHint")}</span>
            <button
              type="button"
              className="account-btn-outline account-btn-sm"
              onClick={handlePasteImport}
              disabled={importing || !pasteText.trim()}
            >
              {importing && <Loader2 size={13} className="account-spin" aria-hidden="true" />}
              <span>{t("account.fantasy.importAction")}</span>
            </button>
          </div>
        </div>
      ) : (
        <div className="fs-root fs-import">
          <div className="fs-drag">
            <a
              className="fs-bm"
              draggable="true"
              href={bookmarkletHref}
              onClick={(e) => e.preventDefault()}
            >
              <GripVertical size={14} aria-hidden="true" />
              <Bookmark size={14} aria-hidden="true" />
              <span>{t("account.fantasy.bookmarkletBtn")}</span>
            </a>
            <span className="fc-muted">{t("account.fantasy.bookmarkletTitle")}</span>
            <button
              type="button"
              className="fc-btn fc-btn--sm fc-end"
              onClick={() => {
                navigator.clipboard?.writeText(bookmarkletHref).then(() => {
                  setCopiedBookmarklet(true);
                  window.setTimeout(() => setCopiedBookmarklet(false), 2200);
                }).catch(() => {});
              }}
            >
              <Copy size={12} aria-hidden="true" />
              <span>
                {copiedBookmarklet
                  ? t("account.fantasy.bookmarkletCopied")
                  : t("account.fantasy.bookmarkletCopy")}
              </span>
            </button>
          </div>
          <p className="account-hint">{t("account.fantasy.bookmarkletDesc")}</p>
          <div className="fc-pills">
            {["MPG", "LaLiga Fantasy", "Biwenger", "Kickbase", "Bundesliga", "Fantacalcio", "MLS", "UCL"].map((s) => (
              <span key={s} className="fc-pill">
                {s}
              </span>
            ))}
          </div>
          <p className="fs-note">
            <ShieldCheck size={14} aria-hidden="true" />
            <span>{t("account.fantasy.bookmarkletPrivacy")}</span>
          </p>
        </div>
      )}

      {unmatched.length > 0 && (
        <p className="account-hint">
          {t("account.fantasy.unmatchedNote", { names: unmatched.join(", ") })}
        </p>
      )}
      {error && (
        <p className="account-error" role="alert">
          {error}
        </p>
      )}

      {players.length > 0 && (
        <ul className="account-squad-chips account-builder-chips">
          {players.map((p, idx) => (
            <li key={p.vegaPlayerId || `${p.name}-${idx}`} className="account-squad-chip is-editable" data-matched="true">
              <button
                type="button"
                className={`account-cap-toggle${p.isCaptain ? " is-captain" : ""}`}
                title={t("account.fantasy.toggleCaptainAria")}
                onClick={() => toggleCaptain(idx)}
              >
                C
              </button>
              <span className="account-squad-player-name">{p.vegaPlayerName || p.name}</span>
              <button
                type="button"
                className="account-chip-remove"
                aria-label={t("account.fantasy.removePlayerAria", { name: p.vegaPlayerName || p.name })}
                onClick={() => removePlayer(idx)}
              >
                <X size={12} strokeWidth={2.2} />
              </button>
            </li>
          ))}
        </ul>
      )}

      <div className="account-builder-foot">
        <span className="account-hint">
          {t("account.fantasy.selectedCount", { count: players.length, max: 30 })}
        </span>
        <div className="account-builder-actions">
          <button type="button" className="account-btn-ghost account-btn-sm" onClick={onClose}>
            {t("account.cancel")}
          </button>
          <button
            type="button"
            className="account-button account-btn-sm"
            onClick={handleSaveSquad}
            disabled={importing || !players.length}
          >
            {importing && <Loader2 size={13} className="account-spin" aria-hidden="true" />}
            <span>{t("account.fantasy.saveSquadAction")}</span>
          </button>
        </div>
      </div>
    </div>
  );
}

function FantasyProviderRow({ provider, linkedId, squad, fantasy, f, lang, t }) {
  const [draft, setDraft] = useState(linkedId || "");
  const [error, setError] = useState("");
  const [savedMsg, setSavedMsg] = useState("");
  const [builderOpen, setBuilderOpen] = useState(false);
  const [fantraxTeams, setFantraxTeams] = useState(null);
  const [fantraxTeamId, setFantraxTeamId] = useState("");
  const [cartolaSearchOpen, setCartolaSearchOpen] = useState(false);
  const [cartolaQuery, setCartolaQuery] = useState("");
  const [cartolaHits, setCartolaHits] = useState([]);
  const [cartolaBusy, setCartolaBusy] = useState(false);
  const inputId = useId();

  useEffect(() => {
    setDraft(linkedId || "");
  }, [linkedId]);

  useEffect(() => {
    if (!cartolaSearchOpen || provider.id !== "cartola") return undefined;
    const q = cartolaQuery.trim();
    if (q.length < 2) {
      setCartolaHits([]);
      return undefined;
    }
    let live = true;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      setCartolaBusy(true);
      const res = await searchCartolaTeams(q, { signal: controller.signal });
      if (live) {
        setCartolaHits(res.teams || []);
        setCartolaBusy(false);
      }
    }, 260);
    return () => {
      live = false;
      clearTimeout(timer);
      controller.abort();
    };
  }, [cartolaQuery, cartolaSearchOpen, provider.id]);

  const isLive = provider.syncMode === "live_api";
  const syncing = fantasy.syncingId === provider.id;
  const dirty = draft.trim() !== (linkedId || "");

  async function handleSubmit(event) {
    event.preventDefault();
    setError("");
    setSavedMsg("");
    setFantraxTeams(null);

    if (isLive) {
      const res = await fantasy.syncLive(provider.id, draft);
      if (!res.ok) {
        setError(localizeSyncError(res.code, t));
        return;
      }
      if (res.needsTeamSelection) {
        setFantraxTeams(res.teams || []);
        setFantraxTeamId(res.teams?.[0]?.id || "");
        return;
      }
      setDraft(res.id);
      setSavedMsg(
        t("account.fantasy.syncedSummary", {
          matched: res.matchedCount ?? 0,
          total: res.totalCount ?? 0,
        }),
      );
      return;
    }

    const res = fantasy.saveLink(provider.id, draft);
    if (!res.ok) {
      setError(t("account.fantasy.invalidId"));
      return;
    }
    setDraft(res.id);
    setSavedMsg(t("account.fantasy.savedStatus"));
    setBuilderOpen(true);
  }

  async function handleFantraxPick() {
    if (!fantraxTeamId) return;
    setError("");
    const res = await fantasy.syncLive(provider.id, draft, { subTeamId: fantraxTeamId });
    if (!res.ok) {
      setError(localizeSyncError(res.code, t));
      return;
    }
    setFantraxTeams(null);
    setDraft(res.id);
    setSavedMsg(
      t("account.fantasy.syncedSummary", {
        matched: res.matchedCount ?? 0,
        total: res.totalCount ?? 0,
      }),
    );
  }

  async function handleRefresh() {
    setError("");
    setSavedMsg("");
    const res = await fantasy.syncLive(provider.id, linkedId || draft);
    if (!res.ok) {
      setError(localizeSyncError(res.code, t));
      return;
    }
    if (!res.needsTeamSelection) {
      setSavedMsg(
        t("account.fantasy.syncedSummary", {
          matched: res.matchedCount ?? 0,
          total: res.totalCount ?? 0,
        }),
      );
    }
  }

  return (
    <li className="account-league" data-linked={linkedId ? "true" : undefined}>
      <CountryBadge code={provider.country} />
      <div className="account-league-meta">
        <div className="account-league-head">
          <label htmlFor={inputId} className="account-league-name">
            {provider.shortName}
          </label>
          {squad?.players?.length ? (
            <span className="account-pill account-pill-ok">
              <Check size={12} strokeWidth={2.4} aria-hidden="true" />
              {t("account.fantasy.playersBadge", { count: squad.players.length })}
            </span>
          ) : linkedId ? (
            <span className="account-pill account-pill-ok">
              <Check size={12} strokeWidth={2.4} aria-hidden="true" />
              {t("account.fantasy.linkedBadge")}
            </span>
          ) : isLive ? (
            <span className="account-pill account-pill-accent">{t("account.fantasy.syncReadyBadge")}</span>
          ) : (
            <span className="account-pill account-pill-muted">{t("account.fantasy.squadImportBadge")}</span>
          )}
          <a
            href={provider.officialUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="account-league-ext"
            aria-label={provider.name}
          >
            <ExternalLink size={12} strokeWidth={1.8} aria-hidden="true" />
          </a>
        </div>
        <p className="account-hint">
          {provider.name} · {provider.competition} · {localizeCountry(provider.country, lang)}
        </p>
      </div>

      <form className="account-league-form" onSubmit={handleSubmit} noValidate>
        <input
          id={inputId}
          type="text"
          inputMode={provider.idKind === "numeric" ? "numeric" : "text"}
          className="account-input account-input-sm"
          value={draft}
          onChange={(event) => {
            setDraft(event.target.value);
            setError("");
            setSavedMsg("");
          }}
          placeholder={t("account.fantasy.teamPlaceholder", { example: provider.placeholder })}
          aria-invalid={error ? "true" : undefined}
          autoComplete="off"
          spellCheck="false"
        />
        <button
          type="submit"
          className={isLive ? "account-button account-btn-sm" : "account-btn-outline account-btn-sm"}
          disabled={syncing || !draft.trim() || (!isLive && !dirty)}
        >
          {syncing && <Loader2 size={13} className="account-spin" aria-hidden="true" />}
          <span>{isLive ? t("account.fantasy.syncAction") : t("account.save")}</span>
        </button>
        {!isLive && (
          <button
            type="button"
            className="account-btn-outline account-btn-sm"
            onClick={() => setBuilderOpen((open) => !open)}
          >
            <Users size={13} strokeWidth={1.9} aria-hidden="true" />
            <span>{t("account.fantasy.squadAction")}</span>
          </button>
        )}
        {linkedId && (
          <button
            type="button"
            className="account-btn-ghost account-btn-sm"
            onClick={() => {
              fantasy.removeLink(provider.id);
              setDraft("");
              setError("");
              setSavedMsg("");
              setBuilderOpen(false);
              setFantraxTeams(null);
            }}
          >
            {t("account.fantasy.disconnect")}
          </button>
        )}
      </form>

      {provider.id === "cartola" && (
        <div className="account-league-extra">
          <button
            type="button"
            className="account-help-trigger"
            onClick={() => setCartolaSearchOpen((v) => !v)}
          >
            <Search size={13} strokeWidth={2} aria-hidden="true" />
            <span>{t("account.fantasy.cartolaFindTeam")}</span>
          </button>
          {cartolaSearchOpen && (
            <div className="account-cartola-search">
              <input
                type="search"
                className="account-input account-input-sm"
                value={cartolaQuery}
                onChange={(e) => setCartolaQuery(e.target.value)}
                placeholder={t("account.fantasy.cartolaSearchPlaceholder")}
              />
              {cartolaBusy && <Loader2 size={14} className="account-spin" aria-hidden="true" />}
              {cartolaHits.length > 0 && (
                <ul className="account-builder-results">
                  {cartolaHits.map((hit) => (
                    <li key={hit.timeId || hit.slug}>
                      <button
                        type="button"
                        className="account-builder-result"
                        onClick={async () => {
                          const target = hit.slug || hit.timeId;
                          setDraft(target);
                          setCartolaSearchOpen(false);
                          setCartolaHits([]);
                          setError("");
                          const res = await fantasy.syncLive("cartola", target);
                          if (!res.ok) setError(localizeSyncError(res.code, t));
                          else {
                            setDraft(res.id);
                            setSavedMsg(
                              t("account.fantasy.syncedSummary", {
                                matched: res.matchedCount ?? 0,
                                total: res.totalCount ?? 0,
                              }),
                            );
                          }
                        }}
                      >
                        <span className="account-builder-result-copy">
                          <strong>{hit.name}</strong>
                          <small>{hit.managerName || hit.slug}</small>
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>
      )}

      {fantraxTeams && fantraxTeams.length > 0 && (
        <div className="account-league-extra account-fantrax-pick">
          <label className="account-hint" htmlFor={`${inputId}-ftx`}>
            {t("account.fantasy.fantraxChooseTeam")}
          </label>
          <div className="account-inline-form">
            <select
              id={`${inputId}-ftx`}
              className="account-input account-input-sm"
              value={fantraxTeamId}
              onChange={(e) => setFantraxTeamId(e.target.value)}
            >
              {fantraxTeams.map((tm) => (
                <option key={tm.id} value={tm.id}>
                  {tm.name}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="account-button account-btn-sm"
              onClick={handleFantraxPick}
              disabled={syncing || !fantraxTeamId}
            >
              {t("account.fantasy.syncAction")}
            </button>
          </div>
        </div>
      )}

      <Feedback error={error} saved={Boolean(savedMsg)}>
        {savedMsg}
      </Feedback>

      {squad?.players?.length > 0 && !builderOpen && (
        <div className="account-league-extra">
          <SyncedSquadPanel
            provider={provider}
            squad={squad}
            f={f}
            syncing={syncing}
            onRefresh={isLive ? handleRefresh : null}
            onEdit={!isLive ? () => setBuilderOpen(true) : null}
            t={t}
          />
        </div>
      )}

      {builderOpen && !isLive && (
        <div className="account-league-extra">
          <SquadImportBuilder
            provider={provider}
            teamId={linkedId || draft || provider.id}
            existingSquad={squad}
            season={f.season}
            onClose={() => setBuilderOpen(false)}
            onSave={(pickedPlayers) => {
              const id = linkedId || draft.trim() || `${provider.id}-xi`;
              const out = fantasy.saveManualSquad(provider.id, id, pickedPlayers, {
                teamName: linkedId || draft.trim() || provider.shortName,
              });
              if (out.ok) {
                setDraft(out.id);
                setBuilderOpen(false);
                setSavedMsg(
                  t("account.fantasy.squadSavedSummary", { count: pickedPlayers.length }),
                );
              } else {
                setError(t("account.fantasy.invalidId"));
              }
            }}
            t={t}
          />
        </div>
      )}
    </li>
  );
}

export default function AccountFantasySection({ page }) {
  const { lang, t } = useI18n();
  const { f, fantasy } = page;
  const fpl = FANTASY_BY_ID.fpl;
  const linkedFpl = fantasy.links.fpl || "";
  const fplSquad = fantasy.squads.fpl || null;
  const fplSyncing = fantasy.syncingId === "fpl";

  const [fplDraft, setFplDraft] = useState(linkedFpl);
  const [fplError, setFplError] = useState("");
  const [fplSavedMsg, setFplSavedMsg] = useState("");
  const [fplHelpOpen, setFplHelpOpen] = useState(false);

  const secondaryProviders = useMemo(
    () =>
      orderedSecondaryFantasyProviders({
        country: f.preferences.homeCountry || "",
        lang,
        linked: fantasy.links,
      }),
    [f.preferences.homeCountry, lang, fantasy.links],
  );
  const linkedSecondaryCount = secondaryProviders.filter((p) => Boolean(fantasy.links[p.id])).length;

  const [region, setRegion] = useState("all");
  const [query, setQuery] = useState("");
  const [importBanner, setImportBanner] = useState(null);

  // Handle incoming 1-click bookmarklet imports (?fantasyImport=<providerId>&roster=<names>)
  useEffect(() => {
    if (typeof window === "undefined") return undefined;
    const sp = new URLSearchParams(window.location.search);
    const providerId = sp.get("fantasyImport") || "";
    const rawRoster = parseImportedRosterParam(sp.get("roster") || "");
    if (!providerId || !FANTASY_BY_ID[providerId] || !rawRoster) return undefined;
    const lineCount = rawRoster.split("\n").filter(Boolean).length;
    setImportBanner({ providerId, count: lineCount, done: false, matched: 0 });
    // Clean URL params immediately so reloads do not re-trigger import
    sp.delete("fantasyImport");
    sp.delete("roster");
    const nextSearch = sp.toString();
    window.history.replaceState(null, "", window.location.pathname + (nextSearch ? `?${nextSearch}` : "") + "#fantasy");

    let alive = true;
    resolveFantasyRoster({ providerId, text: rawRoster, season: f.season || "2026/2027" }).then((res) => {
      if (!alive) return;
      if (res.ok && Array.isArray(res.players)) {
        const matched = res.players.filter((p) => p.matched);
        if (matched.length > 0) {
          fantasy.saveManualSquad(providerId, FANTASY_BY_ID[providerId].shortName, matched, {
            teamName: FANTASY_BY_ID[providerId].shortName,
          });
        }
        setImportBanner({ providerId, count: lineCount, done: true, matched: matched.length });
      } else {
        setImportBanner(null);
      }
    });
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    setFplDraft(linkedFpl);
  }, [linkedFpl]);

  const visibleSecondary = useMemo(
    () =>
      filterFantasyProviders(secondaryProviders, {
        region,
        query,
        countryName: (code) => localizeCountry(code, lang),
      }),
    [secondaryProviders, region, query, lang],
  );

  async function submitFpl(event) {
    event.preventDefault();
    setFplError("");
    setFplSavedMsg("");
    const result = await fantasy.syncLive("fpl", fplDraft);
    if (!result.ok) {
      setFplError(localizeSyncError(result.code, t, "account.fantasy.fplInvalid"));
      return;
    }
    setFplDraft(result.id);
    setFplSavedMsg(
      t("account.fantasy.fplSynced", {
        id: result.id,
        matched: result.matchedCount ?? 0,
        total: result.totalCount ?? 0,
      }),
    );
  }

  async function refreshFpl() {
    setFplError("");
    setFplSavedMsg("");
    const result = await fantasy.syncLive("fpl", linkedFpl || fplDraft);
    if (!result.ok) {
      setFplError(localizeSyncError(result.code, t));
      return;
    }
    setFplSavedMsg(
      t("account.fantasy.fplSynced", {
        id: result.id,
        matched: result.matchedCount ?? 0,
        total: result.totalCount ?? 0,
      }),
    );
  }

  return (
    <div id="fantasy" className="account-stack">
      {importBanner && (
        <div className="fc-strip" data-tone="pos" role="status">
          <CircleCheck size={16} aria-hidden="true" />
          <span>
            {importBanner.done
              ? `${FANTASY_BY_ID[importBanner.providerId]?.shortName} · ${t("account.fantasy.syncedSummary", {
                  matched: importBanner.matched,
                  total: importBanner.count,
                })}`
              : t("account.fantasy.importBanner", { count: importBanner.count })}
          </span>
          {importBanner.done && (
            <Link prefetch={false} href={f.href("/clubs/", { clubsView: "fantasy" })} className="fc-btn fc-btn--sm fc-end">
              <span>{t("fantasyClub.analyzeClub")}</span>
            </Link>
          )}
          <button
            type="button"
            className="fc-btn fc-btn--icon"
            aria-label={t("ui.close")}
            onClick={() => setImportBanner(null)}
          >
            <X size={13} aria-hidden="true" />
          </button>
        </div>
      )}
      <section className="account-section" aria-labelledby="account-sec-fantasy">
        <SectionHead
          id="account-sec-fantasy"
          title={t("account.fantasy.sectionTitle")}
          lede={t("account.fantasy.sectionLede")}
        />
        <div className="account-card">
          <div className="account-rows">
            {/* Featured FPL Live Sync Row */}
            <div className="account-field-row account-field-row-top">
              <div className="account-field-meta">
                <div className="account-fantasy-title">
                  <CountryBadge code={fpl.country} featured />
                  <label htmlFor="account-fpl-id" className="account-field-label">
                    {t("account.fantasy.fplTitle")}
                  </label>
                  {linkedFpl ? (
                    <span className="account-pill account-pill-ok">
                      <Check size={12} strokeWidth={2.4} aria-hidden="true" />#{linkedFpl}
                    </span>
                  ) : (
                    <span className="account-pill account-pill-accent">
                      <Sparkles size={11} strokeWidth={2.2} aria-hidden="true" />
                      {t("account.fantasy.syncReadyBadge")}
                    </span>
                  )}
                </div>
                <p className="account-hint">{t("account.fantasy.fplSubtitle")}</p>
              </div>
              <div className="account-field-control account-fantasy-control">
                <p className="account-copy">{t("account.fantasy.fplDescription")}</p>
                <form className="account-inline-form" onSubmit={submitFpl} noValidate>
                  <input
                    id="account-fpl-id"
                    name="fplId"
                    type="text"
                    inputMode="numeric"
                    className="account-input"
                    value={fplDraft}
                    placeholder={t("account.fantasy.fplPlaceholder", { example: fpl.placeholder })}
                    aria-invalid={fplError ? "true" : undefined}
                    autoComplete="off"
                    spellCheck="false"
                    onChange={(event) => {
                      setFplDraft(event.target.value);
                      setFplError("");
                      setFplSavedMsg("");
                    }}
                  />
                  <button
                    type="submit"
                    className="account-button"
                    disabled={fplSyncing || !fplDraft.trim()}
                  >
                    {fplSyncing && <Loader2 size={14} className="account-spin" aria-hidden="true" />}
                    <span>{fplSyncing ? t("account.fantasy.syncingAction") : t("account.fantasy.syncAction")}</span>
                  </button>
                  {linkedFpl && (
                    <button
                      type="button"
                      className="account-btn-ghost"
                      onClick={() => {
                        fantasy.removeLink("fpl");
                        setFplDraft("");
                        setFplError("");
                        setFplSavedMsg("");
                      }}
                    >
                      {t("account.fantasy.disconnect")}
                    </button>
                  )}
                </form>
                <Feedback error={fplError} saved={Boolean(fplSavedMsg)}>
                  {fplSavedMsg}
                </Feedback>
                {fplSquad?.players?.length > 0 && (
                  <SyncedSquadPanel
                    provider={fpl}
                    squad={fplSquad}
                    f={f}
                    syncing={fplSyncing}
                    onRefresh={refreshFpl}
                    t={t}
                  />
                )}
                <button
                  type="button"
                  className="account-help-trigger"
                  aria-expanded={fplHelpOpen}
                  aria-controls="account-fpl-help"
                  onClick={() => setFplHelpOpen((open) => !open)}
                >
                  <CircleHelp size={14} strokeWidth={1.8} aria-hidden="true" />
                  <span>{t("account.fantasy.findIdQuestion")}</span>
                </button>
                {fplHelpOpen && (
                  <p id="account-fpl-help" className="account-help-box">
                    {t("account.fantasy.findIdAnswer")}
                  </p>
                )}
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* Worldwide Fantasy Leagues Hub (USA, France, Spain, Germany, Italy, Portugal, Brazil, etc.) */}
      <section className="account-section" aria-labelledby="account-sec-other-leagues">
        <SectionHead
          id="account-sec-other-leagues"
          title={t("account.fantasy.otherLeaguesTitle")}
          lede={t("account.fantasy.otherLeaguesHint")}
          action={
            linkedSecondaryCount > 0 ? (
              <span className="account-pill account-pill-ok">{linkedSecondaryCount}</span>
            ) : (
              <span className="account-pill account-pill-muted">{secondaryProviders.length}</span>
            )
          }
        />
        <div className="account-card">
          <div id="account-other-leagues" className="account-leagues-hub account-leagues-hub-open">
            <div className="account-leagues-toolbar">
              <div className="account-choice account-region-tabs" role="group" aria-label={t("account.fantasy.regionsAria")}>
                {FANTASY_REGIONS.map((key) => (
                  <button
                    key={key}
                    type="button"
                    aria-pressed={region === key}
                    onClick={() => setRegion(key)}
                  >
                    {t(`account.fantasy.region.${key}`)}
                  </button>
                ))}
              </div>
              <div className="account-input-wrap account-leagues-search">
                <input
                  type="search"
                  className="account-input account-input-sm"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder={t("account.fantasy.searchLeaguesPlaceholder")}
                  aria-label={t("account.fantasy.searchLeaguesPlaceholder")}
                />
                <Search className="account-input-icon" size={14} strokeWidth={1.8} aria-hidden="true" />
              </div>
            </div>

            {visibleSecondary.length > 0 ? (
              <ul className="account-league-list">
                {visibleSecondary.map((provider) => (
                  <FantasyProviderRow
                    key={provider.id}
                    provider={provider}
                    linkedId={fantasy.links[provider.id] || ""}
                    squad={fantasy.squads[provider.id] || null}
                    fantasy={fantasy}
                    f={f}
                    lang={lang}
                    t={t}
                  />
                ))}
              </ul>
            ) : (
              <p className="account-leagues-empty account-hint">{t("account.fantasy.noLeaguesFound")}</p>
            )}
          </div>
        </div>
      </section>
    </div>
  );
}
