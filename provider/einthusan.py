"""PopcornBox custom plugin for Einthusan (einthusan.asaddon.com).

Fetches direct MP4/HLS streams across Hindi, Tamil, Telugu, Malayalam, Kannada,
and Bengali from the Einthusan Stremio addon API, keyed strictly by IMDb ID
(resolved from TMDB ID when only a TMDB ID is supplied).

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

logger = logging.getLogger("PopcornBox.Plugin.Einthusan")

_EINTHUSAN_BASE = "https://einthusan.asaddon.com"
_FALLBACK_TMDB_KEY = "439c478a771f35c05022f9feabcca01c"
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
_DEFAULT_HEADERS = {
    "User-Agent": _USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

_LANGUAGES = (
    ("hindi", "Hindi"),
    ("tamil", "Tamil"),
    ("telugu", "Telugu"),
    ("malayalam", "Malayalam"),
    ("kannada", "Kannada"),
    ("bengali", "Bengali"),
)
_LANGUAGE_RANK = {code: idx for idx, (code, _) in enumerate(_LANGUAGES)}

_RE_QUALITY = re.compile(r"\b(2160p|4k|1080p|720p|480p|360p)\b", re.IGNORECASE)
_RE_SIZE = re.compile(r"(\d+(?:\.\d+)?\s*(?:TB|GB|MB|KB))\b", re.IGNORECASE)
_RE_CONTENT_PATH = re.compile(r"/content/[DB]([^.]+)\.mp4")

try:
    _SSL_CONTEXT = ssl.create_default_context()
except Exception:
    _SSL_CONTEXT = None


def _get_tmdb_key():
    return os.environ.get("TMDB_API_KEY") or _FALLBACK_TMDB_KEY


def _is_series(media_type, season=None, episode=None):
    m = str(media_type or "movie").strip().lower()
    return m in ("tv", "series", "show", "shows", "anime") or season is not None or episode is not None


def _clean_id(raw_id):
    val = str(raw_id or "").strip()
    low = val.lower()
    if low.startswith("tmdb:") or low.startswith("tmdb/"):
        val = val[5:]
    elif low.startswith("imdb:") or low.startswith("imdb/"):
        val = val[5:]
    return val.split(":", 1)[0].split("/", 1)[0].strip()


def _fetch_json(url, headers=None, timeout=8.0):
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
        logger.debug(f"Einthusan: fetch_json failed for {url}: {e}")
        return None


def _head_ok(url, timeout=6.0):
    req = urllib.request.Request(url, headers=_DEFAULT_HEADERS, method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _resolve_imdb_and_meta(imdb_id, tmdb_id, is_series, title=None, year=None):
    clean_imdb = _clean_id(imdb_id)
    resolved_imdb = clean_imdb if re.match(r"^tt\d+$", clean_imdb, re.IGNORECASE) else ""

    clean_tmdb = _clean_id(tmdb_id)
    if not clean_tmdb.isdigit() and clean_imdb.isdigit():
        clean_tmdb = clean_imdb
    elif not clean_tmdb.isdigit():
        clean_tmdb = ""

    resolved_title = str(title or "").strip()
    resolved_year = str(year or "").strip()[:4]

    if (not resolved_imdb or not resolved_title) and clean_tmdb:
        endpoint = "tv" if is_series else "movie"
        meta = _fetch_json(
            f"https://api.themoviedb.org/3/{endpoint}/{clean_tmdb}?api_key={_get_tmdb_key()}&append_to_response=external_ids",
            timeout=6.0,
        )
        if isinstance(meta, dict):
            ext = meta.get("external_ids") if isinstance(meta.get("external_ids"), dict) else {}
            cand_imdb = str(ext.get("imdb_id") or meta.get("imdb_id") or "").strip()
            if not resolved_imdb and re.match(r"^tt\d+$", cand_imdb, re.IGNORECASE):
                resolved_imdb = cand_imdb
            if not resolved_title:
                resolved_title = str(meta.get("title") or meta.get("name") or "").strip()
            if not resolved_year:
                resolved_year = str(
                    meta.get("release_date") or meta.get("first_air_date") or ""
                ).strip()[:4]

    if resolved_imdb and not resolved_title:
        kind = "series" if is_series else "movie"
        cinemeta = _fetch_json(
            f"https://v3-cinemeta.strem.io/meta/{kind}/{resolved_imdb}.json",
            timeout=5.0,
        )
        meta = cinemeta.get("meta") if isinstance(cinemeta, dict) else None
        if isinstance(meta, dict):
            resolved_title = str(meta.get("name") or "").strip()
            if not resolved_year:
                resolved_year = str(meta.get("releaseInfo") or meta.get("year") or "").strip()[:4]

    return resolved_imdb, resolved_title, resolved_year


def _is_proxy_url(url):
    s = str(url or "")
    return "workers.dev" in s.lower() or bool(re.search(r"[?&]url=", s))


def _resolve_proxy_url(url):
    headers = dict(_DEFAULT_HEADERS, Referer=url)
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10.0, context=_SSL_CONTEXT) as resp:
            final_url = resp.geturl() or url
            if any(ext in final_url.lower() for ext in (".m3u8", ".mp4", ".mkv")):
                return final_url
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            if "text/plain" in ctype:
                text = resp.read().decode("utf-8", errors="replace").strip()
                return text if text.startswith("http") else None
            if "application/json" in ctype:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                if isinstance(data, dict):
                    return data.get("url") or data.get("stream") or data.get("src")
            return final_url
    except Exception as e:
        logger.debug(f"Einthusan: proxy resolve failed for {url}: {e}")
        return None


def _quality_rank(quality):
    q = str(quality or "").lower()
    if "2160" in q or "4k" in q:
        return 4
    if "1080" in q:
        return 3
    if "720" in q:
        return 2
    if "480" in q:
        return 1
    return 0


def _extract_quality_and_size(raw_stream, default_quality="1080p"):
    raw_text = f"{raw_stream.get('title') or ''} {raw_stream.get('name') or ''}"
    q_match = _RE_QUALITY.search(raw_text)
    quality = q_match.group(1).upper() if q_match else default_quality
    if quality.endswith("P"):
        quality = quality[:-1] + "p"
    s_match = _RE_SIZE.search(raw_text)
    size = re.sub(r"\s+", " ", s_match.group(1)).upper() if s_match else ""
    return quality, size


class Scraper:
    id = "custom.einthusan"
    name = "Einthusan"
    version = "1.1.0"
    description = "Catalogs and direct MP4/HLS streams from Einthusan across Hindi, Tamil, Telugu, Malayalam, Kannada, and Bengali."
    author = "PopcornBox custom plugin"
    media_types = ["movie", "series"]
    capabilities = ["stream", "catalog"]
    lookup = "id"  # streams are looked up strictly by IMDb ID or Einthusan catalog ID, never by title
    test_item = {
        "imdb_id": "tt1187043",
        "media_type": "movie",
        "title": "3 Idiots",
        "year": "2009",
        "tmdb_id": "20453",
    }

    catalog_sections = [
        {
            "id": f"{lang_code}_board",
            "name": f"Latest {lang_label}",
            "type": "movie",
            "supports_pagination": True,
            "supports_search": True,
        }
        for lang_code, lang_label in _LANGUAGES
    ]

    def _lang_from_catalog_id(self, catalog_id):
        cid = str(catalog_id or "").strip().lower()
        base = cid[:-6] if cid.endswith("_board") else cid
        if base in _LANGUAGE_RANK:
            return base
        return "hindi"

    def get_catalog_items(self, catalog_id="hindi_board", media_type="movie", genre=None,
                          page=1, query=None, limit=50, year=None, extra_filters=None, **kwargs):
        lang_code = self._lang_from_catalog_id(catalog_id)
        try:
            page_num = max(1, int(page or 1))
        except (TypeError, ValueError):
            page_num = 1
        try:
            page_size = max(1, min(100, int(limit or 50)))
        except (TypeError, ValueError):
            page_size = 50

        search_q = str(query or "").strip()
        start = (page_num - 1) * page_size

        if search_q:
            encoded = urllib.parse.quote(search_q, safe="")
            data = _fetch_json(
                f"{_EINTHUSAN_BASE}/{lang_code}/catalog/movie/{lang_code}/search={encoded}.json",
                timeout=10.0,
            )
            metas = data.get("metas") if isinstance(data, dict) else []
            if not isinstance(metas, list):
                return []
            sliced = metas[start:start + page_size]
        else:
            board_skip = (start // 100) * 100
            offset = start - board_skip
            metas = []
            for skip_val in (board_skip, board_skip + 100):
                if skip_val == 0:
                    url = f"{_EINTHUSAN_BASE}/{lang_code}/catalog/movie/{lang_code}_board.json"
                else:
                    url = f"{_EINTHUSAN_BASE}/{lang_code}/catalog/movie/{lang_code}_board/skip={skip_val}.json"
                data = _fetch_json(url, timeout=10.0)
                batch = data.get("metas") if isinstance(data, dict) else None
                if not isinstance(batch, list) or not batch:
                    break
                metas.extend(batch)
                if len(metas) >= offset + page_size or len(batch) < 100:
                    break
            sliced = metas[offset:offset + page_size]

        items = []
        seen_ids = set()
        for meta in sliced:
            if not isinstance(meta, dict):
                continue
            raw_id = str(meta.get("id") or "").strip()
            item_title = str(meta.get("name") or "").strip()
            if not raw_id or not item_title:
                continue
            if re.match(r"^tt\d+$", raw_id, re.IGNORECASE):
                item_id = raw_id
            else:
                item_id = f"einthusan:{lang_code}:{raw_id}"
            if item_id in seen_ids:
                continue
            seen_ids.add(item_id)

            rel = str(meta.get("releaseInfo") or meta.get("year") or "").strip()[:4]
            poster = str(meta.get("poster") or "").strip()
            bg = str(meta.get("background") or poster).strip()
            items.append({
                "id": item_id,
                "title": item_title,
                "year": rel if len(rel) == 4 and rel.isdigit() else "",
                "type": "movie",
                "medium_cover_image": poster,
                "background": bg,
                "description": str(meta.get("description") or "").strip(),
            })
        return items

    def get_streams(self, imdb_id, media_type="movie", season=None, episode=None,
                    title=None, year=None, tmdb_id=None, **kwargs):
        raw_id = str(imdb_id or "").strip()
        if raw_id.lower().startswith("einthusan:") or raw_id.lower().startswith("einthusan_"):
            target_langs = _LANGUAGES
            einthusan_key = raw_id
            if raw_id.lower().startswith("einthusan:"):
                parts = raw_id.split(":", 2)
                if len(parts) == 3 and parts[1] in _LANGUAGE_RANK:
                    target_langs = tuple(e for e in _LANGUAGES if e[0] == parts[1])
                    einthusan_key = parts[2]
                elif len(parts) == 2:
                    einthusan_key = parts[1]
            suffix = f"/stream/movie/{einthusan_key}.json"
            clean_title = str(title or "").strip()
            clean_year = str(year or "").strip()[:4]
            media_label = (
                f"{clean_title} ({clean_year})"
                if clean_title and len(clean_year) == 4 and clean_year.isdigit()
                else clean_title
            )
            return self._fetch_streams_for_languages(target_langs, suffix, media_label)

        series = _is_series(media_type, season, episode)
        s_num = 1
        e_num = 1
        if series:
            try:
                s_num = int(season) if season is not None else 1
                e_num = int(episode) if episode is not None else 1
            except (TypeError, ValueError):
                return []

        resolved_imdb, resolved_title, resolved_year = _resolve_imdb_and_meta(
            imdb_id, tmdb_id, series, title=title, year=year
        )
        if not resolved_imdb:
            return []  # no IMDb ID, no lookup: never guess by title

        if series:
            suffix = f"/stream/series/{resolved_imdb}:{s_num:02d}:{e_num:02d}.json"
            media_label = (
                f"{resolved_title} S{s_num:02d}E{e_num:02d}"
                if resolved_title
                else f"S{s_num:02d}E{e_num:02d}"
            )
        else:
            suffix = f"/stream/movie/{resolved_imdb}.json"
            if resolved_title:
                media_label = (
                    f"{resolved_title} ({resolved_year})"
                    if len(resolved_year) == 4 and resolved_year.isdigit()
                    else resolved_title
                )
            else:
                media_label = ""

        return self._fetch_streams_for_languages(_LANGUAGES, suffix, media_label)

    def _fetch_streams_for_languages(self, languages, suffix, media_label):
        def _fetch_lang(lang_entry):
            lang_code, lang_label = lang_entry
            endpoint = f"{_EINTHUSAN_BASE}/{lang_code}{suffix}"
            data = _fetch_json(endpoint, timeout=8.0)
            raw_streams = data.get("streams") if isinstance(data, dict) else None
            if not isinstance(raw_streams, list):
                return []

            found = []
            for raw in raw_streams:
                if not isinstance(raw, dict):
                    continue
                url = raw.get("url")
                if not isinstance(url, str) or not url.startswith("https") or raw.get("externalUrl") or "github.com" in url:
                    continue

                resolved_url = _resolve_proxy_url(url) if _is_proxy_url(url) else url
                if not resolved_url or not isinstance(resolved_url, str) or not resolved_url.startswith("http"):
                    continue

                quality, size = _extract_quality_and_size(raw, default_quality="1080p")
                behavior_hints = raw.get("behaviorHints") if isinstance(raw.get("behaviorHints"), dict) else {}

                # Preserve modern /d/etv/content/... direct URLs (already 1080p/720p);
                # for legacy /etv/content/... URLs without /d/, mirror einthusan.js CDN1/CDN2 handling.
                content_match = _RE_CONTENT_PATH.search(resolved_url)
                if content_match and "/d/etv/content/" not in resolved_url:
                    content_id = content_match.group(1)
                    query = resolved_url.split("?", 1)[1].replace("&amp;", "&") if "?" in resolved_url else ""
                    q_suffix = f"?{query}" if query else ""
                    cdn1_url = f"https://cdn1.einthusan.io/etv/content/D{content_id}.mp4{q_suffix}"
                    cdn2_url = f"https://cdn2.einthusan.io/etv/content/B{content_id}.mp4{q_suffix}"

                    if lang_code == "hindi" and _head_ok(cdn2_url):
                        found.append(
                            self._build_stream(
                                url=cdn2_url,
                                quality="1080p",
                                lang_code=lang_code,
                                lang_label=lang_label,
                                media_label=media_label,
                                size=size,
                                cdn_tag="CDN2",
                                behavior_hints=behavior_hints,
                            )
                        )
                    found.append(
                        self._build_stream(
                            url=cdn1_url,
                            quality="480p",
                            lang_code=lang_code,
                            lang_label=lang_label,
                            media_label=media_label,
                            size=size,
                            cdn_tag="CDN1",
                            behavior_hints=behavior_hints,
                        )
                    )
                else:
                    found.append(
                        self._build_stream(
                            url=resolved_url,
                            quality=quality,
                            lang_code=lang_code,
                            lang_label=lang_label,
                            media_label=media_label,
                            size=size,
                            cdn_tag="MP4" if ".m3u8" not in resolved_url.lower() else "HLS",
                            behavior_hints=behavior_hints,
                        )
                    )
            return found

        with ThreadPoolExecutor(max_workers=max(1, len(languages))) as pool:
            batches = list(pool.map(_fetch_lang, languages))

        out = []
        seen_urls = set()
        for batch in batches:
            for item in batch:
                u = item["url"]
                if u in seen_urls:
                    continue
                seen_urls.add(u)
                out.append(item)

        out.sort(
            key=lambda s: (
                _LANGUAGE_RANK.get(s.get("_lang_code"), 99),
                -_quality_rank(s.get("quality")),
            )
        )
        for item in out:
            item.pop("_lang_code", None)
        return out

    @staticmethod
    def _build_stream(url, quality, lang_code, lang_label, media_label, size, cdn_tag, behavior_hints):
        is_hls = ".m3u8" in url.lower()
        fmt = "HLS" if is_hls else "MP4"
        parts = [quality, lang_label, fmt]
        if size:
            parts.append(size)
        if cdn_tag not in ("MP4", "HLS"):
            parts.append(cdn_tag)
        details = " | ".join(p for p in parts if p)
        title_str = f"{media_label}\n{details}".strip() if media_label else details
        stream = {
            "name": f"Einthusan {quality} {lang_label}",
            "title": title_str,
            "url": url,
            "quality": quality,
            "is_hls": is_hls,
            "headers": {"User-Agent": _USER_AGENT},
            "_lang_code": lang_code,
        }
        if size:
            stream["size"] = size
        if behavior_hints:
            stream["behaviorHints"] = behavior_hints
        return stream
