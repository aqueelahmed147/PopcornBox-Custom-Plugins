"""PopcornBox custom scraper for YouTube Movies & Series.

Searches YouTube for full movies, classic films, documentaries, and TV series episodes.
Drop this file into ~/.local/share/popcorn-box/custom_plugins/ or
~/.var/app/io.github.fastrizwaan.PopcornBox/data/popcorn-box/custom_plugins/.
"""


import base64
import html
import html as html_lib
import json
import logging
import os
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

logger = logging.getLogger("PopcornBox.Plugin.YouTube")

# Stop words to ignore during title token matching
_STOP_WORDS = {
    "a", "an", "the", "and", "or", "of", "in", "on", "at", "to", "for",
    "with", "by", "from", "as", "is", "it", "its", "part", "vol", "volume"
}

# Hindi/Urdu titles have no fixed Latin spelling: TMDb's "Main Abdul Qadir
# Hoon" is HUM's "Mein Abdul Qadir Hoon". Words are compared in one canonical
# spelling: these known variants, and a doubled "aa" collapsed ("pyaar",
# "jaan"; other doubled vowels are left, "good" is not "god").
_ROMAN_VARIANTS = {
    "main": "mein", "mai": "mein", "mei": "mein", "mien": "mein", "mein": "mein",
    "hoon": "hun", "hun": "hun", "hu": "hun", "hon": "hun", "hoo": "hun", "houn": "hun",
    "hai": "hai", "hay": "hai", "hae": "hai", "hain": "hain", "hein": "hain", "hen": "hain",
    "nahi": "nahi", "nahin": "nahi", "nai": "nahi", "nahee": "nahi",
    "ye": "ye", "yeh": "ye", "yah": "ye", "woh": "wo", "wo": "wo", "vo": "wo", "voh": "wo",
    "kya": "kya", "kia": "kya", "kyun": "kyu", "kyu": "kyu", "kyon": "kyu", "kyoon": "kyu",
    "tum": "tum", "tu": "tu", "tujhe": "tujhe", "tujhay": "tujhe", "mujhe": "mujhe", "mujhay": "mujhe",
    "pyar": "pyar", "piyar": "pyar", "payar": "pyar", "ishq": "ishq", "ishk": "ishq",
    "mohabbat": "mohabat", "muhabbat": "mohabat", "mohabat": "mohabat", "muhabat": "mohabat",
    "zindagi": "zindagi", "zindgi": "zindagi", "zindagee": "zindagi", "zindagii": "zindagi",
    "dil": "dil", "dill": "dil", "aur": "aur", "or": "or", "ka": "ka", "ki": "ki", "ke": "ke", "kay": "ke",
    "se": "se", "say": "se", "hum": "hum", "ham": "hum", "mera": "mera", "meri": "meri", "mere": "mere",
    "meray": "mere", "tera": "tera", "teri": "teri", "tere": "tere", "teray": "tere",
}


def _canon(word):
    w = str(word or "").lower()
    if w in _ROMAN_VARIANTS:
        return _ROMAN_VARIANTS[w]
    if w.isalpha() and len(w) > 3:
        w = w.replace("aa", "a")
    return w


def _canon_words(text):
    return [_canon(w) for w in re.findall(r"[a-z0-9]+", str(text or "").lower())]


# Curated high-quality classic and public domain movies readily available on YouTube
CLASSIC_MOVIES_CATALOG = [
    {"id": "tt0063350", "title": "Night of the Living Dead", "year": "1968", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BMzlmY2VjYjUtMGZlOC00MjE3LTg1Y2UtMGJhMDM2MTNiN2ZiXkEyXkFqcGc@._V1_SX300.jpg", "type": "movie", "rating": "7.8"},
    {"id": "tt0056923", "title": "Charade", "year": "1963", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BMTY3OTkxNjYxMV5BMl5BanBnXkFtZTcwMTc0MDk2Mw@@._V1_SX300.jpg", "type": "movie", "rating": "7.9"},
    {"id": "tt0017925", "title": "The General", "year": "1926", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BNmU4YjY5YmYtMjc2OS00NmE4LTg5MmItNzgxZWI3ZGU4N2JmXkEyXkFqcGc@._V1_SX300.jpg", "type": "movie", "rating": "8.1"},
    {"id": "tt0055830", "title": "Carnival of Souls", "year": "1962", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BYzA2NTllOWMtMWY5Yi00ZmY0LWJjOTAtYTZiYzQ3ZTU3MGQwXkEyXkFqcGc@._V1_SX300.jpg", "type": "movie", "rating": "7.1"},
    {"id": "tt0032553", "title": "His Girl Friday", "year": "1940", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BY2FhZTZlYmQtZTc4My00ODljLWE3MWMtYzE0NjRhMmI1ZGRkXkEyXkFqcGc@._V1_SX300.jpg", "type": "movie", "rating": "7.8"},
    {"id": "tt0017136", "title": "Metropolis", "year": "1927", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BMTg5NzkwMTU2OV5BMl5BanBnXkFtZTcwMjg4NDg0MQ@@._V1_SX300.jpg", "type": "movie", "rating": "8.3"},
    {"id": "tt0053174", "title": "Plan 9 from Outer Space", "year": "1957", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BN2E4N2JjODEtZTc3Yi00NWVmLTg4MDQtNTdlMjNlMjc3NzI2XkEyXkFqcGc@._V1_SX300.jpg", "type": "movie", "rating": "3.9"},
    {"id": "tt0052905", "title": "House on Haunted Hill", "year": "1959", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BMmMyNGI1MDYtNmZhMy00YjViLTgwZTYtMmY1NTYyZDg2MzE1XkEyXkFqcGc@._V1_SX300.jpg", "type": "movie", "rating": "6.8"},
    {"id": "tt0013442", "title": "Nosferatu", "year": "1922", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BYjRlZTQ5NjctMGM1Ny00OWVlLTg0MmQtYTg0M2QzZTNiOWJmXkEyXkFqcGc@._V1_SX300.jpg", "type": "movie", "rating": "7.9"},
    {"id": "tt0058294", "title": "The Last Man on Earth", "year": "1964", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BZTIwYTMxZTctMGRiNS00MzMwLTllZWYtMGUzY2E1NDlmN2VlXkEyXkFqcGc@._V1_SX300.jpg", "type": "movie", "rating": "6.8"},
    {"id": "tt0042409", "title": "D.O.A.", "year": "1949", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BZjY5M2ZkNWUtZDRlMi00Mjc4LTk0MjEtNTRjMDZlMGM5ZTUyXkEyXkFqcGc@._V1_SX300.jpg", "type": "movie", "rating": "7.3"},
    {"id": "tt0037638", "title": "Detour", "year": "1945", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BN2U5MmM2YzQtZDhhMC00MzM4LThlYzctMTRjMzkzNjc3YWYxXkEyXkFqcGc@._V1_SX300.jpg", "type": "movie", "rating": "7.3"},
    {"id": "tt0031397", "title": "Gulliver's Travels", "year": "1939", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BMGM5Y2Q1ZjMtMzg3Ny00NmYzLWI4NDYtM2ZmMmExZGMzNTFhXkEyXkFqcGc@._V1_SX300.jpg", "type": "movie", "rating": "6.7"},
    {"id": "tt0027094", "title": "The 39 Steps", "year": "1935", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BMjA4Nzg5NzA5Ml5BMl5BanBnXkFtZTgwNTQ2NDQ5MDE@._V1_SX300.jpg", "type": "movie", "rating": "7.6"},
    {"id": "tt0030341", "title": "The Lady Vanishes", "year": "1938", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BYzA2ZDY4MjMtOGZhNi00MmE3LWI2NmMtYTQyYTMzNDYyMmI3XkEyXkFqcGc@._V1_SX300.jpg", "type": "movie", "rating": "7.8"},
    {"id": "tt0054033", "title": "The Little Shop of Horrors", "year": "1960", "medium_cover_image": "https://m.media-amazon.com/images/M/MV5BMjA4ODc4ODAwMV5BMl5BanBnXkFtZTcwMjE5MTYyMQ@@._V1_SX300.jpg", "type": "movie", "rating": "6.3"},
]


class Scraper:
    id = "custom.youtube"
    name = "YouTube"
    version = "1.2.0"
    description = "Searches YouTube for full movies, classic films, documentaries, and TV series episodes."
    author = "PopcornBox Community"
    media_types = ["movie", "series"]
    capabilities = ["stream"]
    # Ask PopcornBox for the title's language, country, networks and cast
    # (title_info) to tell same-named titles apart.
    wants_title_info = True

    catalog_sections = [
        {"id": "popular_movies", "name": "Popular Movies", "type": "movie"},
        {"id": "classic_movies", "name": "Classic & Public Domain Movies", "type": "movie"},
        {"id": "documentaries", "name": "Documentaries", "type": "movie"},
        {"id": "popular_series", "name": "Popular Series", "type": "series"},
        {"id": "new_movies", "name": "New Movies", "type": "movie"},
        {"id": "new_series", "name": "New Series", "type": "series"},
    ]

    NEGATIVE_MOVIE_KEYWORDS = [
        "trailer", "trailers", "teaser", "teasers", "preview", "previews", "promo",
        "review", "reviews", "reviewer", "reviewers", "reviewing", "reviewed",
        "reaction", "reactions", "recap", "recaps", "explained", "explanation", "explanations",
        "ending explained", "kill count", "breakdown", "breakdowns", "easter egg", "easter eggs",
        "scene", "scenes", "clip", "clips", "soundtrack", "soundtracks", "ost",
        "interview", "interviews", "behind the scenes", "b-roll", "analysis", "cast then and now",
        "gameplay", "walkthrough", "theme song", "first impression", "first impressions",
        "worth the watch", "thoughts on", "critique", "critiques", "discussion", "discussions",
        "spoiler", "spoilers", "bloopers", "deleted scene", "deleted scenes",
        "supercut", "supercuts", "after show", "aftershow", "talk", "talks",
        "lyric", "lyrics", "lyrical", "audio song", "video song",
        "science behind", "making of", "podcast", "documentary", "documentaries"
    ]

    NEGATIVE_SERIES_KEYWORDS = [
        "trailer", "trailers", "teaser", "teasers", "preview", "previews", "promo",
        "review", "reviews", "reviewer", "reviewers", "reviewing", "reviewed",
        "reaction", "reactions", "recap", "recaps", "explained", "explanation", "explanations",
        "ending explained", "interview", "interviews", "behind the scenes",
        "b-roll", "breakdown", "breakdowns", "analysis", "theme song", "first impression", "first impressions",
        "scene", "scenes", "clip", "clips", "soundtrack", "soundtracks", "ost", "kill count",
        "worth the watch", "thoughts on", "critique", "critiques", "discussion", "discussions",
        "spoiler", "spoilers", "bloopers", "deleted scene", "deleted scenes",
        "supercut", "supercuts", "after show", "aftershow", "talk", "talks",
        "lyric", "lyrics", "lyrical", "audio song", "video song"
    ]

    @staticmethod
    def _is_title_match(target_title, candidate_title, min_ratio=0.75):
        """Strictly validates that candidate_title contains the target_title words.
        Prevents YouTube's fuzzy search from returning unrelated videos (e.g. 'Campus beats'
        or 'MrBeast' when querying 'betas')."""
        if not target_title or not candidate_title:
            return False

        t_raw_words = _canon_words(target_title)
        t_words = [w for w in t_raw_words if w not in _STOP_WORDS]
        if not t_words:
            t_words = t_raw_words
        if not t_words:
            return False

        # Canonical spelling, separators kept (they matter for prefixes).
        c_text = re.sub(r"[a-z0-9]+", lambda m: _canon(m.group(0)), str(candidate_title).lower())
        c_words = set(re.findall(r"\b[a-z0-9]+\b", c_text))

        clean_target_phrase = " ".join(t_words)
        if clean_target_phrase and re.search(r"\b" + re.escape(clean_target_phrase) + r"\b", c_text):
            if len(t_words) == 1:
                allowed_prefixes = {
                    "the", "a", "an", "series", "serie", "show", "watch", "stream",
                    "season", "episode", "full", "hd", "4k", "official"
                }
                tw = t_words[0]
                pat = (
                    rf"(?:^|[\s\-_:\|\(\)\[\]•]+)([a-z0-9]+)?\s*({re.escape(tw)}s?|{re.escape(tw[:-1])}s?)\b"
                    if tw.endswith("s")
                    else rf"(?:^|[\s\-_:\|\(\)\[\]•]+)([a-z0-9]+)?\s*({re.escape(tw)}s?)\b"
                )
                matches = list(re.finditer(pat, c_text))
                if matches:
                    return any((not m.group(1)) or (m.group(1) in allowed_prefixes) for m in matches)
            return True

        def _word_matches(tw):
            if tw in c_words:
                return True
            if len(tw) >= 4 and tw.endswith("s") and tw[:-1] in c_words:
                return True
            if len(tw) >= 3 and (tw + "s") in c_words:
                return True
            return False

        matched = sum(1 for w in t_words if _word_matches(w))

        if len(t_words) == 1:
            if matched != 1:
                return False
            allowed_prefixes = {
                "the", "a", "an", "series", "serie", "show", "watch", "stream",
                "season", "episode", "full", "hd", "4k", "official"
            }
            tw = t_words[0]
            pat = (
                rf"(?:^|[\s\-_:\|\(\)\[\]•]+)([a-z0-9]+)?\s*({re.escape(tw)}s?|{re.escape(tw[:-1])}s?)\b"
                if tw.endswith("s")
                else rf"(?:^|[\s\-_:\|\(\)\[\]•]+)([a-z0-9]+)?\s*({re.escape(tw)}s?)\b"
            )
            matches = list(re.finditer(pat, c_text))
            if matches:
                return any((not m.group(1)) or (m.group(1) in allowed_prefixes) for m in matches)
            return True

        if len(t_words) == 2:
            return matched == 2

        return (matched / len(t_words)) >= min_ratio and matched >= 2

    @staticmethod
    def _headline(video_title):
        """The part of a YouTube title that names the video. Uploads follow
        "Film Name Tamil Full Movie | Actor | Actor | HD": the names after the
        first separator are cast, channel or tags, never the film itself, so a
        film called "Rizwan" must not match a video that only lists an actor
        named Rizwan."""
        text = str(video_title or "")
        head = re.split(r"\s*(?:\|\|?|｜|•|//)\s*", text, maxsplit=1)[0]
        return head if head.strip() else text

    # Words that may follow a film's name in an upload's headline.
    _HEADLINE_FILLER = {
        "full", "movie", "movies", "film", "films", "hd", "fhd", "uhd", "4k", "1080p", "720p", "480p",
        "official", "new", "latest", "superhit", "super", "hit", "blockbuster", "classic", "uncut",
        "remastered", "restored", "dubbed", "dub", "hindi", "tamil", "telugu", "malayalam", "kannada",
        "bengali", "marathi", "punjabi", "gujarati", "urdu", "english", "bhojpuri", "odia", "version",
        "with", "subtitles", "subtitle", "subs", "sub", "esubs", "bollywood", "hollywood", "tollywood",
        "kollywood", "south", "indian", "cinema", "part", "complete", "feature", "length", "colour",
        "color", "colorized", "free", "watch", "online", "the",
    }

    @classmethod
    def _looks_like_the_film(cls, target_title, video_title, target_year=None):
        """A movie upload names itself as a film (or carries the release year),
        and a one-word title (often also a person's name: "Rizwan") is followed
        by a year, a language or filler, not by more of a name ("Rizwan Sajan
        On ...", a podcast)."""
        text = str(video_title or "").lower()
        if not (re.search(r"\b(?:movie|film|cinema)s?\b", text) or (target_year and str(target_year) in text)):
            return False
        t_words = [w for w in _canon_words(target_title) if w not in _STOP_WORDS]
        if len(t_words) != 1:
            return True
        words = _canon_words(cls._headline(video_title))
        for i, word in enumerate(words):
            if word.rstrip("s") != t_words[0].rstrip("s"):
                continue
            following = words[i + 1] if i + 1 < len(words) else ""
            if not following or following in cls._HEADLINE_FILLER or re.fullmatch(r"(?:19|20)\d{2}", following):
                return True
        return False

    # Words that may come before a show's name in an episode upload's headline.
    _SERIES_PREFIX_OK = {
        "watch", "new", "official", "full", "hd", "the", "drama", "serial", "series", "show",
        "pakistani", "indian", "turkish", "korean", "ep", "episode", "season", "part",
    }
    # Words that may follow a short show name ("Ishq Hai Episode 1") without
    # it becoming another show ("Ishq Hai Tumse", "Ishq Hai Ye Ishq Hai").
    _SERIES_FOLLOW_OK = {
        "episode", "episodes", "ep", "epi", "season", "part", "full", "complete", "last", "2nd",
        "mega", "drama", "serial", "series", "show", "official", "new", "hd", "fhd", "4k", "eng",
        "english", "sub", "subs", "subbed", "subtitle", "subtitles", "esubs", "dubbed", "dub",
        "hindi", "urdu", "tamil", "telugu", "turkish", "korean", "pakistani", "indian", "ary",
        "hum", "geo", "tv", "digital", "web", "the", "pilot", "finale", "premiere",
    }

    @classmethod
    def _headline_is_show(cls, target_title, video_title):
        """True when the upload's headline names this show, not a show whose
        name merely contains it: "Ishq Hai Episode 1" yes, "Yeh Kaisa Ishq Hai 1"
        and "Tu Ishq Hai Episode 1" no."""
        t_words = _canon_words(target_title)
        if not t_words:
            return False
        words = _canon_words(cls._headline(video_title))
        n = len(t_words)
        sig = [w for w in t_words if w not in _STOP_WORDS] or t_words
        for i in range(len(words) - n + 1):
            if words[i:i + n] != t_words:
                continue
            before = words[:i]
            if any(w not in cls._SERIES_PREFIX_OK and not w.isdigit() for w in before):
                continue
            following = words[i + n] if i + n < len(words) else ""
            if len(sig) <= 2 and following and not (
                following in cls._SERIES_FOLLOW_OK
                or following.isdigit()
                or re.fullmatch(r"(?:s\d+(?:e\d+)?|e\d+|ep\d+|\d+x\d+|\d+(?:st|nd|rd|th))", following)
            ):
                continue
            return True
        return False

    # Words in an upload's title or channel that place it in one industry.
    # Same names are common across them ("Sirf Tum" is a Pakistani Geo drama
    # and an Indian Colors serial), so these decide which one an upload is.
    _REGION_MARKERS = {
        "pk": [
            "pakistani", "pakistan", "urdu", "geo", "har pal geo", "ary", "hum tv", "humtv", "hum network",
            "aplus", "a plus", "green tv", "green entertainment", "express tv", "express entertainment",
            "ptv", "see tv", "lollywood",
        ],
        "in": [
            "hindi", "indian", "colors", "colours", "colors tv", "colours tv", "jiocinema", "jio cinema", "jiocinemaclassic",
            "star plus", "starplus", "star bharat", "zee", "zee tv", "zee5", "sony", "sony sab", "sab tv",
            "sony liv", "sonyliv", "hotstar", "disney+ hotstar", "mx player", "shemaroo", "dangal",
            "and tv", "&tv", "bollywood", "ullu", "alt balaji", "altbalaji",
            "tamil", "telugu", "malayalam", "kannada", "marathi", "bengali", "gujarati", "punjabi",
            "sun tv", "vijay", "zee tamil", "zee telugu", "star maa", "asianet",
        ],
        "tr": ["turkish", "turkey", "türk", "dizi"],
        "kr": ["korean", "kdrama", "k-drama", "korea"],
        "cn": ["chinese", "cdrama", "c-drama", "china"],
    }
    _LANG_REGION = {"ur": "pk", "hi": "in", "ta": "in", "te": "in", "ml": "in", "kn": "in", "mr": "in",
                    "bn": "in", "gu": "in", "pa": "in", "tr": "tr", "ko": "kr", "zh": "cn"}
    _COUNTRY_REGION = {"PK": "pk", "IN": "in", "TR": "tr", "KR": "kr", "CN": "cn", "TW": "cn", "HK": "cn"}
    _NETWORK_NOISE = {"tv", "entertainment", "digital", "network", "channel", "hd", "the", "plus", "official"}

    @classmethod
    def _region_of(cls, title_info):
        lang = str((title_info or {}).get("original_language") or "").lower()
        if lang in cls._LANG_REGION:
            return cls._LANG_REGION[lang]
        for code in (title_info or {}).get("origin_country") or []:
            if str(code).upper() in cls._COUNTRY_REGION:
                return cls._COUNTRY_REGION[str(code).upper()]
        return ""

    @classmethod
    def _regions_named(cls, text, target_title=""):
        text = " " + re.sub(r"[^\w&+]+", " ", text.lower()) + " "
        name = " ".join(re.findall(r"\w+", str(target_title).lower()))
        if name:
            # The show's own name is no hint ("Hindi Medium", "Geo Hum").
            text = text.replace(f" {name} ", " ")
        return {r for r, words in cls._REGION_MARKERS.items()
                if any(f" {w} " in text for w in words)}

    @classmethod
    def _identity_score(cls, video, title_info, target_title="", target_year=None):
        """How sure we are that a video is this title and not a same-named
        one: None to drop it, else a score bonus. Uses the language, country,
        networks, cast and year the app passes in title_info."""
        info = title_info or {}
        v_title = str(video.get("title") or "")
        text = f"{v_title} {video.get('channel') or ''}"
        lower = text.lower()
        score = 0

        region = cls._region_of(info)
        named = cls._regions_named(text, target_title)
        if region:
            dubbed = bool(re.search(r"\b(?:dubbed|dub)\b", lower))
            # An upload naming only other industries (an Indian serial or a
            # Turkish drama dubbed in Urdu) is another show with this name.
            if named and region not in named:
                return None
            # "Turkish Drama in Urdu Dubbed": both regions named, but a dub of
            # a foreign show is not this one.
            if dubbed and region not in ("tr", "kr", "cn") and named - {region}:
                return None
            if region in named:
                score += 25

        cast_hits = sum(1 for name in info.get("cast") or [] if name and name.lower() in lower)
        score += min(cast_hits, 2) * 30

        for net in info.get("networks") or []:
            words = [w for w in re.findall(r"[a-z0-9]+", str(net).lower()) if w not in cls._NETWORK_NOISE]
            if words and re.search(r"\b" + r"\s*".join(map(re.escape, words)) + r"\b", lower):
                score += 25
                break

        # A dated upload from before the title first aired is another title.
        first_year = str(info.get("year") or target_year or "")
        if re.fullmatch(r"\d{4}", first_year):
            years = [int(y) for y in re.findall(r"\b((?:19|20)\d{2})\b", v_title)]
            if years and min(years) < int(first_year):
                return None
            if years and int(first_year) in years:
                score += 10
        return score

    @staticmethod
    def _parse_duration(duration_str):
        if not duration_str:
            return 0
        parts = str(duration_str).strip().split(":")
        try:
            if len(parts) == 3:
                return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
            elif len(parts) == 2:
                return int(parts[0]) * 60 + int(parts[1])
            elif len(parts) == 1:
                return int(parts[0])
        except (ValueError, TypeError):
            return 0
        return 0

    @classmethod
    def _search_innertube(cls, query, timeout=6.0):
        """Query YouTube InnerTube web search endpoint for real-time video results."""
        if not query or not query.strip():
            return []
        url = "https://www.youtube.com/youtubei/v1/search"
        payload = {
            "context": {
                "client": {
                    "clientName": "WEB",
                    "clientVersion": "2.20240101.00.00",
                    "hl": "en",
                    "gl": "US",
                }
            },
            "query": query.strip(),
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            },
        )
        results = []
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                contents = data.get("contents", {}).get("twoColumnSearchResultsRenderer", {}).get("primaryContents", {}).get("sectionListRenderer", {}).get("contents", [])
                for s in contents:
                    for it in s.get("itemSectionRenderer", {}).get("contents", []):
                        vr = it.get("videoRenderer")
                        if not vr:
                            continue
                        vid = vr.get("videoId")
                        if not vid or not re.fullmatch(r"^[a-zA-Z0-9_-]{11}$", vid):
                            continue
                        title = "".join(r.get("text", "") for r in vr.get("title", {}).get("runs", []))
                        length = vr.get("lengthText", {}).get("simpleText") or "".join(r.get("text", "") for r in vr.get("lengthText", {}).get("runs", []))
                        channel = "".join(r.get("text", "") for r in vr.get("ownerText", {}).get("runs", []))
                        views = vr.get("viewCountText", {}).get("simpleText") or "".join(r.get("text", "") for r in vr.get("viewCountText", {}).get("runs", []))
                        badges = [b.get("metadataBadgeRenderer", {}).get("label") for b in vr.get("badges", [])]
                        thumbs = vr.get("thumbnail", {}).get("thumbnails", [])
                        poster = thumbs[-1].get("url") if thumbs else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                        results.append({
                            "id": vid,
                            "title": title,
                            "length_str": length,
                            "duration": cls._parse_duration(length),
                            "channel": channel,
                            "views": views,
                            "badges": badges,
                            "poster": poster,
                        })
        except Exception as e:
            logger.debug(f"YouTube InnerTube search failed for '{query}': {e}")
        return results

    @classmethod
    def _search_ytdlp(cls, query, timeout=6.0):
        """Fallback search using local yt-dlp binary if available."""
        yt_dlp_bin = shutil.which("yt-dlp")
        if not yt_dlp_bin:
            for p in ["/app/bin/yt-dlp", "/usr/bin/yt-dlp", "/usr/local/bin/yt-dlp", os.path.expanduser("~/.local/bin/yt-dlp")]:
                if os.path.exists(p):
                    yt_dlp_bin = p
                    break
        if not yt_dlp_bin:
            return []

        try:
            cmd = [
                yt_dlp_bin,
                "--no-warnings",
                "--flat-playlist",
                "--dump-single-json",
                "--socket-timeout", str(int(timeout)),
                f"ytsearch15:{query.strip()}",
            ]
            run_env = dict(os.environ)
            try:
                from . import doh
                run_env.update(doh.get_doh_env())
            except Exception:
                pass
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=run_env)
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout)
                entries = data.get("entries") or []
                items = []
                for e in entries:
                    vid = e.get("id")
                    if not vid or not re.fullmatch(r"^[a-zA-Z0-9_-]{11}$", vid):
                        continue
                    dur = int(e.get("duration") or 0)
                    length_str = f"{dur // 3600}:{(dur % 3600) // 60:02d}:{dur % 60:02d}" if dur >= 3600 else f"{dur // 60}:{dur % 60:02d}"
                    thumbs = e.get("thumbnails") or []
                    poster = thumbs[-1].get("url") if thumbs else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                    items.append({
                        "id": vid,
                        "title": e.get("title") or "YouTube Video",
                        "length_str": length_str,
                        "duration": dur,
                        "channel": e.get("uploader") or e.get("channel") or "YouTube",
                        "views": f"{e.get('view_count', '')} views" if e.get("view_count") else "",
                        "badges": ["1080p"] if (e.get("height") or 0) >= 1080 else [],
                        "poster": poster,
                    })
                return items
        except Exception as e:
            logger.debug(f"yt-dlp fallback search failed for '{query}': {e}")
        return []

    @classmethod
    def _search_invidious(cls, query, timeout=4.0):
        """Last fallback search using Invidious instances."""
        encoded = urllib.parse.quote(query.strip())
        for host in ["https://inv.nadeko.net", "https://invidious.nerdvpn.de", "https://yewtu.be"]:
            url = f"{host}/api/v1/search?q={encoded}&type=video"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    items = []
                    for v in data[:15]:
                        vid = v.get("videoId")
                        if not vid or not re.fullmatch(r"^[a-zA-Z0-9_-]{11}$", vid):
                            continue
                        dur = int(v.get("lengthSeconds") or 0)
                        length_str = f"{dur // 3600}:{(dur % 3600) // 60:02d}:{dur % 60:02d}" if dur >= 3600 else f"{dur // 60}:{dur % 60:02d}"
                        items.append({
                            "id": vid,
                            "title": v.get("title") or "YouTube Video",
                            "length_str": length_str,
                            "duration": dur,
                            "channel": v.get("author") or "YouTube",
                            "views": f"{v.get('viewCount', '')} views" if v.get("viewCount") else "",
                            "badges": [],
                            "poster": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                        })
                    if items:
                        return items
            except Exception:
                continue
        return []

    @classmethod
    def _query_videos(cls, query, timeout=6.0):
        """Performs multi-tiered search: InnerTube -> yt-dlp -> Invidious."""
        items = cls._search_innertube(query, timeout=timeout)
        if not items:
            items = cls._search_ytdlp(query, timeout=timeout)
        if not items:
            items = cls._search_invidious(query, timeout=timeout)
        return items

    # --- Catalog & Discover Support ---

    def get_catalog_items(
        self,
        catalog_id="popular_movies",
        media_type="movie",
        genre=None,
        page=1,
        query=None,
        limit=50,
        year=None,
        extra_filters=None,
        **kwargs,
    ):
        """Fetch catalog items or search results."""
        if query:
            clean_q = str(query).strip()
            is_series = (media_type in ("series", "show", "shows", "tv", "anime")) or "series" in str(catalog_id)
            # Quote query and append negative search operators to block reviews, trailers, and fuzzy typos
            search_query = f'"{clean_q}" full episode -review -trailer' if is_series else f'"{clean_q}" full movie -review -trailer'
            videos = self._query_videos(search_query)
            if not videos:
                search_query = f'"{clean_q}" full episode' if is_series else f'"{clean_q}" full movie'
                videos = self._query_videos(search_query)
            if not videos:
                search_query = f"{clean_q} full episode" if is_series else f"{clean_q} full movie"
                videos = self._query_videos(search_query)

            items = []
            for v in videos:
                v_title = v["title"]
                if not self._is_title_match(clean_q, v_title):
                    continue

                v_title_lower = v_title.lower()
                clean_q_lower = clean_q.lower()

                # Explicit review filter
                if re.search(r"\breview[a-z]*\b", v_title_lower) and "review" not in clean_q_lower:
                    continue

                neg_list = self.NEGATIVE_SERIES_KEYWORDS if is_series else self.NEGATIVE_MOVIE_KEYWORDS
                neg_in_q = {w for w in neg_list if w in clean_q_lower}
                if any(re.search(r"\b" + re.escape(n) + r"\b", v_title_lower) for n in neg_list if n not in neg_in_q):
                    continue

                min_dur = 300 if is_series else 1200
                if 0 < v.get("duration", 0) < min_dur:
                    continue

                year_match = re.search(r"\b((?:19|20)\d{2})\b", v_title)
                extracted_year = year_match.group(1) if year_match else ""
                clean_name = re.sub(r"\[.*?\]|\(.*?\)|\|.*", "", v_title).strip()
                items.append({
                    "id": f"yt:{v['id']}",
                    "title": clean_name or v_title,
                    "year": extracted_year,
                    "medium_cover_image": v.get("poster") or f"https://i.ytimg.com/vi/{v['id']}/hqdefault.jpg",
                    "background": f"https://i.ytimg.com/vi/{v['id']}/maxresdefault.jpg",
                    "type": "series" if is_series else "movie",
                    "genres": ["YouTube"],
                    "rating": "",
                })
                if len(items) >= limit:
                    break
            return items

        cid = str(catalog_id or "").lower()
        if cid == "classic_movies":
            return CLASSIC_MOVIES_CATALOG

        try:
            try:
                from popcornbox import tmdb_helper
            except ImportError:
                from src import tmdb_helper

            mtype = "series" if ("series" in cid or media_type in ("series", "show", "tv", "anime")) else "movie"
            tmdb_cat = "new" if "new" in cid else ("top_rated" if "doc" in cid else "popular")
            items, _ = tmdb_helper.fetch_default_tmdb_catalog_page(
                tmdb_cat, media_type=mtype, page=page, limit=limit
            )
            return items or []
        except Exception:
            return CLASSIC_MOVIES_CATALOG if "movie" in cid else []

    # --- Stream Scraping Support ---

    def get_streams(
        self,
        imdb_id=None,
        media_type="movie",
        season=None,
        episode=None,
        title=None,
        year=None,
        tmdb_id=None,
        **kwargs,
    ):
        """Searches YouTube for matching full movie or series episode streams."""
        target_title = title
        target_year = year
        title_info = kwargs.get("title_info") if isinstance(kwargs.get("title_info"), dict) else {}
        lead = next((n for n in title_info.get("cast") or [] if n), "")

        # Resolve title from TMDb helper if not passed
        if not target_title and imdb_id:
            try:
                try:
                    from popcornbox import tmdb_helper
                except ImportError:
                    from src import tmdb_helper
                meta = tmdb_helper.fetch_tmdb_standalone_metadata(imdb_id, media_type=media_type)
                if meta and meta.get("title"):
                    target_title = meta["title"]
                    if not target_year and meta.get("year"):
                        target_year = meta["year"]
            except Exception as e:
                logger.debug(f"Could not resolve metadata for {imdb_id}: {e}")

        if not target_title or not str(target_title).strip():
            return []

        clean_title = str(target_title).strip()
        is_series = (media_type in ("series", "show", "shows", "tv", "anime")) or (season is not None and episode is not None)

        raw_items = []
        seen_ids = set()

        if is_series:
            s_num = int(season) if season is not None else 1
            e_num = int(episode) if episode is not None else 1
            # Plain phrasing first: uploaders title episodes "Show Episode 1"
            # (many shows, e.g. Pakistani and Indian dramas, have no seasons);
            # quoted SxxEyy queries mostly surface songs and other shows. All
            # queries run at once and every answer is filtered below, so a
            # junk-heavy first answer can't crowd out the real uploads.
            queries = [f"{clean_title} Episode {e_num}"]
            if s_num == 1:
                queries.append(f"{clean_title} Season 1 Episode {e_num}")
                queries.append(f'"{clean_title}" Episode {e_num} full')
            else:
                queries.append(f"{clean_title} Season {s_num} Episode {e_num}")
                queries.append(f'"{clean_title}" Season {s_num} Episode {e_num}')
            queries.append(f'"{clean_title}" S{s_num:02d}E{e_num:02d}')
            # The lead actor's name picks this show's uploads out of
            # same-named ones.
            if lead:
                queries.append(f"{clean_title} Episode {e_num} {lead}")
            with ThreadPoolExecutor(max_workers=len(queries)) as pool:
                answers = list(pool.map(self._query_videos, queries))
            for items in answers:
                for it in items:
                    if it["id"] not in seen_ids:
                        seen_ids.add(it["id"])
                        raw_items.append(it)

            scored = []
            for rank, it in enumerate(raw_items):
                v_title = it["title"]
                v_title_lower = v_title.lower()
                dur = it["duration"]
                if 0 < dur < 180:
                    continue

                # STRICT TITLE CHECK: the headline (not the cast list after a
                # "|") must name this show, not a longer show containing it.
                if not self._headline_is_show(clean_title, v_title):
                    continue
                identity = self._identity_score(it, title_info, clean_title, target_year)
                if identity is None:
                    continue

                # Explicit review filter
                if re.search(r"\breview[a-z]*\b", v_title_lower) and "review" not in clean_title.lower():
                    continue

                neg_in_target = {w for w in self.NEGATIVE_SERIES_KEYWORDS if w in clean_title.lower()}
                has_neg = any(
                    re.search(r"\b" + re.escape(neg) + r"\b", v_title_lower)
                    for neg in self.NEGATIVE_SERIES_KEYWORDS
                    if neg not in neg_in_target
                )
                if has_neg:
                    continue

                # Episode check: the upload must carry an episode number and it
                # must be this one ("Part 1" of another episode doesn't count).
                ep_marker = r"(?:\b(?:ep|epi|episode|episodes)\.?|\bs\d+\s*e|\be|\b\d+x|قسط|एपिसोड)"
                found_eps = [int(x) for x in re.findall(ep_marker + r"[\s\._#:-]*0*(\d{1,4})\b", v_title_lower)]
                found_eps += [int(x) for x in re.findall(r"\b0*(\d{1,4})\s*(?:قسط|एपिसोड)", v_title_lower)]
                is_pilot = e_num == 1 and re.search(r"\bpilot\b", v_title_lower)
                if e_num not in found_eps and not is_pilot:
                    continue

                # Season check: only reject an explicitly different season.
                found_seasons = [int(x) for x in re.findall(r"\b(?:s|season|series)[\s\._-]*0*(\d{1,2})(?:\b|e)", v_title_lower)]
                found_seasons += [int(x) for x in re.findall(r"\b0*(\d{1,2})x\d+\b", v_title_lower)]
                if found_seasons and s_num not in found_seasons:
                    continue

                it = dict(it, _identity=identity)
                score = 50 + identity
                if dur > 2 * 3600:
                    # A multi-hour upload is a compilation, not the episode.
                    score -= 30
                if s_num in found_seasons:
                    score += 30
                if any(k in v_title_lower for k in ["full episode", "full ep", "complete episode"]):
                    score += 20
                if dur >= 600:
                    score += 15
                if dur >= 1200:
                    score += 10
                if re.search(r"\bpart\s*\d", v_title_lower):
                    score -= 5
                if any(b in ["4K", "HD"] for b in it.get("badges", [])):
                    score += 10
                # Earlier answers to the plainer queries are YouTube's own best
                # matches (usually the broadcaster's upload).
                score -= min(rank, 30) * 0.5
                scored.append((score, it))

            # When full-length uploads exist, short ones are fan edits,
            # shorts or a different, same-named web story. (Compare against a
            # fixed length: a multi-hour compilation must not push the real
            # 40-minute episodes out.)
            if any(it.get("duration", 0) >= 1200 for _s, it in scored):
                scored = [(s, it) for s, it in scored if not 0 < it.get("duration", 0) < 600]
            # Uploads that name this show's cast, network or industry exist:
            # the ones naming none of these are as likely a same-named show.
            if any(it.get("_identity", 0) > 0 for _s, it in scored):
                scored = [(s, it) for s, it in scored if it.get("_identity", 0) > 0]

        else:
            # Movie search
            queries = []
            if target_year:
                queries.append(f'"{clean_title}" {target_year} full movie -review -trailer')
            queries.append(f'"{clean_title}" full movie -review -trailer')
            queries.append(f'"{clean_title}" full length -review')
            if target_year:
                queries.append(f'"{clean_title}" {target_year} full movie')
            queries.append(f'"{clean_title}" full movie')
            queries.append(f'"{clean_title}" full length')
            if target_year:
                queries.append(f"{clean_title} {target_year} full movie")
            queries.append(f"{clean_title} full movie")
            if lead:
                queries.insert(1, f"{clean_title} full movie {lead}")
            for q in queries:
                items = self._query_videos(q)
                for it in items:
                    if it["id"] not in seen_ids:
                        seen_ids.add(it["id"])
                        raw_items.append(it)
                # Previews, clips and other films crowd the first answers; only
                # feature-length videos headed with this title count toward
                # stopping early (the real upload may only answer the last,
                # unquoted query).
                if sum(
                    1 for x in raw_items
                    if x.get("duration", 0) >= 1800 and self._is_title_match(clean_title, self._headline(x["title"]))
                ) >= 3:
                    break

            scored = []
            t_words = [w for w in re.findall(r"\b[a-z0-9]+\b", clean_title.lower()) if w not in _STOP_WORDS]
            t_word_set = set(t_words) if t_words else set(re.findall(r"\b[a-z0-9]+\b", clean_title.lower()))

            for it in raw_items:
                v_title = it["title"]
                v_title_lower = v_title.lower()
                dur = it["duration"]
                if 0 < dur < 1800:
                    continue

                # STRICT TITLE CHECK: Video must match the movie title, in
                # the headline, not in the cast list after a "|".
                if not self._is_title_match(clean_title, self._headline(v_title)):
                    continue
                if not self._looks_like_the_film(clean_title, v_title, target_year):
                    continue
                identity = self._identity_score(it, title_info, clean_title, target_year)
                if identity is None:
                    continue

                # Explicit review filter
                if re.search(r"\breview[a-z]*\b", v_title_lower) and "review" not in clean_title.lower():
                    continue

                neg_in_target = {w for w in self.NEGATIVE_MOVIE_KEYWORDS if w in clean_title.lower()}
                has_neg = any(
                    re.search(r"\b" + re.escape(neg) + r"\b", v_title_lower)
                    for neg in self.NEGATIVE_MOVIE_KEYWORDS
                    if neg not in neg_in_target
                )
                if has_neg:
                    continue

                v_words = set(re.findall(r"\b[a-z0-9]+\b", v_title_lower))
                overlap = len(t_word_set.intersection(v_words))
                if len(t_word_set) > 0 and (overlap / len(t_word_set)) < 0.35:
                    continue

                score = int(40 * (overlap / len(t_word_set))) if len(t_word_set) > 0 else 0
                score += identity

                if target_year and str(target_year) in v_title:
                    score += 25
                elif target_year:
                    other_years = re.findall(r"\b((?:19|20)\d{2})\b", v_title)
                    if other_years and str(target_year) not in other_years:
                        score -= 20

                if any(k in v_title for k in ["full movie", "full length", "complete movie", "entire movie"]):
                    score += 20
                if dur >= 3600:
                    score += 20
                if dur >= 4800:
                    score += 10
                if any(b in ["4K", "HD"] for b in it.get("badges", [])):
                    score += 10

                scored.append((score, it))

        scored.sort(key=lambda x: -x[0])
        streams = []

        for _score, it in scored[:8]:
            quality = "1080p"
            if any("4k" in str(b).lower() for b in it.get("badges", [])) or "4k" in it["title"].lower():
                quality = "4K"
            elif "720" in it["title"].lower():
                quality = "720p"

            fn = (
                f"{clean_title}.S{int(season):02d}E{int(episode):02d}.mp4"
                if is_series and season and episode
                else f"{clean_title} ({target_year or ''}).mp4"
            )
            length_str = it.get("length_str") or "Full Video"
            views_str = it.get("views") or ""
            ch = it.get("channel") or "YouTube"
            title_line = f"YouTube • {ch} • {length_str}"
            if views_str:
                title_line += f" • {views_str}"

            streams.append({
                "name": f"YouTube [{quality}]",
                # The video's own title goes first: PopcornBox reads the first
                # line as the release name, and a channel name there ("Geo
                # Kahani") reads as another show and gets the stream dropped.
                "title": f"{it['title']}\n{title_line}",
                "url": f"https://www.youtube.com/watch?v={it['id']}",
                "ytId": it["id"],
                "quality": quality,
                "size": length_str,
                "is_http": True,
                "is_torrent": False,
                "is_youtube": True,
                "behaviorHints": {
                    "filename": fn,
                    "notWebReady": False,
                },
            })

        return streams
