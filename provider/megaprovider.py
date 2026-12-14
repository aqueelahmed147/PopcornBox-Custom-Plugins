"""PopcornBox custom scraper for MegaProvider.

Provides multi-category catalog indexing and browsing.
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

# --- End bundled helpers ---


class Scraper:
    id = "custom.megaprovider"
    name = "MegaProvider"
    version = "1.0.0"
    description = "Multi-category catalog indexing and browsing from MegaProvider."
    author = "PopcornBox Community"
    media_types = ["movie", "series"]
    capabilities = ['catalog']

    # Mirrors Cinemeta's manifest (v3-cinemeta.strem.io/manifest.json):
    # "Popular" (top) and "Featured" (imdbRating) filter by genre; "New" (year) by year.
    MOVIE_GENRES = [
        "Action", "Adventure", "Animation", "Biography", "Comedy", "Crime", "Documentary", "Drama", "Family",
        "Fantasy", "History", "Horror", "Mystery", "Romance", "Sci-Fi", "Sport", "Thriller", "War", "Western",
    ]
    SERIES_GENRES = [
        "Action", "Adventure", "Animation", "Biography", "Comedy", "Crime", "Documentary", "Drama", "Family",
        "Fantasy", "History", "Horror", "Mystery", "Romance", "Sci-Fi", "Sport", "Thriller", "War", "Western",
        "Reality-TV", "Talk-Show", "Game-Show",
    ]
    MOVIE_YEARS = [str(y) for y in range(2026, 1919, -1)]
    SERIES_YEARS = [str(y) for y in range(2026, 1959, -1)]

    catalog_sections = [
        {"id": "popular_movies", "name": "Popular Movies", "type": "movie", "genres": MOVIE_GENRES},
        {"id": "featured_movies", "name": "Featured Movies", "type": "movie", "genres": MOVIE_GENRES},
        {"id": "new_movies", "name": "New Movies", "type": "movie", "years": MOVIE_YEARS},
        {"id": "popular_series", "name": "Popular Series", "type": "series", "genres": SERIES_GENRES},
        {"id": "featured_series", "name": "Featured Series", "type": "series", "genres": SERIES_GENRES},
        {"id": "new_series", "name": "New Series", "type": "series", "years": SERIES_YEARS},
    ]
    _CINEMETA_CATALOG = {"popular": "top", "featured": "imdbRating", "new": "year"}

    def get_catalog_items(self, catalog_id="popular_movies", media_type="movie", genre=None, page=1, query=None, limit=50, year=None, extra_filters=None, **kwargs):
        def _clean(value):
            value = str(value or "").strip()
            return "" if value.lower() in ("all", "all genres", "genre", "genres", "all years", "year", "years") else value

        cid = str(catalog_id or "popular_movies").lower()
        is_series = cid.endswith("_series") or str(media_type).lower() in ("series", "show", "tv")
        mtype = "series" if is_series else "movie"
        kind = cid.split("_")[0]
        cat = self._CINEMETA_CATALOG.get(kind, "top")
        g = _clean(genre)
        y = _clean(year) or (_clean(extra_filters.get("year")) if isinstance(extra_filters, dict) else "")
        skip = (max(1, int(page or 1)) - 1) * 100  # Cinemeta pages hold 100 items

        extras = []
        if query and str(query).strip():
            cat = "top"
            extras.append(f"search={urllib.parse.quote(str(query).strip())}")
        elif cat == "year":
            # Cinemeta's "New" catalog takes the year as its genre value.
            extras.append(f"genre={urllib.parse.quote(y or '2026')}")
        elif g:
            extras.append(f"genre={urllib.parse.quote(g)}")
        if skip:
            extras.append(f"skip={skip}")
        url = f"https://v3-cinemeta.strem.io/catalog/{mtype}/{cat}" + (f"/{'&'.join(extras)}" if extras else "") + ".json"

        try:
            data = json.loads(_http_get_text(url, timeout=8.0))
        except Exception as e:
            logger.debug(f"MegaProvider Cinemeta request failed ({url}): {e}")
            return []
        items = []
        for m in data.get("metas", []):
            m_id = m.get("imdb_id") or m.get("id")
            name = m.get("name")
            if not m_id or not name:
                continue
            genres = list(m.get("genres") or [])
            if g and g not in genres:
                genres.append(g)
            items.append({
                "id": str(m_id),
                "title": str(name),
                "year": str(m.get("year") or m.get("releaseInfo") or "")[:4],
                "medium_cover_image": m.get("poster") or "",
                "background": m.get("background") or "",
                "type": mtype,
                "genres": genres,
                "rating": str(m.get("imdbRating") or ""),
            })
        return items

    def get_streams(self, imdb_id, media_type="movie", season=None, episode=None, title=None, year=None, tmdb_id=None, **kwargs):
        return []
