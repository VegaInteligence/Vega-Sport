# Issue #113 (`VI-63`) — Theme, Favicon & `theme-color` Recovery on React Document Recreation — Verification Evidence (30 Nov 2026)

- **Issue**: [GitHub #113](https://github.com/VegaInteligence/Vega-Sport/issues/113) / [Linear VI-63](https://linear.app/vegainteligence/issue/VI-63)
- **Branch**: `fix/theme-document-recreation` (branched from `origin/main` `da819a39`)
- **Root cause**: When React 19 re-creates the full browser document (`clearContainerSparingly(document)`, via Next.js CSR error recovery `<html id="__next_error__">` or root hydration bailout error #418), React resets `<html data-theme="dark">` and strips non-stylesheet `<link id="vega-icon">` and `<meta id="vega-theme-color">` from `<head>` without re-running `<script id="vega-theme">`.
- **Fix**:
  - `dashboard/frontend/src/services/local-preferences.js`: stores in-memory choice on `window.__vegaThemeChoice` inside `applyTheme()` (survives `clearContainerSparingly` even when `localStorage` is refused) and exports idempotent `restoreTheme()`.
  - `dashboard/frontend/src/components/ThemeRecovery.jsx`: client component invoking `restoreTheme()` in an isomorphic `useLayoutEffect` on root mount.
  - `dashboard/frontend/app/layout.jsx`: mounts `<ThemeRecovery />` directly inside `<body>` (outside `<Suspense>`, active on every route including 404/error recovery) and honors `window.__vegaThemeChoice` inside the `matchMedia` change listener when storage is refused.

---

## 1. Red-Before-Code Verification

1. **Unit tests (`tests/theme-recovery.test.mjs`)**:
   ```bash
   node --test tests/theme-recovery.test.mjs
   ```
   - **Result**: **FAIL** (`SyntaxError: ... does not provide an export named 'restoreTheme'`).

2. **Playwright E2E (`tests/e2e/brand.e2e.mjs` `B13a`–`B13d`) against local `next build && next start` (`http://127.0.0.1:3432`)**:
   - **Setup**: `NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net`, `ORION_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net`, `NEON_AUTH_BASE_URL=http://127.0.0.1:9`, `NEON_AUTH_COOKIE_SECRET=0123456789abcdef0123456789abcdef`.
   - **Result** (`49/59 passed`, all 4 `B13` checks **FAILED** with `recreated: true`):
     - `B13a` (signed out, OS light, `fault: "next-error"`): `recreated: true`, `icons: "none"`, `colours: "none on the dark page (background #0E0F12)"`
     - `B13b` (signed out, OS dark, `fault: "cut-route"`): `recreated: true`, `icons: "none"`, `colours: "none on the dark page (background #0E0F12)"`
     - `B13c` (storage refused, OS light, `fault: "next-error"`): `recreated: true`, `icons: "none"`, `colours: "none on the dark page (background #0E0F12)"`
     - `B13d` (signed in stored light on OS dark, `fault: "cut-route"`): `recreated: true`, `icons` & `colours` reverted to dark.

---

## 2. Green Verification & Exact Rerun Commands

| Check | Exact Command | Result |
|---|---|---|
| Theme recovery unit tests (`GH113-T1`..`T5`) | `node --test tests/theme-recovery.test.mjs` | **5/5 PASS** (`74 ms`) |
| Full site unit test suite | `node --test tests/*.test.mjs` | **1,174/1,174 PASS** (`9.73 s`, 0 fail) |
| Production Next.js build | `cd dashboard && NEXT_PUBLIC_API_ORIGIN=https://dngp6kh9jx2bl.cloudfront.net bun run build` | **PASS** (compiled in `1.55 s`, 22/22 static pages) |
| Playwright E2E `brand.e2e.mjs` (`next start` on `127.0.0.1:3432`) | `node tests/e2e/brand.e2e.mjs http://127.0.0.1:3432 /tmp/vega-113-green-start` | **`B13a`–`B13d` 4/4 PASS** (`recreated: true`), `X1` **PASS** (`none` console errors), `B5a`–`B5m`/`B5o`/`B5p` & `B12a`–`B12g`/`B12i`/`B12j` **PASS** (`53/59` total) |

### Detailed `B13a`–`B13d` Green Output (`next start`)
- `B13a`: `{"fault":"next-error","faulted":1,"recreated":true,"icons":"/branding/vega/icon-light.svg?v=5","colours":"#F6F8FB on the light page (background #F6F8FB)"}` — **OK**
- `B13b`: `{"fault":"cut-route","faulted":1,"recreated":true,"icons":"/branding/vega/icon-dark.svg?v=5","colours":"#0E0F12 on the dark page (background #0E0F12)"}` — **OK**
- `B13c`: `{"fault":"next-error","faulted":1,"recreated":true,"icons":"/branding/vega/icon-light.svg?v=5","colours":"#F6F8FB on the light page (background #F6F8FB)"}` — **OK**
- `B13d`: `{"fault":"cut-route","faulted":1,"recreated":true,"icons":"/branding/vega/icon-light.svg?v=5","colours":"#F6F8FB on the light page (background #F6F8FB)"}` — **OK**

---

## 3. Accurate Notes & Known Unrelated Limitations

- **Pre-existing unrelated `brand.e2e.mjs` failures on `main` (unchanged before and after `#113`)**: `B11` (8 px horizontal overflow at 700 px viewport), `B5n`/`B12h` (`same document: false` on `Matchs -> home` full reload; icons and colours themselves matched), and `B9`/`B9b` (SSR `/joueurs/` loader timeout). None were introduced or altered by this change.
- **`next dev` (Turbopack, Next.js 16.4.6)**: Three injected HTML faults (`#vega-route` removal + `<body>` mismatch, `<noscript>` mutation, and `<html id="__next_error__">`) were tested against `next dev`; Next.js 16 Turbopack dev mode did not invoke `clearContainerSparingly(document)` (`recreated: false`), whereas `next build` + `next start` (matching Vercel production) deterministically triggers `clearContainerSparingly(document)` on both `next-error` and `cut-route` faults.
