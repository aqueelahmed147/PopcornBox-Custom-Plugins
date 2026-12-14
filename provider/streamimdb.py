"""PopcornBox custom plugin for StreamIMDB (streamimdb.ru) and PlayIMDb (imdb.su).

Both sites embed the same "vaplayer" backend, keyed by IMDb (or TMDB) ID.
Since Dec 2026 streamimdb.ru/imdb.su only show a picker of third-party embeds;
the vaplayer backend itself is reached through ythd.org.
Flow: ythd.org embed -> vs_src.php -> landing page (window.CFG.playerUrl)
-> player page (window.CONFIG, single-use IP-bound apiToken)
-> stream data API (stream_urls encrypted, decrypted by the WebAssembly module
the API names) -> stream host /generate.php (IP-bound playback token, ~4 h).
The iOS variant of the playlists (/pli/) carries the token inside its bodies,
so only the master URL needs ?token= and any HLS player can play it, given the
player-site Referer/Origin headers. Hosts answer 502 for about half the
requests on that iOS path (/plai/), so the desktop variant (/pla/) is asked
for first: it is reliable but needs ?token= on every request, which
PopcornBox's HLS proxy carries over from the master URL. The iOS variant is
the fallback.

Catalog: streamimdb.ru's own lists (Movies, TV Shows, Most Viewed) with the
site's genre and year filters, and its search. A card's id is the title page
("streamimdb:https://streamimdb.ru/movie/<slug>"); playing it reads the
page's IMDb/TMDB id and looks the streams up by that id.

Safety: lookups are by ID only, never by title, and the API's own imdb_id
(plus season/episode for TV) must match the request or nothing is returned.

Standalone: Python standard library, plus the `wasmtime` package that
PopcornBox bundles (without it the plugin returns no streams).
"""

import base64
import html
import http.cookiejar
import json
import logging
import re
import socket
import ssl
import threading
import time
import urllib.parse
import urllib.request

try:
    import wasmtime
except Exception:  # bundled with PopcornBox; without it no streams can be decrypted
    wasmtime = None

logger = logging.getLogger("PopcornBox.Plugin.StreamIMDB")

# --- DNS-over-HTTPS resolver (these domains are often ISP-blocked) ---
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

try:
    _SSL_CONTEXT = ssl.create_default_context()
except Exception:
    _SSL_CONTEXT = None


_SITES = ("https://streamimdb.ru", "https://imdb.su")
# Where streams are looked up. streamimdb.ru and imdb.su now only offer a
# picker of third-party embeds ("our own servers, currently down"); their own
# vaplayer backend lives on at ythd.org ("Max"). The others are kept as
# fallbacks in case their own player comes back.
_STREAM_SITES = ("https://ythd.org",) + _SITES
# The player API returns /pli/ playlists (token inside the playlist bodies) for
# iOS user agents; those play in any HLS player once the master URL has ?token=.
_IOS_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
           "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1")
_PLAYER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36")
_QUALITY_RE = re.compile(r"\b(2160p|4k|1080p|720p|480p|360p)\b", re.I)


_CATALOG_SITE = _SITES[0]
_ROUTE_PREFIX = "streamimdb:"
# The site's own genre and year filters (same lists on /movies and /tv-shows).
_GENRES = ["Action", "Action & Adventure", "Adventure", "Animation", "Comedy", "Crime",
           "Documentary", "Drama", "Family", "Fantasy", "History", "Horror", "Kids", "Music",
           "Mystery", "News", "Reality", "Romance", "Science Fiction", "Sci-Fi & Fantasy", "Soap",
           "Talk", "Thriller", "TV Movie", "War", "War & Politics", "Western"]
_YEARS = [str(y) for y in range(2026, 2000, -1)]
_CARD_RE = re.compile(
    r'<div class="cb-card">\s*<a href="(?P<href>/(?:movie|tv)/[^"]+)">(?P<body>.*?)</a>', re.S)


def _parse_cards(page):
    items = []
    seen = set()
    for m in _CARD_RE.finditer(page):
        href, body = m.group("href"), m.group("body")
        if href in seen:
            continue
        seen.add(href)
        title = re.search(r'class="cb-card-title"[^>]*>([^<]+)<', body)
        if not title:
            continue
        poster = re.search(r'<img[^>]+src="([^"]+)"', body)
        meta = re.search(r'class="cb-card-meta">([^<]*)<', body)
        year = (meta.group(1).strip() if meta else "")
        items.append({
            "id": _ROUTE_PREFIX + _CATALOG_SITE + href,
            "title": html.unescape(title.group(1)).strip(),
            "year": year if re.fullmatch(r"(19|20)\d\d", year) else None,
            "type": "series" if href.startswith("/tv/") else "movie",
            "medium_cover_image": poster.group(1).replace("/w342/", "/w500/") if poster else "",
        })
    return items


def _page_ids(page_url):
    """(imdb id or "", tmdb id or "", series?) named by a streamimdb title page.
    Only a page naming exactly one title of each kind counts."""
    if not any(page_url.startswith(site + "/") for site in _SITES):
        return "", "", False
    series = "/tv/" in urllib.parse.urlsplit(page_url).path[:4]
    page = _Session(_PLAYER_UA).get(page_url, referer=_CATALOG_SITE + "/").decode("utf-8", errors="replace")
    imdbs = set(re.findall(r"imdb\.com/title/(tt\d{7,9})", page))
    tmdbs = set(re.findall(r"themoviedb\.org/%s/(\d+)" % ("tv" if series else "movie"), page))
    return (imdbs.pop() if len(imdbs) == 1 else "", tmdbs.pop() if len(tmdbs) == 1 else "", series)


_JS_OBJ_RES = (
    re.compile(r"(?:const|var|let)\s+CONFIG\s*=\s*(\{.*?\});", re.S),
    re.compile(r"window\.CONFIG\s*=\s*(\{.*?\});\s*</script>", re.S),
)


def _js_object(page, patterns):
    for pattern in patterns:
        m = pattern.search(page)
        if m:
            try:
                obj = json.loads(m.group(1))
            except ValueError:
                continue
            if isinstance(obj, dict):
                return obj
    return None


def _player_config(session, site, path):
    """(CONFIG of the vaplayer page, its URL) for an embed path, following the
    site's hops: embed page -> source API (vs_src.php / va_src.php) -> landing
    page (window.CFG.playerUrl) -> player page (window.CONFIG with apiToken)."""
    url, referer = site + path, site + "/"
    page = session.get(url, referer=referer).decode("utf-8", errors="replace")
    for _hop in range(4):
        cfg = _js_object(page, _JS_OBJ_RES)
        if cfg and (cfg.get("apiToken") or cfg.get("api") or cfg.get("streamBase") or cfg.get("mediaId")):
            return cfg, url
        landing = _js_object(page, (re.compile(r"window\.CFG\s*=\s*(\{.*?\});\s*</script>", re.S),))
        if landing and landing.get("playerUrl"):
            url, referer = urllib.parse.urljoin(url, landing["playerUrl"]), url
            page = session.get(url, referer=referer).decode("utf-8", errors="replace")
            continue
        src_api = re.search(r'data-api="([^"]+)"', page)
        if src_api:
            src_url = urllib.parse.urljoin(url, html.unescape(src_api.group(1)))
        elif "SP_CONFIG" in page or _hop == 0:
            src_url = f"{site}/embed/va_src.php?path={urllib.parse.quote(path, safe='')}"
        else:
            return None, url
        handoff = json.loads(session.get(src_url, referer=url, accept="application/json"))
        nxt = handoff.get("src") if isinstance(handoff, dict) else None
        if not nxt or nxt == url:
            return None, url
        url, referer = nxt, url
        page = session.get(url, referer=referer).decode("utf-8", errors="replace")
    return None, url


def _is_series(media_type):
    return str(media_type or "").lower() in ("series", "tv", "show", "shows", "anime")


class _Session:
    def __init__(self, user_agent=_IOS_UA):
        self._ua = user_agent
        jar = http.cookiejar.CookieJar()
        handlers = [urllib.request.HTTPCookieProcessor(jar)]
        if _SSL_CONTEXT is not None:
            handlers.append(urllib.request.HTTPSHandler(context=_SSL_CONTEXT))
        self._opener = urllib.request.build_opener(*handlers)

    def get(self, url, referer=None, origin=None, accept=None, timeout=15.0):
        headers = {"User-Agent": self._ua}
        if referer:
            headers["Referer"] = referer
        if origin:
            headers["Origin"] = origin
        if accept:
            headers["Accept"] = accept
        with self._opener.open(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
            return resp.read()


def _decrypt_stream_urls(session, va, encrypted):
    """Run the WebAssembly module named by the API to decrypt stream_urls."""
    wasm = base64.b64decode(va["wasm"]) if va.get("wasm") else session.get(va["wasm_url"])
    engine = wasmtime.Engine()
    store = wasmtime.Store(engine)
    exports = wasmtime.Instance(store, wasmtime.Module(engine, wasm), []).exports(store)
    memory = exports["memory"]
    raw = base64.b64decode(encrypted)
    ptr = exports["alloc"](store, len(raw))
    memory.write(store, raw, ptr)
    out_len = exports["decrypt"](store, ptr, len(raw))
    text = bytes(memory.read(store, ptr + 12, ptr + 12 + out_len)).decode("utf-8", errors="replace")
    return [line.strip() for line in text.split("\n") if line.strip()]


def _parse_token(text):
    t = str(text or "").strip()
    if t[:1] in ("{", "["):
        try:
            j = json.loads(t)
            if isinstance(j, str):
                return j
            if isinstance(j, dict):
                return j.get("token") or j.get("data") or j.get("string") or j.get("result") or ""
        except ValueError:
            return ""
    return t.strip('"')


def _token_expiry(token):
    try:
        payload = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))
        return float(payload.get("exp") or 0) or None
    except Exception:
        return None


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


class Scraper:
    id = "custom.streamimdb"
    name = "StreamIMDB"
    version = "1.3.0"
    description = ("Direct HLS streams from streamimdb.ru / imdb.su (vaplayer), looked up by IMDb/TMDB ID; "
                   "browse streamimdb.ru's movies and TV shows.")
    author = "PopcornBox custom plugin"
    media_types = ["movie", "series"]
    capabilities = ["stream", "catalog"]
    catalog_sections = [
        {"id": "movies", "name": "Movies", "type": "movie", "genres": _GENRES, "years": _YEARS,
         "supports_pagination": True},
        {"id": "most-viewed", "name": "Most Viewed Movies", "type": "movie", "supports_pagination": True},
        {"id": "tv-shows", "name": "TV Shows", "type": "series", "genres": _GENRES, "years": _YEARS,
         "supports_pagination": True},
        {"id": "most-viewed-tv", "name": "Most Viewed TV", "type": "series", "supports_pagination": True},
    ]
    lookup = "id"  # streams are looked up strictly by IMDb/TMDB ID, never by title

    def get_catalog_items(self, catalog_id, media_type="movie", genre=None, page=1, query=None,
                          limit=50, year=None, extra_filters=None, **kwargs):
        section = next((sec for sec in self.catalog_sections if sec["id"] == catalog_id), None)
        if section is None:
            return []
        try:
            page = max(1, int(page or 1))
        except (TypeError, ValueError):
            page = 1
        if query:
            if page > 1:
                return []  # the site's search has a single page
            url = f"{_CATALOG_SITE}/search?" + urllib.parse.urlencode({"q": str(query).strip()})
        else:
            params = {}
            if genre and genre in (section.get("genres") or []):
                params["genre"] = genre
            if year and str(year) in (section.get("years") or []):
                params["year"] = str(year)
            if page > 1:
                params["page"] = page
            url = f"{_CATALOG_SITE}/{catalog_id}" + ("?" + urllib.parse.urlencode(params) if params else "")
        try:
            text = _Session(_PLAYER_UA).get(url, referer=_CATALOG_SITE + "/").decode("utf-8", errors="replace")
        except Exception as e:
            logger.debug(f"StreamIMDB catalog {url} failed: {e}")
            return []
        items = [it for it in _parse_cards(text) if it["type"] == section["type"]]
        return items[:limit] if limit else items

    def get_item_ids(self, item_id):
        """IMDb/TMDB ids of one of our own cards, read from its title page."""
        item_id = str(item_id or "")
        if not item_id.startswith(_ROUTE_PREFIX):
            return {}
        imdb, tmdb, series = _page_ids(item_id[len(_ROUTE_PREFIX):])
        if not imdb and not tmdb:
            return {}
        return {"imdb_id": imdb, "tmdb_id": tmdb, "type": "series" if series else "movie"}

    def get_streams(self, imdb_id, media_type="movie", season=None, episode=None,
                    title=None, year=None, tmdb_id=None, **kwargs):
        if wasmtime is None:
            logger.warning("StreamIMDB needs the wasmtime package to decrypt streams")
            return []
        if str(imdb_id or "").startswith(_ROUTE_PREFIX):
            # One of our own cards: its title page names the IMDb/TMDB id.
            try:
                page_imdb, page_tmdb, page_series = _page_ids(str(imdb_id)[len(_ROUTE_PREFIX):])
            except Exception as e:
                logger.debug(f"StreamIMDB: title page {imdb_id} failed: {e}")
                return []
            if not page_imdb and not page_tmdb:
                return []
            imdb_id, tmdb_id = page_imdb, page_tmdb
            media_type = "series" if page_series else "movie"
        imdb = str(imdb_id or "").strip()
        imdb = imdb if re.fullmatch(r"tt\d{7,9}", imdb) else ""
        tmdb = str(tmdb_id or "").strip()
        if tmdb.startswith("tmdb:"):
            tmdb = tmdb.split(":", 1)[1].split(":", 1)[0]
        media_id = imdb or (tmdb if tmdb.isdigit() else "")
        if not media_id:
            return []  # ID only: never look anything up by title
        series = _is_series(media_type)
        if series and (season is None or episode is None):
            return []
        path = f"/embed/tv/{media_id}/{int(season)}/{int(episode)}" if series else f"/embed/movie/{media_id}"

        for site in _STREAM_SITES:
            # Each attempt needs a new player page: its apiToken is single-use.
            for user_agent in (_PLAYER_UA, _IOS_UA):
                try:
                    streams = self._streams_from(site, path, imdb, series, season, episode, title, year, user_agent)
                except Exception as e:
                    logger.debug(f"StreamIMDB: {site} failed for {path}: {e}")
                    break
                streams = _playable(streams)
                if streams:
                    return streams
                logger.debug(f"StreamIMDB: {site} {'iOS' if user_agent == _IOS_UA else 'desktop'} playlists unplayable")
        return []

    def _streams_from(self, site, path, imdb, series, season, episode, title, year, user_agent=_IOS_UA):
        session = _Session(user_agent)
        cfg, player_url = _player_config(session, site, path)
        if not cfg:
            return []
        player_origin = re.match(r"https?://[^/]+", player_url).group(0)
        api_token = cfg.get("apiToken")
        if not api_token or cfg.get("rateLimited"):
            return []  # gated (captcha) or rate-limited page

        if series:
            base = cfg.get("streamBase") or ""
            api_url = (base + "&" + urllib.parse.urlencode({"season": int(season), "episode": int(episode)})
                       + "&stream_urls") if base else ""
        else:
            api_url = cfg.get("api") or ""
        if not api_url and cfg.get("mediaId"):  # older player pages: the API is built from the ids
            query = {("imdb" if cfg.get("idType") == "imdb" else "tmdb"): cfg.get("mediaId"),
                     "type": cfg.get("mediaType")}
            if cfg.get("mediaType") == "tv":
                query.update(season=cfg.get("season"), episode=cfg.get("episode"))
            api_url = (cfg.get("streamDataApiUrl") or "https://streamdata.vaplayer.ru/api.php") + "?" + \
                urllib.parse.urlencode(query)
        if not api_url:
            return []
        if "stream_urls" not in api_url:
            api_url += "&stream_urls"
        api_url += "&api_token=" + urllib.parse.quote(api_token)
        data_resp = json.loads(session.get(api_url, referer=player_origin + "/", origin=player_origin,
                                           accept="application/json"))
        if str(data_resp.get("status_code")) != "200":
            return []
        data = data_resp.get("data") or {}

        # Identity check: the backend says which title it found.
        found_imdb = str(data.get("imdb_id") or cfg.get("imdb") or "")
        if imdb and found_imdb and found_imdb != imdb:
            logger.warning(f"StreamIMDB: asked for {imdb}, backend returned {found_imdb}; ignoring")
            return []
        if series and (str(data.get("season") or season) != str(season) or str(data.get("episode") or episode) != str(episode)):
            return []

        encrypted = data.get("stream_urls")
        va = data_resp.get("vs") or data_resp.get("vp") or data_resp.get("va") or {}
        if isinstance(encrypted, str):
            if not isinstance(va, dict) or not (va.get("wasm") or va.get("wasm_url")):
                return []
            urls = _decrypt_stream_urls(session, va, encrypted)
        else:
            urls = [u for u in (encrypted or []) if isinstance(u, str)]

        file_name = str(data.get("file_name") or "")
        q_match = _QUALITY_RE.search(file_name)
        quality = q_match.group(1).lower().replace("4k", "2160p") if q_match else "Auto"
        label = (f"{title} S{int(season):02d}E{int(episode):02d}" if series else
                 (f"{title} ({year})" if title and year else (title or data.get("title") or "")))
        subtitles = []
        for sub in data_resp.get("default_subs") or []:
            if isinstance(sub, dict) and (sub.get("url") or sub.get("file")):
                subtitles.append({"url": sub.get("url") or sub.get("file"),
                                  "lang": sub.get("lang") or sub.get("language") or "und",
                                  "label": sub.get("label") or sub.get("lang") or "Subtitle"})

        host_tokens = {}
        out = []
        for index, url in enumerate(urls, start=1):
            if not url.startswith("http"):
                continue
            host = re.match(r"https?://[^/]+", url).group(0)
            if host not in host_tokens:
                try:
                    host_tokens[host] = _parse_token(session.get(
                        f"{host}/generate.php?api_token={urllib.parse.quote(api_token)}",
                        referer=player_origin + "/", origin=player_origin, timeout=8.0).decode("utf-8", errors="replace"))
                except Exception as e:
                    logger.debug(f"StreamIMDB: token for {host} failed: {e}")
                    host_tokens[host] = ""
            token = host_tokens[host]
            if not token:
                continue
            parts = urllib.parse.urlsplit(url)
            params = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query) if k not in ("token", "cast_token")]
            params.append(("token", token))
            stamped = urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(params)))
            expires = _token_expiry(token)
            out.append({
                "name": f"StreamIMDB Server {index} {quality}",
                "title": f"{label}\n{quality} | HLS | {file_name.rsplit('/', 1)[-1]}".strip(),
                "url": stamped,
                "quality": quality,
                "is_hls": True,
                "headers": {"User-Agent": _PLAYER_UA, "Referer": player_origin + "/", "Origin": player_origin},
                "subtitles": subtitles,
                "has_expiring_credentials": True,
                "created_at": time.time(),
                **({"expires_at": expires} if expires else {}),
            })
        return out
