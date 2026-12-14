"""PopcornBox custom plugin for Vidlink (vidlink.pro).

Flow: the TMDB ID is encrypted by enc-dec.app (/api/enc-vidlink), then
https://vidlink.pro/api/b/movie/<enc>  (or /tv/<enc>/<s>/<e>) answers with
{"stream": {"qualities": {"1080": {"url": ...}}, "playlist": ..., "captions": [...]}}.

Vidlink caches its answers: for some titles the "url" values are placeholder
page names (e.g. "https://www.fzmovies.cms/movie-Inception_1080P-.html/...")
and signed CDN links can already have expired. Only real media URLs are kept,
and each direct file is checked with a 1-byte request before it is listed.
MovieBox's CDN (*.hakunaymatata.com) needs its own Referer.

Safety: lookups are by TMDB ID only (mapped from the IMDb ID via TMDB /find
when needed). It never searches by title.

Standalone: Python standard library only.
"""

import json
import logging
import os
import re
import ssl
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

logger = logging.getLogger("PopcornBox.Plugin.Vidlink")

_ENC_DEC_API = "https://enc-dec.app/api"
_VIDLINK_API = "https://vidlink.pro/api/b"
_FALLBACK_TMDB_KEY = "68e094699525b18a70bab2f86b1fa706"
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36")
_VIDLINK_HEADERS = {"User-Agent": _UA, "Referer": "https://vidlink.pro/", "Origin": "https://vidlink.pro"}
_MOVIEBOX_HEADERS = {"User-Agent": _UA, "Referer": "https://movieboxonline.net/"}
_QUALITY_RANK = {"4K": 6, "1440p": 5, "1080p": 4, "720p": 3, "480p": 2, "360p": 1, "240p": 0, "Auto": -1}
_PLAYABLE_URL_RE = re.compile(r"^https?://[^\s/]+\.[a-z]{2,}(?::\d+)?/\S*$", re.I)
_PAGE_URL_RE = re.compile(r"\.html?(?:/|$|\?)", re.I)

try:
    _SSL_CONTEXT = ssl.create_default_context()
except Exception:
    _SSL_CONTEXT = None


def _get_tmdb_key():
    return os.environ.get("TMDB_API_KEY") or _FALLBACK_TMDB_KEY


def _is_series(media_type):
    return str(media_type or "movie").strip().lower() in ("tv", "series", "show", "shows", "anime")


def _fetch(url, headers=None, timeout=10.0):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _fetch_json(url, headers=None, timeout=10.0):
    try:
        return json.loads(_fetch(url, headers, timeout))
    except Exception as e:
        logger.debug(f"Vidlink: {url.split('?')[0]} failed: {e}")
        return None


def _is_playable_url(url):
    return isinstance(url, str) and bool(_PLAYABLE_URL_RE.match(url)) and not _PAGE_URL_RE.search(url)


def _headers_for(url):
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if host.endswith("hakunaymatata.com") and not host.startswith("bcdnt."):
        return dict(_MOVIEBOX_HEADERS)
    return dict(_VIDLINK_HEADERS)


def _is_alive(stream):
    """Direct files must answer a 1-byte request (expired links answer 429)."""
    if ".m3u8" in stream["url"].lower():
        return True
    headers = dict(stream["headers"])
    headers["Range"] = "bytes=0-0"
    try:
        req = urllib.request.Request(stream["url"], headers=headers)
        with urllib.request.urlopen(req, timeout=6.0, context=_SSL_CONTEXT) as resp:
            return resp.status in (200, 206)
    except Exception:
        return False


def _quality_label(value):
    text = str(value or "").lower()
    if "2160" in text or "4k" in text:
        return "4K"
    for key, label in (("1440", "1440p"), ("1080", "1080p"), ("720", "720p"), ("480", "480p"),
                       ("360", "360p"), ("240", "240p")):
        if key in text:
            return label
    return "Auto"


def _format_size(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    return f"{n / 1073741824:.2f} GB" if n >= 1073741824 else f"{round(n / 1048576)} MB"


def _master_quality(url):
    """Best variant height of a master playlist, as a label."""
    try:
        text = _fetch(url, headers=_VIDLINK_HEADERS, timeout=8.0)
    except Exception:
        return None
    if not text.lstrip().startswith("#EXTM3U"):
        return None
    heights = [int(h) for h in re.findall(r"RESOLUTION=\d+x(\d+)", text)]
    return _quality_label(max(heights)) if heights else "Auto"


def _resolve_tmdb_and_label(imdb_id, tmdb_id, series, season, episode, title, year):
    tmdb = str(tmdb_id or "").strip()
    if tmdb.startswith("tmdb:"):
        tmdb = tmdb.split(":", 1)[1].split(":", 1)[0]
    if not tmdb.isdigit():
        tmdb = ""
        imdb = str(imdb_id or "").strip()
        if re.fullmatch(r"tt\d+", imdb):
            found = _fetch_json(f"https://api.themoviedb.org/3/find/{imdb}?api_key={_get_tmdb_key()}"
                                "&external_source=imdb_id", timeout=6.0) or {}
            results = found.get("tv_results" if series else "movie_results") or []
            if results and results[0].get("id"):
                tmdb = str(results[0]["id"])
                title = title or results[0].get("name") or results[0].get("title")
                year = year or str(results[0].get("first_air_date") or results[0].get("release_date") or "")[:4]
    if tmdb and not title:
        meta = _fetch_json(f"https://api.themoviedb.org/3/{'tv' if series else 'movie'}/{tmdb}"
                           f"?api_key={_get_tmdb_key()}", timeout=5.0) or {}
        title = meta.get("name") or meta.get("title") or ""
        year = year or str(meta.get("first_air_date") or meta.get("release_date") or "")[:4]
    if series:
        label = f"{title} S{season:02d}E{episode:02d}" if title else f"S{season:02d}E{episode:02d}"
    else:
        label = f"{title} ({year})" if title and year else (title or "")
    return tmdb, label


class Scraper:
    id = "custom.vidlink"
    name = "Vidlink"
    version = "1.0.0"
    description = "Direct MP4/HLS streams from Vidlink (vidlink.pro), looked up by TMDB ID."
    author = "PopcornBox custom plugin"
    media_types = ["movie", "series"]
    capabilities = ["stream"]
    lookup = "id"  # streams are looked up strictly by IMDb/TMDB ID, never by title

    def get_streams(self, imdb_id, media_type="movie", season=None, episode=None,
                    title=None, year=None, tmdb_id=None, **kwargs):
        series = _is_series(media_type)
        if series:
            try:
                season, episode = int(season), int(episode)
            except (TypeError, ValueError):
                return []
        tmdb, label = _resolve_tmdb_and_label(imdb_id, tmdb_id, series, season, episode, title, year)
        if not tmdb:
            return []

        enc = _fetch_json(f"{_ENC_DEC_API}/enc-vidlink?text={tmdb}", timeout=8.0) or {}
        encrypted = enc.get("result")
        if not encrypted:
            return []
        path = f"/tv/{encrypted}/{season}/{episode}" if series else f"/movie/{encrypted}"
        data = _fetch_json(_VIDLINK_API + path, headers=_VIDLINK_HEADERS, timeout=12.0)
        stream = data.get("stream") if isinstance(data, dict) else None
        if not isinstance(stream, dict):
            return []

        subtitles = []
        for sub in stream.get("captions") or []:
            if isinstance(sub, dict) and sub.get("url"):
                lang = sub.get("language") or sub.get("lang") or "Unknown"
                subtitles.append({"url": sub["url"], "lang": lang, "label": lang})

        candidates = []
        for key, entry in (stream.get("qualities") or {}).items():
            if not isinstance(entry, dict) or not _is_playable_url(entry.get("url")):
                continue
            quality = _quality_label(key)
            size = _format_size(entry.get("size"))
            details = " | ".join(p for p in (quality, "MP4" if entry.get("type") == "mp4" else "", size) if p)
            candidates.append({
                "name": f"Vidlink {quality}",
                "title": f"{label}\n{details}" if label else details,
                "url": entry["url"],
                "quality": quality,
                "size": size,
                "is_hls": ".m3u8" in entry["url"].lower(),
                "headers": _headers_for(entry["url"]),
                "subtitles": subtitles,
            })
        playlist = stream.get("playlist")
        if _is_playable_url(playlist):
            quality = _master_quality(playlist)
            if quality:
                candidates.append({
                    "name": f"Vidlink {quality} HLS",
                    "title": f"{label}\n{quality} | HLS" if label else f"{quality} | HLS",
                    "url": playlist,
                    "quality": quality,
                    "is_hls": True,
                    "headers": _headers_for(playlist),
                    "subtitles": subtitles,
                })
        if not candidates:
            return []

        with ThreadPoolExecutor(max_workers=min(6, len(candidates))) as pool:
            alive = list(pool.map(_is_alive, candidates))
        out = [s for s, ok in zip(candidates, alive) if ok]
        out.sort(key=lambda s: -_QUALITY_RANK.get(s["quality"], -1))
        return out
