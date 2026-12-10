-- 10 Dec 2026 (FAILURE_MODES.md § 92.1; the user: « tu peux continuer à travailler dessus si jamais tu vois des
-- incohérences dans les nouveaux modèles »): what a match's forecast was published with. Since forecast-v3 a club
-- match's expected goals are the Elo's times what the Attack/Defense fit adds, and its grid is drawn with that fit's
-- rho; agg.forecast_models still holds the Elo's coefficients and the Elo fit's rho, and every reader after
-- forecast.refresh rebuilt a forecast from them (the minute-by-minute read, the confirmed line-ups, the grid, the
-- kept forecast). One row per forecast written: the rho of its grid and what its expected goals are of the Elo's at
-- the two strengths alone (1 and 1 for a forecast from the Elo alone), with the model of that forecast: terms are read
-- only beside the forecast of their own model, so a forecast written again without them is read as one without terms.
-- A table of its own: a column added to agg.match_forecasts is no online migration. No foreign key (the same rule):
-- forecast.refresh writes the rows with the forecasts and removes those of the forecasts gone; a row left between two
-- passes is read by nobody, every reader coming from a forecast. Additive: one table, its guard, one view, their grants.
-- vega:online
SET LOCAL lock_timeout = '3s';

CREATE TABLE agg.match_forecast_terms (
  match_id integer PRIMARY KEY,
  season_id smallint NOT NULL,
  model_id integer NOT NULL,
  rho real NOT NULL,
  home_scale real NOT NULL CHECK (home_scale > 0),
  away_scale real NOT NULL CHECK (away_scale > 0)
);
GRANT SELECT, INSERT, UPDATE, DELETE ON agg.match_forecast_terms TO vega_calc;
-- It names a match without a foreign key, as agg.player_grade_exclusions (155): 141's guard refuses a match a reviewed
-- plan removed (and ops.archive_lock_references locks it during such a removal). A row is written only for a forecast
-- that exists, whose own foreign key holds its match: the guard never meets a removed match in the pass.
CREATE TRIGGER archive_removed_match_id BEFORE INSERT OR UPDATE OF match_id ON agg.match_forecast_terms FOR EACH ROW
  WHEN (NEW.match_id IS NOT NULL) EXECUTE FUNCTION ops.reject_removed_archive_reference('match', 'match_id');

-- The rho of a match's grid, for the reads that draw one (/api/forecasts/match, /api/forecasts/live): of the terms
-- written with the match's forecast as it stands, none otherwise.
CREATE VIEW api.match_forecast_terms AS
SELECT t.match_id AS match_key, t.season_id, t.rho::numeric::float8 AS rho
FROM agg.match_forecast_terms t
JOIN agg.match_forecasts f ON f.match_id = t.match_id AND f.model_id = t.model_id;
GRANT SELECT ON api.match_forecast_terms TO vega_read;
