"""PopcornBox custom scraper for the Cinejoy provider implemented in luffy.

This provider's upstream protocol uses a WASM request encoder and AES-GCM
responses. Install the optional Python packages with:
    python3 -m pip install wasmtime cryptography
Then import this file through PopcornBox's Custom Plugins screen, or copy it to
~/.local/share/popcorn-box/custom_plugins/.
"""


import base64
import html
import html as html_lib
import concurrent.futures
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import ipaddress
import json
import logging
import os
import re
import time
import urllib.parse
import urllib.request

try:
    import wasmtime
except ImportError:
    wasmtime = None

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:
    AESGCM = None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        return None


class Scraper:
    id = "custom.luffy_cinejoy"
    name = "CineJoy"
    version = "1.0.0"
    description = "Movie and series streams from luffy's Cinejoy provider (requires wasmtime and cryptography)."
    author = "PopcornBox Community"
    media_types = ["movie", "series"]
    capabilities = ["stream", "catalog"]
    lookup = "id"  # streams are looked up strictly by IMDb/TMDB ID, never by title

    # Catalog: Cinemeta's public lists (every item has an IMDb ID, so streams stay ID-based).
    MOVIE_GENRES = [
        "Action", "Adventure", "Animation", "Biography", "Comedy", "Crime", "Documentary", "Drama", "Family",
        "Fantasy", "History", "Horror", "Mystery", "Romance", "Sci-Fi", "Sport", "Thriller", "War", "Western",
    ]

    SERIES_GENRES = [
        "Action", "Adventure", "Animation", "Biography", "Comedy", "Crime", "Documentary", "Drama", "Family",
        "Fantasy", "History", "Horror", "Mystery", "Romance", "Sci-Fi", "Sport", "Thriller", "War", "Western",
        "Reality-TV", "Talk-Show", "Game-Show",
    ]

    MOVIE_YEARS = [str(y) for y in range(2026, 1919, -1)]

    SERIES_YEARS = [str(y) for y in range(2026, 1959, -1)]

    catalog_sections = [
        {"id": "popular_movies", "name": "Popular Movies", "type": "movie", "genres": MOVIE_GENRES},
        {"id": "featured_movies", "name": "Featured Movies", "type": "movie", "genres": MOVIE_GENRES},
        {"id": "new_movies", "name": "New Movies", "type": "movie", "years": MOVIE_YEARS},
        {"id": "popular_series", "name": "Popular Series", "type": "series", "genres": SERIES_GENRES},
        {"id": "featured_series", "name": "Featured Series", "type": "series", "genres": SERIES_GENRES},
        {"id": "new_series", "name": "New Series", "type": "series", "years": SERIES_YEARS},
    ]

    _CINEMETA_CATALOG = {"popular": "top", "featured": "imdbRating", "new": "year"}

    def get_catalog_items(self, catalog_id="popular_movies", media_type="movie", genre=None, page=1, query=None, limit=50, year=None, extra_filters=None, **kwargs):
        def _clean(value):
            value = str(value or "").strip()
            return "" if value.lower() in ("all", "all genres", "genre", "genres", "all years", "year", "years") else value

        cid = str(catalog_id or "popular_movies").lower()
        is_series = cid.endswith("_series") or str(media_type).lower() in ("series", "show", "tv")
        mtype = "series" if is_series else "movie"
        kind = cid.split("_")[0]
        cat = self._CINEMETA_CATALOG.get(kind, "top")
        g = _clean(genre)
        y = _clean(year) or (_clean(extra_filters.get("year")) if isinstance(extra_filters, dict) else "")
        skip = (max(1, int(page or 1)) - 1) * 100  # Cinemeta pages hold 100 items

        extras = []
        if query and str(query).strip():
            cat = "top"
            extras.append(f"search={urllib.parse.quote(str(query).strip())}")
        elif cat == "year":
            # Cinemeta's "New" catalog takes the year as its genre value.
            extras.append(f"genre={urllib.parse.quote(y or '2026')}")
        elif g:
            extras.append(f"genre={urllib.parse.quote(g)}")
        if skip:
            extras.append(f"skip={skip}")
        url = f"https://v3-cinemeta.strem.io/catalog/{mtype}/{cat}" + (f"/{'&'.join(extras)}" if extras else "") + ".json"

        try:
            data = self._cinemeta_json(url)
        except Exception as e:
            logger.debug(f"Cinejoy catalog (Cinemeta) request failed ({url}): {e}")
            return []
        items = []
        for m in data.get("metas", []):
            m_id = m.get("imdb_id") or m.get("id")
            name = m.get("name")
            if not m_id or not name:
                continue
            genres = list(m.get("genres") or [])
            if g and g not in genres:
                genres.append(g)
            items.append({
                "id": str(m_id),
                "title": str(name),
                "year": str(m.get("year") or m.get("releaseInfo") or "")[:4],
                "medium_cover_image": m.get("poster") or "",
                "background": m.get("background") or "",
                "type": mtype,
                "genres": genres,
                "rating": str(m.get("imdbRating") or ""),
            })
        return items

    @staticmethod
    def _cinemeta_json(url):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/128.0 Safari/537.36"})
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

    _SITE_URL = "https://cinejoy.pk"
    _API_URL = "https://api.wing.st"
    _WASM_SHA256 = "40c923580779e2a850fc5ab3f0046be565ed717883cf4547ed3a87de2450bdcf"
    _VERIFIED_SERVERS = {"light", "nebula", "sirius", "solara", "lisbon"}
    _HEADERS = {
        "User-Agent": "Mozilla/5.0",
        "Origin": "https://cinejoy.pk",
        "Referer": "https://cinejoy.pk/",
    }
    _TOTAL_TIMEOUT = 13.0

    def __init__(self):
        self._wasm_bytes = None

    @classmethod
    def _timeout(cls, deadline, cap=3.0):
        remaining = deadline - time.monotonic()
        return min(cap, remaining) if remaining > 0 else 0

    @staticmethod
    def _safe_https_url(raw_url):
        try:
            parsed = urllib.parse.urlsplit(str(raw_url))
            host = (parsed.hostname or "").lower()
            if parsed.scheme != "https" or not host or parsed.username or parsed.password:
                return False
            if host == "localhost" or host.endswith((".local", ".internal")):
                return False
            try:
                ipaddress.ip_address(host)
                return False
            except ValueError:
                return "." in host
        except (TypeError, ValueError):
            return False

    @classmethod
    def _fetch(cls, url, deadline, method="GET", body=None, content_type=None,
               limit=4 << 20, timeout_cap=3.0):
        if not cls._safe_https_url(url):
            return None, None, None, None
        timeout = cls._timeout(deadline, timeout_cap)
        if not timeout:
            return None, None, None, None
        headers = dict(cls._HEADERS)
        if content_type:
            headers["Content-Type"] = content_type
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            opener = urllib.request.build_opener(_NoRedirect())
            with opener.open(request, timeout=timeout) as response:
                if not 200 <= response.status < 300:
                    return None, None, None, None
                data = response.read(limit)
                return data, response.geturl(), response.headers.get("Content-Type", ""), response.status
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            return None, None, None, None

    @classmethod
    def _json(cls, url, deadline, method="GET", body=None, content_type=None, cap=3.0):
        raw, _, _, _ = cls._fetch(
            url, deadline, method=method, body=body, content_type=content_type,
            limit=2 << 20, timeout_cap=cap,
        )
        if not raw:
            return {}
        try:
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}

    def _get_wasm(self, deadline):
        if self._wasm_bytes is not None:
            return self._wasm_bytes
        body, _, _, _ = self._fetch(self._API_URL + "/crush.wasm", deadline, limit=4 << 20)
        if not body or hashlib.sha256(body).hexdigest() != self._WASM_SHA256:
            return None
        self._wasm_bytes = body
        return body

    @staticmethod
    def _seal_request(wasm_bytes, path, payload):
        if wasmtime is None:
            return None
        try:
            body = json.dumps({"path": path, "payload": payload}, separators=(",", ":")).encode("utf-8")
            engine = wasmtime.Engine()
            module = wasmtime.Module(engine, wasm_bytes)
            if module.imports:
                return None
            store = wasmtime.Store(engine)
            instance = wasmtime.Instance(store, module, [])
            exports = instance.exports(store)
            memory = exports["memory"]
            alloc = exports["alloc"]
            seal = exports["seal_request"]

            seed = os.urandom(44)
            capacity = len(body) + 512
            body_ptr = int(alloc(store, len(body)))
            seed_ptr = int(alloc(store, len(seed)))
            output_ptr = int(alloc(store, capacity))
            if not body_ptr or not seed_ptr or not output_ptr:
                return None
            memory.write(store, body, start=body_ptr)
            memory.write(store, seed, start=seed_ptr)
            length = int(seal(store, body_ptr, len(body), seed_ptr, len(seed), output_ptr, capacity))
            if length <= 98 or length > capacity:
                return None
            return bytes(memory.read(store, start=output_ptr, stop=output_ptr + length))
        except Exception:
            return None

    @staticmethod
    def _aad(key_id, ephemeral_public):
        return b"lumen-gate-v2" + bytes((0, 2, key_id)) + ephemeral_public

    @classmethod
    def _decrypt(cls, sealed, wire):
        if AESGCM is None or len(sealed) <= 98 or len(wire) < 28:
            return None
        response_key = sealed[:32]
        key_id = sealed[32]
        ephemeral_public = sealed[33:98]
        try:
            plaintext = AESGCM(response_key).decrypt(
                wire[:12], wire[12:], cls._aad(key_id, ephemeral_public)
            )
            envelope = json.loads(plaintext.decode("utf-8"))
            return envelope if isinstance(envelope, dict) else None
        except Exception:
            return None

    @classmethod
    def _extract_candidates(cls, data):
        if not isinstance(data, dict) or not isinstance(data.get("stream"), list):
            return []
        candidates = []
        for stream in data["stream"]:
            if not isinstance(stream, dict):
                continue
            playlist = str(stream.get("playlist") or "")
            if playlist.startswith("https://"):
                candidates.append((playlist, "Auto"))
                continue
            qualities = stream.get("qualities")
            if stream.get("type") == "file" and isinstance(qualities, dict):
                def quality_key(item):
                    key = str(item[0])
                    return int(key) if key.isdigit() else -1
                for quality, item in sorted(qualities.items(), key=quality_key, reverse=True):
                    if isinstance(item, dict) and item.get("url"):
                        candidates.append((str(item["url"]), str(quality) + "p"))
        return candidates

    @classmethod
    def _fetch_playlist(cls, url, deadline):
        body, final_url, _, _ = cls._fetch(url, deadline, limit=4 << 20, timeout_cap=2.0)
        if body is None:
            return "", ""
        text = body.decode("utf-8", errors="replace")
        if not text.lstrip().startswith("#EXTM3U"):
            return "", ""
        return final_url or url, text

    @staticmethod
    def _first_uri(playlist):
        for line in playlist.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return line
        return ""

    @classmethod
    def _is_playable(cls, raw_url, deadline):
        current = raw_url
        for _ in range(3):
            current, playlist = cls._fetch_playlist(current, deadline)
            if not current:
                return False
            media = cls._first_uri(playlist)
            if not media:
                return False
            if "#EXT-X-STREAM-INF:" in playlist:
                current = urllib.parse.urljoin(current, media)
                continue
            segment_url = urllib.parse.urljoin(current, media)
            segment, _, content_type, _ = cls._fetch(
                segment_url, deadline, limit=256 << 10, timeout_cap=2.0
            )
            if segment is None or len(segment) < 188:
                return False
            sample = segment[:100].decode("utf-8", errors="ignore").lower().lstrip()
            if sample.startswith(("<!doctype", "<html", "{")):
                return False
            if content_type and "text/html" in content_type.lower():
                return False
            # Check for actual image format signatures (JPEG: FF D8 FF, PNG: 89 50 4E 47, GIF: GIF8)
            # rather than trusting content_type header, since CDNs often mask media segments with image/ headers.
            if segment.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF87a", b"GIF89a")):
                return False
            return True
        return False

    @classmethod
    def _try_server(cls, wasm, server_name, media_kind, params, deadline):
        sealed = cls._seal_request(wasm, "/" + server_name + "/" + media_kind, params)
        if sealed is None:
            return []
        response_body, _, _, _ = cls._fetch(
            cls._API_URL + "/g", deadline, method="POST", body=sealed[98:],
            content_type="text/plain;charset=UTF-8", limit=4 << 20, timeout_cap=3.0,
        )
        if response_body is None:
            return []
        envelope = cls._decrypt(sealed, response_body)
        if not isinstance(envelope, dict) or not 200 <= int(envelope.get("status") or 0) < 300:
            return []
        data = envelope.get("data")
        candidates = cls._extract_candidates(data)
        if not candidates and isinstance(data, dict):
            # Some hosts return an embed identifier that must be sent back in a
            # second sealed request to reveal the final playlist.
            streams = data.get("stream")
            if isinstance(streams, list):
                for stream in streams[:2]:
                    if not isinstance(stream, dict) or not stream.get("id"):
                        continue
                    embed = stream["id"]
                    if not isinstance(embed, (str, int, float)):
                        continue
                    nested_params = dict(params)
                    nested_params["embed"] = embed
                    nested = cls._seal_request(
                        wasm, "/" + server_name + "/" + media_kind, nested_params
                    )
                    if nested is None:
                        continue
                    nested_body, _, _, _ = cls._fetch(
                        cls._API_URL + "/g", deadline, method="POST", body=nested[98:],
                        content_type="text/plain;charset=UTF-8", limit=4 << 20, timeout_cap=2.0,
                    )
                    if nested_body is None:
                        continue
                    nested_envelope = cls._decrypt(nested, nested_body)
                    if isinstance(nested_envelope, dict):
                        candidates.extend(cls._extract_candidates(nested_envelope.get("data")))
                    if candidates:
                        break
        for url, quality in candidates:
            if cls._safe_https_url(url) and cls._is_playable(url, deadline):
                return [(url, quality)]
        return []

    def get_streams(self, imdb_id, media_type="movie", season=None, episode=None,
                    title=None, year=None, tmdb_id=None, **kwargs):
        """Resolve the first validated Cinejoy HLS stream in plugin format."""
        if wasmtime is None or AESGCM is None:
            return []
        try:
            tmdb = str(tmdb_id or "").strip()
            # PopcornBox resolves and passes tmdb_id before calling plugins.
            if not tmdb.isdigit() or int(tmdb) <= 0:
                return []
            media_type = str(media_type or "movie").strip().lower()
            if media_type in ("series", "show", "shows", "tv", "anime"):
                kind = "series"
                season_number, episode_number = int(season), int(episode)
                if season_number < 1 or episode_number < 1:
                    return []
            elif media_type == "movie":
                kind = "movie"
                season_number = episode_number = None
            else:
                return []
        except (TypeError, ValueError, OverflowError):
            return []

        deadline = time.monotonic() + self._TOTAL_TIMEOUT
        wasm = self._get_wasm(deadline)
        if not wasm:
            return []
        catalog = self._json(self._API_URL + "/servers", deadline, cap=2.5).get("servers")
        if not isinstance(catalog, list):
            return []
        servers = [
            str(item.get("name")) for item in catalog
            if isinstance(item, dict)
            and str(item.get("status") or "").lower() == "ok"
            and str(item.get("name") or "").lower() in self._VERIFIED_SERVERS
        ]
        if not servers:
            return []

        params = {"tmdb": tmdb}
        if kind == "series":
            params.update({"season": str(season_number), "episode": str(episode_number)})

        # The Go provider races the verified servers; mirror that so a slow
        # source does not prevent a faster verified source from being returned.
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(servers)))
        futures = [
            pool.submit(self._try_server, wasm, server, kind, params, deadline)
            for server in servers
        ]
        result = []
        try:
            wait_for = max(0.1, deadline - time.monotonic())
            for future in concurrent.futures.as_completed(futures, timeout=wait_for):
                try:
                    result = future.result() or []
                except Exception:
                    result = []
                if result:
                    break
        except concurrent.futures.TimeoutError:
            pass
        finally:
            for future in futures:
                future.cancel()
            pool.shutdown(wait=False, cancel_futures=True)

        if not result:
            return []
        url, quality = result[0]
        # Display label only: the lookup above is by TMDB ID, never by title.
        if kind == "series":
            label = f"{title} S{season_number:02d}E{episode_number:02d}" if title else f"S{season_number:02d}E{episode_number:02d}"
        else:
            label = f"{title} ({year})" if title and year else (title or "")

        def _stream(stream_url, q, extra=""):
            return {
                "name": f"CineJoy {q}",
                "title": (label + "\n" if label else "") + q + (f" {extra}" if extra else "") + " | Cinejoy",
                "url": stream_url,
                "quality": q,
                "is_hls": True,
                "headers": dict(self._HEADERS),
                "behaviorHints": {"proxyHeaders": {"request": dict(self._HEADERS)}},
            }

        # The "Auto" master lists every quality (360p ... 2160p) with a shared audio
        # track; offer each as its own stream. PopcornBox's HLS proxy keeps only the
        # pinned variant (#pb-variant=...) and the audio rendition.
        variants = self._master_variants(url, deadline)
        if not variants:
            return [_stream(url, quality)]
        out = []
        for width, height, uri, hdr in sorted(variants, key=lambda v: (v[0], v[1]), reverse=True):
            q = self._quality_label(width, height)
            extra = " ".join(x for x in ("HDR" if hdr else "", f"({width}x{height})" if width else "") if x)
            out.append(_stream(f"{url}#pb-variant={uri}", q, extra))
        return out

    @staticmethod
    def _quality_label(width, height):
        """Standard quality name for a variant size.

        Widescreen films are cropped vertically (3840x1600, 1920x800,
        1280x534), so the width decides the tier, not the height.
        """
        if not width:
            width = int(round(height * 16 / 9))
        if width >= 3200 or height >= 1800:
            return "2160p"
        if width >= 1700 or height >= 1000:
            return "1080p"
        if width >= 1100 or height >= 650:
            return "720p"
        if width >= 700 or height >= 420:
            return "480p"
        return "360p"

    def _master_variants(self, master_url, deadline):
        """[(width, height, variant uri, is_hdr)] from an HLS master playlist, or []."""
        try:
            remaining = max(1.0, min(5.0, deadline - time.monotonic()))
            req = urllib.request.Request(master_url, headers=dict(self._HEADERS))
            with urllib.request.urlopen(req, timeout=remaining) as resp:
                text = resp.read(256 << 10).decode("utf-8", errors="replace")
        except Exception:
            return []
        variants, seen = [], set()
        for attrs, uri in re.findall(r"#EXT-X-STREAM-INF:([^\n]*)\n\s*([^#\s][^\n]*)", text):
            m = re.search(r"RESOLUTION=(\d+)x(\d+)", attrs)
            uri = uri.strip()
            if not m or uri in seen:
                continue
            seen.add(uri)
            variants.append((int(m.group(1)), int(m.group(2)), uri,
                             "VIDEO-RANGE=PQ" in attrs or "VIDEO-RANGE=HLG" in attrs))
        return variants
