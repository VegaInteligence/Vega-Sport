/**
 * What /compte decides (VI-38, docs/COMPTES_SITE.md section 10 + tabbed settings):
 * tabs & hash anchors, sign-in providers, active session parsing, billing view model,
 * notification delivery summary, AI assistant metadata, sync notes, and favourite groups.
 * Pure: reads only, never throws.
 */
import { syncLabel } from "./account-messages.js";
import { DEFAULT_NOTIFICATION_PREFS, cleanNotificationPrefs } from "./user-preferences.js";

/** Favourites shown per kind before « Afficher les N autres » (C4). */
export const FAVOURITES_PER_KIND = 6;
const KINDS = [
  ["clubs", "Clubs"],
  ["players", "Joueurs"],
  ["nations", "Nations"],
];
/** The sync states that are said (C3); every other one works, or is about to. */
const SAID = new Set(["failed", "stopped", "unavailable"]);

/** Canonical settings tabs in display order. */
export const ACCOUNT_TABS = Object.freeze([
  Object.freeze({ id: "profile", hash: "" }),
  Object.freeze({ id: "fantasy", hash: "fantasy" }),
  Object.freeze({ id: "security", hash: "securite" }),
  Object.freeze({ id: "billing", hash: "abonnement" }),
  Object.freeze({ id: "notifications", hash: "notifications" }),
  Object.freeze({ id: "assistants", hash: "assistants" }),
]);

const HASH_TARGETS = Object.freeze({
  "": { tab: "profile", anchor: null },
  profil: { tab: "profile", anchor: null },
  profile: { tab: "profile", anchor: null },
  favoris: { tab: "profile", anchor: "favoris" },
  parametres: { tab: "profile", anchor: "parametres" },
  fantasy: { tab: "fantasy", anchor: "fantasy" },
  securite: { tab: "security", anchor: "securite" },
  security: { tab: "security", anchor: "securite" },
  abonnement: { tab: "billing", anchor: "abonnement" },
  billing: { tab: "billing", anchor: "abonnement" },
  notifications: { tab: "notifications", anchor: "notifications" },
  assistants: { tab: "assistants", anchor: "assistants" },
  ai: { tab: "assistants", anchor: "assistants" },
});

/** Resolves a URL hash (with or without leading `#`) to its { tab, anchor }. */
export function resolveAccountTarget(rawHash) {
  const key = typeof rawHash === "string" ? rawHash.replace(/^#/, "").trim().toLowerCase() : "";
  return HASH_TARGETS[key] ?? HASH_TARGETS[""];
}

/** Returns the canonical URL hash (`""` or `"#<slug>"`) for a tab id. */
export function hashForTab(tabId) {
  const found = ACCOUNT_TABS.find((tab) => tab.id === tabId);
  return found?.hash ? `#${found.hash}` : "";
}

/**
 * C2: Better Auth's listAccounts() answer ({ data, error }) → true (a "credential" account: a password), false (none),
 * null (an error, no list: unknown, the row stays hidden).
 */
export function hasPassword(answer) {
  const data = answer && typeof answer === "object" ? answer.data : undefined;
  if (!Array.isArray(data)) return null;
  return data.some((account) => account?.providerId === "credential");
}

/**
 * Extracts sign-in providers from Better Auth's listAccounts() answer.
 * Returns { hasPassword: boolean | null, providers: string[] }.
 */
export function authProviders(answer) {
  const pw = hasPassword(answer);
  if (pw === null) return { hasPassword: null, providers: [] };
  const providers = [];
  const seen = new Set();
  for (const account of answer.data) {
    const id = typeof account?.providerId === "string" ? account.providerId.trim().toLowerCase() : "";
    if (id && !seen.has(id)) {
      seen.add(id);
      providers.push(id);
    }
  }
  return { hasPassword: pw, providers };
}

/** Parses a browser User-Agent string into { os, browser, device, label }. */
export function parseSessionAgent(userAgent) {
  const ua = typeof userAgent === "string" ? userAgent.trim() : "";
  if (!ua) return { os: "", browser: "", device: "desktop", label: "" };

  let os = "";
  let device = "desktop";
  if (/iPhone|iPod/i.test(ua)) {
    os = "iOS";
    device = "mobile";
  } else if (/iPad/i.test(ua)) {
    os = "iPadOS";
    device = "tablet";
  } else if (/Android/i.test(ua)) {
    os = "Android";
    device = /Mobile/i.test(ua) ? "mobile" : "tablet";
  } else if (/CrOS/i.test(ua)) {
    os = "ChromeOS";
  } else if (/Macintosh|Mac OS X/i.test(ua)) {
    os = "macOS";
  } else if (/Windows/i.test(ua)) {
    os = "Windows";
  } else if (/Linux/i.test(ua)) {
    os = "Linux";
  }

  let browser = "";
  if (/Edg(?:A|iOS)?\//i.test(ua)) browser = "Edge";
  else if (/OPR\/|Opera/i.test(ua)) browser = "Opera";
  else if (/Brave/i.test(ua)) browser = "Brave";
  else if (/FxiOS\/|Firefox\//i.test(ua)) browser = "Firefox";
  else if (/CriOS\/|Chrome\//i.test(ua)) browser = "Chrome";
  else if (/Safari\//i.test(ua) && !/Chrome\//i.test(ua)) browser = "Safari";

  const label = [os, browser].filter(Boolean).join(", ");
  return { os, browser, device, label };
}

const isoTimestamp = (value) => {
  if (!value) return 0;
  const ms = Date.parse(value instanceof Date ? value.toISOString() : String(value));
  return Number.isFinite(ms) ? ms : 0;
};

/**
 * Normalises Better Auth's listSessions() answer against the active session ({ id, token }).
 * Returns { loaded, error, current, others, all }.
 */
export function normalizeSessions(answer, currentSession = null) {
  const list = Array.isArray(answer) ? answer : Array.isArray(answer?.data) ? answer.data : null;
  if (!list) return { loaded: true, error: true, current: null, others: [], all: [] };

  const curId = typeof currentSession?.id === "string" && currentSession.id ? currentSession.id : "";
  const curToken = typeof currentSession?.token === "string" && currentSession.token ? currentSession.token : "";

  const normalized = list
    .filter((entry) => entry && typeof entry === "object")
    .map((entry, index) => {
      const id = typeof entry.id === "string" ? entry.id : "";
      const token = typeof entry.token === "string" ? entry.token : "";
      const isCurrent = Boolean((curToken && token === curToken) || (curId && id === curId));
      const userAgent = typeof entry.userAgent === "string" ? entry.userAgent : "";
      return {
        key: id || token || `session-${index}`,
        id,
        token,
        userAgent,
        ipAddress: typeof entry.ipAddress === "string" ? entry.ipAddress : "",
        createdAt: entry.createdAt ? String(entry.createdAt) : "",
        updatedAt: entry.updatedAt ? String(entry.updatedAt) : "",
        expiresAt: entry.expiresAt ? String(entry.expiresAt) : "",
        isCurrent,
        parsed: parseSessionAgent(userAgent),
      };
    });

  let current = normalized.find((item) => item.isCurrent) ?? null;
  if (!current && normalized.length === 1 && !curId && !curToken) {
    current = { ...normalized[0], isCurrent: true };
  }
  const others = normalized
    .filter((item) => !current || item.key !== current.key)
    .sort((a, b) => Math.max(isoTimestamp(b.updatedAt), isoTimestamp(b.createdAt)) - Math.max(isoTimestamp(a.updatedAt), isoTimestamp(a.createdAt)));

  return {
    loaded: true,
    error: false,
    current,
    others,
    all: current ? [current, ...others] : others,
  };
}

const PLAN_KEYS = Object.freeze({ 4: "founder", 3: "pro", 2: "plus", 1: "free" });
const LIVE_SUB_STATUSES = new Set(["trialing", "active", "past_due"]);
const DAY_MS = 24 * 60 * 60 * 1000;

/**
 * Resolves the billing tab's view model from session level and optional GET /account/billing payload.
 * Never throws; safely degrades when billing has not been fetched yet.
 */
export function resolveBillingView({ level = 1, billing = null, now = Date.now() } = {}) {
  const effectiveLevel = Number.isInteger(billing?.level)
    ? billing.level
    : Number.isInteger(level)
      ? level
      : 1;
  const clampedLevel = effectiveLevel >= 4 ? 4 : effectiveLevel === 3 ? 3 : effectiveLevel === 2 ? 2 : 1;
  const planKey = PLAN_KEYS[clampedLevel] || "free";

  const grant = billing?.grant && typeof billing.grant === "object" ? billing.grant : null;
  const sub = billing?.subscription && typeof billing.subscription === "object" ? billing.subscription : null;
  const periodEndMs = isoTimestamp(sub?.currentPeriodEnd);
  const subIsLive = Boolean(sub && LIVE_SUB_STATUSES.has(sub.status) && periodEndMs > now);
  const hasActiveSubscription = Boolean(billing?.hasActiveSubscription ?? subIsLive);
  const cancelAtPeriodEnd = Boolean(subIsLive && sub?.cancelAtPeriodEnd);
  const isGranted = Boolean(grant || clampedLevel >= 4);

  let status = "free";
  if (clampedLevel >= 4) status = "founder";
  else if (subIsLive) {
    if (cancelAtPeriodEnd) status = "canceling";
    else if (sub.status === "past_due") status = "past_due";
    else if (sub.status === "trialing") status = "trialing";
    else status = "active";
  } else if (isGranted) {
    status = "granted";
  } else if (sub?.status === "canceled") {
    status = "canceled";
  } else if (clampedLevel > 1) {
    status = "active";
  }

  const trialDaysLeft =
    subIsLive && sub.status === "trialing" && periodEndMs > now
      ? Math.max(1, Math.ceil((periodEndMs - now) / DAY_MS))
      : null;

  const bannerKind =
    status === "canceling"
      ? "canceling"
      : status === "past_due"
        ? "past_due"
        : status === "trialing"
          ? "trialing"
          : null;

  return {
    level: clampedLevel,
    planKey,
    status,
    hasActiveSubscription,
    isGranted,
    grantReason: typeof grant?.reason === "string" ? grant.reason : null,
    periodEnd: sub?.currentPeriodEnd || null,
    trialDaysLeft,
    cancelAtPeriodEnd,
    hasStripeCustomer: Boolean(billing?.hasStripeCustomer),
    portalAvailable: Boolean(billing?.portalAvailable),
    bannerKind,
  };
}

/**
 * Computes the effective notification delivery state ("What you'll actually receive").
 */
export function effectiveNotifications({
  prefs = null,
  devicePushEnabled = false,
  followedClubsCount = 0,
  fantasyCount = 0,
} = {}) {
  const active = cleanNotificationPrefs(prefs) ?? DEFAULT_NOTIFICATION_PREFS;
  const teams = Math.max(0, Number(followedClubsCount) || 0);
  const fantasy = Math.max(0, Number(fantasyCount) || 0);

  const resolveChannels = (cfg, count, emptyState) => {
    if (count === 0) return emptyState;
    const pushOn = Boolean(cfg?.push);
    const emailOn = Boolean(cfg?.email);
    if (pushOn && devicePushEnabled && emailOn) return "push_and_email";
    if (pushOn && devicePushEnabled) return "push";
    if (emailOn) return "email";
    if (pushOn && !devicePushEnabled) return "push_needs_device";
    return "off";
  };

  const matchReports = resolveChannels(active.matchReports, teams, "no_teams");
  const fantasyDeadline = resolveChannels(active.fantasyDeadline, fantasy, "no_fantasy");
  const newsletter = active.newsletter.email ? "email" : "off";
  return { prefs: active, matchReports, fantasyDeadline, newsletter };
}

/** Declarative AI assistant connectors ready for MCP / OAuth wiring. */
export const AI_CONNECTIONS = Object.freeze([
  Object.freeze({ id: "claude", name: "Claude", status: "coming_soon" }),
  Object.freeze({ id: "chatgpt", name: "ChatGPT", status: "coming_soon" }),
]);

/** Declarative analytics tool tiers for the AI Assistants plan comparison table. */
export const AI_TOOLS_BY_PLAN = Object.freeze([
  Object.freeze({ key: "playerStats", free: true, plus: true, pro: true }),
  Object.freeze({ key: "clubStats", free: true, plus: true, pro: true }),
  Object.freeze({ key: "matchSummary", free: true, plus: true, pro: true }),
  Object.freeze({ key: "leagueTable", free: true, plus: true, pro: true }),
  Object.freeze({ key: "leaderboard", free: false, plus: true, pro: true }),
  Object.freeze({ key: "findPlayers", free: false, plus: true, pro: true }),
  Object.freeze({ key: "comparePlayers", free: false, plus: true, pro: true }),
  Object.freeze({ key: "fixtureRun", free: false, plus: true, pro: true }),
  Object.freeze({ key: "playingStyle", free: false, plus: false, pro: true }),
  Object.freeze({ key: "formTrends", free: false, plus: false, pro: true }),
  Object.freeze({ key: "fantasySquad", free: false, plus: true, pro: true }),
  Object.freeze({ key: "teamVulnerabilities", free: false, plus: false, pro: true }),
]);

/** Starter prompt i18n keys for the AI Assistants tab. */
export const AI_STARTER_PROMPT_KEYS = Object.freeze([
  "account.ai.prompt1",
  "account.ai.prompt2",
  "account.ai.prompt3",
  "account.ai.prompt4",
  "account.ai.prompt5",
]);

/** C3: { state, text, detail } when the sync does not work, else null. Without the account API: unavailable (W2). */
export function syncNote(sync, syncOn) {
  const state = syncOn ? sync?.state : "unavailable";
  if (!SAID.has(state)) return null;
  const label = syncLabel({ ...(syncOn ? sync : {}), state });
  return { state, text: `Synchronisation ${label.text.toLocaleLowerCase("fr")}`, detail: label.detail };
}

/**
 * C4: the favourites ({ kind, id, name, imageUrl }, the lists' order) → [{ kind, label, entries, more }], clubs, players,
 * nations; FAVOURITES_PER_KIND each unless the kind is in `opened`. A kind without favourites has no group.
 */
export function favouriteGroups(favourites, opened = new Set()) {
  const list = Array.isArray(favourites) ? favourites : [];
  return KINDS.map(([kind, label]) => {
    const every = list.filter((entry) => entry?.kind === kind && typeof entry.id === "string" && entry.id);
    const entries = opened?.has?.(kind) ? every : every.slice(0, FAVOURITES_PER_KIND);
    return { kind, label, entries, more: every.length - entries.length };
  }).filter((group) => group.entries.length);
}

/** C4: the words of the rest. */
export const moreLabel = (count) => (count === 1 ? "Afficher l’autre" : `Afficher les ${count} autres`);
