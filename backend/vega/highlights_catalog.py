"""Curated registry of official football broadcaster and league highlight channels.

Every YouTube channel ID (`UC...`) below has been live-verified against YouTube Data API v3 so
both API v3 mode (`V2_YOUTUBE_API_KEY`) and free Atom RSS fallback mode work out of the box.
Non-YouTube regional channels (Russia VK Video, China partner feeds) are pre-registered with
`platform != 'youtube'` and activate automatically once their optional SSM keys are set.

Coverage:
  - Top 10+ leagues (Premier League, LaLiga, Serie A, Bundesliga, Ligue 1, Liga Portugal,
    Eredivisie, Belgian Pro League, Turkish Süper Lig, Brasileirão, MLS, Championship,
    Scottish Premiership, Swiss Super League, Austrian Bundesliga, Saudi Pro League,
    Liga Profesional Argentina, second tiers, World Cup)
  - UEFA European club competitions (Champions League, Europa League, Conference League)
  - Global broadcast markets: FR (+ DOM-TOM/MC/AD), US (+ PR/VI/GU), CA, GB/IE, ES,
    DE, AT, CH/LI, IT, PT, NL, BE, PL, SE, TR, UA, JP, KR, MENA (23 countries), BR,
    MX/Central America, South America, Sub-Saharan Africa, Southeast/East Asia, AU,
    IN/South Asia, GLOBAL official league channels, plus pre-wired RU (VK Video) & CN slots.

Priority convention (lower wins within the same territory):
  10 = primary domestic rights holder
  12-20 = co-broadcaster / secondary domestic rights holder
  80-90 = official competition/league global channel fallback (subject to YouTube regionRestriction)

Update this registry whenever broadcast rights cycles change.
"""

from dataclasses import dataclass

# Canonical PitchAPI competition IDs (matching backend/vega/sources/sportscore.py & scope.py).
LIGUE_1 = "l_3FJFUl"
LIGUE_2 = "l_0275VP"
PREMIER_LEAGUE = "l_4WFCIZ"
CHAMPIONSHIP = "l_4DWyTT"
LEAGUE_ONE = "l_0ahLw8"
LEAGUE_TWO = "l_1W6idJ"
LALIGA = "l_0ErfuF"
LALIGA_2 = "l_3kyHLd"
SERIE_A = "l_0ALvwF"
SERIE_B = "l_0jy5yE"
BUNDESLIGA = "l_1Isor4"
BUNDESLIGA_2 = "l_3hvsne"
LIGA_PORTUGAL = "l_4QexZg"
EREDIVISIE = "l_4H43wr"
EERSTE_DIVISIE = "l_49KZaB"
CHAMPIONS_LEAGUE = "l_0bfbkO"
EUROPA_LEAGUE = "l_38d9HA"
CONFERENCE_LEAGUE = "l_2WZ2tt"
BELGIAN_PRO_LEAGUE = "l_2L6d1F"
BELGIAN_CHALLENGER = "l_1pQOHK"
SUPER_LIG = "l_0S1uaf"
SCOTTISH_PREMIERSHIP = "l_1LMdEO"
AUSTRIAN_BUNDESLIGA = "l_3zsMpo"
SWISS_SUPER_LEAGUE = "l_4d6Bwl"
MLS = "l_0eg6C9"
BRASILEIRAO = "l_1D8Xrl"
ARGENTINA_LIGA = "l_45VZuL"
SAUDI_PRO_LEAGUE = "l_0Lpz1f"
LIGA_MX = "l_3v84VE"
WORLD_CUP = "l_1XLtP0"

UEFA_CUPS = (CHAMPIONS_LEAGUE, EUROPA_LEAGUE, CONFERENCE_LEAGUE)
TOP10_PLUS_UEFA = (
    PREMIER_LEAGUE,
    LALIGA,
    SERIE_A,
    BUNDESLIGA,
    LIGUE_1,
    LIGA_PORTUGAL,
    EREDIVISIE,
    BELGIAN_PRO_LEAGUE,
    SUPER_LIG,
    BRASILEIRAO,
    *UEFA_CUPS,
)

# Regional broadcast zones matching YouTube regionRestriction territories.
FR_ZONE = ("FR", "MC", "AD", "GP", "MQ", "GF", "RE", "YT", "BL", "MF", "NC", "PF", "PM", "WF")
US_ZONE = ("US", "PR", "VI", "GU", "MP")
MX_CAM_ZONE = ("MX", "GT", "CR", "SV", "HN", "NI", "PA", "DO", "BZ")
LATAM_SOUTH_ZONE = ("AR", "CL", "CO", "PE", "EC", "UY", "PY", "BO", "VE")
SOUTH_ASIA_ZONE = ("IN", "BD", "LK", "NP", "PK", "BT")
SEA_ASIA_ZONE = ("SG", "MY", "TH", "ID", "PH", "HK", "LA", "KH", "BN")
AFRICA_SS_ZONE = (
    "ZA", "NG", "KE", "GH", "CI", "SN", "CM", "TZ", "UG", "ZW", "ZM", "AO", "MZ", "NA", "BW", "ET",
)
# Verified beIN SPORTS MENA broadcast territories (23 countries from YouTube regionRestriction).
MENA_ZONE = (
    "AE", "BH", "DJ", "DZ", "EG", "IQ", "JO", "KW", "LB", "LY", "MA", "MR",
    "OM", "PS", "QA", "SA", "SD", "SO", "SS", "SY", "TD", "TN", "YE",
)


@dataclass(frozen=True)
class HighlightChannel:
    channel_key: str
    broadcaster_name: str
    territories: tuple[str, ...]
    competitions: tuple[str, ...]
    language: str
    priority: int = 10
    platform: str = "youtube"
    youtube_channel_id: str | None = None
    youtube_handle: str | None = None
    platform_channel_id: str | None = None


CATALOG: tuple[HighlightChannel, ...] = (
    # --- France (FR + Monaco/Andorra/DOM-TOM) ---
    HighlightChannel(
        channel_key="fr_dazn_france",
        broadcaster_name="DAZN France",
        territories=FR_ZONE + ("CH",),
        competitions=(LALIGA, SERIE_A, EREDIVISIE, BELGIAN_PRO_LEAGUE),
        language="fr",
        priority=10,
        youtube_channel_id="UC3ABnxyYGryqn2bSLyQKkYQ",
        youtube_handle="@daznfrance",
    ),
    HighlightChannel(
        channel_key="fr_canal_plus_sport",
        broadcaster_name="CANAL+ Sport",
        territories=FR_ZONE,
        competitions=(PREMIER_LEAGUE, *UEFA_CUPS, SAUDI_PRO_LEAGUE),
        language="fr",
        priority=10,
        youtube_channel_id="UC8ggH3zU61XO0nMskSQwZdA",
        youtube_handle="@CanalplusSport",
    ),
    HighlightChannel(
        channel_key="fr_bein_sports",
        broadcaster_name="beIN SPORTS France",
        territories=FR_ZONE,
        competitions=(BUNDESLIGA, BUNDESLIGA_2, LIGUE_1, LIGUE_2, LIGA_PORTUGAL, CHAMPIONSHIP, SUPER_LIG, LALIGA),
        language="fr",
        priority=15,
        youtube_channel_id="UCfj4kQ6_mYO5r4hzX5KloVw",
        youtube_handle="@beINSPORTSFrance",
    ),
    # --- United States (US + territories) ---
    HighlightChannel(
        channel_key="us_nbc_sports",
        broadcaster_name="NBC Sports",
        territories=US_ZONE,
        competitions=(PREMIER_LEAGUE,),
        language="en",
        priority=10,
        youtube_channel_id="UCqZQlzSHbVJrwrn5XvzrzcA",
        youtube_handle="@NBCSports",
    ),
    HighlightChannel(
        channel_key="us_espn_fc",
        broadcaster_name="ESPN FC",
        territories=US_ZONE,
        competitions=(LALIGA, LALIGA_2, BUNDESLIGA, BUNDESLIGA_2, EREDIVISIE, BELGIAN_PRO_LEAGUE),
        language="en",
        priority=10,
        youtube_channel_id="UC6c1z7bA__85CIWZ_jpCK-Q",
        youtube_handle="@ESPNFC",
    ),
    HighlightChannel(
        channel_key="us_cbs_golazo",
        broadcaster_name="CBS Sports Golazo",
        territories=US_ZONE,
        competitions=(*UEFA_CUPS, SERIE_A, CHAMPIONSHIP, LEAGUE_ONE, SCOTTISH_PREMIERSHIP, ARGENTINA_LIGA, BRASILEIRAO),
        language="en",
        priority=10,
        youtube_channel_id="UCET00YnetHT7tOpu12v8jxg",
        youtube_handle="@cbssportsgolazo",
    ),
    HighlightChannel(
        channel_key="us_bein_sports",
        broadcaster_name="beIN SPORTS USA",
        territories=US_ZONE + ("CA",),
        competitions=(LIGUE_1, LIGUE_2, SUPER_LIG),
        language="en",
        priority=10,
        youtube_channel_id="UC0YatYmg5JRYzXJPxIdRd8g",
        youtube_handle="@beINSPORTSUSA",
    ),
    HighlightChannel(
        channel_key="us_espn_deportes",
        broadcaster_name="ESPN Deportes",
        territories=US_ZONE + MX_CAM_ZONE,
        competitions=(LALIGA, BUNDESLIGA, SERIE_A, EREDIVISIE, LIGUE_1, EUROPA_LEAGUE, CONFERENCE_LEAGUE, LIGA_MX),
        language="es",
        priority=18,
        youtube_channel_id="UC08mnbiC4FykqpHqbEWgFcg",
        youtube_handle="@ESPNDeportes",
    ),
    # --- Canada (CA) ---
    HighlightChannel(
        channel_key="ca_dazn",
        broadcaster_name="DAZN Canada",
        territories=("CA",),
        competitions=(*UEFA_CUPS, BUNDESLIGA, BELGIAN_PRO_LEAGUE, CHAMPIONSHIP),
        language="en",
        priority=10,
        youtube_channel_id="UCaNeFN9L6CHcfn_FA7I_Wng",
        youtube_handle="@DAZNCanada",
    ),
    # --- United Kingdom & Ireland (GB, IE) ---
    HighlightChannel(
        channel_key="gb_sky_sports_pl",
        broadcaster_name="Sky Sports Premier League",
        territories=("GB", "IE"),
        competitions=(PREMIER_LEAGUE,),
        language="en",
        priority=10,
        youtube_channel_id="UCNAf1k0yIjyGu3k9BwAg3lg",
        youtube_handle="@SkySportsPremierLeague",
    ),
    HighlightChannel(
        channel_key="gb_tnt_sports",
        broadcaster_name="TNT Sports",
        territories=("GB", "IE"),
        competitions=(PREMIER_LEAGUE, *UEFA_CUPS, SERIE_A),
        language="en",
        priority=15,
        youtube_channel_id="UC4i_9WvfPRTuRWEaWyfKuFw",
        youtube_handle="@TNTSportsFootball",
    ),
    HighlightChannel(
        channel_key="gb_sky_sports_football",
        broadcaster_name="Sky Sports Football",
        territories=("GB", "IE"),
        competitions=(CHAMPIONSHIP, LEAGUE_ONE, LEAGUE_TWO, SCOTTISH_PREMIERSHIP, BUNDESLIGA, EREDIVISIE),
        language="en",
        priority=10,
        youtube_channel_id="UCZ7wY7MRDSygp63HIEfdQZA",
        youtube_handle="@SkySportsFootball",
    ),
    # --- Spain (ES) ---
    HighlightChannel(
        channel_key="es_dazn",
        broadcaster_name="DAZN España",
        territories=("ES",),
        competitions=(LALIGA, LALIGA_2, PREMIER_LEAGUE, SERIE_A, BUNDESLIGA),
        language="es",
        priority=10,
        youtube_channel_id="UCK-mxP4hLap1t3dp4bPbSBg",
        youtube_handle="@DAZNES",
    ),
    HighlightChannel(
        channel_key="es_movistar",
        broadcaster_name="Movistar Plus+",
        territories=("ES",),
        competitions=(LALIGA, LALIGA_2, *UEFA_CUPS),
        language="es",
        priority=15,
        youtube_channel_id="UCEHD_P5browp_QPhPlbOIbQ",
        youtube_handle="@MovistarPlus",
    ),
    # --- Germany, Austria & Switzerland (DE, AT, CH, LI) ---
    HighlightChannel(
        channel_key="de_sportstudio",
        broadcaster_name="ZDF sportstudio",
        territories=("DE",),
        competitions=(BUNDESLIGA, BUNDESLIGA_2, CHAMPIONS_LEAGUE),
        language="de",
        priority=10,
        youtube_channel_id="UClCIWcZNvq15p0Y-E4ToGOw",
        youtube_handle="@sportstudiofussball",
    ),
    HighlightChannel(
        channel_key="de_sky_sport_bundesliga",
        broadcaster_name="Sky Sport Bundesliga",
        territories=("DE", "AT", "CH", "LI"),
        competitions=(BUNDESLIGA, BUNDESLIGA_2),
        language="de",
        priority=12,
        youtube_channel_id="UCnMoVIRPPjjzWhAUYdjVMLw",
        youtube_handle="@SkySportBundesliga",
    ),
    HighlightChannel(
        channel_key="de_dazn_fussball",
        broadcaster_name="DAZN Fußball",
        territories=("DE", "AT", "CH", "LI"),
        competitions=(BUNDESLIGA, CHAMPIONS_LEAGUE, LALIGA, SERIE_A, LIGUE_1),
        language="de",
        priority=12,
        youtube_channel_id="UClBFnQJMlinWDCvfSXj60CA",
        youtube_handle="@DAZNFussball",
    ),
    HighlightChannel(
        channel_key="de_sky_sport",
        broadcaster_name="Sky Sport DE",
        territories=("DE", "AT", "CH", "LI"),
        competitions=(PREMIER_LEAGUE, AUSTRIAN_BUNDESLIGA),
        language="de",
        priority=12,
        youtube_channel_id="UCuOwl-VgqBHOzR8hWnonBcA",
        youtube_handle="@SkySportDE",
    ),
    HighlightChannel(
        channel_key="de_rtl_sport",
        broadcaster_name="RTL Sport",
        territories=("DE", "AT", "CH", "LI"),
        competitions=(EUROPA_LEAGUE, CONFERENCE_LEAGUE),
        language="de",
        priority=12,
        youtube_channel_id="UC8WYi3XQXsf-6FNvqoEvxag",
        youtube_handle="@RTLSport",
    ),
    HighlightChannel(
        channel_key="de_sportschau",
        broadcaster_name="Sportschau",
        territories=("DE",),
        competitions=(BUNDESLIGA, BUNDESLIGA_2),
        language="de",
        priority=18,
        youtube_channel_id="UCRFsyeKu07-LnHDG44O6uCA",
        youtube_handle="@sportschau",
    ),
    HighlightChannel(
        channel_key="at_sky_sport_austria",
        broadcaster_name="Sky Sport Austria",
        territories=("AT",),
        competitions=(AUSTRIAN_BUNDESLIGA, *UEFA_CUPS),
        language="de",
        priority=10,
        youtube_channel_id="UC5dCegXiWjE57wKrhWnCo0g",
        youtube_handle="@SkySportAustria",
    ),
    HighlightChannel(
        channel_key="ch_blue_sport_fr",
        broadcaster_name="blue Sport",
        territories=("CH", "LI"),
        competitions=(SWISS_SUPER_LEAGUE, *UEFA_CUPS, LALIGA, SERIE_A, LIGUE_1),
        language="fr",
        priority=10,
        youtube_channel_id="UC3yYNOG-s06haLZcc0w8J-A",
        youtube_handle="@blueSportFR",
    ),
    HighlightChannel(
        channel_key="ch_blue_sport_de",
        broadcaster_name="blue Sport DE",
        territories=("CH", "LI"),
        competitions=(SWISS_SUPER_LEAGUE, *UEFA_CUPS, LALIGA, SERIE_A),
        language="de",
        priority=10,
        youtube_channel_id="UCpyQHdmKhMGn3iMPwQOA2Yg",
        youtube_handle="@blueSportDE",
    ),
    # --- Italy (IT) ---
    HighlightChannel(
        channel_key="it_dazn",
        broadcaster_name="DAZN Italia",
        territories=("IT",),
        competitions=(SERIE_A, SERIE_B, LALIGA, LIGA_PORTUGAL),
        language="it",
        priority=10,
        youtube_channel_id="UC7N8IuYFhU8Hs1ruCTsXTbg",
        youtube_handle="@DAZNIT",
    ),
    HighlightChannel(
        channel_key="it_sky_sport",
        broadcaster_name="Sky Sport Italia",
        territories=("IT",),
        competitions=(SERIE_A, *UEFA_CUPS, PREMIER_LEAGUE, BUNDESLIGA, LIGUE_1),
        language="it",
        priority=15,
        youtube_channel_id="UCAvNr5DMVncoJnJAotXOjOQ",
        youtube_handle="@skysport",
    ),
    # --- Portugal (PT) ---
    HighlightChannel(
        channel_key="pt_sport_tv",
        broadcaster_name="sport tv",
        territories=("PT",),
        competitions=(LIGA_PORTUGAL, SERIE_A, LIGUE_1, EUROPA_LEAGUE, CONFERENCE_LEAGUE, SUPER_LIG),
        language="pt",
        priority=10,
        youtube_channel_id="UCINrlkmrXi4a-kOl6unb51A",
        youtube_handle="@sporttvportugal",
    ),
    HighlightChannel(
        channel_key="pt_dazn",
        broadcaster_name="DAZN Portugal",
        territories=("PT",),
        competitions=(PREMIER_LEAGUE, LALIGA, BUNDESLIGA, CHAMPIONS_LEAGUE),
        language="pt",
        priority=10,
        youtube_channel_id="UC1pS02BkdhdCAlzKjcZTksQ",
        youtube_handle="@DAZNPortugal",
    ),
    # --- Netherlands (NL) ---
    HighlightChannel(
        channel_key="nl_espn",
        broadcaster_name="ESPN NL",
        territories=("NL",),
        competitions=(EREDIVISIE, EERSTE_DIVISIE),
        language="nl",
        priority=10,
        youtube_channel_id="UCXnPiEv1DoUCDAqDUXT9shQ",
        youtube_handle="@ESPNnl",
    ),
    HighlightChannel(
        channel_key="nl_viaplay",
        broadcaster_name="Viaplay Sport NL",
        territories=("NL",),
        competitions=(PREMIER_LEAGUE, BUNDESLIGA, BUNDESLIGA_2, CHAMPIONSHIP),
        language="nl",
        priority=10,
        youtube_channel_id="UCkqAhR6fh7oH_m2PxRh8B2A",
        youtube_handle="@ViaplaySportNederland",
    ),
    HighlightChannel(
        channel_key="nl_ziggo_sport",
        broadcaster_name="Ziggo Sport",
        territories=("NL",),
        competitions=(*UEFA_CUPS, LALIGA, SERIE_A, LIGUE_1, BELGIAN_PRO_LEAGUE, LIGA_PORTUGAL),
        language="nl",
        priority=10,
        youtube_channel_id="UCueOZEvMffxjJyVO1fGiJNQ",
        youtube_handle="@ZiggoSport",
    ),
    # --- Belgium (BE) ---
    HighlightChannel(
        channel_key="be_pro_league",
        broadcaster_name="Pro League",
        territories=("BE", "GLOBAL"),
        competitions=(BELGIAN_PRO_LEAGUE, BELGIAN_CHALLENGER),
        language="fr",
        priority=10,
        youtube_channel_id="UCZYeLruZnUvYvO6QRTiy88Q",
        youtube_handle="@ProLeague",
    ),
    # --- Poland (PL) ---
    HighlightChannel(
        channel_key="pl_canal_plus",
        broadcaster_name="CANAL+ SPORT Polska",
        territories=("PL",),
        competitions=(PREMIER_LEAGUE, LALIGA, CHAMPIONS_LEAGUE),
        language="pl",
        priority=10,
        youtube_channel_id="UCTVB8m2FcbwBsi6DHsGSuVw",
        youtube_handle="@CANALPLUSSPORTPL",
    ),
    HighlightChannel(
        channel_key="pl_eleven_sports",
        broadcaster_name="ELEVEN SPORTS PL",
        territories=("PL",),
        competitions=(LALIGA, SERIE_A, BUNDESLIGA, LIGUE_1, LIGA_PORTUGAL, BELGIAN_PRO_LEAGUE),
        language="pl",
        priority=12,
        youtube_channel_id="UCzLMJvMZmfeKyPRjIOS3bww",
        youtube_handle="@ELEVENSPORTSPL",
    ),
    HighlightChannel(
        channel_key="pl_polsat_sport",
        broadcaster_name="Polsat Sport",
        territories=("PL",),
        competitions=(EUROPA_LEAGUE, CONFERENCE_LEAGUE, EREDIVISIE, SCOTTISH_PREMIERSHIP),
        language="pl",
        priority=12,
        youtube_channel_id="UCEwSN6jGhHB2GCTnEGmjIPA",
        youtube_handle="@PolsatSport",
    ),
    # --- Sweden / Nordics (SE) ---
    HighlightChannel(
        channel_key="se_viaplay",
        broadcaster_name="Viaplay Sport Sverige",
        territories=("SE",),
        competitions=(PREMIER_LEAGUE, BUNDESLIGA, CHAMPIONS_LEAGUE, LIGUE_1, EREDIVISIE),
        language="sv",
        priority=10,
        youtube_channel_id="UCAxRH-aLSWtQ_kmI0drOSIQ",
        youtube_handle="@ViaplaySportSverige",
    ),
    # --- Turkey (TR) ---
    HighlightChannel(
        channel_key="tr_bein_sports",
        broadcaster_name="beIN SPORTS Türkiye",
        territories=("TR",),
        competitions=(SUPER_LIG, PREMIER_LEAGUE, LIGUE_1, BUNDESLIGA),
        language="tr",
        priority=10,
        youtube_channel_id="UCPe9vNjHF1kEExT5kHwc7aw",
        youtube_handle="@beINSPORTSTurkiye",
    ),
    HighlightChannel(
        channel_key="tr_trt_spor",
        broadcaster_name="TRT SPOR",
        territories=("TR",),
        competitions=(*UEFA_CUPS,),
        language="tr",
        priority=12,
        youtube_channel_id="UCfYNqluOf8EbQkL44otydMw",
        youtube_handle="@trtspor",
    ),
    HighlightChannel(
        channel_key="tr_s_sport",
        broadcaster_name="S Sport",
        territories=("TR",),
        competitions=(LALIGA, SERIE_A),
        language="tr",
        priority=12,
        youtube_channel_id="UCpdSUUHlxMjO0c5824FGcsA",
        youtube_handle="@SSport",
    ),
    # --- Brazil (BR) ---
    HighlightChannel(
        channel_key="br_getv",
        broadcaster_name="ge tv",
        territories=("BR",),
        competitions=(BRASILEIRAO,),
        language="pt",
        priority=10,
        youtube_channel_id="UCgCKagVhzGnZcuP9bSMgMCg",
        youtube_handle="@getv",
    ),
    HighlightChannel(
        channel_key="br_tnt_sports",
        broadcaster_name="TNT Sports Brasil",
        territories=("BR",),
        competitions=(CHAMPIONS_LEAGUE,),
        language="pt",
        priority=10,
        youtube_channel_id="UCs-6sCz2LJm1PrWQN4ErsPw",
        youtube_handle="@TNTSportsBR",
    ),
    HighlightChannel(
        channel_key="br_espn",
        broadcaster_name="ESPN Brasil",
        territories=("BR",),
        competitions=(PREMIER_LEAGUE, LALIGA, SERIE_A, LIGUE_1, LIGA_PORTUGAL, EREDIVISIE, BELGIAN_PRO_LEAGUE, EUROPA_LEAGUE, CONFERENCE_LEAGUE, ARGENTINA_LIGA),
        language="pt",
        priority=10,
        youtube_channel_id="UCw5-xj3AKqEizC7MvHaIPqA",
        youtube_handle="@espnbrasil",
    ),
    HighlightChannel(
        channel_key="br_cazetv",
        broadcaster_name="CazéTV",
        territories=("BR",),
        competitions=(BRASILEIRAO, LIGUE_1, BUNDESLIGA, EUROPA_LEAGUE, CONFERENCE_LEAGUE, WORLD_CUP),
        language="pt",
        priority=12,
        youtube_channel_id="UCZiYbVptd3PVPf4f6eR6UaQ",
        youtube_handle="@CazeTV",
    ),
    HighlightChannel(
        channel_key="br_canal_goat",
        broadcaster_name="Canal GOAT",
        territories=("BR",),
        competitions=(BUNDESLIGA, SAUDI_PRO_LEAGUE, EREDIVISIE),
        language="pt",
        priority=15,
        youtube_channel_id="UC_oToDrJ6uca7d1dFVBmLtg",
        youtube_handle="@canalgoatbr",
    ),
    # --- Mexico & Central America ---
    HighlightChannel(
        channel_key="mx_tnt_sports",
        broadcaster_name="TNT Sports México",
        territories=MX_CAM_ZONE,
        competitions=(PREMIER_LEAGUE, CHAMPIONS_LEAGUE),
        language="es",
        priority=10,
        youtube_channel_id="UCPZOI6QrL73FQXoZEqgvOFA",
        youtube_handle="@TNTSportsMex",
    ),
    HighlightChannel(
        channel_key="mx_tudn",
        broadcaster_name="TUDN México",
        territories=MX_CAM_ZONE,
        competitions=(LIGA_MX, EUROPA_LEAGUE, CONFERENCE_LEAGUE, WORLD_CUP),
        language="es",
        priority=12,
        youtube_channel_id="UCTIyEyDNHPrwVFPhpi5dm0A",
        youtube_handle="@TUDNMexico",
    ),
    # --- South America (Spanish-speaking) ---
    HighlightChannel(
        channel_key="latam_espn_fans",
        broadcaster_name="ESPN Fans",
        territories=LATAM_SOUTH_ZONE,
        competitions=(PREMIER_LEAGUE, LALIGA, SERIE_A, BUNDESLIGA, LIGUE_1, EREDIVISIE, *UEFA_CUPS, ARGENTINA_LIGA),
        language="es",
        priority=10,
        youtube_channel_id="UCFmMw7yTuLTCuMhpZD5dVsg",
        youtube_handle="@ESPNFans",
    ),
    # --- Australia (AU) ---
    HighlightChannel(
        channel_key="au_bein_sports",
        broadcaster_name="beIN SPORTS Australia",
        territories=("AU",),
        competitions=(LALIGA, SERIE_A, BUNDESLIGA, LIGUE_1, SUPER_LIG, CHAMPIONSHIP, SCOTTISH_PREMIERSHIP, LIGA_PORTUGAL),
        language="en",
        priority=10,
        youtube_channel_id="UCsY7UM8d2sGHhWP_nj7WYjQ",
        youtube_handle="@beINSPORTSAustralia",
    ),
    HighlightChannel(
        channel_key="au_stan_sport",
        broadcaster_name="Stan Sport",
        territories=("AU",),
        competitions=(*UEFA_CUPS, PREMIER_LEAGUE),
        language="en",
        priority=10,
        youtube_channel_id="UCNAMd7uZy8Y1ArZ58ZwXAjw",
        youtube_handle="@StanSportAU",
    ),
    # --- India & South Asia ---
    HighlightChannel(
        channel_key="in_sony_sports",
        broadcaster_name="Sony Sports Network",
        territories=SOUTH_ASIA_ZONE,
        competitions=(*UEFA_CUPS, BUNDESLIGA),
        language="en",
        priority=10,
        youtube_channel_id="UC_WKb6N9iTGc77hxwXLDrbA",
        youtube_handle="@SonySportsNetwork",
    ),
    # --- Southeast & East Asia ---
    HighlightChannel(
        channel_key="asia_bein_sports",
        broadcaster_name="beIN SPORTS Asia",
        territories=SEA_ASIA_ZONE,
        competitions=(*UEFA_CUPS, LALIGA, BUNDESLIGA, SERIE_A, LIGUE_1),
        language="en",
        priority=10,
        youtube_channel_id="UCYtNSrfGdXooZYu_hkq18_w",
        youtube_handle="@beINSPORTSAsia",
    ),
    # --- Sub-Saharan Africa ---
    HighlightChannel(
        channel_key="af_supersport",
        broadcaster_name="SuperSport",
        territories=AFRICA_SS_ZONE,
        competitions=(PREMIER_LEAGUE, LALIGA, SERIE_A, *UEFA_CUPS),
        language="en",
        priority=10,
        youtube_channel_id="UCZH6G3Z5XINU6r92QN1l5Lw",
        youtube_handle="@SuperSport",
    ),
    # --- Japan (JP) ---
    HighlightChannel(
        channel_key="jp_unext",
        broadcaster_name="U-NEXT フットボール",
        territories=("JP",),
        competitions=(PREMIER_LEAGUE, LALIGA),
        language="ja",
        priority=10,
        youtube_channel_id="UCMjvvElkdLRTgcTKklAUkSw",
        youtube_handle="@UNEXT_football",
    ),
    HighlightChannel(
        channel_key="jp_wowow",
        broadcaster_name="WOWOWサッカー",
        territories=("JP",),
        competitions=(*UEFA_CUPS,),
        language="ja",
        priority=10,
        youtube_channel_id="UCJQj2lbG_3w8UrncJd7JZXw",
        youtube_handle="@WOWOWSOCCER",
    ),
    HighlightChannel(
        channel_key="jp_dazn",
        broadcaster_name="DAZN Japan",
        territories=("JP",),
        competitions=(SERIE_A, LIGUE_1, LIGA_PORTUGAL, BELGIAN_PRO_LEAGUE),
        language="ja",
        priority=10,
        youtube_channel_id="UCoFLB_Gw_AoxUuuzKjXrc_Q",
        youtube_handle="@DAZNJapan",
    ),
    HighlightChannel(
        channel_key="jp_abema",
        broadcaster_name="ABEMA サッカー",
        territories=("JP",),
        competitions=(BUNDESLIGA, PREMIER_LEAGUE, WORLD_CUP),
        language="ja",
        priority=12,
        youtube_channel_id="UCVjvtweGM-Kak2D53AvfNOA",
        youtube_handle="@abema_soccer",
    ),
    # --- South Korea (KR) ---
    HighlightChannel(
        channel_key="kr_spotv",
        broadcaster_name="SPOTV",
        territories=("KR",),
        competitions=(PREMIER_LEAGUE, SERIE_A, *UEFA_CUPS),
        language="ko",
        priority=10,
        youtube_channel_id="UCtm_QoN2SIxwCE-59shX7Qg",
        youtube_handle="@SPOTV",
    ),
    HighlightChannel(
        channel_key="kr_coupang_play",
        broadcaster_name="쿠팡플레이 스포츠",
        territories=("KR",),
        competitions=(LALIGA, BUNDESLIGA, LIGUE_1, EREDIVISIE),
        language="ko",
        priority=10,
        youtube_channel_id="UCnBht7BrOx-A328KFXgysqQ",
        youtube_handle="@CoupangPlaySports",
    ),
    # --- Middle East & North Africa (MENA - 23 countries) ---
    HighlightChannel(
        channel_key="mena_bein_sports",
        broadcaster_name="beIN SPORTS",
        territories=MENA_ZONE,
        competitions=(PREMIER_LEAGUE, LALIGA, SERIE_A, BUNDESLIGA, LIGUE_1, *UEFA_CUPS, SUPER_LIG),
        language="ar",
        priority=10,
        youtube_channel_id="UCJUCcJUeh0Cz2xyKwkw5Q1w",
        youtube_handle="@beINSPORTS",
    ),
    # --- Ukraine (UA) ---
    HighlightChannel(
        channel_key="ua_setanta",
        broadcaster_name="Setanta Sports Ukraine",
        territories=("UA",),
        competitions=(PREMIER_LEAGUE, BUNDESLIGA, SCOTTISH_PREMIERSHIP, BELGIAN_PRO_LEAGUE),
        language="uk",
        priority=10,
        youtube_channel_id="UC-M4dS7_cd-k5ZGr-8rHi0g",
        youtube_handle="@SetantaSports",
    ),
    # --- Russia (RU - VK Video; activates automatically when V2_VK_API_TOKEN is set) ---
    HighlightChannel(
        channel_key="ru_okko_vk",
        broadcaster_name="Okko Спорт",
        territories=("RU",),
        competitions=(*UEFA_CUPS, BUNDESLIGA, LIGUE_1),
        language="ru",
        priority=10,
        platform="vkvideo",
        platform_channel_id="-64854490:55588339",
    ),
    HighlightChannel(
        channel_key="ru_matchtv_vk",
        broadcaster_name="Матч ТВ",
        territories=("RU",),
        competitions=(LALIGA, SERIE_A),
        language="ru",
        priority=10,
        platform="vkvideo",
        platform_channel_id="-101982925",
    ),
    # --- China (CN - Partner feeds; activates automatically when V2_CHINA_HIGHLIGHTS_API_KEY is set) ---
    HighlightChannel(
        channel_key="cn_migu",
        broadcaster_name="咪咕视频",
        territories=("CN",),
        competitions=(PREMIER_LEAGUE, LALIGA, SERIE_A, BUNDESLIGA, LIGUE_1),
        language="zh",
        priority=10,
        platform="external",
        platform_channel_id="migu:football",
    ),
    HighlightChannel(
        channel_key="cn_iqiyi",
        broadcaster_name="爱奇艺体育",
        territories=("CN",),
        competitions=(*UEFA_CUPS,),
        language="zh",
        priority=10,
        platform="external",
        platform_channel_id="iqiyi:uefa",
    ),
    # --- International / Official League Channels (GLOBAL fallback when not geo-blocked) ---
    HighlightChannel(
        channel_key="global_dazn_football",
        broadcaster_name="DAZN Football",
        territories=("GLOBAL",),
        competitions=(SERIE_A, LALIGA, BUNDESLIGA, LIGUE_1, CHAMPIONS_LEAGUE),
        language="en",
        priority=80,
        youtube_channel_id="UCSZ21xyG8w_33KriMM69IxQ",
        youtube_handle="@DAZNFootball",
    ),
    HighlightChannel(
        channel_key="global_ligue1",
        broadcaster_name="Ligue 1",
        territories=("GLOBAL",),
        competitions=(LIGUE_1,),
        language="fr",
        priority=90,
        youtube_channel_id="UCQsH5XtIc9hONE1BQjucM0g",
        youtube_handle="@Ligue1",
    ),
    HighlightChannel(
        channel_key="global_premier_league",
        broadcaster_name="Premier League",
        territories=("GLOBAL",),
        competitions=(PREMIER_LEAGUE,),
        language="en",
        priority=90,
        youtube_channel_id="UCG5qGWdu8nIRZqJ_GgDwQ-w",
        youtube_handle="@premierleague",
    ),
    HighlightChannel(
        channel_key="global_laliga",
        broadcaster_name="LALIGA",
        territories=("GLOBAL",),
        competitions=(LALIGA, LALIGA_2),
        language="es",
        priority=90,
        youtube_channel_id="UCTv-XvfzLX3i4IGWAm4sbmA",
        youtube_handle="@LaLiga",
    ),
    HighlightChannel(
        channel_key="global_serie_a",
        broadcaster_name="Serie A",
        territories=("GLOBAL",),
        competitions=(SERIE_A,),
        language="it",
        priority=90,
        youtube_channel_id="UCBJeMCIeLQos7wacox4hmLQ",
        youtube_handle="@seriea",
    ),
    HighlightChannel(
        channel_key="global_bundesliga",
        broadcaster_name="Bundesliga",
        territories=("GLOBAL",),
        competitions=(BUNDESLIGA, BUNDESLIGA_2),
        language="en",
        priority=90,
        youtube_channel_id="UC6UL29enLNe4mqwTfAyeNuw",
        youtube_handle="@bundesliga",
    ),
    HighlightChannel(
        channel_key="global_uefa",
        broadcaster_name="UEFA",
        territories=("GLOBAL",),
        competitions=UEFA_CUPS,
        language="en",
        priority=90,
        youtube_channel_id="UCyGa1YEx9ST66rYrJTGIKOw",
        youtube_handle="@UEFA",
    ),
    HighlightChannel(
        channel_key="global_mls",
        broadcaster_name="Major League Soccer",
        territories=("GLOBAL",),
        competitions=(MLS,),
        language="en",
        priority=90,
        youtube_channel_id="UCSZbXT5TLLW_i-5W8FZpFsg",
        youtube_handle="@MLS",
    ),
    HighlightChannel(
        channel_key="global_saudi_pro_league",
        broadcaster_name="Saudi Pro League",
        territories=("GLOBAL",),
        competitions=(SAUDI_PRO_LEAGUE,),
        language="en",
        priority=90,
        youtube_channel_id="UCqXAWrjSgLb0EPa_icPt-pw",
        youtube_handle="@saudiproleague",
    ),
    HighlightChannel(
        channel_key="global_fanatiz",
        broadcaster_name="Fanatiz",
        territories=("GLOBAL",),
        competitions=(ARGENTINA_LIGA, BRASILEIRAO),
        language="es",
        priority=85,
        youtube_channel_id="UCvEJrtUk0C2wh3P-9DOdblA",
        youtube_handle="@Fanatiz",
    ),
    HighlightChannel(
        channel_key="global_spfl",
        broadcaster_name="SPFL",
        territories=("GLOBAL",),
        competitions=(SCOTTISH_PREMIERSHIP,),
        language="en",
        priority=90,
        youtube_channel_id="UCakRszbIjjGYtFrDPeg5Ieg",
        youtube_handle="@spflofficial",
    ),
)

CHANNELS_BY_KEY: dict[str, HighlightChannel] = {c.channel_key: c for c in CATALOG}
COVERED_COMPETITIONS: frozenset[str] = frozenset(comp for c in CATALOG for comp in c.competitions)
