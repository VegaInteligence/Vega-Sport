"""Pure unit and contract tests for migration 221 & vega.preview_insights (no DB required)."""

from pathlib import Path
import re
import unittest

from vega import open_matchday_restore
from vega.preview_insights import (
    SLOTS,
    channel_of_y,
    final_third_channels_from_heatmap,
    slot_of_position,
)

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "sql" / "221_match_preview_insights.sql"


class PreviewInsightsUnitTest(unittest.TestCase):
    def test_slot_of_position_defenders_and_wingbacks(self):
        self.assertEqual(slot_of_position(32, "4-3-3"), "LB")
        self.assertEqual(slot_of_position(34, "4-3-3"), "CB")
        self.assertEqual(slot_of_position(35, "4-3-3"), "CB")
        self.assertEqual(slot_of_position(36, "4-3-3"), "CB")
        self.assertEqual(slot_of_position(38, "4-3-3"), "RB")
        self.assertEqual(slot_of_position(51, "3-4-3"), "LB")
        self.assertEqual(slot_of_position(59, "3-4-3"), "RB")
        self.assertEqual(slot_of_position(72, "3-4-3"), "LB")
        self.assertEqual(slot_of_position(78, "3-4-3"), "RB")
        self.assertEqual(slot_of_position(42, "4-2-3-1"), "LB")
        self.assertEqual(slot_of_position(48, "4-2-3-1"), "RB")

    def test_slot_of_position_midfielders_and_forwards(self):
        self.assertEqual(slot_of_position(64, "4-2-3-1"), "CDM")
        self.assertEqual(slot_of_position(65, "4-3-3"), "CDM")
        self.assertEqual(slot_of_position(66, "4-2-3-1"), "CDM")
        self.assertEqual(slot_of_position(74, "4-3-3"), "CM")
        self.assertEqual(slot_of_position(75, "4-3-3"), "CM")
        self.assertEqual(slot_of_position(76, "4-3-3"), "CM")
        self.assertEqual(slot_of_position(85, "4-2-3-1"), "CAM")
        self.assertEqual(slot_of_position(84, "3-4-2-1"), "CAM")
        self.assertEqual(slot_of_position(82, "4-2-3-1"), "LW")
        self.assertEqual(slot_of_position(88, "4-2-3-1"), "RW")
        self.assertEqual(slot_of_position(72, "4-4-2"), "LW")
        self.assertEqual(slot_of_position(78, "4-4-2"), "RW")
        self.assertEqual(slot_of_position(105, "4-3-3"), "CF")
        self.assertEqual(slot_of_position(102, "4-3-3"), "LW")
        self.assertEqual(slot_of_position(108, "4-3-3"), "RW")
        self.assertEqual(slot_of_position(103, "4-3-3"), "LW")
        self.assertEqual(slot_of_position(107, "4-3-3"), "RW")
        self.assertEqual(slot_of_position(103, "4-2-4"), "CF")
        self.assertEqual(slot_of_position(107, "4-2-4"), "CF")
        self.assertEqual(slot_of_position(95, "4-2-3-1", top_pos=105), "CAM")
        self.assertEqual(slot_of_position(95, "4-4-1-1", top_pos=95), "CF")

    def test_slot_of_position_excludes_gk_and_generic_subs(self):
        for pos in (None, 0, 1, 2, 3, 11):
            self.assertIsNone(slot_of_position(pos, "4-3-3"))

    def test_every_returned_slot_is_canonical(self):
        for formation in (None, "4-3-3", "3-4-3", "4-2-3-1", "4-4-2", "4-2-4"):
            for pos in range(0, 120):
                slot = slot_of_position(pos, formation)
                if slot is not None:
                    self.assertIn(slot, SLOTS)

    def test_channel_of_y_matches_vega_orientation(self):
        # y=0 is right touchline, y=max is left touchline (210_audit_secondary_refinements.sql)
        self.assertEqual(channel_of_y(0.0, 100.0), "right")
        self.assertEqual(channel_of_y(33.0, 100.0), "right")
        self.assertEqual(channel_of_y(50.0, 100.0), "centre")
        self.assertEqual(channel_of_y(67.0, 100.0), "left")
        self.assertEqual(channel_of_y(100.0, 100.0), "left")
        self.assertEqual(channel_of_y(10.0, 68.0), "right")
        self.assertEqual(channel_of_y(34.0, 68.0), "centre")
        self.assertEqual(channel_of_y(60.0, 68.0), "left")
        self.assertIsNone(channel_of_y(None, 100.0))

    def test_final_third_channels_from_heatmap(self):
        cells = [0] * 192
        # Row 0..3 = right, col 11..15 = full final third, col 10 = 1/3 weight
        cells[0 * 16 + 11] = 10  # right: +10
        cells[2 * 16 + 10] = 6   # right: +2
        # Row 4..7 = centre
        cells[5 * 16 + 12] = 7   # centre: +7
        # Row 8..11 = left
        cells[9 * 16 + 14] = 15  # left: +15
        # Own half cell ignored
        cells[9 * 16 + 3] = 99
        left, centre, right = final_third_channels_from_heatmap(cells)
        self.assertAlmostEqual(left, 15.0)
        self.assertAlmostEqual(centre, 7.0)
        self.assertAlmostEqual(right, 12.0)
        self.assertEqual(final_third_channels_from_heatmap([]), (0.0, 0.0, 0.0))

    def test_migration_221_contract(self):
        sql = MIGRATION.read_text(encoding="utf-8")
        # Must be strictly online with lock timeout
        self.assertRegex(sql, r"(?m)^-- vega:online[ \t]*$")
        self.assertIn("SET LOCAL lock_timeout = '3s';", sql)
        # No foreign keys locking core.* tables
        self.assertNotRegex(sql, r"\bREFERENCES\s+core\.")
        # No new api.* views (preserves ApiViewTest view count)
        self.assertNotRegex(sql, r"CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+api\.")
        # SECURITY DEFINER function must avoid wall-clock calls so ops.track_data_changes validates versions
        fn_body = sql.split("CREATE OR REPLACE FUNCTION api.match_preview_bundle", 1)[1]
        self.assertNotRegex(fn_body, r"(?i)\b(now\s*\(|current_timestamp|current_date|clock_timestamp)\b")
        # Registered in open_matchday_restore.REVIEWED_SCHEMAS
        self.assertIn("221_match_preview_insights.sql", open_matchday_restore.REVIEWED_SCHEMAS)
        # Valid core.match_status enum values only (no 'in_progress')
        self.assertNotIn("'in_progress'", sql)
        self.assertIn("m2.status IN ('not_started', 'in_play')", sql)
        # vs_opp sums must match xgi_minutes joint xG+xA coverage filter
        self.assertIn("sum(s.xg) FILTER (WHERE s.xg IS NOT NULL AND s.xa IS NOT NULL)", sql)
        self.assertIn("sum(s.xa) FILTER (WHERE s.xg IS NOT NULL AND s.xa IS NOT NULL)", sql)
        # Defensive concession denominators count only matches with decoded opposing tactical slots
        self.assertIn("WHERE p.slot IS NOT NULL", sql)
        from vega.preview_insights import ATTACKING_ZONES_SQL, CONCEDED_BY_POSITION_SQL
        self.assertIn("WHERE p.slot IS NOT NULL", CONCEDED_BY_POSITION_SQL)
        # Unprotected competition_season_id tables must carry archive removal guard triggers (§24)
        self.assertIn("archive_removed_competition_season_id", sql)
        self.assertIn("ON agg.team_attacking_zones", sql)
        self.assertIn("ON agg.team_conceded_by_position", sql)
        # Club-departure detection must exclude national teams so international matches stay intact
        self.assertIn("JOIN core.teams ct ON ct.id = sc.team_id AND ct.is_national IS NOT TRUE", sql)
        self.assertIn("JOIN core.teams ct ON ct.id = ts.team_id AND ct.is_national IS NOT TRUE", sql)
        # Psycopg SQL templates must never contain unescaped literal '%' modulo operators
        for name, stmt in (("ATTACKING_ZONES_SQL", ATTACKING_ZONES_SQL), ("CONCEDED_BY_POSITION_SQL", CONCEDED_BY_POSITION_SQL)):
            # Strip valid %% escapes and %(name)s / %s placeholders; zero bare '%' may remain
            stripped = re.sub(r"%%|%\([a-zA-Z_][a-zA-Z0-9_]*\)s|%s", "", stmt)
            self.assertNotIn("%", stripped, f"Unescaped '%' found in {name}")
            # Must guard no-op writes and prune stale rows atomically for both full & incremental refreshes
            self.assertIn("IS DISTINCT FROM", stmt, f"{name} must guard unchanged rows with IS DISTINCT FROM")
            self.assertIn("DELETE FROM agg.", stmt, f"{name} must prune stale aggregate rows atomically")
            self.assertIn("%(all)s OR", stmt, f"{name} stale prune must handle both full and incremental team refreshes")
            # Lot 3 A2: single-pass match selection via picked_matches + LATERAL expansion (no 3x core.matches scoped_teams scan)
            self.assertIn("picked_matches AS MATERIALIZED", stmt, f"{name} must select finished matches once in picked_matches")
            self.assertNotIn("scoped_teams AS MATERIALIZED", stmt, f"{name} must not use legacy 3x core.matches scoped_teams pattern")
            self.assertIn("m.home_team_id IS DISTINCT FROM m.away_team_id", stmt, f"{name} must preserve degenerate home=away deduplication")
        self.assertIn("need_action_teams AS MATERIALIZED", ATTACKING_ZONES_SQL)
        self.assertIn("act_raw AS MATERIALIZED", ATTACKING_ZONES_SQL)
        self.assertIn("slot_map AS MATERIALIZED", CONCEDED_BY_POSITION_SQL)
        self.assertIn("WHERE match_source = 'opta'", CONCEDED_BY_POSITION_SQL)
        self.assertIn("ORDER BY p.match_id, p.player_id", CONCEDED_BY_POSITION_SQL)

    def test_migration_223_perf_contract(self):
        perf = (ROOT / "sql" / "223_match_preview_bundle_perf.sql").read_text(encoding="utf-8")
        # Strictly online function-only rewrite with lock timeout
        self.assertRegex(perf, r"(?m)^-- vega:online[ \t]*$")
        self.assertIn("SET LOCAL lock_timeout = '3s';", perf)
        self.assertNotRegex(perf, r"\bCREATE\s+(?:TABLE|INDEX|VIEW)\b")
        # Registered in open_matchday_restore.REVIEWED_SCHEMAS
        self.assertIn("223_match_preview_bundle_perf.sql", open_matchday_restore.REVIEWED_SCHEMAS)
        # PL/pgSQL with direct v_season_id partition pruning and zero wall-clock calls
        self.assertIn("LANGUAGE plpgsql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog", perf)
        fn_body = perf.split("CREATE OR REPLACE FUNCTION api.match_preview_bundle", 1)[1]
        self.assertNotRegex(fn_body, r"(?i)\b(now\s*\(|current_timestamp|current_date|clock_timestamp)\b")
        # Never scan core.match_actions live on the Read API
        self.assertNotIn("core.match_actions", fn_body)
        # Preserves all Codex round-1/2/3 invariants
        self.assertNotIn("'in_progress'", fn_body)
        self.assertIn("n.status IN ('not_started', 'in_play')", fn_body)
        self.assertIn("WHERE p.slot IS NOT NULL", fn_body)
        self.assertIn("sum(s.xg) FILTER (WHERE s.xg IS NOT NULL AND s.xa IS NOT NULL)", fn_body)
        self.assertIn("sum(s.xa) FILTER (WHERE s.xg IS NOT NULL AND s.xa IS NOT NULL)", fn_body)
        self.assertIn("NOT v_home_is_nat", fn_body)
        self.assertIn("NOT v_away_is_nat", fn_body)
        self.assertIn("s.season_id = ANY(v_vs_seasons)", fn_body)

    def test_migration_224_league_detection_contract(self):
        sql = (ROOT / "sql" / "224_match_preview_league_detection.sql").read_text(encoding="utf-8")
        self.assertRegex(sql, r"(?m)^-- vega:online[ \t]*$")
        self.assertIn("SET LOCAL lock_timeout = '3s';", sql)
        self.assertNotRegex(sql, r"\bCREATE\s+(?:TABLE|INDEX|VIEW)\b")
        self.assertIn("224_match_preview_league_detection.sql", open_matchday_restore.REVIEWED_SCHEMAS)
        fn_body = sql.split("CREATE OR REPLACE FUNCTION api.match_preview_bundle", 1)[1]
        self.assertNotRegex(fn_body, r"(?i)\b(now\s*\(|current_timestamp|current_date|clock_timestamp)\b")
        self.assertIn("v_is_flat_table", fn_body)
        self.assertIn("v_is_edition_league", fn_body)
        self.assertIn("v_comp_kind IS NULL", fn_body)
        self.assertIn("v_cup_key IS NULL", fn_body)
        self.assertIn("o.stage IN ('playoffs', 'apertura', 'clausura')", fn_body)
        self.assertNotIn("core.match_actions", fn_body)

    def test_sql_clamps_negative_stats_and_heatmap_cells(self):
        from vega.preview_insights import ATTACKING_ZONES_SQL, CONCEDED_BY_POSITION_SQL

        # Prevents DATABASE_23514 on team_conceded_by_position_*_check when upstream player_match_stats has negative values
        self.assertIn("greatest(coalesce(ps.goals, 0), 0)::integer AS goals", CONCEDED_BY_POSITION_SQL)
        self.assertIn("greatest(coalesce(ps.assists, 0), 0)::integer AS assists", CONCEDED_BY_POSITION_SQL)
        self.assertIn("greatest(coalesce(ps.xg, 0), 0)::double precision AS xg", CONCEDED_BY_POSITION_SQL)
        self.assertIn("greatest(coalesce(ps.xa, 0), 0)::double precision AS xa", CONCEDED_BY_POSITION_SQL)
        # xT can legitimately be negative and has no >= 0 check constraint
        self.assertIn("pa.xt_total::double precision AS xt_total", CONCEDED_BY_POSITION_SQL)
        # Heatmap cells clamped to >= 0 before summing into attacking zones
        self.assertIn("greatest(u.v::double precision, 0)", ATTACKING_ZONES_SQL)


if __name__ == "__main__":
    unittest.main()
