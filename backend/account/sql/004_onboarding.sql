-- 29 Nov 2026 (VI-178, GitHub #294): account-level onboarding state, independent of preferences.onboarded.
-- Failure modes: backend/account/FAILURE_MODES.md, S20 (section 3), D15, D16 (section 7), H18 (section 8).
--
-- Every newly created account (email+password, Google OAuth, or any future provider, whatever its plan)
-- starts with is_onboarded = false so the site presents onboarding once. Existing accounts already in
-- account.accounts before this migration are backfilled to true.
SET LOCAL lock_timeout = '3s';

ALTER TABLE account.accounts
  ADD COLUMN is_onboarded boolean NOT NULL DEFAULT false,
  ADD COLUMN onboarded_at timestamptz NULL;

UPDATE account.accounts
  SET is_onboarded = true,
      onboarded_at = now()
  WHERE NOT is_onboarded;

ALTER TABLE account.accounts
  ADD CONSTRAINT accounts_onboarding_consistent CHECK (
    (is_onboarded AND onboarded_at IS NOT NULL)
    OR (NOT is_onboarded AND onboarded_at IS NULL)
  );
