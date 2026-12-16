"""PopcornBox custom plugin for VidNest (vidnest.fun).

VidNest's player asks its own API, https://promox.vidnest.fun, one backend
at a time, keyed by TMDB ID:
  movie: /<backend>/movie/<tmdb>[?embed=<host>]
  tv:    /<backend>/tv/<tmdb>/<season>/<episode>[?embed=<host>]
(hollymoviehd is the same with the path written out). Each request carries a
random `_n` nonce. The answer is {"v": 2, "n": <nonce>, "d": <base64url>}:
"d" is AES-256-GCM (12-byte IV | ciphertext | 16-byte tag) under the key
SHA-256("<n>|<fixed site key>"), and decrypts to one of
  {"url": ..., "headers": {...}, "subtitles": [...]}           single stream
  {"streams": [{"url", "quality", "language", "type", "headers"}]}
  {"sources": [{"url", "quality", "language"}]}                 (primesrc)
"gama" is VidNest's proxy of Vidzee (vidzee.wtf), whose own player is
obfuscated, so this plugin is how PopcornBox gets Vidzee's streams too.
VidNest's "hexa" backend is Vidlink, which has its own plugin, so it is
not asked here.

Every stream is checked before it is listed: playlists must answer with
#EXTM3U (their best RESOLUTION gives the quality), direct files must answer
a 1-byte request.

Safety: lookups are by TMDB ID only (mapped from the IMDb ID via TMDB /find
when needed). It never searches by title.

Standalone: Python standard library only (AES is implemented below; only the
CTR keystream is needed).
"""

import base64
import hashlib
import json
import logging
import os
import re
import ssl
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

logger = logging.getLogger("PopcornBox.Plugin.VidNest")

_API = "https://promox.vidnest.fun"
_SITE_KEY = "K3p8vQ2mX9rL5wZ0fN7bG1sH4tJ6dC9_y8S3wM1nQ5pL2"
_FALLBACK_TMDB_KEY = "1865f43a0549ca50d341dd9ab8b29f49"
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36")
_API_HEADERS = {"User-Agent": _UA, "Referer": "https://vidnest.fun/", "Origin": "https://vidnest.fun"}
# The "alfa" (voe) backend can answer with paths that VidNest's player puts
# behind one of these proxies.
_RELATIVE_PREFIX = "https://vidrift-cf.earn-2.workers.dev"
_QUALITY_RANK = {"4K": 6, "1440p": 5, "1080p": 4, "720p": 3, "480p": 2, "360p": 1, "Auto": 0}
_PRIMARY_LANGUAGES = ("", "english", "original", "original audio", "multi")

# (server name shown in the stream list, API path, ?embed= host)
_BACKENDS = (
    ("Catflix", "yflix", ""),
    ("Filxer", "rogflix", ""),
    ("Gama (Vidzee)", "vidzee", ""),
    ("Lamda", "ophim", ""),
    ("Beta", "flixhq", ""),
    ("Alfa", "primesrc", "voe"),
    ("Prime", "primesrc", "luluvdoo"),
    ("Ophim", "primesrc", "vidara"),
    ("Zeta", "nextgencloudfabric", ""),
    ("Sigma", "hollymoviehd", ""),
    ("Delta", "allmovies", ""),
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


def _b64url_decode(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _decrypt_payload(data):
    """Plain JSON from a {"v": 2, "n", "d"} answer (AES-GCM without the tag check)."""
    if not (isinstance(data, dict) and data.get("v") == 2 and isinstance(data.get("d"), str)):
        return data
    key = hashlib.sha256(f"{data.get('n', '')}|{_SITE_KEY}".encode()).digest()
    raw = _b64url_decode(data["d"])
    if len(raw) <= 12 + 16:
        raise ValueError("ciphertext too short")
    schedule = _expand_key(key)
    iv, ct = raw[:12], raw[12:-16]
    out = bytearray()
    for n, off in enumerate(range(0, len(ct), 16), start=2):
        ks = _encrypt_block(iv + n.to_bytes(4, "big"), schedule)
        out.extend(c ^ k for c, k in zip(ct[off:off + 16], ks))
    return json.loads(out.decode("utf-8"))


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
        logger.debug(f"VidNest: {url.split('?')[0]} failed: {e}")
        return None


def _nonce_url(url):
    nonce = base64.urlsafe_b64encode(os.urandom(16)).decode().rstrip("=")
    return f"{url}{'&' if '?' in url else '?'}_n={nonce}"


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


def _quality_label(value):
    text = str(value or "").lower()
    if "2160" in text or "4k" in text:
        return "4K"
    for key, label in (("1440", "1440p"), ("1080", "1080p"), ("720", "720p"), ("480", "480p"), ("360", "360p")):
        if key in text:
            return label
    return "Auto"


def _quality_from_height(height):
    h = int(height or 0)
    if h >= 2000:
        return "4K"
    for limit, label in ((1400, "1440p"), (1000, "1080p"), (700, "720p"), (470, "480p"), (350, "360p")):
        if h >= limit:
            return label
    return "Auto"


def _clean_headers(headers):
    """Request headers for the player: drop hop-by-hop and Accept noise."""
    out = {}
    for k, v in (headers or {}).items() if isinstance(headers, dict) else ():
        k = str(k).strip()
        if k and k.lower() not in ("connection", "accept", "accept-encoding", "host", "content-length"):
            out[k] = str(v).strip()
    out.setdefault("User-Agent", _UA)
    return out


def _raw_streams(data):
    """(url, quality, language, type, headers) of every stream in a decrypted answer."""
    if not isinstance(data, dict):
        return []
    items = []
    if isinstance(data.get("streams"), list):
        items = data["streams"]
    elif isinstance(data.get("sources"), list):
        items = data["sources"]
    elif isinstance(data.get("url"), str):
        items = [data]
    shared_headers = data.get("headers") if isinstance(data.get("headers"), dict) else {}
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip().replace(" ", "")
        if url.startswith("/"):
            url = _RELATIVE_PREFIX + url
        if not re.match(r"^https?://", url):
            continue
        headers = item.get("headers") if isinstance(item.get("headers"), dict) else shared_headers
        out.append((url, str(item.get("quality") or ""), str(item.get("language") or "").strip(),
                    str(item.get("type") or "").lower(), _clean_headers(headers)))
    return out


def _subtitles(data):
    subs = []
    for sub in (data.get("subtitles") if isinstance(data, dict) else None) or []:
        if isinstance(sub, dict) and sub.get("url"):
            lang = sub.get("lang") or sub.get("language") or sub.get("label") or "Unknown"
            subs.append({"url": sub["url"], "lang": lang, "label": lang})
    return subs


def _check_stream(url, kind, headers):
    """(is_hls, quality) of a playable stream, or None."""
    looks_hls = kind == "hls" or ".m3u8" in url.lower() or "/hls/" in url.lower()
    if kind == "mp4" and not looks_hls:
        h = dict(headers)
        h["Range"] = "bytes=0-0"
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=8.0, context=_SSL_CONTEXT) as resp:
                return (False, None) if resp.status in (200, 206) else None
        except Exception:
            return None
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=10.0, context=_SSL_CONTEXT) as resp:
            head = resp.read(65536).decode("utf-8", errors="replace")
    except Exception:
        return None
    if not head.lstrip().startswith("#EXTM3U"):
        return None
    heights = [int(h) for h in re.findall(r"RESOLUTION=\d+x(\d+)", head)]
    return True, (_quality_from_height(max(heights)) if heights else None)


class Scraper:
    id = "custom.vidnest"
    name = "VidNest"
    version = "1.0.0"
    description = ("HLS/MP4 streams from VidNest (vidnest.fun) servers, incl. Vidzee and Hindi audio, "
                   "looked up by TMDB ID.")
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

        def ask(backend):
            server, path, embed = backend
            url = (f"{_API}/{path}/tv/{tmdb}/{season}/{episode}" if series
                   else f"{_API}/{path}/movie/{tmdb}")
            if embed:
                url += f"?embed={embed}"
            data = _fetch_json(_nonce_url(url), headers=_API_HEADERS, timeout=15.0)
            try:
                data = _decrypt_payload(data)
            except Exception as e:
                logger.debug(f"VidNest: {server} answer could not be decrypted: {e}")
                return []
            subs = _subtitles(data)
            return [(server, s, subs) for s in _raw_streams(data)]

        with ThreadPoolExecutor(max_workers=len(_BACKENDS)) as pool:
            found = [item for batch in pool.map(ask, _BACKENDS) for item in batch]
        seen, candidates = set(), []
        for item in found:
            if item[1][0] not in seen:
                seen.add(item[1][0])
                candidates.append(item)
        if not candidates:
            return []

        def build(item):
            server, (url, quality, language, kind, headers), subs = item
            checked = _check_stream(url, kind, headers)
            if not checked:
                return None
            is_hls, measured = checked
            quality = measured or _quality_label(quality)
            primary = language.lower() in _PRIMARY_LANGUAGES
            details = " | ".join(p for p in (quality, language, "HLS" if is_hls else "MP4") if p)
            suffix = "" if primary else f" {language}"
            stream = {
                "name": f"VidNest {quality} [{server}]{suffix}",
                "title": f"{label}\n{details}" if label else details,
                "url": url,
                "quality": quality,
                "is_hls": is_hls,
                "headers": headers,
                "_primary": primary,
            }
            if subs:
                stream["subtitles"] = subs
            return stream

        with ThreadPoolExecutor(max_workers=min(8, len(candidates))) as pool:
            out = [s for s in pool.map(build, candidates) if s]
        out.sort(key=lambda s: (not s["_primary"], -_QUALITY_RANK.get(s["quality"], 0)))
        for s in out:
            s.pop("_primary", None)
        return out
