// The account page « Lettre » (VI-38, docs/COMPTES_SITE.md section 10). Written before
// dashboard/frontend/src/services/account-page.js:
//  C2 the password row: Better Auth's listAccounts() answer → true (a credential account), false (none), null (unknown).
//  C3 the sync line: said only when the sync fails, is stopped or unavailable.
//  C4 the favourites: one group per kind, 6 each until opened, « Afficher l’autre » / « Afficher les N autres ».
import test from "node:test";
import assert from "node:assert/strict";
import {
  ACCOUNT_TABS,
  AI_CONNECTIONS,
  AI_STARTER_PROMPT_KEYS,
  AI_TOOLS_BY_PLAN,
  FAVOURITES_PER_KIND,
  authProviders,
  effectiveNotifications,
  favouriteGroups,
  hasPassword,
  hashForTab,
  moreLabel,
  normalizeSessions,
  parseSessionAgent,
  resolveAccountTarget,
  resolveBillingView,
  syncNote,
} from "../dashboard/frontend/src/services/account-page.js";

const entry = (kind, n) => ({ kind, id: `${kind[0]}_${n}`, name: `${kind} ${n}`, imageUrl: "" });

test("C2 a credential account has a password; Google alone has none", () => {
  assert.equal(hasPassword({ data: [{ providerId: "credential", accountId: "x" }] }), true);
  assert.equal(hasPassword({ data: [{ providerId: "google" }, { providerId: "credential" }] }), true);
  assert.equal(hasPassword({ data: [{ providerId: "google" }] }), false);
  assert.equal(hasPassword({ data: [] }), false);
});

test("C2 an error, a missing or a strange answer is unknown: the row stays hidden", () => {
  for (const answer of [undefined, null, {}, { error: { status: 500 } }, { data: null, error: { status: 401 } }, { data: "credential" }, { data: { providerId: "credential" } }, "x"])
    assert.equal(hasPassword(answer), null, JSON.stringify(answer));
  assert.equal(hasPassword({ data: [null, 3, { providerId: "credential" }] }), true);
});

test("C3 nothing is said while the sync works or is about to", () => {
  for (const state of ["idle", "syncing", "synced", "something-new", undefined]) assert.equal(syncNote({ state }, true), null, String(state));
  assert.equal(syncNote(null, true), null);
});

test("C3 a failing, stopped or unavailable sync is said, with its reason", () => {
  assert.deepEqual(syncNote({ state: "failed", reason: "Serveur injoignable." }, true), {
    state: "failed",
    text: "Synchronisation en échec",
    detail: "Serveur injoignable. Nouvel essai au prochain changement.",
  });
  assert.deepEqual(syncNote({ state: "failed" }, true), { state: "failed", text: "Synchronisation en échec", detail: "Nouvel essai au prochain changement." });
  assert.deepEqual(syncNote({ state: "stopped", reason: "Version de préférences non reconnue : 2." }, true), {
    state: "stopped",
    text: "Synchronisation arrêtée",
    detail: "Version de préférences non reconnue : 2.",
  });
  assert.deepEqual(syncNote({ state: "unavailable" }, true), { state: "unavailable", text: "Synchronisation indisponible", detail: undefined });
});

test("C3 without the account API the sync is unavailable, whatever the state says (W2)", () => {
  for (const state of ["idle", "synced", "failed"]) assert.equal(syncNote({ state }, false)?.text, "Synchronisation indisponible");
});

test("C4 one group per kind, in the order clubs, players, nations, each in the lists' order", () => {
  const favourites = [entry("players", 1), entry("clubs", 1), entry("nations", 1), entry("clubs", 2), entry("matches", 1)];
  const groups = favouriteGroups(favourites);
  assert.deepEqual(
    groups.map((g) => [g.kind, g.label, g.entries.map((e) => e.id), g.more]),
    [
      ["clubs", "Clubs", ["c_1", "c_2"], 0],
      ["players", "Joueurs", ["p_1"], 0],
      ["nations", "Nations", ["n_1"], 0],
    ],
  );
});

test("C4 six per kind, then the rest when that kind is opened", () => {
  assert.equal(FAVOURITES_PER_KIND, 6);
  const favourites = [...Array.from({ length: 9 }, (_, i) => entry("clubs", i)), ...Array.from({ length: 7 }, (_, i) => entry("players", i))];
  const closed = favouriteGroups(favourites);
  assert.deepEqual(closed.map((g) => [g.kind, g.entries.length, g.more]), [["clubs", 6, 3], ["players", 6, 1]]);
  assert.deepEqual(closed[0].entries.map((e) => e.id), ["c_0", "c_1", "c_2", "c_3", "c_4", "c_5"]);
  const opened = favouriteGroups(favourites, new Set(["players"]));
  assert.deepEqual(opened.map((g) => [g.kind, g.entries.length, g.more]), [["clubs", 6, 3], ["players", 7, 0]]);
});

test("C4 no favourite, or a damaged list, gives no group", () => {
  assert.deepEqual(favouriteGroups([]), []);
  assert.deepEqual(favouriteGroups(null), []);
  assert.deepEqual(favouriteGroups([null, { kind: "clubs" }, { kind: "teams", id: "t_1" }, { kind: "matches", id: "m_1" }]), []);
});

test("C4 the words of the rest", () => {
  assert.equal(moreLabel(1), "Afficher l’autre");
  assert.equal(moreLabel(2), "Afficher les 2 autres");
  assert.equal(moreLabel(12), "Afficher les 12 autres");
});

test("settings tabs and legacy/new hash anchors resolve cleanly", () => {
  assert.deepEqual(
    ACCOUNT_TABS.map((t) => t.id),
    ["profile", "fantasy", "security", "billing", "notifications", "assistants"],
  );
  assert.deepEqual(resolveAccountTarget(""), { tab: "profile", anchor: null });
  assert.deepEqual(resolveAccountTarget("#parametres"), { tab: "profile", anchor: "parametres" });
  assert.deepEqual(resolveAccountTarget("favoris"), { tab: "profile", anchor: "favoris" });
  assert.deepEqual(resolveAccountTarget("#fantasy"), { tab: "fantasy", anchor: "fantasy" });
  assert.deepEqual(resolveAccountTarget("#securite"), { tab: "security", anchor: "securite" });
  assert.deepEqual(resolveAccountTarget("security"), { tab: "security", anchor: "securite" });
  assert.deepEqual(resolveAccountTarget("#abonnement"), { tab: "billing", anchor: "abonnement" });
  assert.deepEqual(resolveAccountTarget("billing"), { tab: "billing", anchor: "abonnement" });
  assert.deepEqual(resolveAccountTarget("#notifications"), { tab: "notifications", anchor: "notifications" });
  assert.deepEqual(resolveAccountTarget("#assistants"), { tab: "assistants", anchor: "assistants" });
  assert.deepEqual(resolveAccountTarget("ai"), { tab: "assistants", anchor: "assistants" });
  assert.deepEqual(resolveAccountTarget("unknown"), { tab: "profile", anchor: null });
  assert.equal(hashForTab("profile"), "");
  assert.equal(hashForTab("fantasy"), "#fantasy");
  assert.equal(hashForTab("security"), "#securite");
  assert.equal(hashForTab("billing"), "#abonnement");
  assert.equal(hashForTab("notifications"), "#notifications");
  assert.equal(hashForTab("assistants"), "#assistants");
});

test("authProviders extracts deduplicated providers alongside password flag", () => {
  assert.deepEqual(authProviders({ data: [{ providerId: "credential" }, { providerId: "Google" }, { providerId: "google" }] }), {
    hasPassword: true,
    providers: ["credential", "google"],
  });
  assert.deepEqual(authProviders({ data: [{ providerId: "google" }] }), {
    hasPassword: false,
    providers: ["google"],
  });
  assert.deepEqual(authProviders({ error: { status: 500 } }), {
    hasPassword: null,
    providers: [],
  });
});

test("parseSessionAgent and normalizeSessions classify devices and sort active sessions", () => {
  assert.deepEqual(
    parseSessionAgent("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"),
    { os: "macOS", browser: "Chrome", device: "desktop", label: "macOS, Chrome" },
  );
  assert.deepEqual(
    parseSessionAgent("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 Version/18.1 Mobile/15E148 Safari/604.1"),
    { os: "iOS", browser: "Safari", device: "mobile", label: "iOS, Safari" },
  );
  assert.deepEqual(
    parseSessionAgent("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"),
    { os: "Windows", browser: "Edge", device: "desktop", label: "Windows, Edge" },
  );
  assert.deepEqual(parseSessionAgent(""), { os: "", browser: "", device: "desktop", label: "" });

  const normalized = normalizeSessions(
    {
      data: [
        { id: "s1", token: "tok-old", userAgent: "Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0", updatedAt: "2026-12-01T10:00:00Z" },
        { id: "s2", token: "tok-cur", userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/131.0 Safari/537.36", updatedAt: "2026-12-07T08:00:00Z" },
        { id: "s3", token: "tok-new", userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0) Safari/604.1", updatedAt: "2026-12-06T12:00:00Z" },
      ],
    },
    { id: "s2", token: "tok-cur" },
  );
  assert.equal(normalized.error, false);
  assert.equal(normalized.current.id, "s2");
  assert.equal(normalized.current.parsed.label, "macOS, Chrome");
  assert.deepEqual(
    normalized.others.map((s) => s.id),
    ["s3", "s1"],
  );
  assert.equal(normalizeSessions({ error: { status: 500 } }).error, true);
});

test("resolveBillingView derives plan, trial countdown, canceling banner, and founder grant states", () => {
  const now = Date.parse("2026-12-07T10:00:00Z");

  const free = resolveBillingView({ level: 1, billing: null, now });
  assert.equal(free.planKey, "free");
  assert.equal(free.status, "free");
  assert.equal(free.hasActiveSubscription, false);
  assert.equal(free.bannerKind, null);

  const cancelingTrial = resolveBillingView({
    level: 3,
    now,
    billing: {
      level: 3,
      hasStripeCustomer: true,
      hasActiveSubscription: true,
      portalAvailable: true,
      grant: null,
      subscription: {
        subscriptionId: "sub_1",
        level: 3,
        status: "trialing",
        currentPeriodEnd: "2026-12-14T10:00:00Z",
        cancelAtPeriodEnd: true,
      },
    },
  });
  assert.equal(cancelingTrial.planKey, "pro");
  assert.equal(cancelingTrial.status, "canceling");
  assert.equal(cancelingTrial.bannerKind, "canceling");
  assert.equal(cancelingTrial.trialDaysLeft, 7);
  assert.equal(cancelingTrial.hasActiveSubscription, true);
  assert.equal(cancelingTrial.portalAvailable, true);

  const founder = resolveBillingView({
    level: 4,
    now,
    billing: {
      level: 4,
      hasStripeCustomer: false,
      hasActiveSubscription: false,
      grant: { level: 4, reason: "fondateur (hugo)", grantedAt: "2026-11-25T00:00:00Z" },
      subscription: null,
      portalAvailable: false,
    },
  });
  assert.equal(founder.planKey, "founder");
  assert.equal(founder.status, "founder");
  assert.equal(founder.isGranted, true);
  assert.equal(founder.hasActiveSubscription, false);
});

test("effectiveNotifications computes accurate delivery summaries across combinations", () => {
  assert.equal(
    effectiveNotifications({ prefs: null, devicePushEnabled: false, followedClubsCount: 0 }).matchReports,
    "no_teams",
  );
  assert.equal(
    effectiveNotifications({ prefs: { matchReports: { push: true, email: false } }, devicePushEnabled: false, followedClubsCount: 2 }).matchReports,
    "push_needs_device",
  );
  assert.equal(
    effectiveNotifications({ prefs: { matchReports: { push: true, email: false } }, devicePushEnabled: true, followedClubsCount: 2 }).matchReports,
    "push",
  );
  assert.equal(
    effectiveNotifications({ prefs: { matchReports: { push: true, email: true } }, devicePushEnabled: true, followedClubsCount: 1 }).matchReports,
    "push_and_email",
  );
  assert.equal(
    effectiveNotifications({ prefs: { matchReports: { push: false, email: true } }, devicePushEnabled: false, followedClubsCount: 1 }).matchReports,
    "email",
  );
  assert.equal(
    effectiveNotifications({ prefs: { matchReports: { push: false, email: false }, newsletter: { email: true } }, devicePushEnabled: true, followedClubsCount: 1 }).newsletter,
    "email",
  );
  assert.equal(
    effectiveNotifications({ prefs: null, devicePushEnabled: true, followedClubsCount: 0, fantasyCount: 0 }).fantasyDeadline,
    "no_fantasy",
  );
  assert.equal(
    effectiveNotifications({ prefs: { fantasyDeadline: { push: true, email: true } }, devicePushEnabled: true, followedClubsCount: 0, fantasyCount: 1 }).fantasyDeadline,
    "push_and_email",
  );
  assert.ok(AI_CONNECTIONS.length >= 2);
  assert.ok(AI_TOOLS_BY_PLAN.length >= 10);
  assert.equal(AI_STARTER_PROMPT_KEYS.length, 5);
});
