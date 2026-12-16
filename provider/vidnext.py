"""PopcornBox custom plugin for VidNext (vidnest.pro), the player behind videasy.xyz.

videasy.xyz (not the original VidEasy) only wraps an iframe of
https://vidnest.pro/<movie|tv>/..., whose player asks:
  GET https://vidnest.pro/api/stream/v1/movie/<tmdb>[?source=<server>]
  GET https://vidnest.pro/api/stream/v1/tv/<tmdb>/<season>/<episode>[?source=<server>]
with the public header "x-player-key". The answer is
  {"result": true, "tmdb_id", "imdb_id", "season", "episode",
   "sources": [{"link": <base64url>, "tracks": [{"file", "label"}]}]}
"link" is AES-256-GCM (12-byte IV | ciphertext | 16-byte tag) under a fixed
key and decrypts to an HLS playlist URL. The default server ("Nova") is asked
without ?source=.

The site looks each title up on demand, so a server takes 20-30 s to answer
(PopcornBox gives custom plugins 45 s). All servers are asked at once.

Safety: lookups are by TMDB ID only (mapped from the IMDb ID via TMDB /find
when needed), and the answer's own tmdb_id (and season/episode for TV) must
match the request or it is dropped. It never searches by title.

Standalone: Python standard library only (AES is implemented below; only the
CTR keystream is needed).
"""

import base64
import json
import logging
import os
import re
import ssl
import urllib.request
from concurrent.futures import ThreadPoolExecutor

logger = logging.getLogger("PopcornBox.Plugin.VidNext")

_BASE_URL = "https://vidnest.pro"
_PLAYER_KEY = "3a67e8866ae1d2bb9e81fe7f73315a56eb3bdf5e3e755c7554c8be6910aa6b13"
_LINK_KEY = bytes.fromhex("79f8dd4e6917a0b9de2574f99db9d06ccbc18d2b7dc1bf1f3ca91c056987b4cf")
_FALLBACK_TMDB_KEY = "1865f43a0549ca50d341dd9ab8b29f49"
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36")
_PLAY_HEADERS = {"User-Agent": _UA, "Referer": "https://vidnest.pro/", "Origin": "https://vidnest.pro"}
_API_TIMEOUT = 33.0
_QUALITY_RANK = {"4K": 6, "1440p": 5, "1080p": 4, "720p": 3, "480p": 2, "360p": 1, "Auto": 0}

# (server key, name shown in the player, audio language)
_SERVERS = (
    ("vidly", "Nova", ""),
    ("m2vt", "Titan", ""),
    ("r6kd", "Helix", ""),
    ("f3xr", "Prime", ""),
    ("j5wq", "Orion", ""),
    ("n8qa", "Atlas", ""),
    ("w3ly", "Lyra", ""),
    ("k9fe", "Vega", ""),
    ("q7mv", "Zenith", "English"),
)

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


def _decrypt_link(encoded):
    """AES-GCM decryption without the tag check: CTR keystream from counter 2."""
    global _SCHEDULE
    raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    if len(raw) <= 12 + 16:
        raise ValueError("ciphertext too short")
    if _SCHEDULE is None:
        _SCHEDULE = _expand_key(_LINK_KEY)
    iv, ct = raw[:12], raw[12:-16]
    out = bytearray()
    for n, off in enumerate(range(0, len(ct), 16), start=2):
        ks = _encrypt_block(iv + n.to_bytes(4, "big"), _SCHEDULE)
        out.extend(c ^ k for c, k in zip(ct[off:off + 16], ks))
    return out.decode("utf-8", errors="replace").strip()


# --- helpers ---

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
        logger.debug(f"VidNext: {url.split('?')[0]} failed: {e}")
        return None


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


def _quality_from_height(height):
    h = int(height or 0)
    if h >= 2000:
        return "4K"
    for limit, label in ((1400, "1440p"), (1000, "1080p"), (700, "720p"), (470, "480p"), (350, "360p")):
        if h >= limit:
            return label
    return "Auto"


def _playlist_quality(url):
    """Quality of a playable HLS playlist, or None if it does not answer with one."""
    try:
        req = urllib.request.Request(url, headers=_PLAY_HEADERS)
        with urllib.request.urlopen(req, timeout=8.0, context=_SSL_CONTEXT) as resp:
            text = resp.read(65536).decode("utf-8", errors="replace")
    except Exception:
        return None
    if not text.lstrip().startswith("#EXTM3U"):
        return None
    heights = [int(h) for h in re.findall(r"RESOLUTION=\d+x(\d+)", text)]
    if heights:
        return _quality_from_height(max(heights))
    m = re.search(r"/(2160|1440|1080|720|480|360)p?/", url)
    return _quality_from_height(m.group(1)) if m else "Auto"


def _matches(data, tmdb, series, season, episode):
    if not isinstance(data, dict) or data.get("result") is not True:
        return False
    if str(data.get("tmdb_id") or "") != tmdb:
        return False
    if series:
        try:
            return int(data.get("season")) == season and int(data.get("episode")) == episode
        except (TypeError, ValueError):
            return False
    return True


class Scraper:
    id = "custom.vidnext"
    name = "VidNext"
    version = "1.0.0"
    description = "HLS streams from VidNext (vidnest.pro, the player of videasy.xyz), looked up by TMDB ID."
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
        if series:
            label = f"{title} S{season:02d}E{episode:02d}" if title else f"S{season:02d}E{episode:02d}"
        else:
            label = f"{title} ({year})" if title and year else (title or "")
        path = f"/api/stream/v1/tv/{tmdb}/{season}/{episode}" if series else f"/api/stream/v1/movie/{tmdb}"
        api_headers = {"User-Agent": _UA, "x-player-key": _PLAYER_KEY,
                       "Referer": f"{_BASE_URL}/{'tv' if series else 'movie'}/{tmdb}"}

        def build(server):
            key, server_name, language = server
            url = _BASE_URL + path + ("" if key == "vidly" else f"?source={key}")
            data = _fetch_json(url, headers=api_headers, timeout=_API_TIMEOUT)
            if not _matches(data, tmdb, series, season, episode):
                return None
            source = (data.get("sources") or [None])[0]
            if not isinstance(source, dict):
                return None
            try:
                stream_url = _decrypt_link(source["link"]) if source.get("link") else str(source.get("url") or "")
            except Exception as e:
                logger.debug(f"VidNext: {server_name} link could not be decrypted: {e}")
                return None
            if not re.match(r"^https?://\S+$", stream_url):
                return None
            quality = _playlist_quality(stream_url)
            if not quality:
                return None
            subtitles = []
            for track in source.get("tracks") or []:
                if isinstance(track, dict) and track.get("file"):
                    lang = track.get("label") or "Unknown"
                    subtitles.append({"url": track["file"], "lang": lang, "label": lang})
            details = " | ".join(p for p in (quality, language, "HLS") if p)
            stream = {
                "name": f"VidNext {quality} [{server_name}]",
                "title": f"{label}\n{details}" if label else details,
                "url": stream_url,
                "quality": quality,
                "is_hls": True,
                "headers": dict(_PLAY_HEADERS),
            }
            if subtitles:
                stream["subtitles"] = subtitles
            return stream

        with ThreadPoolExecutor(max_workers=len(_SERVERS)) as pool:
            built = list(pool.map(build, _SERVERS))
        seen, out = set(), []
        for s in built:
            if s and s["url"] not in seen:
                seen.add(s["url"])
                out.append(s)
        out.sort(key=lambda s: -_QUALITY_RANK.get(s["quality"], 0))
        return out
