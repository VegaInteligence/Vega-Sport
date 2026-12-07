"""Official YouTube match highlights collector and strict matcher for finished matches.

Runs as a lightweight periodic step in WorkerTask (EVERY = 30 minutes, skipped entirely when
no recent finished match lacks highlights in its covered competitions). Supports YouTube Data
API v3 (`V2_YOUTUBE_API_KEY`, using 1-unit `playlistItems.list` + batched 1-unit `videos.list`
so duration, embeddability, and geo-restrictions are exact) with seamless fallback to YouTube's
public Atom RSS feeds (`feeds/videos.xml?channel_id=...`) when no API key is configured or
daily quota is temporarily exhausted.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
import re
import time
import unicodedata
from urllib.parse import urlencode
import xml.etree.ElementTree as ET

from .highlights_aliases import NON_LATIN_CLUB_ALIASES
from .highlights_catalog import CATALOG, COVERED_COMPETITIONS, HighlightChannel
from .sources import SourceError

YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"
YOUTUBE_RSS_URL = "https://www.youtube.com/feeds/videos.xml"
VK_API_BASE = "https://api.vk.com/method"
VK_API_VERSION = "5.199"
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
NON_YT_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{3,128}$")
CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
ISO2_RE = re.compile(r"^[A-Z]{2}$")
DURATION_RE = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")
_NON_LATIN_SCRIPT_RE = re.compile(r"[\u0400-\u04FF\u0600-\u06FF\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7AF]")
_CJK_OR_HANGUL_RE = re.compile(r"[\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7AF]")
_ARABIC_RE = re.compile(r"[\u0600-\u06FF]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04FF]")
_ARABIC_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")
_ARABIC_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ة": "ه", "ى": "ي", "ё": "е", "Ё": "е"})

EVERY = timedelta(minutes=30)
LOOKBACK = timedelta(days=7)
MIN_PUBLISH_AFTER_KICKOFF = timedelta(minutes=80)
MAX_PUBLISH_AFTER_KICKOFF = timedelta(days=7)
CHANNEL_RECHECK_MIN = timedelta(minutes=25)
CHANNEL_RECHECK_STALE = timedelta(hours=6)
RECENT_FIXTURE_WINDOW = timedelta(hours=24)
DEFAULT_REFRESH_BUDGET_SECONDS = 90.0
MIN_DURATION_SECONDS = 75
MAX_DURATION_SECONDS = 2400

_ATOM_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}

_TRANSLITERATE = str.maketrans({
    "ø": "o", "Ø": "O",
    "æ": "ae", "Æ": "AE",
    "œ": "oe", "Œ": "OE",
    "ß": "ss", "ẞ": "SS",
    "đ": "d", "Đ": "D",
    "ł": "l", "Ł": "L",
    "ð": "d", "Ð": "D",
    "þ": "th", "Þ": "TH",
    "ı": "i", "İ": "I",
    "ş": "s", "Ş": "S",
    "ğ": "g", "Ğ": "G",
    "ç": "c", "Ç": "C",
    "ü": "u", "Ü": "U",
    "ö": "o", "Ö": "O",
    "ä": "a", "Ä": "A",
})

_REJECT_CATEGORY_RE = re.compile(
    r"\b("
    r"women|women's|womens|feminin\w*|femenin\w*|femminil\w*|frauen|vrouwen|dames|"
    r"uwcl|arkema|wsl|nwsl|liga\s+f|serie\s+a\s+femminile|"
    r"u[\s-]?1[56789]|u[\s-]?2[0123]|sub[\s-]?1[79]|sub[\s-]?2[013]|youth\s+league|primavera|castilla|"
    r"barca\s+atletic|b\s+team|reserves?|"
    r"esports?|e[\s-]?sports?|ea\s*fc|eafc|fc\s*2[4567]|fifa\s*2[34567]|efootball|"
    r"nba|nfl|nhl|mlb|formula\s*1|f1\b|motogp|ufc|boxing|tennis|rugby|top\s*14|"
    r"handball|basketball|basket\b|betclic\s+elite|euroleague|pro\s+a|volleyball|pga\s+tour|golf|wwe|mma|cyclisme|padel"
    r")\b",
    re.IGNORECASE,
)

_REJECT_FORMAT_RE = re.compile(
    r"\b("
    r"full\s+match|match\s+complet|partido\s+completo|partita\s+intera|ganzes\s+spiel|volledige\s+wedstrijd|"
    r"live\s+stream|en\s+direct|en\s+vivo|in\s+diretta|watchalong|watch\s+along|"
    r"press\s+conference|conference\s+de\s+presse|rueda\s+de\s+prensa|conferenza\s+stampa|pressekonferenz|"
    r"preview|avant\s+match|previa|vorschau|voorbeschouwing|"
    r"podcast|debrief|post\s+match\s+show|post\s+match\s+reaction|reacts\b|reaction\b|reactions\b|"
    r"interview|entretien|entrevista|intervista|training|entrainement|entrenamiento|"
    r"top\s+\d+|best\s+goals|all\s+goals\s+of|tous\s+les\s+buts|tutti\s+i\s+gol|todos\s+os\s+golos|alle\s+doelpunten|"
    r"compilation|skills\s+and\s+goals|goal\s+of\s+the\s+week"
    r")\b",
    re.IGNORECASE,
)

_HIGHLIGHT_TITLE_RE = re.compile(
    r"\b("
    r"resume|resumes|temps\s+forts|highlights?|extended\s+highlights?|mini\s+match|"
    r"resumen|resumenes|sintesi|zusammenfassung|spielbericht|samenvatting|"
    r"resumo|resumos|melhores\s+momentos|ozet|ozeti|mac\s+ozeti|"
    r"skrot|skroty|skrot\s+meczu|hojdpunkter|hoydepunkter"
    r")\b",
    re.IGNORECASE,
)

_HIGHLIGHT_TITLE_UNICODE_RE = re.compile(
    r"(ハイライト|ダイジェスト|하이라이트|ملخص|اهداف|обзор|огляд|хайлайт|лучшие моменты|найкращі моменти|集锦|精华)",
    re.IGNORECASE,
)

_REJECT_UNICODE_RE = re.compile(
    r"(女子|レディース|여자|سيدات|женск|жіноч|会見|記者会見|切り抜き|인터뷰|مؤتمر صحفي|пресс конференц|"
    r"フルマッチ|풀매치|المباراة الكاملة|полный матч|nba|nfl|nhl|f1|кхл|теннис|бокс|баскетбол|хоккей)",
    re.IGNORECASE,
)

_EXTENDED_RE = re.compile(
    r"(\b(?:extended|resume\s+long|long\s+format|version\s+longue|estesi|ausfuhrlich)\b|ロングハイライト|풀하이라이트|ملخص مطول)",
    re.IGNORECASE,
)
_MATCHDAY_CUE_RE = re.compile(
    r"(\b(?:\d+\.?\s*spieltag|matchday\s+\d+|week\s+\d+|md\d+|giornata|jornada|journee|serie\s+a\s+enilive)\b|第\d+節|\d+r\b|الجوله|тур\b)",
    re.IGNORECASE,
)
_QUOTE_INTERVIEW_RE = re.compile(r'["“”«»]')
_SHORT_TAG_RE = re.compile(r"(?:^|\s)#shorts?\b", re.IGNORECASE)
_MATCHUP_SEP_RE = re.compile(r"\s+(?:vs?\.?|x)\s+|\s*[-–—|/×対]\s*", re.IGNORECASE)
_SCORE_RE = re.compile(r"(?<![A-Za-z0-9/])(\d{1,2})\s*[-–—:]\s*(\d{1,2})(?![A-Za-z0-9/])")
_SEASON_PAIR_RE = re.compile(r"^(?:19|20)?(\d{2})\s*[-–—/]\s*(\d{2})$")
_FORMATION_RE = re.compile(r"\b\d-\d-\d(?:-\d)?\b")
_CALENDAR_DATE_RE = re.compile(
    r"\b(?:(?:19|20)\d{2}[-–—/.]\d{1,2}[-–—/.]\d{1,2}|\d{1,2}[-–—/.]\d{1,2}[-–—/.](?:19|20)?\d{2})\b"
)

_STRIP_PREFIX_RE = re.compile(
    r"^(?:fc|cf|sc|ac|as|afc|ogc|rc|rcd|ud|cd|sd|sv|vfb|vfl|tsg|rb|ss|ssc|us|aj|ca|se|cr|ec|fk|sk|nk|gnk|pae|gd|bv|sl|cs|"
    r"1\.\s*fc|1\.\s*fsv|1\.\s*sv|1\.\s*|sv\s+07|club\s+foot|club|reial\s+club\s+deportiu|real\s+club\s+deportivo|"
    r"real\s+club|club\s+deportivo|racing\s+club\s+de|racing\s+club|olympique\s+de|olympique|stade|"
    r"sporting\s+cp|futbol\s+club|football\s+club|asociacion\s+deportiva|"
    r"union\s+deportiva|societa\s+sportiva|calcio|association\s+jeunesse|esperance\s+sportive)\s+",
    re.IGNORECASE,
)
_STRIP_SUFFIX_RE = re.compile(
    r"\s+(?:fc|cf|sc|ac|as|afc|bc|sv|fk|sk|cp|cfc|ud|cd|sd|sad|s\.a\.d\.|b\.v\.|calcio|united\s+fc|football\s+club|"
    r"balompie|bergamasca|de\s+futbol|de\s+madrid|de\s+barcelona|cote\s+d'?azur|aube\s+champagne|"
    r"sporting\s+club\s+de\s+l'?ouest|praia|funchal|milano|1846|1893|1899|1900|1904|1907|1909|1910|1913|29|04|05|07|09|96|98)$",
    re.IGNORECASE,
)

# Generic words that must never stand alone as a team alias.
_AMBIGUOUS_ALIASES = frozenset({
    "real", "united", "city", "fc", "cf", "sc", "ac", "as", "rc", "cd", "ud", "sd", "sv",
    "club", "de", "la", "le", "les", "du", "des", "el", "los", "las", "san", "saint", "st",
    "sport", "sports", "football", "calcio", "olympique", "stade", "union", "racing", "dynamo",
    "sparta", "rapid", "red", "white", "blue", "green", "royal", "national", "west", "east",
    "north", "south", "new", "old", "big", "top", "pro", "first", "second", "super", "liga",
    "league", "cup", "paris", "madrid", "manchester", "london", "lisbon", "bristol",
    "sheffield", "glasgow", "istanbul", "athens", "moscow", "vienna", "zurich", "prague",
})
# Country names must never be derived as stripped club aliases (e.g. 'Sporting Clube de Portugal'
# -> 'portugal'), but remain valid when the fixture's actual team IS that national team (World Cup).
_COUNTRY_NAMES = frozenset({
    "portugal", "spain", "espana", "espagne", "france", "england", "angleterre",
    "italy", "italia", "italie", "germany", "allemagne", "deutschland",
    "brazil", "brasil", "bresil", "argentina", "argentine", "netherlands", "holland", "pays bas",
    "belgium", "belgique", "belgie", "morocco", "maroc", "japan", "japon", "mexico", "mexique",
})

# High-frequency broadcaster shorthands (normalized canonical key -> extra normalized aliases).
_CLUB_SHORTHANDS: dict[str, tuple[str, ...]] = {
    "paris saint germain": ("psg", "paris sg"),
    "olympique de marseille": ("om", "marseille"),
    "olympique lyonnais": ("ol", "lyon"),
    "as monaco": ("monaco", "asm"),
    "losc lille": ("losc", "lille"),
    "lille": ("losc",),
    "lille osc": ("losc", "lille"),
    "rc lens": ("lens", "rcl"),
    "racing club de lens": ("lens", "rc lens", "rcl"),
    "stade rennais": ("rennes", "srfc", "stade rennais"),
    "stade brestois": ("brest", "sb29", "stade brestois"),
    "stade brestois 29": ("brest", "sb29", "stade brestois"),
    "rc strasbourg alsace": ("strasbourg", "rcsa"),
    "rc strasbourg": ("strasbourg", "rcsa"),
    "ogc nice": ("nice", "ogcn"),
    "ogc nice cote d azur": ("nice", "ogc nice", "ogcn"),
    "fc nantes": ("nantes", "fcn"),
    "toulouse": ("tfc", "tefece"),
    "stade de reims": ("reims",),
    "montpellier": ("mhsc",),
    "as saint etienne": ("asse", "saint etienne", "st etienne"),
    "aj auxerre": ("auxerre", "aja"),
    "association jeunesse auxerroise": ("auxerre", "aj auxerre", "aja"),
    "esperance sportive troyes aube champagne": ("troyes", "estac troyes", "estac"),
    "le havre": ("hac", "le havre"),
    "angers": ("sco", "angers sco"),
    "angers sporting club de l ouest": ("angers", "angers sco", "sco"),
    "fc barcelona": ("barca", "barcelona", "barcelone", "fcb"),
    "barcelona": ("barca", "barcelone"),
    "real madrid": ("real madrid",),
    "club atletico de madrid": ("atletico de madrid", "atletico madrid", "atletico", "atleti"),
    "atletico de madrid": ("atletico madrid", "atletico", "atleti"),
    "atletico madrid": ("atletico", "atleti"),
    "athletic club": ("athletic bilbao", "athletic", "bilbao"),
    "athletic bilbao": ("athletic club", "athletic", "bilbao"),
    "real sociedad": ("real sociedad", "la real"),
    "real sociedad de futbol": ("real sociedad", "la real"),
    "real betis": ("betis", "real betis"),
    "real betis balompie": ("betis", "real betis"),
    "celta de vigo": ("celta vigo", "celta"),
    "real club celta de vigo": ("celta vigo", "celta"),
    "celta vigo": ("celta",),
    "rayo vallecano": ("rayo",),
    "rayo vallecano de madrid": ("rayo vallecano", "rayo"),
    "villarreal": ("villarreal",),
    "sevilla": ("sevilla", "seville"),
    "valencia": ("valencia", "valence"),
    "girona": ("girona", "gerone"),
    "mallorca": ("mallorca", "majorque"),
    "espanyol": ("espanyol", "espanyol barcelona"),
    "reial club deportiu espanyol de barcelona": ("espanyol", "rcd espanyol"),
    "deportivo alaves": ("alaves",),
    "rc deportivo de a coruna": ("deportivo", "deportivo la coruna", "depor", "la coruna"),
    "real racing club": ("racing santander", "racing club"),
    "manchester united": ("man utd", "man united", "man u", "mufc"),
    "manchester city": ("man city", "mcfc"),
    "tottenham hotspur": ("spurs", "tottenham"),
    "wolverhampton wanderers": ("wolves", "wolverhampton"),
    "wolverhampton": ("wolves",),
    "nottingham forest": ("nottm forest", "nott m forest", "forest"),
    "brighton hove albion": ("brighton",),
    "brighton and hove albion": ("brighton",),
    "west ham united": ("west ham",),
    "newcastle united": ("newcastle",),
    "crystal palace": ("palace", "crystal palace"),
    "aston villa": ("villa", "aston villa"),
    "leicester city": ("leicester",),
    "ipswich town": ("ipswich",),
    "leeds united": ("leeds",),
    "coventry city": ("coventry",),
    "hull city": ("hull", "hull city"),
    "sunderland": ("sunderland",),
    "afc bournemouth": ("bournemouth",),
    "internazionale": ("inter", "inter milan", "inter milano"),
    "fc internazionale milano": ("inter", "inter milan", "internazionale"),
    "inter": ("inter milan", "internazionale"),
    "inter milan": ("inter", "internazionale"),
    "ac milan": ("milan", "ac milan"),
    "parma": ("parma", "parme"),
    "parma calcio 1913": ("parma", "parme"),
    "bologna": ("bologna", "bologne"),
    "como": ("como", "come"),
    "genoa": ("genoa", "genes"),
    "torino": ("torino", "turin"),
    "juventus": ("juve", "juventus", "juventus turin"),
    "ssc napoli": ("napoli", "naples"),
    "napoli": ("naples",),
    "as roma": ("roma", "rome"),
    "roma": ("roma", "rome"),
    "ss lazio": ("lazio", "lazio rom", "lazio rome"),
    "lazio": ("lazio", "lazio rom", "lazio rome"),
    "atalanta": ("atalanta", "atalanta bergamo", "atalanta bergame"),
    "atalanta bergamasca calcio": ("atalanta", "atalanta bergamo", "atalanta bergame"),
    "fiorentina": ("fiorentina", "viola"),
    "hellas verona": ("verona", "verone"),
    "venezia": ("venezia", "venise"),
    "fc bayern munchen": ("bayern", "bayern munich", "bayern munchen"),
    "bayern munich": ("bayern", "bayern munchen"),
    "bayern munchen": ("bayern", "bayern munich"),
    "borussia dortmund": ("dortmund", "bvb"),
    "bv borussia 09 dortmund": ("borussia dortmund", "dortmund", "bvb"),
    "bayer 04 leverkusen": ("leverkusen", "bayer leverkusen"),
    "bayer leverkusen": ("leverkusen",),
    "rb leipzig": ("leipzig", "rb leipzig"),
    "rasenballsport leipzig": ("rb leipzig", "leipzig"),
    "eintracht frankfurt": ("frankfurt", "francfort", "eintracht"),
    "borussia monchengladbach": ("gladbach", "m gladbach", "monchengladbach", "bmg"),
    "borussia vfl monchengladbach": ("gladbach", "m gladbach", "monchengladbach", "bmg"),
    "vfb stuttgart": ("stuttgart",),
    "vfb stuttgart 1893": ("stuttgart", "vfb stuttgart"),
    "hamburger sv": ("hsv", "hamburg", "hambourg", "hamburger sv"),
    "sc freiburg": ("freiburg", "fribourg"),
    "freiburg": ("freiburg", "fribourg"),
    "vfl wolfsburg": ("wolfsburg", "wolfsbourg"),
    "werder bremen": ("bremen", "werder", "breme"),
    "sv werder bremen": ("werder bremen", "bremen", "werder", "breme"),
    "tsg 1899 hoffenheim": ("hoffenheim", "tsg hoffenheim"),
    "tsg hoffenheim": ("hoffenheim",),
    "1 fsv mainz 05": ("mainz", "mainz 05", "mayence"),
    "mainz 05": ("mainz", "mayence"),
    "fc augsburg": ("augsburg", "augsbourg"),
    "augsburg": ("augsburg", "augsbourg"),
    "fc st pauli": ("st pauli", "sankt pauli"),
    "1 fc union berlin": ("union berlin",),
    "1 fc heidenheim": ("heidenheim",),
    "1 fc koln": ("koln", "cologne", "fc koln"),
    "fc schalke 04": ("schalke", "schalke 04"),
    "sporting cp": ("sporting", "sporting lisbon", "sporting lisbonne"),
    "sporting clube de portugal": ("sporting", "sporting cp", "sporting portugal"),
    "sl benfica": ("benfica",),
    "fc porto": ("porto",),
    "sc braga": ("braga",),
    "sporting braga": ("braga", "sc braga"),
    "vitoria sc": ("vitoria guimaraes", "guimaraes"),
    "vitoria sc guimaraes": ("vitoria sc", "vitoria guimaraes", "guimaraes"),
    "club foot estrela": ("estrela", "estrela amadora"),
    "gd estoril praia": ("estoril", "estoril praia"),
    "academico de viseu": ("academico", "academico viseu"),
    "psv eindhoven": ("psv", "eindhoven"),
    "psv": ("psv eindhoven",),
    "ajax amsterdam": ("ajax",),
    "afc ajax": ("ajax",),
    "feyenoord rotterdam": ("feyenoord",),
    "az alkmaar": ("az", "alkmaar"),
    "fc twente": ("twente",),
    "fc utrecht": ("utrecht",),
    "club brugge": ("brugge", "bruges", "club bruges"),
    "rsc anderlecht": ("anderlecht",),
    "royale union saint gilloise": ("union sg", "union saint gilloise", "usg"),
    "krc genk": ("genk",),
    "kaa gent": ("gent", "gand"),
    "galatasaray": ("galatasaray", "gala"),
    "fenerbahce": ("fenerbahce", "fener"),
    "besiktas": ("besiktas",),
    "trabzonspor": ("trabzonspor",),
    "celtic": ("celtic", "celtic glasgow"),
    "rangers": ("rangers", "glasgow rangers"),
    "inter miami": ("inter miami", "miami"),
    "los angeles fc": ("lafc",),
    "la galaxy": ("galaxy", "los angeles galaxy"),
    "al hilal": ("al hilal", "alhilal"),
    "al nassr": ("al nassr", "alnassr"),
    "al ittihad": ("al ittihad", "alittihad"),
    "al ahli": ("al ahli", "alahli"),
    "flamengo": ("flamengo",),
    "palmeiras": ("palmeiras",),
    "botafogo": ("botafogo",),
    "corinthians": ("corinthians",),
    "sao paulo": ("sao paulo",),
    "river plate": ("river", "river plate"),
    "boca juniors": ("boca", "boca juniors"),
}


@dataclass(frozen=True)
class VideoCandidate:
    video_id: str
    title: str
    description: str
    published_at: datetime
    duration_seconds: int | None
    embeddable: bool
    thumbnail_url: str
    region_allowed: tuple[str, ...] | None
    region_blocked: tuple[str, ...] | None
    source: str
    is_short: bool = False
    platform: str = "youtube"
    embed_url: str | None = None
    watch_url: str | None = None


@dataclass(frozen=True)
class MatchCandidate:
    match_id: int
    competition_key: str
    kickoff_at: datetime
    home_name: str
    away_name: str
    home_score: int | None
    away_score: int | None
    home_penalty_score: int | None = None
    away_penalty_score: int | None = None
    home_aliases: tuple[str, ...] = ()
    away_aliases: tuple[str, ...] = ()
    home_unicode_aliases: tuple[str, ...] = ()
    away_unicode_aliases: tuple[str, ...] = ()


def refresh_period():
    raw = os.environ.get("V2_HIGHLIGHTS_EVERY_MINUTES")
    if not raw:
        return EVERY
    try:
        minutes = max(5, min(1440, int(float(raw))))
        return timedelta(minutes=minutes)
    except ValueError:
        return EVERY


def normalize_text(value):
    """Fold accents and punctuation into space-separated lowercase ASCII tokens."""
    if not value:
        return ""
    folded = unicodedata.normalize("NFKD", str(value).translate(_TRANSLITERATE))
    ascii_only = folded.encode("ascii", "ignore").decode("ascii").lower()
    cleaned = re.sub(r"[^a-z0-9]+", " ", ascii_only)
    return " ".join(cleaned.split())


def normalize_unicode_text(value):
    """Normalize multilingual titles (JP/KR/AR/Cyrillic/Latin) while keeping non-Latin scripts."""
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = _ARABIC_DIACRITICS_RE.sub("", text).translate(_ARABIC_FOLD)
    # Remove Japanese katakana middle dot so 'アストン・ヴィラ' and 'アストンヴィラ' match identically.
    text = text.replace("・", "").replace("･", "").lower()
    # Replace punctuation/symbols with spaces while keeping letters/digits across scripts.
    cleaned = re.sub(r"[^\w\u0400-\u04FF\u0600-\u06FF\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7AF]+", " ", text)
    return " ".join(cleaned.replace("_", " ").split())


def parse_iso8601_duration(value):
    """Parse YouTube ISO 8601 duration strings like 'PT4M32S' into seconds, or None."""
    if not isinstance(value, str):
        return None
    m = DURATION_RE.fullmatch(value.strip())
    if not m:
        return None
    hours = int(m.group(1) or 0)
    minutes = int(m.group(2) or 0)
    seconds = int(m.group(3) or 0)
    total = hours * 3600 + minutes * 60 + seconds
    return total if total > 0 else None


def _parse_iso_datetime(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _clean_regions(values):
    if not isinstance(values, (list, tuple)):
        return None
    cleaned = tuple(sorted({str(v).strip().upper() for v in values if isinstance(v, str) and ISO2_RE.fullmatch(v.strip().upper())}))
    return cleaned or None


def _safe_alias(raw, *, allow_short=False, allow_country=False):
    norm = normalize_text(raw)
    if not norm:
        return None
    if norm in _AMBIGUOUS_ALIASES:
        return None
    if not allow_country and norm in _COUNTRY_NAMES:
        return None
    if len(norm) < 2 or (not allow_short and len(norm) < 3):
        return None
    return norm


def _strip_affixes(raw):
    """Iteratively strip common club prefixes/suffixes (e.g. 'Parma Calcio 1913' -> 'Parma')."""
    cur = str(raw or "").strip()
    for _ in range(4):
        nxt = _STRIP_SUFFIX_RE.sub("", _STRIP_PREFIX_RE.sub("", cur)).strip()
        if nxt == cur or not nxt:
            break
        cur = nxt
    return cur


def team_aliases(name, extra_names=()):
    """Build deterministic normalized aliases for a club or national team."""
    aliases = set()
    primary_norm = normalize_text(name)
    is_national_team = primary_norm in _COUNTRY_NAMES
    seeds = [name, *(extra_names or ())]
    for raw in seeds:
        if not raw:
            continue
        norm = _safe_alias(raw, allow_country=is_national_team)
        if norm:
            aliases.add(norm)
        stripped = _strip_affixes(raw)
        stripped_norm = _safe_alias(stripped, allow_country=is_national_team)
        if stripped_norm:
            aliases.add(stripped_norm)
        # Check curated shorthand table on both full and iteratively stripped forms.
        for key in (normalize_text(raw), normalize_text(stripped)):
            for shorthand in _CLUB_SHORTHANDS.get(key, ()):
                cand = _safe_alias(shorthand, allow_short=True, allow_country=is_national_team)
                if cand:
                    aliases.add(cand)
            parts = key.split()
            if len(parts) >= 2:
                without_first = " ".join(parts[1:])
                for shorthand in _CLUB_SHORTHANDS.get(without_first, ()):
                    cand = _safe_alias(shorthand, allow_short=True, allow_country=is_national_team)
                    if cand:
                        aliases.add(cand)
    return tuple(sorted(aliases, key=lambda s: (-len(s), s)))


def non_latin_team_aliases(name, extra_names=()):
    """Return normalized non-Latin aliases (JP/KR/AR/Cyrillic) for a club from curated mappings."""
    aliases = set()
    seeds = [name, *(extra_names or ())]
    for raw in seeds:
        if not raw:
            continue
        stripped = _strip_affixes(raw)
        for key in (normalize_text(raw), normalize_text(stripped)):
            for alias in NON_LATIN_CLUB_ALIASES.get(key, ()):
                norm = normalize_unicode_text(alias)
                if norm:
                    aliases.add(norm)
            parts = key.split()
            if len(parts) >= 2:
                without_first = " ".join(parts[1:])
                for alias in NON_LATIN_CLUB_ALIASES.get(without_first, ()):
                    norm = normalize_unicode_text(alias)
                    if norm:
                        aliases.add(norm)
    return tuple(sorted(aliases, key=lambda s: (-len(s), s)))


def _find_unicode_alias_spans(unicode_title, aliases):
    """Find non-Latin (and mixed-script) alias spans on `unicode_title` with script-appropriate boundaries."""
    if not unicode_title or not aliases:
        return []
    padded = f" {unicode_title} "
    found = []
    for alias in aliases:
        if not alias:
            continue
        if _CJK_OR_HANGUL_RE.search(alias):
            start = 0
            while True:
                idx = unicode_title.find(alias, start)
                if idx == -1:
                    break
                # Guard AC Milan vs Inter Milan in Japanese/Korean.
                if alias == "ミラン" and unicode_title[max(0, idx - 5):idx].endswith("インテル"):
                    start = idx + 1
                    continue
                if alias == "밀란" and unicode_title[max(0, idx - 3):idx].endswith("인터"):
                    start = idx + 1
                    continue
                found.append((idx, idx + len(alias), alias))
                start = idx + 1
        elif _ARABIC_RE.search(alias):
            # Arabic headlines frequently attach conjunction "و" ("and") directly before the away team.
            pat = re.compile(r"(?:^|\s)(?:[وفبل])?" + re.escape(alias) + r"(?=\s|$)")
            for m in pat.finditer(unicode_title):
                if alias == "ميلان" and unicode_title[max(0, m.start() - 6):m.start()].rstrip().endswith("انتر"):
                    continue
                found.append((m.start(), m.end(), alias))
        else:
            needle = f" {alias} "
            start = 0
            while True:
                idx = padded.find(needle, start)
                if idx == -1:
                    break
                if alias in ("милан", "мілан", "milan") and padded[max(0, idx - 7):idx].rstrip().endswith(("интер", "інтер", "inter")):
                    start = idx + 1
                    continue
                found.append((idx, idx + len(alias), alias))
                start = idx + 1
    return found


def _find_alias_spans(norm_title, aliases, *, allow_b_team=False):
    """Return list of (start, end, alias) whole-word matches in `norm_title`."""
    padded = f" {norm_title} "
    found = []
    for alias in aliases:
        needle = f" {alias} "
        start = 0
        while True:
            idx = padded.find(needle, start)
            if idx == -1:
                break
            # Never let AC Milan's short alias "milan" match inside "inter milan".
            if alias == "milan" and padded[max(0, idx - 6):idx] == " inter":
                start = idx + 1
                continue
            # Never match a reserve/B-team ("Sporting CP B", "Benfica B", "Real Sociedad B") for a senior club.
            after = padded[idx + len(needle):idx + len(needle) + 12]
            if not allow_b_team and re.match(r"^(?:(?:cp|fc|cf|sc|ac|ud|cd|sd)\s+)?b\s", after):
                start = idx + 1
                continue
            found.append((idx, idx + len(alias), alias))
            start = idx + 1
    return found


def _best_non_overlapping_pair(home_spans, away_spans):
    """Pick the highest-specificity non-overlapping (home_span, away_span) pair."""
    best = None
    best_rank = (-1, -1)
    for hs, he, ha in home_spans:
        for as_, ae, aa in away_spans:
            if he <= as_ or ae <= hs:
                rank = (len(ha) + len(aa), min(len(ha), len(aa)))
                if rank > best_rank:
                    best_rank = rank
                    best = ((hs, he, ha), (as_, ae, aa))
    return best


def extract_scores(title):
    """Extract plausible football score pairs from a video title, ignoring seasons/formations/dates."""
    if not title:
        return []
    # Mask calendar dates (2026-12-07, 07-12-2026) and tactical formations (4-3-3) before scanning scores.
    masked = _FORMATION_RE.sub(" ", _CALENDAR_DATE_RE.sub(" ", str(title)))
    scores = []
    for m in _SCORE_RE.finditer(masked):
        raw = m.group(0).strip()
        a, b = int(m.group(1)), int(m.group(2))
        # Ignore years / seasons like 2025-26, 25-26, 26-27, or out-of-range numbers.
        if a > 15 or b > 15:
            continue
        sm = _SEASON_PAIR_RE.fullmatch(raw)
        if sm and int(sm.group(1)) >= 18 and int(sm.group(2)) == (int(sm.group(1)) + 1) % 100:
            continue
        # Ignore U-19 / U-21 style prefixes immediately before the match.
        prefix = masked[max(0, m.start() - 3):m.start()].lower()
        if prefix.endswith("u") or prefix.endswith("md") or prefix.endswith("j"):
            continue
        scores.append((a, b))
    return scores


def is_rejected_video(video):
    """Hard pre-filter rejecting Shorts, women's/youth/esports, replays, pressers, and non-football clips."""
    id_re = VIDEO_ID_RE if getattr(video, "platform", "youtube") == "youtube" else NON_YT_VIDEO_ID_RE
    if not id_re.fullmatch(video.video_id or ""):
        return True, "invalid_video_id"
    if video.is_short or _SHORT_TAG_RE.search(video.title or "") or _SHORT_TAG_RE.search(video.description or ""):
        return True, "short"
    if video.duration_seconds is not None:
        if video.duration_seconds < MIN_DURATION_SECONDS:
            return True, "too_short"
        if video.duration_seconds > MAX_DURATION_SECONDS:
            return True, "too_long"
    norm_title = normalize_text(video.title)
    unicode_title = normalize_unicode_text(video.title)
    if not norm_title and not unicode_title:
        return True, "empty_title"
    if norm_title and _REJECT_CATEGORY_RE.search(norm_title):
        return True, "excluded_category"
    if norm_title and _REJECT_FORMAT_RE.search(norm_title):
        return True, "excluded_format"
    if unicode_title and _REJECT_UNICODE_RE.search(unicode_title):
        return True, "excluded_category"
    return False, None


def highlight_cues(title, description=""):
    """Return (has_title_cue, is_extended, has_desc_cue)."""
    norm_title = normalize_text(title)
    unicode_title = normalize_unicode_text(title)
    norm_desc = normalize_text((description or "")[:600])
    unicode_desc = normalize_unicode_text((description or "")[:600])
    title_cue = bool(_HIGHLIGHT_TITLE_RE.search(norm_title) or _HIGHLIGHT_TITLE_UNICODE_RE.search(unicode_title))
    extended = bool(_EXTENDED_RE.search(norm_title) or _EXTENDED_RE.search(unicode_title))
    desc_cue = bool(_HIGHLIGHT_TITLE_RE.search(norm_desc) or _HIGHLIGHT_TITLE_UNICODE_RE.search(unicode_desc))
    return title_cue, extended, desc_cue


def score_match(video, fixture):
    """Score how confidently `video` is an official highlight of `fixture`, or return None."""
    rejected, _ = is_rejected_video(video)
    if rejected:
        return None
    if video.published_at < fixture.kickoff_at + MIN_PUBLISH_AFTER_KICKOFF:
        return None
    if video.published_at > fixture.kickoff_at + MAX_PUBLISH_AFTER_KICKOFF:
        return None

    norm_title = normalize_text(video.title)
    unicode_title = normalize_unicode_text(video.title)
    home_aliases = fixture.home_aliases or team_aliases(fixture.home_name)
    away_aliases = fixture.away_aliases or team_aliases(fixture.away_name)
    home_b = normalize_text(fixture.home_name).endswith(" b")
    away_b = normalize_text(fixture.away_name).endswith(" b")
    home_spans = _find_alias_spans(norm_title, home_aliases, allow_b_team=home_b)
    away_spans = _find_alias_spans(norm_title, away_aliases, allow_b_team=away_b)
    pair = _best_non_overlapping_pair(home_spans, away_spans) if (home_spans and away_spans) else None
    matched_unicode = False

    if pair is None and _NON_LATIN_SCRIPT_RE.search(video.title or ""):
        home_u = fixture.home_unicode_aliases or non_latin_team_aliases(fixture.home_name)
        away_u = fixture.away_unicode_aliases or non_latin_team_aliases(fixture.away_name)
        h_all = tuple(dict.fromkeys((*home_u, *home_aliases)))
        a_all = tuple(dict.fromkeys((*away_u, *away_aliases)))
        u_home = _find_unicode_alias_spans(unicode_title, h_all)
        u_away = _find_unicode_alias_spans(unicode_title, a_all)
        pair = _best_non_overlapping_pair(u_home, u_away) if (u_home and u_away) else None
        matched_unicode = pair is not None

    if pair is None:
        return None

    (hs, he, _), (as_, ae, _) = pair
    home_first = hs < as_

    # Score verification: if the title explicitly states a score, it must agree with the fixture
    # in the same team order as the title (so "Chelsea 2-1 Arsenal" never matches Arsenal 2-1 Chelsea).
    title_scores = extract_scores(video.title)
    score_bonus = 0.0
    if title_scores and fixture.home_score is not None and fixture.away_score is not None:
        expected = (fixture.home_score, fixture.away_score)
        reversed_expected = (fixture.away_score, fixture.home_score)
        pen_expected = (
            (fixture.home_penalty_score, fixture.away_penalty_score)
            if fixture.home_penalty_score is not None and fixture.away_penalty_score is not None
            else None
        )
        pen_reversed = (pen_expected[1], pen_expected[0]) if pen_expected else None
        oriented_expected = expected if home_first else reversed_expected
        oriented_pen = (pen_expected if home_first else pen_reversed) if pen_expected else None
        if oriented_expected in title_scores:
            score_bonus = 0.35 if home_first else 0.25
        elif oriented_pen and oriented_pen in title_scores:
            score_bonus = 0.25
        else:
            return None

    title_cue, extended, desc_cue = highlight_cues(video.title, video.description)
    between_start, between_end = (he, as_) if home_first else (ae, hs)
    has_matchup_layout = between_end - between_start <= 18 and (
        bool(_MATCHUP_SEP_RE.search(video.title or ""))
        or (matched_unicode and between_end - between_start <= 6)
    )

    if not title_cue:
        # Reject quoted post-match interviews/soundbites when no explicit highlight word is in the title.
        if _QUOTE_INTERVIEW_RE.search(video.title or ""):
            return None
        matchday_cue = bool(_MATCHDAY_CUE_RE.search(norm_title) or _MATCHDAY_CUE_RE.search(unicode_title))
        # Without an explicit highlight word in the title, require strong corroboration:
        # matchup formatting plus either a matching score, matchday cue, or highlight cue in description
        # (with highlight-length duration when duration is known from YouTube Data API).
        has_duration_ok = video.duration_seconds is None or (110 <= video.duration_seconds <= 1200)
        if not (has_matchup_layout and (score_bonus > 0 or ((desc_cue or matchday_cue) and has_duration_ok))):
            return None

    score = 1.0
    if title_cue:
        score += 0.40
    if extended:
        score += 0.15
    score += score_bonus
    if home_first:
        score += 0.15
    if video.duration_seconds is not None:
        if 150 <= video.duration_seconds <= 960:
            score += 0.20
        elif 90 <= video.duration_seconds <= 1500:
            score += 0.10
    if video.embeddable:
        score += 0.05
    return round(score, 4)


def match_videos_to_fixtures(videos, fixtures):
    """Deterministically link channel videos to fixtures with an ambiguity guard."""
    # First assign each video to its unambiguous best fixture.
    per_fixture: dict[int, list[tuple[float, VideoCandidate]]] = {}
    for video in videos:
        scored = []
        for fixture in fixtures:
            pts = score_match(video, fixture)
            if pts is not None:
                scored.append((pts, fixture.match_id))
        if not scored:
            continue
        scored.sort(key=lambda item: (-item[0], item[1]))
        if len(scored) >= 2 and scored[0][0] - scored[1][0] < 0.25:
            # Ambiguous between two fixtures (e.g. two meetings within 7 days without disambiguating score).
            continue
        best_score, match_id = scored[0]
        per_fixture.setdefault(match_id, []).append((best_score, video))

    chosen: dict[int, tuple[VideoCandidate, float]] = {}
    for match_id, candidates in per_fixture.items():
        candidates.sort(
            key=lambda item: (
                -item[0],
                -(item[1].duration_seconds or 0),
                item[1].published_at,
                item[1].video_id,
            )
        )
        best_score, best_video = candidates[0]
        chosen[match_id] = (best_video, best_score)
    return chosen


def _canonical_thumbnail(video_id, url):
    if isinstance(url, str):
        m = re.match(r"^https://i\d*\.ytimg\.com(/vi/[A-Za-z0-9_-]{11}/[A-Za-z0-9_.-]+\.(?:jpg|webp))$", url.strip())
        if m:
            return f"https://i.ytimg.com{m.group(1)}"
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def _best_thumbnail(video_id, thumbnails):
    if isinstance(thumbnails, dict):
        for key in ("maxres", "standard", "high", "medium", "default"):
            url = (thumbnails.get(key) or {}).get("url")
            if isinstance(url, str) and url.startswith("https://"):
                return _canonical_thumbnail(video_id, url)
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def resolve_channel_id(get, handle, api_key):
    """Resolve a YouTube @handle to its canonical UC... channel ID via YouTube Data API v3."""
    if not handle or not api_key:
        return None
    clean_handle = str(handle).strip().lstrip("@")
    if not clean_handle:
        return None
    url = f"{YOUTUBE_API_BASE}/channels?{urlencode({'part': 'id', 'forHandle': clean_handle, 'key': api_key})}"
    body = get(url)
    items = body.get("items") if isinstance(body, dict) else None
    if not items:
        return None
    cid = items[0].get("id")
    return cid if isinstance(cid, str) and CHANNEL_ID_RE.fullmatch(cid) else None


def fetch_channel_videos_api(get, channel_id, api_key, *, since, max_results=50):
    """Fetch recent channel uploads using 1-unit playlistItems.list + 1-unit batched videos.list."""
    if not CHANNEL_ID_RE.fullmatch(channel_id or ""):
        return []
    uploads_playlist = "UU" + channel_id[2:]
    list_url = f"{YOUTUBE_API_BASE}/playlistItems?{urlencode({'part': 'snippet,contentDetails', 'playlistId': uploads_playlist, 'maxResults': min(50, max_results), 'key': api_key})}"
    listing = get(list_url)
    items = listing.get("items") if isinstance(listing, dict) else None
    if not items:
        return []

    recent_ids = []
    for item in items:
        snippet = item.get("snippet") or {}
        details = item.get("contentDetails") or {}
        vid = details.get("videoId") or (snippet.get("resourceId") or {}).get("videoId")
        pub = _parse_iso_datetime(details.get("videoPublishedAt") or snippet.get("publishedAt"))
        if not (isinstance(vid, str) and VIDEO_ID_RE.fullmatch(vid) and pub is not None):
            continue
        if pub < since:
            continue
        if vid not in recent_ids:
            recent_ids.append(vid)

    if not recent_ids:
        return []

    videos = []
    for i in range(0, len(recent_ids), 50):
        batch = recent_ids[i:i + 50]
        detail_url = f"{YOUTUBE_API_BASE}/videos?{urlencode({'part': 'snippet,contentDetails,status', 'id': ','.join(batch), 'key': api_key})}"
        detail_body = get(detail_url)
        for item in (detail_body.get("items") if isinstance(detail_body, dict) else None) or []:
            vid = item.get("id")
            snippet = item.get("snippet") or {}
            content = item.get("contentDetails") or {}
            status = item.get("status") or {}
            if not (isinstance(vid, str) and VIDEO_ID_RE.fullmatch(vid)):
                continue
            if status.get("privacyStatus") not in (None, "public"):
                continue
            if snippet.get("liveBroadcastContent") in ("live", "upcoming"):
                continue
            pub = _parse_iso_datetime(snippet.get("publishedAt"))
            if pub is None or pub < since:
                continue
            restriction = content.get("regionRestriction") or {}
            videos.append(
                VideoCandidate(
                    video_id=vid,
                    title=str(snippet.get("title") or "").strip(),
                    description=str(snippet.get("description") or "").strip(),
                    published_at=pub,
                    duration_seconds=parse_iso8601_duration(content.get("duration")),
                    embeddable=bool(status.get("embeddable", True)),
                    thumbnail_url=_best_thumbnail(vid, snippet.get("thumbnails")),
                    region_allowed=_clean_regions(restriction.get("allowed")),
                    region_blocked=_clean_regions(restriction.get("blocked")),
                    source="youtube_api",
                    is_short=False,
                )
            )
    return videos


def parse_rss_feed(xml_text, *, since):
    """Parse a YouTube Atom RSS feed into VideoCandidate objects."""
    if not isinstance(xml_text, str) or not xml_text.strip():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as error:
        raise SourceError("INVALID_XML") from error

    videos = []
    for entry in root.findall("atom:entry", _ATOM_NS):
        vid = (entry.findtext("yt:videoId", "", _ATOM_NS) or "").strip()
        if not VIDEO_ID_RE.fullmatch(vid):
            continue
        pub = _parse_iso_datetime(entry.findtext("atom:published", "", _ATOM_NS))
        if pub is None or pub < since:
            continue
        title = (entry.findtext("atom:title", "", _ATOM_NS) or "").strip()
        group = entry.find("media:group", _ATOM_NS)
        description = (group.findtext("media:description", "", _ATOM_NS) if group is not None else "") or ""
        thumb_el = group.find("media:thumbnail", _ATOM_NS) if group is not None else None
        thumb_url = _canonical_thumbnail(vid, thumb_el.attrib.get("url") if thumb_el is not None else None)
        link_el = entry.find("atom:link[@rel='alternate']", _ATOM_NS)
        link_href = link_el.attrib.get("href", "") if link_el is not None else ""
        videos.append(
            VideoCandidate(
                video_id=vid,
                title=title,
                description=description.strip(),
                published_at=pub,
                duration_seconds=None,
                embeddable=False,
                thumbnail_url=thumb_url,
                region_allowed=None,
                region_blocked=None,
                source="youtube_rss",
                is_short="/shorts/" in link_href,
            )
        )
    return videos


def fetch_channel_videos_rss(get, channel_id, *, since):
    """Fetch up to 15 recent uploads from YouTube's public Atom RSS feed (zero API key/quota)."""
    if not CHANNEL_ID_RE.fullmatch(channel_id or ""):
        return []
    url = f"{YOUTUBE_RSS_URL}?{urlencode({'channel_id': channel_id})}"
    xml_text = get(url, as_text=True, headers={"Accept": "application/atom+xml, application/xml, text/xml"})
    return parse_rss_feed(xml_text, since=since)


def _canonical_vk_embed(url):
    if not isinstance(url, str):
        return None
    cleaned = url.strip()
    m = re.match(r"^https://(?:vkvideo\.ru|vk\.com)(/video_ext\.php\?[A-Za-z0-9_=&%-]+)$", cleaned)
    return f"https://vkvideo.ru{m.group(1)}" if m else None


def fetch_channel_videos_vk(get, platform_channel_id, access_token, *, since, count=50):
    """Fetch recent uploads from a VK Video community/playlist via VK API `video.get` (Russia)."""
    if not platform_channel_id or not access_token:
        return []
    parts = str(platform_channel_id).split(":", 1)
    owner_id = parts[0].strip()
    album_id = parts[1].strip() if len(parts) == 2 else None
    if not re.fullmatch(r"-?\d+", owner_id):
        return []
    params = {"owner_id": owner_id, "count": min(200, max(1, count)), "v": VK_API_VERSION, "access_token": access_token}
    if album_id and re.fullmatch(r"\d+", album_id):
        params["album_id"] = album_id
    body = get(f"{VK_API_BASE}/video.get?{urlencode(params)}")
    if isinstance(body, dict) and body.get("error"):
        err = body["error"]
        raise SourceError(f"VK_ERROR_{err.get('error_code', 'UNKNOWN')}")
    items = ((body.get("response") or {}).get("items")) if isinstance(body, dict) else None
    if not items:
        return []
    videos = []
    for item in items:
        vid_num = item.get("id")
        oid = item.get("owner_id")
        ts = item.get("date")
        if vid_num is None or oid is None or ts is None:
            continue
        pub = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        if pub < since:
            continue
        images = item.get("image") or []
        thumb = None
        if isinstance(images, list) and images:
            best_img = max(images, key=lambda im: int(im.get("width") or 0))
            cand = best_img.get("url")
            if isinstance(cand, str) and cand.startswith("https://"):
                thumb = cand
        if not thumb:
            continue
        embed = _canonical_vk_embed(item.get("player"))
        vid_key = f"{oid}_{vid_num}"
        videos.append(
            VideoCandidate(
                video_id=vid_key,
                title=str(item.get("title") or "").strip(),
                description=str(item.get("description") or "").strip(),
                published_at=pub,
                duration_seconds=int(item["duration"]) if item.get("duration") else None,
                embeddable=bool(embed),
                thumbnail_url=thumb,
                region_allowed=("RU",),
                region_blocked=None,
                source="vk_api",
                is_short=False,
                platform="vkvideo",
                embed_url=embed,
                watch_url=f"https://vkvideo.ru/video{vid_key}",
            )
        )
    return videos


def fetch_channel_videos_china(get, platform_channel_id, api_key, *, since, api_base=None):
    """Fetch recent China highlights from a configured partner API gateway (`V2_CHINA_HIGHLIGHTS_API_BASE`)."""
    base = (api_base or os.environ.get("V2_CHINA_HIGHLIGHTS_API_BASE") or "").strip().rstrip("/")
    if not platform_channel_id or not api_key or not base or not base.startswith("https://"):
        return []
    url = f"{base}/videos?{urlencode({'channel': platform_channel_id, 'since': since.isoformat()})}"
    body = get(url, headers={"Authorization": f"Bearer {api_key}"})
    items = body.get("items") if isinstance(body, dict) else None
    if not items:
        return []
    videos = []
    for item in items:
        vid = str(item.get("video_id") or "").strip()
        pub = _parse_iso_datetime(item.get("published_at"))
        thumb = str(item.get("thumbnail_url") or "").strip()
        watch = str(item.get("watch_url") or "").strip()
        if not (NON_YT_VIDEO_ID_RE.fullmatch(vid) and pub and pub >= since and thumb.startswith("https://") and watch.startswith("https://")):
            continue
        plat = item.get("platform") if item.get("platform") in ("bilibili", "external") else "external"
        embed = str(item.get("embed_url") or "").strip() or None
        if embed and not embed.startswith("https://"):
            embed = None
        videos.append(
            VideoCandidate(
                video_id=vid,
                title=str(item.get("title") or "").strip(),
                description=str(item.get("description") or "").strip(),
                published_at=pub,
                duration_seconds=int(item["duration_seconds"]) if item.get("duration_seconds") else None,
                embeddable=bool(embed and item.get("embeddable", True)),
                thumbnail_url=thumb,
                region_allowed=_clean_regions(item.get("region_allowed")) or ("CN",),
                region_blocked=_clean_regions(item.get("region_blocked")),
                source="china_api",
                is_short=False,
                platform=plat,
                embed_url=embed,
                watch_url=watch,
            )
        )
    return videos


def sync_catalog(conn, now):
    """Upsert curated broadcaster channels into core.highlight_channels, preserving cached IDs and check times."""
    rows = {}
    with conn.transaction():
        conn.execute("SET LOCAL lock_timeout = '30s'")
        for ch in CATALOG:
            row = conn.execute(
                """INSERT INTO core.highlight_channels(
                     channel_key, broadcaster_name, platform, youtube_channel_id, youtube_handle,
                     platform_channel_id, territories, language, priority, updated_at
                   ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (channel_key) DO UPDATE SET
                     broadcaster_name = EXCLUDED.broadcaster_name,
                     platform = EXCLUDED.platform,
                     youtube_channel_id = COALESCE(EXCLUDED.youtube_channel_id, core.highlight_channels.youtube_channel_id),
                     youtube_handle = COALESCE(EXCLUDED.youtube_handle, core.highlight_channels.youtube_handle),
                     platform_channel_id = COALESCE(EXCLUDED.platform_channel_id, core.highlight_channels.platform_channel_id),
                     territories = EXCLUDED.territories,
                     language = EXCLUDED.language,
                     priority = EXCLUDED.priority,
                     updated_at = EXCLUDED.updated_at
                   RETURNING youtube_channel_id, last_checked_at""",
                (
                    ch.channel_key,
                    ch.broadcaster_name,
                    ch.platform,
                    ch.youtube_channel_id,
                    ch.youtube_handle,
                    ch.platform_channel_id,
                    list(ch.territories),
                    ch.language,
                    ch.priority,
                    now,
                ),
            ).fetchone()
            rows[ch.channel_key] = (row[0], row[1])
    return rows


def load_recent_fixtures(conn, now):
    """Load recent finished matches in covered competitions, their team aliases, and existing highlights."""
    since = now - LOOKBACK
    cutoff = now - MIN_PUBLISH_AFTER_KICKOFF
    rows = conn.execute(
        """SELECT m.id, cp.provider_key, m.kickoff_at,
                  ht.id, ht.name, ht.short_name,
                  at.id, at.name, at.short_name,
                  m.home_score, m.away_score, m.home_penalty_score, m.away_penalty_score
           FROM core.matches m
           JOIN core.competition_seasons cs ON cs.id = m.competition_season_id AND cs.archive_key IS NULL AND cs.cup_key IS NULL
           JOIN core.provider_ids cp ON cp.entity_type = 'competition' AND cp.entity_id = cs.competition_id AND cp.provider = 'pitchapi'
           JOIN core.teams ht ON ht.id = m.home_team_id
           JOIN core.teams at ON at.id = m.away_team_id
           WHERE m.status = 'finished'
             AND m.kickoff_at BETWEEN %s AND %s
             AND cp.provider_key = ANY(%s)""",
        (since, cutoff, sorted(COVERED_COMPETITIONS)),
    ).fetchall()
    if not rows:
        return [], {}

    team_ids = sorted({r[3] for r in rows} | {r[6] for r in rows})
    match_ids = [r[0] for r in rows]

    extra_names: dict[int, list[str]] = {}
    for tid, name in conn.execute(
        "SELECT entity_id, name FROM core.entity_names WHERE entity_type = 'team' AND entity_id = ANY(%s)",
        (team_ids,),
    ).fetchall():
        extra_names.setdefault(tid, []).append(name)

    existing: dict[int, set[str]] = {}
    for mid, ckey, src in conn.execute(
        "SELECT match_id, channel_key, source FROM core.match_highlights WHERE match_id = ANY(%s)",
        (match_ids,),
    ).fetchall():
        # Store channel keys that already hold a highlight (allow API mode to upgrade RSS rows).
        existing.setdefault(mid, set()).add(f"{ckey}:{src}")

    fixtures = []
    for (
        mid, comp_key, kickoff_at,
        ht_id, ht_name, ht_short,
        at_id, at_name, at_short,
        h_score, a_score, h_pen, a_pen,
    ) in rows:
        h_extra = [x for x in (ht_short, *extra_names.get(ht_id, ())) if x]
        a_extra = [x for x in (at_short, *extra_names.get(at_id, ())) if x]
        fixtures.append(
            MatchCandidate(
                match_id=mid,
                competition_key=comp_key,
                kickoff_at=kickoff_at,
                home_name=ht_name,
                away_name=at_name,
                home_score=h_score,
                away_score=a_score,
                home_penalty_score=h_pen,
                away_penalty_score=a_pen,
                home_aliases=team_aliases(ht_name, h_extra),
                away_aliases=team_aliases(at_name, a_extra),
                home_unicode_aliases=non_latin_team_aliases(ht_name, h_extra),
                away_unicode_aliases=non_latin_team_aliases(at_name, a_extra),
            )
        )
    return fixtures, existing


def _needs_channel(channel: HighlightChannel, fixtures, existing, api_enabled):
    covered = set(channel.competitions)
    want = []
    for f in fixtures:
        if f.competition_key not in covered:
            continue
        have = existing.get(f.match_id, set())
        if channel.platform == "youtube":
            if f"{channel.channel_key}:youtube_api" in have:
                continue
            if not api_enabled and f"{channel.channel_key}:youtube_rss" in have:
                continue
        else:
            if any(entry.startswith(f"{channel.channel_key}:") for entry in have):
                continue
        want.append(f)
    return want


def refresh(
    conn,
    get,
    now=None,
    *,
    api_key=None,
    vk_token=None,
    china_api_key=None,
    stop=None,
    max_seconds=DEFAULT_REFRESH_BUDGET_SECONDS,
    monotonic=time.monotonic,
):
    """Poll due highlight channels (YouTube + optional VK Video / China feeds) for recent finished matches."""
    instant = now or datetime.now(timezone.utc)
    if api_key is None:
        api_key = (os.environ.get("V2_YOUTUBE_API_KEY") or "").strip() or None
    if vk_token is None:
        vk_token = (os.environ.get("V2_VK_API_TOKEN") or "").strip() or None
    if china_api_key is None:
        china_api_key = (os.environ.get("V2_CHINA_HIGHLIGHTS_API_KEY") or "").strip() or None

    channel_state = sync_catalog(conn, instant)
    fixtures, existing = load_recent_fixtures(conn, instant)
    if not fixtures:
        return {"channels": 0, "fetched": 0, "written": 0, "errors": 0, "incomplete": False}

    since = instant - LOOKBACK
    deadline = (monotonic() + max_seconds) if max_seconds is not None else None
    api_quota_exhausted = False
    channels_checked = 0
    videos_fetched = 0
    written = 0
    errors = 0
    incomplete = False

    for ch in CATALOG:
        if ch.platform == "vkvideo" and not vk_token:
            continue
        if ch.platform in ("bilibili", "external") and not china_api_key:
            continue
        target_fixtures = _needs_channel(ch, fixtures, existing, api_enabled=bool(api_key and not api_quota_exhausted))
        if not target_fixtures:
            continue
        channel_id, last_checked = channel_state.get(ch.channel_key, (ch.youtube_channel_id, None))
        has_fresh = any(f.kickoff_at >= instant - RECENT_FIXTURE_WINDOW for f in target_fixtures)
        recheck_min = CHANNEL_RECHECK_MIN if has_fresh else CHANNEL_RECHECK_STALE
        if last_checked is not None and last_checked > instant - recheck_min:
            continue
        if (stop and stop()) or (deadline is not None and monotonic() >= deadline):
            incomplete = True
            break

        covered_set = set(ch.competitions)
        all_channel_fixtures = [f for f in fixtures if f.competition_key in covered_set]
        needed_ids = {f.match_id for f in target_fixtures}

        resolved_id = channel_id
        error_code = None
        videos = []
        try:
            if ch.platform == "youtube":
                if not resolved_id and api_key and not api_quota_exhausted and ch.youtube_handle:
                    resolved_id = resolve_channel_id(get, ch.youtube_handle, api_key)
                if not resolved_id:
                    continue
                channels_checked += 1
                if api_key and not api_quota_exhausted:
                    try:
                        videos = fetch_channel_videos_api(get, resolved_id, api_key, since=since)
                    except SourceError as error:
                        if str(error) in ("HTTP_403", "HTTP_429"):
                            api_quota_exhausted = True
                            videos = fetch_channel_videos_rss(get, resolved_id, since=since)
                        else:
                            raise
                else:
                    videos = fetch_channel_videos_rss(get, resolved_id, since=since)
            elif ch.platform == "vkvideo":
                if not ch.platform_channel_id:
                    continue
                channels_checked += 1
                videos = fetch_channel_videos_vk(get, ch.platform_channel_id, vk_token, since=since)
            elif ch.platform in ("bilibili", "external"):
                if not ch.platform_channel_id:
                    continue
                channels_checked += 1
                videos = fetch_channel_videos_china(get, ch.platform_channel_id, china_api_key, since=since)
            videos_fetched += len(videos)
        except SourceError as error:
            error_code = str(error)[:64]
            errors += 1
            videos = []

        # Score against ALL channel-covered fixtures (including already-covered meetings in the
        # 7-day window) so back-to-back clashes cannot bypass the ambiguity guard, then write only
        # missing/upgradable fixtures.
        matched = match_videos_to_fixtures(videos, all_channel_fixtures) if videos else {}

        with conn.transaction():
            conn.execute("SET LOCAL lock_timeout = '30s'")
            conn.execute(
                """UPDATE core.highlight_channels
                   SET youtube_channel_id = COALESCE(%s, youtube_channel_id),
                       last_checked_at = %s,
                       last_error_code = %s,
                       updated_at = %s
                   WHERE channel_key = %s""",
                (resolved_id, instant, error_code, instant, ch.channel_key),
            )
            for match_id, (video, mscore) in matched.items():
                if match_id not in needed_ids:
                    continue
                # Avoid violating UNIQUE(match_id, platform, video_id) if another channel key holds the exact same video.
                clash = conn.execute(
                    "SELECT channel_key FROM core.match_highlights WHERE match_id = %s AND platform = %s AND video_id = %s",
                    (match_id, video.platform, video.video_id),
                ).fetchone()
                if clash and clash[0] != ch.channel_key:
                    continue
                cur = conn.execute(
                    """INSERT INTO core.match_highlights(
                         match_id, channel_key, platform, video_id, embed_url, watch_url,
                         broadcaster_name, territories, language, title, published_at,
                         duration_seconds, embeddable, thumbnail_url,
                         region_allowed, region_blocked, priority, match_score, source, fetched_at
                       ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (match_id, channel_key) DO UPDATE SET
                         platform = EXCLUDED.platform,
                         video_id = EXCLUDED.video_id,
                         embed_url = EXCLUDED.embed_url,
                         watch_url = EXCLUDED.watch_url,
                         broadcaster_name = EXCLUDED.broadcaster_name,
                         territories = EXCLUDED.territories,
                         language = EXCLUDED.language,
                         title = EXCLUDED.title,
                         published_at = EXCLUDED.published_at,
                         duration_seconds = COALESCE(EXCLUDED.duration_seconds, core.match_highlights.duration_seconds),
                         embeddable = CASE
                           WHEN EXCLUDED.source IN ('youtube_api', 'vk_api', 'china_api') THEN EXCLUDED.embeddable
                           ELSE core.match_highlights.embeddable
                         END,
                         thumbnail_url = EXCLUDED.thumbnail_url,
                         region_allowed = CASE
                           WHEN EXCLUDED.source IN ('youtube_api', 'vk_api', 'china_api') THEN EXCLUDED.region_allowed
                           ELSE core.match_highlights.region_allowed
                         END,
                         region_blocked = CASE
                           WHEN EXCLUDED.source IN ('youtube_api', 'vk_api', 'china_api') THEN EXCLUDED.region_blocked
                           ELSE core.match_highlights.region_blocked
                         END,
                         priority = EXCLUDED.priority,
                         match_score = EXCLUDED.match_score,
                         source = EXCLUDED.source,
                         fetched_at = EXCLUDED.fetched_at
                       WHERE EXCLUDED.match_score >= core.match_highlights.match_score
                          OR (core.match_highlights.source = 'youtube_rss' AND EXCLUDED.source = 'youtube_api')""",
                    (
                        match_id,
                        ch.channel_key,
                        video.platform,
                        video.video_id,
                        video.embed_url,
                        video.watch_url,
                        ch.broadcaster_name,
                        list(ch.territories),
                        ch.language,
                        video.title,
                        video.published_at,
                        video.duration_seconds,
                        video.embeddable,
                        video.thumbnail_url,
                        list(video.region_allowed) if video.region_allowed else None,
                        list(video.region_blocked) if video.region_blocked else None,
                        ch.priority,
                        mscore,
                        video.source,
                        instant,
                    ),
                )
                if cur.rowcount:
                    written += 1

    return {"channels": channels_checked, "fetched": videos_fetched, "written": written, "errors": errors, "incomplete": incomplete}
