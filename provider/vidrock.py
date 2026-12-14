"""PopcornBox custom plugin for VidRock (vidrock.net).

Flow: GET https://vidrock.net/api/movie/<tmdb>  (or /api/tv/<tmdb>/<s>/<e>)
  -> {"Nova": {"url": <enc>, "language": "English"}, "Lyra": {...}, ...}
Each server's "url" is AES-256-GCM (12-byte IV | ciphertext | 16-byte tag,
base64url) under a fixed key and decrypts to an HLS playlist URL: a master
playlist, or (for most servers) a media playlist of one quality whose
segments are MPEG-TS even where they are named .jpg. Several servers carry
other audio languages (Hindi, Tamil, ...), named by the API.

Safety: lookups are by TMDB ID only (mapped from the IMDb ID via TMDB /find
when needed). It never searches by title.

Standalone: Python standard library only (AES is implemented below; only the
CTR keystream is needed).
"""

import base64
import json
import logging
import os
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

logger = logging.getLogger("PopcornBox.Plugin.VidRock")

_BASE_URL = "https://vidrock.net"
_FALLBACK_TMDB_KEY = "1865f43a0549ca50d341dd9ab8b29f49"
_STREAM_KEY = bytes.fromhex("7f3e9c2a8b5d1f4e6a9c3b7d2e5f8a1c4b6d9e2f5a8c1b4d7e9f2a5c8b1d4e7f")
_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36"),
    "Referer": "https://vidrock.net/",
    "Origin": "https://vidrock.net",
}
_QUALITY_RANK = {"4K": 6, "1440p": 5, "1080p": 4, "720p": 3, "480p": 2, "360p": 1, "Auto": 0}

try:
    _SSL_CONTEXT = ssl.create_default_context()
except Exception:
    _SSL_CONTEXT = None


# --- AES-256 block encryption (enough for the GCM/CTR keystream) ---

def _make_sbox():
    sbox = [0] * 256
    p = q = 1
    while True:
        p = (p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)) & 0xFF
        q ^= (q << 1) & 0xFF
        q ^= (q << 2) & 0xFF
        q ^= (q << 4) & 0xFF
        if q & 0x80:
            q ^= 0x09
        rot = lambda x, s: ((x << s) | (x >> (8 - s))) & 0xFF  # noqa: E731
        sbox[p] = (q ^ rot(q, 1) ^ rot(q, 2) ^ rot(q, 3) ^ rot(q, 4) ^ 0x63) & 0xFF
        if p == 1:
            break
    sbox[0] = 0x63
    return sbox


_SBOX = _make_sbox()


def _xtime(b):
    return ((b << 1) ^ (0x1B if b & 0x80 else 0)) & 0xFF


def _expand_key(key):
    nk = len(key) // 4
    nr = nk + 6
    w = list(key) + [0] * (16 * (nr + 1) - len(key))
    rcon = 1
    for i in range(nk, 4 * (nr + 1)):
        t = w[4 * i - 4:4 * i]
        if i % nk == 0:
            t = [_SBOX[t[1]] ^ rcon, _SBOX[t[2]], _SBOX[t[3]], _SBOX[t[0]]]
            rcon = _xtime(rcon)
        elif nk > 6 and i % nk == 4:
            t = [_SBOX[b] for b in t]
        for j in range(4):
            w[4 * i + j] = w[4 * (i - nk) + j] ^ t[j]
    return w, nr


def _encrypt_block(block, schedule):
    w, nr = schedule
    s = [block[i] ^ w[i] for i in range(16)]
    for rnd in range(1, nr + 1):
        s = [_SBOX[b] for b in s]
        s = [s[r + 4 * ((c + r) % 4)] for c in range(4) for r in range(4)]
        if rnd != nr:
            for c in range(4):
                a0, a1, a2, a3 = s[4 * c:4 * c + 4]
                al = a0 ^ a1 ^ a2 ^ a3
                s[4 * c] ^= al ^ _xtime(a0 ^ a1)
                s[4 * c + 1] ^= al ^ _xtime(a1 ^ a2)
                s[4 * c + 2] ^= al ^ _xtime(a2 ^ a3)
                s[4 * c + 3] ^= al ^ _xtime(a3 ^ a0)
        s = [s[i] ^ w[16 * rnd + i] for i in range(16)]
    return bytes(s)


_SCHEDULE = None


def _decrypt_stream_url(encoded):
    """AES-GCM decryption without the tag check: CTR keystream from counter 2."""
    global _SCHEDULE
    raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    if len(raw) <= 12 + 16:
        raise ValueError("ciphertext too short")
    if _SCHEDULE is None:
        _SCHEDULE = _expand_key(_STREAM_KEY)
    iv, ct = raw[:12], raw[12:-16]
    out = bytearray()
    for n, off in enumerate(range(0, len(ct), 16), start=2):
        ks = _encrypt_block(iv + n.to_bytes(4, "big"), _SCHEDULE)
        out.extend(c ^ k for c, k in zip(ct[off:off + 16], ks))
    return out.decode("utf-8", errors="replace")


# --- helpers ---

def _get_tmdb_key():
    return os.environ.get("TMDB_API_KEY") or _FALLBACK_TMDB_KEY


def _is_series(media_type):
    return str(media_type or "movie").strip().lower() in ("tv", "series", "show", "shows", "anime")


def _fetch(url, headers=None, timeout=10.0):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": _HEADERS["User-Agent"]})
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _fetch_json(url, headers=None, timeout=10.0):
    try:
        return json.loads(_fetch(url, headers, timeout))
    except Exception as e:
        logger.debug(f"VidRock: {url.split('?')[0]} failed: {e}")
        return None


def _fetch_playlist(url, attempts=3):
    """Playlist body, retrying quick HTTP refusals. Nova (the only server with a
    1080p master) answers 403 at random, roughly one request in six; a single
    try dropped it, leaving only the 720p/480p servers."""
    for attempt in range(attempts):
        try:
            return _fetch(url, headers=_HEADERS, timeout=8.0)
        except urllib.error.HTTPError as e:
            if attempt + 1 >= attempts or e.code not in (403, 429, 500, 502, 503, 504):
                raise
            time.sleep(0.6 * (attempt + 1))


def _quality_from_height(height):
    h = int(height or 0)
    if h >= 2000:
        return "4K"
    for limit, label in ((1400, "1440p"), (1000, "1080p"), (700, "720p"), (470, "480p"), (350, "360p")):
        if h >= limit:
            return label
    return f"{h}p" if h > 0 else "Auto"


def _inspect_playlist(body, url):
    """Quality of a playlist body, or None if it is not a playable playlist."""
    text = str(body or "")
    if not text.lstrip().startswith("#EXTM3U"):
        return None
    if "#EXT-X-STREAM-INF" in text:
        heights = [int(h) for h in re.findall(r"RESOLUTION=\d+x(\d+)", text)]
        return _quality_from_height(max(heights) if heights else 0)
    if "#EXTINF" not in text:
        return None
    m = re.search(r"/(2160|1440|1080|720|480|360)p?/", url)
    return _quality_from_height(m.group(1)) if m else "Auto"


def _resolve_tmdb(imdb_id, tmdb_id, series):
    tmdb = str(tmdb_id or "").strip()
    if tmdb.startswith("tmdb:"):
        tmdb = tmdb.split(":", 1)[1].split(":", 1)[0]
    if tmdb.isdigit():
        return tmdb
    imdb = str(imdb_id or "").strip()
    if re.fullmatch(r"tt\d+", imdb):
        found = _fetch_json(f"https://api.themoviedb.org/3/find/{imdb}?api_key={_get_tmdb_key()}"
                            "&external_source=imdb_id", timeout=6.0) or {}
        results = found.get("tv_results" if series else "movie_results") or []
        if results and results[0].get("id"):
            return str(results[0]["id"])
    return ""


class Scraper:
    id = "custom.vidrock"
    name = "VidRock"
    version = "1.0.1"
    description = "Direct HLS streams from VidRock (vidrock.net) servers, incl. Hindi/Tamil dubs, looked up by TMDB ID."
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
        tmdb = _resolve_tmdb(imdb_id, tmdb_id, series)
        if not tmdb:
            return []
        path = f"/api/tv/{tmdb}/{season}/{episode}" if series else f"/api/movie/{tmdb}"
        data = _fetch_json(_BASE_URL + path, headers=_HEADERS, timeout=10.0)
        if not isinstance(data, dict) or data.get("error"):
            return []
        servers = [(k, v) for k, v in data.items() if isinstance(v, dict) and v.get("url")]
        if not servers:
            return []

        if series:
            label = f"{title} S{season:02d}E{episode:02d}" if title else f"S{season:02d}E{episode:02d}"
        else:
            label = f"{title} ({year})" if title and year else (title or "")

        def build(item):
            server, entry = item
            try:
                url = _decrypt_stream_url(entry["url"])
                if not re.match(r"^https?://", url):
                    return None
                quality = _inspect_playlist(_fetch_playlist(url), url)
            except Exception as e:
                logger.debug(f"VidRock: server {server} failed: {e}")
                return None
            if not quality:
                return None
            language = str(entry.get("language") or "").strip()
            details = " | ".join(p for p in (quality, language, "HLS") if p)
            suffix = f" {language}" if language and language.lower() != "english" else ""
            return {
                "name": f"VidRock {quality} [{server}]{suffix}",
                "title": f"{label}\n{details}" if label else details,
                "url": url,
                "quality": quality,
                "is_hls": True,
                "headers": dict(_HEADERS),
                "_language": language,
            }

        with ThreadPoolExecutor(max_workers=min(8, len(servers))) as pool:
            built = list(pool.map(build, servers))

        seen = set()
        out = []
        for s in built:
            if not s or s["url"] in seen:
                continue
            seen.add(s["url"])
            out.append(s)
        out.sort(key=lambda s: (s["_language"].lower() != "english", -_QUALITY_RANK.get(s["quality"], 0)))
        for s in out:
            s.pop("_language", None)
        return out
