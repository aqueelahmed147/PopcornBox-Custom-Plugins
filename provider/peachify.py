"""PopcornBox custom scraper for Peachify (peachify.net).

Peachify's player (peachify.net/movie/{tmdb}) is a thin wrapper that iframes
player.moonflix.website, whose /player/media.js resolves streams from two JSON
APIs keyed on the TMDB id:

  primary: https://vidbolt.onrender.com/api/stream?tmdb=ID&type=movie
           https://vidbolt.onrender.com/api/stream?tmdb=ID&s=S&e=E
           -> {"available": true, "sources": [{"url": ".../index.m3u8", "quality": "1080p"}]}
  backup:  https://vidzy-0aej.onrender.com/api/stream?type=movie|tv&tmdb=ID[&s=S&e=E]
           -> {"available": true, "m3u8": "..."}

Neither API sits behind a Cloudflare challenge. Both run on Render's free tier,
so the first request after idle can take several seconds while the service
wakes. Every playlist is fetched once before being returned so dead CDNs (the
backup's fastcloud.live zone has been suspended by Cloudflare) are dropped
instead of being offered to the player.
"""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request


_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_PLAYER_ORIGIN = "https://player.moonflix.website"

# (label, api url, referer the player sends to the CDN for that API's streams)
# The player moves its APIs between Render services (vidbolt -> vidb-02at in
# Nov 2026). These are the last known URLs; when one stops answering JSON the
# current ones are read from the live player bundle (_discover_api_urls).
_PRIMARY = ("Orion", "https://vidb-02at.onrender.com/api/stream", "https://embed.filmu.in/")
_BACKUP = ("Vidzee", "https://vidzy-0aej.onrender.com/api/stream", "https://player.vidzee.wtf/")
_PLAYER_MEDIA_JS = _PLAYER_ORIGIN + "/player/media.js?v=20"
_DISCOVERED = {}

_API_TIMEOUT = 12.0
_CHECK_TIMEOUT = 6.0


# PopcornBox kills a plugin after 25 s and its runner waits for every worker
# thread before exiting, so the whole lookup runs on one time budget: each
# request's timeout is capped by what is left and later requests fail at once.
_LOOKUP_BUDGET = 17.0
_DEADLINE = [None]


def _budget(timeout):
    if _DEADLINE[0] is None:
        return timeout
    remaining = _DEADLINE[0] - time.monotonic()
    if remaining <= 0.2:
        raise TimeoutError("lookup time budget used up")
    return min(timeout, remaining)


def _open(request, timeout):
    return urllib.request.urlopen(request, timeout=_budget(timeout))


def _get(url, headers, timeout, limit=2_000_000):
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, **headers})
    with _open(request, timeout) as response:
        return response.read(limit)


def _api_json(url):
    raw = _get(
        url,
        {
            "Accept": "application/json, */*;q=0.1",
            "Origin": _PLAYER_ORIGIN,
            "Referer": _PLAYER_ORIGIN + "/",
        },
        _API_TIMEOUT,
    )
    data = json.loads(raw.decode("utf-8-sig"))
    return data if isinstance(data, dict) else {}


def _discover_api_urls():
    """{"primary": url, "backup": url} read from the player's media.js (once per lookup)."""
    if "done" in _DISCOVERED:
        return _DISCOVERED
    _DISCOVERED["done"] = True
    try:
        text = _get(_PLAYER_MEDIA_JS, {"Referer": _PLAYER_ORIGIN + "/"}, _CHECK_TIMEOUT, limit=400_000).decode("utf-8", "replace")
    except Exception:
        return _DISCOVERED
    for key, const in (("primary", "STREAM_API_URL"), ("backup", "BACKUP_STREAM_API_URL")):
        found = re.search(r"\b" + const + r"\s*=\s*['\"](https://[^'\"]+)['\"]", text)
        if found:
            _DISCOVERED[key] = found.group(1)
    return _DISCOVERED


def _api_json_with_discovery(api, key, query):
    """GET api?query; if the service is gone (HTTP error, HTML page), retry once
    on the URL the live player uses now."""
    try:
        return _api_json(f"{api}?{query}")
    except (urllib.error.URLError, ValueError, OSError) as first_error:
        current = _discover_api_urls().get(key)
        if not current or current == api:
            raise first_error
        return _api_json(f"{current}?{query}")


_DIRECT_FILE_RE = re.compile(r"\.(mp4|mkv|webm|m4v|mov)(?:$|[?#])", re.I)
# A feature film is far larger than this; smaller files are promos/notices.
_MIN_DIRECT_BYTES = 40 * 1024 * 1024


def _is_direct_file(url):
    return bool(_DIRECT_FILE_RE.search(urllib.parse.urlsplit(url).path + "?"))


def _probe_direct(url, referer):
    """Size in bytes of a direct video file (0 when unknown), None when it does not serve video."""
    headers = {**_cdn_headers(referer), "Range": "bytes=0-1"}
    request = urllib.request.Request(url, headers=headers)
    try:
        with _open(request, _CHECK_TIMEOUT) as response:
            ctype = (response.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype:
                return None
            total = response.headers.get("Content-Range", "").rsplit("/", 1)[-1]
            return int(total) if total.isdigit() else int(response.headers.get("Content-Length") or 0)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def _is_http_url(value):
    if not isinstance(value, str):
        return False
    parsed = urllib.parse.urlsplit(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _primary_sources(tmdb, is_series, season, episode):
    label, api, referer = _PRIMARY
    params = {"tmdb": tmdb}
    if is_series:
        params.update({"s": str(season), "e": str(episode)})
    else:
        params["type"] = "movie"
    data = _api_json_with_discovery(api, "primary", urllib.parse.urlencode(params))
    if data.get("available") is False:
        return []

    found = []
    for source in data.get("sources") or []:
        if isinstance(source, dict) and _is_http_url(source.get("url")):
            found.append((label, source["url"], str(source.get("quality") or ""), referer))
    if not found and data.get("m3u8_path") and data.get("_base"):
        url = urllib.parse.urljoin(str(data["_base"]).rstrip("/") + "/", str(data["m3u8_path"]))
        if _is_http_url(url):
            found.append((label, url, "", referer))
    return found


def _backup_sources(tmdb, is_series, season, episode):
    label, api, referer = _BACKUP
    params = {"type": "tv" if is_series else "movie", "tmdb": tmdb}
    if is_series:
        params.update({"s": str(season), "e": str(episode)})
    data = _api_json_with_discovery(api, "backup", urllib.parse.urlencode(params))
    if data.get("available") is False:
        return []

    url = data.get("m3u8")
    if not _is_http_url(url):
        url = next(
            (s.get("url") for s in data.get("sources") or [] if isinstance(s, dict) and _is_http_url(s.get("url"))),
            None,
        )
    return [(label, url, "", referer)] if url else []


# --- Nitno (vidout.pages.dev): public GitHub index of HLS links ---------------

_NITNO_INDEX = "https://raw.githubusercontent.com/Watchout2025/api/refs/heads/main/hls"
_NITNO_REFERER = "https://vidout.pages.dev/"


def _nitno_sources(tmdb, is_series, season, episode):
    if is_series:
        raw = _get(f"{_NITNO_INDEX}/tv/{tmdb}/S{season}.json", {}, _CHECK_TIMEOUT)
        url = (json.loads(raw.decode("utf-8-sig")) or {}).get(str(episode))
    else:
        url = _get(f"{_NITNO_INDEX}/movie/{tmdb}", {}, _CHECK_TIMEOUT).decode("utf-8").strip()
    return [("Nitno", url, "", _NITNO_REFERER)] if _is_http_url(url) else []


# --- Hexon (nxsha.space): AES-wrapped provider API ------------------------------
# The player asks /api/servers for its providers, then /api/sources per
# provider. Requests and responses are CryptoJS AES strings (OpenSSL "Salted__"
# format, MD5 key derivation, AES-256-CBC) under a passphrase in the bundle,
# base64url encoded; responses arrive as {"_hash": <ciphertext>}.

_HEXON_SITE = "https://nxsha.space"
_HEXON_PASSPHRASE = b"38c8cd65d781936f4b9fe1fd985234fd7335699855051abf76ea3493bcfc0120"
_HEXON_MAX_PROVIDERS = 12


def _hexon_cipher(salt, encrypt):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    derived, block = b"", b""
    while len(derived) < 48:
        block = hashlib.md5(block + _HEXON_PASSPHRASE + salt).digest()
        derived += block
    cipher = Cipher(algorithms.AES(derived[:32]), modes.CBC(derived[32:48]))
    return cipher.encryptor() if encrypt else cipher.decryptor()


def _hexon_encode(payload):
    from cryptography.hazmat.primitives import padding

    payload = dict(payload, _req_ts=int(time.time() * 1000), _req_salt=os.urandom(5).hex())
    padder = padding.PKCS7(128).padder()
    data = padder.update(json.dumps(payload, separators=(",", ":")).encode()) + padder.finalize()
    salt = os.urandom(8)
    enc = _hexon_cipher(salt, True)
    blob = b"Salted__" + salt + enc.update(data) + enc.finalize()
    return base64.b64encode(blob).decode().replace("+", "-").replace("/", "_").rstrip("=")


def _hexon_decode(text):
    from cryptography.hazmat.primitives import padding

    text = text.replace("-", "+").replace("_", "/")
    raw = base64.b64decode(text + "=" * (-len(text) % 4))
    if raw[:8] != b"Salted__":
        return {}
    dec = _hexon_cipher(raw[8:16], False)
    unpadder = padding.PKCS7(128).unpadder()
    data = unpadder.update(dec.update(raw[16:]) + dec.finalize()) + unpadder.finalize()
    return json.loads(data.decode("utf-8"))


def _hexon_get(path, payload, referer):
    url = f"{_HEXON_SITE}{path}?q={urllib.parse.quote(_hexon_encode(payload))}"
    raw = _get(url, {"Referer": referer, "Accept": "*/*"}, _CHECK_TIMEOUT)
    return _hexon_decode(json.loads(raw.decode("utf-8")).get("_hash") or "")


def _hexon_sources(tmdb, is_series, season, episode, imdb):
    try:
        import cryptography  # noqa: F401  (only needed for this source)
    except ImportError:
        return []
    kind = "tv" if is_series else "movie"
    referer = f"{_HEXON_SITE}/embed/{kind}/{tmdb}" + (f"/{season}/{episode}" if is_series else "")
    query = {"tmdbId": str(tmdb), "imdb_id": imdb, "type": kind,
             "season": str(season) if is_series else "", "episode": str(episode) if is_series else ""}
    servers = [
        s for s in (_hexon_get("/api/servers", query, referer).get("servers") or [])
        if isinstance(s, dict) and s.get("scraper") and s.get("enabled") is not False and not s.get("disabled")
        and s.get("web_support") is not False and s.get("scraper") != "showbox-online"
    ]

    def priority(server):
        try:
            return float(server.get("high_priority"))
        except (TypeError, ValueError):
            return float("inf")

    servers = sorted(servers, key=priority)[:_HEXON_MAX_PROVIDERS]

    def provider_sources(server):
        try:
            data = _hexon_get("/api/sources", dict(query, ex_lang=False, provider=server["scraper"]), referer)
        except Exception:
            return []
        name = re.sub(r"\s*-?\s*\[.*?\]\s*", "", str(server.get("name") or server["scraper"])).strip()
        found = []
        for source in data.get("sources") or []:
            url = source.get("url") if isinstance(source, dict) else None
            if not _is_http_url(url) or source.get("isEmbed") or str(source.get("type") or "").lower() in ("embed", "mp4"):
                continue
            found.append((f"Hexon {name}", url, str(source.get("quality") or ""), _HEXON_SITE + "/"))
        return found

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        return [item for group in pool.map(provider_sources, servers) for item in group]


# --- Vidy (vidy.st): encrypted source API on api.wecollege.net ----------------
# Protocol, from the vidy.st player bundle: GET /seed?mediaId=<tmdb> returns a
# short-lived seed shared by every server; GET /<server>/sources with enc=2 and
# that seed returns base64url data XORed with a keystream derived from
# (seed, tmdb id). The plaintext starts with the magic "mvm1" followed by JSON
# {"sources": [{"quality", "url"}], "subtitles": [...]}. The API rate-limits
# seeds per IP, so one seed is fetched per lookup and reused.

_VIDY_API = "https://api.wecollege.net"
_VIDY_REFERER = "https://www.vidy.st/"
# Each entry is tried in order until one answers; entries run in parallel.
# Miami/Boise carry per-quality playlists up to 2160p, Seattle a multi-quality
# master, Delhi Hindi audio.
_VIDY_SERVER_GROUPS = (("Miami", "Boise"), ("Seattle",), ("Delhi",))
_M32 = 0xFFFFFFFF
_GOLDEN = 0x9E3779B9


def _imul(a, b):
    return (a * b) & _M32


def _mix32(e):
    e &= _M32
    e ^= e >> 16
    e = _imul(e, 2246822507)
    e ^= e >> 13
    e = _imul(e, 3266489909)
    e ^= e >> 16
    return e & _M32


def _rotl32(e, t):
    e &= _M32
    t &= 31
    return e if t == 0 else ((e << t) | (e >> (32 - t))) & _M32


def _vidy_keystream(seed, media_id, length):
    fnv = 2166136261
    for ch in seed:
        fnv = _imul(fnv ^ ord(ch), 16777619)
    s = _mix32(_mix32(fnv) ^ _mix32((media_id & _M32) ^ _GOLDEN))
    table = {}
    for e in range(8):
        slot = s % 61
        s = _rotl32((s + _GOLDEN) & _M32, 7 + (7 & e))
        table[slot] = (s ^ _mix32(s)) & _M32
        s = _mix32((s + slot) & _M32)
    acc = _mix32(2779096485 ^ s)
    out = bytearray()
    counter = 0
    while len(out) < length:
        d = acc % 61
        sv = (table.get(d, 0) ^ _imul(_GOLDEN, counter + 1)) & _M32
        mask = _M32 if d in table else 0
        word = ((acc ^ sv) | (acc & sv & mask)) & _M32
        word = (_rotl32((word + acc) & _M32, d & 31) ^ _rotl32(acc, _imul(d, 7) & 31)) & _M32
        acc = _mix32((word + _GOLDEN) & _M32)
        table[d] = acc
        counter += 1
        out.extend(acc.to_bytes(4, "little"))
    return bytes(out[:length])


def _vidy_decrypt(payload, seed, media_id):
    text = payload.replace("-", "+").replace("_", "/")
    data = bytearray(base64.b64decode(text + "=" * (-len(text) % 4)))
    for i, k in enumerate(_vidy_keystream(seed, media_id, len(data))):
        data[i] ^= k
    if bytes(data[:4]) != b"mvm1":
        raise ValueError("vidy payload did not decrypt")
    return json.loads(data[4:].decode("utf-8"))


def _vidy_get(path, params):
    url = f"{_VIDY_API}{path}?{urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, '')})}"
    headers = {"Origin": _VIDY_REFERER.rstrip("/"), "Referer": _VIDY_REFERER, "Accept": "application/json, text/plain, */*"}
    return _get(url, headers, _CHECK_TIMEOUT).decode("utf-8")


def _vidy_server(name, seed, query, tmdb):
    raw = _vidy_get(f"/{name.lower()}/sources", query)
    try:
        raw = json.loads(raw)
    except ValueError:
        pass
    data = _vidy_decrypt(raw, seed, int(tmdb))
    found = []
    for source in data.get("sources") or []:
        url = source.get("url") if isinstance(source, dict) else None
        if _is_http_url(url):
            found.append((f"Vidy {name}", url, str(source.get("quality") or ""), _VIDY_REFERER))
    return found


def _vidy_sources(tmdb, is_series, season, episode, title, year, imdb):
    if not title:
        return []
    seed = json.loads(_vidy_get("/seed", {"mediaId": tmdb}))["seed"]
    query = {
        # The site encodes the title once itself and then again as a URL param.
        "title": urllib.parse.quote(title, safe="-_.!~*'()"),
        "mediaType": "tv" if is_series else "movie",
        "year": year,
        "seasonId": season if is_series else 1,
        "episodeId": episode if is_series else 1,
        "tmdbId": tmdb,
        "imdbId": imdb,
        "enc": "2",
        "seed": seed,
    }

    def first_answer(group):
        for name in group:
            try:
                found = _vidy_server(name, seed, query, tmdb)
            except Exception:
                continue
            if found:
                return found
        return []

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(_VIDY_SERVER_GROUPS)) as pool:
        results = list(pool.map(first_answer, _VIDY_SERVER_GROUPS))
    return [item for group in results for item in group]



_ATTR_RE = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')
_PROBE_TIMEOUT = 5.0
_PROBE_BYTES = 192 * 1024
# PopcornBox's HLS proxy keeps only the named variant of a master playlist when
# the stream URL carries this fragment, so each quality can be its own stream.
_VARIANT_PIN = "pb-variant"


def _cdn_headers(referer):
    """Headers the web player's CDN requests carry. Some CDNs (vercetti.org)
    reject requests whose Origin does not match the embed page."""
    parsed = urllib.parse.urlsplit(referer)
    return {
        "User-Agent": _USER_AGENT,
        "Referer": referer,
        "Origin": f"{parsed.scheme}://{parsed.netloc}",
    }


def _fetch_playlist(url, referer):
    """Return the playlist text, or None when the URL does not serve an HLS playlist."""
    try:
        raw = _get(url, {**_cdn_headers(referer), "Accept": "*/*"}, _CHECK_TIMEOUT, limit=512_000)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None
    text = raw.decode("utf-8", "replace").lstrip("﻿")
    return text if text.lstrip().startswith("#EXTM3U") else None


def _parse_master(text):
    """Return (variants, audio_names). Each variant: uri, label height, bandwidth."""
    variants = []
    audio = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF:"):
            uri = next((l.strip() for l in lines[i + 1:] if l.strip() and not l.startswith("#")), "")
            res = re.search(r"RESOLUTION=\d+x(\d+)", line)
            bw = re.search(r"(?<![-A-Z])BANDWIDTH=(\d+)", line)
            if uri:
                variants.append({
                    "uri": uri,
                    "label_height": int(res.group(1)) if res else 0,
                    "bandwidth": int(bw.group(1)) if bw else 0,
                })
        elif line.startswith("#EXT-X-MEDIA:") and "TYPE=AUDIO" in line:
            attrs = {k: v.strip('"') for k, v in _ATTR_RE.findall(line[len("#EXT-X-MEDIA:"):])}
            name = re.sub(r"^\d+\.\s*", "", attrs.get("NAME") or attrs.get("LANGUAGE") or "").strip()
            if name and name not in audio:
                audio.append(name)
    return variants, audio


# --- real video height from the first segment (H.264 SPS) -------------------

def _sps_height(sps):
    data = re.sub(b"\x00\x00\x03", b"\x00\x00", bytes(sps))
    pos = [0]

    def u(n):
        value = 0
        for _ in range(n):
            value = (value << 1) | ((data[pos[0] >> 3] >> (7 - (pos[0] & 7))) & 1)
            pos[0] += 1
        return value

    def ue():
        zeros = 0
        while u(1) == 0:
            zeros += 1
            if zeros > 31:
                raise ValueError
        return (1 << zeros) - 1 + u(zeros)

    def se():
        k = ue()
        return (k + 1) // 2 if k & 1 else -(k // 2)

    profile = u(8)
    u(16)
    ue()
    chroma = 1
    if profile in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135):
        chroma = ue()
        if chroma == 3:
            u(1)
        ue()
        ue()
        u(1)
        if u(1):
            for i in range(8 if chroma != 3 else 12):
                if u(1):
                    last = nxt = 8
                    for _ in range(16 if i < 6 else 64):
                        if nxt:
                            nxt = (last + se() + 256) % 256
                        last = nxt or last
    ue()
    poc = ue()
    if poc == 0:
        ue()
    elif poc == 1:
        u(1)
        se()
        se()
        for _ in range(ue()):
            se()
    ue()
    u(1)
    ue()
    map_units = ue() + 1
    frame_mbs_only = u(1)
    if not frame_mbs_only:
        u(1)
    u(1)
    height = (2 - frame_mbs_only) * map_units * 16
    if u(1):
        ue()
        ue()
        top, bottom = ue(), ue()
        height -= (top + bottom) * (2 - frame_mbs_only) * (2 if chroma == 1 else 1)
    return height


def _ts_height(data):
    """Height from the first H.264 SPS in an MPEG-TS chunk (fake image headers allowed)."""
    start = next(
        (o for o in range(min(len(data) - 377, 4096)) if data[o] == 0x47 and data[o + 188] == 0x47 and data[o + 376] == 0x47),
        None,
    ) if len(data) > 377 else None
    if start is None:
        return 0
    streams = {}
    for p in range(start, len(data) - 187, 188):
        if data[p] != 0x47:
            break
        pid = ((data[p + 1] & 0x1F) << 8) | data[p + 2]
        afc = (data[p + 3] >> 4) & 3
        body = p + 4 + (1 + data[p + 4] if afc & 2 else 0)
        if afc & 1 and body < p + 188:
            streams.setdefault(pid, bytearray()).extend(data[body:p + 188])
    for payload in streams.values():
        idx = payload.find(b"\x00\x00\x01")
        while idx != -1 and idx + 4 < len(payload):
            if payload[idx + 3] & 0x1F == 7:
                end = payload.find(b"\x00\x00\x01", idx + 4)
                try:
                    height = _sps_height(payload[idx + 4:end if end != -1 else len(payload)])
                except (IndexError, ValueError):
                    height = 0
                if 64 <= height <= 4320:
                    return height
            idx = payload.find(b"\x00\x00\x01", idx + 3)
    return 0


def _child_url(parent_url, ref):
    """Resolve a playlist entry the way PopcornBox's HLS proxy does: relative
    entries inherit the parent's query string (some CDNs key content on it)."""
    url = urllib.parse.urljoin(parent_url, ref)
    if "?" in parent_url and "?" not in ref and "://" not in ref:
        url += "?" + parent_url.split("?", 1)[1]
    return url


def _probe_variant(variant_url, referer):
    """Return (real_height, mbps) for a variant from its first segment; zeros when unknown."""
    playlist = _fetch_playlist(variant_url, referer)
    if not playlist or "#EXT-X-MAP" in playlist:
        return 0, 0.0
    duration, segment = 0.0, ""
    for line in playlist.splitlines():
        if line.startswith("#EXTINF:"):
            try:
                duration = float(line[8:].split(",", 1)[0])
            except ValueError:
                duration = 0.0
        elif line.strip() and not line.startswith("#"):
            segment = line.strip()
            break
    if not segment:
        return 0, 0.0
    seg_url = _child_url(variant_url, segment)
    headers = {**_cdn_headers(referer), "Range": f"bytes=0-{_PROBE_BYTES - 1}"}
    request = urllib.request.Request(seg_url, headers=headers)
    with _open(request, _PROBE_TIMEOUT) as response:
        data = response.read(_PROBE_BYTES)
        total = response.headers.get("Content-Range", "").rsplit("/", 1)[-1]
    mbps = int(total) * 8 / duration / 1e6 if total.isdigit() and duration > 0 else 0.0
    return _ts_height(data), mbps


_LANGUAGE_NAMES = {
    "english", "hindi", "tamil", "telugu", "kannada", "malayalam", "bengali", "marathi", "punjabi",
    "gujarati", "urdu", "spanish", "french", "german", "italian", "portuguese", "japanese", "korean",
    "chinese", "russian", "arabic", "turkish", "polish", "dutch", "czech", "thai", "indonesian",
}


def _quality_label(height):
    if not height:
        return "Auto"
    return "4K" if height >= 2000 else f"{height}p"


def _measure_variants(pool, master_url, referer, variants):
    """Attach real_height / mbps to each variant, probing them in parallel."""
    futures = [
        pool.submit(_probe_variant, _child_url(master_url, v["uri"]), referer) for v in variants
    ]
    for variant, future in zip(variants, futures):
        try:
            variant["real_height"], variant["mbps"] = future.result(timeout=max(0.1, _budget(_PROBE_TIMEOUT * 2 + 1)))
        except urllib.error.HTTPError as e:
            # Segments refused outright (e.g. tokens bound to the resolver's IP):
            # the player would get the same answer, so the variant is unusable.
            variant["real_height"], variant["mbps"] = 0, 0.0
            variant["refused"] = e.code in (401, 403, 410)
        except Exception:
            variant["real_height"], variant["mbps"] = 0, 0.0


class Scraper:
    id = "custom.peachify"
    name = "Peachify"
    version = "3.3.0"
    description = "Direct HLS and MP4 streams from the Peachify player (peachify.net) and its Nitno, Vidy and Hexon fallbacks, one per quality."
    author = "PopcornBox custom plugin"
    media_types = ["movie", "series"]
    capabilities = ["stream"]
    lookup = "id"  # streams are looked up strictly by IMDb/TMDB ID, never by title

    def get_streams(
        self,
        imdb_id,
        media_type="movie",
        season=None,
        episode=None,
        title=None,
        year=None,
        tmdb_id=None,
    ):
        imdb = str(imdb_id or "").split(":", 1)[0].strip()
        imdb = imdb if re.fullmatch(r"tt\d+", imdb) else ""
        tmdb = str(tmdb_id or "").strip()
        if not re.fullmatch(r"\d{1,20}", tmdb):
            return []

        is_series = str(media_type or "movie").lower() in ("series", "show", "tv")
        if is_series:
            try:
                season = int(season)
                episode = int(episode)
            except (TypeError, ValueError):
                return []
            if season < 0 or episode < 1:
                return []

        media_label = " ".join(str(title or "").split())
        if media_label:
            if is_series:
                media_label += f" S{season:02d}E{episode:02d}"
            elif re.fullmatch(r"\d{4}", str(year or "").strip()[:4]):
                media_label += f" ({str(year).strip()[:4]})"

        streams = []
        _DEADLINE[0] = time.monotonic() + _LOOKUP_BUDGET
        _DISCOVERED.clear()
        seen_cards = set()
        with concurrent.futures.ThreadPoolExecutor(max_workers=24) as pool:
            candidates = []
            clean_title = " ".join(str(title or "").split())
            year_text = str(year or "").strip()[:4] if re.fullmatch(r"\d{4}", str(year or "").strip()[:4]) else ""
            lookups = [pool.submit(fn, tmdb, is_series, season, episode) for fn in (_primary_sources, _backup_sources, _nitno_sources)]
            lookups.append(pool.submit(_vidy_sources, tmdb, is_series, season, episode, clean_title, year_text, imdb))
            lookups.append(pool.submit(_hexon_sources, tmdb, is_series, season, episode, imdb))
            for future in lookups:
                try:
                    # Leave a third of the budget for checking and measuring playlists.
                    wait = _DEADLINE[0] - _LOOKUP_BUDGET / 3 - time.monotonic()
                    candidates.extend(future.result(timeout=max(0.1, min(_API_TIMEOUT + 2, wait))))
                except Exception:
                    continue
            unique = list({c[1]: c for c in candidates}.values())

            # Some servers (e.g. "callisto") answer with plain MP4 files instead
            # of HLS: check each one serves video of feature size and offer it as is.
            direct = [c for c in unique if _is_direct_file(c[1])]
            unique = [c for c in unique if not _is_direct_file(c[1])]
            direct_sizes = [pool.submit(_probe_direct, url, referer) for _, url, _, referer in direct]
            for (server, url, api_quality, referer), future in zip(direct, direct_sizes):
                try:
                    size = future.result(timeout=max(0.1, _budget(_CHECK_TIMEOUT + 2)))
                except Exception:
                    size = None
                if size is None or (size and size < _MIN_DIRECT_BYTES):
                    continue
                hint = re.search(r"(\d{3,4})p", api_quality or "", re.I)
                height = int(hint.group(1)) if hint else 0
                quality = _quality_label(height)
                if (server, height, "file") in seen_cards:
                    continue
                seen_cards.add((server, height, "file"))
                details = [quality]
                if size:
                    details.append(f"{size / 1024 ** 3:.2f} GB" if size >= 1024 ** 3 else f"{size / 1024 ** 2:.0f} MB")
                details.append("MP4")
                description = " | ".join(details)
                if media_label:
                    description = f"{media_label}\n{description}"
                stream = {
                    "name": f"Peachify · {server} · {quality}",
                    "title": description,
                    "url": url,
                    "quality": quality,
                    "headers": _cdn_headers(referer),
                }
                if size:
                    stream["behaviorHints"] = {"videoSize": size}
                streams.append(stream)

            playlists = [pool.submit(_fetch_playlist, url, referer) for _, url, _, referer in unique]
            masters = []
            for candidate, future in zip(unique, playlists):
                try:
                    text = future.result(timeout=max(0.1, _budget(_CHECK_TIMEOUT + 2)))
                except Exception:
                    text = None
                if not text:
                    continue
                variants, audio = _parse_master(text)
                if not variants and "#EXTINF" in text:
                    # A media playlist (one quality): measure it as its own variant.
                    hint = re.search(r"(\d{3,4})p", candidate[2] or "", re.I)
                    variants = [{"uri": candidate[1], "label_height": int(hint.group(1)) if hint else 0,
                                 "bandwidth": 0, "single": True}]
                masters.append((candidate, variants, audio))

            # Probe every master's variants at once.
            for (server, url, _q, referer), variants, _audio in masters:
                if variants:
                    _measure_variants(pool, url, referer, variants)

            for (server, url, api_quality, referer), variants, audio in masters:
                if variants and all(v.get("refused") for v in variants):
                    continue
                variants = [v for v in variants if not v.get("refused")]
                options = []
                if len(variants) > 1:
                    by_height = {}
                    for v in variants:
                        height = v.get("real_height") or v["label_height"]
                        if height and (height not in by_height or v.get("mbps", 0) > by_height[height].get("mbps", 0)):
                            by_height[height] = v
                    for height in sorted(by_height, reverse=True):
                        v = by_height[height]
                        pin = urllib.parse.urlencode({_VARIANT_PIN: v["uri"].split("?", 1)[0]})
                        options.append((height, v.get("mbps", 0.0), bool(v.get("real_height")), f"{url}#{pin}"))
                if len(options) < 2:
                    best = max(variants, key=lambda v: v.get("real_height") or v["label_height"], default=None)
                    if best is None:
                        options = [(0, 0.0, False, url)]
                    else:
                        # A single-quality playlist's label comes from the source itself, so
                        # only multi-variant labels (seen to be faked) are marked unverified.
                        options = [(best.get("real_height") or best["label_height"], best.get("mbps", 0.0),
                                    bool(best.get("real_height") or best.get("single")), url)]

                # Servers like Vidy Delhi label sources by audio language instead of quality.
                hint = (api_quality or "").strip()
                language = next(
                    (w.capitalize() for w in re.findall(r"[a-z]+", hint.casefold()) if w in _LANGUAGE_NAMES), ""
                )
                for height, mbps, measured, stream_url in options:
                    quality = _quality_label(height) if height else "Auto"
                    details = [quality if measured or not height else f"{quality}?"]
                    if mbps:
                        details.append(f"~{mbps:.1f} Mbps")
                    details.append("HLS")
                    if audio:
                        details.append("🔊 " + ", ".join(audio[:6]) + ("…" if len(audio) > 6 else ""))
                    elif language:
                        details.append(f"🔊 {language}")
                    description = " | ".join(details)
                    # PopcornBox drops direct streams whose labels carry words
                    # that are not the requested title, so lead with the title.
                    if media_label:
                        description = f"{media_label}\n{description}"
                    # The same encode is often offered by several servers/links.
                    card_keys = {(server, height)} | ({(height, round(mbps, 1))} if mbps else set())
                    if card_keys & seen_cards:
                        continue
                    seen_cards |= card_keys
                    streams.append({
                        "name": f"Peachify · {server} · {quality}" + (f" · {language}" if language else ""),
                        "title": description,
                        "url": stream_url,
                        "quality": quality,
                        "stream_type": "hls",
                        "headers": _cdn_headers(referer),
                    })
        _DEADLINE[0] = None
        return streams
