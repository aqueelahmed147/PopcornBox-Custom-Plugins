"""PopcornBox custom plugin for IMDbPlay (imdbplay.tech).

IMDbPlay is a front-end over third-party players keyed by TMDB ID. This plugin
uses the VidBolt player backend: it loads the embed page to obtain the
short-lived session token (window.__vbTok), cookies, and live server list
(window.__VB__.servers), then queries /api/resolve with x-vb-token.

Safety: lookups are by IMDb/TMDB ID only (passed by PopcornBox, or mapped from
IMDb ID via Cinemeta / TMDB /find). It never searches by title, so it cannot
return a different film that happens to share a name.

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

logger = logging.getLogger("PopcornBox.Plugin.IMDbPlay")

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_VIDBOLT = "https://vidbolt.xyz"
# Fallback list; the live list is read from the embed page (window.__VB__.servers).
_SERVERS = ("orion", "callisto", "luna", "quantum", "vega", "dracula", "stray")
# Servers whose "language" is a fixed default, not the file's audio.
_UNLABELLED_SERVERS = ("stray",)
_FALLBACK_TMDB_KEY = "b030404650f279792a8d3287232358e3"

try:
    _SSL_CONTEXT = ssl.create_default_context()
except Exception:
    _SSL_CONTEXT = None


def _get_tmdb_key():
    return os.environ.get("TMDB_API_KEY") or _FALLBACK_TMDB_KEY


def _is_series(media_type):
    m = str(media_type or "movie").strip().lower()
    return m in ("tv", "series", "show", "shows", "anime")


def _fetch_json(url, headers=None, timeout=10.0):
    merged = {"User-Agent": _USER_AGENT, "Accept": "application/json, */*;q=0.1"}
    if headers:
        merged.update(headers)
    req = urllib.request.Request(url, headers=merged)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as resp:
            if resp.status < 200 or resp.status >= 300:
                return None
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as e:
        logger.debug(f"IMDbPlay: fetch_json failed for {url}: {e}")
        return None


def _load_embed_session(embed_url):
    """Fetch the embed page for its short-lived x-vb-token, cookies, and live server list."""
    req = urllib.request.Request(
        embed_url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10.0, context=_SSL_CONTEXT) as resp:
            if resp.status < 200 or resp.status >= 300:
                return None
            raw_cookies = resp.headers.get_all("Set-Cookie") or []
            cookie = "; ".join(
                str(c).split(";", 1)[0].strip() for c in raw_cookies if c
            )
            html = resp.read().decode("utf-8", errors="replace")
    except Exception as e:
        logger.debug(f"IMDbPlay: embed session load failed for {embed_url}: {e}")
        return None

    tok_match = re.search(r'window\.__vbTok\s*=\s*"([^"]+)"', html)
    servers = []
    vb_match = re.search(r"window\.__VB__\s*=\s*(\{[\s\S]*?\});\s*window\.", html)
    if vb_match:
        try:
            vb = json.loads(vb_match.group(1))
            if isinstance(vb, dict) and isinstance(vb.get("servers"), list):
                servers = [
                    str(x.get("id") or "").lower()
                    for x in vb["servers"]
                    if isinstance(x, dict) and x.get("id")
                ]
        except Exception:
            servers = []

    return {
        "token": tok_match.group(1) if tok_match else "",
        "servers": [s for s in servers if s],
        "cookie": cookie,
    }


def _clean_id(raw_id):
    val = str(raw_id or "").strip()
    low = val.lower()
    if low.startswith("tmdb:") or low.startswith("tmdb/"):
        val = val[5:]
    elif low.startswith("imdb:") or low.startswith("imdb/"):
        val = val[5:]
    return val.split(":", 1)[0].split("/", 1)[0].strip()


def _resolve_tmdb_and_label(imdb_id, tmdb_id, is_series, season, episode, title=None, year=None):
    tmdb = _clean_id(tmdb_id)
    if not tmdb.isdigit():
        tmdb = ""

    clean_imdb = _clean_id(imdb_id)
    if not tmdb and clean_imdb.isdigit():
        tmdb = clean_imdb

    resolved_title = str(title or "").strip()
    resolved_year = str(year or "").strip()[:4]

    if not tmdb and re.match(r"^tt\d+$", clean_imdb, re.IGNORECASE):
        kind = "series" if is_series else "movie"
        cinemeta = _fetch_json(
            f"https://v3-cinemeta.strem.io/meta/{kind}/{clean_imdb}.json",
            timeout=5.0,
        )
        meta = cinemeta.get("meta") if isinstance(cinemeta, dict) else None
        if isinstance(meta, dict):
            mdb = str(meta.get("moviedb_id") or "").strip()
            if mdb.isdigit():
                tmdb = mdb
            if not resolved_title:
                resolved_title = str(meta.get("name") or "").strip()
            if not resolved_year:
                resolved_year = str(meta.get("releaseInfo") or meta.get("year") or "").strip()[:4]

        if not tmdb:
            find_res = _fetch_json(
                f"https://api.themoviedb.org/3/find/{clean_imdb}?api_key={_get_tmdb_key()}&external_source=imdb_id",
                timeout=5.0,
            )
            if isinstance(find_res, dict):
                lst = find_res.get("tv_results" if is_series else "movie_results")
                if isinstance(lst, list) and lst and isinstance(lst[0], dict) and lst[0].get("id"):
                    tmdb = str(lst[0]["id"]).strip()
                    if not resolved_title:
                        resolved_title = str(lst[0].get("name") or lst[0].get("title") or "").strip()
                    if not resolved_year:
                        resolved_year = str(
                            lst[0].get("first_air_date") or lst[0].get("release_date") or ""
                        ).strip()[:4]
    elif tmdb and not resolved_title:
        endpoint = "tv" if is_series else "movie"
        meta = _fetch_json(
            f"https://api.themoviedb.org/3/{endpoint}/{tmdb}?api_key={_get_tmdb_key()}",
            timeout=3.5,
        )
        if isinstance(meta, dict):
            resolved_title = str(meta.get("name") or meta.get("title") or "").strip()
            if not resolved_year:
                resolved_year = str(meta.get("first_air_date") or meta.get("release_date") or "").strip()[:4]

    label = ""
    if is_series:
        s_str = f"{season:02d}"
        e_str = f"{episode:02d}"
        label = f"{resolved_title} S{s_str}E{e_str}" if resolved_title else f"S{s_str}E{e_str}"
    elif resolved_title:
        label = (
            f"{resolved_title} ({resolved_year})"
            if len(resolved_year) == 4 and resolved_year.isdigit()
            else resolved_title
        )

    return tmdb, label


class Scraper:
    id = "custom.imdbplay"
    name = "IMDbPlay"
    version = "1.1.0"
    description = "Direct streams (VidBolt servers) used by imdbplay.tech, looked up by TMDB ID."
    author = "PopcornBox custom plugin"
    media_types = ["movie", "series"]
    capabilities = ["stream"]
    lookup = "id"  # streams are looked up strictly by IMDb/TMDB ID, never by title

    def get_streams(self, imdb_id, media_type="movie", season=None, episode=None,
                    title=None, year=None, tmdb_id=None, **kwargs):
        series = _is_series(media_type)
        s_num = None
        e_num = None
        if series:
            try:
                if season is None or episode is None:
                    return []
                s_num = int(season)
                e_num = int(episode)
            except (TypeError, ValueError):
                return []

        tmdb, label = _resolve_tmdb_and_label(
            imdb_id, tmdb_id, series, s_num, e_num, title=title, year=year
        )
        if not tmdb:
            return []  # no ID, no lookup: never guess by title

        if series:
            base_params = {"type": "tv", "id": tmdb, "season": str(s_num), "episode": str(e_num)}
            referer = f"{_VIDBOLT}/embed/tv/{tmdb}/{s_num}/{e_num}"
        else:
            base_params = {"type": "movie", "id": tmdb}
            referer = f"{_VIDBOLT}/embed/movie/{tmdb}"

        session = _load_embed_session(referer)
        # Same request the site's player makes with fetch() from the embed page.
        req_headers = {
            "Referer": referer,
            "Accept": "*/*",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        }
        if session and session.get("token"):
            req_headers["x-vb-token"] = session["token"]
        if session and session.get("cookie"):
            req_headers["Cookie"] = session["cookie"]
        servers = (session.get("servers") if session and session.get("servers") else None) or _SERVERS

        def _resolve(server):
            params = dict(base_params, hevc="0", prefer=server)
            qs = urllib.parse.urlencode(params)
            data = _fetch_json(f"{_VIDBOLT}/api/resolve?{qs}", req_headers, timeout=10.0)
            stream = data.get("stream") if isinstance(data, dict) else None
            # Ignore fallbacks: a server that answers with another server's file is a duplicate.
            if not isinstance(stream, dict) or str(stream.get("server") or "").lower() != server:
                return None
            return server, stream

        with ThreadPoolExecutor(max_workers=max(1, len(servers))) as pool:
            results = list(pool.map(_resolve, servers))

        out = []
        seen = set()
        stream_headers = {
            "User-Agent": _USER_AGENT,
            "Referer": f"{_VIDBOLT}/",
            "Origin": _VIDBOLT,
        }

        for entry in results:
            if not entry:
                continue
            server, stream = entry
            # Stray labels every source "English" (a Tamil film, 3 Idiots)
            # and its playlist names no audio track: an unlabelled stream is
            # then shown and ranked as the title's own language instead.
            trust_language = server not in _UNLABELLED_SERVERS
            subtitles = [
                {
                    "url": str(s["url"]),
                    "lang": str(s.get("lang") or s.get("label") or "und"),
                    "label": str(s.get("label") or s.get("lang") or "Subtitle"),
                }
                for s in (stream.get("subtitles") or [])
                if isinstance(s, dict) and s.get("url")
            ]

            for src in stream.get("sources") or []:
                url = src.get("url") if isinstance(src, dict) else None
                if not url or url in seen:
                    continue
                seen.add(url)
                quality = str(src.get("quality") or "Auto")
                is_mp4 = str(src.get("kind") or "").lower() == "mp4" or bool(
                    re.search(r"\.mp4(\?|$)", url, re.IGNORECASE)
                )
                fmt = "MP4" if is_mp4 else "HLS"
                is_hls = not is_mp4 and (
                    str(src.get("kind") or "hls").lower() == "hls" or ".m3u8" in url.lower()
                )
                details = " | ".join(
                    part
                    for part in (
                        quality,
                        fmt,
                        str(src.get("language") or "").strip() if trust_language else "",
                        "HEVC" if str(src.get("hevc") or "").lower() == "true" else "",
                    )
                    if part
                )
                title_str = f"{label}\n{details}".strip() if label else details
                server_title = server[:1].upper() + server[1:]
                out.append({
                    "name": f"IMDbPlay {server_title} {quality}",
                    "title": title_str,
                    "url": url,
                    "quality": quality,
                    "is_hls": is_hls,
                    "headers": dict(stream_headers),
                    "behaviorHints": {"proxyHeaders": {"request": dict(stream_headers)}},
                    "subtitles": subtitles,
                })
        return out

