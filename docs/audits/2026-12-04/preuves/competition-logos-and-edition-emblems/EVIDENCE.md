# Evidence Artifact — Competition Logos, Per-Edition Tournament Emblems & Mandatory Guard (GH #380 / VI-200)

Date: 2026-12-04
Branch: `feat/competition-logos-and-edition-emblems`
Base commit: `7ca9a979`
Linked issues: GH `#380`, Linear `VI-200`

## Setup & Inputs

- Disposable PostgreSQL 18.3 database on `127.0.0.1:55483/vega_v2_artwork_test`
- Node.js v26.4.0, Python 3.14 (`backend/requirements.txt`)
- Verified production artwork pack (`manifest_sha256 = 0458b4379a2fdd91bb3ddae79cc91d85e7fb7188c3d55d7ce008e29f332b1a9b`):
  - `177` total records (`114` competitions + `63` major tournament editions), `145` unique visually audited raster assets (verified on dual dark/light contact sheets), validated offline by `vega.artwork.load()`.

## Exact Rerun Commands

```bash
# 1. Node catalog, logo guard, resolved-media, and image-source tests
node --test \
  tests/competition-logos-guard.test.mjs \
  tests/cup-catalog-logo.test.mjs \
  tests/cup-catalog-alias.test.mjs \
  tests/optimized-media.test.mjs \
  tests/image-source.test.mjs

# 2. Python artwork, competition logo contract, curated cup-logos key validation, and CI zone tests
PYTHONPATH=backend:backend/tests \
VEGA_V2_ARTWORK_TEST_DSN="postgresql://postgres:postgres@127.0.0.1:55483/vega_v2_artwork_test" \
python3 -m unittest -v \
  backend/tests/test_competition_logo_contract.py \
  backend/tests/test_artwork.py \
  test_source_snapshots.CupLogoKeysTest \
  test_ci_zones

# 3. Production RDS audit (after deploy)
python3 -m vega.artwork --audit
```

## Expected Outcomes

1. **Tests-first RED**: Prior to implementation, `tests/competition-logos-guard.test.mjs` failed `4/4` (missing 10 `cup-logos.json` entries, no `cupsIndex` logo merge, no `media.vega.invalid` `directMediaCopy`, no `AGENTS.md` rule) and `backend/tests/test_competition_logo_contract.py` failed `3/3` (missing `Icelandic_Premier`/`Irish_Premier`/`UAE_Pro_League` catalog mappings and missing `artwork.audit_missing_logos`).
2. **Post-implementation GREEN**:
   - All `14/14` Node tests pass.
   - All `52/52` Python tests pass (including `CupLogoKeysTest`, `test_artwork`, `test_competition_logo_contract`, and all `31` `test_ci_zones` tests).
3. **Production S3 + RDS application (`vega.artwork`)**:
   - Dry-run ECS task `7ea4325c844441c196fd9fdbdbebb3e8`: `{"linked": 177}`, `0` conflicts/drifts.
   - Apply ECS task `47890f0490be4676af018b3440b1c90b`: `{"linked": 177}`, `COMPLETE: True`, `NON_LINKED: 0`.
   - Staging tarball deleted from `s3://vega-v2-media-361769570630-us-east-2/data/sources/v2/images/_staging_artwork_pack_20261204.tar.gz`.
4. **Live CloudFront verification (`https://dngp6kh9jx2bl.cloudfront.net`)**:
   - `/api/dashboard/manifest`: `145/145` with logo (`0` missing).
   - `/api/cups/index`: `57/57` with logo (`0` missing).
   - `/api/cup-index?kind=supplemental`: `32/32` with logo (`0` missing).
   - Distinct verified `editionArtwork: { imageUrl, role: "edition_emblem" }` served for World Cup (`1930`–`2026`), Euro (`1960`–`2028`), CAN/AFCON (`2021`/`2023`/`2025`), Copa América (`2024`), FIFA Club World Cup (`2021`/`2022`/`2023`/`2025`), Asian Cup (`2023`), and Gold Cup (`2023`/`2025`).
   - Direct CloudFront raster delivery verified `HTTP 200`, `Content-Type: image/png` on `/data/sources/v2/images/b31adccd346ceaceef8bd273824ef29bbc67f7e90dff032dc70a4c6821b8aab5.png`.

## Actual Results

- Local Node suite: **14/14 PASS** (`93ms`).
- Local Python suite: **52/52 PASS** (`11.8s`).
- Production `vega.artwork` dry-run: **177/177 `linked`** (`exitCode: 0`).
- Production `vega.artwork --apply`: **177/177 `linked`** (`exitCode: 0`).
- Live CloudFront checks: **0 missing logos** across manifest (`145/145`), cups index (`57/57`), and supplemental index (`32/32`); distinct per-edition emblems confirmed live.
