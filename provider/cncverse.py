"""PopcornBox custom scraper for CNCVerse.

Movies, series, and cartoons from CNCVerse.
Standalone custom plugin.
"""


import base64
import html
import html as html_lib
import json
import logging
import re
import time
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

logger = logging.getLogger("PopcornBox.Plugin.CNCVerse")

# --- Bundled helpers (inlined so this plugin is fully standalone) ---
import base64
import codecs
import http.cookiejar
import html
import html as html_lib
import json
import logging
import os
import random
import re
import ssl
import string
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
import socket

_orig_getaddrinfo = socket.getaddrinfo

_DOH_CACHE = {}

_DOH_CACHE_LOCK = threading.Lock()

_DOH_THREAD_LOCAL = threading.local()

try:
    _SSL_CONTEXT = ssl.create_default_context()
except Exception:
    _SSL_CONTEXT = None

def _doh_resolve_host(host):
    if not isinstance(host, str):
        return []
    clean_host = host.strip().lower().rstrip(".")
    if not clean_host or clean_host in ("localhost", "127.0.0.1") or ":" in clean_host:
        return []
    # Check if host is IPv4 literal
    parts = clean_host.split(".")
    if len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
        return []

    with _DOH_CACHE_LOCK:
        if clean_host in _DOH_CACHE:
            return _DOH_CACHE[clean_host]

    _DOH_THREAD_LOCAL.in_doh = True
    ips = []
    try:
        url = f"https://1.1.1.1/dns-query?name={urllib.parse.quote(clean_host)}&type=A"
        req = urllib.request.Request(url, headers={"Accept": "application/dns-json", "User-Agent": "PopcornBox-DoH/1.0"})
        with urllib.request.urlopen(req, timeout=3.5, context=_SSL_CONTEXT) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            for a in data.get("Answer", []):
                if a.get("type") == 1:
                    ip = a.get("data", "").strip()
                    if ip and ip.count(".") == 3 and not any(c in ip for c in ": "):
                        ips.append(ip)
    except Exception:
        pass
    finally:
        _DOH_THREAD_LOCAL.in_doh = False

    if ips:
        with _DOH_CACHE_LOCK:
            _DOH_CACHE[clean_host] = ips
    return ips

def _custom_doh_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    if not isinstance(host, str) or getattr(_DOH_THREAD_LOCAL, "in_doh", False):
        return _orig_getaddrinfo(host, port, family, type, proto, flags)

    ips = _doh_resolve_host(host)
    if ips:
        results = []
        for ip in ips:
            try:
                res = _orig_getaddrinfo(ip, port, socket.AF_INET, type, proto, flags)
                if res:
                    results.extend(res)
            except Exception:
                pass
        if results:
            return results

    return _orig_getaddrinfo(host, port, family, type, proto, flags)

socket.getaddrinfo = _custom_doh_getaddrinfo

class CloudStreamTvType:


    Movie = "movie"
    TvSeries = "series"
    Anime = "series"
    Live = "live"
    Other = "other"

POPULAR_YEARS = [str(y) for y in range(2026, 2014, -1)]

BOLLYFLIX_YEARS = [str(y) for y in range(2026, 2000, -1)] + ["1880-2000"]

DEFAULT_USER_AGENT = (


    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)

try:
    _SSL_CONTEXT = ssl.create_default_context()
except Exception:
    _SSL_CONTEXT = None

def _safe_url(url):
    if not url:
        return ""
    try:
        parts = urllib.parse.urlsplit(str(url).strip())
        clean_path = urllib.parse.quote(urllib.parse.unquote(parts.path), safe="/:@!$&'()*+,;=-_.~%")
        clean_query = urllib.parse.quote(urllib.parse.unquote(parts.query), safe="=&?/:@!$'()*+,;-_.~%")
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, clean_path, clean_query, parts.fragment))
    except Exception:
        return str(url).strip().replace(" ", "%20")

def _convert_raw_git_url(url):
    m = re.match(r"^https://raw\.githubusercontent\.com/([A-Za-z0-9_-]+)/([A-Za-z0-9_.-]+)/(.*)$", str(url or ""))
    if not m:
        return None
    user, repo, rest = m.groups()
    parts = rest.split("/", 1)
    branch = parts[0]
    path = parts[1] if len(parts) > 1 else ""
    return f"https://cdn.jsdelivr.net/gh/{user}/{repo}@{branch}/{path}"

def _http_get_text(url, headers=None, timeout=12.0):
    if not url:
        return ""
    url = _safe_url(url)
    req_headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "*/*"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        cdn_url = _convert_raw_git_url(url)
        if cdn_url:
            try:
                cdn_req = urllib.request.Request(_safe_url(cdn_url), headers=req_headers)
                with urllib.request.urlopen(cdn_req, timeout=timeout, context=_SSL_CONTEXT) as resp:
                    return resp.read().decode("utf-8", errors="replace")
            except Exception:
                pass
        raise

def _extract_media_year(value, fallback_text=""):
    for cand in (value, fallback_text):
        if not cand:
            continue
        m = re.search(r"\b((?:19|20)\d{2})\b", str(cand))
        if m:
            return int(m.group(1))
    return None

def _normalize_stream_media_type(val):
    if not val:
        return None
    s = str(val).lower().strip()
    if s in ("movie", "movies"):
        return "movie"
    if s in ("series", "tv", "show", "shows", "tvseries", "anime"):
        return "series"
    if s in ("live", "livestream"):
        return "live"
    return "other"

def _is_strict_title_match(target, candidate):
    if not target or not candidate:
        return False
    t1 = re.sub(r"[^\w\s]", "", str(target).lower()).split()
    t2 = re.sub(r"[^\w\s]", "", str(candidate).lower()).split()
    if not t1 or not t2:
        return False
    return t1 == t2 or (" ".join(t1) in " ".join(t2) and len(t1) >= 2)

def matches_all_query_terms(query, candidate):
    if not query or not candidate:
        return False
    q_words = [w.lower() for w in re.findall(r"\w+", str(query)) if len(w) > 1]
    c_lower = str(candidate).lower()
    return all(w in c_lower for w in q_words)

def clean_media_title(title_text):
    """
    Cleans release tags, audio formats, codec info, language/movie suffixes,
    and site branding from catalog titles for clean UI display and accurate search.
    Returns (clean_title, year).
    """
    if not title_text:
        return "", ""
    text = html.unescape(str(title_text)).strip()
    text = re.sub(r"^(?:download|permanent link to|watch|stream|view)\s+", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(
        r"\s*[-~|@]\s*(?:bollyflix|hdhub4u|moviesmod|moviesdrive|vegamovies|dudefilms|zinkmovies|cinestream|katmoviehd|luxmovies|topmovies|extrapost|filmyfly|filmyzilla|desiremovies|mkvking|allmovieshub|rogmovies|toonstream).*$",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()
    year_match = re.search(r"\b((?:19|20)\d{2})\b", text)
    year = year_match.group(1) if year_match else ""

    split_match = re.split(
        r"\s*(?:\[[^\]]*\]|\{[^\}]*\}|\|.*$|\b(?:unrated|uncut|extended(?:\s+edition)?|director'?s\s+cut|theatrical(?:\s+cut)?|limited|proper|repack|remaster(?:ed)?|anniversary\s+edition|special\s+edition|blu[ .-]?ray|brrip|web[ .-]?dl|webrip|hdrip|hq-hdrip|dvdrip|hdtv|hdtc|hq-hdtc|ds4k|imax|predvd|hdcam|camrip|dvd|x26[45]|hevc|h26[45]|avc|esubs?|multi\s*subs?|atmos|eac3|dts|aac|ac3|(?:2160|1080|720|480)p|4k|dual\s*audio|multi\s*audio|full\s*movie|full\s*series|primevideo|netflix|amzn|disney\+?|hulu|zee5|sonyliv|hotstar|jiocinema|org|download)\b)",
        text,
        maxsplit=1,
        flags=re.IGNORECASE,
    )
    base = split_match[0].strip(" .-_:|~()[]{}")
    base = re.sub(r"[\s(\[]*(?:19|20)\d{2}[)\]]*.*$", "", base).strip(" .-_:|~()[]{}")
    clean = base
    while True:
        prev = clean
        clean = re.sub(
            r"[\s(\[]*(?:(?:19|20)\d{2}|Season\s*\d+(?:\s*[-–&,]\s*\d+)?|S\d{1,2}(?:\s*[-–&,]\s*S?\d{1,2})?|Complete\s*(?:Series)?|All\s*Episodes?|Episodes?\s*\d+(?:\s*[-–&,]\s*\d+)?)[)\]]*\s*$",
            "",
            clean,
            flags=re.IGNORECASE,
        ).strip(" .-_:|~()[]{}")
        clean = re.sub(
            r"[\s(\[]*(?:(?:hindi|tamil|telugu|malayalam|kannada|bengali|marathi|punjabi|gujarati|urdu|english|korean|japanese|chinese|spanish|french|german|russian|italian|south)\s+(?:movie|film|series|web\s*series|drama|dubbed)|dual\s*audio|multi\s*audio|dubbed|subbed)[)\]]*\s*$",
            "",
            clean,
            flags=re.IGNORECASE,
        ).strip(" .-_:|~()[]{}")
        if clean == prev:
            break
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean or base or text, year

def resolve_imdb_title_and_year(imdb_id, media_type="movie"):
    if not imdb_id or not str(imdb_id).startswith("tt"):
        return None, None
    mtype = "series" if media_type in ("series", "show", "tv") else "movie"
    url = f"https://v3-cinemeta.strem.io/meta/{mtype}/{imdb_id}.json"
    try:
        txt = _http_get_text(url, timeout=5.0)
        data = json.loads(txt).get("meta", {})
        title = data.get("name")
        year = str(data.get("year") or "")
        return title, year
    except Exception:
        return None, None

class BaseProvider:
    id = ""
    name = ""
    supported_types = ["movie", "series"]
    catalog_sections = []

    def search(self, query):
        return []

    def load(self, data_str):
        return {}

    def load_links(self, data_str, season=None, episode=None):
        return []

def execute_provider_catalog(provider, catalog_id="latest-movies", media_type="movie", genre=None, page=1, query=None, limit=50, year=None, extra_filters=None):
    try:
        items = []
        if query and hasattr(provider, "search"):
            items = provider.search(query.strip()) or []

        # 1. Custom get_catalog_items
        if not items and hasattr(provider, "get_catalog_items"):
            try:
                try:
                    items = provider.get_catalog_items(
                        catalog_id=catalog_id,
                        media_type=media_type,
                        genre=genre,
                        page=page,
                        query=query,
                        limit=limit,
                        year=year,
                        extra_filters=extra_filters,
                    ) or []
                except TypeError:
                    items = provider.get_catalog_items(
                        catalog_id=catalog_id,
                        media_type=media_type,
                        genre=genre,
                        page=page,
                        query=query,
                        limit=limit,
                    ) or []
            except Exception as e:
                logger.debug(f"Provider {getattr(provider, 'name', '')} get_catalog_items failed: {e}")
                items = []

        # 2. Fallback to get_main_page
        if not items and hasattr(provider, "get_main_page"):
            try:
                try:
                    all_sections = provider.get_main_page(page=page)
                except TypeError:
                    all_sections = provider.get_main_page()

                cat_sections = getattr(provider, "catalog_sections", ()) or ()
                section_meta = next((s for s in cat_sections if isinstance(s, dict) and s.get("id") == catalog_id), None)
                if not section_meta:
                    norm_cid = str(catalog_id or "").lower().replace("-", "_")
                    section_meta = next((s for s in cat_sections if isinstance(s, dict) and str(s.get("id", "")).lower().replace("-", "_") == norm_cid), None)

                wanted_section = ""
                if section_meta:
                    wanted_section = str(section_meta.get("section") or section_meta.get("name") or "").strip().lower()
                else:
                    wanted_section = str(catalog_id or "").strip().lower()

                for entry in (all_sections or []):
                    if isinstance(entry, (tuple, list)) and len(entry) >= 2:
                        s_name = str(entry[0] or "").strip().lower()
                        sec_items = entry[1]
                    elif isinstance(entry, dict):
                        s_name = str(entry.get("title") or entry.get("name") or "").strip().lower()
                        sec_items = entry.get("items") or entry.get("results") or []
                    else:
                        continue

                    if s_name == wanted_section or (wanted_section and (wanted_section in s_name or s_name in wanted_section)):
                        items = sec_items if isinstance(sec_items, list) else []
                        if s_name == wanted_section:
                            break

                if not items and all_sections and wanted_section in ("featured", "all", "popular", "home", "default", "main"):
                    first_entry = all_sections[0]
                    if isinstance(first_entry, (tuple, list)) and len(first_entry) >= 2 and isinstance(first_entry[1], list):
                        items = first_entry[1]
                    elif isinstance(first_entry, dict) and isinstance(first_entry.get("items") or first_entry.get("results"), list):
                        items = first_entry.get("items") or first_entry.get("results")
            except Exception as mp_err:
                logger.debug(f"get_main_page fallback failed for {getattr(provider, 'name', '')}: {mp_err}")

        # Client-side genre filtering if genre was requested
        g_clean = None
        if genre and str(genre).strip().lower() not in ("all", "all genres", "genre", "genres"):
            g_clean = str(genre).strip().lower()
            filtered = []
            for it in (items or []):
                if not isinstance(it, dict):
                    continue
                it_genres = [str(x).strip().lower() for x in (it.get("genres") or [])]
                it_name = str(it.get("name") or it.get("title") or "").lower()
                it_desc = str(it.get("description") or "").lower()
                if any(g_clean in g or g in g_clean for g in it_genres) or (g_clean in it_name) or (g_clean in it_desc):
                    filtered.append(it)
            if filtered:
                items = filtered
            elif hasattr(provider, "search"):
                try:
                    s_items = provider.search(g_clean) or []
                    items = s_items if s_items else []
                except Exception:
                    items = []
            else:
                items = []

        # Client-side year filtering if year was requested
        filter_year = year or (extra_filters.get("year") if isinstance(extra_filters, dict) else None)
        if filter_year and str(filter_year).strip().isdigit() and len(str(filter_year).strip()) == 4:
            y_clean = str(filter_year).strip()
            filtered = []
            for it in (items or []):
                if not isinstance(it, dict):
                    continue
                _, ext_y = clean_media_title(it.get("name") or it.get("title") or "")
                it_y = str(it.get("year") or ext_y or "")[:4]
                if it_y == y_clean:
                    filtered.append(it)
            if filtered:
                items = filtered
            elif not g_clean and hasattr(provider, "search"):
                try:
                    s_items = provider.search(y_clean) or []
                    items = [it for it in s_items if str(it.get("year") or "")[:4] == y_clean or y_clean in str(it.get("name") or "")]
                except Exception:
                    items = []
            else:
                items = []

        formatted = []
        for it in (items or []):
            if not isinstance(it, dict):
                continue
            raw_title = it.get("title") or it.get("name")
            if not raw_title:
                continue
            clean_title, extracted_year = clean_media_title(raw_title)
            final_title = clean_title or raw_title
            final_year = str(it.get("year") or extracted_year or "")
            item_id = it.get("data") or it.get("id") or f"{provider.name}:{final_title}"
            mtype = _normalize_stream_media_type(it.get("type")) or media_type or "movie"
            poster = it.get("poster_url") or it.get("medium_cover_image") or it.get("poster")
            it_genres = list(it.get("genres") or [])
            if g_clean and not any(g_clean in str(g).lower() for g in it_genres):
                it_genres.append(genre.strip().title())

            formatted.append({
                "id": str(item_id),
                "title": str(final_title),
                "year": final_year,
                "catalog_title": str(raw_title),
                "raw_title": str(raw_title),
                "original_title": str(raw_title),
                "medium_cover_image": poster or "",
                "background": it.get("background_url") or it.get("background") or "",
                "type": mtype,
                "genres": it_genres,
                "rating": str(it.get("rating") or ""),
            })
            if len(formatted) >= limit:
                break

        # Sort items if sort_by was specified in extra_filters or catalog_id
        sort_mode = None
        if isinstance(extra_filters, dict):
            sort_mode = extra_filters.get("sort_by") or extra_filters.get("sort")
        if not sort_mode and catalog_id:
            cid_lower = str(catalog_id).lower()
            if any(k in cid_lower for k in ("new", "latest", "recent", "date")):
                sort_mode = "recent"
            elif any(k in cid_lower for k in ("rating", "top-rated", "imdb", "featured")):
                sort_mode = "rating"
            elif any(k in cid_lower for k in ("popular", "trending", "top")):
                sort_mode = "popular"

        if formatted and sort_mode:
            sm = str(sort_mode).strip().lower()
            if "rating" in sm or "imdb" in sm:
                def _get_rating(it):
                    try:
                        return float(it.get("rating") or 0.0)
                    except (ValueError, TypeError):
                        return 0.0
                formatted.sort(key=_get_rating, reverse=True)
            elif "recent" in sm or "date" in sm or "year" in sm or "new" in sm:
                def _get_year(it):
                    try:
                        y = str(it.get("year") or "")[:4]
                        return int(y) if y.isdigit() else 0
                    except (ValueError, TypeError):
                        return 0
                formatted.sort(key=_get_year, reverse=True)
            elif "title" in sm or "name" in sm or "alpha" in sm or "a-z" in sm:
                formatted.sort(key=lambda it: str(it.get("title") or "").lower())

        return formatted
    except Exception as e:
        logger.debug(f"Catalog execution failed on {getattr(provider, 'name', '')}: {e}")
        return []

_TITLE_CUT_RE = re.compile(
    r"\b(?:s\d{1,2}(?:\s*e\d{1,3})?|season|seasons|complete|episode|ep\s*\d+|hindi|english|tamil|telugu|"
    r"malayalam|kannada|bengali|punjabi|marathi|gujarati|korean|japanese|chinese|dual\s*audio|multi\s*audio|"
    r"org|web(?:\s*-?\s*dl)?|webrip|bluray|hdrip|hdtc|hdcam|pre\s*hd|hq|\d{3,4}p|4k|uhd|x26[45]|hevc|esubs?)\b",
    re.I,
)


def _title_words(name):
    """Comparable title words: release tags, year, season and language markers removed."""
    clean, _year = clean_media_title(str(name or ""))
    text = re.sub(r"^\s*download\s+", "", clean or str(name or ""), flags=re.I)
    cut = _TITLE_CUT_RE.search(text)
    if cut:
        text = text[:cut.start()]
    text = re.sub(r"\((?:19|20)\d{2}\)|\b(?:19|20)\d{2}\s*$", " ", text).replace("&", " and ")
    return re.findall(r"[a-z0-9]+", text.lower().replace("'", "").replace("’", ""))


def _subtitle_prefix_ok(target_title, candidate_words):
    """True if candidate is the main title before a ':' / ' - ' subtitle ("Pushpa 2" for "Pushpa 2: The Rule")."""
    head = re.split(r"\s*[:–—]\s*|\s+-\s+", str(target_title or ""), maxsplit=1)[0]
    head_words = _title_words(head)
    return bool(head_words) and head_words == candidate_words and len(head_words) < len(_title_words(target_title))


def _candidate_seasons(name):
    """Seasons a release name says it contains, or None if it does not say."""
    text = str(name or "")
    seasons = set()
    for a, b in re.findall(r"season[s]?\s*(\d{1,2})\s*(?:[-–—&]|to)\s*(\d{1,2})", text, re.I):
        seasons.update(range(int(a), int(b) + 1))
    for a, b in re.findall(r"\bs(\d{1,2})\s*[-–—]\s*s?(\d{1,2})\b", text, re.I):
        seasons.update(range(int(a), int(b) + 1))
    seasons.update(int(x) for x in re.findall(r"season\s*(\d{1,2})\b", text, re.I))
    seasons.update(int(x) for x in re.findall(r"\bs(\d{1,2})(?:e\d{1,3})?\b", text, re.I))
    return seasons or None


def _stream_title_match(target_titles, candidate_name, requested_year=None, candidate_year=None,
                        media_type="movie", season=None):
    """Strict check that a search result is the requested title, not just similar text.

    Returns a score (higher is better) or None. Word-for-word equality is required:
    "Love" never matches "Love Aaj Kal", and "Love Aaj Kal" never matches "Love Aaj Kal 2".
    Movies must agree on the year (+-1) when both are known; a shortened title
    ("Pushpa 2" for "Pushpa 2: The Rule") is accepted only with a confirmed year.
    Series must contain the requested season when the name lists seasons.
    """
    cand_words = _title_words(candidate_name)
    if not cand_words:
        return None
    is_series = str(media_type or "").lower() in ("series", "tv", "show", "shows", "anime")
    years_known = bool(requested_year and candidate_year)
    year_ok = (not years_known) or abs(int(requested_year) - int(candidate_year)) <= 1
    if not is_series and not year_ok:
        return None
    if is_series and season is not None:
        seasons = _candidate_seasons(candidate_name)
        if seasons is not None and int(season) not in seasons:
            return None
    best = None
    for target in target_titles:
        if not target:
            continue
        if _title_words(target) == cand_words:
            score = 80 + (20 if years_known and year_ok else 0)
        elif not is_series and years_known and _subtitle_prefix_ok(target, cand_words):
            score = 60
        else:
            continue
        best = max(best or 0, score)
    return best


_ADULT_MARKERS_RE = re.compile(
    r"(?<![a-z0-9])(18\+|xxx|adult|porn\w*|erotic\w*|softcore|nude|nudity|ullu|hotshots?|primeshots|kooku|"
    r"nuefliks|hotx|besharams|triflicks|neonx|voovi|hot\s+web\s*series|uncut\s+(?:web\s*series|short\s*film))(?![a-z0-9])",
    re.I,
)


def _looks_adult(*texts):
    return any(_ADULT_MARKERS_RE.search(str(t or "").replace("-", " ").replace("_", " ")) for t in texts)


def _candidate_url(data):
    s = str(data or "")
    i = s.find("http")
    return s[i:].split("#")[0].strip() if i >= 0 else ""


def _verify_candidate_page(match_data, imdb_id, norm_type, target_titles, candidate_name,
                           requested_year=None, candidate_year=None, season=None):
    """Second, evidence-based check before a title-search result is used for streams.

    Only an IMDb ID can prove a title-search result is the requested film: the
    post must link the requested IMDb ID (collection pages listing several films
    are refused). Without an ID on the page, or without a requested IMDb ID, the
    result is never used; such sites only serve their own catalog cards.
    """
    url = _candidate_url(match_data)
    html = ""
    if url:
        try:
            html = _http_get_text(url, timeout=8.0) or ""
        except Exception:
            html = ""
    page_ids = set(re.findall(r"imdb\.com/title/(tt\d{7,9})", html))
    requested_tt = str(imdb_id) if imdb_id and str(imdb_id).startswith("tt") else ""
    if requested_tt and page_ids:
        return requested_tt in page_ids and len(page_ids) <= 2

    # No ID to compare: a title/year/season match is only a guess, and guesses have
    # put a different (even adult) film on screen. Refuse instead.
    return False


def execute_provider_streams(provider, imdb_id=None, media_type="movie", season=None, episode=None, title=None, year=None, tmdb_id=None, catalog_title=None, timeout=15.0):
    p_name = getattr(provider, "name", "Scraper")
    p_id = getattr(provider, "id", f"custom.{p_name.lower()}")

    # 1. Direct item/route resolution if imdb_id is this provider's data URL or ID
    target_data = None
    if imdb_id and isinstance(imdb_id, str):
        s_id = imdb_id.strip()
        p_prefix = p_name.lower().replace(" ", "").replace("provider", "")
        p_id_clean = p_id.lower().replace("custom.", "")
        if (
            s_id.startswith("http")
            or s_id.startswith("{")
            or f"{p_prefix}:" in s_id.lower()
            or f"{p_id_clean}:" in s_id.lower()
            or p_id.lower() in s_id.lower()
        ):
            target_data = s_id.split(":", 1)[1] if (":" in s_id and not s_id.startswith("http") and not s_id.startswith("{")) else s_id

    if target_data:
        norm_type = _normalize_stream_media_type(media_type) or "movie"
        # A. Try provider.load first (e.g. CastleTV, CNCVerse, etc. that have two-stage load)
        if hasattr(provider, "load") and hasattr(provider, "load_links"):
            try:
                loaded = provider.load(target_data)
                if loaded and isinstance(loaded, dict):
                    episodes = loaded.get("episodes") or []
                    target_ep_data = None
                    if norm_type == "series" and season is not None and episode is not None:
                        for ep in episodes:
                            if int(ep.get("season", 1)) == int(season) and int(ep.get("episode", 1)) == int(episode):
                                target_ep_data = ep.get("data")
                                break
                    if not target_ep_data and episodes:
                        target_ep_data = episodes[0].get("data")
                    if target_ep_data:
                        sources = provider.load_links(target_ep_data, season=season, episode=episode) or []
                        if sources:
                            out = []
                            for s in sources:
                                if not isinstance(s, dict) or not s.get("url"):
                                    continue
                                q = str(s.get("quality") or "720p")
                                s_name = s.get("name") or p_name
                                out.append({
                                    "name": s_name,
                                    "title": f"{s_name} {q}".strip(),
                                    "url": s["url"],
                                    "quality": q,
                                    "headers": s.get("headers") or {"User-Agent": DEFAULT_USER_AGENT},
                                    "is_hls": s.get("is_hls", ".m3u8" in s["url"]),
                                    "is_dash": s.get("is_dash", False),
                                    "subtitles": s.get("subtitles", []),
                                })
                            if out:
                                return out
            except Exception as e:
                logger.debug(f"Direct provider.load failed on {p_name}: {e}")

        # B. Try direct provider.load_links (WordPress scrapers: DudeFilms, Bollyflix, Vegamovies, etc.)
        if hasattr(provider, "load_links"):
            try:
                sources = provider.load_links(target_data, season=season, episode=episode) or []
                if sources:
                    out = []
                    for s in sources:
                        if not isinstance(s, dict) or not s.get("url"):
                            continue
                        q = str(s.get("quality") or "720p")
                        s_name = s.get("name") or p_name
                        out.append({
                            "name": s_name,
                            "title": f"{s_name} {q}".strip(),
                            "url": s["url"],
                            "quality": q,
                            "headers": s.get("headers") or {"User-Agent": DEFAULT_USER_AGENT},
                            "is_hls": s.get("is_hls", ".m3u8" in s["url"]),
                            "is_dash": s.get("is_dash", False),
                            "subtitles": s.get("subtitles", []),
                        })
                    if out:
                        return out
            except Exception as e:
                logger.debug(f"Direct link resolution failed on {p_name}: {e}")

    # Catalog plugins serve ONLY their own catalog cards. Searching this site by
    # title for any other film is never done: that is how unrelated (even adult)
    # films got matched. Other films get streams from ID-based plugins/torrents.
    if not target_data:
        return []

    # 2. Resolve title from Cinemeta or URL slug if missing
    if not title and imdb_id and str(imdb_id).startswith("tt"):
        r_title, r_year = resolve_imdb_title_and_year(imdb_id, media_type)
        if r_title:
            title = r_title
            if not year and r_year:
                year = r_year

    if not title and imdb_id and ("http://" in str(imdb_id) or "https://" in str(imdb_id)):
        url_part = str(imdb_id).split(":", 1)[1] if (":" in str(imdb_id) and not str(imdb_id).startswith("http")) else str(imdb_id)
        path = urllib.parse.urlparse(url_part).path.strip("/")
        slug = path.split("/")[-1] if "/" in path else path
        if slug:
            extracted_t, extracted_y = clean_media_title(slug.replace("-", " ").replace("_", " "))
            if extracted_t:
                title = extracted_t
                if not year and extracted_y:
                    year = extracted_y

    if not title:
        return []

    # Clean the title of release groups, audio/codec tags, and branding
    clean_title, extracted_year = clean_media_title(title)
    search_title = clean_title or title
    if not year and extracted_year:
        year = extracted_year

    norm_type = _normalize_stream_media_type(media_type) or "movie"
    requested_year = _extract_media_year(year, search_title)

    # 3. Title-based get_streams_for_media cannot prove which film it found (no IDs),
    #    so it is never used for other items: only this provider's own catalog cards.
    if target_data and hasattr(provider, "get_streams_for_media"):
        try:
            direct_sources = provider.get_streams_for_media(
                title=search_title,
                media_type=norm_type,
                year=year,
                season=season,
                episode=episode,
                imdb_id=imdb_id,
            )
            if direct_sources:
                out = []
                for s in direct_sources:
                    out.append({
                        "name": s.get("name") or p_name,
                        "title": s.get("title") or s.get("name") or "Stream",
                        "url": s.get("url"),
                        "magnet": s.get("magnet"),
                        "infoHash": s.get("infoHash") or s.get("info_hash"),
                        "fileIdx": s.get("fileIdx") or s.get("file_idx"),
                        "quality": str(s.get("quality") or "1080p"),
                        "headers": s.get("headers") or {},
                        "is_hls": s.get("is_hls", False),
                        "is_dash": s.get("is_dash", False),
                        "seeders": s.get("seeders", s.get("seeds", 0)),
                        "size": s.get("size"),
                    })
                return out
        except Exception:
            pass

    if not hasattr(provider, "search") or not hasattr(provider, "load") or not hasattr(provider, "load_links"):
        return []

    queries = [search_title]
    if requested_year:
        queries.append(f"{search_title} {requested_year}")
    if norm_type == "series" and season is not None and episode is not None:
        try:
            queries.append(f"{search_title} S{int(season):02d}E{int(episode):02d}")
        except Exception:
            pass
    if title != search_title:
        queries.append(title)

    attempted_data = set()
    found_streams = []

    for query in dict.fromkeys(queries):
        try:
            search_items = provider.search(query) or []
        except Exception:
            continue
        if not search_items:
            continue

        scored = []
        for order, item in enumerate(search_items):
            if not isinstance(item, dict) or not item.get("data"):
                continue
            data_key = str(item["data"])
            if data_key in attempted_data:
                continue
            candidate_name = str(item.get("name") or "").strip()
            candidate_year = _extract_media_year(item.get("year"), candidate_name)

            if imdb_id and str(imdb_id).startswith("tt") and str(imdb_id) in data_key:
                score = 200  # the result carries the requested IMDb ID itself
            else:
                # Title text alone is not proof: require the exact title (and year
                # for movies / season for series), never a similar or longer title.
                score = _stream_title_match(
                    (search_title, title, catalog_title),
                    candidate_name,
                    requested_year=requested_year,
                    candidate_year=candidate_year,
                    media_type=norm_type,
                    season=season,
                )
                if score is None:
                    continue
            scored.append((score, order, item))

        scored.sort(key=lambda c: (-c[0], c[1]))
        matches = [it for _, _, it in scored[:3]]

        for match in matches:
            match_data = str(match.get("data") or "")
            if not match_data or match_data in attempted_data:
                continue
            attempted_data.add(match_data)
            match_name = str(match.get("name") or "")
            if not _verify_candidate_page(
                match_data, imdb_id, norm_type, (search_title, title, catalog_title), match_name,
                requested_year=requested_year,
                candidate_year=_extract_media_year(match.get("year"), match_name),
                season=season,
            ):
                continue

            try:
                loaded = provider.load(match_data)
            except Exception:
                continue
            if not isinstance(loaded, dict):
                continue

            link_data = match_data
            if norm_type == "series":
                episodes = loaded.get("episodes") or []
                for ep in episodes:
                    ep_s = ep.get("season")
                    ep_e = ep.get("episode")
                    req_s = int(season) if season is not None else 1
                    req_e = int(episode) if episode is not None else 1
                    if (ep_s in (req_s, None) or req_s == 1) and ep_e == req_e:
                        link_data = ep.get("data") or match_data
                        break
            else:
                link_data = loaded.get("data") or match_data

            try:
                sources = provider.load_links(link_data, season=season, episode=episode) or []
            except Exception:
                sources = []

            for s in sources:
                if not isinstance(s, dict) or not s.get("url"):
                    continue
                q = str(s.get("quality") or "720p")
                s_name = s.get("name") or p_name
                found_streams.append({
                    "name": s_name,
                    "title": f"{s_name} {q}".strip(),
                    "url": s["url"],
                    "quality": q,
                    "headers": s.get("headers") or {"User-Agent": DEFAULT_USER_AGENT},
                    "is_hls": s.get("is_hls", ".m3u8" in s["url"]),
                    "is_dash": s.get("is_dash", False),
                    "subtitles": s.get("subtitles", []),
                })

            if found_streams:
                return found_streams

    return found_streams

# --- End bundled helpers ---


class Scraper:
    id = "custom.cncverse"
    name = "CNCVerse"
    version = "1.0.0"
    description = "Movies, series, and cartoons from CNCVerse."
    author = "PopcornBox Community"
    media_types = ["movie", "series"]
    capabilities = ['stream']

    def __init__(self):
        self._provider = CNCVerseCloudStreamProvider()
        self.catalog_sections = getattr(self._provider, "catalog_sections", [])

    def get_catalog_items(self, catalog_id="latest-movies", media_type="movie", genre=None, page=1, query=None, limit=50, year=None, extra_filters=None, **kwargs):
        return execute_provider_catalog(
            self._provider,
            catalog_id=catalog_id,
            media_type=media_type,
            genre=genre,
            page=page,
            query=query,
            limit=limit,
            year=year,
            extra_filters=extra_filters,
            **kwargs,
        )

    def get_streams(self, imdb_id, media_type="movie", season=None, episode=None, title=None, year=None, tmdb_id=None, **kwargs):
        return execute_provider_streams(
            self._provider,
            imdb_id=imdb_id,
            media_type=media_type,
            season=season,
            episode=episode,
            title=title,
            year=year,
            tmdb_id=tmdb_id,
            **kwargs,
        )


class CNCVerseCloudStreamProvider(BaseProvider):
    id = "https://raw.githubusercontent.com/NivinCNC/CNCVerse-Cloud-Stream-Extension/builds/CNC.json#CNC Verse"
    name = "CNC Verse"
    supported_types = ["movie", "series", "tv", "all"]

    _cached_cookie = None
    _cached_cookie_time = 0
    _cached_api_base = None
    _cached_api_base_time = 0
    _cached_usertoken = None
    _cached_usertoken_time = 0
    _stream_cache = {}

    def _get_api_base(self):
        now = time.time()
        if self._cached_api_base and (now - self._cached_api_base_time) < 86400:
            return self._cached_api_base
        base = "https://tv.imgcdn.kim"
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:136.0) Gecko/20100101 Firefox/136.0 /OS.Gatu v1.0",
                "Accept": "application/json, text/plain, */*",
            }
            req = urllib.request.Request("https://mobiledetects.com/checknewtv.php", headers=headers)
            with urllib.request.urlopen(req, timeout=4.0) as r:
                res = json.loads(r.read().decode("utf-8"))
            if res.get("token_hash"):
                decoded = base64.b64decode(res["token_hash"]).decode("utf-8").strip()
                if decoded.startswith("http"):
                    base = decoded
        except Exception:
            pass
        self._cached_api_base = base
        self._cached_api_base_time = now
        return self._cached_api_base

    def _get_cookie(self):
        now = time.time()
        if self._cached_cookie and (now - self._cached_cookie_time) < 86400:
            return self._cached_cookie

        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Origin": "https://net22.cc",
            "Referer": "https://net22.cc/verify2",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
        }
        data = urllib.parse.urlencode({"g-recaptcha-response": str(uuid.uuid4())}).encode("utf-8")
        req = urllib.request.Request("https://net52.cc/verify.php", data=data, headers=headers)

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        opener = urllib.request.build_opener(_NoRedirect)
        try:
            r = opener.open(req, timeout=6.0)
            cookies = r.headers.get_all("Set-Cookie") or []
        except urllib.error.HTTPError as e:
            cookies = e.headers.get_all("Set-Cookie") or []
        except Exception:
            cookies = []

        for c in cookies:
            if "t_hash_t=" in c:
                val = c.split("t_hash_t=")[1].split(";")[0]
                self._cached_cookie = f"t_hash_t={val}"
                self._cached_cookie_time = now
                return self._cached_cookie
        return ""

    def _get_usertoken(self):
        now = time.time()
        if self._cached_usertoken and (now - self._cached_usertoken_time) < 600:
            return self._cached_usertoken
        api_base = self._get_api_base()
        try:
            headers = {
                "Accept": "application/json, text/plain, */*",
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Connection": "Keep-Alive",
                "Expires": "0",
                "Otp": "111111",
                "Pragma": "no-cache",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:136.0) Gecko/20100101 Firefox/136.0 /OS.Gatu v1.0",
            }
            req = urllib.request.Request(f"{api_base}/newtv/otp.php", headers=headers)
            with urllib.request.urlopen(req, timeout=5.0) as r:
                res = json.loads(r.read().decode("utf-8"))
            token = res.get("usertoken")
            if token:
                self._cached_usertoken = token
                self._cached_usertoken_time = now
                return self._cached_usertoken
        except Exception as e:
            logger.debug(f"CNC Verse OTP token fetch failed: {e}")
        return ""

    def _get_headers(self, ott="nf"):
        cookie = self._get_cookie()
        full_cookie = f"{cookie}; hd=on; ott={ott}" if cookie else f"hd=on; ott={ott}"
        return {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:136.0) Gecko/20100101 Firefox/136.0 /OS.GatuNewTV v1.0",
            "Referer": "https://net52.cc/home",
            "Cookie": full_cookie,
            "X-Requested-With": "NetmirrorNewTV v1.0",
            "Accept": "application/json, text/plain, */*",
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
            "Ott": ott,
        }

    def _get_player_headers(self, ott="nf"):
        headers = self._get_headers(ott)
        headers["Referer"] = "https://net52.cc/"
        usertoken = self._get_usertoken()
        if usertoken:
            headers["Usertoken"] = usertoken
        return headers

    def search(self, query):
        if not query or not query.strip():
            return []
        clean_q = query.strip()
        t = int(time.time())
        items = []
        for ott, path in [("pv", "/mobile/pv/search.php"), ("nf", "/mobile/search.php"), ("hs", "/mobile/hs/search.php")]:
            url = f"https://net52.cc{path}?s={urllib.parse.quote(clean_q)}&t={t}"
            try:
                req = urllib.request.Request(url, headers=self._get_headers(ott))
                with urllib.request.urlopen(req, timeout=5.0) as r:
                    res = json.loads(r.read().decode("utf-8"))
                if res.get("status") == "n" or res.get("head") == "Top Searches":
                    continue
                for item in res.get("searchResult", []):
                    item_id = item.get("id")
                    item_title = item.get("t")
                    if item_id and item_title and matches_all_query_terms(clean_q, item_title):
                        items.append({
                            "provider_id": self.id,
                            "data": json.dumps({"id": str(item_id), "title": item_title, "ott": ott, "year": item.get("y")}),
                            "name": f"{item_title} ({item.get('y') or 'CNCVerse'})",
                            "type": CloudStreamTvType.Movie if ott == "pv" else CloudStreamTvType.TvSeries,
                            "poster_url": None,
                            "background_url": None,
                            "description": f"{item_title} on CNCVerse",
                            "year": int(item.get("y")) if str(item.get("y", "")).isdigit() else None,
                            "rating_percent": None,
                            "tags": ["CNCVerse", ott.upper()],
                            "episodes": [],
                        })
                if items:
                    break
            except Exception as e:
                logger.debug(f"CNC Verse search failed for {ott}: {e}")
        return items

    def get_streams_for_media(self, title, media_type, year=None, season=None, episode=None, imdb_id=None):
        if not title or not title.strip():
            return []
        clean_title = title.strip()
        norm_type = media_type.lower() if media_type else "movie"

        cache_key = (clean_title.lower(), norm_type, str(year or ""), season, episode)
        now = time.time()
        cached = self._stream_cache.get(cache_key)
        if cached:
            ts, cached_streams = cached
            if (now - ts) < 1800:
                return cached_streams

        t = int(time.time())
        api_base = self._get_api_base()

        ott_candidates = [
            ("nf", "/mobile/search.php", "/mobile/post.php", "/mobile/episodes.php"),
            ("pv", "/mobile/pv/search.php", "/mobile/pv/post.php", "/mobile/pv/episodes.php"),
            ("hs", "/mobile/hs/search.php", "/mobile/hs/post.php", "/mobile/hs/episodes.php")
        ]

        norm_query = re.sub(r"[^\w\s]", "", clean_title.lower())
        query_words = set(norm_query.split())

        for ott, s_path, post_path, ep_path in ott_candidates:
            url = f"https://net52.cc{s_path}?s={urllib.parse.quote(clean_title)}&t={t}"
            try:
                req = urllib.request.Request(url, headers=self._get_headers(ott))
                with urllib.request.urlopen(req, timeout=5.0) as r:
                    res = json.loads(r.read().decode("utf-8"))
                if res.get("status") == "n" or res.get("head") == "Top Searches":
                    continue
                search_results = res.get("searchResult") or []
                if not search_results:
                    continue

                target_id = None
                for cand in search_results:
                    cand_raw = cand.get("t") or ""
                    cand_year = _extract_media_year(cand.get("y"), cand_raw)
                    if norm_type not in ("series", "tv", "show", "shows", "anime") and not (_extract_media_year(year, clean_title) and cand_year):
                        continue  # movies need an explicit matching year: same-name films exist
                    if _looks_adult(cand_raw) and not _looks_adult(clean_title):
                        continue
                    if cand_raw and _stream_title_match((clean_title,), cand_raw, requested_year=_extract_media_year(year, clean_title),
                                                         candidate_year=_extract_media_year(cand.get("y"), cand_raw),
                                                         media_type=norm_type, season=season) is not None:
                        target_id = cand.get("id")
                        break

                if not target_id:
                    continue

                if norm_type == "movie":
                    p_url = f"{api_base}/newtv/player.php?id={target_id}"
                    p_req = urllib.request.Request(p_url, headers=self._get_player_headers(ott))
                    with urllib.request.urlopen(p_req, timeout=5.0) as pr:
                        p_data = json.loads(pr.read().decode("utf-8"))
                    vlink = p_data.get("video_link")
                    if vlink and ("?in=" not in vlink or "stop abusing" in vlink):
                        # Retry once with refreshed token
                        self._cached_usertoken = None
                        try:
                            p_req = urllib.request.Request(p_url, headers=self._get_player_headers(ott))
                            with urllib.request.urlopen(p_req, timeout=5.0) as pr:
                                p_data = json.loads(pr.read().decode("utf-8"))
                            vlink = p_data.get("video_link")
                        except Exception:
                            pass
                    if vlink and vlink.startswith("http") and "?in=" in vlink and "stop abusing" not in vlink:
                        res_streams = [{
                            "name": f"CNCVerse [{ott.upper()} 1080p HLS]",
                            "title": f"{clean_title} · {ott.upper()} Multi-Audio HLS",
                            "url": vlink,
                            "is_hls": True,
                            "is_http": True,
                            "is_torrent": False,
                            "quality": "1080p",
                            "headers": {
                                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:136.0) Gecko/20100101 Firefox/136.0 /OS.GatuNewTV v1.0",
                                "Referer": "https://net52.cc/"
                            }
                        }]
                        self._stream_cache[cache_key] = (now, res_streams)
                        return res_streams
                else:
                    post_url = f"https://net52.cc{post_path}?id={target_id}&t={t}"
                    post_req = urllib.request.Request(post_url, headers=self._get_headers(ott))
                    with urllib.request.urlopen(post_req, timeout=5.0) as pr:
                        p_data = json.loads(pr.read().decode("utf-8"))

                    target_ep_id = None
                    target_s = season if season is not None else 1
                    target_e = episode if episode is not None else 1

                    seasons = p_data.get("season") or []
                    for s_obj in seasons:
                        if str(s_obj.get("s")) == str(target_s):
                            season_id = s_obj.get("id")
                            ep_url = f"https://net52.cc{ep_path}?s={season_id}&t={t}"
                            ep_req = urllib.request.Request(ep_url, headers=self._get_headers(ott))
                            with urllib.request.urlopen(ep_req, timeout=5.0) as er:
                                ep_data = json.loads(er.read().decode("utf-8"))
                            for ep in ep_data.get("episodes") or []:
                                ep_num = str(ep.get("ep") or "").replace("E", "")
                                if ep_num == str(target_e):
                                    target_ep_id = ep.get("id")
                                    break
                            break

                    if not target_ep_id and p_data.get("episodes"):
                        for ep in p_data.get("episodes"):
                            if ep:
                                ep_num = str(ep.get("ep") or "").replace("E", "")
                                if ep_num == str(target_e):
                                    target_ep_id = ep.get("id")
                                    break

                    if target_ep_id:
                        p_url = f"{api_base}/newtv/player.php?id={target_ep_id}"
                        p_req = urllib.request.Request(p_url, headers=self._get_player_headers(ott))
                        with urllib.request.urlopen(p_req, timeout=5.0) as pr:
                            p_data = json.loads(pr.read().decode("utf-8"))
                        vlink = p_data.get("video_link")
                        if vlink and ("?in=" not in vlink or "stop abusing" in vlink):
                            self._cached_usertoken = None
                            try:
                                p_req = urllib.request.Request(p_url, headers=self._get_player_headers(ott))
                                with urllib.request.urlopen(p_req, timeout=5.0) as pr:
                                    p_data = json.loads(pr.read().decode("utf-8"))
                                vlink = p_data.get("video_link")
                            except Exception:
                                pass
                        if vlink and vlink.startswith("http") and "?in=" in vlink and "stop abusing" not in vlink:
                            res_streams = [{
                                "name": f"CNCVerse [{ott.upper()} S{target_s:02d}E{target_e:02d} HLS]",
                                "title": f"{clean_title} S{target_s:02d}E{target_e:02d} · {ott.upper()} Multi-Audio HLS",
                                "url": vlink,
                                "is_hls": True,
                                "is_http": True,
                                "is_torrent": False,
                                "quality": "1080p",
                                "headers": {
                                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:136.0) Gecko/20100101 Firefox/136.0 /OS.GatuNewTV v1.0",
                                    "Referer": "https://net52.cc/"
                                }
                            }]
                            self._stream_cache[cache_key] = (now, res_streams)
                            return res_streams
            except Exception as e:
                logger.debug(f"CNC Verse stream resolution failed for {ott}: {e}")

        self._stream_cache[cache_key] = (now, [])
        return []

    def load(self, data_str):
        try:
            data = json.loads(data_str) if isinstance(data_str, str) and data_str.startswith("{") else {"id": data_str}
        except Exception:
            data = {"id": data_str}
        item_id = data.get("id")
        ott = data.get("ott", "nf")
        title = data.get("title") or "CNCVerse Media"
        episodes = []
        if item_id:
            try:
                t = int(time.time())
                ep_url = f"https://net52.cc/mobile/{ott}/episodes.php?s={item_id}&series=1&t={t}"
                req = urllib.request.Request(ep_url, headers=self._get_headers(ott))
                with urllib.request.urlopen(req, timeout=4.0) as r:
                    ep_data = json.loads(r.read().decode("utf-8"))
                for s_key, ep_list in (ep_data.get("episodes") or {}).items():
                    s_num = int(s_key) if str(s_key).isdigit() else 1
                    for ep in (ep_list or []):
                        ep_id = ep.get("id")
                        e_num = int(ep.get("ep", 1)) if str(ep.get("ep", "")).isdigit() else 1
                        if ep_id:
                            episodes.append({
                                "data": json.dumps({"id": str(ep_id), "ott": ott, "is_episode": True}),
                                "name": ep.get("t") or f"Episode {e_num}",
                                "season": s_num,
                                "episode": e_num,
                            })
            except Exception:
                pass

        return {
            "provider_id": self.id,
            "data": data_str,
            "name": title,
            "type": CloudStreamTvType.TvSeries if episodes else CloudStreamTvType.Movie,
            "poster_url": None,
            "background_url": None,
            "description": f"{title} on CNCVerse",
            "year": data.get("year"),
            "rating_percent": None,
            "tags": ["CNCVerse", ott.upper()],
            "episodes": episodes,
        }

    def load_links(self, data_str, season=None, episode=None):
        try:
            data = json.loads(data_str) if isinstance(data_str, str) and data_str.startswith("{") else {"id": data_str}
        except Exception:
            data = {"id": data_str}
        item_id = data.get("id")
        ott = data.get("ott", "nf")
        if not item_id or data.get("is_series"):
            return []
        api_base = self._get_api_base()
        p_url = f"{api_base}/newtv/player.php?id={item_id}"
        try:
            req = urllib.request.Request(p_url, headers=self._get_player_headers(ott))
            with urllib.request.urlopen(req, timeout=5.0) as pr:
                p_data = json.loads(pr.read().decode("utf-8"))
            vlink = p_data.get("video_link")
            if vlink and ("?in=" not in vlink or "stop abusing" in vlink):
                self._cached_usertoken = None
                req = urllib.request.Request(p_url, headers=self._get_player_headers(ott))
                with urllib.request.urlopen(req, timeout=5.0) as pr:
                    p_data = json.loads(pr.read().decode("utf-8"))
                vlink = p_data.get("video_link")

            if vlink and vlink.startswith("http") and "?in=" in vlink and "stop abusing" not in vlink:
                return [{
                    "name": f"CNCVerse [{ott.upper()} 1080p HLS]",
                    "title": f"CNCVerse · {ott.upper()} Multi-Audio HLS",
                    "url": vlink,
                    "is_hls": True,
                    "is_http": True,
                    "is_torrent": False,
                    "quality": "1080p",
                    "headers": {
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:136.0) Gecko/20100101 Firefox/136.0 /OS.GatuNewTV v1.0",
                        "Referer": "https://net52.cc/"
                    }
                }]
        except Exception:
            pass
        return []



