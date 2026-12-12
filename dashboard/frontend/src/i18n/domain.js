// Shared domain label translators for metrics, presets, and position buckets (#111 / VI-62).
import { explain } from "../services/glossary.js";
import { SEASON_METRICS } from "../services/season-player.js";

const POSITION_BUCKET_KEYS = Object.freeze({
  gardien: "metrics.position.goalkeeper",
  "gardien de but": "metrics.position.goalkeeper",
  goalkeeper: "metrics.position.goalkeeper",
  "défenseur": "metrics.position.defender",
  defenseur: "metrics.position.defender",
  defender: "metrics.position.defender",
  "défenseur central": "ranking.position.centre_back",
  "defenseur central": "ranking.position.centre_back",
  centre_back: "ranking.position.centre_back",
  "latéral": "ranking.position.full_back",
  lateral: "ranking.position.full_back",
  "latéral / piston": "ranking.position.full_back",
  "lateral / piston": "ranking.position.full_back",
  full_back: "ranking.position.full_back",
  milieu: "metrics.position.midfielder",
  midfielder: "metrics.position.midfielder",
  "milieu défensif": "ranking.position.defensive_midfielder",
  "milieu defensif": "ranking.position.defensive_midfielder",
  defensive_midfielder: "ranking.position.defensive_midfielder",
  "milieu central": "ranking.position.central_midfielder",
  central_midfielder: "ranking.position.central_midfielder",
  "milieu offensif": "metrics.position.attacking_midfielder",
  attacking_midfielder: "metrics.position.attacking_midfielder",
  ailier: "ranking.position.winger",
  "ailier / milieu offensif": "ranking.position.winger",
  winger: "ranking.position.winger",
  attaquant: "metrics.position.forward",
  forward: "metrics.position.forward",
  "avant-centre": "ranking.position.centre_forward",
  centre_forward: "ranking.position.centre_forward",
});

const METRIC_DESCRIPTION_KEYS = Object.freeze({
  duelRate: "research.metricDesc.duelRate",
  passAccuracy: "research.metricDesc.passAccuracy",
});

/** Resolves a scouting metric's modal description by metric key (preserving ratio formulas and FR definitions). */
export function localizeMetricDescription(metric, definition, t, glossary, lang = "fr") {
  const descKey = METRIC_DESCRIPTION_KEYS[metric];
  if (descKey && t) {
    const translated = t(descKey);
    if (translated && translated !== descKey) return translated;
  }
  if (lang === "fr" && definition?.description) return definition.description;
  return explain(definition?.label, glossary) || "";
}

/** Translates a SEASON_METRICS / SCOUT_METRICS key via `metrics.<key>`. */
export function localizeMetricLabel(key, t, fallback) {
  if (!key) return fallback || "";
  const msgKey = `metrics.${key}`;
  const translated = t(msgKey);
  if (translated && translated !== msgKey) return translated;
  return fallback || SEASON_METRICS[key]?.label || key;
}

/** Translates a METRIC_PRESETS id (`overview`, `attack`, `creation`, `defence`, `keeper`). */
export function localizeMetricPreset(id, t, fallback) {
  if (!id) return fallback || "";
  const msgKey = `metrics.preset.${id}`;
  const translated = t(msgKey);
  return translated && translated !== msgKey ? translated : fallback || id;
}

/** Translates French or raw position bucket labels (`Attaquant`, `Milieu offensif`, `Défenseur`, etc.). */
export function localizePositionBucket(position, t) {
  if (!position || position === "—") return position || "";
  const key = POSITION_BUCKET_KEYS[String(position).trim().toLowerCase()];
  if (!key) return position;
  const translated = t(key);
  return translated && translated !== key ? translated : position;
}

/** Localized account plan label matching `services/account-messages.js` `planLabel`. */
export function localizePlanLabel(level, t) {
  if (!t) return level >= 4 ? "Fondateur" : level === 3 ? "Pro" : level === 2 ? "Plus" : "Gratuit";
  if (level >= 4) return t("account.plan.founder");
  if (level === 3) return t("account.plan.pro");
  if (level === 2) return t("account.plan.plus");
  return t("account.plan.free");
}

/** Localized Better Auth / Neon sign-in, sign-up, OTP, or password error matching `authErrorMessage`. */
export function localizeAuthError(error, t) {
  if (!t) return "";
  const raw = error?.error && typeof error.error === "object" ? error.error : {};
  const code = typeof raw.code === "string" ? raw.code : typeof error?.code === "string" ? error.code : "";
  const normalized = typeof error?.code === "string" ? error.code : "";
  const status = Number(raw.status ?? error?.status) || 0;
  const is = (...codes) => codes.includes(code) || codes.includes(normalized);
  if (is("INVALID_EMAIL_OR_PASSWORD", "INVALID_PASSWORD", "USER_NOT_FOUND", "invalid_credentials", "user_not_found"))
    return t("auth.err.invalidCredentials");
  if (code.startsWith("USER_ALREADY_EXISTS") || is("user_already_exists", "email_exists"))
    return t("auth.err.userExists");
  if (is("PASSWORD_TOO_SHORT", "weak_password")) return t("auth.err.passwordTooShort");
  if (is("PASSWORD_TOO_LONG")) return t("auth.err.passwordTooLong");
  if (is("INVALID_EMAIL", "email_address_invalid")) return t("auth.err.invalidEmail");
  if (is("EMAIL_NOT_VERIFIED", "email_not_confirmed")) return t("auth.err.emailNotVerified");
  if (is("INVALID_OTP")) return t("auth.err.invalidOtp");
  if (is("OTP_EXPIRED")) return t("auth.err.otpExpired");
  if (is("TOO_MANY_ATTEMPTS")) return t("auth.err.tooManyAttempts");
  if (is("over_email_send_rate_limit")) return t("auth.err.emailRateLimit");
  if (
    is("PROVIDER_NOT_FOUND", "SOCIAL_SIGN_IN_FAILED", "oauth_provider_not_supported", "bad_oauth_callback", "oauth_callback_failed") ||
    code.startsWith("OAUTH")
  )
    return t("auth.err.googleUnavailable");
  if (status === 429 || is("over_request_rate_limit")) return t("auth.err.rateLimit");
  if (code.startsWith("NETWORK_") || status === 502 || status === 0 || error instanceof TypeError)
    return t("auth.err.unreachable");
  if (code.endsWith("ORIGIN")) return t("auth.err.unreachable");
  return t("auth.err.tempUnavailable");
}

/** Localized Google OAuth return error matching `returnErrorMessage`. */
export function localizeReturnError(code, t) {
  if (!t) return "";
  if (code === "account_not_linked") return t("auth.return.accountNotLinked");
  if (code === "access_denied") return t("auth.return.accessDenied");
  const generic = t("auth.return.generic");
  return typeof code === "string" && code ? `${generic} (${code})` : generic;
}

/** Localized account deletion refusal matching `deletionMessage`. */
export function localizeDeletionError(error, t) {
  if (!t) return "";
  switch (error?.code) {
    case "DELETION_UNAVAILABLE":
    case "SYNC_UNAVAILABLE":
      return t("account.del.unavailable");
    case "SUBSCRIPTION_ACTIVE":
      return t("account.del.subscriptionActive");
    case "IDENTITY_DELETE_FAILED":
      return t("account.del.identityFailed");
    case "ACCOUNT_ERASED":
      return t("account.del.alreadyErased");
    default:
      return error?.status === 0 || error?.code === "ACCOUNT_UNREACHABLE"
        ? t("account.del.unreachable")
        : t("account.del.failed");
  }
}

/** Localized account sync status notice matching `services/account-page.js` `syncNote`. */
export function localizeSyncNote(sync, syncOn, t) {
  const state = syncOn ? sync?.state : "unavailable";
  if (state !== "failed" && state !== "stopped" && state !== "unavailable") return null;
  if (!t) return null;
  if (state === "unavailable") return { state, text: t("account.sync.unavailable"), detail: undefined };
  const reason = sync?.reason ? localizeServiceError(sync.reason, t) : "";
  if (state === "stopped") return { state, text: t("account.sync.stopped"), detail: reason || undefined };
  return {
    state,
    text: t("account.sync.failed"),
    detail: [reason, t("account.sync.retryNext")].filter(Boolean).join(" "),
  };
}

/** Maps known French error strings thrown by immutable services to localized copy. */
export function localizeServiceError(error, t) {
  const msg = typeof error === "string" ? error : error?.message ? String(error.message) : "";
  if (!msg || !t) return msg;
  const httpMatch = /^Données indisponibles \(HTTP (\d+)\)$/.exec(msg.trim());
  if (httpMatch) return t("errors.dataUnavailableHttp", { status: httpMatch[1] });
  switch (msg.trim()) {
    case "Données momentanément indisponibles.":
      return t("errors.dataTempUnavailable");
    case "Trop de lectures en attente. Réessayez dans un instant.":
      return t("errors.tooManyRequests");
    case "Pool européen indisponible.":
      return t("errors.euroPoolUnavailable");
    case "Le serveur des comptes ne répond pas.":
      return t("errors.accountServerUnreachable");
    default:
      return msg;
  }
}
