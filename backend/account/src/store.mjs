/**
 * The store: the only code with a connection to the account tables (login vega_v2_account, group
 * vega_account, one connection per copy of the function). It takes typed commands and nothing
 * else, and answers `{ ok: true, value }` or `{ ok: false, code, message }`; an unexpected
 * failure is thrown (the Lambda runtime reports it as a function error). Failure modes:
 * FAILURE_MODES.md, section 7 (D1 to D14), S16, S17 and section 9.
 *
 * Commands: session, getPreferences, putPreferences, export, erase. Every write of one account
 * runs under a transaction lock on that account, so two writes never mix. The preferences are one
 * document per account (the site's contract, stored as sent; src/contract.mjs checks it).
 */
import pg from "pg";
import { checkContract, ContractError } from "./contract.mjs";

const ACCOUNT_ID = /^[A-Za-z0-9_-]{1,64}$/;
const DATE_OID = 1082;
// A calendar date stays the text PostgreSQL sends (as in backend/api/src/db.mjs).
const types = { getTypeParser: (oid, format) => (oid === DATE_OID ? (value) => value : pg.types.getTypeParser(oid, format)) };

/**
 * The pool of the store. `role`: the group role to act as (vega_account); `ca`: the RDS CA,
 * TLS verified, never disabled; `idleSessionMs`: the base closes a session left idle that long
 * (a frozen copy of the function keeps its connection otherwise).
 */
export function createPool(connectionString, { max = 1, timeoutMs = 5000, role = null, ca = null, idleSessionMs = null, Pool = pg.Pool } = {}) {
  if (role !== null && !/^[a-z_][a-z0-9_]{0,62}$/.test(role)) throw new Error("invalid role");
  if (idleSessionMs !== null && !(Number.isInteger(idleSessionMs) && idleSessionMs > 0)) throw new Error("invalid idle session limit");
  const pool = new Pool({
    connectionString,
    max,
    types,
    idleTimeoutMillis: 300_000,
    keepAlive: true,
    ...(ca && { ssl: { ca, rejectUnauthorized: true } }),
    options: `-c statement_timeout=${timeoutMs} -c lock_timeout=3000 -c search_path=account${idleSessionMs ? ` -c idle_session_timeout=${idleSessionMs}` : ""}${role ? ` -c role=${role}` : ""}`,
  });
  // An idle connection closed by the base or the network: the pool drops it.
  pool.on("error", () => {});
  return pool;
}

/** Fields each command requires, and may take, beyond `command` and `accountId`. */
const COMMANDS = {
  session: { required: [], optional: [] },
  completeOnboarding: { required: [], optional: [] },
  getBilling: { required: [], optional: [] },
  getPreferences: { required: [], optional: [] },
  putPreferences: { required: ["preferences"], optional: ["ifMatch"] },
  export: { required: [], optional: [] },
  erase: { required: [], optional: [] },
};

class Refusal extends Error {
  constructor(code, message, details = {}) {
    super(message);
    this.code = code;
    this.details = details;
  }
}
const refuse = (code, message, details = {}) => ({ ok: false, code, message, ...details });
const lost = (error) =>
  error.code === "57P05" || (!error.severity && (["ECONNRESET", "EPIPE", "ETIMEDOUT"].includes(error.code) || /Connection terminated|connection.*(closed|ended)/i.test(error.message || "")));
const iso = (value) => (value instanceof Date ? value.toISOString() : value);

/** The command if it is one, else null. */
function checked(command) {
  if (command === null || typeof command !== "object" || Array.isArray(command)) return null;
  if (typeof command.command !== "string" || !Object.hasOwn(COMMANDS, command.command)) return null;
  const { required, optional } = COMMANDS[command.command];
  if (Object.keys(command).some((key) => !["command", "accountId", ...required, ...optional].includes(key))) return null;
  if (required.some((field) => command[field] === undefined)) return null;
  if (typeof command.accountId !== "string" || !ACCOUNT_ID.test(command.accountId)) return null;
  if (Object.hasOwn(command, "ifMatch") && !(Number.isSafeInteger(command.ifMatch) && command.ifMatch >= 1)) return null;
  return command;
}

/** The stored document and its revision, both null when the account never saved. */
async function readDocument(client, id) {
  const row = (await client.query("SELECT document, revision, updated_at FROM account.preferences WHERE account_id = $1", [id])).rows[0];
  return row ? { contract: row.document, revision: Number(row.revision), updatedAt: iso(row.updated_at) } : null;
}

/** Everything the base holds for one account (X1), timestamps as ISO text. */
async function exportOf(client, id) {
  const account = (
    await client.query(
      "SELECT account_id, created_at, last_seen_on, is_onboarded, onboarded_at, account.level_of(account_id) AS level FROM account.accounts WHERE account_id = $1",
      [id],
    )
  ).rows[0];
  const grant = (await client.query("SELECT level, reason, granted_at FROM account.grants WHERE account_id = $1", [id])).rows[0];
  const customer = (await client.query("SELECT customer_id, created_at FROM account.stripe_customers WHERE account_id = $1", [id])).rows[0];
  const subscriptions = (
    await client.query(
      "SELECT subscription_id, level, status, current_period_end, cancel_at_period_end, event_created, updated_at FROM account.subscriptions WHERE account_id = $1 ORDER BY subscription_id",
      [id],
    )
  ).rows;
  return {
    account: account
      ? {
          accountId: account.account_id,
          createdAt: iso(account.created_at),
          lastSeenOn: account.last_seen_on,
          isOnboarded: account.is_onboarded,
          onboardedAt: iso(account.onboarded_at),
          level: account.level,
          // A level given by hand, outside Stripe (sql/003, S18), or null.
          grant: grant ? { level: grant.level, reason: grant.reason, grantedAt: iso(grant.granted_at) } : null,
        }
      : null,
    preferences: await readDocument(client, id),
    stripe: {
      customer: customer ? { customerId: customer.customer_id, createdAt: iso(customer.created_at) } : null,
      subscriptions: subscriptions.map((s) => ({
        subscriptionId: s.subscription_id,
        level: s.level,
        status: s.status,
        currentPeriodEnd: iso(s.current_period_end),
        cancelAtPeriodEnd: s.cancel_at_period_end,
        eventCreated: iso(s.event_created),
        updatedAt: iso(s.updated_at),
      })),
    },
  };
}

// Runs AFTER transaction() acquires pg_advisory_xact_lock(hashtextextended($1, 38)) in a preceding statement
// so PostgreSQL READ COMMITTED takes a fresh post-lock snapshot (preventing concurrent erase() from being missed
// by a pre-lock CTE snapshot, PERF-ACC-2).
const SESSION_POST_LOCK_SQL = `WITH erased AS MATERIALIZED (
  SELECT EXISTS (SELECT 1 FROM account.erasures e WHERE e.account_id = $1) AS is_erased
),
ins AS (
  INSERT INTO account.accounts (account_id)
  SELECT $1 FROM erased WHERE NOT is_erased
  ON CONFLICT (account_id) DO NOTHING
  RETURNING is_onboarded
),
upd AS (
  UPDATE account.accounts a
  SET last_seen_on = current_date
  FROM erased e
  WHERE NOT e.is_erased AND a.account_id = $1 AND a.last_seen_on < current_date
  RETURNING a.is_onboarded
),
cur AS (
  SELECT a.is_onboarded
  FROM account.accounts a, erased e
  WHERE NOT e.is_erased AND a.account_id = $1
)
SELECT e.is_erased,
       EXISTS (SELECT 1 FROM ins) AS created,
       coalesce((SELECT is_onboarded FROM ins), (SELECT is_onboarded FROM upd), (SELECT is_onboarded FROM cur)) AS is_onboarded,
       CASE WHEN e.is_erased THEN NULL
            WHEN EXISTS (SELECT 1 FROM ins) THEN 1::smallint
            ELSE account.level_of($1)
       END AS level
FROM erased e`;

const GET_PREFERENCES_SQL = `SELECT EXISTS (SELECT 1 FROM account.erasures WHERE account_id = $1) AS is_erased,
       p.document, p.revision, p.updated_at
FROM (SELECT $1::text AS account_id) q
LEFT JOIN account.preferences p ON p.account_id = q.account_id`;

const GET_BILLING_SQL = `SELECT
       EXISTS (SELECT 1 FROM account.erasures WHERE account_id = $1) AS is_erased,
       greatest(1, account.level_of($1))::smallint AS level,
       EXISTS (SELECT 1 FROM account.stripe_customers WHERE account_id = $1) AS has_stripe_customer,
       EXISTS (
         SELECT 1 FROM account.subscriptions
         WHERE account_id = $1 AND status IN ('trialing', 'active', 'past_due') AND current_period_end > now()
       ) AS has_active_subscription,
       g.level AS grant_level,
       g.reason AS grant_reason,
       g.granted_at AS grant_at,
       s.subscription_id,
       s.level AS sub_level,
       s.status AS sub_status,
       s.current_period_end AS sub_period_end,
       s.cancel_at_period_end AS sub_cancel_at_period_end,
       s.updated_at AS sub_updated_at
FROM (SELECT $1::text AS account_id) q
LEFT JOIN account.grants g ON g.account_id = q.account_id
LEFT JOIN LATERAL (
  SELECT subscription_id, level, status, current_period_end, cancel_at_period_end, updated_at
  FROM account.subscriptions
  WHERE account_id = q.account_id
  ORDER BY
    (status IN ('trialing', 'active', 'past_due') AND current_period_end > now()) DESC,
    level DESC,
    current_period_end DESC,
    updated_at DESC
  LIMIT 1
) s ON true`;

/**
 * The store's handler. `pool`: from createPool. `hooks.beforeDocument`: a test's way to fail a
 * write halfway (D6); none in production.
 */
export function createStore({ pool, hooks = {} }) {
  /** Runs a unit of work on a pooled client, retrying once only while the caller marks retryable (PERF-ACC-1). */
  async function withRetry(fn, { canRetry = lost } = {}) {
    for (let attempt = 0; attempt < 2; attempt++) {
      const client = await pool.connect();
      let failure = null;
      let retryable = true;
      try {
        return await fn(client, () => {
          retryable = false;
        });
      } catch (error) {
        failure = error;
        if (retryable && attempt === 0 && canRetry(error)) continue;
        throw error;
      } finally {
        client.release(failure && lost(failure) ? failure : undefined);
      }
    }
  }

  /** Runs `work` in one transaction; a write locks the account, an erased account is refused.
   * Retries once ONLY if BEGIN itself fails on an idle/dead connection (57P05/ECONNRESET); never
   * retries once BEGIN succeeds so a lost COMMIT can never turn a write into false 409 STALE. */
  async function transaction(id, work, { write, allowErased = false }) {
    return withRetry(async (client, stopRetry) => {
      try {
        await client.query(write ? "BEGIN" : "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY");
        stopRetry();
        if (write) await client.query("SELECT pg_advisory_xact_lock(hashtextextended($1, 38))", [id]);
        if (!allowErased && (await client.query("SELECT 1 FROM account.erasures WHERE account_id = $1", [id])).rowCount)
          throw new Refusal("ACCOUNT_ERASED", "this account was erased");
        const value = await work(client);
        await client.query("COMMIT");
        return { ok: true, value };
      } catch (error) {
        if (!lost(error)) await client.query("ROLLBACK").catch(() => {});
        if (error instanceof Refusal) return refuse(error.code, error.message, error.details);
        if (error instanceof ContractError) return refuse(error.code, error.message);
        // A string jsonb cannot hold, should one pass the document's check (C5).
        if (error.code === "22P05") return refuse("CONTRACT_INVALID", "the preferences hold text the base cannot store");
        throw error;
      }
    });
  }

  const run = {
    // Post-lock single-statement upsert + daily last_seen_on update + erasure/level check inside transaction()
    // (PERF-ACC-2: 8 -> 4 SQL round-trips, BEGIN-only retry, fresh post-lock READ COMMITTED snapshot).
    session: (id) =>
      transaction(
        id,
        async (client) => {
          const row = (await client.query(SESSION_POST_LOCK_SQL, [id])).rows[0];
          if (row?.is_erased) throw new Refusal("ACCOUNT_ERASED", "this account was erased");
          return { created: Boolean(row.created), level: Number(row.level), isOnboarded: Boolean(row.is_onboarded) };
        },
        { write: true, allowErased: true },
      ),
    completeOnboarding: (id) =>
      transaction(id, async (client) => {
        const inserted = await client.query(
          "INSERT INTO account.accounts (account_id, is_onboarded, onboarded_at) VALUES ($1, true, now()) ON CONFLICT DO NOTHING RETURNING is_onboarded, onboarded_at",
          [id],
        );
        if (inserted.rowCount) {
          const row = inserted.rows[0];
          return { isOnboarded: row.is_onboarded, onboardedAt: iso(row.onboarded_at) };
        }
        // Idempotent: no row write when already onboarded (D16).
        const updated = await client.query(
          "UPDATE account.accounts SET is_onboarded = true, onboarded_at = coalesce(onboarded_at, now()) WHERE account_id = $1 AND NOT is_onboarded RETURNING is_onboarded, onboarded_at",
          [id],
        );
        const row = updated.rowCount
          ? updated.rows[0]
          : (await client.query("SELECT is_onboarded, onboarded_at FROM account.accounts WHERE account_id = $1", [id])).rows[0];
        return { isOnboarded: row.is_onboarded, onboardedAt: iso(row.onboarded_at) };
      }, { write: true }),
    // Single read-only statement (PERF-ACC-2: 4 -> 1 SQL round-trip, no BEGIN/COMMIT overhead).
    getBilling: (id) =>
      withRetry(async (client) => {
        const row = (await client.query(GET_BILLING_SQL, [id])).rows[0];
        if (row?.is_erased) return refuse("ACCOUNT_ERASED", "this account was erased");
        return {
          ok: true,
          value: {
            level: Number(row?.level ?? 1),
            hasStripeCustomer: Boolean(row?.has_stripe_customer),
            hasActiveSubscription: Boolean(row?.has_active_subscription),
            grant:
              row?.grant_level != null
                ? { level: Number(row.grant_level), reason: row.grant_reason, grantedAt: iso(row.grant_at) }
                : null,
            subscription: row?.subscription_id
              ? {
                  subscriptionId: row.subscription_id,
                  level: Number(row.sub_level),
                  status: row.sub_status,
                  currentPeriodEnd: iso(row.sub_period_end),
                  cancelAtPeriodEnd: Boolean(row.sub_cancel_at_period_end),
                  updatedAt: iso(row.sub_updated_at),
                }
              : null,
          },
        };
      }),
    getPreferences: (id) =>
      withRetry(async (client) => {
        const row = (await client.query(GET_PREFERENCES_SQL, [id])).rows[0];
        if (row?.is_erased) return refuse("ACCOUNT_ERASED", "this account was erased");
        return {
          ok: true,
          value: row?.revision != null ? { contract: row.document, revision: Number(row.revision) } : { contract: null, revision: null },
        };
      }),
    putPreferences: (id, { preferences, ifMatch }) => {
      const text = checkContract(preferences);
      return transaction(id, async (client) => {
        await client.query("INSERT INTO account.accounts (account_id) VALUES ($1) ON CONFLICT DO NOTHING", [id]);
        hooks.beforeDocument?.();
        // One statement each way: with If-Match, written only over the revision named (D14).
        const written =
          ifMatch === undefined
            ? await client.query(
                `INSERT INTO account.preferences AS p (account_id, document) VALUES ($1, $2::jsonb)
                 ON CONFLICT (account_id) DO UPDATE SET document = EXCLUDED.document, revision = p.revision + 1, updated_at = now()
                 RETURNING revision`,
                [id, text],
              )
            : await client.query("UPDATE account.preferences SET document = $2::jsonb, revision = revision + 1, updated_at = now() WHERE account_id = $1 AND revision = $3 RETURNING revision", [id, text, ifMatch]);
        if (!written.rowCount) {
          const held = await readDocument(client, id);
          throw new Refusal("STALE", "the preferences changed since that revision", { revision: held?.revision ?? null });
        }
        return { revision: Number(written.rows[0].revision) };
      }, { write: true });
    },
    export: (id) => transaction(id, (client) => exportOf(client, id), { write: false }),
    // The tombstone first, then the account row and everything that hangs from it (cascade).
    erase: (id) =>
      transaction(id, async (client) => {
        const live = await client.query("SELECT 1 FROM account.subscriptions WHERE account_id = $1 AND status IN ('trialing', 'active', 'past_due') AND current_period_end > now()", [id]);
        if (live.rowCount) throw new Refusal("SUBSCRIPTION_ACTIVE", "a subscription is live: cancel it first");
        await client.query("INSERT INTO account.erasures (account_id) VALUES ($1) ON CONFLICT DO NOTHING", [id]);
        return { erased: (await client.query("DELETE FROM account.accounts WHERE account_id = $1", [id])).rowCount === 1 };
      }, { write: true, allowErased: true }),
  };

  async function handle(command) {
    const valid = checked(command);
    if (!valid) return refuse("INVALID_COMMAND", "not a command of the store");
    try {
      return await run[valid.command](valid.accountId, valid);
    } catch (error) {
      if (error instanceof ContractError) return refuse(error.code, error.message);
      throw error;
    }
  }
  return { handle, end: () => pool.end() };
}
