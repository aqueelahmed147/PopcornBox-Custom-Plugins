"""PopcornBox custom scraper for CastleTV.

Turkish, Asian, and international movies and series from CastleTV.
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
from concurrent.futures import ThreadPoolExecutor

logger = logging.getLogger("PopcornBox.Plugin.CastleTV")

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
                # A provider whose page 1 already holds every home row is
                # paged here, by slicing the section, not by home page.
                all_rows = bool(getattr(provider, "main_page_has_all_rows", False))
                try:
                    all_sections = provider.get_main_page(page=1 if all_rows else page)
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

                def _find_section(sections):
                    found = []
                    for entry in (sections or []):
                        if isinstance(entry, (tuple, list)) and len(entry) >= 2:
                            s_name = str(entry[0] or "").strip().lower()
                            sec_items = entry[1]
                        elif isinstance(entry, dict):
                            s_name = str(entry.get("title") or entry.get("name") or "").strip().lower()
                            sec_items = entry.get("items") or entry.get("results") or []
                        else:
                            continue

                        if s_name == wanted_section or (wanted_section and (wanted_section in s_name or s_name in wanted_section)):
                            found = sec_items if isinstance(sec_items, list) else []
                            if s_name == wanted_section:
                                break
                    return found

                items = _find_section(all_sections)

                if not items and all_sections and wanted_section in ("featured", "all", "popular", "home", "default", "main"):
                    first_entry = all_sections[0]
                    if isinstance(first_entry, (tuple, list)) and len(first_entry) >= 2 and isinstance(first_entry[1], list):
                        items = first_entry[1]
                    elif isinstance(first_entry, dict) and isinstance(first_entry.get("items") or first_entry.get("results"), list):
                        items = first_entry.get("items") or first_entry.get("results")
                if all_rows and items:
                    start = (max(1, int(page or 1)) - 1) * int(limit or 50)
                    items = list(items)[start:start + int(limit or 50)]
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

def aes_128_cbc_decrypt(ciphertext: bytes, key: bytes, iv: bytes) -> bytes:
    """Decrypt AES-128-CBC with PKCS7 unpadding using cryptography, Crypto, or openssl CLI."""
    if not ciphertext or not key or not iv:
        return b""
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.primitives import padding
        cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
        decryptor = cipher.decryptor()
        dec = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        return unpadder.update(dec) + unpadder.finalize()
    except Exception:
        pass

    try:
        from Crypto.Cipher import AES
        cipher = AES.new(key, AES.MODE_CBC, iv)
        dec = cipher.decrypt(ciphertext)
        if dec:
            pad_len = dec[-1]
            if 1 <= pad_len <= 16:
                dec = dec[:-pad_len]
            return dec
    except Exception:
        pass

    try:
        import subprocess
        cmd = ["openssl", "enc", "-d", "-aes-128-cbc", "-K", key.hex(), "-iv", iv.hex()]
        proc = subprocess.run(cmd, input=ciphertext, capture_output=True, timeout=5.0)
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout
    except Exception:
        pass

    return b""

# --- End bundled helpers ---



class Scraper:
    id = "custom.castletv"
    name = "CastleTV"
    version = "1.0.0"
    description = "Turkish, Asian, and international movies and series from CastleTV."
    author = "PopcornBox Community"
    media_types = ["movie", "series"]
    capabilities = ['stream', 'catalog']

    def __init__(self):
        self._provider = CastleTvCloudStreamProvider()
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


def _castle_year(publish_ms):
    """Release year from CastleTV's publishTime (epoch milliseconds)."""
    try:
        return time.gmtime(int(publish_ms) / 1000).tm_year if publish_ms else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


class CastleTvCloudStreamProvider(BaseProvider):
    id = "https://raw.githubusercontent.com/NivinCNC/CNCVerse-Cloud-Stream-Extension/builds/CNC.json#CastleTvProvider"
    name = "Castle TV"
    supported_types = ["movie", "series", "tv", "all"]
    # One "home" request lists every row; page through a row 50 cards at a time.
    main_page_has_all_rows = True
    catalog_sections = (
        {"id": "featured", "name": "Featured", "section": "Featured", "type": "all", "supports_pagination": False},
        {"id": "popular-movies", "name": "Popular Movies", "section": "Watch Popular Movies", "type": "movie", "supports_pagination": True},
        {"id": "popular-series", "name": "Popular Series", "section": "Popular WebSeries", "type": "series", "supports_pagination": True},
        {"id": "trending", "name": "Trending Now", "section": "Most Watching Trending Now", "type": "all", "supports_pagination": True},
        {"id": "upcoming", "name": "Upcoming", "section": "Upcoming", "type": "all", "supports_pagination": True},
        {"id": "international", "name": "International Films", "section": "Hottest International Film 🔥", "type": "movie", "supports_pagination": True},
        {"id": "marvel", "name": "Marvel Universe", "section": "Marvel Universe", "type": "all", "supports_pagination": True},
        {"id": "recommended", "name": "Recommended", "section": "Recommended for You", "type": "all", "supports_pagination": True},
        {"id": "romantic", "name": "Romantic Movies & Series", "section": "Most Romantic Movie&Series", "type": "all", "supports_pagination": True},
        {"id": "bollywood-movies", "name": "Bollywood Movies", "section": "Bollywood Movie", "type": "movie", "supports_pagination": True},
        {"id": "tollywood-movies", "name": "Tollywood Movies", "section": "Tollywood Movies", "type": "movie", "supports_pagination": True},
        {"id": "comedy", "name": "Popular Comedy", "section": "Popular Comedy", "type": "movie", "supports_pagination": True},
        {"id": "horror", "name": "Horror, Supernatural & Thriller", "section": "Horror, Supernatural & Thriller", "type": "all", "supports_pagination": True},
        {"id": "crime", "name": "Crime, Investigation & Mystery", "section": "Crime, Investigation & Mystery", "type": "all", "supports_pagination": True},
        {"id": "fantasy", "name": "Fantasy and Adventure", "section": "Fantasy and Adventure", "type": "all", "supports_pagination": True},
        {"id": "reality-shows", "name": "Reality Shows", "section": "Reality Shows", "type": "series", "supports_pagination": True},
        {"id": "short-shows", "name": "Short Shows", "section": "Crazy Short Shows", "type": "series", "supports_pagination": True},
        {"id": "erotic-series", "name": "Erotic Series", "section": "Hot Erotic Series", "type": "series", "supports_pagination": True, "is_adult": True},
    )

    _MAIN_URL = "https://api.hlowb.com"
    _KEY_SUFFIX = b"T!BgJB"
    _cached_sec_key = None
    _cached_sec_key_time = 0
    _stream_cache = {}

    def _get_security_key(self):
        now = time.time()
        if self._cached_sec_key and (now - self._cached_sec_key_time) < 3600:
            return self._cached_sec_key
        url = f"{self._MAIN_URL}/v0.1/system/getSecurityKey/1?channel=IndiaA&clientType=1&lang=en-US"
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "application/json, text/plain, */*",
        }
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=5.0, context=_SSL_CONTEXT) as r:
                data = json.loads(r.read().decode("utf-8"))
            key = data.get("data")
            if key:
                self._cached_sec_key = key
                self._cached_sec_key_time = now
                return self._cached_sec_key
        except Exception as e:
            logger.debug(f"Castle TV security key fetch failed: {e}")
        return self._cached_sec_key or ""

    def _derive_key(self, api_key_b64):
        api_bytes = base64.b64decode(api_key_b64)
        key_mat = api_bytes + self._KEY_SUFFIX
        if len(key_mat) < 16:
            key_mat = key_mat + bytes(16 - len(key_mat))
        elif len(key_mat) > 16:
            key_mat = key_mat[:16]
        return key_mat

    def _decrypt(self, encrypted_b64, api_key_b64):
        if not encrypted_b64 or not api_key_b64:
            return ""
        try:
            key = self._derive_key(api_key_b64)
            iv = key
            enc_data = base64.b64decode(encrypted_b64)
            dec = aes_128_cbc_decrypt(enc_data, key, iv)
            if dec:
                return dec.decode("utf-8", errors="ignore")
        except Exception as e:
            logger.debug(f"Castle TV decrypt failed: {e}")
        return ""

    def _request_and_decrypt(self, url, data=None, method="GET", timeout=6.0, retried=False):
        sec_key = self._get_security_key()
        if not sec_key:
            return None
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "application/json, text/plain, */*",
        }
        req_data = None
        if data is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
            req_data = json.dumps(data).encode("utf-8") if isinstance(data, dict) else data

        req = urllib.request.Request(url, data=req_data, headers=headers, method=method)
        raw = None
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as r:
                raw = r.read().decode("utf-8", errors="ignore").strip()
        except Exception as e:
            # DNS already goes through the bundled DoH resolver; nothing more to try.
            logger.debug(f"Castle TV request failed for {url}: {e}")

        if not raw:
            if not retried:
                self._cached_sec_key = None
                return self._request_and_decrypt(url, data=data, method=method, timeout=timeout, retried=True)
            return None

        if raw.startswith("{") and '"code":' in raw:
            try:
                obj = json.loads(raw)
                if isinstance(obj.get("data"), str):
                    dec = self._decrypt(obj["data"], sec_key)
                    if dec:
                        return json.loads(dec)
                return obj
            except Exception:
                pass
        dec = self._decrypt(raw, sec_key)
        if dec:
            try:
                return json.loads(dec)
            except Exception:
                pass
        if not retried:
            self._cached_sec_key = None
            return self._request_and_decrypt(url, data=data, method=method, timeout=timeout, retried=True)
        return None

    _home_cache = None
    _home_cache_time = 0

    def get_main_page(self, page=1):
        # size=30 returns every home row (about 25) on page 1.
        if int(page or 1) > 1:
            return []
        now = time.time()
        if CastleTvCloudStreamProvider._home_cache and now - CastleTvCloudStreamProvider._home_cache_time < 600:
            return CastleTvCloudStreamProvider._home_cache
        url = f"{self._MAIN_URL}/film-api/v0.1/category/home?channel=IndiaA&clientType=1&clientType=1&lang=en-US&locationId=1001&mode=1&packageName=com.external.castle&page=1&size=30"
        res = self._request_and_decrypt(url)
        if not res or res.get("code") != 200:
            return []
        sections = []
        rows = (res.get("data") or {}).get("rows") or []
        all_featured = []
        for row in rows:
            sec_name = row.get("name") or row.get("categoryName") or "Featured"
            items = []
            for c in row.get("contents") or []:
                m_id = c.get("redirectId") or c.get("id")
                title = c.get("title")
                m_type = c.get("movieType")
                if m_id and title:
                    item = {
                        "provider_id": self.id,
                        "data": json.dumps({"movieId": str(m_id), "title": title, "movieType": m_type}),
                        "name": title,
                        "type": CloudStreamTvType.Movie if m_type == 2 else CloudStreamTvType.TvSeries,
                        "poster_url": c.get("coverImage") or c.get("coverVerticalImage"),
                        "background_url": c.get("coverHorizontalImage") or c.get("coverImage"),
                        "description": f"{title} on CastleTV",
                        "year": _castle_year(c.get("publishTime")),
                        "rating": c.get("score") or "",
                        "rating_percent": None,
                        "tags": ["CastleTV"],
                        "episodes": [],
                    }
                    items.append(item)
                    if len(all_featured) < 30:
                        all_featured.append(item)
            if items:
                sections.append((sec_name, items))
        if all_featured:
            sections.insert(0, ("Featured", all_featured))
        if sections:
            CastleTvCloudStreamProvider._home_cache = sections
            CastleTvCloudStreamProvider._home_cache_time = now
        return sections

    def search(self, query):
        if not query or not query.strip():
            return []
        clean_q = query.strip()
        url = (
            f"{self._MAIN_URL}/film-api/v1.1.0/movie/searchByKeyword"
            f"?channel=IndiaA&clientType=1&clientType=1&keyword={urllib.parse.quote(clean_q)}"
            f"&lang=en-US&mode=1&packageName=com.external.castle&page=1&size=30"
        )
        res = self._request_and_decrypt(url)
        if not res or res.get("code") != 200:
            return []
        items = []
        rows = (res.get("data") or {}).get("rows") or []
        for r in rows:
            m_id = r.get("id") or r.get("redirectId")
            title = r.get("title")
            m_type = r.get("movieType")
            if m_id and title and matches_all_query_terms(clean_q, title):
                items.append({
                    "provider_id": self.id,
                    "data": json.dumps({"movieId": str(m_id), "title": title, "movieType": m_type}),
                    "name": f"{title} (CastleTV)",
                    "type": CloudStreamTvType.Movie if m_type == 2 else CloudStreamTvType.TvSeries,
                    "poster_url": r.get("coverImage") or r.get("coverVerticalImage"),
                    "background_url": r.get("coverHorizontalImage") or r.get("coverImage"),
                    "description": f"{title} on CastleTV",
                    "year": None,
                    "rating_percent": None,
                    "tags": ["CastleTV"],
                    "episodes": [],
                })
        return items

    def load(self, data_str):
        try:
            data = json.loads(data_str) if isinstance(data_str, str) and data_str.startswith("{") else {"movieId": data_str}
        except Exception:
            data = {"movieId": data_str}
        movie_id = str(data.get("movieId") or data.get("id") or "").strip()
        if not movie_id:
            return {}

        url = f"{self._MAIN_URL}/film-api/v1.9.9/movie?channel=IndiaA&clientType=1&clientType=1&lang=en-US&movieId={movie_id}&packageName=com.external.castle"
        res = self._request_and_decrypt(url)
        if not res or res.get("code") != 200:
            return {}
        details = res.get("data") or {}
        title = details.get("title") or data.get("title") or "CastleTV Media"
        movie_type = details.get("movieType") or data.get("movieType")
        poster = details.get("coverImage") or details.get("coverVerticalImage")
        backdrop = details.get("coverHorizontalImage") or details.get("coverImage")
        desc = details.get("briefIntroduction") or ""

        episodes_out = []
        if movie_type == 2:  # Movie
            eps = details.get("episodes") or []
            ep_id = eps[0].get("id") if eps else movie_id
            episodes_out.append({
                "name": title,
                "season": 1,
                "episode": 1,
                "data": f"{movie_id}_{ep_id}",
                "poster_url": poster,
            })
        else:  # Series
            seasons = details.get("seasons") or []
            if len(seasons) > 1:
                for s_idx, s in enumerate(seasons):
                    s_num = s.get("number", s_idx + 1)
                    s_movie_id = str(s.get("movieId") or movie_id)
                    if s_movie_id == movie_id:
                        s_eps = details.get("episodes") or []
                    else:
                        s_url = f"{self._MAIN_URL}/film-api/v1.9.9/movie?channel=IndiaA&clientType=1&clientType=1&lang=en-US&movieId={s_movie_id}&packageName=com.external.castle"
                        s_res = self._request_and_decrypt(s_url)
                        s_eps = ((s_res or {}).get("data") or {}).get("episodes") or []
                    for e_idx, ep in enumerate(s_eps):
                        e_num = ep.get("episodeNo") or ep.get("number") or (e_idx + 1)
                        episodes_out.append({
                            "name": ep.get("title") or f"Episode {e_num}",
                            "season": s_num,
                            "episode": e_num,
                            "data": f"{s_movie_id}_{ep.get('id')}",
                            "poster_url": ep.get("coverImage") or poster,
                        })
            else:
                eps = details.get("episodes") or []
                for e_idx, ep in enumerate(eps):
                    e_num = ep.get("episodeNo") or ep.get("number") or (e_idx + 1)
                    episodes_out.append({
                        "name": ep.get("title") or f"Episode {e_num}",
                        "season": 1,
                        "episode": e_num,
                        "data": f"{movie_id}_{ep.get('id')}",
                        "poster_url": ep.get("coverImage") or poster,
                    })

        return {
            "provider_id": self.id,
            "data": data_str,
            "name": f"{title} (CastleTV)",
            "type": CloudStreamTvType.Movie if movie_type == 2 else CloudStreamTvType.TvSeries,
            "poster_url": poster,
            "background_url": backdrop,
            "description": desc,
            "year": None,
            "rating_percent": None,
            "tags": ["CastleTV"],
            "episodes": episodes_out,
        }

    def load_links(self, data_str, season=None, episode=None, **kwargs):
        parts = str(data_str).split("_")
        if len(parts) >= 2:
            movie_id, episode_id = parts[0], parts[1]
        else:
            movie_id, episode_id = parts[0], parts[0]

        streams = []
        seen_urls = set()
        for r_val, q_label, q_num in [("3", "1080p", 1080), ("2", "720p", 720), ("1", "480p", 480)]:
            payload = {
                "mode": "1",
                "appMarket": "GuanWang",
                "clientType": "1",
                "woolUser": "false",
                "apkSignKey": "ED0955EB04E67A1D9F3305B95454FED485261475",
                "androidVersion": "13",
                "movieId": str(movie_id),
                "episodeId": str(episode_id),
                "isNewUser": "true",
                "resolution": r_val,
                "packageName": "com.external.castle"
            }
            url = f"{self._MAIN_URL}/film-api/v2.0.1/movie/getVideo2?clientType=1&packageName=com.external.castle&channel=IndiaA&lang=en-US"
            res = self._request_and_decrypt(url, data=payload, method="POST")
            if not res or res.get("code") != 200:
                continue
            d = res.get("data") or {}
            if d.get("permissionDenied"):
                continue
            vlink = d.get("videoUrl")
            if not vlink or not vlink.startswith("http"):
                continue
            if vlink in seen_urls:
                continue
            seen_urls.add(vlink)
            streams.append({
                "name": f"CastleTV [{q_label.upper()} HLS]",
                "url": vlink,
                "is_hls": True,
                "is_http": True,
                "quality": q_num,
                "headers": {
                    "User-Agent": DEFAULT_USER_AGENT,
                }
            })
        return streams

    def get_streams_for_media(self, title, media_type="movie", year=None, season=None, episode=None, imdb_id=None):
        if not title or not title.strip():
            return []
        clean_title = title.strip()
        norm_type = (media_type or "movie").lower()
        target_s = season if season is not None else 1
        target_e = episode if episode is not None else 1

        cache_key = (clean_title.lower(), norm_type, str(year or ""), target_s, target_e)
        now = time.time()
        cached = self._stream_cache.get(cache_key)
        if cached:
            ts, cached_streams = cached
            if (now - ts) < 1800:
                return cached_streams

        search_q = re.sub(r"\s*\(\d{4}\)$", "", clean_title).strip()
        search_res = self.search(search_q)
        if not search_res:
            self._stream_cache[cache_key] = (now, [])
            return []

        # Castle search has no years: several different films can share a title
        # (e.g. three "Love"s, one of them erotic). Check each exact-title result's
        # details: the publish year must match and adult/erotic titles are refused.
        requested_year = _extract_media_year(year, clean_title)
        target_item = details = None
        movie_id = m_type = None
        for cand in search_res:
            cand_raw = json.loads(cand.get("data", "{}")).get("title") if cand.get("data") else cand.get("name")
            if not cand_raw or _stream_title_match((clean_title,), cand_raw, media_type=norm_type, season=season) is None:
                continue
            cand_item = json.loads(cand.get("data"))
            cand_id = cand_item.get("movieId")
            if not cand_id:
                continue
            d_url = f"{self._MAIN_URL}/film-api/v1.9.9/movie?channel=IndiaA&clientType=1&clientType=1&lang=en-US&movieId={cand_id}&packageName=com.external.castle"
            d_res = self._request_and_decrypt(d_url)
            if not d_res or d_res.get("code") != 200:
                continue
            cand_details = d_res.get("data") or {}
            tags = " ".join(str(t) for t in (cand_details.get("tags") or []))
            try:
                rating = int(cand_details.get("rating") or 0)
            except (TypeError, ValueError):
                rating = 0
            if (rating >= 18 or _looks_adult(tags, cand_details.get("title"))) and not _looks_adult(clean_title):
                continue
            try:
                pub_year = time.gmtime(int(cand_details.get("publishTime") or 0) / 1000).tm_year if cand_details.get("publishTime") else None
            except (TypeError, ValueError, OverflowError):
                pub_year = None
            if norm_type not in ("series", "tv", "show", "shows", "anime"):
                if not (requested_year and pub_year and abs(int(requested_year) - int(pub_year)) <= 1):
                    continue
            target_item, details = cand_item, cand_details
            movie_id, m_type = cand_id, cand_item.get("movieType")
            break

        if not target_item:
            self._stream_cache[cache_key] = (now, [])
            return []
        seasons = details.get("seasons") or []
        episodes = details.get("episodes") or []

        chosen_movie_id = movie_id
        target_ep_id = None

        if norm_type == "movie" or m_type == 2:
            if episodes:
                target_ep_id = episodes[0].get("id")
            else:
                target_ep_id = movie_id
        else:
            if len(seasons) > 1 and target_s > 1:
                for s in seasons:
                    if s.get("number") == target_s:
                        s_movie_id = str(s.get("movieId") or "")
                        if s_movie_id and s_movie_id != movie_id:
                            chosen_movie_id = s_movie_id
                            s_url = f"{self._MAIN_URL}/film-api/v1.9.9/movie?channel=IndiaA&clientType=1&clientType=1&lang=en-US&movieId={s_movie_id}&packageName=com.external.castle"
                            s_res = self._request_and_decrypt(s_url)
                            episodes = ((s_res or {}).get("data") or {}).get("episodes") or []
                        break

            for idx, ep in enumerate(episodes):
                ep_no = ep.get("episodeNo") or ep.get("number")
                if ep_no is not None and str(ep_no) == str(target_e):
                    target_ep_id = ep.get("id")
                    break
            if not target_ep_id and episodes:
                if 1 <= target_e <= len(episodes):
                    target_ep_id = episodes[target_e - 1].get("id")

        if not target_ep_id:
            self._stream_cache[cache_key] = (now, [])
            return []

        links = self.load_links(f"{chosen_movie_id}_{target_ep_id}")
        if links:
            out_streams = []
            for lnk in links:
                q = lnk.get("quality", "720p")
                q_label = f"{q}p" if isinstance(q, int) else str(q)
                if norm_type == "movie" or m_type == 2:
                    st_title = f"{clean_title} · CastleTV [{q_label.upper()}]"
                else:
                    st_title = f"{clean_title} S{target_s:02d}E{target_e:02d} · CastleTV [{q_label.upper()}]"
                out_streams.append({
                    "name": lnk.get("name") or f"CastleTV [{q_label.upper()} HLS]",
                    "title": st_title,
                    "url": lnk.get("url"),
                    "is_hls": True,
                    "is_http": True,
                    "is_torrent": False,
                    "quality": q,
                    "headers": lnk.get("headers") or {
                        "User-Agent": DEFAULT_USER_AGENT,
                    }
                })
            self._stream_cache[cache_key] = (now, out_streams)
            return out_streams

        self._stream_cache[cache_key] = (now, [])
        return []



