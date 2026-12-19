"""PopcornBox custom scraper for HDhub4u.

Bollywood, Hollywood, and South Hindi Dubbed movies from HDhub4u.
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

logger = logging.getLogger("PopcornBox.Plugin.HDhub4u")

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

POPULAR_GENRES = [
    "Action", "Adventure", "Animation", "Biography", "Comedy", "Crime", "Documentary",
    "Drama", "Family", "Fantasy", "History", "Horror", "Music",
    "Mystery", "Romance", "Sci-Fi", "Thriller", "War", "Western"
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
    id = "custom.hdhub4u"
    name = "HDHub4u"
    version = "1.0.1"
    description = "Bollywood, Hollywood, and South Hindi Dubbed movies from HDhub4u."
    author = "PopcornBox Community"
    media_types = ["movie", "series"]
    capabilities = ["stream", "catalog"]

    def __init__(self):
        self._provider = HDhub4uCloudStreamProvider()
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


class HDhub4uCloudStreamProvider(BaseProvider):
    id = "https://raw.githubusercontent.com/phisher98/cloudstream-extensions-phisher/builds/repo.json#HDhub4u"
    name = "HDhub4u"
    supported_types = ["movie", "series", "tv", "all"]


    DEFAULT_BASE = "https://new12.hdhub4u.cl"

    def _get_base_url(self):
        return get_dynamic_domain("hdhub4u", self.DEFAULT_BASE)

    def _parse_blocks(self, page_html, base=None, genre=None):
        if not base:
            base = self._get_base_url().rstrip("/")
        items = []
        seen_hrefs = set()
        blocks = []
        for pattern in (
            r"<div\b[^>]*class=[\"'][^\"']*thumb[^\"']*[\"'][^>]*>.*?</div>\s*</div>",
            r"<figure\b[^>]*>.*?</figure>",
            r"<article\b[^>]*>.*?</article>",
            r"<li\b[^>]*>.*?</li>",
            r"<a\b[^>]*>.*?</a\s*>",
        ):
            blocks.extend(re.findall(pattern, page_html, re.IGNORECASE | re.DOTALL))

        for block in blocks:
            link_match = re.search(r"<a\b[^>]*href\s*=\s*[\"']([^\"']+)[\"'][^>]*>", block, re.IGNORECASE)
            if not link_match:
                continue
            href = urllib.parse.urljoin(f"{base}/", html_lib.unescape(link_match.group(1)).strip())
            parsed_href = urllib.parse.urlsplit(href)
            if parsed_href.scheme not in ("http", "https") or not parsed_href.netloc:
                continue
            if href in seen_hrefs:
                continue

            img_match = re.search(r"<(?:img|source)\b[^>]*>", block, re.IGNORECASE | re.DOTALL)
            img_tag = img_match.group(0) if img_match else ""
            poster_match = None
            for attr in ("data-src", "data-lazy-src", "data-original", "src"):
                poster_match = re.search(
                    rf"\b{attr}\s*=\s*[\"']([^\"']+)[\"']",
                    img_tag,
                    re.IGNORECASE,
                )
                if poster_match:
                    break
            poster = html_lib.unescape(poster_match.group(1)).strip() if poster_match else None

            title_candidates = []
            heading_match = re.search(r"<h[1-6]\b[^>]*>(.*?)</h[1-6]>", block, re.IGNORECASE | re.DOTALL)
            if heading_match:
                title_candidates.append(heading_match.group(1))
            title_match = re.search(r"<a\b[^>]*title\s*=\s*[\"']([^\"']+)[\"']", block, re.IGNORECASE)
            if title_match:
                title_candidates.append(title_match.group(1))
            alt_match = re.search(r"\balt\s*=\s*[\"']([^\"']+)[\"']", img_tag, re.IGNORECASE)
            if alt_match:
                title_candidates.append(alt_match.group(1))
            text_match = re.search(r"<a\b[^>]*>(.*?)</a\s*>", block, re.IGNORECASE | re.DOTALL)
            if text_match:
                title_candidates.append(text_match.group(1))

            title = ""
            for candidate in title_candidates:
                candidate = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", candidate, flags=re.IGNORECASE | re.DOTALL)
                candidate = html_lib.unescape(re.sub(r"<[^>]+>", " ", candidate))
                candidate = re.sub(r"\s+", " ", candidate).strip(" .-|\t\r\n")
                if candidate and candidate.lower() not in {"home", "latest releases", "latest movies", "latest series", "search"}:
                    title = candidate
                    break
            if not title:
                continue

            year_match = re.search(r"\b((?:18|19|20)\d{2})\b", title)
            is_series = bool(
                re.search(r"\bseason\b|\bseries\b|\bS\d{1,2}(?:E\d{1,2})?\b", title, re.IGNORECASE)
            )
            if not poster and not year_match and not is_series:
                continue
            seen_hrefs.add(href)
            year = int(year_match.group(1)) if year_match else None
            poster_url = urllib.parse.urljoin(f"{base}/", poster) if poster else None
            items.append({
                "provider_id": self.id,
                "data": f"hdhub4u:{href}",
                "name": title,
                "type": CloudStreamTvType.TvSeries if is_series else CloudStreamTvType.Movie,
                "poster_url": poster_url,
                "background_url": poster_url,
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
            logger.debug(f"HDhub4u catalog page {page} failed: {e}")
            return []

        items = self._parse_blocks(page_html, base=base)
        movies = [it for it in items if it.get("type") != CloudStreamTvType.TvSeries]
        series = [it for it in items if it.get("type") == CloudStreamTvType.TvSeries]

        sections = []
        if movies:
            sections.append(("Latest Movies", movies))
        if series:
            sections.append(("Latest Series", series))
        return sections
        logger.debug(
            f"HDhub4u catalog page {page} parsed {len(movies)} movie(s) and {len(series)} series"
        )
        return sections

    def search(self, query):
        if not query or not query.strip():
            return []
        base = self._get_base_url()
        clean_q = re.sub(r"[^\w\s-]", " ", query).strip()
        items = []

        # 1. Pingora Typesense API search
        try:
            encoded = urllib.parse.quote(clean_q)
            api_url = (
                f"https://search.pingora.fyi/collections/post/documents/search?"
                f"q={encoded}&query_by=post_title,category,stars,director,imdb_id&"
                f"query_by_weights=4,2,2,2,4&sort_by=sort_by_date:desc&limit=15&"
                f"highlight_fields=none&use_cache=true&page=1"
            )
            req = urllib.request.Request(api_url, headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Referer": f"{base}/search.html?q={encoded}",
                "Origin": base,
            })
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                for hit in data.get("hits", []):
                    doc = hit.get("document", {})
                    p_title = doc.get("post_title") or ""
                    permalink = doc.get("permalink") or ""
                    if not permalink and doc.get("slug"):
                        permalink = f"{base}/{doc['slug'].lstrip('/')}"
                    elif permalink.startswith("/"):
                        permalink = f"{base}{permalink}"
                    elif not permalink.startswith("http"):
                        permalink = f"{base}/{permalink.lstrip('/')}"

                    if not permalink.startswith(base):
                        path = urllib.parse.urlparse(permalink).path
                        permalink = f"{base}{path}"

                    y_match = re.search(r"\b((?:18|19|20)\d{2})\b", p_title)
                    year = int(y_match.group(1)) if y_match else None
                    thumb = doc.get("post_thumbnail")
                    is_series = bool(
                        re.search(r"\bseason\b|\bseries\b|\bS\d{1,2}(?:E\d{1,2})?\b", p_title, re.IGNORECASE)
                    )

                    items.append({
                        "provider_id": self.id,
                        "data": f"hdhub4u:{permalink}",
                        "name": p_title,
                        "imdb_code": doc.get("imdb_id"),
                        "type": CloudStreamTvType.TvSeries if is_series else CloudStreamTvType.Movie,
                        "poster_url": thumb,
                        "background_url": thumb,
                        "description": p_title,
                        "year": year,
                    })
        except Exception as e:
            logger.debug(f"HDhub4u pingora search failed: {e}")

        # 2. Fallback to HTML search if pingora returned 0 items
        if not items:
            try:
                encoded = urllib.parse.quote(clean_q)
                html_url = f"{base}/?s={encoded}"
                html = _http_get_text(html_url, timeout=8.0)
                blocks = []
                for pattern in (
                    r"<figure\b[^>]*>.*?</figure>",
                    r"<article\b[^>]*>.*?</article>",
                    r"<li\b[^>]*>.*?</li>",
                    r"<a\b[^>]*>.*?</a\s*>",
                ):
                    blocks.extend(re.findall(pattern, html, re.IGNORECASE | re.DOTALL))
                seen_results = set()
                for block in blocks:
                    link_match = re.search(
                        r"<a\b[^>]*href\s*=\s*[\"']([^\"']+)[\"'][^>]*>",
                        block,
                        re.IGNORECASE,
                    )
                    if not link_match:
                        continue
                    full_href = urllib.parse.urljoin(base + "/", html_lib.unescape(link_match.group(1)).strip())
                    if full_href in seen_results:
                        continue
                    img_match = re.search(r"<(?:img|source)\b[^>]*>", block, re.IGNORECASE | re.DOTALL)
                    img_tag = img_match.group(0) if img_match else ""
                    title_candidates = []
                    for candidate_pattern in (
                        r"<a\b[^>]*title\s*=\s*[\"']([^\"']+)[\"']",
                        r"\balt\s*=\s*[\"']([^\"']+)[\"']",
                        r"<h[1-6]\b[^>]*>(.*?)</h[1-6]>",
                        r"<a\b[^>]*>(.*?)</a\s*>",
                    ):
                        candidate_match = re.search(candidate_pattern, block, re.IGNORECASE | re.DOTALL)
                        if candidate_match:
                            title_candidates.append(candidate_match.group(1))
                    clean_title = ""
                    for candidate in title_candidates:
                        candidate = html_lib.unescape(re.sub(r"<[^>]+>", " ", candidate))
                        candidate = re.sub(r"\s+", " ", candidate).strip(" .-|\t\r\n")
                        if candidate and candidate.lower() not in {"home", "search", "latest releases"}:
                            clean_title = candidate
                            break
                    if not clean_title:
                        continue
                    y_match = re.search(r"\b((?:18|19|20)\d{2})\b", clean_title)
                    year = int(y_match.group(1)) if y_match else None
                    is_series = bool(re.search(r"\bseason\b|\bseries\b|\bS\d{1,2}(?:E\d{1,2})?\b", clean_title, re.IGNORECASE))
                    poster_match = None
                    for attr in ("data-src", "data-lazy-src", "data-original", "src"):
                        poster_match = re.search(rf"\b{attr}\s*=\s*[\"']([^\"']+)[\"']", img_tag, re.IGNORECASE)
                        if poster_match:
                            break
                    if not poster_match and not year and not is_series:
                        continue
                    poster = urllib.parse.urljoin(base + "/", html_lib.unescape(poster_match.group(1))) if poster_match else None
                    seen_results.add(full_href)

                    items.append({
                        "provider_id": self.id,
                        "data": f"hdhub4u:{full_href}",
                        "name": clean_title,
                        "type": CloudStreamTvType.TvSeries if is_series else CloudStreamTvType.Movie,
                        "poster_url": poster,
                        "background_url": poster,
                        "description": clean_title,
                        "year": year,
                    })
            except Exception as e:
                logger.debug(f"HDhub4u HTML fallback search failed: {e}")

        return items

    def load(self, data_str):
        href = data_str.split("hdhub4u:")[-1].strip()
        base = self._get_base_url()
        try:
            html = _http_get_text(href, timeout=8.0)
            t_match = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.DOTALL)
            title = html_lib.unescape(re.sub(r"<[^>]+>", " ", t_match.group(1))).strip() if t_match else "HDhub4u Video"
            img_match = re.search(r"<img[^>]+src=[\"\']([^\"\']+)[\"\'][^>]*class=[\"\'][^\"\']*wp-post-image", html)
            poster = urllib.parse.urljoin(base + "/", html_lib.unescape(img_match.group(1))) if img_match else None
            episodes = []
            seen_episodes = set()
            page_season_match = re.search(r"\bseason\s*(\d{1,2})\b|\bS(\d{1,2})\b", title, re.IGNORECASE)
            page_season = int(page_season_match.group(1) or page_season_match.group(2)) if page_season_match else None

            for anchor in re.finditer(
                r"<a\b([^>]*)href\s*=\s*[\"']([^\"']+)[\"']([^>]*)>(.*?)</a\s*>",
                html,
                re.IGNORECASE | re.DOTALL,
            ):
                attrs = anchor.group(1) + " " + anchor.group(3)
                episode_name = html_lib.unescape(re.sub(r"<[^>]+>", " ", anchor.group(4)))
                episode_name = re.sub(r"\s+", " ", episode_name).strip()
                title_attr = re.search(r"\btitle\s*=\s*[\"']([^\"']+)[\"']", attrs, re.IGNORECASE)
                if title_attr:
                    episode_name = html_lib.unescape(title_attr.group(1)).strip() or episode_name

                episode_match = re.search(
                    r"\bS(\d{1,2})\s*[-_. ]*E(\d{1,2})\b|\b(\d{1,2})x(\d{1,2})\b",
                    episode_name,
                    re.IGNORECASE,
                )
                if episode_match and episode_match.group(1) is not None:
                    season_num, episode_num = int(episode_match.group(1)), int(episode_match.group(2))
                elif episode_match and episode_match.group(3) is not None:
                    season_num, episode_num = int(episode_match.group(3)), int(episode_match.group(4))
                else:
                    long_episode = re.search(
                        r"\bSeason\s*(\d{1,2}).*?Episode\s*(\d{1,2})\b",
                        episode_name,
                        re.IGNORECASE,
                    )
                    short_episode = re.search(r"\bEpisode\s*(\d{1,2})\b", episode_name, re.IGNORECASE)
                    if long_episode:
                        season_num, episode_num = int(long_episode.group(1)), int(long_episode.group(2))
                    elif short_episode and page_season is not None:
                        season_num, episode_num = page_season, int(short_episode.group(1))
                    else:
                        continue

                episode_href = urllib.parse.urljoin(href, html_lib.unescape(anchor.group(2)).strip())
                if urllib.parse.urlsplit(episode_href).netloc.casefold() != urllib.parse.urlsplit(base).netloc.casefold():
                    continue
                episode_key = (season_num, episode_num, episode_href)
                if episode_key in seen_episodes:
                    continue
                seen_episodes.add(episode_key)
                episodes.append({
                    "name": episode_name or f"S{season_num:02d}E{episode_num:02d}",
                    "season": season_num,
                    "episode": episode_num,
                    "data": f"hdhub4u:{episode_href}",
                    "poster_url": poster,
                })

            # Some search results point directly at an episode page, with no
            # separate episode anchor on that page.
            direct_episode = re.search(
                r"\bS(\d{1,2})\s*[-_. ]*E(\d{1,2})\b|\b(\d{1,2})x(\d{1,2})\b",
                title,
                re.IGNORECASE,
            )
            if not episodes and direct_episode:
                if direct_episode.group(1) is not None:
                    season_num, episode_num = int(direct_episode.group(1)), int(direct_episode.group(2))
                else:
                    season_num, episode_num = int(direct_episode.group(3)), int(direct_episode.group(4))
                episodes.append({
                    "name": title,
                    "season": season_num,
                    "episode": episode_num,
                    "data": data_str,
                    "poster_url": poster,
                })
        except Exception:
            title = "HDhub4u Video"
            poster = None
            episodes = []

        is_series = bool(
            episodes or re.search(r"\bseason\b|\bseries\b|\bS\d{1,2}(?:E\d{1,2})?\b", title, re.IGNORECASE)
        )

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
            "tags": ["HDhub4u"],
            "episodes": episodes,
        }

    def load_links(self, data_str, season=None, episode=None):
        href = data_str.split("hdhub4u:")[-1].strip()
        base = self._get_base_url()
        sources = []
        try:
            html = _http_get_text(href, headers={
                "Referer": f"{base.rstrip('/')}/",
                "Accept-Language": "en-US,en;q=0.9",
            }, timeout=12.0)

            links = re.findall(
                r'<a\b[^>]*href\s*=\s*[\"\']([^\"\']+)[\"\'][^>]*>(.*?)</a\s*>',
                html,
                re.IGNORECASE | re.DOTALL,
            )
            # The page theme sometimes embeds server URLs in onclick/data
            # values rather than a visible anchor href.
            known_url_re = re.compile(
                r"https?://[^\s\"'<>]+(?:hubcdn|hubdrive|hubcloud|playdrive|nexdrive|fastdl|vcloud|gdflix|hblinks)[^\s\"'<>]*"
                r"|https?://[^\s\"'<>]*?(?:greenmotors|greenmountmotors|hblinks|hubcloud|hubdrive)[^\s\"'<>]*",
                re.IGNORECASE,
            )
            links.extend((match.group(0), "") for match in known_url_re.finditer(html))

            seen_links = set()
            seen_sources = set()
            tasks = []
            for raw_url, raw_text in links:
                target_url = urllib.parse.urljoin(href, html_lib.unescape(str(raw_url or "")).strip())
                if not target_url.startswith(("http://", "https://")) or target_url in seen_links:
                    continue
                seen_links.add(target_url)
                lower_url = target_url.lower()
                clean_text = html_lib.unescape(re.sub(r"<[^>]+>", " ", str(raw_text or ""))).strip()

                quality_str = ""
                for q in ["2160p", "4k", "1080p", "720p", "480p"]:
                    if q in clean_text.lower() or q in lower_url:
                        quality_str = q.upper()
                        break
                quality_num = int(re.sub(r"\D", "", quality_str)) if re.sub(r"\D", "", quality_str).isdigit() else 720

                # Some pages now expose a direct media URL alongside server
                # buttons. Keep those playable links without another extractor.
                if any(lower_url.endswith(ext) or f"{ext}?" in lower_url for ext in (".m3u8", ".mp4", ".mpd", ".mkv")):
                    if target_url not in seen_sources:
                        sources.append({
                            "name": f"HDHub4u {quality_str or clean_text or 'Direct'}",
                            "url": target_url,
                            "quality": quality_num,
                            "headers": {"User-Agent": "Mozilla/5.0", "Referer": href},
                            "is_hls": ".m3u8" in lower_url,
                        })
                        seen_sources.add(target_url)
                    continue

                if (
                    any(h in lower_url for h in (
                        "greenmotors.", "greenmountmotors.", "hblinks.", "hubdrive.", "hubcloud.",
                        "hubcdn.", "nexdrive.", "fastdl.", "vcloud.", "playdrive.", "gdflix.",
                        "pixeldrain.", "streamtape.", "dood.", "doodstream.", "streamwish.",
                        "vidhide.", "filemoon.", "fastream.", "gofile.",
                    ))
                    or ("?id=" in lower_url and "hdhub" not in lower_url)
                ):
                    tasks.append((target_url, raw_text, clean_text, quality_str, quality_num))

            def _extract_worker(task):
                t_url, r_text, c_text, q_str, q_num = task
                l_url = t_url.lower()
                extracted = []
                try:
                    if any(h in l_url for h in ("greenmotors.", "greenmountmotors.")) or ("?id=" in l_url and "hdhub" not in l_url):
                        dest = _resolve_hdhub4u_short_link(t_url)
                        if dest and "hblinks." in dest.lower():
                            extracted = _extract_hblinks_sources(dest, referer=t_url)
                        elif dest and any(h in dest.lower() for h in ("hubcloud.", "hubdrive.", "nexdrive.")):
                            extracted = _extract_hubcloud_sources(dest, referer=t_url)
                        elif dest and any(dest.lower().endswith(ext) or f"{ext}?" in dest.lower() for ext in (".m3u8", ".mp4", ".mpd", ".mkv")):
                            extracted = [{"name": "Direct Stream", "url": dest, "headers": {"Referer": t_url}}]
                        elif dest:
                            extracted = extract_video_streams(dest, referer=t_url)
                    elif "hblinks." in l_url:
                        extracted = _extract_hblinks_sources(t_url, referer=href)
                    elif "hubcdn." in l_url:
                        direct_video = _extract_hubcdn_direct(t_url, referer=href)
                        if direct_video:
                            extracted.append({"name": "HubCDN Direct", "url": direct_video, "headers": {"Referer": t_url}})
                    elif any(host in l_url for host in ("hubdrive.", "hubcloud.", "nexdrive.", "fastdl.", "vcloud.")):
                        extracted = _extract_hubcloud_sources(t_url, referer=href)
                    elif any(host in l_url for host in ("playdrive.", "gdflix.")):
                        try:
                            resolved_url = _resolve_short_link(t_url, timeout=8.0)
                        except Exception:
                            resolved_url = t_url
                        if resolved_url and resolved_url != t_url:
                            resolved_lower = resolved_url.lower()
                            if "hubcdn." in resolved_lower:
                                direct_video = _extract_hubcdn_direct(resolved_url, referer=t_url)
                                if direct_video:
                                    extracted = [{"name": "HubCDN Direct", "url": direct_video, "headers": {"Referer": resolved_url}}]
                            elif any(host in resolved_lower for host in ("hubdrive.", "hubcloud.", "nexdrive.", "fastdl.", "vcloud.")):
                                extracted = _extract_hubcloud_sources(resolved_url, referer=t_url)
                            elif any(resolved_lower.endswith(ext) or f"{ext}?" in resolved_lower for ext in (".m3u8", ".mp4", ".mpd", ".mkv")):
                                extracted = [{"name": "PlayDrive Direct", "url": resolved_url, "headers": {"Referer": t_url}}]
                            else:
                                extracted = extract_video_streams(resolved_url, referer=t_url)
                    else:
                        extracted = extract_video_streams(t_url, referer=href)
                except Exception as e:
                    logger.debug(f"HDhub4u link extraction error for {t_url}: {e}")
                return q_str, q_num, extracted

            if tasks:
                with ThreadPoolExecutor(max_workers=min(len(tasks), 8)) as ex:
                    results = list(ex.map(_extract_worker, tasks))

                for q_str, q_num, extracted in results:
                    for entry in extracted or []:
                        source_url = str(entry.get("url") or "").strip()
                        if not source_url or source_url in seen_sources:
                            continue
                        sources.append({
                            "name": f"HDHub4u {q_str} ({entry.get('name') or 'Direct'})".strip(),
                            "url": source_url,
                            "quality": q_num,
                            "headers": entry.get("headers") or {"User-Agent": "Mozilla/5.0", "Referer": href},
                            "is_hls": ".m3u8" in source_url.lower(),
                        })
                        seen_sources.add(source_url)

            if sources:
                logger.debug(f"HDhub4u load_links resolved {len(sources)} playable source(s) from {len(seen_links)} page links")
                return sources
            logger.debug(f"HDhub4u load_links found no supported servers on {href}")
        except Exception as e:
            logger.debug(f"HDhub4u load_links failed: {e}")

        return []

    # ---- Catalog map, mirrored from the site's navigation menu ----
    # Section: (id, name, type, site path, filter group or None, is_adult).
    # A section with a filter group offers that group's genre / year pages.
    CATALOG_SECTIONS = (
        ('latest-movies', 'Latest', 'movie', '/', 'all', False),
        ('bollywood', 'Bollywood', 'movie', '/category/bollywood-movies/', None, False),
        ('hollywood', 'Hollywood', 'movie', '/category/hollywood-movies/', None, False),
        ('hindi-dubbed', 'Hindi Dubbed', 'movie', '/category/hindi-dubbed/', None, False),
        ('south-hindi', 'South Hindi', 'movie', '/category/south-hindi-movies/', None, False),
        ('hq-dubs', 'HQ Dubs', 'movie', '/category/unofficial-south-hindi-dubs/', None, False),
        ('south-voiceover', 'South VoiceOver Dubs', 'movie', '/category/south-hindi-dub-voiceover/', None, False),
        ('punjabi', 'Punjabi', 'movie', '/category/punjabi/', None, False),
        ('gujarati', 'Gujarati', 'movie', '/category/gujarati/', None, False),
        ('hd-movies', 'HD Movies', 'movie', '/category/hd-movies/', None, False),
        ('300mb-movies', '300MB Movies', 'movie', '/category/300mb-movies/', None, False),
        ('collections', 'MovieLogy Collection', 'movie', '/category/movie-series-collection/', None, False),
        ('awards', 'Awards', 'movie', '/category/awards/', None, False),
        ('adult-movies', '18+', 'movie', '/category/adult/', None, True),
        ('latest-series', 'Web Series', 'series', '/category/category/web-series/', None, False),
        ('wwe', 'WWE', 'series', '/category/wrestling-shows/', None, False),
    )
    CATALOG_GENRES = {'all': {'Action': '/category/action-movies/',
             'Adventure': '/category/adventure/',
             'Animation': '/category/animated-movies/',
             'Biography': '/category/biography/',
             'Comedy': '/category/comedy-movies/',
             'Crime': '/category/crime/',
             'Drama': '/category/drama/',
             'Documentary': '/category/documentary/',
             'Family': '/category/family/',
             'Fantasy': '/category/fantasy/',
             'History': '/category/history/',
             'Horror': '/category/horror-movies/',
             'Musical': '/category/music/',
             'Mystery': '/category/mystery/',
             'Romance': '/category/romantic-movies/',
             'Sci-Fi': '/category/sci-fi/',
             'Thriller': '/category/thriller/',
             'War': '/category/war/'}}
    CATALOG_YEARS = {}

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


