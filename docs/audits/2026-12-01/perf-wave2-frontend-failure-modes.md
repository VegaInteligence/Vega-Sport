# Frontend & Server-Proxy Wave 2 Performance Failure Modes

Written **before** tests and implementation per `AGENTS.md`. Covers the three zero-visual-change speed optimizations in `dashboard/frontend/**`:

1. Direct CloudFront `/data/*` CORS crest colour extraction in `useCrestColours.js` (eliminating Vercel `cle1` `/api/crest/[...path]` proxy hops).
2. Zero-TTL, read-only per-session Neon Auth singleflight coalescing in `session-jwt-cache.js` / `account-proxy.js` / `neon-auth.js` / `app/api/auth/[...path]/route.js` (deduplicating concurrent same-session `GET`/`HEAD` `/api/account/*` token exchanges while preserving immediate cross-instance session revocation).
3. Default-state `vega.home.v1` ISR routing in `proxy.js` (eliminating warm `/` and Header Logo `home-dynamic` `_rsc` / HTML misses for unpersonalized visitors).

---

## Pillar 1 — Direct CloudFront CORS Crest Colour Extraction (`useCrestColours.js`)

CloudFront `/data/*` now serves `Access-Control-Allow-Origin: *` via the `MediaHeaders` response headers policy (`OriginOverride: true`; returns `Vary: Origin` on non-CORS `<img>` requests and `Access-Control-Allow-Origin: *` on CORS requests, `200 9ms Hit from cloudfront`). Reading crests directly from CloudFront eliminates a transatlantic Vercel `cle1` serverless hop per crest on `/`, `/matchs?id=...`, and `/clubs?id=...` while keeping `/api/crest/[...path]/route.js` intact as fallback.

### FM-W2.1 Direct CloudFront CORS Load & `crossOrigin` Ordering
- **Failure mode**: Setting `image.src` before `image.crossOrigin = "anonymous"`, or continuing to rewrite validated `API_ORIGIN` `/data/sources/...` URLs to `/api/crest/...`, triggers either a tainted canvas (`SecurityError`) or an unnecessary Vercel `cle1` serverless invocation on every crest read.
- **Edge cases**:
  - `safeResolvedMedia(resolved)` rejects non-`API_ORIGIN` hosts, query strings, path traversal, and invalid extensions, returning `""` (no network request made).
  - A purely monochrome (black/white/grey) crest whose canvas `getImageData()` succeeds with `crestColours(data) === []` MUST NOT trigger fallback retries or `/api/crest/...` requests; empty colour output from a readable image is a valid result.
  - `read` cache deduplicates concurrent and repeated reads of the same validated crest URL and bounds stored entries (max 256) to prevent unbounded growth in long-lived SPA sessions.
- **Expected outcome**: Valid CloudFront `/data/sources/...` crest URLs set `crossOrigin = "anonymous"` and `referrerPolicy = "no-referrer"` before assigning `image.src = address`, reading pixels directly from CloudFront with zero `/api/crest/...` requests on the happy path.

### FM-W2.2 Chrome Non-CORS Warm-Cache Quirk & Pre-CORS `immutable` Cache Recovery
- **Failure mode**: `DirectMediaImage` renders `<img src="https://dngp6kh9jx2bl.cloudfront.net/data/sources/...">` without `crossOrigin`. Returning visitors with a pre-CORS 1-year `immutable` HTTP disk cache entry (cached before `MediaHeaders` added `Access-Control-Allow-Origin: *` and `Vary: Origin`) or browsers that reuse a non-CORS image cache entry cause `new Image()` with `crossOrigin = "anonymous"` to fire `onerror` or throw `SecurityError` inside `context.getImageData()`.
- **Edge cases**:
  - Attempt 1 (`new Image()` with `crossOrigin = "anonymous"`) fires `onerror`, loads `0×0` dimensions, or throws `SecurityError` in `canvas.getContext("2d").getImageData()`.
  - Attempt 2 performs a single cache-safe CORS retry via `fetch(address, { mode: "cors", credentials: "omit", cache: "reload", referrerPolicy: "no-referrer" })`, bypassing any stale non-CORS disk cache entry and refreshing the cache with the live CloudFront `Access-Control-Allow-Origin: *` response.
  - Decoding the fetched `Blob` uses `createImageBitmap(blob)` (always calling `bitmap.close()` in `finally`) and falls back to `URL.createObjectURL(blob)` + `new Image()` (always calling `URL.revokeObjectURL(objectUrl)` in `finally`) if `createImageBitmap` is unavailable or fails.
  - Only **one** CORS `fetch` retry is attempted per crest URL (no retry loop).
- **Expected outcome**: Both `onerror` and canvas `SecurityError` recover seamlessly in 1 CloudFront CORS `cache: "reload"` fetch without hitting `/api/crest/...`, leaking `ImageBitmap`, or leaking `blob:` object URLs.

### FM-W2.3 Same-Origin `/api/crest/[...path]` Fallback & Total Failure Resilience
- **Failure mode**: If a corporate proxy strips `Access-Control-Allow-Origin`, `fetch` rejects, or the CORS fetch returns a non-OK status, failing silently with `[]` would drop team crest colours unnecessarily even though `/api/crest/[...path]` works same-origin. Conversely, if `/api/crest/[...path]` also fails, `useCrestColours` must never throw an unhandled rejection.
- **Edge cases**:
  - Attempt 1 fails (`onerror` or `SecurityError`) AND Attempt 2 (`fetch`) rejects or returns `502`/`404` -> Attempt 3 loads `"/api/crest" + new URL(address).pathname` via same-origin `new Image()` (no `crossOrigin` attribute).
  - All 3 attempts fail -> resolves cleanly to `[]` (pages keep theme fallback `--home` / `--away`).
  - `app/api/crest/[...path]/route.js` remains intact for fallback and legacy callers (`tests/crest-route.test.mjs` R25 unchanged).
- **Expected outcome**: Crests recover via `/api/crest/...` whenever direct CORS fails, never break visual styling, and never reject `coloursOf()`.

---

## Pillar 2 — Zero-TTL Read-Only Per-Session Neon Token Coalescing (`session-jwt-cache.js`, `account-proxy.js`, `neon-auth.js`, `app/api/auth/[...path]/route.js`)

On Vercel serverless, auth revocation requests (`POST /api/auth/sign-out`, `DELETE /api/account`) and subsequent `/api/account/*` requests can hit different warm server instances, and `backend/account/src/session.mjs` verifies JWT signatures offline via JWKS without checking revocation. Because no shared KV/Redis store exists in this stack, any process-local post-response JWT TTL cache would keep authorizing a revoked session cookie on Instance A after sign-out/erasure on Instance B. Therefore `session-jwt-cache.js` performs **strictly zero-TTL in-flight coalescing (singleflight) for concurrent read-only (`GET`/`HEAD`) requests ONLY**, with 0 ms post-settlement retention and full mutation bypass.

### FM-W2.4 Strict Session Isolation & Key Hygiene (No Cross-User Contamination)
- **Failure mode**: Storing raw session cookies in memory, coalescing across distinct sessions, or coalescing when the session cookie is absent could leak one user's JWT to another user or expose raw cookie material in memory dumps/logs.
- **Edge cases**:
  - Two distinct users with different `__Secure-neon-auth.session_token` cookie values MUST NEVER share an in-flight `getToken()` promise.
  - Requests with no `Cookie` header, an empty `Cookie` header, an empty `__Secure-neon-auth.session_token=`, or only non-session cookies (`vega.lang=fr`, `vega.home.v1=...`, `__Secure-neon-auth.session_challenge=...`) MUST NEVER coalesce.
  - Changing unrelated cookies (`vega.lang=fr` -> `vega.lang=en`) or reordering cookies while `__Secure-neon-auth.session_token` is unchanged produces the same 64-char hex SHA-256 key.
  - Keys are strictly 64-character hex SHA-256 digests of canonicalized Neon session-token cookies (`__Secure-neon-auth.session_token`, `neon-auth.session_token`, and any chunked `.0`/`.1` suffixes); raw cookie strings are never stored as keys.
  - Neither JWTs, raw cookies, nor cookie hashes are ever logged (`console.*`) or emitted in response headers/bodies/errors.
- **Expected outcome**: 100% per-session isolation with SHA-256 keys, zero coalescing without a session cookie, and zero secret leakage.

### FM-W2.5 Immediate Cross-Instance Revocation (Strict Zero-TTL / 0 ms Post-Settlement Retention)
- **Failure mode**: Retaining any JWT in process memory after its originating in-flight `auth.token()` call settles allows a replayed cookie on Instance A to bypass revocation executed on Instance B because `backend/account/src/session.mjs` validates JWTs offline via JWKS.
- **Edge cases**:
  - Two sequential `GET /api/account/preferences` requests with the exact same valid session cookie and long-lived JWT (`exp = now + 3600s`) MUST each call `getToken()` authoritatively (2 sequential requests -> 2 `getToken()` calls; `inflightSize === 0` immediately upon settlement).
  - After sign-out or account erasure on any other server instance, the very next request with that cookie on this instance calls Neon Auth live and receives `401 SESSION_REQUIRED` immediately with zero replay window.
  - Failed `getToken()` responses (`{ error: "missing" }`, `{ error: "unavailable" }`, or rejected promises) clean up `inflight` in `finally` and are never retained.
- **Expected outcome**: Zero post-settlement JWT retention (0 ms TTL); revocation is 100% effective immediately across all serverless instances.

### FM-W2.6 Mutation Bypass (Authoritative `getToken()` on Every Write)
- **Failure mode**: Coalescing a write (`POST`, `PUT`, `PATCH`, `DELETE`) onto a concurrent `GET` flight (or onto another concurrent write) could weaken per-mutation session authorization or share a token obtained before a mid-flight revocation.
- **Edge cases**:
  - All non-`GET`/`HEAD` requests (`POST /api/account/session`, `POST /api/account/onboarding`, `PUT /api/account/preferences`, `DELETE /api/account`) MUST pass `coalesce: false`, bypassing `inflight` completely and calling `getToken()` directly even while a same-session `GET` is actively in flight.
  - Concurrent mutations for the same session each execute their own authoritative `getToken()` call.
- **Expected outcome**: Every account mutation always executes an independent live Neon Auth token check.

### FM-W2.7 Concurrent Read Coalescing, Bounded In-Flight Cap & In-Flight Sign-Out/Erasure Detachment
- **Failure mode**:
  - Multiple concurrent `GET` requests from the same session (`GET /api/account/preferences` + `GET /api/account/export`) unnecessarily multiply Neon Auth RTTs; conversely, an unbounded `inflight` map under high concurrency could leak memory, or a read arriving right after `POST /api/auth/sign-out` / `DELETE /api/account` on the same instance could join a pre-revocation in-flight read promise.
- **Edge cases**:
  - Two concurrent `GET` requests with the same session cookie coalesce onto **1** in-flight `getToken()` call, both receive the result, and `inflightSize` immediately returns to `0` on settlement.
  - When `inflight.size >= maxInflight` (default `256`), new requests bypass coalescing cleanly and call `getToken()` directly without throwing or growing `inflight` past `maxInflight`.
  - `DELETE /api/account`, upstream `410`, and `app/api/auth/[...path]/route.js` on sign-out / logout / revoke-session(s) / delete-user / `Set-Cookie` touching `neon-auth.session_token` immediately call `evict(cookieHeader)`, detaching any active in-flight entry for that session so any subsequent read starts a fresh authoritative `getToken()` check (while leaving other users' active flights untouched).
- **Expected outcome**: Concurrent same-session reads coalesce cleanly under a bounded cap, detach immediately on same-instance sign-out/erasure, and retain zero tokens once settled.

---

## Pillar 3 — Warm `/` & Header Logo Default-Cookie ISR Routing (`proxy.js`)

Live profiling (`#79`) revealed that while cold `/` hits Vercel Edge ISR (`295ms` HTML end), warm `/` reloads (`554ms` HTML end, `965ms` ready) and Header Logo clicks (`/?season=2026%2F2027&focus=europe`, `725ms` `_rsc MISS`) fell back to `home-dynamic` (`private, no-cache, no-store`) because `OverviewPage.jsx` mirrors `vega.home.v1` on first hydration even for visitors with 100% default preferences and zero favourites, and `proxy.js` treated any non-empty `vega.home.v1` cookie as `hasCustomScope = true`.

### FM-W2.9 Default `vega.home.v1` Cookie & `focus=europe` Canonicalization
- **Failure mode**: Treating a default-state `vega.home.v1` cookie (`focus: "europe"`, empty `favoriteLeagueIds`, empty `personalTeams`/`personalPlayers`, empty `homeCountry`/`defaultSeason`, `onboardingComplete: false`, standard `YYYY/YYYY` season) as personalized forces every returning anonymous visitor onto dynamic SSR (`home-dynamic`), bypassing ISR completely.
- **Edge cases**:
  - Default `vega.home.v1` cookie with `season: "2026/2027"` on `/` (warm reload) rewrites to `/loc/<lang>/home/<country>~_~2026-2027` (ISR `force-static`, `revalidate = 60`), producing the exact same `bootstrap.state` as `home-dynamic`.
  - Default `vega.home.v1` cookie (or no cookie) on Header Logo `/?season=2026%2F2027&focus=europe` canonicalizes default `focus=europe` to `_`, rewriting to `/loc/<lang>/home/<country>~_~2026-2027` so warm `/` and Header Logo share the exact same ISR edge cache key.
  - Explicit URL `?season=2025/2026` overrides cookie `season: "2026/2027"` on ISR route `/loc/<lang>/home/<country>~_~2025-2026`.
  - Explicit `?focus=all` keeps `all` in the ISR segment (`/loc/<lang>/home/<country>~all~...`).
  - ANY real personalization in `vega.home.v1` — non-empty `favoriteLeagueIds`, `personalTeams`, `personalPlayers`, `homeCountry` (e.g. `"BRA"` or `"none"`), `defaultSeason`, `focus: "all"`, `onboardingComplete: true`, `clientOnly: true`, malformed/unparseable cookie, or annual season (`"2026"`) — MUST still route to `/loc/<lang>/home-dynamic` with zero regression.
  - Query params `?league=` or `?v=` MUST still route to `/loc/<lang>/home-dynamic`.
- **Expected outcome**: Returning unpersonalized visitors hit Vercel Edge ISR on both warm `/` reloads and Header Logo navigations (100% document ISR coverage) while all personalized visitors keep `home-dynamic` bootstrap untouched.
