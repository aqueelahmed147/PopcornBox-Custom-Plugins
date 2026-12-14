"""PopcornBox custom scraper for the Internet Archive.

Provides public domain, classic movies, and cultural films from Archive.org.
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

# --- End bundled helpers ---


class Scraper:
    id = "custom.internet_archive"
    name = "Internet Archive"
    version = "1.1.0"
    description = "Public domain, classic movies, and historical films from Archive.org."
    author = "PopcornBox Community"
    media_types = ["movie"]

    catalog_sections = [
        {"id": "featured", "name": "Featured Public Domain Movies", "type": "movie"},
        {"id": "classic_films", "name": "Classic Feature Films", "type": "movie"},
        {"id": "sci_fi", "name": "Sci-Fi & Horror Classics", "type": "movie"},
    ]

    _COLLECTIONS = {
        "featured": "feature_films",
        "classic_films": "classic_tv",
        "sci_fi": "SciFi_Horror",
    }

    def get_catalog_items(self, catalog_id="featured", media_type="movie", genre=None, page=1, query=None, limit=50, year=None, extra_filters=None, **kwargs):
        try:
            p = max(1, int(page or 1))
            rows = max(10, min(int(limit or 50), 50))
            if query and str(query).strip():
                encoded = urllib.parse.quote(str(query).strip())
                url = (
                    f"https://archive.org/advancedsearch.php?q={encoded}+AND+mediatype:(movies)"
                    f"&fl[]=identifier,title,description,year&rows={rows}&page={p}&output=json"
                )
            else:
                coll = self._COLLECTIONS.get(str(catalog_id).lower(), "feature_films")
                url = (
                    f"https://archive.org/advancedsearch.php?q=collection:({coll})+AND+mediatype:(movies)"
                    f"&fl[]=identifier,title,description,year&sort[]=downloads+desc&rows={rows}&page={p}&output=json"
                )

            txt = _http_get_text(url, timeout=10.0)
            data = json.loads(txt)
            docs = data.get("response", {}).get("docs", [])
            items = []
            for d in docs:
                ident = d.get("identifier")
                title = d.get("title") or ident
                if not ident:
                    continue
                items.append({
                    "id": f"ia:{ident}",
                    "title": str(title),
                    "year": str(d.get("year") or ""),
                    "medium_cover_image": f"https://archive.org/services/img/{ident}",
                    "background": f"https://archive.org/services/img/{ident}",
                    "type": "movie",
                    "genres": ["Classic", "Public Domain"],
                    "rating": "",
                })
            return items
        except Exception:
            return []

    def get_streams(self, imdb_id, media_type="movie", season=None, episode=None, title=None, year=None, tmdb_id=None, **kwargs):
        if not title and imdb_id:
            r_title, r_year = resolve_imdb_title_and_year(imdb_id, media_type)
            if r_title:
                title = r_title
                if not year and r_year:
                    year = r_year

        if not title:
            return []

        # Archive.org identifiers come straight from this plugin's catalogs.
        if str(imdb_id).startswith("ia:"):
            idents = [str(imdb_id).split("ia:", 1)[1]]
        else:
            idents = self._find_identifiers(title, year, imdb_id)
        if not idents:
            return []

        sources = []
        with ThreadPoolExecutor(max_workers=len(idents)) as pool:
            for found in pool.map(self._item_sources, idents):
                sources.extend(found)
        return sources

    # Collections and titles that are about a film rather than the film.
    _SKIP_WORDS = ("trailer", "teaser", "promo", "clip", "behind the scenes",
                   "making of", "featurette", "review", "interview", "reaction")
    MAX_ITEMS = 3
    # A feature film runs at least this long (seconds); shorter files are
    # clips, trailers or reviews. Films split into parts count their total.
    MIN_FEATURE_SECONDS = 40 * 60
    _SEPARATORS = re.compile(r"[-:(|\[\]/\u2013\u2014)]")

    @staticmethod
    def _norm(text):
        return " ".join(re.sub(r"[^\w]+", " ", str(text).lower()).split())

    def _title_matches(self, title, d_title):
        """The film's title starts the item's title, or one of its parts
        ("Charlie Chaplin - Modern Times", "摩登時代(Modern Times)"); a title
        that only contains it ("Wrestlers Inception Day 1") is another video."""
        want = self._norm(title)
        if not want:
            return False
        for part in [d_title] + self._SEPARATORS.split(str(d_title)):
            got = self._norm(part)
            if got == want or got.startswith(want + " "):
                return True
        return False

    @staticmethod
    def _seconds(length):
        if length in (None, ""):
            return None
        try:
            text = str(length)
            if ":" in text:
                total = 0.0
                for piece in text.split(":"):
                    total = total * 60 + float(piece)
                return total
            return float(text)
        except ValueError:
            return None

    def _search(self, query, rows=15):
        url = (
            "https://archive.org/advancedsearch.php?q=" + urllib.parse.quote(query)
            + "&fl[]=identifier,title,year,collection&sort[]=downloads+desc"
            + f"&rows={rows}&output=json"
        )
        try:
            txt = _http_get_text(url, timeout=10.0)
            return json.loads(txt).get("response", {}).get("docs", []) or []
        except Exception:
            return []

    def _find_identifiers(self, title, year, imdb_id):
        """Archive.org items of this film, most downloaded first.

        A full-text search for the bare title matches descriptions and
        returned unrelated videos, so this searches the title field for the
        exact phrase, within a year of the release when it is known; only when
        that finds nothing, without the year (other years then rejected).
        """
        phrase = str(title).strip().replace('"', "")
        try:
            y = int(str(year)[:4]) if year else None
        except ValueError:
            y = None
        base = f'title:("{phrase}") AND mediatype:(movies)'
        queries = [f"{base} AND year:[{y - 1} TO {y + 1}]", base] if y else [base]
        imdb = str(imdb_id or "").lower()

        for query in queries:
            picked = []
            for d in self._search(query):
                ident = d.get("identifier")
                d_title = str(d.get("title") or "")
                if not ident or ident in picked:
                    continue
                colls = d.get("collection") or []
                if isinstance(colls, str):
                    colls = [colls]
                about = (d_title + " " + " ".join(colls)).lower()
                if any(w in about for w in self._SKIP_WORDS):
                    continue
                if not self._title_matches(title, d_title):
                    continue
                d_year = str(d.get("year") or "")[:4]
                if y and d_year.isdigit() and abs(int(d_year) - y) > 1:
                    continue
                # An identifier carrying the IMDb id is surely this film.
                if imdb.startswith("tt") and imdb in ident.lower():
                    picked.insert(0, ident)
                else:
                    picked.append(ident)
            if picked:
                return picked[: self.MAX_ITEMS]
        return []

    @staticmethod
    def _quality(height, name):
        try:
            h = int(height or 0)
        except (TypeError, ValueError):
            h = 0
        if h >= 1000 or "1080" in name:
            return "1080p"
        if h >= 700 or "720" in name:
            return "720p"
        if h >= 400 or "480" in name:
            return "480p"
        if h > 0 or "360" in name:
            return "360p"
        return "720p"

    @staticmethod
    def _size_text(size):
        try:
            b = int(size)
        except (TypeError, ValueError):
            return ""
        return f"{b / 1024 ** 3:.2f} GB" if b >= 1024 ** 3 else f"{b / 1024 ** 2:.0f} MB"

    def _item_sources(self, ident):
        try:
            txt = _http_get_text(f"https://archive.org/metadata/{ident}", timeout=10.0)
            data = json.loads(txt)
        except Exception:
            return []
        item_title = str((data.get("metadata") or {}).get("title") or ident)
        videos = [f for f in data.get("files", []) or []
                  if str(f.get("name", "")).lower().endswith((".mp4", ".mkv", ".webm", ".m3u8"))]
        lengths = [self._seconds(f.get("length")) for f in videos]
        known = [x for x in lengths if x is not None]
        if known:
            full = [f for f, x in zip(videos, lengths) if x is not None and x >= self.MIN_FEATURE_SECONDS]
            if full:
                videos = full
            else:
                # Split into parts: the parts of one format must add up to a
                # feature (the same parts are often listed in several formats).
                by_ext = {}
                for f, x in zip(videos, lengths):
                    ext = str(f.get("name", "")).lower().rsplit(".", 1)[-1]
                    by_ext[ext] = by_ext.get(ext, 0) + (x or 0)
                if max(by_ext.values()) < self.MIN_FEATURE_SECONDS:
                    return []
        sources = []
        for f in videos:
            fname = f.get("name", "")
            f_lower = fname.lower()
            q = self._quality(f.get("height"), f_lower)
            size = self._size_text(f.get("size"))
            fmt = f.get("format", "Video")
            sources.append({
                "name": f"Archive.org {q}",
                "title": " | ".join(x for x in (item_title, fname, fmt, size) if x),
                "url": f"https://archive.org/download/{ident}/{urllib.parse.quote(fname)}",
                "quality": q,
                "headers": {"User-Agent": DEFAULT_USER_AGENT},
                "is_hls": f_lower.endswith(".m3u8"),
                "is_dash": False,
            })
        return sources
