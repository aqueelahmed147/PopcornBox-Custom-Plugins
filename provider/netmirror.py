"""
NetMirror Custom Plugin for PopcornBox.
Provides browsable catalogs, search, ID resolution, and HLS/MP4 streams from https://netmirror.live/.
"""

import concurrent.futures
import html as html_lib
import json
import re
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = "https://netmirror.live"
VIDLY_BASE = "https://vidly.pro"
UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# The MovieBox CDN behind NetMirror answers 429 unless it sees this Referer.
# NetMirror's own browser extension sets the same header (it skips bcdnt.*).
CDN_REFERER = "https://movieboxonline.net/"


# Dubs NetMirror lists that we also offer, besides the title's own audio.
DUB_LANGUAGES = {
    "hindi", "tamil", "telugu", "malayalam", "kannada", "bengali", "marathi",
    "punjabi", "english",
}

# Page `data-lang` codes -> names PopcornBox recognises in stream titles.
LANGUAGE_NAMES = {
    "en": "English", "hi": "Hindi", "ta": "Tamil", "te": "Telugu",
    "ml": "Malayalam", "kn": "Kannada", "bn": "Bengali", "mr": "Marathi",
    "pa": "Punjabi", "gu": "Gujarati", "ur": "Urdu", "ko": "Korean",
    "ja": "Japanese", "zh": "Chinese", "es": "Spanish", "fr": "French",
    "de": "German", "it": "Italian", "pt": "Portuguese", "ru": "Russian",
    "tr": "Turkish", "ar": "Arabic", "th": "Thai", "id": "Indonesian",
}

# The site's own category menus (the Movies and Web Series pages' dropdowns),
# offered as each section's filter: name -> page.
MOVIE_CATEGORIES = {
    "Hindi Movies": "browse/hindi-movies",
    "Bollywood Action": "browse/bollywood-action-movies",
    "Bollywood Comedy": "browse/bollywood-comedy-movies",
    "Bollywood Romance": "browse/bollywood-romantic-movies",
    "Bollywood Thrillers": "browse/bollywood-thriller-movies",
    "Bollywood Horror": "browse/bollywood-horror-movies",
    "Tamil Movies": "browse/tamil-movies",
    "Telugu Movies": "browse/telugu-movies",
    "Malayalam Movies": "browse/malayalam-movies",
    "Kannada Movies": "browse/kannada-movies",
    "Punjabi Movies": "browse/punjabi-movies",
    "Marathi Movies": "browse/marathi-movies",
    "South Movies in Hindi": "browse/south-indian-movies-in-hindi",
    "Telugu in Hindi": "browse/telugu-movies-in-hindi",
    "Tamil in Hindi": "browse/tamil-movies-in-hindi",
    "Malayalam in Hindi": "browse/malayalam-movies-in-hindi",
    "Kannada in Hindi": "browse/kannada-movies-in-hindi",
    "Hollywood in Hindi": "browse/hollywood-movies-in-hindi",
    "Korean Movies in Hindi": "browse/korean-movies-in-hindi",
    "Anime Movies in Hindi": "browse/anime-movies-in-hindi",
    "Animated Movies in Hindi": "browse/animated-movies-in-hindi",
    "Hollywood Movies": "browse/hollywood-movies",
    "Marvel Movies": "browse/marvel-movies",
    "DC Movies": "browse/dc-movies",
    "Superhero Movies": "browse/superhero-movies",
    "Disney & Pixar": "browse/disney-pixar-movies",
    "Action": "browse/action-movies",
    "Comedy": "browse/comedy-movies",
    "Horror": "browse/horror-movies",
    "Thriller": "browse/thriller-movies",
    "Romance": "browse/romantic-movies",
    "Sci-Fi": "browse/sci-fi-movies",
    "Crime": "browse/crime-movies",
    "Mystery": "browse/mystery-movies",
    "War": "browse/war-movies",
    "Family": "browse/family-movies",
    "Documentaries": "browse/documentaries",
    "Korean Movies": "browse/korean-movies",
    "Anime Movies": "browse/anime-movies",
    "Studio Ghibli": "browse/studio-ghibli-movies",
    "Zombie Movies": "browse/zombie-movies",
    "Time Travel": "browse/time-travel-movies",
    "Heist Movies": "browse/heist-movies",
    "Serial Killer": "browse/serial-killer-movies",
    "Space Movies": "browse/space-movies",
    "Martial Arts": "browse/martial-arts-movies",
    "Dystopian": "browse/dystopian-movies",
    "True Stories": "browse/true-story-movies",
}

SERIES_CATEGORIES = {
    "Hindi Web Series": "browse/hindi-web-series",
    "Hindi TV Serials": "browse/hindi-tv-serials",
    "Indian Crime Series": "browse/indian-crime-thriller-series",
    "English Series in Hindi": "browse/english-web-series-in-hindi",
    "K-Dramas in Hindi": "browse/korean-dramas-in-hindi",
    "Anime in Hindi": "browse/anime-in-hindi",
    "C-Dramas in Hindi": "browse/chinese-dramas-in-hindi",
    "English TV Shows": "browse/english-tv-shows",
    "Crime TV": "browse/crime-tv-shows",
    "Sci-Fi & Fantasy TV": "browse/sci-fi-fantasy-series",
    "Action & Adventure TV": "browse/action-adventure-series",
    "Comedy TV": "browse/comedy-tv-shows",
    "Kids TV": "browse/kids-tv-shows",
    "K-Dramas": "browse/korean-dramas",
    "C-Dramas": "browse/chinese-dramas",
    "Turkish Dramas": "browse/turkish-dramas",
    "Anime Series": "browse/anime",
}


def _needs_cdn_referer(url):
    host = urllib.parse.urlparse(url).hostname or ""
    return host.endswith("hakunaymatata.com") and not host.startswith("bcdnt.")


def _fetch(url, referer=BASE_URL + "/", timeout=12, headers=None):
    hdrs = {"User-Agent": UA, "Referer": referer}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _probe_ok(url, referer=BASE_URL + "/", timeout=4):
    hdrs = {"User-Agent": UA, "Referer": referer, "Range": "bytes=0-1"}
    req = urllib.request.Request(url, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status in (200, 206)
    except Exception:
        return False


def _format_size(num_bytes):
    try:
        b = float(num_bytes)
    except (TypeError, ValueError):
        return ""
    if b <= 0:
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if b < 1024.0 or unit == "TB":
            return f"{b:.2f} {unit}" if unit in ("GB", "TB") else f"{b:.0f} {unit}"
        b /= 1024.0
    return ""


def _parse_attrs(tag_str):
    attrs = {}
    for m in re.finditer(r'([a-zA-Z0-9_-]+)(?:="([^"]*)"|=\'([^\']*)\')?', tag_str):
        k = m.group(1)
        v = m.group(2) if m.group(2) is not None else (m.group(3) or "")
        attrs[k] = html_lib.unescape(v)
    return attrs


def _parse_cards(page_html):
    items = []
    seen_ids = set()
    pattern = re.compile(
        r'<a\s+class="(?:c-img )?js-card"([^>]*)>(.*?)</a>',
        re.S | re.I,
    )
    for m in pattern.finditer(page_html):
        attrs = _parse_attrs(m.group(1))
        inner = m.group(2)

        href = attrs.get("href", "").strip()
        if not href.startswith("/watch/"):
            continue

        sid = attrs.get("data-id", "").strip()
        if sid and sid in seen_ids:
            continue
        if sid:
            seen_ids.add(sid)

        title = attrs.get("data-title", "").strip()
        if not title:
            continue

        year = attrs.get("data-year", "").strip()
        raw_type = attrs.get("data-type", "movie").strip().lower()
        media_type = "series" if raw_type in ("tv", "series") else "movie"

        poster = attrs.get("data-poster", "").strip()
        bg_match = re.search(r'<img[^>]+class="bg"[^>]+src="([^"]+)"', inner)
        bg_url = html_lib.unescape(bg_match.group(1)) if bg_match else ""
        if not poster:
            poster = bg_url

        genres_raw = attrs.get("data-genres", "").strip()
        genres = [g.strip() for g in genres_raw.split("|") if g.strip()] if genres_raw else []
        rating = attrs.get("data-rating", "").strip()

        item = {
            "id": f"netmirror:{BASE_URL}{href}",
            "title": title,
            "year": year,
            "type": media_type,
            "medium_cover_image": poster,
        }
        if bg_url:
            item["background"] = bg_url
        if genres:
            item["genres"] = genres
        if rating:
            item["rating"] = rating
        items.append(item)
    return items


def _watch_to_play_url(url, season=None, episode=None):
    """Convert a netmirror /watch/... URL into a /play/... URL when possible."""
    parsed = urllib.parse.urlparse(url)
    path = parsed.path or ""
    if path.startswith("/play/"):
        play_url = url
    else:
        m = re.search(r"-(\d+)$", path.rstrip("/"))
        if not m:
            return None
        sid = m.group(1)
        qs = urllib.parse.parse_qs(parsed.query)
        dp = (qs.get("dp") or [""])[0]
        params = {}
        if dp:
            params["dp"] = dp
        if season is not None and episode is not None:
            params["se"] = str(int(season))
            params["ep"] = str(int(episode))
        q_str = urllib.parse.urlencode(params)
        play_url = f"{BASE_URL}/play/{sid}" + (f"?{q_str}" if q_str else "")

    if season is not None and episode is not None and "se=" not in play_url:
        sep = "&" if "?" in play_url else "?"
        play_url = f"{play_url}{sep}se={int(season)}&ep={int(episode)}"
    return play_url


def _parse_play_page(play_html):
    def _attr(name):
        m = re.search(rf'data-{name}=["\']([^"\']*)["\']', play_html)
        return html_lib.unescape(m.group(1)).strip() if m else ""

    return {
        "tmdb_id": _attr("tmdbid"),
        "imdb_id": _attr("imdb"),
        "type": _attr("type") or "movie",
        "title": _attr("title"),
        "year": _attr("year"),
        "et": _attr("et"),
        "proxy_base": _attr("proxy-base"),
        "lang": _attr("lang"),
    }


def _language_from_detail_path(path):
    """The dub language a detail path names, "" if none: the site writes
    "gajab-raat-english-w4IGTLiOfF8" for the English dub, the word before
    the code. The play page's data-lang is the film's, "hi", even there."""
    parts = str(path or "").lower().split("-")
    if len(parts) > 2 and parts[-2] in DUB_LANGUAGES:
        return parts[-2].title()
    return ""


def _detect_hls_quality(m3u8_text):
    best_h = 0
    for m in re.finditer(r"RESOLUTION=\d+x(\d+)", m3u8_text):
        h = int(m.group(1))
        if h > best_h:
            best_h = h
    if best_h >= 2100:
        return "2160p"
    if best_h >= 1000:
        return "1080p"
    if best_h >= 700:
        return "720p"
    if best_h >= 460:
        return "480p"
    if best_h > 0:
        return "360p"
    return "1080p"


class Scraper:
    id = "custom.netmirror"
    name = "NetMirror"
    version = "1.2.1"
    description = "Movies and web series from netmirror.live"
    author = "PopcornBox"
    media_types = ["movie", "series"]
    capabilities = ["stream", "catalog"]
    lookup = "id"

    catalog_sections = [
        {"id": "movies", "name": "Movies", "type": "movie",
         "genres": list(MOVIE_CATEGORIES), "supports_pagination": True},
        {"id": "web-series", "name": "Web Series", "type": "series",
         "genres": list(SERIES_CATEGORIES), "supports_pagination": True},
        {"id": "new-releases", "name": "New Releases", "type": "movie", "supports_pagination": True},
        {"id": "top-10", "name": "Top 10", "type": "movie", "supports_pagination": False},
    ]

    def get_catalog_items(self, catalog_id, media_type="movie", genre=None, page=1, query=None, limit=50, year=None, **kwargs):
        try:
            page_num = max(1, int(page or 1))
        except (TypeError, ValueError):
            page_num = 1
        try:
            limit = max(1, int(limit or 50))
        except (TypeError, ValueError):
            limit = 50

        slug = str(catalog_id or "movies").strip("/")
        categories = SERIES_CATEGORIES if slug == "web-series" else MOVIE_CATEGORIES
        category = str(genre) if genre and str(genre) in categories else ""
        if category:
            slug = categories[category]

        if query:
            if page_num > 1:
                return []
            url = f"{BASE_URL}/search?q={urllib.parse.quote(str(query).strip())}"
            site_pages = False
        else:
            # browse/* pages are paged by the site; the others are one long
            # page that we page through ourselves.
            site_pages = slug.startswith("browse/")
            url = f"{BASE_URL}/{slug}/"
            if site_pages and page_num > 1:
                url = f"{url}?page={page_num}"

        try:
            page_html = _fetch(url, timeout=20)
        except Exception:
            return []

        items = _parse_cards(page_html)
        if category and not query:
            # PopcornBox re-checks a filtered row against each card's genres,
            # so name the category there or every card is dropped.
            for it in items:
                genres = it.setdefault("genres", [])
                if category not in genres:
                    genres.append(category)
        if query or site_pages:
            return items[:limit]
        if slug == "top-10":
            return items if page_num == 1 else []
        start = (page_num - 1) * limit
        return items[start:start + limit]

    def get_item_ids(self, item_id):
        raw = str(item_id or "")
        if not raw.startswith("netmirror:"):
            return {}
        target = raw[len("netmirror:"):]
        play_url = _watch_to_play_url(target)
        if not play_url:
            return {}
        try:
            play_html = _fetch(play_url)
        except Exception:
            return {}
        info = _parse_play_page(play_html)
        out = {}
        if info["imdb_id"] and re.match(r"^tt\d+$", info["imdb_id"]):
            out["imdb_id"] = info["imdb_id"]
        if info["tmdb_id"] and info["tmdb_id"].isdigit():
            out["tmdb_id"] = info["tmdb_id"]
        out["type"] = "series" if info["type"] == "tv" else "movie"
        return out

    def _resolve_play_context(self, imdb_id, media_type, season, episode, title, tmdb_id):
        """Return (play_url, sid, dp, play_info) for a catalog item or ID-verified search."""
        raw_id = str(imdb_id or "")
        if raw_id.startswith("netmirror:"):
            target = raw_id[len("netmirror:"):]
            play_url = _watch_to_play_url(target, season, episode)
            if not play_url:
                try:
                    watch_html = _fetch(target)
                    m = re.search(r'href=["\'](/play/[^"\']+)["\']', watch_html)
                    if m:
                        play_url = _watch_to_play_url(BASE_URL + html_lib.unescape(m.group(1)), season, episode)
                except Exception:
                    play_url = None
            if not play_url:
                return None, "", "", {}
            try:
                play_html = _fetch(play_url)
            except Exception:
                return None, "", "", {}
            parsed = urllib.parse.urlparse(play_url)
            sid = parsed.path.rstrip("/").split("/")[-1]
            dp = (urllib.parse.parse_qs(parsed.query).get("dp") or [""])[0]
            return play_url, sid, dp, _parse_play_page(play_html)

        # External lookup: must prove match by IMDb or TMDB ID
        want_imdb = raw_id if re.match(r"^tt\d+$", raw_id) else ""
        want_tmdb = str(tmdb_id).strip() if tmdb_id else ""
        if not (want_imdb or want_tmdb) or not title:
            return None, "", "", {}

        try:
            search_html = _fetch(f"{BASE_URL}/search?q={urllib.parse.quote(str(title).strip())}")
        except Exception:
            return None, "", "", {}

        cards = _parse_cards(search_html)
        for card in cards[:5]:
            card_url = card["id"][len("netmirror:"):]
            play_url = _watch_to_play_url(card_url, season, episode)
            if not play_url:
                continue
            try:
                play_html = _fetch(play_url)
            except Exception:
                continue
            info = _parse_play_page(play_html)
            if (want_imdb and info["imdb_id"] == want_imdb) or (want_tmdb and info["tmdb_id"] == want_tmdb):
                parsed = urllib.parse.urlparse(play_url)
                sid = parsed.path.rstrip("/").split("/")[-1]
                dp = (urllib.parse.parse_qs(parsed.query).get("dp") or [""])[0]
                return play_url, sid, dp, info

        return None, "", "", {}

    def _streams_from_vidly(self, tmdb_id, is_tv, season, episode, display_title):
        if not tmdb_id:
            return []
        if is_tv:
            se = int(season or 1)
            ep = int(episode or 1)
            embed_url = f"{VIDLY_BASE}/tv/{tmdb_id}/{se}/{ep}?color=e50914"
        else:
            embed_url = f"{VIDLY_BASE}/movie/{tmdb_id}?color=e50914"

        try:
            html = _fetch(embed_url, referer=BASE_URL + "/", timeout=12)
        except Exception:
            return []

        m3u8_matches = re.findall(r'https?://[^"\'\s<>\\]+\.m3u8[^"\'\s<>\\]*', html)
        if not m3u8_matches:
            return []

        m3u8_url = m3u8_matches[0].rstrip("\\")
        quality = "1080p"
        try:
            playlist = _fetch(m3u8_url, referer=VIDLY_BASE + "/", timeout=8)
            if "#EXTM3U" not in playlist:
                return []
            quality = _detect_hls_quality(playlist)
        except urllib.error.HTTPError:
            return []
        except Exception:
            pass

        return [{
            "name": f"NetMirror {quality} (Vidly)",
            "title": f"{display_title} {quality} (HLS)",
            "url": m3u8_url,
            "quality": quality,
            "is_hls": True,
            "headers": {"Referer": VIDLY_BASE + "/", "User-Agent": UA},
        }]

    def _dub_variants(self, play_url, sid, dp, info, is_tv, season, episode):
        """Other-language dubs NetMirror lists for this title, as
        (subject_id, detail_path, language) in the site's order."""
        ty = "tv" if is_tv else "movie"
        se = int(season or 1) if is_tv else 1
        ep = int(episode or 1) if is_tv else 1
        url = (
            f"{BASE_URL}/api/variants-tmdb/{ty}/{info.get('tmdb_id')}"
            f"?se={se}&ep={ep}&sid={urllib.parse.quote(sid)}&dp={urllib.parse.quote(dp)}"
        )
        try:
            data = json.loads(_fetch(url, referer=play_url, timeout=10))
        except Exception:
            return []
        out = []
        for v in data.get("variants") or []:
            vid = str(v.get("dubSubjectId") or "")
            vdp = str(v.get("detailPath") or "")
            m = re.match(r"^\s*(.+?)\s+dub\s*$", str(v.get("language") or ""), re.I)
            if not (vid and vdp and m) or vid == sid:
                continue
            lang = m.group(1).strip().title()
            if lang.lower() in DUB_LANGUAGES:
                out.append((vid, vdp, lang))
        return out

    def _streams_for_audio(self, play_url, sid, dp, info, is_tv, season, episode,
                           display_title, language, dub=None, dub_names=None):
        """(subject_id, streams) for one audio: the title's own (dub=None)
        or a dub given as (subject_id, detail_path).

        The site's default can be a dub: "Gajab Raat" (a Hindi film) serves
        its English dub's file there. The file the site sent decides the
        label, by ``dub_names`` (subject_id -> language); an unknown file
        gets none rather than the title's language."""
        tmdb_id = info.get("tmdb_id")
        et = info.get("et")
        se = int(season or 1) if is_tv else 1
        ep = int(episode or 1) if is_tv else 1
        ty = "tv" if is_tv else "movie"
        dub_q = ""
        if dub:
            dub_q = f"&dub={urllib.parse.quote(dub[0])}&dubdp={urllib.parse.quote(dub[1])}"
        api_url = (
            f"{BASE_URL}/api/embed-tmdb/{tmdb_id}"
            f"?type={ty}&se={se}&ep={ep}{dub_q}"
            f"&sid={urllib.parse.quote(sid)}"
            f"&dp={urllib.parse.quote(dp)}"
            f"&et={urllib.parse.quote(et)}"
        )
        try:
            data = json.loads(_fetch(api_url, referer=play_url, timeout=12))
        except Exception:
            return "", []

        if not data.get("ok") or not data.get("streams"):
            return "", []
        served = str(data.get("subjectId") or "")
        # A dub the site can't find falls back to the original audio; don't
        # list that again under the dub's name.
        if dub and served not in ("", dub[0]):
            return "", []
        if not dub:
            # Which file came back decides the label: a dub variant's name,
            # else the language its detail path names, else (the page's
            # own file) the title's language.
            from_path = _language_from_detail_path(data.get("detailPath") or (dp if served in ("", sid) else ""))
            if served and served != sid:
                language = (dub_names or {}).get(served) or from_path
            elif from_path:
                language = from_path

        proxy_base = info.get("proxy_base") or f"{BASE_URL}/api/proxy/video"
        exp = data.get("exp")
        sig = data.get("sig")
        direct = bool(data.get("direct"))

        subtitles = []
        for cap in data.get("captions") or []:
            cu = cap.get("url")
            if not cu:
                continue
            if cu.startswith("/"):
                cu = BASE_URL + cu
            subtitles.append({
                "url": cu,
                "lang": cap.get("lang") or "en",
                "name": cap.get("name") or cap.get("lang") or "Subtitle",
            })

        candidates = []
        for s in data["streams"]:
            raw_u = s.get("url")
            if not raw_u:
                continue
            try:
                size = int(s.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            if 0 < size < 5 * 1024 * 1024:
                continue  # the site sometimes lists a broken stub file
            res = s.get("resolution")
            quality = f"{res}p" if res else "720p"
            size_str = _format_size(s.get("size"))
            if _needs_cdn_referer(raw_u):
                # The proxies get 429 from the CDN; play it directly instead.
                final_u, referer = raw_u, CDN_REFERER
            elif not direct and sig:
                sep = "/?" if proxy_base.startswith("http") else "?"
                final_u = (
                    f"{proxy_base.rstrip('/')}{sep}url={urllib.parse.quote(raw_u, safe='')}"
                    f"&exp={exp}&sig={urllib.parse.quote(str(sig), safe='')}"
                )
                referer = BASE_URL + "/"
            else:
                final_u, referer = raw_u, BASE_URL + "/"
            candidates.append((quality, size_str, final_u, referer))

        if not candidates:
            return "", []

        # Probe the best stream so we don't emit 429/403 rate-limited links
        if not _probe_ok(candidates[-1][2], referer=candidates[-1][3]):
            return "", []

        tag = f" ({language})" if language else ""
        streams = []
        for quality, size_str, final_u, referer in reversed(candidates):
            label = f"{display_title} {quality}"
            if language:
                label += f" | {language}"
            if size_str:
                label += f" | {size_str}"
            stream_obj = {
                "name": f"NetMirror {quality}{tag}",
                "title": label,
                "url": final_u,
                "quality": quality,
                "is_hls": False,
                "headers": {"Referer": referer, "User-Agent": UA},
            }
            if subtitles:
                stream_obj["subtitles"] = subtitles
            streams.append(stream_obj)
        return served or (dub[0] if dub else sid), streams

    def _streams_from_embed_api(self, play_url, sid, dp, info, is_tv, season, episode, display_title):
        if not (info.get("tmdb_id") and info.get("et") and sid and dp):
            return []
        dubs = self._dub_variants(play_url, sid, dp, info, is_tv, season, episode)
        original = LANGUAGE_NAMES.get(info.get("lang", "").lower(), "")
        args = (play_url, sid, dp, info, is_tv, season, episode, display_title)
        # Every dub is asked for, the original's language too: the default
        # may be another dub's file, and then the "Hindi dub" is the Hindi.
        dub_names = {vid: lang for vid, _vdp, lang in dubs}
        jobs = [(original, None)] + [(lang, (vid, vdp)) for vid, vdp, lang in dubs]
        results = [("", []) for _ in jobs]
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(jobs))) as pool:
            futures = {
                pool.submit(self._streams_for_audio, *args, lang, dub, dub_names): i
                for i, (lang, dub) in enumerate(jobs)
            }
            try:
                for fut in concurrent.futures.as_completed(futures, timeout=22):
                    try:
                        results[futures[fut]] = fut.result()
                    except Exception:
                        pass
            except concurrent.futures.TimeoutError:
                pass
        # One file once: the default and a dub can be the same file.
        out, seen = [], set()
        for served, streams in results:
            if served and served in seen:
                continue
            seen.add(served)
            out.extend(streams)
        return out

    def get_streams(self, imdb_id, media_type="movie", season=None, episode=None, title=None, year=None, tmdb_id=None, **kwargs):
        is_tv = str(media_type or "movie").lower() in ("series", "tv")
        play_url, sid, dp, info = self._resolve_play_context(
            imdb_id, media_type, season, episode, title, tmdb_id
        )

        resolved_tmdb = info.get("tmdb_id") or (str(tmdb_id).strip() if tmdb_id else "")
        if not resolved_tmdb:
            return []

        if info.get("type"):
            is_tv = info["type"] == "tv"

        display_title = info.get("title") or title or "NetMirror"
        if is_tv and season is not None and episode is not None:
            display_title = f"{display_title} S{int(season):02d}E{int(episode):02d}"

        streams = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_embed = (
                pool.submit(
                    self._streams_from_embed_api,
                    play_url, sid, dp, info, is_tv, season, episode, display_title,
                )
                if play_url else None
            )
            f_vidly = pool.submit(
                self._streams_from_vidly,
                resolved_tmdb, is_tv, season, episode, display_title,
            )
            if f_embed is not None:
                try:
                    streams.extend(f_embed.result(timeout=28))
                except Exception:
                    pass
            try:
                streams.extend(f_vidly.result(timeout=18))
            except Exception:
                pass
        return streams
