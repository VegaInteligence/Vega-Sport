# Frontend & Server-Proxy Wave 2 Performance Failure Modes

Written **before** tests and implementation per `AGENTS.md`. Covers the three zero-visual-change speed optimizations in `dashboard/frontend/**`:

1. Direct CloudFront `/data/*` CORS crest colour extraction in `useCrestColours.js` (eliminating Vercel `cle1` `/api/crest/[...path]` proxy hops).
2. Bounded in-memory per-session Neon JWT cache in `session-jwt-cache.js` / `account-proxy.js` / `neon-auth.js` / `app/api/auth/[...path]/route.js` (eliminating repeated external `auth.token()` RTTs to Neon Auth on `/api/account/*`).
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

## Pillar 2 — Bounded Per-Session Neon JWT Cache (`session-jwt-cache.js`, `account-proxy.js`, `neon-auth.js`, `app/api/auth/[...path]/route.js`)

Currently every `/api/account/*` request calls `auth.token()` to Neon Auth before calling AWS `account-front`, paying an extra external RTT on every signed-in read/write (and two parallel RTTs on every page load when `POST /api/account/session` and `GET /api/account/preferences` fire concurrently).

### FM-W2.4 Strict Session Isolation & Key Hygiene (No Cross-User Contamination)
- **Failure mode**: Storing raw session cookies in memory, keying by a shared/global key, or caching when the session cookie is absent could leak one user's JWT to another user or expose raw cookie material in memory dumps/logs.
- **Edge cases**:
  - Two distinct users with different `__Secure-neon-auth.session_token` cookie values MUST NEVER share a cached JWT or an in-flight `getToken()` promise.
  - Requests with no `Cookie` header, an empty `Cookie` header, an empty `__Secure-neon-auth.session_token=`, or only non-session cookies (`vega.lang=fr`, `vega.home.v1=...`, `__Secure-neon-auth.session_challenge=...`) MUST NEVER read from or write to the cache.
  - Changing unrelated cookies (`vega.lang=fr` -> `vega.lang=en`) or reordering cookies while `__Secure-neon-auth.session_token` is unchanged preserves the same SHA-256 key.
  - Cache keys are strictly 64-character hex SHA-256 digests of canonicalized Neon session-token cookies (`__Secure-neon-auth.session_token`, `neon-auth.session_token`, and any chunked `.0`/`.1` suffixes); raw cookie strings are never stored as keys.
  - Neither JWTs, raw cookies, nor cookie hashes are ever logged (`console.*`) or emitted in response headers/bodies/errors.
- **Expected outcome**: 100% per-session isolation with SHA-256 keys, zero caching without a session cookie, and zero secret leakage.

### FM-W2.5 Strict JWT `exp` Decoding & Bounded TTL (`min(jwt.exp - 30s, 300s)`)
- **Failure mode**: Caching a malformed token, a token without a numeric `exp`, an already-expired token, or caching beyond `min(jwt.exp - 30s, 300s)` causes stale/invalid tokens to be sent to AWS `account-front` or breaks existing tests that use minimal mock JWTs.
- **Edge cases**:
  - Malformed tokens (not 3 base64url segments, invalid JSON payload, array/primitive payload, missing `exp`, string `exp`, `NaN`/`Infinity`/`<= 0` `exp`) MUST NOT be cached (still forwarded upstream if returned by `getToken()`, preserving backward compatibility).
  - Expired tokens (`exp * 1000 <= now`) or tokens expiring within the 30 s safety skew (`exp * 1000 - 30_000 <= now`) MUST NOT be cached; if an existing entry exists for that cookie hash, it is evicted.
  - A token with `exp = now + 90s` expires from cache at `now + 60s` (`exp - 30s`); once `now >= expiresAt`, `get()` evicts and returns `null`.
  - A long-lived token with `exp = now + 3600s` has its cache TTL capped at `now + 300s` (5 minutes max).
  - `getToken()` errors (`{ error: "missing" }`, `{ error: "unavailable" }`, or rejected promises) are NEVER cached.
- **Expected outcome**: Only structurally valid JWTs with `exp > now + 30s` are cached, strictly expiring at `min(exp - 30s, now + 300s)`.

### FM-W2.6 Bounded Memory Cap (LRU Eviction)
- **Failure mode**: An unbounded in-memory `Map` in a warm Vercel serverless instance leaks memory as distinct sessions rotate over hours.
- **Edge cases**:
  - Cache enforces a strict `maxEntries` ceiling (default `256`, configurable in tests).
  - Accessing an existing hot entry via `get()` promotes its LRU recency so the least-recently-used session is evicted when `size` would exceed `maxEntries`.
- **Expected outcome**: `cache.size <= maxEntries` at all times; active sessions remain cached while least-recently-used entries are evicted deterministically.

### FM-W2.7 Upstream `401` Eviction + Single Fresh Retry & Non-Caching of Rejected Tokens
- **Failure mode**: A cached JWT revoked mid-TTL (session signed out on another device, key rotation, clock drift) causes AWS `account-front` to return `401`. Without eviction + fresh retry, the user suffers a spurious session loss; with an unbounded retry loop, a genuinely expired session would hammer Neon Auth and AWS.
- **Edge cases**:
  - Cache HIT -> AWS `account-front` returns `401` -> cache entry is immediately evicted -> `getToken()` is called ONCE to fetch a fresh JWT -> upstream request (including `PUT` JSON body and `If-Match` header) is retried ONCE with the fresh JWT.
  - If the retry succeeds (`200`), the fresh JWT is cached (subject to TTL rules) and the `200` response is returned transparently.
  - If the fresh `getToken()` returns `{ error: "missing" }` -> returns `401 SESSION_REQUIRED` without calling upstream a second time; if `{ error: "unavailable" }` or throws -> returns `503 AUTH_UNAVAILABLE`.
  - If the retry STILL returns `401` from AWS `account-front` -> the fresh token is NOT cached (evicted), no third attempt is made, and the `401` JSON response is returned cleanly.
  - Cache MISS -> AWS `account-front` returns `401` -> immediately evicts any entry for that cookie and does NOT retry (the token was already freshly fetched).
- **Expected outcome**: Stale cached JWTs recover transparently in at most 1 fresh Neon Auth retry; revoked sessions never loop and are never re-cached.

### FM-W2.8 Immediate Eviction on Sign-Out, Account Erasure & In-Flight Race Safety
- **Failure mode**:
  - After `DELETE /api/account` (account erasure) or `POST /api/auth/sign-out` (or revoke/delete-user auth routes, or any `/api/auth/*` response whose `Set-Cookie` modifies/expires `neon-auth.session_token`), a lingering cached JWT on the same warm Lambda could authorize a subsequent replay with the old cookie.
  - Concurrent cold requests from the same session (`POST /api/account/session` + `GET /api/account/preferences`) either double-call `auth.token()` or, if an eviction runs while an in-flight `auth.token()` is pending, the settling promise could resurrect a signed-out JWT into the cache.
- **Edge cases**:
  - `DELETE /api/account` always evicts the session's cached JWT (whether upstream returns `200`, `410 ACCOUNT_ERASED`, `502 IDENTITY_DELETE_FAILED`, or `409`).
  - Any route receiving upstream `410` evicts the session's cached JWT.
  - `app/api/auth/[...path]/route.js` evicts the request's session cookie both before and after `auth.handler()` for sign-out / logout / revoke-session(s) / delete-user paths, AND whenever `response.headers` emits a `Set-Cookie` referencing `neon-auth.session_token`.
  - Two concurrent `/api/account/*` requests with the exact same session cookie share a single in-flight `getToken()` call; if `evict()` runs before that call settles, the stale in-flight result is flagged evicted and NEVER written into the cache.
  - If `evict()` or `clear()` runs while a 401-retry's fresh `getToken()` OR its retry `forwardUpstream()` is in flight (e.g., concurrent `POST /api/auth/sign-out` or `DELETE /api/account`), the 401 retry MUST NOT resurrect the signed-out/erased JWT back into the cache even if AWS `account-front` verifies the JWT statelessly and returns `200`; meanwhile an unrelated user's eviction MUST NOT block committing this session's refreshed JWT.
- **Expected outcome**: Sign-out and erasure leave zero cached JWT behind (even across concurrent races), while same-session parallel cold requests pay only 1 Neon Auth RTT.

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
