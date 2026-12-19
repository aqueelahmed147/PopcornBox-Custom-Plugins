"""PopcornBox custom scraper for Bollyflix.

Provides Bollywood, Hollywood, South Hindi Dubbed, Dual Audio movies and TV series from Bollyflix.
Standalone custom plugin.
"""


import base64
import html
import html as html_lib
import json
import logging
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

logger = logging.getLogger("PopcornBox.Plugin.Bollyflix")

# --- Bundled helpers (inlined so this plugin is fully standalone) ---
import base64
import codecs
import http.cookiejar
import html
import html as html_lib
import json
import logging
import os
import random
import re
import ssl
import string
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
import socket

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

class CloudStreamTvType:


    Movie = "movie"
    TvSeries = "series"
    Anime = "series"
    Live = "live"
    Other = "other"

BOLLYFLIX_GENRES = [
    "Action", "Adventure", "Animation", "Comedy", "Crime", "Drama",
    "Fantasy", "Historical", "Horror", "Mystery", "Political",
    "Romance", "Sci-Fi", "Thriller"
]

POPULAR_YEARS = [str(y) for y in range(2026, 2014, -1)]

BOLLYFLIX_YEARS = [str(y) for y in range(2026, 2000, -1)] + ["1880-2000"]

DEFAULT_USER_AGENT = (


    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)

try:
    _SSL_CONTEXT = ssl.create_default_context()
except Exception:
    _SSL_CONTEXT = None

def _safe_url(url):
    if not url:
        return ""
    try:
        parts = urllib.parse.urlsplit(str(url).strip())
        clean_path = urllib.parse.quote(urllib.parse.unquote(parts.path), safe="/:@!$&'()*+,;=-_.~%")
        clean_query = urllib.parse.quote(urllib.parse.unquote(parts.query), safe="=&?/:@!$'()*+,;-_.~%")
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, clean_path, clean_query, parts.fragment))
    except Exception:
        return str(url).strip().replace(" ", "%20")

def _convert_raw_git_url(url):
    m = re.match(r"^https://raw\.githubusercontent\.com/([A-Za-z0-9_-]+)/([A-Za-z0-9_.-]+)/(.*)$", str(url or ""))
    if not m:
        return None
    user, repo, rest = m.groups()
    parts = rest.split("/", 1)
    branch = parts[0]
    path = parts[1] if len(parts) > 1 else ""
    return f"https://cdn.jsdelivr.net/gh/{user}/{repo}@{branch}/{path}"

def _http_get_text(url, headers=None, timeout=12.0):
    if not url:
        return ""
    url = _safe_url(url)
    req_headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "*/*"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        cdn_url = _convert_raw_git_url(url)
        if cdn_url:
            try:
                cdn_req = urllib.request.Request(_safe_url(cdn_url), headers=req_headers)
                with urllib.request.urlopen(cdn_req, timeout=timeout, context=_SSL_CONTEXT) as resp:
                    return resp.read().decode("utf-8", errors="replace")
            except Exception:
                pass
        raise

def _resolve_short_link(url, timeout=5.0):
    try:
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        opener = urllib.request.build_opener(_NoRedirect)
        req = urllib.request.Request(_safe_url(url), headers={"User-Agent": DEFAULT_USER_AGENT})
        with opener.open(req, timeout=timeout) as resp:
            loc = resp.headers.get("Location")
            return loc if loc else url
    except urllib.error.HTTPError as e:
        loc = e.headers.get("Location")
        return loc if loc else url
    except Exception:
        return url

_DYNAMIC_DOMAINS_CACHE = {}

_DYNAMIC_DOMAINS_CACHE_TIME = 0.0

_DYNAMIC_DOMAINS_CACHE_LOCK = threading.Lock()

def get_dynamic_domain(key, default=None):
    global _DYNAMIC_DOMAINS_CACHE, _DYNAMIC_DOMAINS_CACHE_TIME
    now = time.time()
    if _DYNAMIC_DOMAINS_CACHE and (now - _DYNAMIC_DOMAINS_CACHE_TIME) <= 3600:
        return _DYNAMIC_DOMAINS_CACHE.get(key.lower(), default)

    with _DYNAMIC_DOMAINS_CACHE_LOCK:
        if _DYNAMIC_DOMAINS_CACHE and (now - _DYNAMIC_DOMAINS_CACHE_TIME) <= 3600:
            return _DYNAMIC_DOMAINS_CACHE.get(key.lower(), default)
        for url in [
            "https://raw.githubusercontent.com/phisher98/TVVVV/refs/heads/main/domains.json",
            "https://raw.githubusercontent.com/SaurabhKaperwan/Utils/refs/heads/main/urls.json",
        ]:
            try:
                txt = _http_get_text(url, timeout=3.0)
                data = json.loads(txt)
                if isinstance(data, dict):
                    new_cache = {}
                    for k, v in data.items():
                        if isinstance(v, str) and v.startswith("http"):
                            new_cache[k.lower()] = v.rstrip("/")
                    _DYNAMIC_DOMAINS_CACHE = new_cache
                    _DYNAMIC_DOMAINS_CACHE_TIME = now
                    break
            except Exception:
                pass
    return _DYNAMIC_DOMAINS_CACHE.get(key.lower(), default)

def _extract_media_year(value, fallback_text=""):
    for cand in (value, fallback_text):
        if not cand:
            continue
        m = re.search(r"\b((?:19|20)\d{2})\b", str(cand))
        if m:
            return int(m.group(1))
    return None

def _normalize_stream_media_type(val):
    if not val:
        return None
    s = str(val).lower().strip()
    if s in ("movie", "movies"):
        return "movie"
    if s in ("series", "tv", "show", "shows", "tvseries", "anime"):
        return "series"
    if s in ("live", "livestream"):
        return "live"
    return "other"

def _is_strict_title_match(target, candidate):
    if not target or not candidate:
        return False
    t1 = re.sub(r"[^\w\s]", "", str(target).lower()).split()
    t2 = re.sub(r"[^\w\s]", "", str(candidate).lower()).split()
    if not t1 or not t2:
        return False
    return t1 == t2 or (" ".join(t1) in " ".join(t2) and len(t1) >= 2)

def matches_all_query_terms(query, candidate):
    if not query or not candidate:
        return False
    q_words = [w.lower() for w in re.findall(r"\w+", str(query)) if len(w) > 1]
    c_lower = str(candidate).lower()
    return all(w in c_lower for w in q_words)

def is_cloudstream_series(title, url=""):
    combo = f"{title or ''} {url or ''}".lower()
    return bool(re.search(r"\b(season\b|series\b|tvshow|s\d{1,2}(?:e\d{1,2})?|episodes?|ep\s*\d+)\b", combo))

def parse_archive_episodes(html):
    if not html:
        return {}
    episodes = {}
    sections = re.split(r"(?i)(?:<(?:h[1-6]|strong|b|p|span)[^>]*>\s*(?:EP|Episode|E)\.?\s*(\d{1,4})|-?:\s*Episodes?:\s*(\d{1,4})\s*:-?)", html)
    if len(sections) > 1:
        i = 1
        while i < len(sections):
            ep_str = sections[i] or sections[i+1]
            block = sections[i+2]
            if ep_str and ep_str.isdigit():
                ep_num = int(ep_str)
                links = re.findall(r"""<a\b[^>]*href=["\x27](https?://[^"\x27]+)["\x27][^>]*>(.*?)</a>""", block, re.I | re.DOTALL)
                for h, t in links:
                    h_clean = h.strip()
                    if any(k in h_clean.lower() for k in [
                        "hubcloud", "fastdl", "nexdrive", "drive", "filebee", "gdflix",
                        "pixeldrain", "only-apis", "dl.", "vcloud", "gofile", "mixdrop",
                        "streamwish", "vidhide", "streamtape", "dood"
                    ]) or any(h_clean.lower().endswith(ext) or f"{ext}?" in h_clean.lower() for ext in (".mkv", ".mp4", ".m3u8", ".mpd")):
                        if not any(existing_h == h_clean for existing_h, _ in episodes.get(ep_num, [])):
                            episodes.setdefault(ep_num, []).append((h_clean, re.sub(r"<[^>]+>", "", t).strip()))
            i += 3

    anchor_matches = re.finditer(r"""<a\b[^>]*href=["\x27](https?://[^"\x27]+)["\x27][^>]*>(.*?)</a>""", html, re.I | re.DOTALL)
    for m in anchor_matches:
        h, t = m.group(1).strip(), m.group(2)
        clean_t = re.sub(r"<[^>]+>", " ", t).strip()
        ep_m = re.search(r"\b(?:EP|Episode|E)\.?\s*(\d{1,4})\b", clean_t, re.I)
        if ep_m:
            ep_num = int(ep_m.group(1))
            if any(k in h.lower() for k in [
                "hubcloud", "fastdl", "nexdrive", "drive", "filebee", "gdflix",
                "pixeldrain", "dl.", "thenaukriadda", "fastdlserver", "vcloud",
                "gofile", "mixdrop", "streamwish", "vidhide", "streamtape", "dood"
            ]) or any(h.lower().endswith(ext) or f"{ext}?" in h.lower() for ext in (".mkv", ".mp4", ".m3u8", ".mpd")):
                if not any(existing_h == h for existing_h, _ in episodes.get(ep_num, [])):
                    episodes.setdefault(ep_num, []).append((h, clean_t))

    return episodes

def _resolve_hdhub4u_short_link(target_url, timeout=8.0):
    """
    Resolves greenmotors.club / greenmountmotors / intermediate shorteners
    used by HDhub4u and 4KHDHub to bypass mediator pages and extract destination hblinks URLs.
    """
    try:
        html = _http_get_text(target_url, timeout=timeout)
        m = re.search(r"s\('o','([A-Za-z0-9+/=]+)'", html)
        if not m:
            m = re.search(r"ck\('_wp_http_\d+','([^']+)'", html)
        if m:
            raw = m.group(1)
            d1 = base64.b64decode(raw).decode('utf-8', errors='ignore')
            d2 = base64.b64decode(d1).decode('utf-8', errors='ignore')
            d3 = codecs.decode(d2, 'rot_13')
            d4 = base64.b64decode(d3).decode('utf-8', errors='ignore')
            obj = json.loads(d4)
            o = obj.get("o") or obj.get("data")
            if o:
                dest = base64.b64decode(o).decode('utf-8', errors='ignore')
                return dest
    except Exception as e:
        logger.debug(f"HDhub4u short link resolve error for {target_url}: {e}")
    return None

def _extract_hblinks_sources(target_url, referer=None):
    """
    Extracts HubCloud, HubDrive, PixelDrain, and direct streaming links from an hblinks page.
    """
    sources = []
    try:
        html = _http_get_text(target_url, headers={"Referer": referer or target_url}, timeout=8.0)
        hc_links = re.findall(
            r'href\s*=\s*[\"\'](https?://[^\"\']*(?:hubcloud|hubdrive|hubcdn|gdflix|vcloud|nexdrive|fastdl|pixeldrain|dood|streamtape|streamwish|vidhide)[^\"\']*)[\"\']',
            html,
            re.IGNORECASE,
        )
        for h in hc_links:
            ext_res = extract_video_streams(h, referer=target_url)
            if ext_res:
                sources.extend(ext_res)
    except Exception as e:
        logger.debug(f"Hblinks extraction error for {target_url}: {e}")
    return sources

def _resolve_linkpilot_short_link(target_url, timeout=10.0):
    """
    Resolves LinkPilot shorteners (e.g. thenaukriadda.in/?sid=...) used by
    links.modpro.blog / MoviesMod to bypass intermediate hop pages to driveseed.
    """
    try:
        html = _http_get_text(target_url, timeout=timeout)
        m_http = re.search(r'name=[\"\']_lp_http[\"\']\s+value=[\"\']([^\"\']+)[\"\']', html)
        if not m_http:
            m_http = re.search(r'value=[\"\']([^\"\']+)[\"\']\s+name=[\"\']_lp_http[\"\']', html)
        if not m_http:
            return None
        parsed = urllib.parse.urlsplit(target_url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        post1_data = urllib.parse.urlencode({"_lp_http": m_http.group(1)}).encode("utf-8")
        req1 = urllib.request.Request(f"{base}/", data=post1_data, headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": target_url
        })
        with urllib.request.urlopen(req1, timeout=timeout, context=_SSL_CONTEXT) as resp1:
            html1 = resp1.read().decode("utf-8", errors="replace")

        inputs2 = dict(re.findall(r'<input\b[^>]*name=[\"\']([^\"\']+)[\"\'][^>]*value=[\"\']([^\"\']*)[\"\']', html1))
        act_m = re.search(r'<form\b[^>]*action=[\"\']([^\"\']+)[\"\']', html1)
        if not act_m or not inputs2:
            return None
        act_url = urllib.parse.urljoin(base, act_m.group(1))
        post2_data = urllib.parse.urlencode(inputs2).encode("utf-8")
        req2 = urllib.request.Request(act_url, data=post2_data, headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": f"{base}/"
        })
        with urllib.request.urlopen(req2, timeout=timeout, context=_SSL_CONTEXT) as resp2:
            html2 = resp2.read().decode("utf-8", errors="replace")

        cookie_m = re.search(r'sc\([\"\']([^\"\']+)[\"\'],\s*[\"\']([^\"\']+)[\"\']', html2)
        if not cookie_m:
            return None
        c_name, c_val = cookie_m.group(1), cookie_m.group(2)
        go_url = f"{base}/?lp_go={c_name}"
        req3 = urllib.request.Request(go_url, headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Cookie": f"{c_name}={c_val}",
            "Referer": act_url
        })
        with urllib.request.urlopen(req3, timeout=timeout, context=_SSL_CONTEXT) as resp3:
            html3 = resp3.read().decode("utf-8", errors="replace")

        dest_m = re.search(r'window\.location\.replace\([\"\']([^\"\']+)[\"\']', html3)
        if dest_m:
            dest = dest_m.group(1).replace(r"\/", "/")
            return dest
    except Exception as e:
        logger.debug(f"LinkPilot resolve error for {target_url}: {e}")
    return None

def _extract_driveseed_sources(target_url, referer=None):
    """
    Extracts high-speed direct Cloudflare R2 and CDN video streams from DriveSeed.
    """
    sources = []
    try:
        cur_url = target_url
        if "/r?" in cur_url or "key=" in cur_url:
            r_html = _http_get_text(cur_url, headers={"User-Agent": DEFAULT_USER_AGENT, "Referer": referer or ""}, timeout=6.0)
            m_redir = re.search(r'window\.location\.replace\([\"\']([^\"\']+)[\"\']', r_html)
            if m_redir:
                cur_url = urllib.parse.urljoin(cur_url, m_redir.group(1).replace(r"\/", "/"))

        file_html = _http_get_text(cur_url, headers={"User-Agent": DEFAULT_USER_AGENT, "Referer": target_url}, timeout=8.0)
        q_val = 720
        q_m = re.search(r"(\d{3,4})[pP]", file_html)
        if q_m:
            q_val = int(q_m.group(1))

        anchors = re.findall(r'<a\b[^>]*href=[\"\']([^\"\']+)[\"\'][^>]*>(.*?)</a>', file_html, re.I | re.DOTALL)
        for h, t in anchors:
            h_clean = h.strip()
            t_clean = re.sub(r"<[^>]+>", "", t).strip()
            t_upper = t_clean.upper()
            if any(k in t_upper for k in ("CLOUD DOWNLOAD", "INSTANT DOWNLOAD", "INSTANT DOWNLOAD V2", "DIRECT DOWNLOAD")):
                full_url = urllib.parse.urljoin(cur_url, h_clean)
                if full_url.startswith(("http://", "https://")):
                    sources.append({
                        "name": f"DriveSeed [{t_clean}]",
                        "url": full_url,
                        "quality": q_val,
                        "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": cur_url},
                        "is_hls": ".m3u8" in full_url,
                        "is_dash": False,
                    })
    except Exception as e:
        logger.debug(f"DriveSeed extract error for {target_url}: {e}")
    return sources

def extract_jwplayer_streams(script_or_html, source_name="Stream", main_url="", headers=None):
    if not script_or_html:
        return []
    req_headers = dict(headers or {})
    if main_url and "Referer" not in req_headers:
        req_headers["Referer"] = main_url
    if "User-Agent" not in req_headers:
        req_headers["User-Agent"] = DEFAULT_USER_AGENT

    streams = []
    seen = set()
    m3u8_matches = re.findall(r'[:=]\s*["\'](https?://[^"\'\s]+(?:\.m3u8|master\.txt)[^"\'\s]*)["\']', script_or_html)
    if not m3u8_matches:
        m3u8_matches = re.findall(r'["\'](https?://[^"\'\s]+(?:\.m3u8|master\.txt)[^"\'\s]*)["\']', script_or_html)
    for m3u8_url in m3u8_matches:
        c_url = m3u8_url.replace("\\/", "/")
        if c_url not in seen:
            seen.add(c_url)
            streams.append({
                "name": source_name,
                "url": c_url,
                "headers": req_headers,
                "is_hls": True,
                "is_dash": False,
            })
    file_matches = re.findall(r'["\']?file["\']?\s*:\s*["\'](https?://[^"\'\s]+)["\']', script_or_html)
    for f_url in file_matches:
        c_url = f_url.replace("\\/", "/")
        if c_url not in seen:
            seen.add(c_url)
            streams.append({
                "name": source_name,
                "url": c_url,
                "headers": req_headers,
                "is_hls": ".m3u8" in c_url or ".txt" in c_url,
                "is_dash": ".mpd" in c_url,
            })
    return streams

def extract_pixeldrain_stream(url):
    if not url:
        return []
    m = re.search(r"pixeldrain\.(?:com|dev)/u/([a-zA-Z0-9_-]+)", url)
    if not m:
        m = re.search(r"/api/file/([a-zA-Z0-9_-]+)", url)
    if m:
        file_id = m.group(1)
        return [{
            "name": "PixelDrain",
            "url": f"https://pixeldrain.com/api/file/{file_id}?download",
            "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": url},
            "is_hls": False,
            "is_dash": False,
        }]
    return []

def extract_doodstream(url):
    if not url:
        return []
    embed_url = re.sub(r"/d/([a-zA-Z0-9_-]+)", r"/e/\1", url)
    try:
        html = _http_get_text(embed_url, headers={"Referer": url}, timeout=7.0)
        m_md5 = re.search(r"/pass_md5/([^'\"]+)", html)
        if not m_md5:
            return []
        token = m_md5.group(1)
        parsed = urllib.parse.urlsplit(embed_url)
        md5_url = f"{parsed.scheme}://{parsed.netloc}/pass_md5/{token}"
        md5_resp = _http_get_text(md5_url, headers={"Referer": embed_url}, timeout=7.0).strip()
        if not md5_resp:
            return []
        rand_str = "".join(random.choices(string.ascii_letters + string.digits, k=10))
        return [{
            "name": "DoodStream",
            "url": f"{md5_resp}{rand_str}?token={token}",
            "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": embed_url},
            "is_hls": False,
            "is_dash": False,
        }]
    except Exception:
        return []

def extract_streamtape(url):
    if not url:
        return []
    try:
        html = _http_get_text(url, headers={"Referer": url}, timeout=7.0)
        parsed = urllib.parse.urlsplit(url)
        base = f"{parsed.scheme}://{parsed.netloc}"

        # Method 1: norobotlink JS concat pattern (current streamtape.to)
        # document.getElementById('norobotlink').innerHTML = '//streamtape.to/g' + ('xcdet_video?...').substring(1).substring(2)
        m = re.search(
            r"getElementById\([\"'](?:no)?robotlink[\"']\)\.innerHTML\s*=\s*[\"']([^\"']+)[\"']\s*\+\s*\([\"']([^\"']+)[\"']\)\.substring\((\d+)\)(?:\.substring\((\d+)\))?",
            html
        )
        if m:
            part1 = m.group(1)
            part2 = m.group(2)
            skip1 = int(m.group(3))
            skip2 = int(m.group(4)) if m.group(4) else 0
            path = part1 + part2[skip1:][skip2:]
            if path.startswith("//"):
                path = parsed.scheme + ":" + path
            elif not path.startswith("http"):
                path = base + path
            return [{"name": "StreamTape", "url": path,
                     "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": url},
                     "is_hls": False, "is_dash": False}]

        # Method 2: norobotlink div content (plain)
        m = re.search(r'id=["\']norobotlink["\'][^>]*>([^<]+)<', html)
        if m:
            path = m.group(1).strip()
            if path.startswith("//"):
                path = parsed.scheme + ":" + path
            elif not path.startswith("http"):
                path = base + path
            return [{"name": "StreamTape", "url": path,
                     "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": url},
                     "is_hls": False, "is_dash": False}]

        # Method 3: legacy videolink pattern
        m = re.search(r"getElementById\([\"']videolink[\"']\)\.innerHTML\s*=\s*[\"']([^\"']+)[\"']", html)
        if m:
            path = m.group(1)
            if not path.startswith("http"):
                path = base + path
            return [{"name": "StreamTape", "url": path,
                     "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": url},
                     "is_hls": False, "is_dash": False}]

        # Method 4: /stream/ path
        m = re.search(r"[\"']/stream/[\"']\s*\+\s*[\"']([^\"']+)[\"']", html)
        if m:
            path = f"/stream/{m.group(1)}"
            return [{"name": "StreamTape", "url": base + path,
                     "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": url},
                     "is_hls": False, "is_dash": False}]
    except Exception:
        pass
    return []

def extract_mixdrop(url):
    if not url:
        return []
    embed_url = re.sub(r"/(?:f|e)/([a-zA-Z0-9_-]+)", r"/e/\1", url)
    if "/e/" not in embed_url:
        m = re.search(r"/([a-zA-Z0-9_-]+)$", url)
        if m:
            embed_url = f"https://mixdrop.co/e/{m.group(1)}"
    try:
        html = _http_get_text(embed_url, headers={"Referer": url}, timeout=7.0)
        m = re.search(r'(?:wurl|vsurl)\s*=\s*["\'](https?:)?(//[^"\']+)["\']', html)
        if not m:
            for script in re.findall(r'<script\b[^>]*>(.*?)</script>', html, re.DOTALL):
                if "eval(function(p,a,c,k,e," in script:
                    unpacked = JsUnpacker(script).unpack()
                    m = re.search(r'(?:wurl|vsurl)\s*=\s*["\'](https?:)?(//[^"\']+)["\']', unpacked)
                    if m:
                        break
        if m:
            scheme = "https:" if not m.group(1) else m.group(1)
            stream_url = f"{scheme}{m.group(2)}"
            return [{
                "name": "MixDrop",
                "url": stream_url,
                "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": embed_url},
                "is_hls": False,
                "is_dash": False,
                "has_expiring_credentials": True,
                "created_at": time.time(),
            }]
    except Exception:
        pass
    return []

def extract_streamwish(url):
    if not url:
        return []
    try:
        html = _http_get_text(url, headers={"Referer": url}, timeout=7.0)
        return extract_jwplayer_streams(html, source_name="StreamWish", main_url=url)
    except Exception:
        return []

def extract_vidhide(url):
    if not url:
        return []
    try:
        html = _http_get_text(url, headers={"Referer": url}, timeout=7.0)
        return extract_jwplayer_streams(html, source_name="VidHide", main_url=url)
    except Exception:
        return []

def extract_filemoon(url):
    if not url:
        return []
    try:
        html = _http_get_text(url, headers={"Referer": url}, timeout=7.0)
        return extract_jwplayer_streams(html, source_name="FileMoon", main_url=url)
    except Exception:
        return []

def extract_fastream(url):
    if not url:
        return []
    try:
        html = _http_get_text(url, headers={"Referer": url}, timeout=7.0)
        return extract_jwplayer_streams(html, source_name="Fastream", main_url=url)
    except Exception:
        return []

def extract_gofile(url):
    if not url:
        return []
    m = re.search(r"gofile\.io/(?:d/|download/)?([a-zA-Z0-9_-]+)", url)
    if not m:
        return []
    content_id = m.group(1)
    try:
        tok_txt = _http_get_text("https://api.gofile.io/accounts", timeout=6.0)
        tok_data = json.loads(tok_txt)
        token = tok_data.get("data", {}).get("token")
        if not token:
            return []
        c_url = f"https://api.gofile.io/contents/{content_id}?wt=4fd6sg89d7s6"
        c_txt = _http_get_text(c_url, headers={"Authorization": f"Bearer {token}"}, timeout=8.0)
        c_data = json.loads(c_txt)
        files = c_data.get("data", {}).get("children", {})
        streams = []
        for file_info in files.values():
            link = file_info.get("link")
            name = file_info.get("name", "GoFile")
            if link:
                streams.append({
                    "name": f"GoFile ({name})",
                    "url": link,
                    "headers": {"User-Agent": DEFAULT_USER_AGENT, "Cookie": f"accountToken={token}"},
                    "is_hls": False,
                    "is_dash": False,
                })
        return streams
    except Exception:
        return []

def _decode_voe_config(page_html):
    """VOE's player settings: an obfuscated string in a JSON script tag."""
    for script in re.findall(r"<script[^>]*application/json[^>]*>(.*?)</script>", page_html or "", re.S | re.I):
        try:
            text = codecs.decode(json.loads(script)[0], "rot13")
            for junk in ("@$", "^^", "~@", "%?", "*~", "!!", "#&", "_"):
                text = text.replace(junk, "")
            text = base64.b64decode(text + "=" * (-len(text) % 4)).decode("latin-1")
            text = "".join(chr(ord(c) - 3) for c in text)[::-1]
            config = json.loads(base64.b64decode(text + "=" * (-len(text) % 4)))
            if isinstance(config, dict):
                return config
        except Exception:
            continue
    return {}

def extract_voe(url):
    if not url:
        return []
    try:
        html = _http_get_text(url, headers={"Referer": url}, timeout=7.0)
        m = re.search(r"window\.location\.href\s*=\s*['\"]([^'\"]+)['\"]", html)
        if m:
            url = m.group(1)
            html = _http_get_text(url, headers={"Referer": url}, timeout=7.0)
        source = _decode_voe_config(html).get("source")
        if source:
            return [{
                "name": "VOE",
                "url": source,
                "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": url},
                "is_hls": True,
                "is_dash": False,
            }]
        m_hls = re.search(r"['\"](?:hls|file)['\"]\s*:\s*['\"](https?://[^'\"]+master\.m3u8[^'\"]*)['\"]", html)
        if m_hls:
            return [{
                "name": "VOE",
                "url": m_hls.group(1),
                "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": url},
                "is_hls": True,
                "is_dash": False,
            }]
    except Exception:
        pass
    return []

def _extract_hubcdn_direct(hubcdn_url, referer=None):
    try:
        req = urllib.request.Request(hubcdn_url, headers={"User-Agent": DEFAULT_USER_AGENT, "Referer": referer or hubcdn_url})
        with urllib.request.urlopen(req, timeout=8.0) as r:
            html = r.read().decode("utf-8", errors="ignore")
        m = re.search(r'var\s+reurl\s*=\s*[\"\']([^\"\']+)[\"\']', html)
        if m and "?r=" in m.group(1):
            b64 = m.group(1).split("?r=")[1].split("&")[0]
            dec = base64.b64decode(b64).decode("utf-8", errors="ignore")
            if "link=" in dec:
                return dec.split("link=")[1].split("&")[0]
    except Exception:
        pass
    return None

def _resolve_hubcloud_redirect(url):
    try:
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        opener = urllib.request.build_opener(_NoRedirect)
        cur = url
        for _ in range(5):
            req = urllib.request.Request(cur, headers={"User-Agent": DEFAULT_USER_AGENT})
            try:
                res = opener.open(req, timeout=5.0)
                hx = res.headers.get("hx-redirect")
                if hx:
                    cur = urllib.parse.urljoin(cur, hx.strip())
                    continue
                break
            except urllib.error.HTTPError as e:
                hx = e.headers.get("hx-redirect")
                if hx:
                    cur = urllib.parse.urljoin(cur, hx.strip())
                    continue
                if e.code in (301, 302, 303, 307, 308):
                    loc = e.headers.get("Location")
                    if not loc:
                        break
                    cur = urllib.parse.urljoin(cur, loc.strip())
                    if "link=" in cur:
                        parsed = urllib.parse.urlparse(cur)
                        qs = urllib.parse.parse_qs(parsed.query)
                        if "link" in qs:
                            return qs["link"][0]
                else:
                    break
        return cur
    except Exception:
        return url

_HUBCLOUD_MIRRORS = ("hubcloud.one", "hubcloud.mov")


def _fetch_hubcloud_page(url, referer=None):
    """HubCloud rotates domains and old ones get ISP-blocked. Try the link's own
    host, then the current domain from the live domain list, then known mirrors."""
    parts = urllib.parse.urlsplit(url)
    hosts = [parts.netloc]
    current = get_dynamic_domain("hubcloud")
    if current:
        hosts.append(urllib.parse.urlsplit(current).netloc)
    hosts.extend(_HUBCLOUD_MIRRORS)
    for host in dict.fromkeys(h for h in hosts if h):
        candidate = urllib.parse.urlunsplit(parts._replace(netloc=host))
        try:
            html = _http_get_text(candidate, headers={"Referer": referer or candidate}, timeout=8.0)
        except Exception:
            continue
        if html and len(html) > 1000:  # some parked mirrors answer with a tiny stub
            return html, candidate
    return "", url


def _vcloud_next_url(page_html):
    """The link-list address on a V-Cloud page: var url = '...' or
    var url = atob(atob('...'))."""
    m = re.search(r"var\s+url\s*=\s*((?:atob\(\s*)*)['\"]([^'\"]+)['\"]", page_html or "")
    if not m:
        return ""
    value = m.group(2)
    try:
        for _ in range(m.group(1).count("atob")):
            value = base64.b64decode(value + "=" * (-len(value) % 4)).decode("utf-8")
    except Exception:
        return ""
    return value if value.startswith("http") else ""


def _extract_hubcloud_sources(url, referer=None, _depth=0):
    sources = []
    try:
        if any(k in url.lower() for k in ["nexdrive.", "fastdl.", "vcloud."]):
            html = _http_get_text(url, headers={"Referer": referer or url}, timeout=6.0)
            if "nexdrive." in url:
                m_fast = re.search(r'href=[\"\'](https?://fastdl\.[^\"\']+)[\"\']', html)
                if m_fast:
                    return _extract_hubcloud_sources(m_fast.group(1), referer=url, _depth=_depth)
                m_vcloud = re.search(r'href=[\"\'](https?://vcloud\.[^\"\']+)[\"\']', html)
                if m_vcloud and _depth < 2:
                    return _extract_hubcloud_sources(m_vcloud.group(1), referer=url, _depth=_depth + 1)
            m_link = re.search(r'link=(https?://[^\"\'\s;]+)', html)
            if m_link:
                sources.append({
                    "name": "Direct Google CDN",
                    "url": m_link.group(1),
                    "headers": {"User-Agent": DEFAULT_USER_AGENT},
                    "is_http": True,
                    "is_hls": False,
                    "is_dash": False,
                })
                return sources
            if "vcloud." in url.lower():
                next_url = _vcloud_next_url(html)
                if not next_url:
                    return []
                referer, url = url, next_url

        if "hubdrive." in url.lower():
            html = _http_get_text(url, headers={"Referer": referer or url}, timeout=8.0)
            m = re.search(r'<a[^>]+href=[\"\'](https?://hubcloud\.[^\"\']+)[\"\']', html)
            if m:
                url = m.group(1)
                referer = url
            else:
                return []

        if "hubcloud." in url.lower() and "hubcloud.php" not in url.lower():
            html, url = _fetch_hubcloud_page(url, referer)
            if not html:
                return []
            m = re.search(r'<a[^>]+id=[\"\']download[\"\'][^>]+href=[\"\']([^\"\']+)[\"\']', html, re.I)
            if not m:
                m = re.search(r'<a[^>]+href=[\"\']([^\"\']+)[\"\'][^>]+id=[\"\']download[\"\']', html, re.I)
            if not m:
                m = re.search(r'<a[^>]+href=[\"\'](https?://[^\"\']*hubcloud\.php[^\"\']*)[\"\']', html, re.I)
            if not m:
                m = re.search(r'<a[^>]+href=[\"\']([^\"\']*(?:/download/|/drive/|hubcloud\.php)[^\"\']*)[\"\']', html, re.I)
            if m:
                url = urllib.parse.urljoin(url, m.group(1).strip())
                referer = url
            else:
                return []

        html = _http_get_text(url, headers={"Referer": referer or url}, timeout=8.0)
        # The PixelDrain button holds a placeholder; a script sets the real link.
        m_pxl = re.search(r'var\s+pxl\s*=\s*[\"\'](https?://[^\"\']+)[\"\']', html)
        if m_pxl:
            html = re.sub(r'(<a[^>]+href=[\"\'])[^\"\']*([\"\'][^>]*id=[\"\']pxl-1[\"\'])',
                          lambda m: m.group(1) + m_pxl.group(1) + m.group(2), html)
        dl_matches = re.findall(r'<a[^>]+href=[\"\']([^\"\']+)[\"\'][^>]*>(.*?)</a>', html, re.DOTALL)
        for dl_href, dl_text in dl_matches:
            dl_clean = re.sub(r'<[^>]+>', '', dl_text).strip()
            dl_upper = dl_clean.upper()
            full_dl = urllib.parse.urljoin(url, dl_href.strip())

            if (
                "TELEGRAM" in dl_upper
                or "LOGIN" in dl_upper
                or any(bad in full_dl.lower() for bad in ("t.me/", "telegram.me/", "telegram.org/", "adminv2/add.php", "/login"))
            ):
                continue

            if "PIXELDRAIN" in dl_upper or "pixeldrain." in full_dl.lower():
                pd = extract_pixeldrain_stream(full_dl)
                if pd:
                    sources.extend(pd)
            elif "GOFILE" in dl_upper or "gofile." in full_dl.lower():
                gf = extract_gofile(full_dl)
                if gf:
                    sources.extend(gf)
            elif any(k in dl_upper for k in ["FAST CLOUD", "DOWNLOAD", "FSL", "DIRECT"]) or any(k in full_dl.lower() for k in ["/drive/", "/download/", "workers.dev"]):
                resolved = _resolve_hubcloud_redirect(full_dl)
                res_lower = resolved.lower() if resolved else ""
                # fuckingfast.net ("Buzz Server") is a web page behind a browser check.
                if not resolved or any(bad in res_lower for bad in ("t.me/", "telegram.me/", "pages.dev/", "fuckingfast.net/")):
                    continue
                if urllib.parse.urlsplit(resolved).path in ("", "/"):  # a site's home page
                    continue
                if re.match(r"https?://hubcloud\.[^/]+/(?:drive|video)/", res_lower):
                    # Another HubCloud file page, not a file.
                    if _depth < 2 and not res_lower.endswith("/admin"):
                        sources.extend(_extract_hubcloud_sources(resolved, referer=url, _depth=_depth + 1))
                    continue
                if "hubcdn." in res_lower:
                    direct = _extract_hubcdn_direct(resolved, referer=url)
                    if direct:
                        sources.append({
                            "name": f"HubCloud [{dl_clean or 'Direct'}]",
                            "url": direct,
                            "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": resolved},
                            "is_hls": ".m3u8" in direct,
                            "is_dash": False,
                        })
                elif "gofile." in res_lower:
                    gf = extract_gofile(resolved)
                    if gf:
                        sources.extend(gf)
                elif resolved.startswith(("http://", "https://")):
                    sources.append({
                        "name": f"HubCloud [{dl_clean or 'Server'}]",
                        "url": resolved,
                        "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": url},
                        "is_hls": ".m3u8" in resolved,
                        "is_dash": False,
                        "has_expiring_credentials": "googleusercontent.com" in res_lower,
                        "created_at": time.time() if "googleusercontent.com" in res_lower else None,
                    })
    except Exception:
        pass
    return sources

def _extract_multiup_mirrors(multiup_url, referer=None):
    if not multiup_url:
        return []
    clean_url = str(multiup_url).strip()
    sources = []
    try:
        html = _http_get_text(clean_url, headers={"Referer": referer or ""}, timeout=8.0)
        found_links = set(re.findall(r'href=[\"\'](https?://[^\"\']+)[\"\']', html, re.I))
        found_links |= set(re.findall(r'https?://(?:www\.)?(?:mixdrop|pixeldrain|streamtape|filelions|vidhide)[^\s\"\'<>]+', html, re.I))
        for mirror_link in found_links:
            lower_m = mirror_link.lower()
            if any(dom in lower_m for dom in ("mixdrop.", "mdy48tn97.com")):
                md = extract_mixdrop(mirror_link)
                if md: sources.extend(md)
            elif "pixeldrain." in lower_m:
                pd = extract_pixeldrain_stream(mirror_link)
                if pd: sources.extend(pd)
            elif any(dom in lower_m for dom in ("streamtape.", "watchadsontape.")):
                st = extract_streamtape(mirror_link)
                if st: sources.extend(st)
            elif any(dom in lower_m for dom in ("filelions.", "vidhide.")):
                vh = extract_vidhide(mirror_link)
                if vh: sources.extend(vh)
    except Exception:
        pass
    return sources

def _extract_gdflix_sources(url, referer=None):
    if not url:
        return []
    target_url = html_lib.unescape(str(url).strip())
    if "fastdlserver" in target_url or "dl." in target_url:
        try:
            loc = _resolve_short_link(target_url, timeout=5.0)
            if loc and loc != target_url:
                target_url = loc
        except Exception:
            pass

    candidate_urls = [target_url]
    try:
        parsed = urllib.parse.urlparse(target_url)
        dyn_host = get_dynamic_domain("gdflix", "https://new9.gdflix.io").rstrip("/")
        if parsed.netloc and dyn_host:
            alt_url = f"{dyn_host}{parsed.path}"
            if parsed.query: alt_url += f"?{parsed.query}"
            if alt_url != target_url: candidate_urls.append(alt_url)
    except Exception:
        pass

    html = ""
    for c_url in candidate_urls:
        try:
            html = _http_get_text(c_url, headers={"Referer": referer or ""}, timeout=8.0)
            if html:
                target_url = c_url
                break
        except Exception:
            pass
    if not html:
        return []

    sources = []
    q_val = 720
    q_m = re.search(r"(\d{3,4})[pP]", html)
    if q_m:
        q_val = int(q_m.group(1))

    anchors = re.findall(r'<a\b[^>]*href=["\']([^\"\']+)["\'][^>]*>(.*?)</a>', html, re.I | re.DOTALL)
    for link, text in anchors:
        link = html_lib.unescape(link.strip())
        t_clean = re.sub(r"<[^>]+>", "", text).strip()
        t_upper = t_clean.upper()

        if "PIXELDRA" in link.upper():
            pd = extract_pixeldrain_stream(link)
            for s in pd:
                s["quality"] = q_val
                s["name"] = "GDFlix [PixelDrain]"
                sources.append(s)
        elif any(k in t_upper for k in ("DIRECT DL", "DIRECT SERVER", "FSL V2", "CLOUD DOWNLOAD [R2]", "CLOUD DOWNLOAD")):
            m_param = re.search(r'[?&]url=([^&]+)', link)
            real_url = urllib.parse.unquote(m_param.group(1)) if m_param else link
            real_url = urllib.parse.urljoin(target_url, real_url)
            if real_url.startswith(("http://", "https://")):
                sources.append({
                    "name": f"GDFlix [{t_clean}]",
                    "url": real_url,
                    "quality": q_val,
                    "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": target_url},
                    "is_hls": ".m3u8" in real_url,
                    "is_dash": False,
                })
        elif "/cflare/" in link or "FAST CLOUD" in t_upper or "ZIPDISK" in t_upper:
            try:
                # /cflare/ paths must be resolved against the GDFlix domain, not fastdlserver
                _gd_base = target_url
                if "fastdlserver" in target_url or "dl.fastdl" in target_url:
                    try:
                        _parsed_gd = urllib.parse.urlparse(target_url)
                        _gd_dom = get_dynamic_domain("gdflix", "https://new10.gdflix.io").rstrip("/")
                        _gd_base = _gd_dom
                    except Exception:
                        pass
                # Also detect gdflix domain from already-fetched html
                _m_gd = re.search(r'href=["\']((https?://(?:new[0-9]+[.])?gdflix[.][^"\'/]+))', html, re.I)
                if _m_gd:
                    _gd_base = _m_gd.group(2).rstrip("/")
                cf_target = urllib.parse.urljoin(_gd_base, link) if link.startswith("/") else urllib.parse.urljoin(target_url, link)
                cf_html = _http_get_text(cf_target, headers={"Referer": target_url}, timeout=6.0)
                cf_anchors = re.findall(r'<a\b[^>]*href=["\']([^\"\']+)["\'][^>]*>(.*?)</a>', cf_html, re.I | re.DOTALL)
                for c_href, c_text in cf_anchors:
                    c_clean = re.sub(r"<[^>]+>", "", c_text).strip()
                    c_upper = c_clean.upper()
                    if any(k in c_upper for k in ("CLOUD RESUME", "QUICK DOWNLOAD", "DIRECT DOWNLOAD")) or any(k in c_href.lower() for k in ("workers.dev", "cloudpaglu", "r2.dev")):
                        full_cf = urllib.parse.urljoin(cf_target, c_href)
                        if full_cf.startswith(("http://", "https://")):
                            sources.append({
                                "name": f"GDFlix [{c_clean}]",
                                "url": full_cf,
                                "quality": q_val,
                                "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": cf_target},
                                "is_hls": ".m3u8" in full_cf,
                                "is_dash": False,
                            })
            except Exception:
                pass
    return sources

def _extract_multicloudlinks_sources(url, referer=None):
    if not url:
        return []
    clean_url = str(url).strip()
    sources = []
    try:
        watch_url = clean_url.replace("/view/", "/watch/") if "/view/" in clean_url else clean_url
        html = _http_get_text(watch_url, headers={"User-Agent": DEFAULT_USER_AGENT, "Referer": referer or ""}, timeout=8.0)
        m_stream = re.search(r'const\s+streamSrc\s*=\s*["\']([^"\']+)["\']', html)
        if m_stream:
            sources.append({
                "name": "MultiCloud [Direct Stream]",
                "url": m_stream.group(1),
                "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": watch_url},
                "is_hls": ".m3u8" in m_stream.group(1),
                "is_dash": False,
            })
        player_m = re.search(r'href=["\'](https?://[^"\']*multicloudlinks\.com/player\.php[^\'"]*)["\']', html)
        if player_m:
            try:
                p_html = _http_get_text(player_m.group(1), headers={"User-Agent": DEFAULT_USER_AGENT, "Referer": watch_url}, timeout=6.0)
                pm_stream = re.search(r'const\s+streamSrc\s*=\s*["\']([^"\']+)["\']', p_html)
                if pm_stream:
                    sources.append({
                        "name": "MultiCloud [Watch]",
                        "url": pm_stream.group(1),
                        "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": player_m.group(1)},
                        "is_hls": ".m3u8" in pm_stream.group(1),
                        "is_dash": False,
                    })
            except Exception:
                pass
        links = re.findall(r'<a\b[^>]*href=["\']([^\"\']+)["\'][^>]*>(.*?)</a>', html, re.I)
        for h, t in links:
            t_clean = re.sub(r'<[^>]+>', '', t).strip()
            if "pixeldra" in h.lower() or "pixeldrain" in t_clean.lower():
                pd = extract_video_streams(h, referer=watch_url)
                if pd: sources.extend(pd)
            elif "turbo download" in t_clean.lower() or "direct download" in t_clean.lower():
                sources.append({
                    "name": f"MultiCloud [{t_clean}]",
                    "url": h,
                    "headers": {"User-Agent": DEFAULT_USER_AGENT, "Referer": watch_url},
                    "is_hls": ".m3u8" in h,
                    "is_dash": False,
                })
    except Exception:
        pass
    return sources

_VIDEO_URL_RE = re.compile(r"\.(?:m3u8|mp4|mkv|webm)(?:[?#]|$)|/master\.txt", re.I)


def extract_packed_jw_host(url, name):
    """XFileSharing/JW Player hosts (SaveFiles, LPlayGo/LuluStream): the
    player setup sits in the page, sometimes inside p,a,c,k,e,d script."""
    if not url:
        return []
    try:
        html = _http_get_text(url, headers={"Referer": url}, timeout=8.0) or ""
        text = html
        for script in re.findall(r"<script[^>]*>(.*?)</script>", html, re.S | re.I):
            if "eval(function(p,a,c,k" in script:
                try:
                    text += "\n" + (JsUnpacker(script).unpack() or "")
                except Exception:
                    pass
        # Logos, thumbnails and subtitle files are also "file:" entries.
        return [s for s in extract_jwplayer_streams(text, source_name=name, main_url=url)
                if _VIDEO_URL_RE.search(s.get("url") or "")]
    except Exception:
        return []

def extract_video_streams(url, referer=None):
    if not url:
        return []
    u_lower = url.lower()
    if any(k in u_lower for k in ["hubcloud.", "hubdrive.", "nexdrive.", "fastdl.", "vcloud."]):
        return _extract_hubcloud_sources(url, referer=referer)
    if any(k in u_lower for k in ["gdflix.", "fastdlserver", "gdlink"]):
        return _extract_gdflix_sources(url, referer=referer)
    if "pixeldrain." in u_lower:
        return extract_pixeldrain_stream(url)
    if "dood." in u_lower or "doodstream." in u_lower:
        return extract_doodstream(url)
    if "streamtape." in u_lower:
        return extract_streamtape(url)
    if "mixdrop." in u_lower or "mdy48tn97.com" in u_lower:
        return extract_mixdrop(url)
    if "streamwish." in u_lower:
        return extract_streamwish(url)
    if "vidhide." in u_lower:
        return extract_vidhide(url)
    if "filemoon." in u_lower:
        return extract_filemoon(url)
    if "fastream." in u_lower:
        return extract_fastream(url)
    if "gofile.io" in u_lower:
        return extract_gofile(url)
    if "savefiles." in u_lower or "streamhls." in u_lower:
        return extract_packed_jw_host(url, "SaveFiles")
    if any(k in u_lower for k in ("lplaygo.", "lulustream.", "luluvdo.", "luplaylu.")):
        return extract_packed_jw_host(url, "LuluStream")
    if "voe.sx" in u_lower or "/e/" in u_lower and "voe" in u_lower:
        return extract_voe(url)
    if "multiup." in u_lower:
        return _extract_multiup_mirrors(url, referer=referer)
    if "multicloudlinks." in u_lower:
        return _extract_multicloudlinks_sources(url, referer=referer)
    if "hblinks." in u_lower:
        return _extract_hblinks_sources(url, referer=referer)
    if any(k in u_lower for k in ("greenmotors.", "greenmountmotors.")):
        dest = _resolve_hdhub4u_short_link(url)
        if dest:
            return extract_video_streams(dest, referer=referer)
    if "thenaukriadda" in u_lower:
        ds_url = _resolve_linkpilot_short_link(url)
        if ds_url:
            return _extract_driveseed_sources(ds_url, referer=url)
    if any(k in u_lower for k in ("driveseed.", "seedtg.")):
        return _extract_driveseed_sources(url, referer=referer)
    return []

def clean_media_title(title_text):
    """
    Cleans release tags, audio formats, codec info, language/movie suffixes,
    and site branding from catalog titles for clean UI display and accurate search.
    Returns (clean_title, year).
    """
    if not title_text:
        return "", ""
    text = html.unescape(str(title_text)).strip()
    text = re.sub(r"^(?:download|permanent link to|watch|stream|view)\s+", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(
        r"\s*[-~|@]\s*(?:bollyflix|hdhub4u|moviesmod|moviesdrive|vegamovies|dudefilms|zinkmovies|cinestream|katmoviehd|luxmovies|topmovies|extrapost|filmyfly|filmyzilla|desiremovies|mkvking|allmovieshub|rogmovies|toonstream).*$",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()
    year_match = re.search(r"\b((?:19|20)\d{2})\b", text)
    year = year_match.group(1) if year_match else ""

    split_match = re.split(
        r"\s*(?:\[[^\]]*\]|\{[^\}]*\}|\|.*$|\b(?:unrated|uncut|extended(?:\s+edition)?|director'?s\s+cut|theatrical(?:\s+cut)?|limited|proper|repack|remaster(?:ed)?|anniversary\s+edition|special\s+edition|blu[ .-]?ray|brrip|web[ .-]?dl|webrip|hdrip|hq-hdrip|dvdrip|hdtv|hdtc|hq-hdtc|ds4k|imax|predvd|hdcam|camrip|dvd|x26[45]|hevc|h26[45]|avc|esubs?|multi\s*subs?|atmos|eac3|dts|aac|ac3|(?:2160|1080|720|480)p|4k|dual\s*audio|multi\s*audio|full\s*movie|full\s*series|primevideo|netflix|amzn|disney\+?|hulu|zee5|sonyliv|hotstar|jiocinema|org|download)\b)",
        text,
        maxsplit=1,
        flags=re.IGNORECASE,
    )
    base = split_match[0].strip(" .-_:|~()[]{}")
    base = re.sub(r"[\s(\[]*(?:19|20)\d{2}[)\]]*.*$", "", base).strip(" .-_:|~()[]{}")
    clean = base
    while True:
        prev = clean
        clean = re.sub(
            r"[\s(\[]*(?:(?:19|20)\d{2}|Season\s*\d+(?:\s*[-–&,]\s*\d+)?|S\d{1,2}(?:\s*[-–&,]\s*S?\d{1,2})?|Complete\s*(?:Series)?|All\s*Episodes?|Episodes?\s*\d+(?:\s*[-–&,]\s*\d+)?)[)\]]*\s*$",
            "",
            clean,
            flags=re.IGNORECASE,
        ).strip(" .-_:|~()[]{}")
        clean = re.sub(
            r"[\s(\[]*(?:(?:hindi|tamil|telugu|malayalam|kannada|bengali|marathi|punjabi|gujarati|urdu|english|korean|japanese|chinese|spanish|french|german|russian|italian|south)\s+(?:movie|film|series|web\s*series|drama|dubbed)|dual\s*audio|multi\s*audio|dubbed|subbed)[)\]]*\s*$",
            "",
            clean,
            flags=re.IGNORECASE,
        ).strip(" .-_:|~()[]{}")
        if clean == prev:
            break
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean or base or text, year

def resolve_imdb_title_and_year(imdb_id, media_type="movie"):
    if not imdb_id or not str(imdb_id).startswith("tt"):
        return None, None
    mtype = "series" if media_type in ("series", "show", "tv") else "movie"
    url = f"https://v3-cinemeta.strem.io/meta/{mtype}/{imdb_id}.json"
    try:
        txt = _http_get_text(url, timeout=5.0)
        data = json.loads(txt).get("meta", {})
        title = data.get("name")
        year = str(data.get("year") or "")
        return title, year
    except Exception:
        return None, None

class BaseProvider:
    id = ""
    name = ""
    supported_types = ["movie", "series"]
    catalog_sections = []

    def search(self, query):
        return []

    def load(self, data_str):
        return {}

    def load_links(self, data_str, season=None, episode=None):
        return []

def execute_provider_catalog(provider, catalog_id="latest-movies", media_type="movie", genre=None, page=1, query=None, limit=50, year=None, extra_filters=None):
    try:
        items = []
        if query and hasattr(provider, "search"):
            items = provider.search(query.strip()) or []

        # 1. Custom get_catalog_items
        if not items and hasattr(provider, "get_catalog_items"):
            try:
                try:
                    items = provider.get_catalog_items(
                        catalog_id=catalog_id,
                        media_type=media_type,
                        genre=genre,
                        page=page,
                        query=query,
                        limit=limit,
                        year=year,
                        extra_filters=extra_filters,
                    ) or []
                except TypeError:
                    items = provider.get_catalog_items(
                        catalog_id=catalog_id,
                        media_type=media_type,
                        genre=genre,
                        page=page,
                        query=query,
                        limit=limit,
                    ) or []
            except Exception as e:
                logger.debug(f"Provider {getattr(provider, 'name', '')} get_catalog_items failed: {e}")
                items = []

        # 2. Fallback to get_main_page
        if not items and hasattr(provider, "get_main_page"):
            try:
                try:
                    all_sections = provider.get_main_page(page=page)
                except TypeError:
                    all_sections = provider.get_main_page()

                cat_sections = getattr(provider, "catalog_sections", ()) or ()
                section_meta = next((s for s in cat_sections if isinstance(s, dict) and s.get("id") == catalog_id), None)
                if not section_meta:
                    norm_cid = str(catalog_id or "").lower().replace("-", "_")
                    section_meta = next((s for s in cat_sections if isinstance(s, dict) and str(s.get("id", "")).lower().replace("-", "_") == norm_cid), None)

                wanted_section = ""
                if section_meta:
                    wanted_section = str(section_meta.get("section") or section_meta.get("name") or "").strip().lower()
                else:
                    wanted_section = str(catalog_id or "").strip().lower()

                for entry in (all_sections or []):
                    if isinstance(entry, (tuple, list)) and len(entry) >= 2:
                        s_name = str(entry[0] or "").strip().lower()
                        sec_items = entry[1]
                    elif isinstance(entry, dict):
                        s_name = str(entry.get("title") or entry.get("name") or "").strip().lower()
                        sec_items = entry.get("items") or entry.get("results") or []
                    else:
                        continue

                    if s_name == wanted_section or (wanted_section and (wanted_section in s_name or s_name in wanted_section)):
                        items = sec_items if isinstance(sec_items, list) else []
                        if s_name == wanted_section:
                            break

                if not items and all_sections and wanted_section in ("featured", "all", "popular", "home", "default", "main"):
                    first_entry = all_sections[0]
                    if isinstance(first_entry, (tuple, list)) and len(first_entry) >= 2 and isinstance(first_entry[1], list):
                        items = first_entry[1]
                    elif isinstance(first_entry, dict) and isinstance(first_entry.get("items") or first_entry.get("results"), list):
                        items = first_entry.get("items") or first_entry.get("results")
            except Exception as mp_err:
                logger.debug(f"get_main_page fallback failed for {getattr(provider, 'name', '')}: {mp_err}")

        # Client-side genre filtering if genre was requested
        g_clean = None
        if genre and str(genre).strip().lower() not in ("all", "all genres", "genre", "genres"):
            g_clean = str(genre).strip().lower()
            filtered = []
            for it in (items or []):
                if not isinstance(it, dict):
                    continue
                it_genres = [str(x).strip().lower() for x in (it.get("genres") or [])]
                it_name = str(it.get("name") or it.get("title") or "").lower()
                it_desc = str(it.get("description") or "").lower()
                if any(g_clean in g or g in g_clean for g in it_genres) or (g_clean in it_name) or (g_clean in it_desc):
                    filtered.append(it)
            if filtered:
                items = filtered
            elif hasattr(provider, "search"):
                try:
                    s_items = provider.search(g_clean) or []
                    items = s_items if s_items else []
                except Exception:
                    items = []
            else:
                items = []

        # Client-side year filtering if year was requested
        filter_year = year or (extra_filters.get("year") if isinstance(extra_filters, dict) else None)
        if filter_year and str(filter_year).strip().isdigit() and len(str(filter_year).strip()) == 4:
            y_clean = str(filter_year).strip()
            filtered = []
            for it in (items or []):
                if not isinstance(it, dict):
                    continue
                _, ext_y = clean_media_title(it.get("name") or it.get("title") or "")
                it_y = str(it.get("year") or ext_y or "")[:4]
                if it_y == y_clean:
                    filtered.append(it)
            if filtered:
                items = filtered
            elif not g_clean and hasattr(provider, "search"):
                try:
                    s_items = provider.search(y_clean) or []
                    items = [it for it in s_items if str(it.get("year") or "")[:4] == y_clean or y_clean in str(it.get("name") or "")]
                except Exception:
                    items = []
            else:
                items = []

        formatted = []
        for it in (items or []):
            if not isinstance(it, dict):
                continue
            raw_title = it.get("title") or it.get("name")
            if not raw_title:
                continue
            clean_title, extracted_year = clean_media_title(raw_title)
            final_title = clean_title or raw_title
            final_year = str(it.get("year") or extracted_year or "")
            item_id = it.get("data") or it.get("id") or f"{provider.name}:{final_title}"
            mtype = _normalize_stream_media_type(it.get("type")) or media_type or "movie"
            poster = it.get("poster_url") or it.get("medium_cover_image") or it.get("poster")
            it_genres = list(it.get("genres") or [])
            if g_clean and not any(g_clean in str(g).lower() for g in it_genres):
                it_genres.append(genre.strip().title())

            formatted.append({
                "id": str(item_id),
                "title": str(final_title),
                "year": final_year,
                "catalog_title": str(raw_title),
                "raw_title": str(raw_title),
                "original_title": str(raw_title),
                "medium_cover_image": poster or "",
                "background": it.get("background_url") or it.get("background") or "",
                "type": mtype,
                "genres": it_genres,
                "rating": str(it.get("rating") or ""),
            })
            if len(formatted) >= limit:
                break

        # Sort items if sort_by was specified in extra_filters or catalog_id
        sort_mode = None
        if isinstance(extra_filters, dict):
            sort_mode = extra_filters.get("sort_by") or extra_filters.get("sort")
        if not sort_mode and catalog_id:
            cid_lower = str(catalog_id).lower()
            if any(k in cid_lower for k in ("new", "latest", "recent", "date")):
                sort_mode = "recent"
            elif any(k in cid_lower for k in ("rating", "top-rated", "imdb", "featured")):
                sort_mode = "rating"
            elif any(k in cid_lower for k in ("popular", "trending", "top")):
                sort_mode = "popular"

        if formatted and sort_mode:
            sm = str(sort_mode).strip().lower()
            if "rating" in sm or "imdb" in sm:
                def _get_rating(it):
                    try:
                        return float(it.get("rating") or 0.0)
                    except (ValueError, TypeError):
                        return 0.0
                formatted.sort(key=_get_rating, reverse=True)
            elif "recent" in sm or "date" in sm or "year" in sm or "new" in sm:
                def _get_year(it):
                    try:
                        y = str(it.get("year") or "")[:4]
                        return int(y) if y.isdigit() else 0
                    except (ValueError, TypeError):
                        return 0
                formatted.sort(key=_get_year, reverse=True)
            elif "title" in sm or "name" in sm or "alpha" in sm or "a-z" in sm:
                formatted.sort(key=lambda it: str(it.get("title") or "").lower())

        return formatted
    except Exception as e:
        logger.debug(f"Catalog execution failed on {getattr(provider, 'name', '')}: {e}")
        return []

_TITLE_CUT_RE = re.compile(
    r"\b(?:s\d{1,2}(?:\s*e\d{1,3})?|season|seasons|complete|episode|ep\s*\d+|hindi|english|tamil|telugu|"
    r"malayalam|kannada|bengali|punjabi|marathi|gujarati|korean|japanese|chinese|dual\s*audio|multi\s*audio|"
    r"org|web(?:\s*-?\s*dl)?|webrip|bluray|hdrip|hdtc|hdcam|pre\s*hd|hq|\d{3,4}p|4k|uhd|x26[45]|hevc|esubs?)\b",
    re.I,
)


def _title_words(name):
    """Comparable title words: release tags, year, season and language markers removed."""
    clean, _year = clean_media_title(str(name or ""))
    text = re.sub(r"^\s*download\s+", "", clean or str(name or ""), flags=re.I)
    cut = _TITLE_CUT_RE.search(text)
    if cut:
        text = text[:cut.start()]
    text = re.sub(r"\((?:19|20)\d{2}\)|\b(?:19|20)\d{2}\s*$", " ", text).replace("&", " and ")
    return re.findall(r"[a-z0-9]+", text.lower().replace("'", "").replace("’", ""))


def _subtitle_prefix_ok(target_title, candidate_words):
    """True if candidate is the main title before a ':' / ' - ' subtitle ("Pushpa 2" for "Pushpa 2: The Rule")."""
    head = re.split(r"\s*[:–—]\s*|\s+-\s+", str(target_title or ""), maxsplit=1)[0]
    head_words = _title_words(head)
    return bool(head_words) and head_words == candidate_words and len(head_words) < len(_title_words(target_title))


def _candidate_seasons(name):
    """Seasons a release name says it contains, or None if it does not say."""
    text = str(name or "")
    seasons = set()
    for a, b in re.findall(r"season[s]?\s*(\d{1,2})\s*(?:[-–—&]|to)\s*(\d{1,2})", text, re.I):
        seasons.update(range(int(a), int(b) + 1))
    for a, b in re.findall(r"\bs(\d{1,2})\s*[-–—]\s*s?(\d{1,2})\b", text, re.I):
        seasons.update(range(int(a), int(b) + 1))
    seasons.update(int(x) for x in re.findall(r"season\s*(\d{1,2})\b", text, re.I))
    seasons.update(int(x) for x in re.findall(r"\bs(\d{1,2})(?:e\d{1,3})?\b", text, re.I))
    return seasons or None


def _stream_title_match(target_titles, candidate_name, requested_year=None, candidate_year=None,
                        media_type="movie", season=None):
    """Strict check that a search result is the requested title, not just similar text.

    Returns a score (higher is better) or None. Word-for-word equality is required:
    "Love" never matches "Love Aaj Kal", and "Love Aaj Kal" never matches "Love Aaj Kal 2".
    Movies must agree on the year (+-1) when both are known; a shortened title
    ("Pushpa 2" for "Pushpa 2: The Rule") is accepted only with a confirmed year.
    Series must contain the requested season when the name lists seasons.
    """
    cand_words = _title_words(candidate_name)
    if not cand_words:
        return None
    is_series = str(media_type or "").lower() in ("series", "tv", "show", "shows", "anime")
    years_known = bool(requested_year and candidate_year)
    year_ok = (not years_known) or abs(int(requested_year) - int(candidate_year)) <= 1
    if not is_series and not year_ok:
        return None
    if is_series and season is not None:
        seasons = _candidate_seasons(candidate_name)
        if seasons is not None and int(season) not in seasons:
            return None
    best = None
    for target in target_titles:
        if not target:
            continue
        if _title_words(target) == cand_words:
            score = 80 + (20 if years_known and year_ok else 0)
        elif not is_series and years_known and _subtitle_prefix_ok(target, cand_words):
            score = 60
        else:
            continue
        best = max(best or 0, score)
    return best


_ADULT_MARKERS_RE = re.compile(
    r"(?<![a-z0-9])(18\+|xxx|adult|porn\w*|erotic\w*|softcore|nude|nudity|ullu|hotshots?|primeshots|kooku|"
    r"nuefliks|hotx|besharams|triflicks|neonx|voovi|hot\s+web\s*series|uncut\s+(?:web\s*series|short\s*film))(?![a-z0-9])",
    re.I,
)


def _looks_adult(*texts):
    return any(_ADULT_MARKERS_RE.search(str(t or "").replace("-", " ").replace("_", " ")) for t in texts)


def _candidate_url(data):
    s = str(data or "")
    i = s.find("http")
    return s[i:].split("#")[0].strip() if i >= 0 else ""


def _verify_candidate_page(match_data, imdb_id, norm_type, target_titles, candidate_name,
                           requested_year=None, candidate_year=None, season=None):
    """Second, evidence-based check before a title-search result is used for streams.

    Only an IMDb ID can prove a title-search result is the requested film: the
    post must link the requested IMDb ID (collection pages listing several films
    are refused). Without an ID on the page, or without a requested IMDb ID, the
    result is never used; such sites only serve their own catalog cards.
    """
    url = _candidate_url(match_data)
    html = ""
    if url:
        try:
            html = _http_get_text(url, timeout=8.0) or ""
        except Exception:
            html = ""
    page_ids = set(re.findall(r"imdb\.com/title/(tt\d{7,9})", html))
    requested_tt = str(imdb_id) if imdb_id and str(imdb_id).startswith("tt") else ""
    if requested_tt and page_ids:
        return requested_tt in page_ids and len(page_ids) <= 2

    # No ID to compare: a title/year/season match is only a guess, and guesses have
    # put a different (even adult) film on screen. Refuse instead.
    return False


def execute_provider_streams(provider, imdb_id=None, media_type="movie", season=None, episode=None, title=None, year=None, tmdb_id=None, catalog_title=None, timeout=15.0):
    p_name = getattr(provider, "name", "Scraper")
    p_id = getattr(provider, "id", f"custom.{p_name.lower()}")

    # 1. Direct item/route resolution if imdb_id is this provider's data URL or ID
    target_data = None
    if imdb_id and isinstance(imdb_id, str):
        s_id = imdb_id.strip()
        p_prefix = p_name.lower().replace(" ", "").replace("provider", "")
        p_id_clean = p_id.lower().replace("custom.", "")
        if (
            s_id.startswith("http")
            or s_id.startswith("{")
            or f"{p_prefix}:" in s_id.lower()
            or f"{p_id_clean}:" in s_id.lower()
            or p_id.lower() in s_id.lower()
        ):
            target_data = s_id.split(":", 1)[1] if (":" in s_id and not s_id.startswith("http") and not s_id.startswith("{")) else s_id

    if target_data:
        norm_type = _normalize_stream_media_type(media_type) or "movie"
        # A. Try provider.load first (e.g. CastleTV, CNCVerse, etc. that have two-stage load)
        if hasattr(provider, "load") and hasattr(provider, "load_links"):
            try:
                loaded = provider.load(target_data)
                if loaded and isinstance(loaded, dict):
                    episodes = loaded.get("episodes") or []
                    target_ep_data = None
                    if norm_type == "series" and season is not None and episode is not None:
                        for ep in episodes:
                            if int(ep.get("season", 1)) == int(season) and int(ep.get("episode", 1)) == int(episode):
                                target_ep_data = ep.get("data")
                                break
                    if not target_ep_data and episodes:
                        target_ep_data = episodes[0].get("data")
                    if target_ep_data:
                        sources = provider.load_links(target_ep_data, season=season, episode=episode) or []
                        if sources:
                            out = []
                            for s in sources:
                                if not isinstance(s, dict) or not s.get("url"):
                                    continue
                                q = str(s.get("quality") or "720p")
                                s_name = s.get("name") or p_name
                                out.append({
                                    "name": s_name,
                                    "title": f"{s_name} {q}".strip(),
                                    "url": s["url"],
                                    "quality": q,
                                    "headers": s.get("headers") or {"User-Agent": DEFAULT_USER_AGENT},
                                    "is_hls": s.get("is_hls", ".m3u8" in s["url"]),
                                    "is_dash": s.get("is_dash", False),
                                    "subtitles": s.get("subtitles", []),
                                })
                            if out:
                                return out
            except Exception as e:
                logger.debug(f"Direct provider.load failed on {p_name}: {e}")

        # B. Try direct provider.load_links (WordPress scrapers: DudeFilms, Bollyflix, Vegamovies, etc.)
        if hasattr(provider, "load_links"):
            try:
                sources = provider.load_links(target_data, season=season, episode=episode) or []
                if sources:
                    out = []
                    for s in sources:
                        if not isinstance(s, dict) or not s.get("url"):
                            continue
                        q = str(s.get("quality") or "720p")
                        s_name = s.get("name") or p_name
                        out.append({
                            "name": s_name,
                            "title": f"{s_name} {q}".strip(),
                            "url": s["url"],
                            "quality": q,
                            "headers": s.get("headers") or {"User-Agent": DEFAULT_USER_AGENT},
                            "is_hls": s.get("is_hls", ".m3u8" in s["url"]),
                            "is_dash": s.get("is_dash", False),
                            "subtitles": s.get("subtitles", []),
                        })
                    if out:
                        return out
            except Exception as e:
                logger.debug(f"Direct link resolution failed on {p_name}: {e}")

    # Catalog plugins serve ONLY their own catalog cards. Searching this site by
    # title for any other film is never done: that is how unrelated (even adult)
    # films got matched. Other films get streams from ID-based plugins/torrents.
    if not target_data:
        return []

    # 2. Resolve title from Cinemeta or URL slug if missing
    if not title and imdb_id and str(imdb_id).startswith("tt"):
        r_title, r_year = resolve_imdb_title_and_year(imdb_id, media_type)
        if r_title:
            title = r_title
            if not year and r_year:
                year = r_year

    if not title and imdb_id and ("http://" in str(imdb_id) or "https://" in str(imdb_id)):
        url_part = str(imdb_id).split(":", 1)[1] if (":" in str(imdb_id) and not str(imdb_id).startswith("http")) else str(imdb_id)
        path = urllib.parse.urlparse(url_part).path.strip("/")
        slug = path.split("/")[-1] if "/" in path else path
        if slug:
            extracted_t, extracted_y = clean_media_title(slug.replace("-", " ").replace("_", " "))
            if extracted_t:
                title = extracted_t
                if not year and extracted_y:
                    year = extracted_y

    if not title:
        return []

    # Clean the title of release groups, audio/codec tags, and branding
    clean_title, extracted_year = clean_media_title(title)
    search_title = clean_title or title
    if not year and extracted_year:
        year = extracted_year

    norm_type = _normalize_stream_media_type(media_type) or "movie"
    requested_year = _extract_media_year(year, search_title)

    # 3. Title-based get_streams_for_media cannot prove which film it found (no IDs),
    #    so it is never used for other items: only this provider's own catalog cards.
    if target_data and hasattr(provider, "get_streams_for_media"):
        try:
            direct_sources = provider.get_streams_for_media(
                title=search_title,
                media_type=norm_type,
                year=year,
                season=season,
                episode=episode,
                imdb_id=imdb_id,
            )
            if direct_sources:
                out = []
                for s in direct_sources:
                    out.append({
                        "name": s.get("name") or p_name,
                        "title": s.get("title") or s.get("name") or "Stream",
                        "url": s.get("url"),
                        "magnet": s.get("magnet"),
                        "infoHash": s.get("infoHash") or s.get("info_hash"),
                        "fileIdx": s.get("fileIdx") or s.get("file_idx"),
                        "quality": str(s.get("quality") or "1080p"),
                        "headers": s.get("headers") or {},
                        "is_hls": s.get("is_hls", False),
                        "is_dash": s.get("is_dash", False),
                        "seeders": s.get("seeders", s.get("seeds", 0)),
                        "size": s.get("size"),
                    })
                return out
        except Exception:
            pass

    if not hasattr(provider, "search") or not hasattr(provider, "load") or not hasattr(provider, "load_links"):
        return []

    queries = [search_title]
    if requested_year:
        queries.append(f"{search_title} {requested_year}")
    if norm_type == "series" and season is not None and episode is not None:
        try:
            queries.append(f"{search_title} S{int(season):02d}E{int(episode):02d}")
        except Exception:
            pass
    if title != search_title:
        queries.append(title)

    attempted_data = set()
    found_streams = []

    for query in dict.fromkeys(queries):
        try:
            search_items = provider.search(query) or []
        except Exception:
            continue
        if not search_items:
            continue

        scored = []
        for order, item in enumerate(search_items):
            if not isinstance(item, dict) or not item.get("data"):
                continue
            data_key = str(item["data"])
            if data_key in attempted_data:
                continue
            candidate_name = str(item.get("name") or "").strip()
            candidate_year = _extract_media_year(item.get("year"), candidate_name)

            if imdb_id and str(imdb_id).startswith("tt") and str(imdb_id) in data_key:
                score = 200  # the result carries the requested IMDb ID itself
            else:
                # Title text alone is not proof: require the exact title (and year
                # for movies / season for series), never a similar or longer title.
                score = _stream_title_match(
                    (search_title, title, catalog_title),
                    candidate_name,
                    requested_year=requested_year,
                    candidate_year=candidate_year,
                    media_type=norm_type,
                    season=season,
                )
                if score is None:
                    continue
            scored.append((score, order, item))

        scored.sort(key=lambda c: (-c[0], c[1]))
        matches = [it for _, _, it in scored[:3]]

        for match in matches:
            match_data = str(match.get("data") or "")
            if not match_data or match_data in attempted_data:
                continue
            attempted_data.add(match_data)
            match_name = str(match.get("name") or "")
            if not _verify_candidate_page(
                match_data, imdb_id, norm_type, (search_title, title, catalog_title), match_name,
                requested_year=requested_year,
                candidate_year=_extract_media_year(match.get("year"), match_name),
                season=season,
            ):
                continue

            try:
                loaded = provider.load(match_data)
            except Exception:
                continue
            if not isinstance(loaded, dict):
                continue

            link_data = match_data
            if norm_type == "series":
                episodes = loaded.get("episodes") or []
                for ep in episodes:
                    ep_s = ep.get("season")
                    ep_e = ep.get("episode")
                    req_s = int(season) if season is not None else 1
                    req_e = int(episode) if episode is not None else 1
                    if (ep_s in (req_s, None) or req_s == 1) and ep_e == req_e:
                        link_data = ep.get("data") or match_data
                        break
            else:
                link_data = loaded.get("data") or match_data

            try:
                sources = provider.load_links(link_data, season=season, episode=episode) or []
            except Exception:
                sources = []

            for s in sources:
                if not isinstance(s, dict) or not s.get("url"):
                    continue
                q = str(s.get("quality") or "720p")
                s_name = s.get("name") or p_name
                found_streams.append({
                    "name": s_name,
                    "title": f"{s_name} {q}".strip(),
                    "url": s["url"],
                    "quality": q,
                    "headers": s.get("headers") or {"User-Agent": DEFAULT_USER_AGENT},
                    "is_hls": s.get("is_hls", ".m3u8" in s["url"]),
                    "is_dash": s.get("is_dash", False),
                    "subtitles": s.get("subtitles", []),
                })

            if found_streams:
                return found_streams

    return found_streams

# --- End bundled helpers ---


class Scraper:
    id = "custom.bollyflix"
    name = "BollyFlix"
    version = "1.0.1"
    description = "Bollywood, Hollywood, Dual Audio, and web series from Bollyflix."
    author = "PopcornBox Community"
    media_types = ["movie", "series"]
    capabilities = ["stream", "catalog"]


    def __init__(self):
        self._provider = BollyflixProvider()
        self.catalog_sections = [dict(sec) for sec in self._provider.catalog_sections]

    def get_catalog_items(self, catalog_id=None, media_type="movie", genre=None, page=1, query=None, limit=50, year=None, extra_filters=None, **kwargs):
        items = self._provider.get_catalog_items(
            catalog_id=catalog_id, media_type=media_type, genre=genre, page=page, query=query,
            limit=limit, year=year, extra_filters=extra_filters,
        )
        provider_name = self._provider.name

        class _Listing:
            # Hands the already-filtered site listing to the formatter without
            # its search/main-page fallbacks, so empty stays empty.
            name = provider_name

            def get_catalog_items(self, **_kw):
                return items

        return execute_provider_catalog(
            _Listing(), catalog_id=catalog_id, media_type=media_type, genre=genre, page=page,
            query=None, limit=limit, year=year, extra_filters=extra_filters,
        )

    def get_streams(self, imdb_id, media_type="movie", season=None, episode=None, title=None, year=None, tmdb_id=None, **kwargs):
        return execute_provider_streams(
            self._provider,
            imdb_id=imdb_id,
            media_type=media_type,
            season=season,
            episode=episode,
            title=title,
            year=year,
            tmdb_id=tmdb_id,
            **kwargs,
        )


class BollyflixProvider(BaseProvider):
    id = "https://raw.githubusercontent.com/SaurabhKaperwan/CSX/builds/CS.json#Bollyflix"
    name = "Bollyflix"
    supported_types = ["movie", "series", "tv", "other"]


    DEFAULT_BASE = "https://bollyflix.church"

    def _get_base_url(self):
        return get_dynamic_domain("bollyflix", self.DEFAULT_BASE)

    def _parse_articles(self, page_html, base=None, genre=None):
        if not base:
            base = self._get_base_url().rstrip("/")
        items = []
        seen = set()
        articles = re.findall(r"<article[^>]*>.*?</article>", page_html, re.DOTALL | re.IGNORECASE)
        for art in articles:
            link_m = re.search(r'<a\b[^>]*href=["\']([^"\']+)["\']', art, re.I)
            if not link_m:
                continue
            href = urllib.parse.urljoin(f"{base}/", html_lib.unescape(link_m.group(1)).strip())
            if href in seen:
                continue

            img_m = re.search(r'<img\b[^>]*>', art, re.I)
            img_tag = img_m.group(0) if img_m else ""
            poster = None
            for attr in ("data-src", "data-lazy-src", "data-original", "src"):
                pm = re.search(rf'\b{attr}\s*=\s*["\']([^"\']+)["\']', img_tag, re.I)
                if pm and not pm.group(1).startswith("data:"):
                    poster = html_lib.unescape(pm.group(1)).strip()
                    break

            t_candidates = []
            h_m = re.search(r'<h[1-6]\b[^>]*>(.*?)</h[1-6]>', art, re.I | re.DOTALL)
            if h_m:
                t_candidates.append(h_m.group(1))
            t_m = re.search(r'<a\b[^>]*title=["\']([^"\']+)["\']', art, re.I)
            if t_m:
                t_candidates.append(t_m.group(1))
            if img_m:
                alt_m = re.search(r'\balt=["\']([^"\']+)["\']', img_tag, re.I)
                if alt_m:
                    t_candidates.append(alt_m.group(1))

            title = ""
            for cand in t_candidates:
                c = html_lib.unescape(re.sub(r'<[^>]+>', ' ', cand)).strip()
                c = re.sub(r'^Download\s+', '', c, flags=re.I).strip(' .-|\t\r\n')
                c = re.sub(r'\s+', ' ', c)
                if c:
                    title = c
                    break
            if not title:
                continue
            seen.add(href)
            y_m = re.search(r"\b((?:19|20)\d{2})\b", title)
            year = int(y_m.group(1)) if y_m else None
            is_series = bool(re.search(r"\bseason\b|\bseries\b|\bS\d{1,2}(?:E\d{1,2})?\b", title, re.I))
            items.append({
                "provider_id": self.id,
                "data": f"bollyflix:{href}",
                "name": title,
                "type": CloudStreamTvType.TvSeries if is_series else CloudStreamTvType.Movie,
                "poster_url": poster,
                "background_url": poster,
                "description": title,
                "year": year,
                "genres": [genre] if genre else [],
            })
        return items


    def get_main_page(self, page=1, path="/"):
        base = self._get_base_url().rstrip("/")
        page_url = self._catalog_url(base, path, page)
        try:
            page_html = _http_get_text(page_url, timeout=8.0)
        except Exception as e:
            logger.debug(f"Bollyflix catalog page {page} failed: {e}")
            return []

        items = self._parse_articles(page_html, base=base)
        movies = [it for it in items if it.get("type") != CloudStreamTvType.TvSeries]
        series = [it for it in items if it.get("type") == CloudStreamTvType.TvSeries]

        sections = []
        if movies:
            sections.append(("Latest Movies", movies))
        if series:
            sections.append(("Latest Series", series))
        return sections

    def search(self, query):
        if not query or not query.strip():
            return []
        base = self._get_base_url().rstrip("/")
        encoded = urllib.parse.quote(query.strip())
        url = f"{base}/?s={encoded}"
        try:
            html = _http_get_text(url, timeout=8.0)
            return self._parse_articles(html, base=base)
        except Exception as e:
            logger.debug(f"Bollyflix search failed: {e}")
            return []

    def load(self, data_str):
        href = data_str.split("bollyflix:")[-1].strip()
        if "#" in href:
            href = href.split("#")[0].strip()
        try:
            html = _http_get_text(href, timeout=8.0)
            t_match = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.DOTALL)
            title = re.sub(r"<[^>]+>", "", t_match.group(1)).strip() if t_match else "Bollyflix Movie"
            img_match = re.search(r"<img[^>]+(?:src|data-src)=[\"\']([^\"\']+)[\"\'][^>]*class=[\"\'][^\"\']*wp-post-image", html, re.I)
            if not img_match:
                img_match = re.search(r"<meta\s+property=[\"']og:image[\"']\s+content=[\"']([^\"']+)[\"']", html, re.I)
            poster = html_lib.unescape(img_match.group(1)).strip() if img_match else None
        except Exception:
            title = "Bollyflix Movie"
            poster = None
            html = ""

        is_series = is_cloudstream_series(title, href)
        episodes = []
        if is_series and html:
            s_match = re.search(r"\bseason\s*(\d{1,2})\b|\bS(\d{1,2})\b", f"{title} {href}", re.I)
            season_num = int(s_match.group(1) or s_match.group(2)) if s_match else 1
            archive_links = re.findall(r'<a[^>]+href=["\'](https?://[^"\']*(?:fxlinks|linksmod|elinks)[^"\']*)["\']', html)
            archive_eps = {}
            if archive_links:
                try:
                    m_req = urllib.request.Request(archive_links[0], headers={
                        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                        "Referer": href
                    })
                    with urllib.request.urlopen(m_req, timeout=5.0) as mr:
                        m_html = mr.read().decode("utf-8", errors="ignore")
                    archive_eps = parse_archive_episodes(m_html)
                except Exception as e:
                    logger.debug(f"Bollyflix archive episode parse error: {e}")

            if archive_eps:
                ep_numbers = sorted(list(archive_eps.keys()))
            else:
                ep_match = re.search(r"(?:Ep|Episode)\.?\s*(\d+)", title, re.I)
                max_ep = int(ep_match.group(1)) if ep_match else 1
                ep_numbers = list(range(1, max(1, max_ep) + 1))

            for ep_num in ep_numbers:
                episodes.append({
                    "name": f"Episode {ep_num}",
                    "season": season_num,
                    "episode": ep_num,
                    "data": f"bollyflix:{href}#s={season_num}&e={ep_num}",
                    "poster_url": poster,
                    "description": f"Season {season_num} Episode {ep_num}",
                })

        return {
            "provider_id": self.id,
            "data": data_str,
            "name": title,
            "type": CloudStreamTvType.TvSeries if is_series else CloudStreamTvType.Movie,
            "poster_url": poster,
            "background_url": poster,
            "description": title,
            "year": None,
            "rating_percent": None,
            "tags": ["Bollyflix"],
            "episodes": episodes,
        }

    def load_links(self, data_str, season=None, episode=None):
        href = data_str.split("bollyflix:")[-1].strip()
        target_season = int(season) if season is not None else None
        target_episode = int(episode) if episode is not None else None
        if "#" in href:
            base_href, fragment = href.split("#", 1)
            href = base_href.strip()
            s_m = re.search(r"\bs=(\d+)", fragment)
            e_m = re.search(r"\be=(\d+)", fragment)
            if s_m and target_season is None: target_season = int(s_m.group(1))
            if e_m and target_episode is None: target_episode = int(e_m.group(1))

        try:
            page_html = _http_get_text(href, timeout=8.0)
            sources = []

            sections = []
            heading_matches = list(re.finditer(r'<h[1-6][^>]*>(.*?)</h[1-6]>', page_html, re.I | re.DOTALL))
            for i, h_match in enumerate(heading_matches):
                h_text = re.sub(r'<[^>]+>', ' ', h_match.group(1)).strip()
                h_start = h_match.end()
                h_end = heading_matches[i + 1].start() if i + 1 < len(heading_matches) else len(page_html)
                chunk = page_html[h_start:h_end]
                sections.append((h_text, chunk))

            if not sections:
                sections = [("", page_html)]

            locker_tasks = []
            other_tasks = []

            for h_text, chunk in sections:
                quality_str = ""
                for q in ("2160p", "1080p", "720p", "480p"):
                    if q in h_text.lower():
                        quality_str = q
                        break

                chunk_links = re.findall(r'<a\b[^>]*href=["\']([^\"\']+)["\'][^>]*>(.*?)</a>', chunk, re.I | re.DOTALL)
                for target_url, text in chunk_links:
                    target_url = html_lib.unescape(target_url.strip())
                    clean_text = re.sub(r'<[^>]+>', '', text).strip()
                    lower_target = target_url.lower()

                    if any(bad in lower_target for bad in (
                        "/movies-by-quality/", "/movies-by-size/", "/category/",
                        "/how-to-download/", "/join/", "1xbetflix", "t.me", "telegram"
                    )):
                        continue

                    item_quality = quality_str
                    if not item_quality:
                        for q in ("2160p", "1080p", "720p", "480p"):
                            if q in clean_text.lower() or q in lower_target:
                                item_quality = q
                                break
                    q_num = int(re.sub(r"\D", "", item_quality)) if re.sub(r"\D", "", item_quality).isdigit() else 720

                    if "linksmod." in lower_target and "/view/" in lower_target:
                        locker_tasks.append((target_url, item_quality, q_num))
                    elif any(k in lower_target for k in ("fastdlserver", "gdflix", "gdlink")):
                        other_tasks.append(("gdflix", target_url, item_quality, q_num))
                    elif "fxlinks." in lower_target or "/elinks/" in lower_target:
                        if target_episode is not None:
                            other_tasks.append(("fxlinks", target_url, item_quality, q_num))
                    elif "hubcloud." in lower_target:
                        other_tasks.append(("hubcloud", target_url, item_quality, q_num))

            def _resolve_bollyflix_locker(task):
                t_url, it_qual, q_val = task
                res = []
                try:
                    l_html = _http_get_text(t_url, headers={"User-Agent": DEFAULT_USER_AGENT, "Referer": href}, timeout=6.0)
                    sub_links = set(re.findall(r'<a[^>]+href=[\"\'](https?://[^\"\']+)[\"\']', l_html, re.I))
                    sub_links |= set(re.findall(r'https?://(?:www\.)?(?:mixdrop|pixeldrain|streamtape|filelions|vidhide|gofile|fastdlserver|gdflix)[^\s\"\'<>]+', l_html, re.I))
                    for sub_h in sub_links:
                        sub_h = html_lib.unescape(sub_h)
                        extracted = extract_video_streams(sub_h, referer=t_url)
                        for s in extracted:
                            res.append({
                                "name": f"BollyFlix {it_qual} ({s.get('name')})".strip(),
                                "url": s["url"],
                                "quality": q_val,
                                "headers": s.get("headers") or {"User-Agent": DEFAULT_USER_AGENT},
                                "is_hls": s.get("is_hls", False),
                                "is_dash": False,
                                "has_expiring_credentials": s.get("has_expiring_credentials", False),
                                "created_at": s.get("created_at"),
                            })
                except Exception as e:
                    logger.debug(f"Bollyflix locker resolution failed for {t_url}: {e}")
                return res

            def _resolve_bollyflix_other(task):
                kind, t_url, it_qual, q_val = task
                res = []
                try:
                    if kind == "gdflix":
                        gd_sources = _extract_gdflix_sources(t_url, referer=href)
                        for s in gd_sources:
                            res.append({
                                "name": f"BollyFlix {it_qual} ({s.get('name')})".strip(),
                                "url": s["url"],
                                "quality": q_val,
                                "headers": s.get("headers") or {"User-Agent": DEFAULT_USER_AGENT},
                                "is_hls": s.get("is_hls", False),
                                "is_dash": False,
                                "has_expiring_credentials": s.get("has_expiring_credentials", False),
                                "created_at": s.get("created_at"),
                            })
                    elif kind == "hubcloud":
                        hc_sources = _extract_hubcloud_sources(t_url, referer=href)
                        for hs in hc_sources:
                            res.append({
                                "name": f"BollyFlix {it_qual} ({hs.get('name')})".strip(),
                                "url": hs.get("url"),
                                "quality": q_val,
                                "headers": hs.get("headers") or {"User-Agent": DEFAULT_USER_AGENT},
                                "is_hls": ".m3u8" in hs.get("url", ""),
                                "is_dash": False,
                            })
                    elif kind == "fxlinks" and target_episode is not None:
                        l_html = _http_get_text(t_url, headers={"User-Agent": DEFAULT_USER_AGENT, "Referer": href}, timeout=6.0)
                        arc_eps = parse_archive_episodes(l_html)
                        ep_urls = arc_eps.get(target_episode, [])
                        for ep_target_url, _ in ep_urls:
                            ep_pfx = f" S{target_season}E{target_episode}" if target_season and target_episode else ""
                            extracted = extract_video_streams(ep_target_url, referer=t_url)
                            if not extracted and any(k in ep_target_url.lower() for k in ("fastdlserver", "gdflix", "gdlink")):
                                extracted = _extract_gdflix_sources(ep_target_url, referer=t_url)
                            for es in extracted:
                                res.append({
                                    "name": f"BollyFlix{ep_pfx} {it_qual} ({es.get('name')})".strip(),
                                    "url": es["url"],
                                    "quality": q_val,
                                    "headers": es.get("headers") or {"User-Agent": DEFAULT_USER_AGENT},
                                    "is_hls": es.get("is_hls", False),
                                    "is_dash": False,
                                    "has_expiring_credentials": es.get("has_expiring_credentials", False),
                                    "created_at": es.get("created_at"),
                                })
                except Exception as e:
                    logger.debug(f"Bollyflix other resolution failed for {t_url}: {e}")
                return res

            all_tasks = [(0, t) for t in locker_tasks] + [(1, t) for t in other_tasks]
            if all_tasks:
                max_w = min(len(all_tasks), 8)
                with ThreadPoolExecutor(max_workers=max_w) as ex:
                    futures = [
                        ex.submit(_resolve_bollyflix_locker, t) if t_type == 0 else ex.submit(_resolve_bollyflix_other, t)
                        for t_type, t in all_tasks
                    ]
                    for f in futures:
                        try:
                            res_items = f.result(timeout=10.0)
                            if res_items:
                                sources.extend(res_items)
                        except Exception as e:
                            logger.debug(f"Bollyflix future error: {e}")

            if sources:
                deduped = []
                seen_paths = set()
                for s in sources:
                    u = str(s.get("url") or "").strip()
                    canon = (u.split("?", 1)[0].rstrip("/").lower(), s.get("quality"))
                    if u and canon not in seen_paths:
                        seen_paths.add(canon)
                        deduped.append(s)
                return deduped
        except Exception as e:
            logger.debug(f"Bollyflix load_links failed: {e}")
        return []

    # ---- Catalog map, mirrored from the site's navigation menu ----
    # Section: (id, name, type, site path, filter group or None, is_adult).
    # A section with a filter group offers that group's genre / year pages.
    CATALOG_SECTIONS = (
        ('latest-movies', 'All Movies', 'movie', '/movies/', 'all', False),
        ('bollywood', 'Bollywood', 'movie', '/movies/bollywood/', None, False),
        ('hollywood', 'Hollywood', 'movie', '/movies/hollywood/', None, False),
        ('south-hindi', 'South Hindi Dubbed', 'movie', '/movies/south-hindi-dubbed/', None, False),
        ('dual-audio', 'Dual Audio', 'movie', '/movies/dual-audio-movies/', None, False),
        ('hindi-dubbed', 'Hindi Dubbed', 'movie', '/movies/hindi-dubbed-movies-480p-720p/', None, False),
        ('multi-audio', 'Multi Audio', 'movie', '/movies/multi-audio/', None, False),
        ('punjabi', 'Punjabi', 'movie', '/movies/punjabi/', None, False),
        ('bengali', 'Bengali', 'movie', '/movies/bengali/', None, False),
        ('adult-movies', 'Adult Movies', 'movie', '/adult-movies/', None, True),
        ('quality-480p', '480p Movies', 'movie', '/movies-by-quality/480p-movies/', None, False),
        ('quality-720p', '720p Movies', 'movie', '/movies-by-quality/720p-movies/', None, False),
        ('quality-1080p', '1080p Movies', 'movie', '/movies-by-quality/1080p-movies/', None, False),
        ('size-300mb', '300MB Movies', 'movie', '/movies-by-size/300mb-movies/', None, False),
        ('size-500mb', '500MB Movies', 'movie', '/movies-by-size/500mb-movies/', None, False),
        ('size-700mb', '700MB Movies', 'movie', '/movies-by-size/700mb-movies/', None, False),
        ('size-900mb', '900MB Movies', 'movie', '/movies-by-size/900mb-movies/', None, False),
        ('size-1gb', '1GB Movies', 'movie', '/movies-by-size/1gb-movies/', None, False),
        ('latest-series', 'All Web Series', 'series', '/web-series/', None, False),
        ('netflix', 'Netflix', 'series', '/web-series/netflix/', None, False),
        ('amazon-prime', 'Amazon Prime Video', 'series', '/web-series/amazon-prime-video/', None, False),
        ('korean-drama', 'Korean Drama', 'series', '/web-series/korean-drama/', None, False),
        ('hindi-dubbed-series', 'Hindi Dubbed Series', 'series', '/web-series/hindi-dubbed-web-series/', None, False),
        ('hotstar', 'Hotstar', 'series', '/web-series/hotstar/', None, False),
        ('hulu', 'Hulu', 'series', '/web-series/hulu/', None, False),
        ('mx-player', 'MX Player Originals', 'series', '/web-series/mx-player-originals/', None, False),
        ('voot', 'Voot Select', 'series', '/web-series/voot-select/', None, False),
        ('ongoing-series', 'Ongoing Series', 'series', '/web-series/ongoing-series/', None, False),
        ('tv-shows', 'TV Shows', 'series', '/tv-shows/', None, False),
        ('anime', 'Anime', 'series', '/anime/', None, False),
    )
    CATALOG_GENRES = {'all': {'Action': '/movies-by-genre/action/',
             'Adventure': '/movies-by-genre/adventure/',
             'Animation': '/movies-by-genre/animation/',
             'Comedy': '/movies-by-genre/comedy/',
             'Crime': '/movies-by-genre/crime/',
             'Drama': '/movies-by-genre/drama/',
             'Fantasy': '/movies-by-genre/fantasy/',
             'Historical': '/movies-by-genre/historical/',
             'Horror': '/movies-by-genre/horror/',
             'Mystery': '/movies-by-genre/mystery/',
             'Political': '/movies-by-genre/political/',
             'Romance': '/movies-by-genre/romance/',
             'Sci-Fi': '/movies-by-genre/sci-fi/',
             'Thriller': '/movies-by-genre/thriller/'}}
    CATALOG_YEARS = {'all': {'2026': '/movies-by-year/2026/',
             '2025': '/movies-by-year/2025/',
             '2024': '/movies-by-year/2024/',
             '2023': '/movies-by-year/2023/',
             '2022': '/movies-by-year/2022/',
             '2021': '/movies-by-year/2021/',
             '2020': '/movies-by-year/2020/',
             '2019': '/movies-by-year/2019/',
             '2018': '/movies-by-year/2018/',
             '2017': '/movies-by-year/2017/',
             '2016': '/movies-by-year/2016/',
             '2011-2015': '/movies-by-year/2011-2015/',
             '2006-2010': '/movies-by-year/2006-2010/',
             '2001-2005': '/movies-by-year/2001-2005/',
             '1880-2000': '/movies-by-year/1880-2000/'}}

    def _build_catalog_sections(sections, genres, years):
        out = []
        for sid, name, typ, _path, group, adult in sections:
            sec = {"id": sid, "name": name, "section": name, "type": typ, "supports_pagination": "?s=" not in _path,
                   "genres": list(genres.get(group) or {}) if group else [],
                   "years": list(years.get(group) or {}) if group else []}
            if adult:
                sec["is_adult"] = True
            out.append(sec)
        return tuple(out)

    catalog_sections = _build_catalog_sections(CATALOG_SECTIONS, CATALOG_GENRES, CATALOG_YEARS)
    del _build_catalog_sections

    @staticmethod
    def _catalog_url(base, path, page=1):
        path, _, qs = str(path or "/").partition("?")
        path = "/" + path.strip("/") + "/" if path.strip("/") else "/"
        if int(page or 1) > 1:
            path = f"{path}page/{int(page)}/"
        return f"{base}{path}" + (f"?{qs}" if qs else "")

    def _fetch_catalog_listing(self, path, page=1):
        seen, items = set(), []
        for _section, section_items in (self.get_main_page(page=page, path=path) or []):
            for it in section_items or []:
                key = it.get("data") or it.get("name")
                if key in seen:
                    continue
                seen.add(key)
                items.append(it)
        return items

    def get_catalog_items(self, catalog_id=None, media_type="movie", genre=None, page=1, query=None, limit=50, year=None, extra_filters=None, **kwargs):
        if query and str(query).strip():
            return self.search(str(query).strip()) or []

        def _clean(value):
            value = str(value or "").strip()
            return "" if value.lower() in ("all", "all genres", "genre", "genres", "all years", "year", "years") else value

        g = _clean(genre)
        y = _clean(year) or (_clean(extra_filters.get("year")) if isinstance(extra_filters, dict) else "")
        cid = str(catalog_id or "").strip().lower().replace("_", "-")
        want = "series" if str(media_type or "").lower() in ("series", "tv", "show", "shows") else "movie"
        sec = next((s for s in self.CATALOG_SECTIONS if s[0] == cid), None) or next(
            (s for s in self.CATALOG_SECTIONS if s[2] == want), self.CATALOG_SECTIONS[0])
        path, group = sec[3], sec[4]
        genre_paths = {k.lower(): v for k, v in (self.CATALOG_GENRES.get(group) or {}).items()} if group else {}
        year_paths = dict(self.CATALOG_YEARS.get(group) or {}) if group else {}
        g_path = genre_paths.get(g.lower()) if g else None
        y_path = year_paths.get(y) if y else None
        # Filters this section does not offer are ignored rather than faked.
        if g_path:
            path = g_path
        elif y_path:
            path = y_path

        if "?s=" in path:
            # Menu entries that are site searches: use the plugin's own search (single page).
            if int(page or 1) > 1:
                return []
            term = urllib.parse.parse_qs(path.partition("?")[2]).get("s", [""])[0]
            items = list(self.search(term) or [])
        else:
            items = list(self._fetch_catalog_listing(path, page) or [])

        if g_path and y:
            # The site has no combined genre+year page: narrow the genre page by year.
            lo, _, hi = y.partition("-")
            if lo.isdigit():
                lo, hi = int(lo), int(hi) if hi.isdigit() else int(lo)
                items = [it for it in items if str(it.get("year") or "").isdigit() and lo <= int(it["year"]) <= hi]
        for it in items:
            if g_path:
                tags = list(it.get("genres") or [])
                if g not in tags:
                    tags.append(g)
                it["genres"] = tags
            if y_path and y.isdigit() and not it.get("year"):
                it["year"] = int(y)
        return items


# --- Shared Helpers & Built-in Extractors ---

class JsUnpacker:
    """
    De-obfuscates JavaScript packed with Dean Edwards P.A.C.K.E.R.
    Ported from cloudstream/library/.../utils/JsUnpacker.kt.
    Supports both instance usage (unpacker.detect(), unpacker.unpack())
    and static/class usage (JsUnpacker.detect(js), JsUnpacker.unpack(js)).
    """
    def __init__(self, packed_js=""):
        self.packed_js = packed_js or ""

    def detect(self, text=None):
        if isinstance(self, str) and text is None:
            target = self
        elif hasattr(self, "packed_js"):
            target = self.packed_js if text is None else str(text or "")
        else:
            target = str(text or "")
        js = re.sub(r"\s+", "", target)
        return bool(re.search(r"eval\(function\(p,a,c,k,e,[rd]", js))

    def unpack(self, text=None):
        if isinstance(self, str) and text is None:
            target = self
        elif hasattr(self, "packed_js"):
            target = self.packed_js if text is None else str(text or "")
        else:
            target = str(text or "")
        if not target:
            return ""
        pattern = r"}\s*\('(.*?)',\s*(\d+|[a-zA-Z0-9]+),\s*(\d+),\s*'([^']*)'\.split\('\|'\)"
        match = re.search(pattern, target, re.DOTALL)
        if not match:
            pattern_alt = r"}\s*\(\s*\"(.*?)\"\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*\"(.*?)\"\.split\('\|'\)"
            match = re.search(pattern_alt, target, re.DOTALL)
        if not match:
            return ""

        payload, radix_str, count_str, symtab_str = match.groups()
        try:
            radix = int(radix_str)
        except Exception:
            radix = 36
        symtab = symtab_str.split("|")
        ALPHABET_62 = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"

        def _unbase(word):
            if radix <= 36:
                try:
                    return int(word, radix)
                except ValueError:
                    return None
            ret = 0
            for i, c in enumerate(reversed(word)):
                val = ALPHABET_62.find(c)
                if val < 0 or val >= radix:
                    return None
                ret += val * (radix ** i)
            return ret

        def _replace(m):
            w = m.group(0)
            idx = _unbase(w)
            if idx is not None and 0 <= idx < len(symtab) and symtab[idx]:
                return symtab[idx]
            return w

        return re.sub(r"\b[a-zA-Z0-9_]+\b", _replace, payload)


_PACKED_REGEX = re.compile(r"eval\(function\(p,a,c,k,e,.*?\)\)", re.DOTALL)

def get_packed(string):
    """Finds packed JS string within HTML or script tag."""
    if not string:
        return None
    m = _PACKED_REGEX.search(string)
    return m.group(0) if m else None

def get_and_unpack(string):
    """Extracts packed JS from HTML/script and unpacks it if found."""
    if not string:
        return ""
    packed = get_packed(string)
    if packed:
        unpacked = JsUnpacker(packed).unpack()
        if unpacked:
            return unpacked
    unpacker = JsUnpacker(string)
    if unpacker.detect():
        unpacked = unpacker.unpack()
        if unpacked:
            return unpacked
    return string


