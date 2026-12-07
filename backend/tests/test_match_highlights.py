"""Unit and contract tests for official YouTube match highlights (219_match_highlights.sql, vega/highlights.py)."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vega import highlights, highlights_catalog, open_matchday_restore  # noqa: E402
from vega.highlights import (  # noqa: E402
    MatchCandidate,
    VideoCandidate,
    extract_scores,
    fetch_channel_videos_api,
    fetch_channel_videos_china,
    fetch_channel_videos_vk,
    is_rejected_video,
    match_videos_to_fixtures,
    parse_iso8601_duration,
    parse_rss_feed,
    resolve_channel_id,
    score_match,
    team_aliases,
)
from vega.sources import SourceError  # noqa: E402

NOW = datetime(2026, 12, 7, 22, 0, tzinfo=timezone.utc)
KICKOFF = datetime(2026, 12, 7, 19, 45, tzinfo=timezone.utc)


def _video(
    *,
    video_id="dQw4w9WgXcQ",
    title="Real Madrid 2-1 FC Barcelone | Résumé | LALIGA",
    description="Les meilleurs moments du match.",
    published_at=None,
    duration_seconds=310,
    embeddable=True,
    region_allowed=("FR",),
    region_blocked=None,
    source="youtube_api",
    is_short=False,
):
    return VideoCandidate(
        video_id=video_id,
        title=title,
        description=description,
        published_at=published_at or (KICKOFF + timedelta(hours=3)),
        duration_seconds=duration_seconds,
        embeddable=embeddable,
        thumbnail_url=f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        region_allowed=region_allowed,
        region_blocked=region_blocked,
        source=source,
        is_short=is_short,
    )


def _fixture(
    *,
    match_id=101,
    competition_key=highlights_catalog.LALIGA,
    kickoff_at=KICKOFF,
    home_name="Real Madrid",
    away_name="FC Barcelona",
    home_score=2,
    away_score=1,
    home_penalty_score=None,
    away_penalty_score=None,
    home_extra=(),
    away_extra=(),
):
    return MatchCandidate(
        match_id=match_id,
        competition_key=competition_key,
        kickoff_at=kickoff_at,
        home_name=home_name,
        away_name=away_name,
        home_score=home_score,
        away_score=away_score,
        home_penalty_score=home_penalty_score,
        away_penalty_score=away_penalty_score,
        home_aliases=team_aliases(home_name, home_extra),
        away_aliases=team_aliases(away_name, away_extra),
    )


class CatalogContractTest(unittest.TestCase):
    def test_catalog_keys_handles_and_channel_ids_are_unique_and_valid(self):
        keys = [c.channel_key for c in highlights_catalog.CATALOG]
        self.assertEqual(len(keys), len(set(keys)), "Duplicate channel_key in CATALOG")

        yt_channels = [c for c in highlights_catalog.CATALOG if c.platform == "youtube"]
        non_yt_channels = [c for c in highlights_catalog.CATALOG if c.platform != "youtube"]
        self.assertGreaterEqual(len(yt_channels), 58)
        self.assertGreaterEqual(len(non_yt_channels), 4)

        cids = [c.youtube_channel_id for c in yt_channels if c.youtube_channel_id]
        self.assertEqual(len(cids), len(yt_channels), "Every YouTube catalog channel must have a verified UC... id")
        self.assertEqual(len(cids), len(set(cids)), "Duplicate youtube_channel_id in CATALOG")
        for cid in cids:
            self.assertRegex(cid, r"^UC[A-Za-z0-9_-]{22}$")

        handles = [c.youtube_handle.lower() for c in yt_channels if c.youtube_handle]
        self.assertEqual(len(handles), len(set(handles)), "Duplicate youtube_handle in CATALOG")

        pids = [f"{c.platform}:{c.platform_channel_id}" for c in non_yt_channels]
        self.assertEqual(len(pids), len(set(pids)), "Duplicate non-YouTube platform_channel_id in CATALOG")
        for c in non_yt_channels:
            self.assertTrue(c.platform_channel_id, f"{c.channel_key} needs platform_channel_id")

        for c in highlights_catalog.CATALOG:
            self.assertIn(c.platform, ("youtube", "vkvideo", "bilibili", "external"))
            self.assertTrue(c.territories, f"{c.channel_key} needs territories")
            self.assertTrue(c.competitions, f"{c.channel_key} needs competitions")
            for t in c.territories:
                self.assertRegex(t, r"^(?:[A-Z]{2}|GLOBAL)$")

    def test_france_dazn_covers_laliga_and_serie_a(self):
        dazn_fr = highlights_catalog.CHANNELS_BY_KEY["fr_dazn_france"]
        self.assertIn("FR", dazn_fr.territories)
        self.assertIn(highlights_catalog.LALIGA, dazn_fr.competitions)
        self.assertIn(highlights_catalog.SERIE_A, dazn_fr.competitions)
        self.assertEqual(dazn_fr.youtube_handle, "@daznfrance")

    def test_catalog_covers_top10_plus_uefa_and_major_global_markets(self):
        covered = highlights_catalog.COVERED_COMPETITIONS
        for comp in highlights_catalog.TOP10_PLUS_UEFA:
            self.assertIn(comp, covered, f"Missing Top10/UEFA competition {comp} in CATALOG")

        all_territories = {t for c in highlights_catalog.CATALOG for t in c.territories}
        for market in (
            "FR", "US", "CA", "GB", "IE", "ES", "DE", "AT", "CH", "IT", "PT",
            "NL", "BE", "PL", "SE", "TR", "UA", "JP", "KR", "SA", "AE", "MA",
            "BR", "MX", "AR", "AU", "IN", "SG", "ZA", "RU", "CN", "GLOBAL",
        ):
            self.assertIn(market, all_territories, f"Missing market {market} in CATALOG")

        # US domestic channels cover Big 5 + UEFA + Eredivisie + Belgian Pro League + Super Lig + Brasileirao.
        us_comps = {comp for c in highlights_catalog.CATALOG if "US" in c.territories for comp in c.competitions}
        for comp in (
            highlights_catalog.PREMIER_LEAGUE,
            highlights_catalog.LALIGA,
            highlights_catalog.SERIE_A,
            highlights_catalog.BUNDESLIGA,
            highlights_catalog.LIGUE_1,
            highlights_catalog.EREDIVISIE,
            highlights_catalog.BELGIAN_PRO_LEAGUE,
            highlights_catalog.SUPER_LIG,
            highlights_catalog.BRASILEIRAO,
            *highlights_catalog.UEFA_CUPS,
        ):
            self.assertIn(comp, us_comps, f"Missing US coverage for {comp}")

    def test_migration_and_restore_registry(self):
        sql_path = ROOT / "sql" / "219_match_highlights.sql"
        self.assertTrue(sql_path.exists())
        text = sql_path.read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE core.highlight_channels", text)
        self.assertIn("CREATE TABLE core.match_highlights", text)
        self.assertIn("CREATE VIEW api.match_highlights", text)
        self.assertIn("GRANT SELECT ON api.match_highlights TO vega_read", text)
        self.assertIn("219_match_highlights.sql", open_matchday_restore.REVIEWED_SCHEMAS)
        self.assertIn("core.match_highlights", open_matchday_restore.ADDED_DEPENDENCIES)


class MatcherTest(unittest.TestCase):
    def test_parse_iso8601_duration(self):
        self.assertEqual(parse_iso8601_duration("PT4M32S"), 272)
        self.assertEqual(parse_iso8601_duration("PT1H2M5S"), 3725)
        self.assertEqual(parse_iso8601_duration("PT45S"), 45)
        self.assertIsNone(parse_iso8601_duration("P0D"))
        self.assertIsNone(parse_iso8601_duration(""))

    def test_extract_scores_ignores_seasons_formations_dates_and_u21(self):
        self.assertEqual(extract_scores("Real Madrid 2-1 Barcelona | 2026-27 Highlights"), [(2, 1)])
        self.assertEqual(extract_scores("Resumo: Famalicão 3-1 Académico - 26-27"), [(3, 1)])
        self.assertEqual(extract_scores("Tactical 4-3-3 breakdown | U-21 highlights"), [])
        self.assertEqual(extract_scores("Lazio vs Atalanta | Matchday 14 | 2026-27 Serie A Highlights"), [])
        self.assertEqual(extract_scores("Arsenal vs Chelsea | Highlights | 2026-12-07"), [])
        self.assertEqual(extract_scores("Arsenal vs Chelsea | Highlights | 07-12-2026"), [])
        self.assertEqual(extract_scores("Arsenal 2-1 Chelsea | Highlights | 2026-12-07"), [(2, 1)])

    def test_national_teams_match_world_cup_without_weakening_club_country_guard(self):
        self.assertIn("france", team_aliases("France"))
        self.assertIn("england", team_aliases("England"))
        self.assertNotIn("portugal", team_aliases("Sporting Clube de Portugal"))
        wc = _fixture(
            match_id=801,
            competition_key=highlights_catalog.WORLD_CUP,
            home_name="France",
            away_name="England",
            home_score=2,
            away_score=1,
        )
        self.assertIsNotNone(score_match(_video(title="France 2-1 England | World Cup Highlights | 2026-12-07"), wc))
        self.assertIsNotNone(score_match(_video(title="フランス vs イングランド 2-1 | ハイライト"), wc))

    def test_matches_french_dazn_laliga_highlight_with_shorthand_barca(self):
        fix = _fixture(home_name="Real Madrid", away_name="FC Barcelona", home_score=2, away_score=1)
        vid = _video(title="Real Madrid - Barça (2-1) : Le résumé du Clasico | LALIGA")
        pts = score_match(vid, fix)
        self.assertIsNotNone(pts)
        self.assertGreaterEqual(pts, 1.8)

    def test_matches_serie_a_milan_without_colliding_on_inter_milan(self):
        ac_milan = _fixture(match_id=201, competition_key=highlights_catalog.SERIE_A, home_name="AC Milan", away_name="Parma", home_score=3, away_score=0)
        inter = _fixture(match_id=202, competition_key=highlights_catalog.SERIE_A, home_name="Internazionale", away_name="Parma", home_score=2, away_score=0)

        milan_vid = _video(video_id="vidMilan001", title="Jashari Infiamma San Siro! | MILAN-PARMA 3-0 | HIGHLIGHTS | Serie A")
        inter_vid = _video(video_id="vidInter001", title="Inter Milan vs Parma 2-0 | Extended Highlights | Serie A")

        self.assertIsNotNone(score_match(milan_vid, ac_milan))
        self.assertIsNone(score_match(milan_vid, inter))
        self.assertIsNotNone(score_match(inter_vid, inter))
        self.assertIsNone(score_match(inter_vid, ac_milan))

    def test_matches_real_broadcaster_patterns_and_rejects_b_teams_basketball_and_quoted_interviews(self):
        # DAZN France: full PitchAPI official club names vs French localized titles.
        atleti_betis = _fixture(
            match_id=501,
            competition_key=highlights_catalog.LALIGA,
            home_name="Club Atlético de Madrid",
            away_name="Real Betis Balompié",
            home_score=5,
            away_score=6,
        )
        self.assertIsNotNone(
            score_match(
                _video(title="Résumé Atlético de Madrid - Real Betis | LALIGA 26-27 | DAZN", duration_seconds=889),
                atleti_betis,
            )
        )

        milan_parma = _fixture(
            match_id=502,
            competition_key=highlights_catalog.SERIE_A,
            home_name="AC Milan",
            away_name="Parma Calcio 1913",
            home_score=1,
            away_score=0,
        )
        # DAZN France localized "Parme"
        self.assertIsNotNone(
            score_match(
                _video(title="Résumé AC Milan - Parme | Serie A 26-27 | DAZN", duration_seconds=531),
                milan_parma,
            )
        )
        # DAZN Italia highlight vs quoted post-match interview
        self.assertIsNotNone(
            score_match(
                _video(title="JASHARI in ROVESCIATA fa impazzire San Siro: Milan-Parma 1-0 | Serie A Enilive | DAZN", duration_seconds=251),
                milan_parma,
            )
        )
        self.assertIsNone(
            score_match(
                _video(title='MOREIRA: "Ha segnato alla CR7". JASHARI: "Momento speciale" dopo Milan-Parma 1-0', duration_seconds=201),
                milan_parma,
            )
        )
        # DAZN Fußball Spieltag pattern without "Highlights" word in title
        self.assertIsNotNone(
            score_match(
                _video(title="FALLRÜCKZIEHER! Jashari wird zum Held: AC Milan - Parma | 14. Spieltag | Serie A | DAZN", duration_seconds=382),
                milan_parma,
            )
        )
        # CANAL+ Sport "/" matchup separator
        chelsea_liv = _fixture(
            match_id=503,
            competition_key=highlights_catalog.PREMIER_LEAGUE,
            home_name="Chelsea FC",
            away_name="Liverpool FC",
            home_score=3,
            away_score=0,
        )
        self.assertIsNotNone(
            score_match(
                _video(title="Le résumé de Chelsea / Liverpool - Premier League 2026-27 (J14)", duration_seconds=545, embeddable=False),
                chelsea_liv,
            )
        )
        # Multi-sport channel basketball rejection (Betclic Élite)
        strasbourg_ol = _fixture(
            match_id=504,
            competition_key=highlights_catalog.LIGUE_1,
            home_name="RC Strasbourg Alsace",
            away_name="Olympique Lyonnais",
            home_score=1,
            away_score=1,
        )
        self.assertIsNone(
            score_match(
                _video(title="Résumé Strasbourg - Lyon-Villeurbanne | Betclic Élite 26-27 | DAZN", duration_seconds=595),
                strasbourg_ol,
            )
        )
        # Reserve/B-team rejection for senior club match
        sporting_fix = _fixture(
            match_id=505,
            competition_key=highlights_catalog.LIGA_PORTUGAL,
            home_name="Torreense",
            away_name="Sporting Clube de Portugal",
            home_score=3,
            away_score=2,
        )
        self.assertIsNone(
            score_match(
                _video(title="Resumo: Torreense 3-2 Sporting CP B - Liga Portugal Meu Super | sport tv", duration_seconds=322),
                sporting_fix,
            )
        )

    def test_matches_bundesliga_description_highlight_when_title_omits_word(self):
        fix = _fixture(
            competition_key=highlights_catalog.BUNDESLIGA,
            home_name="Eintracht Frankfurt",
            away_name="Werder Bremen",
            home_score=2,
            away_score=1,
        )
        vid = _video(
            title="Own Goal Sparks Comeback!! | EINTRACHT FRANKFURT - WERDER BREMEN",
            description="Watch the official Bundesliga highlights from Matchday 14!",
            duration_seconds=210,
        )
        self.assertIsNotNone(score_match(vid, fix))

    def test_matches_polish_and_scandinavian_highlight_keywords(self):
        fix = _fixture(
            competition_key=highlights_catalog.PREMIER_LEAGUE,
            home_name="Arsenal FC",
            away_name="Chelsea FC",
            home_score=2,
            away_score=0,
        )
        self.assertIsNotNone(
            score_match(_video(title="Arsenal - Chelsea 2:0 | Skrót meczu | Premier League"), fix)
        )
        self.assertIsNotNone(
            score_match(_video(title="Höjdpunkter: Arsenal - Chelsea 2-0 | Premier League"), fix)
        )

    def test_matches_japanese_korean_arabic_and_cyrillic_highlights_and_guards_milan_and_clips(self):
        atleti_betis = _fixture(
            match_id=601,
            competition_key=highlights_catalog.LALIGA,
            home_name="Club Atlético de Madrid",
            away_name="Real Betis Balompié",
            home_score=5,
            away_score=6,
        )
        # Japanese U-NEXT
        self.assertIsNotNone(
            score_match(
                _video(title="【壮絶な撃ち合い！｜アトレティコ・デ・マドリー v ベティス｜ハイライト】ラ・リーガ 2026/27 第15節"),
                atleti_betis,
            )
        )
        # Arabic beIN SPORTS MENA (attached conjunction "و" before away team)
        self.assertIsNotNone(
            score_match(
                _video(title="ملخص مباراة أتليتيكو مدريد وريال بيتيس | الدوري الإسباني - الجولة 15"),
                atleti_betis,
            )
        )
        # Korean SPOTV
        juve_udi = _fixture(
            match_id=602,
            competition_key=highlights_catalog.SERIE_A,
            home_name="Juventus FC",
            away_name="Udinese Calcio",
            home_score=2,
            away_score=0,
        )
        self.assertIsNotNone(
            score_match(
                _video(title="[26/27 세리에A] 14R 유벤투스 vs 우디네세 3분 하이라이트｜SPOTV FOOTBALL"),
                juve_udi,
            )
        )
        # Russian / Ukrainian Cyrillic (Okko / Match TV / Setanta UA)
        ars_bvb = _fixture(
            match_id=603,
            competition_key=highlights_catalog.CHAMPIONS_LEAGUE,
            home_name="Arsenal FC",
            away_name="Borussia Dortmund",
            home_score=2,
            away_score=1,
        )
        self.assertIsNotNone(
            score_match(_video(title="Арсенал — Дортмунд 2:1 | Обзор матча Лиги чемпионов"), ars_bvb)
        )
        self.assertIsNotNone(
            score_match(_video(title="Арсенал - Дортмунд 2-1 | Огляд матчу"), ars_bvb)
        )
        # Reject Japanese talk-show clip (切り抜き)
        lille_bayern = _fixture(
            match_id=604,
            competition_key=highlights_catalog.CHAMPIONS_LEAGUE,
            home_name="LOSC Lille",
            away_name="FC Bayern München",
            home_score=0,
            away_score=2,
        )
        self.assertIsNone(
            score_match(_video(title="MD5 リール vs バイエルンふりかえり／ダイジェスト切り抜き【WOWOW】"), lille_bayern)
        )
        # Inter Milan vs AC Milan guard in Arabic & Cyrillic
        ac_milan = _fixture(match_id=605, competition_key=highlights_catalog.SERIE_A, home_name="AC Milan", away_name="Parma", home_score=1, away_score=0)
        inter_ar = _video(title="ملخص مباراة انتر ميلان وبارما | الدوري الإيطالي")
        self.assertIsNone(score_match(inter_ar, ac_milan))

    def test_rejects_contradictory_score_shorts_women_youth_and_pressers(self):
        fix = _fixture(home_name="Real Madrid", away_name="FC Barcelona", home_score=2, away_score=1)
        bad_cases = [
            _video(title="Real Madrid 0-4 Barcelona | Highlights"),
            _video(title="Barcelona 2-1 Real Madrid | Highlights"),
            _video(title="Real Madrid vs Barcelona Highlights #shorts", duration_seconds=45),
            _video(title="Real Madrid vs Barcelona Highlights", is_short=True, duration_seconds=None),
            _video(title="Real Madrid Femenino vs Barcelona Women | Highlights"),
            _video(title="Real Madrid U19 vs Barcelona U19 | UEFA Youth League Highlights"),
            _video(title="Real Madrid U-19 2-1 Barcelona U-19 | Highlights"),
            _video(title="Real Madrid Sub-21 2-1 Barcelona Sub-21 | Highlights"),
            _video(title="Real Madrid vs Barcelona | Conférence de presse d'après-match"),
            _video(title="Real Madrid vs Barcelona | EA FC 27 Simulation Highlights"),
            _video(title="Real Madrid vs Barcelona | E-Sports Highlights"),
            _video(title="Real Madrid vs Barcelona | Full Match Replay", duration_seconds=5400),
            _video(title="Real Madrid vs Barcelona | Preview", published_at=KICKOFF - timedelta(hours=2)),
        ]
        for vid in bad_cases:
            self.assertIsNone(score_match(vid, fix), f"Expected rejection for {vid.title!r}")
        # Away-first title with matching reversed score (1-2 for Real Madrid 2-1 Barcelona) is still accepted.
        self.assertIsNotNone(score_match(_video(title="Barcelona 1-2 Real Madrid | Highlights"), fix))

    def test_rejects_pre_filter_reasons(self):
        self.assertEqual(is_rejected_video(_video(duration_seconds=30))[1], "too_short")
        self.assertEqual(is_rejected_video(_video(title="Top 10 goals Real Madrid Barcelona"))[1], "excluded_format")

    def test_prefers_extended_highlights_over_short_clip_and_refuses_ambiguity(self):
        fix = _fixture(match_id=301, home_name="Paris Saint-Germain", away_name="Olympique de Marseille", home_score=3, away_score=1)
        mini = _video(video_id="vidMini0001", title="PSG - OM | Résumé", duration_seconds=100)
        ext = _video(video_id="vidExt00001", title="PSG 3-1 OM | Résumé long Extended Highlights", duration_seconds=420)
        matched = match_videos_to_fixtures([mini, ext], [fix])
        self.assertEqual(matched[301][0].video_id, "vidExt00001")

        # Ambiguity: two fixtures between the same teams in 7 days, video without score.
        leg1 = _fixture(match_id=401, kickoff_at=KICKOFF - timedelta(days=3), home_name="Arsenal", away_name="Chelsea", home_score=1, away_score=0)
        leg2 = _fixture(match_id=402, kickoff_at=KICKOFF, home_name="Arsenal", away_name="Chelsea", home_score=2, away_score=2)
        ambiguous = _video(video_id="vidAmbig001", title="Arsenal vs Chelsea | Highlights", published_at=KICKOFF + timedelta(hours=3))
        self.assertEqual(match_videos_to_fixtures([ambiguous], [leg1, leg2]), {})


class FetcherTest(unittest.TestCase):
    def test_parse_rss_feed_marks_shorts_and_extracts_metadata(self):
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <yt:videoId>AbCdEfGhIjK</yt:videoId>
    <title>Resumo: Benfica 2-0 Porto - Liga Portugal</title>
    <link rel="alternate" href="https://www.youtube.com/watch?v=AbCdEfGhIjK"/>
    <published>2026-12-07T21:30:00+00:00</published>
    <media:group>
      <media:thumbnail url="https://i2.ytimg.com/vi/AbCdEfGhIjK/hqdefault.jpg"/>
      <media:description>Resumo oficial do jogo.</media:description>
    </media:group>
  </entry>
  <entry>
    <yt:videoId>ZyXwVuTsRqP</yt:videoId>
    <title>Benfica 2-0 Porto | Highlights</title>
    <link rel="alternate" href="https://www.youtube.com/shorts/ZyXwVuTsRqP"/>
    <published>2026-12-07T21:35:00+00:00</published>
    <media:group>
      <media:thumbnail url="https://i2.ytimg.com/vi/ZyXwVuTsRqP/hqdefault.jpg"/>
      <media:description>Short clip</media:description>
    </media:group>
  </entry>
</feed>"""
        videos = parse_rss_feed(xml, since=KICKOFF - timedelta(days=1))
        self.assertEqual(len(videos), 2)
        self.assertFalse(videos[0].is_short)
        self.assertEqual(videos[0].video_id, "AbCdEfGhIjK")
        self.assertEqual(videos[0].source, "youtube_rss")
        self.assertFalse(videos[0].embeddable)
        self.assertTrue(videos[1].is_short)
        self.assertEqual(is_rejected_video(videos[1])[1], "short")

    def test_api_fetcher_reads_playlist_and_batches_video_details(self):
        calls = []

        def fake_get(url, **_kwargs):
            calls.append(url)
            if "/channels?" in url:
                return {"items": [{"id": "UC1234567890123456789012"}]}
            if "/playlistItems?" in url:
                return {
                    "items": [
                        {"contentDetails": {"videoId": "VidApi00001", "videoPublishedAt": "2026-12-07T21:30:00Z"}},
                        {"contentDetails": {"videoId": "VidLive0002", "videoPublishedAt": "2026-12-07T21:35:00Z"}},
                    ]
                }
            if "/videos?" in url:
                return {
                    "items": [
                        {
                            "id": "VidApi00001",
                            "snippet": {
                                "title": "Real Madrid - Barça | Résumé | LALIGA",
                                "description": "Résumé officiel",
                                "publishedAt": "2026-12-07T21:30:00Z",
                                "liveBroadcastContent": "none",
                                "thumbnails": {"high": {"url": "https://i.ytimg.com/vi/VidApi00001/hqdefault.jpg"}},
                            },
                            "contentDetails": {
                                "duration": "PT5M12S",
                                "regionRestriction": {"allowed": ["FR", "MC"]},
                            },
                            "status": {"privacyStatus": "public", "embeddable": False},
                        },
                        {
                            "id": "VidLive0002",
                            "snippet": {
                                "title": "Live post-match",
                                "publishedAt": "2026-12-07T21:35:00Z",
                                "liveBroadcastContent": "live",
                            },
                            "contentDetails": {"duration": "PT0S"},
                            "status": {"privacyStatus": "public", "embeddable": True},
                        },
                    ]
                }
            raise SourceError("UNEXPECTED_URL")

        cid = resolve_channel_id(fake_get, "@daznfrance", "fake-key")
        self.assertEqual(cid, "UC1234567890123456789012")
        videos = fetch_channel_videos_api(fake_get, cid, "fake-key", since=KICKOFF)
        self.assertEqual(len(videos), 1)
        v = videos[0]
        self.assertEqual(v.video_id, "VidApi00001")
        self.assertEqual(v.duration_seconds, 312)
        self.assertFalse(v.embeddable)
        self.assertEqual(v.region_allowed, ("FR", "MC"))
        self.assertIsNone(v.region_blocked)
        self.assertTrue(any("playlistId=UU1234567890123456789012" in c for c in calls))

    def test_vk_and_china_fetchers_parse_multi_platform_candidates(self):
        vk_ts = int((KICKOFF + timedelta(hours=2)).timestamp())

        def fake_vk_get(url, **_kwargs):
            self.assertIn("owner_id=-64854490", url)
            self.assertIn("album_id=55588339", url)
            return {
                "response": {
                    "items": [
                        {
                            "id": 456241234,
                            "owner_id": -64854490,
                            "title": "Арсенал — Дортмунд 2:1 | Обзор матча",
                            "description": "Лига чемпионов",
                            "date": vk_ts,
                            "duration": 390,
                            "player": "https://vk.com/video_ext.php?oid=-64854490&id=456241234&hash=abc123",
                            "image": [{"width": 800, "url": "https://i.mycdn.me/videoPreview?id=1"}],
                        }
                    ]
                }
            }

        vk_vids = fetch_channel_videos_vk(fake_vk_get, "-64854490:55588339", "vk-token", since=KICKOFF)
        self.assertEqual(len(vk_vids), 1)
        self.assertEqual(vk_vids[0].platform, "vkvideo")
        self.assertEqual(vk_vids[0].video_id, "-64854490_456241234")
        self.assertEqual(vk_vids[0].embed_url, "https://vkvideo.ru/video_ext.php?oid=-64854490&id=456241234&hash=abc123")
        self.assertEqual(vk_vids[0].watch_url, "https://vkvideo.ru/video-64854490_456241234")
        self.assertEqual(vk_vids[0].source, "vk_api")

        def fake_cn_get(url, headers=None, **_kwargs):
            self.assertEqual(headers.get("Authorization"), "Bearer cn-key")
            return {
                "items": [
                    {
                        "video_id": "migu_12345",
                        "platform": "external",
                        "title": "Arsenal vs Chelsea | Highlights",
                        "published_at": "2026-12-07T22:30:00Z",
                        "duration_seconds": 300,
                        "embeddable": False,
                        "watch_url": "https://www.miguvideo.com/p/detail/12345",
                        "thumbnail_url": "https://i0.hdslb.com/bfs/archive/1.jpg",
                    }
                ]
            }

        cn_vids = fetch_channel_videos_china(
            fake_cn_get, "migu:football", "cn-key", since=KICKOFF, api_base="https://partner.example/api"
        )
        self.assertEqual(len(cn_vids), 1)
        self.assertEqual(cn_vids[0].platform, "external")
        self.assertEqual(cn_vids[0].region_allowed, ("CN",))
        self.assertFalse(cn_vids[0].embeddable)
        self.assertEqual(cn_vids[0].source, "china_api")

    def test_refresh_keeps_covered_fixtures_in_ambiguity_guard_and_honors_time_budget(self):
        from unittest.mock import patch

        earlier = _fixture(
            match_id=701,
            competition_key=highlights_catalog.PREMIER_LEAGUE,
            kickoff_at=KICKOFF - timedelta(days=4),
            home_name="Chelsea FC",
            away_name="Arsenal FC",
            home_score=1,
            away_score=1,
        )
        later = _fixture(
            match_id=702,
            competition_key=highlights_catalog.PREMIER_LEAGUE,
            kickoff_at=KICKOFF,
            home_name="Arsenal FC",
            away_name="Chelsea FC",
            home_score=2,
            away_score=0,
        )
        ambiguous_vid = _video(
            video_id="AmbVid00001",
            title="Arsenal vs Chelsea | Highlights",
            published_at=KICKOFF + timedelta(hours=3),
            region_allowed=("GB",),
        )
        ch = highlights_catalog.CHANNELS_BY_KEY["gb_sky_sports_pl"]

        class FakeCursor:
            rowcount = 1
            def fetchone(self):
                return None

        class FakeTx:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        class FakeConn:
            def __init__(self):
                self.inserts = []
            def transaction(self):
                return FakeTx()
            def execute(self, sql, params=None):
                if "INSERT INTO core.match_highlights" in sql:
                    self.inserts.append(params)
                return FakeCursor()

        conn = FakeConn()
        with (
            patch.object(highlights, "CATALOG", (ch,)),
            patch.object(highlights, "sync_catalog", return_value={ch.channel_key: (ch.youtube_channel_id, None)}),
            patch.object(
                highlights,
                "load_recent_fixtures",
                return_value=([earlier, later], {702: {f"{ch.channel_key}:youtube_api"}}),
            ),
            patch.object(highlights, "fetch_channel_videos_api", return_value=[ambiguous_vid]),
        ):
            res = highlights.refresh(conn, lambda *a, **kw: {}, now=NOW, api_key="fake-key")
        self.assertEqual(res["written"], 0)
        self.assertEqual(conn.inserts, [], "Scoreless highlight of already-covered match 702 must NOT misassign to match 701")
        self.assertFalse(res["incomplete"])

        # Per-pass time budget stops cleanly before polling channels when exhausted.
        conn2 = FakeConn()
        ticks = iter([100.0, 200.0])
        with (
            patch.object(highlights, "CATALOG", (ch,)),
            patch.object(highlights, "sync_catalog", return_value={ch.channel_key: (ch.youtube_channel_id, None)}),
            patch.object(highlights, "load_recent_fixtures", return_value=([earlier], {})),
        ):
            budget_res = highlights.refresh(
                conn2, lambda *a, **kw: {}, now=NOW, api_key="fake-key", max_seconds=10.0, monotonic=lambda: next(ticks)
            )
        self.assertEqual(budget_res["channels"], 0)
        self.assertTrue(budget_res["incomplete"])


if __name__ == "__main__":
    unittest.main()
