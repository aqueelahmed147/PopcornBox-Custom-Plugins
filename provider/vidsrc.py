"""PopcornBox custom plugin for VidSrc (vidsrc.sh / vidsrc.me).

VidSrc embeds the same "vaplayer" backend as StreamIMDB, keyed by TMDB or
IMDb ID. Flow (vidsrc.me / vidsrc.net etc. redirect to vidsrc.sh):
  1. GET {site}/vs_src.php?type=..&id=..       -> {"src": <landing page>}
  2. GET <landing page>                         -> window.CFG.playerUrl
  3. GET <player page>                          -> window.CONFIG {api|streamBase, apiToken}
  4. GET data API &stream_urls&api_token=..     -> stream_urls (encrypted) + the WebAssembly
                                                   module that decrypts them
  5. GET <stream host>/generate.php?api_token=  -> playback token, added as ?token=

Catalog: vidsrc.sh's own "latest" lists (movies, TV shows, episodes), 50 a
page, keyed by IMDb ID. Cards use the plain IMDb ID, so opening one gets
streams from every ID-based source. Poster/title/year come from TMDB.

Safety: lookups are by ID only, never by title, and the backend's own imdb_id
(plus season/episode for TV) must match the request or nothing is returned.

Standalone: Python standard library, plus the `wasmtime` package that
PopcornBox bundles (without it the plugin returns no streams).
"""

import base64
import http.cookiejar
import json
import logging
import os
import re
import ssl
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

try:
    import wasmtime
except Exception:  # bundled with PopcornBox; without it no streams can be decrypted
    wasmtime = None

logger = logging.getLogger("PopcornBox.Plugin.VidSrc")

_SITES = ("https://vidsrc.sh", "https://vidsrc.me")
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36")
_QUALITY_RE = re.compile(r"\b(2160p|4k|1080p|720p|480p|360p)\b", re.I)
_FALLBACK_TMDB_KEY = "b030404650f279792a8d3287232358e3"

try:
    _SSL_CONTEXT = ssl.create_default_context()
except Exception:
    _SSL_CONTEXT = None


def _get_tmdb_key():
    return os.environ.get("TMDB_API_KEY") or _FALLBACK_TMDB_KEY


def _is_series(media_type):
    return str(media_type or "").lower() in ("series", "tv", "show", "shows", "anime")


class _Session:
    def __init__(self):
        jar = http.cookiejar.CookieJar()
        handlers = [urllib.request.HTTPCookieProcessor(jar)]
        if _SSL_CONTEXT is not None:
            handlers.append(urllib.request.HTTPSHandler(context=_SSL_CONTEXT))
        self._opener = urllib.request.build_opener(*handlers)

    def get(self, url, referer=None, origin=None, accept=None, timeout=12.0):
        headers = {"User-Agent": _UA}
        if referer:
            headers["Referer"] = referer
        if origin:
            headers["Origin"] = origin
        if accept:
            headers["Accept"] = accept
        with self._opener.open(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
            return resp.read()

    def text(self, url, **kwargs):
        return self.get(url, **kwargs).decode("utf-8", errors="replace")


def _window_object(page, name):
    """Reads `window.<name> = {...};` (or `const <name> = {...};`) from a page."""
    for pattern in (rf"window\.{name}\s*=\s*(\{{.*?\}});\s*(?:\n|</script>)",
                    rf"(?:const|var|let)\s+{name}\s*=\s*(\{{.*?\}});"):
        m = re.search(pattern, page, re.S)
        if m:
            try:
                obj = json.loads(m.group(1))
            except ValueError:
                continue
            if isinstance(obj, dict):
                return obj
    return None


def _decrypt_stream_urls(session, vs, encrypted):
    """Run the WebAssembly module named by the API to decrypt stream_urls."""
    wasm = base64.b64decode(vs["wasm"]) if vs.get("wasm") else session.get(vs["wasm_url"])
    engine = wasmtime.Engine()
    store = wasmtime.Store(engine)
    exports = wasmtime.Instance(store, wasmtime.Module(engine, wasm), []).exports(store)
    memory = exports["memory"]
    raw = base64.b64decode(encrypted)
    ptr = exports["alloc"](store, len(raw))
    memory.write(store, raw, ptr)
    out_len = exports["decrypt"](store, ptr, len(raw))
    if out_len <= 0:
        return []
    # Output = plaintext written after the 12-byte nonce.
    text = bytes(memory.read(store, ptr + 12, ptr + 12 + out_len)).decode("utf-8", errors="replace")
    return [line.strip() for line in text.split("\n") if line.strip()]


def _parse_token(text):
    t = str(text or "").strip()
    if t[:1] in ("{", "[", '"'):
        try:
            j = json.loads(t)
            if isinstance(j, str):
                return j
            if isinstance(j, dict):
                return str(j.get("token") or j.get("data") or j.get("string") or j.get("result") or "")
        except ValueError:
            return ""
    return t


def _token_expiry(token):
    try:
        payload = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))
        return float(payload.get("exp") or 0) or None
    except Exception:
        return None


def _apply_token(url, token):
    # Static playlists (/pl/<P>) are served as .../master.m3u8 too, which lets
    # players recognise the URL as HLS.
    url = re.sub(r"(/pl/[A-Za-z0-9_-]{40,160})/?(?=$|\?|#)", r"\1/master.m3u8", url)
    if "__TOKEN__" in url:
        return url.replace("__TOKEN__", token)
    parts = urllib.parse.urlsplit(url)
    params = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query) if k not in ("token", "cast_token")]
    params.append(("token", token))
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(params)))


def _master_ok(stream):
    """The master playlist answers with a playlist (hosts answer 502 for a
    playlist variant they no longer serve)."""
    try:
        req = urllib.request.Request(stream["url"], headers=stream.get("headers") or {})
        with urllib.request.urlopen(req, timeout=8, context=_SSL_CONTEXT) as resp:
            return resp.read(64).lstrip().startswith(b"#EXTM3U")
    except Exception:
        return False


def _playable(streams):
    """Streams whose host serves the master playlist; one check per host."""
    verdict = {}
    out = []
    for stream in streams or []:
        host = re.match(r"https?://[^/]+", stream["url"]).group(0)
        if host not in verdict:
            verdict[host] = _master_ok(stream)
        if verdict[host]:
            out.append(stream)
    return out


def _tmdb_meta(tmdb, series):
    try:
        url = (f"https://api.themoviedb.org/3/{'tv' if series else 'movie'}/{tmdb}"
               f"?api_key={_get_tmdb_key()}&append_to_response=external_ids")
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": _UA}),
                                    timeout=6.0, context=_SSL_CONTEXT) as resp:
            meta = json.loads(resp.read().decode("utf-8", errors="replace"))
        return (str(meta.get("name") or meta.get("title") or ""),
                str(meta.get("first_air_date") or meta.get("release_date") or "")[:4],
                str((meta.get("external_ids") or {}).get("imdb_id") or meta.get("imdb_id") or ""))
    except Exception:
        return "", "", ""


_CATALOG_PATHS = {"latest-movies": "movies", "latest-tvshows": "tvshows", "latest-episodes": "episodes"}
_TMDB_IMG = "https://image.tmdb.org/t/p/"
_CARD_CACHE = {}


def _tmdb_card(imdb, tmdb, series):
    """Poster, backdrop, title, year and rating for a catalog card, from TMDB."""
    key = (imdb, series)
    if key in _CARD_CACHE:
        return _CARD_CACHE[key]
    kind = "tv" if series else "movie"
    data = None
    try:
        if tmdb.isdigit():
            url = f"https://api.themoviedb.org/3/{kind}/{tmdb}?api_key={_get_tmdb_key()}"
        else:
            url = f"https://api.themoviedb.org/3/find/{imdb}?api_key={_get_tmdb_key()}&external_source=imdb_id"
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": _UA}),
                                    timeout=8, context=_SSL_CONTEXT) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        if not tmdb.isdigit():
            found = data.get("tv_results" if series else "movie_results") or []
            data = found[0] if found else None
    except Exception:
        data = None
    card = {}
    if isinstance(data, dict):
        card = {
            "tmdb_id": str(data.get("id") or ""),
            "title": data.get("name") or data.get("title") or "",
            "year": str(data.get("first_air_date") or data.get("release_date") or "")[:4],
            "poster": f"{_TMDB_IMG}w342{data['poster_path']}" if data.get("poster_path") else "",
            "background": f"{_TMDB_IMG}w1280{data['backdrop_path']}" if data.get("backdrop_path") else "",
            "rating": f"{float(data['vote_average']):.1f}" if data.get("vote_average") else "",
        }
        _CARD_CACHE[key] = card
    return card


class Scraper:
    id = "custom.vidsrc"
    name = "VidSrc"
    version = "1.1.0"
    description = ("Direct HLS streams from VidSrc (vidsrc.sh / vidsrc.me, vaplayer), looked up by TMDB/IMDb ID; "
                   "browse VidSrc's latest movies, TV shows and episodes.")
    author = "PopcornBox custom plugin"
    media_types = ["movie", "series"]
    capabilities = ["stream", "catalog"]
    lookup = "id"  # streams are looked up strictly by IMDb/TMDB ID, never by title
    catalog_sections = [
        {"id": "latest-movies", "name": "Latest Movies", "type": "movie", "supports_pagination": True},
        {"id": "latest-episodes", "name": "Latest Episodes", "type": "series", "supports_pagination": True},
        {"id": "latest-tvshows", "name": "Latest TV Shows", "type": "series", "supports_pagination": True},
    ]

    def get_catalog_items(self, catalog_id, media_type="movie", genre=None, page=1, query=None,
                          limit=50, year=None, extra_filters=None, **kwargs):
        if query:
            return []  # the site has no search
        path = _CATALOG_PATHS.get(str(catalog_id or ""))
        if not path:
            return []
        try:
            page = max(1, int(page or 1))
        except (TypeError, ValueError):
            page = 1
        series = path != "movies"
        try:
            req = urllib.request.Request(f"{_SITES[0]}/{path}/latest/page-{page}.json",
                                         headers={"User-Agent": _UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=12, context=_SSL_CONTEXT) as resp:
                rows = json.loads(resp.read().decode("utf-8", errors="replace")).get("result") or []
        except Exception as e:
            logger.debug(f"VidSrc: catalog {path} page {page} failed: {e}")
            return []

        entries, seen = [], set()
        for row in rows:
            imdb = str((row or {}).get("imdb_id") or "").strip()
            if not re.fullmatch(r"tt\d{7,9}", imdb) or imdb in seen:
                continue  # the episode list names a show once per episode
            seen.add(imdb)
            raw_title = str(row.get("title") or row.get("show_title") or "").strip()
            m = re.match(r"^(.*?)\s+((?:19|20)\d{2})$", raw_title)
            entries.append({"imdb": imdb, "tmdb": str(row.get("tmdb_id") or "").strip(),
                            "title": m.group(1) if m else raw_title, "year": m.group(2) if m else "",
                            "quality": str(row.get("quality") or "")})
        try:
            limit = max(1, int(limit or 50))
        except (TypeError, ValueError):
            limit = 50
        entries = entries[:limit]
        if not entries:
            return []

        with ThreadPoolExecutor(max_workers=8) as pool:
            metas = list(pool.map(lambda e: _tmdb_card(e["imdb"], e["tmdb"], series), entries))
        items = []
        for e, meta in zip(entries, metas):
            item = {
                "id": e["imdb"],
                "imdb_id": e["imdb"],
                "title": meta.get("title") or e["title"] or e["imdb"],
                "year": meta.get("year") or e["year"],
                "type": "series" if series else "movie",
                "medium_cover_image": meta.get("poster", ""),
            }
            for key in ("background", "rating"):
                if meta.get(key):
                    item[key] = meta[key]
            if meta.get("tmdb_id"):
                item["tmdb_id"] = meta["tmdb_id"]
            items.append(item)
        return items

    def get_streams(self, imdb_id, media_type="movie", season=None, episode=None,
                    title=None, year=None, tmdb_id=None, **kwargs):
        if wasmtime is None:
            logger.warning("VidSrc needs the wasmtime package to decrypt streams")
            return []
        series = _is_series(media_type)
        if series:
            try:
                season, episode = int(season), int(episode)
            except (TypeError, ValueError):
                return []
        imdb = str(imdb_id or "").strip()
        imdb = imdb if re.fullmatch(r"tt\d{7,9}", imdb) else ""
        tmdb = str(tmdb_id or "").strip()
        if tmdb.startswith("tmdb:"):
            tmdb = tmdb.split(":", 1)[1].split(":", 1)[0]
        tmdb = tmdb if tmdb.isdigit() else ""
        media_id = tmdb or imdb
        if not media_id:
            return []  # ID only: never look anything up by title
        if tmdb and (not imdb or not title):
            meta_title, meta_year, meta_imdb = _tmdb_meta(tmdb, series)
            imdb = imdb or meta_imdb
            title = title or meta_title
            year = year or meta_year

        for site in _SITES:
            try:
                streams = self._streams_from(site, media_id, imdb, series, season, episode, title, year)
            except Exception as e:
                logger.debug(f"VidSrc: {site} failed: {e}")
                continue
            streams = _playable(streams)
            if streams:
                return streams
        return []

    def _streams_from(self, site, media_id, imdb, series, season, episode, title, year):
        session = _Session()
        if series:
            embed_url = f"{site}/embed/tv/{media_id}/{season}/{episode}"
            query = urllib.parse.urlencode({"type": "tv", "id": media_id, "season": season, "episode": episode})
        else:
            embed_url = f"{site}/embed/movie/{media_id}"
            query = urllib.parse.urlencode({"type": "movie", "id": media_id})

        # 1-3: gate handoff -> landing page -> player page with CONFIG.
        handoff = json.loads(session.text(f"{site}/vs_src.php?{query}", referer=embed_url,
                                          accept="application/json"))
        landing_url = handoff.get("src") if isinstance(handoff, dict) else None
        if not landing_url:
            return []
        player_origin = re.match(r"https?://[^/?#]+", landing_url).group(0)
        page = session.text(landing_url, referer=site + "/")
        landing = _window_object(page, "CFG") or {}
        if landing.get("playerUrl"):
            page = session.text(urllib.parse.urljoin(landing_url, landing["playerUrl"]), referer=landing_url)
        cfg = _window_object(page, "CONFIG")
        if not cfg or not cfg.get("apiToken") or cfg.get("rateLimited"):
            return []  # no player, or gated (captcha) / rate-limited
        api_token = cfg["apiToken"]
        api_url = cfg.get("api") or ""
        if not api_url and cfg.get("streamBase"):
            api_url = cfg["streamBase"] + (f"&season={season}&episode={episode}" if series else "") + "&stream_urls"
        if not api_url:
            return []
        if "stream_urls" not in api_url:
            api_url += "&stream_urls"
        api_url += "&api_token=" + urllib.parse.quote(api_token)

        # 4: stream data.
        data_resp = json.loads(session.text(api_url, referer=player_origin + "/", origin=player_origin,
                                            accept="application/json"))
        if str(data_resp.get("status_code")) != "200" or not data_resp.get("data"):
            return []
        data = data_resp["data"]
        found_imdb = str(data.get("imdb_id") or "")
        if imdb and found_imdb and found_imdb != imdb:
            logger.warning(f"VidSrc: asked for {imdb}, backend returned {found_imdb}; ignoring")
            return []
        if series and (str(data.get("season") or season) != str(season)
                       or str(data.get("episode") or episode) != str(episode)):
            return []

        encrypted = data.get("stream_urls")
        vs = data_resp.get("vs") or data_resp.get("vp") or data_resp.get("va") or {}
        if isinstance(encrypted, str):
            if not isinstance(vs, dict) or not (vs.get("wasm") or vs.get("wasm_url")):
                return []
            urls = _decrypt_stream_urls(session, vs, encrypted)
        else:
            urls = [u for u in (encrypted or []) if isinstance(u, str)]
        urls = [u for u in urls if re.match(r"^https?://", u, re.I)]
        if not urls:
            return []

        file_name = str(data.get("file_name") or "")
        q_match = _QUALITY_RE.search(file_name)
        quality = q_match.group(1).lower().replace("4k", "2160p") if q_match else "Auto"
        name = title or str(data.get("title") or "")
        label = (f"{name} S{season:02d}E{episode:02d}" if series
                 else (f"{name} ({year})" if name and year else name))
        file_tail = file_name.rsplit("/", 1)[-1]
        subtitles = []
        for sub in data_resp.get("default_subs") or []:
            if isinstance(sub, dict) and (sub.get("url") or sub.get("file")):
                subtitles.append({"url": sub.get("url") or sub.get("file"),
                                  "lang": sub.get("lang") or sub.get("language") or "und",
                                  "label": sub.get("label") or sub.get("lang") or "Subtitle"})

        # 5: per-host playback token.
        tokens = {}
        out = []
        for index, raw in enumerate(urls, start=1):
            host = re.match(r"https?://[^/?#]+", raw).group(0)
            if host not in tokens:
                try:
                    tokens[host] = _parse_token(session.text(
                        f"{host}/generate.php?api_token={urllib.parse.quote(api_token)}",
                        referer=player_origin + "/", origin=player_origin, timeout=8.0))
                except Exception as e:
                    logger.debug(f"VidSrc: token from {host} failed: {e}")
                    tokens[host] = ""
            token = tokens[host]
            if not token:
                continue
            expires = _token_expiry(token)
            details = " | ".join(p for p in (quality, "HLS", file_tail) if p)
            out.append({
                "name": f"VidSrc Server {index} {quality}",
                "title": f"{label}\n{details}" if label else details,
                "url": _apply_token(raw, token),
                "quality": quality,
                "is_hls": True,
                "headers": {"User-Agent": _UA, "Referer": player_origin + "/", "Origin": player_origin},
                "subtitles": subtitles,
                "has_expiring_credentials": True,
                "created_at": time.time(),
                **({"expires_at": expires} if expires else {}),
            })
        return out
