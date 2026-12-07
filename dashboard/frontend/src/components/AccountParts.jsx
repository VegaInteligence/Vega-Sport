"use client";
// /compte (VI-38, docs/COMPTES_SITE.md section 10 + tabbed settings): shared page state & actions
// (useAccountPage) and reusable controls: theme, country, competitions picker, password, export,
// deletion, sign-out, sync notices, and accessible toggle switches.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Download, KeyRound, LogOut, Monitor, Moon, Sun, Trash2 } from "lucide-react";
import HomeCountryMenu from "./HomeCountryMenu.jsx";
import { FollowedCompetitionsPicker } from "./CompetitionPicker.jsx";
import { useAccount } from "../hooks/useAccount.js";
import { useFootballData, useFootballFilters } from "../hooks/FootballContext.jsx";
import { accountSyncOn } from "../services/account-switch.js";
import { authClient } from "../services/auth-client.js";
import {
  eraseAccount,
  exportAccount,
  fetchAccountBilling,
  signOut,
  updateAccountName,
} from "../services/account-state.js";
import { ACCOUNT_PATH, signInHref } from "../services/account-links.js";
import {
  ACCOUNT_TABS,
  authProviders,
  effectiveNotifications,
  favouriteGroups,
  hashForTab,
  normalizeSessions,
  resolveAccountTarget,
  resolveBillingView,
} from "../services/account-page.js";
import { accountSummary } from "../services/account-summary.js";
import { parseFantasyInput } from "../services/fantasy-leagues.js";
import { syncFantasyProvider } from "../services/fantasy-client.js";
import useFantasySquads from "../hooks/useFantasySquads.js";
import { menuCountries } from "../services/home-country.js";
import {
  applyTheme,
  DEVICE_PUSH_EVENT,
  FANTASY_EVENT,
  NOTIFICATIONS_EVENT,
  readDevicePush,
  readFantasyLinks,
  readNotificationPrefs,
  readTheme,
  THEME_EVENT,
  writeDevicePush,
  writeFantasyLinks,
  writeNotificationPrefs,
} from "../services/local-preferences.js";
import {
  currentContract,
  DEFAULT_NOTIFICATION_PREFS,
  preferencesChanged,
} from "../services/user-preferences.js";
import { orderedCompetitions } from "../services/competition-selector.js";
import { useI18n } from "../i18n/I18nProvider.jsx";
import {
  localizeAuthError,
  localizeDeletionError,
  localizePlanLabel,
  localizeServiceError,
  localizeSyncNote,
} from "../i18n/domain.js";

export const CONFIRM = "SUPPRIMER";
export const PAGES = { clubs: "/clubs/", nations: "/nations/", players: "/joueurs/" };
/** Legacy & current section anchors handled by /compte (the header menu's « Paramètres » is #parametres). */
export const SECTIONS = [
  ["favoris", "Favoris"],
  ["parametres", "Paramètres"],
  ["fantasy", "Fantasy"],
  ["securite", "Sécurité"],
  ["abonnement", "Abonnement"],
  ["notifications", "Notifications"],
  ["assistants", "Assistants IA"],
];

function download(data) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "vega-account-export.json";
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** The theme chosen (« system » when nothing is: the computer's, § 76.2), followed when the account's contract or
 *  the computer changes it. */
function useTheme() {
  const [theme, setTheme] = useState("system");
  useEffect(() => {
    setTheme(readTheme() || "system");
    const follow = () => setTheme(readTheme() || "system");
    window.addEventListener(THEME_EVENT, follow);
    return () => window.removeEventListener(THEME_EVENT, follow);
  }, []);
  const choose = useCallback((next) => {
    applyTheme(next);
    preferencesChanged();
  }, []);
  return [theme, choose];
}

/** Synced fantasy league links ({ fpl: "21918", ... }) + synced squads & ready-made watchlists. */
function useFantasyLinks(season) {
  const fantasySquads = useFantasySquads();
  const [links, setLinks] = useState(() => ({}));
  const [syncingId, setSyncingId] = useState("");

  useEffect(() => {
    const syncLocal = () => setLinks(readFantasyLinks() || {});
    syncLocal();
    window.addEventListener(FANTASY_EVENT, syncLocal);
    return () => window.removeEventListener(FANTASY_EVENT, syncLocal);
  }, []);

  const saveLink = useCallback((providerId, raw) => {
    const parsed = parseFantasyInput(providerId, raw);
    if (!parsed.ok) return parsed;
    const next = { ...(readFantasyLinks() || {}), [providerId]: parsed.id };
    const clean = writeFantasyLinks(next) || {};
    setLinks(clean);
    preferencesChanged();
    return { ok: true, id: parsed.id };
  }, []);

  const syncLive = useCallback(
    async (providerId, raw, { subTeamId = "" } = {}) => {
      const parsed = parseFantasyInput(providerId, raw);
      if (!parsed.ok) return { ok: false, code: "INVALID_ID", reason: parsed.reason };
      setSyncingId(providerId);
      try {
        const result = await syncFantasyProvider({
          providerId,
          teamId: parsed.id,
          subTeamId,
          season: season || "",
        });
        if (!result.ok) return result;
        if (result.needsTeamSelection) return result;
        const storedId = result.teamId || parsed.id;
        const next = { ...(readFantasyLinks() || {}), [providerId]: storedId };
        const clean = writeFantasyLinks(next) || {};
        setLinks(clean);
        fantasySquads.saveSquad(providerId, result, season || "");
        return { ...result, id: storedId };
      } finally {
        setSyncingId((current) => (current === providerId ? "" : current));
      }
    },
    [fantasySquads, season],
  );

  const saveManualSquad = useCallback(
    (providerId, rawId, players, { teamName = "" } = {}) => {
      const parsed = parseFantasyInput(providerId, rawId || teamName || providerId);
      if (!parsed.ok) return parsed;
      const next = { ...(readFantasyLinks() || {}), [providerId]: parsed.id };
      const clean = writeFantasyLinks(next) || {};
      setLinks(clean);
      const saved = fantasySquads.saveSquad(
        providerId,
        {
          providerId,
          teamId: parsed.id,
          teamName: teamName || parsed.id,
          syncMode: "squad_import",
          syncedAt: new Date().toISOString(),
          players,
        },
        season || "",
      );
      return { ok: true, id: parsed.id, squad: saved };
    },
    [fantasySquads, season],
  );

  const removeLink = useCallback(
    (providerId) => {
      const current = { ...(readFantasyLinks() || {}) };
      delete current[providerId];
      const clean = writeFantasyLinks(current) || {};
      setLinks(clean);
      fantasySquads.removeSquad(providerId);
    },
    [fantasySquads],
  );

  return {
    links,
    squads: fantasySquads.squads,
    syncingId,
    saveLink,
    syncLive,
    saveManualSquad,
    removeLink,
  };
}

/** Synced notification channel preferences + device-local push toggle. */
function useNotificationSettings(followedClubsCount, fantasyCount = 0) {
  const [prefs, setPrefs] = useState(null);
  const [devicePush, setDevicePushState] = useState(false);

  useEffect(() => {
    const syncPrefs = () => setPrefs(readNotificationPrefs());
    const syncPush = () => setDevicePushState(readDevicePush());
    syncPrefs();
    syncPush();
    window.addEventListener(NOTIFICATIONS_EVENT, syncPrefs);
    window.addEventListener(DEVICE_PUSH_EVENT, syncPush);
    return () => {
      window.removeEventListener(NOTIFICATIONS_EVENT, syncPrefs);
      window.removeEventListener(DEVICE_PUSH_EVENT, syncPush);
    };
  }, []);

  const setChannel = useCallback((category, channel, value) => {
    const base = readNotificationPrefs() ?? {
      matchReports: { ...DEFAULT_NOTIFICATION_PREFS.matchReports },
      fantasyDeadline: { ...DEFAULT_NOTIFICATION_PREFS.fantasyDeadline },
      newsletter: { ...DEFAULT_NOTIFICATION_PREFS.newsletter },
    };
    const next = {
      ...base,
      [category]: {
        ...(base[category] || {}),
        [channel]: Boolean(value),
      },
    };
    const clean = writeNotificationPrefs(next);
    setPrefs(clean);
    preferencesChanged();
  }, []);

  const setDevicePush = useCallback((enabled) => {
    const next = writeDevicePush(enabled);
    setDevicePushState(next);
  }, []);

  const summary = useMemo(
    () => effectiveNotifications({ prefs, devicePushEnabled: devicePush, followedClubsCount, fantasyCount }),
    [prefs, devicePush, followedClubsCount, fantasyCount],
  );

  return {
    prefs: summary.prefs,
    devicePush,
    effective: summary,
    setChannel,
    setDevicePush,
  };
}

/** C2: Better Auth's listAccounts() — password capability & connected sign-in providers. */
function useAuthMethods(ready) {
  const [methods, setMethods] = useState({ hasPassword: null, providers: [] });
  useEffect(() => {
    if (!ready) return undefined;
    let live = true;
    (async () => {
      try {
        const client = await authClient();
        const answer = await client?.listAccounts();
        if (live) setMethods(authProviders(answer));
      } catch {}
    })();
    return () => {
      live = false;
    };
  }, [ready]);
  return methods;
}

/** Better Auth's active sessions (listSessions, revokeSession, revokeOtherSessions). */
function useActiveSessions(ready, currentSession) {
  const [state, setState] = useState({ loaded: false, error: false, current: null, others: [], all: [] });
  const [busyToken, setBusyToken] = useState("");
  const [revokingAll, setRevokingAll] = useState(false);
  const [actionError, setActionError] = useState("");
  const currentRef = useRef(currentSession);
  currentRef.current = currentSession;

  const refresh = useCallback(async () => {
    if (!ready) return;
    try {
      const client = await authClient();
      if (!client?.listSessions) {
        setState({ loaded: true, error: true, current: null, others: [], all: [] });
        return;
      }
      const answer = await client.listSessions();
      setState(normalizeSessions(answer, currentRef.current));
    } catch {
      setState({ loaded: true, error: true, current: null, others: [], all: [] });
    }
  }, [ready]);

  useEffect(() => {
    if (ready) void refresh();
  }, [ready, currentSession?.id, currentSession?.token, refresh]);

  const revoke = useCallback(
    async (token) => {
      if (!token) return false;
      setBusyToken(token);
      setActionError("");
      try {
        const client = await authClient();
        const result = await client?.revokeSession?.({ token });
        if (result?.error) {
          setActionError(result.error.message || "error");
          setBusyToken("");
          return false;
        }
        await refresh();
        setBusyToken("");
        return true;
      } catch {
        setActionError("error");
        setBusyToken("");
        return false;
      }
    },
    [refresh],
  );

  const revokeOthers = useCallback(async () => {
    setRevokingAll(true);
    setActionError("");
    try {
      const client = await authClient();
      const result = await client?.revokeOtherSessions?.();
      if (result?.error) {
        setActionError(result.error.message || "error");
        setRevokingAll(false);
        return false;
      }
      await refresh();
      setRevokingAll(false);
      return true;
    } catch {
      setActionError("error");
      setRevokingAll(false);
      return false;
    }
  }, [refresh]);

  return { ...state, busyToken, revokingAll, actionError, refresh, revoke, revokeOthers };
}

/** Reads GET /api/account/billing when sync is enabled; falls back cleanly to session level. */
function useAccountBilling(ready, sync, level) {
  const [raw, setRaw] = useState(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!ready || !sync) {
      setRaw(null);
      setLoading(false);
      return undefined;
    }
    let live = true;
    setLoading(true);
    fetchAccountBilling().then((answer) => {
      if (!live) return;
      setRaw(answer);
      setLoading(false);
    });
    return () => {
      live = false;
    };
  }, [ready, sync, level]);

  const view = useMemo(() => resolveBillingView({ level: level ?? 1, billing: raw }), [level, raw]);
  return { billing: view, billingLoading: loading };
}

/** The competitions the home page follows (the picker's choice), with their names and logos from the manifest. */
function useCompetitions(f) {
  return useMemo(() => {
    const byId = new Map();
    for (const season of f.manifest?.seasons || [])
      for (const chunk of season.chunks || [])
        for (const competition of chunk.competitions || []) if (!byId.has(competition.id)) byId.set(competition.id, competition);
    if (!byId.size) for (const competition of f.competitions || []) byId.set(competition.id, competition);
    const ordered = orderedCompetitions([...byId.values()]);
    const chosen = new Set(f.preferences.favoriteLeagueIds || []);
    return ordered.filter((competition) => chosen.has(competition.id));
  }, [f.manifest, f.competitions, f.preferences.favoriteLeagueIds]);
}

/** Everything /compte reads and does. */
export function useAccountPage() {
  const { t } = useI18n();
  const account = useAccount();
  const router = useRouter();
  const f = useFootballData();
  const sync = accountSyncOn();
  const [leaving, setLeaving] = useState(false);
  const [unsaved, setUnsaved] = useState(false);
  const [theme, chooseTheme] = useTheme();
  const [contract, setContract] = useState(null);

  useEffect(() => {
    setContract(currentContract());
    const timer = window.setTimeout(() => setContract(currentContract()), 1200);
    return () => window.clearTimeout(timer);
  }, [account.status, account.sync, f.preferences]);

  const [opened, setOpened] = useState(() => new Set());
  const summary = useMemo(() => accountSummary(contract, { shown: Infinity }), [contract]);
  const groups = useMemo(() => favouriteGroups(summary.favourites, opened), [summary.favourites, opened]);
  const competitions = useCompetitions(f);

  const seen = useRef(false);
  useEffect(() => {
    if (account.status === "signed-in") seen.current = true;
    if (account.status === "signed-out" && !leaving) router.replace(seen.current ? "/" : signInHref(ACCOUNT_PATH));
  }, [account.status, leaving, router]);

  const ready = account.status === "signed-in";
  const authMethods = useAuthMethods(ready);
  const sessions = useActiveSessions(ready, account.session);
  const { billing, billingLoading } = useAccountBilling(ready, sync, account.level);
  const fantasy = useFantasyLinks(f.season);
  const fantasyCount = Object.keys(fantasy.links || {}).length;
  const notifications = useNotificationSettings(summary.counts.clubs, fantasyCount);

  async function leave(force = false) {
    setLeaving(true);
    const out = await signOut({ force });
    if (!out.ok && out.unsaved) {
      setUnsaved(true);
      setLeaving(false);
      return;
    }
    router.replace("/");
  }

  return {
    f,
    ready,
    sync,
    user: account.user,
    session: account.session,
    email: account.user?.email || "",
    name: account.user?.name || "",
    level: account.level,
    plan: localizePlanLabel(billing.level, t),
    billing,
    billingLoading,
    syncState: sync ? account.sync.state : "unavailable",
    syncNote: localizeSyncNote(account.sync, sync, t),
    groups,
    followedClubsCount: summary.counts.clubs,
    fantasyCount,
    competitions,
    showAll: (kind) => setOpened((now) => new Set(now).add(kind)),
    theme,
    chooseTheme,
    password: authMethods.hasPassword,
    providers: authMethods.providers,
    sessions,
    fantasy,
    notifications,
    saveName: updateAccountName,
    leaving,
    unsaved,
    leave,
    keep: () => setUnsaved(false),
    setLeaving,
  };
}

/** Accessible on/off switch: the pill language's track (quiet off, filled on) and a round thumb. */
export function ToggleSwitch({ checked, onChange, disabled = false, label, id }) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-checked={Boolean(checked)}
      aria-label={label}
      disabled={disabled}
      className="account-switch"
      onClick={() => onChange(!checked)}
    >
      <span className="account-switch-thumb" aria-hidden="true" />
    </button>
  );
}

/** The sync's state when it does not work, else an empty marker (data-state: the E2E reads it). */
export function SyncNote({ page }) {
  return (
    <div className="account-syncblock" data-state={page.syncState} aria-live="polite">
      {page.syncNote && (
        <p className="account-sync-note">
          {page.syncNote.text}
          {page.syncNote.detail && <span className="account-sync-detail"> · {page.syncNote.detail}</span>}
        </p>
      )}
    </div>
  );
}

/** The last save failed at sign-out: said, then « Annuler » or « Se déconnecter quand même ». */
export function UnsavedNotice({ page }) {
  const { t } = useI18n();
  if (!page.unsaved) return null;
  return (
    <div className="account-unsaved" role="alert">
      <p>{t("account.unsavedWarning")}</p>
      <span className="account-actions">
        <button className="account-link" type="button" onClick={page.keep}>
          {t("account.cancel")}
        </button>
        <button className="account-link account-link-strong" type="button" onClick={() => page.leave(true)} disabled={page.leaving}>
          {t("account.signOutAnyway")}
        </button>
      </span>
    </div>
  );
}

export function SignOutButton({ page, className = "" }) {
  const { t } = useI18n();
  return (
    <button className={`account-signout ${className}`.trim()} type="button" onClick={() => page.leave(false)} disabled={page.leaving}>
      <LogOut size={14} strokeWidth={1.8} aria-hidden="true" />
      <span>{t("account.signOut")}</span>
    </button>
  );
}

/** The computer's, light or dark: three words, the chosen one marked (§ 76.2). */
export function ThemeChoice({ page }) {
  const { t } = useI18n();
  return (
    <div className="account-choice" role="group" aria-label={t("account.theme")}>
      {[
        ["system", t("account.themeSystem"), Monitor],
        ["light", t("account.themeLight"), Sun],
        ["dark", t("account.themeDark"), Moon],
      ].map(([key, text, Icon]) => (
        <button key={key} type="button" aria-pressed={page.theme === key} onClick={() => page.chooseTheme(key)}>
          <Icon size={14} strokeWidth={1.8} aria-hidden="true" />
          {text}
        </button>
      ))}
    </div>
  );
}

/** The home country, « Automatique » first (the detected country applies). */
export function CountryChoice({ page }) {
  const { f } = page;
  const countries = useMemo(() => menuCountries(f.manifest?.competitions || []), [f.manifest]);
  const choice = f.preferences.homeCountry || "";
  return (
    <div className="account-country">
      <HomeCountryMenu
        id="account-country"
        auto
        country={/^[A-Z]{3}$/.test(choice) ? choice : null}
        choice={choice}
        countries={countries}
        onChoose={(code) => f.savePreferences({ homeCountry: code })}
      />
    </div>
  );
}

/** The home page's competitions' picker, opened from a plain word. */
export function CompetitionsChoice({ page, children }) {
  const { t } = useI18n();
  const flt = useFootballFilters();
  const f = useMemo(
    () =>
      page.f?.filters
        ? page.f
        : { ...page.f, filters: flt?.filters, setFilters: flt?.setFilters },
    [page.f, flt?.filters, flt?.setFilters],
  );
  return (
    <FollowedCompetitionsPicker
      f={f}
      trigger={{
        className: "account-btn-outline account-btn-sm",
        text: children ?? t("account.edit"),
        label: t("account.editCompetitionsAria"),
      }}
    />
  );
}

/** « Changer le mot de passe » → the current one and a new one (Better Auth's changePassword, through /api/auth). */
export function PasswordAction({ className = "", onChanged, buttonClassName = "account-btn-outline account-btn-sm" }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState(false);

  async function submit(event) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      const client = await authClient();
      const { error: failure } = await client.changePassword({
        currentPassword: String(data.get("current") || ""),
        newPassword: String(data.get("new") || ""),
        revokeOtherSessions: true,
      });
      if (failure) setError(localizeAuthError(failure, t));
      else {
        setOpen(false);
        setDone(true);
        onChanged?.();
      }
    } catch (thrown) {
      setError(localizeAuthError(thrown, t));
    }
    setBusy(false);
  }

  if (!open)
    return (
      <div className={`account-action account-action-inline ${className}`.trim()}>
        {done && (
          <span className="account-done" role="status">
            {t("account.passwordUpdatedBadge")}
          </span>
        )}
        <button className={buttonClassName} type="button" onClick={() => (setOpen(true), setDone(false))}>
          <KeyRound size={14} strokeWidth={1.8} aria-hidden="true" />
          <span>{t("account.changePassword")}</span>
        </button>
      </div>
    );

  return (
    <form className={`account-action account-form account-form-password ${className}`.trim()} onSubmit={submit}>
      <div className="account-form-fields">
        <label className="signin-field">
          <span>{t("account.currentPassword")}</span>
          <input name="current" type="password" autoComplete="current-password" required autoFocus />
        </label>
        <label className="signin-field">
          <span>{t("account.newPassword")}</span>
          <input name="new" type="password" autoComplete="new-password" minLength={8} required />
        </label>
      </div>
      {error && (
        <p className="account-error" role="alert">
          {error}
        </p>
      )}
      <span className="account-actions">
        <button className="account-btn-ghost" type="button" onClick={() => (setOpen(false), setError(""))}>
          {t("account.cancel")}
        </button>
        <button className="account-button" type="submit" disabled={busy}>
          {t("account.save")}
        </button>
      </span>
    </form>
  );
}

/** « Exporter mes données »: the account's JSON. */
export function ExportAction({ className = "", buttonClassName = "account-btn-outline account-btn-sm" }) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function run() {
    setBusy(true);
    setError("");
    try {
      download(await exportAccount());
    } catch (thrown) {
      setError(localizeServiceError(thrown?.message, t) || t("account.exportFailed"));
    }
    setBusy(false);
  }
  return (
    <div className={`account-action ${className}`.trim()}>
      <button className={buttonClassName} type="button" onClick={run} disabled={busy}>
        <Download size={14} strokeWidth={1.8} aria-hidden="true" />
        <span>{t("account.exportData")}</span>
      </button>
      {error && (
        <p className="account-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

/** « Supprimer mon compte », behind the typed « SUPPRIMER ». */
export function DeleteAction({ page, className = "", buttonClassName = "account-button account-button-danger" }) {
  const { t } = useI18n();
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function erase(event) {
    event.preventDefault();
    if (typed.trim() !== CONFIRM || busy) return;
    setBusy(true);
    setError("");
    page.setLeaving(true);
    const out = await eraseAccount();
    if (out.ok) {
      router.replace("/");
      return;
    }
    page.setLeaving(false);
    setBusy(false);
    setError(localizeDeletionError(out.error, t));
  }

  if (!open)
    return (
      <div className={`account-action ${className}`.trim()}>
        <button className={buttonClassName} type="button" onClick={() => setOpen(true)}>
          <Trash2 size={14} strokeWidth={1.8} aria-hidden="true" />
          <span>{t("account.deleteAccount")}</span>
        </button>
      </div>
    );

  return (
    <form className={`account-action account-form account-form-danger ${className}`.trim()} onSubmit={erase}>
      <label className="signin-field">
        <span>{t("account.deleteConfirmPrompt", { word: CONFIRM })}</span>
        <input
          name="confirm"
          autoComplete="off"
          autoCapitalize="characters"
          spellCheck="false"
          autoFocus
          value={typed}
          onChange={(event) => setTyped(event.target.value)}
        />
      </label>
      {error && (
        <p className="account-error" role="alert">
          {error}
        </p>
      )}
      <span className="account-actions">
        <button
          className="account-btn-ghost"
          type="button"
          onClick={() => {
            setOpen(false);
            setTyped("");
            setError("");
          }}
        >
          {t("account.cancel")}
        </button>
        <button className="account-button account-button-danger" type="submit" disabled={typed.trim() !== CONFIRM || busy}>
          {t("account.deletePermanent")}
        </button>
      </span>
    </form>
  );
}

/** How long a section is held in place while the page above it is still loading (C1). */
const HOLD_MS = 2000;
const RELEASE = ["wheel", "touchstart", "keydown", "pointerdown"];

/**
 * Coordinates the active settings tab and in-page anchors (#parametres, #favoris, #securite,
 * #abonnement, #notifications, #assistants) plus header-menu jumps (`vega:account-section`).
 */
export function useAccountTabs(ready) {
  const [activeTab, setActiveTab] = useState("profile");
  const scrollTargetRef = useRef(null);

  useEffect(() => {
    if (!ready) return undefined;
    let release = () => {};

    const scrollToAnchor = (anchor) => {
      if (!anchor) {
        window.scrollTo({ top: 0 });
        return;
      }
      document.getElementById(anchor)?.scrollIntoView({ block: "start" });
    };

    const go = (event) => {
      release();
      const asked = event?.type === "vega:account-section" ? event.detail : window.location.hash.slice(1);
      const target = resolveAccountTarget(asked);
      setActiveTab(target.tab);
      scrollTargetRef.current = target.anchor;

      requestAnimationFrame(() => scrollToAnchor(target.anchor));

      if (!target.anchor || typeof ResizeObserver !== "function") return;
      const observer = new ResizeObserver(() => scrollToAnchor(target.anchor));
      const timer = setTimeout(() => release(), HOLD_MS);
      release = () => {
        observer.disconnect();
        clearTimeout(timer);
        RELEASE.forEach((name) => window.removeEventListener(name, release, true));
        release = () => {};
      };
      observer.observe(document.body);
      RELEASE.forEach((name) => window.addEventListener(name, release, { capture: true, passive: true }));
    };

    go();
    window.addEventListener("hashchange", go);
    window.addEventListener("vega:account-section", go);
    return () => {
      release();
      window.removeEventListener("hashchange", go);
      window.removeEventListener("vega:account-section", go);
    };
  }, [ready]);

  useEffect(() => {
    if (!ready || !scrollTargetRef.current) return;
    const anchor = scrollTargetRef.current;
    const el = document.getElementById(anchor);
    if (el) el.scrollIntoView({ block: "start" });
  }, [ready, activeTab]);

  const selectTab = useCallback((tabId) => {
    if (!ACCOUNT_TABS.some((tab) => tab.id === tabId)) return;
    scrollTargetRef.current = null;
    setActiveTab(tabId);
    try {
      const nextHash = hashForTab(tabId);
      const nextUrl = `${window.location.pathname}${window.location.search}${nextHash}`;
      window.history.replaceState(null, "", nextUrl);
    } catch {}
  }, []);

  return { activeTab, selectTab };
}

/** Legacy hook kept exported for backwards compatibility. */
export function useSectionHash(ready, onSection) {
  const latest = useRef(onSection);
  latest.current = onSection;
  useEffect(() => {
    if (!ready) return undefined;
    const go = (event) => {
      const asked = event?.type === "vega:account-section" ? event.detail : window.location.hash.slice(1);
      const id = SECTIONS.some(([key]) => key === asked) ? asked : null;
      latest.current(id);
    };
    go();
    window.addEventListener("hashchange", go);
    window.addEventListener("vega:account-section", go);
    return () => {
      window.removeEventListener("hashchange", go);
      window.removeEventListener("vega:account-section", go);
    };
  }, [ready]);
}
