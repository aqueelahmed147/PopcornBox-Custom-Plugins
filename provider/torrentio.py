"""PopcornBox custom scraper for Torrentio.

Provides high-speed torrent streams for movies and series via Torrentio.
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
    id = "custom.torrentio"
    name = "Torrentio"
    version = "1.0.0"
    description = "High-speed torrent streams for movies and TV series from Torrentio."
    author = "PopcornBox Community"
    media_types = ["movie", "series"]
    capabilities = ['stream']
    lookup = "id"  # streams are looked up strictly by IMDb/TMDB ID, never by title

    DEFAULT_TRACKERS = [
        "udp://tracker.opentrackr.org:1337/announce",
        "udp://open.stealth.si:80/announce",
        "udp://tracker.torrent.eu.org:451/announce",
        "udp://tracker.bittor.pw:1337/announce",
        "udp://public.popcorn-tracker.org:6969/announce",
        "udp://tracker.dler.org:6969/announce",
        "udp://exodus.desync.com:6969/announce",
        "udp://open.demonii.si:1337/announce",
        "http://tracker.openbittorrent.com:80/announce",
    ]

    def _resolve_imdb_id(self, query, media_type="movie"):
        if str(query).startswith("tt") and ":" not in str(query):
            return query
        try:
            mtype = "series" if media_type in ("series", "show", "tv") else "movie"
            encoded = urllib.parse.quote(str(query).strip())
            url = f"https://v3-cinemeta.strem.io/catalog/{mtype}/top/search={encoded}.json"
            txt = _http_get_text(url, timeout=5.0)
            data = json.loads(txt)
            for m in data.get("metas", []):
                m_id = m.get("imdb_id") or m.get("id")
                if m_id and str(m_id).startswith("tt"):
                    return m_id
        except Exception:
            pass
        return None

    def get_streams(self, imdb_id, media_type="movie", season=None, episode=None, title=None, year=None, tmdb_id=None, **kwargs):
        target_imdb = imdb_id if (imdb_id and str(imdb_id).startswith("tt")) else self._resolve_imdb_id(title or imdb_id, media_type)
        if not target_imdb:
            return []

        norm_type = "series" if media_type in ("series", "show", "tv") else "movie"
        if norm_type == "series" and season is not None and episode is not None:
            endpoint = f"https://torrentio.strem.fun/stream/series/{target_imdb}:{season}:{episode}.json"
        else:
            endpoint = f"https://torrentio.strem.fun/stream/movie/{target_imdb}.json"

        try:
            txt = _http_get_text(endpoint, timeout=8.0)
            data = json.loads(txt)
        except Exception:
            return []

        sources = []
        for s in data.get("streams", []):
            info_hash = s.get("infoHash")
            if not info_hash:
                continue
            s_name = s.get("name") or "Torrentio"
            s_title = s.get("title") or ""
            file_idx = s.get("fileIdx", 0)

            seeds = None
            size = None
            seeds_m = re.search(r"👤\s*(\d+)", s_title)
            if seeds_m:
                try:
                    seeds = int(seeds_m.group(1))
                except ValueError:
                    pass
            size_m = re.search(r"💾\s*([\d.]+\s*[KMGT]B)", s_title)
            if size_m:
                size = size_m.group(1)

            first_line = s_title.splitlines()[0] if s_title else s_name
            tracker_query = "".join(f"&tr={urllib.parse.quote(t, safe='')}" for t in self.DEFAULT_TRACKERS)
            magnet = f"magnet:?xt=urn:btih:{info_hash}&dn={urllib.parse.quote(first_line)}{tracker_query}"

            q_str = "1080p"
            combined = f"{s_name} {s_title}".lower()
            if "2160p" in combined or "4k" in combined:
                q_str = "2160p"
            elif "1080p" in combined:
                q_str = "1080p"
            elif "720p" in combined:
                q_str = "720p"
            elif "480p" in combined:
                q_str = "480p"

            sources.append({
                "name": f"Torrentio {q_str}",
                "title": s_title or f"Torrentio {q_str}",
                "url": magnet,
                "magnet": magnet,
                "infoHash": info_hash,
                "fileIdx": file_idx,
                "seeders": seeds or 0,
                "size": size or "",
                "quality": q_str,
                "behaviorHints": s.get("behaviorHints") or {},
                "headers": {},
                "is_hls": False,
                "is_dash": False,
            })
        return sources
