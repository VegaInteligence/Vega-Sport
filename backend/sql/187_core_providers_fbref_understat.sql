-- vega:online
-- 29 Nov 2026 (GitHub #278, VI-177): add fbref and understat values to core.provider for frozen historical PannaData
-- sources. Alone in its file so PostgreSQL commits the new enum values before 188 references them.
ALTER TYPE core.provider ADD VALUE IF NOT EXISTS 'fbref';
ALTER TYPE core.provider ADD VALUE IF NOT EXISTS 'understat';
