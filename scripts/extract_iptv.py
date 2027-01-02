import base64
import html
import json
import os
import re
import ssl
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from playwright.sync_api import sync_playwright

SOURCES_FILE = os.environ.get("IPTV_SOURCES_FILE", "channels/iptv_sources.json")
OUTPUT_FILE = os.environ.get("IPTV_OUTPUT_FILE", "channels/iptv_links.json")
WAIT_SECONDS = int(os.environ.get("IPTV_WAIT_SECONDS", "20"))
PROBE_TIMEOUT = float(os.environ.get("IPTV_PROBE_TIMEOUT", "7"))
MAX_PROBE_CANDIDATES = int(os.environ.get("IPTV_MAX_PROBES", "10"))
MAX_RESPONSE_BODY_BYTES = 1_500_000
MAX_MANIFEST_BYTES = 512_000
MAX_FALLBACKS = 3
SHORT_TOKEN_TTL_SECONDS = 1800  # 30 minutes
VERY_SHORT_TOKEN_TTL_SECONDS = 300  # 5 minutes (e.g. Akamai hdnts= 2-30s)
GENERIC_PLAYER_UA = "ExoPlayer/2.19.1"

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

NOISE_HOST_SUBSTRINGS = (
    "youboranqs",
    "youbora",
    "gnsnpaw.com",
    "metrics.brightcove",
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
    "googlesyndication.com",
    "googleadservices.com",
    "imasdk.googleapis.com",
    "syndication.twimg.com",
    "platform.twitter.com",
    "connect.facebook.net",
    "facebook.com",
    "sentry.io",
    "hotjar.com",
    "clarity.ms",
    "newrelic.com",
    "datadoghq.com",
    "scorecardresearch.com",
    "taboola.com",
    "outbrain.com",
    "jsdelivr.net",
    "cdnjs.cloudflare.com",
    "unpkg.com",
    "radiantmediatechs.com",
    "jwpsrv.com",
    "jwpcdn.com",
)

NOISE_PATH_SUBSTRINGS = (
    "/tracker",
    "/collect",
    "/beacon",
    "/telemetry",
    "/decision",
    "/ping",
    "/pixel",
    "/impression",
    "/tweet-result",
    "/adserver",
    "/vast",
    "/vmap",
    "/analytics",
    "/metrics",
    "/events",
    "/log/",
    "/cdn-cgi/",
)

STATIC_ASSET_EXTS = (
    ".js", ".mjs", ".cjs", ".css", ".png", ".jpg", ".jpeg", ".gif",
    ".svg", ".ico", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".webp",
    ".avif", ".json", ".map", ".wasm", ".vtt", ".srt", ".ass", ".ssa",
    ".mp4", ".webm", ".mkv", ".avi", ".flv", ".mov", ".html", ".htm",
    ".txt", ".pdf", ".zip", ".rar", ".tsv",
)

SEGMENT_EXTS = (
    ".ts", ".m4s", ".m4a", ".m4v", ".cmfa", ".cmfv", ".aac", ".mp3", ".init",
)

PROXY_PARAM_NAMES = ("url", "src", "stream", "file", "link", "target", "u")

HLS_MIME_SUBSTRINGS = (
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "audio/mpegurl",
    "audio/x-mpegurl",
    "vnd.apple.mpegurl",
)

DASH_MIME_SUBSTRINGS = (
    "application/dash+xml",
)

BAD_WORD_RE = re.compile(
    r"(?:^|[^a-z0-9])(default|fallback|promo|preroll|ads?|banner|trailer|teaser|sample|test|placeholder)(?:$|[^a-z0-9])",
    re.IGNORECASE,
)

TEMPLATE_PLACEHOLDER_RE = re.compile(
    r"(\{[a-zA-Z0-9_]+\}|%7[bB][a-zA-Z0-9_]+%7[dD]|\$\{[^}]+\}|<[^>]+>)"
)

URL_IN_TEXT_RE = re.compile(
    r"""https?://[^\s"'<>\\`\]]+""",
    re.IGNORECASE,
)

STREAM_EXT_IN_TEXT_RE = re.compile(
    r"""https?://[^\s"'<>\\`\]]+\.(?:m3u8|mpd|m3u|ts|m4s)(?:\?[^\s"'<>\\`\]]*)?""",
    re.IGNORECASE,
)

CHALLENGE_TITLES = (
    "just a moment",
    "attention required",
    "checking your browser",
    "ddos-guard",
    "access denied",
    "bot verification",
    "please wait...",
)

LEGAL_OR_GEO_TITLES = (
    "unavailable for legal reasons",
    "not available in your country",
    "geo-blocked",
    "geoblocked",
    "content unavailable",
)

PLAY_SELECTORS = (
    "button[aria-label*='play' i]",
    "button[title*='play' i]",
    ".vjs-big-play-button",
    ".jw-icon-display",
    ".jw-display-icon-container",
    ".plyr__control--overlaid",
    ".fp-play",
    ".rmp-overlay-button",
    ".rmp-play-button",
    ".dplayer-play-icon",
    ".xgplayer-start",
    ".play-btn",
    ".btn-play",
    "#play-button",
    "#play",
    "video",
)

PLAYABLE_DRM_KEY_METHODS = ("NONE", "AES-128")

# Normalized keyword aliases for Arabic / English channel names
AR_KEYWORD_ALIASES: dict[str, tuple[str, ...]] = {
    "الأردني": ("jordan", "jrtv", "jordanhd", "jordantv"),
    "الاردني": ("jordan", "jrtv", "jordanhd", "jordantv"),
    "الرياضية": ("sport", "sports", "jordansport", "jordansporthd"),
    "رياضة": ("sport", "sports"),
    "المملكة": ("mamlaka", "almamlaka"),
    "رؤيا": ("roya", "royatv"),
    "الإخبارية": ("news", "royanews", "ekhbariya", "akhbar"),
    "الاخبارية": ("news", "royanews", "ekhbariya", "akhbar"),
    "القرآن": ("quran", "ksaquran"),
    "القران": ("quran", "ksaquran"),
    "السنة": ("sunna", "sunnah", "ksasunna"),
    "النبوية": ("sunna", "sunnah", "ksasunna"),
    "راديو": ("radio",),
    "إذاعة": ("radio",),
    "اذاعة": ("radio",),
}

# Provenance weights (higher = stronger evidence that this stream is actively used by the page)
PROVENANCE_WEIGHTS: dict[str, int] = {
    "network_manifest": 45,
    "promoted_variant": 42,
    "yt_dlp_manifest": 35,
    "dom_video": 28,
    "network_req": 20,
    "yt_dlp_format": 18,
    "proxy_direct": 16,
    "api_json": 5,
    "response_body": 4,
    "dom_script": 3,
    "dom_atob": 2,
    "dom_resource": 10,
}

# Source priority when deciding which candidate URLs to spend HTTP probes on
SOURCE_PRELIM_BOOST = (
    "network_manifest",
    "promoted_variant",
    "yt_dlp_manifest",
    "dom_video",
    "network_req",
    "yt_dlp_format",
    "proxy_direct",
)


@dataclass
class Candidate:
    url: str
    sources: set[str] = field(default_factory=set)
    referer: str | None = None
    origin: str | None = None
    origin_omitted: bool = False
    user_agent: str | None = None
    status_code: int | None = None
    content_type: str | None = None
    is_master: bool = False
    is_live: bool | None = None
    has_drm: bool = False
    encryption: str | None = None
    variants_count: int = 0
    max_height: int | None = None
    bandwidth: int | None = None
    child_hits: int = 0
    first_seen_order: int = 0
    stream_type: str | None = None  # "hls" or "dash"
    first_variant_url: str | None = None
    variant_urls: list[dict[str, Any]] = field(default_factory=list)
    first_segment_url: str | None = None
    # Standalone verification (Android-like HTTP probe)
    verified: bool = False
    verify_http: int | None = None
    verify_error: str | None = None
    verify_hls_ok: bool = False
    first_segment_ok: bool | None = None
    requires_headers: bool | None = None
    used_cookie: bool = False
    tls_insecure: bool = False
    final_url: str | None = None
    token_exp: int | None = None
    probe_ms: int | None = None
    from_proxy_url: str | None = None
    cookie_header: str | None = None
    sibling_matched: bool = False
    verified_referer: str | None = None
    verified_origin: str | None = None
    verified_ua: str | None = None

    def effective_url(self) -> str:
        return self.final_url or self.url


def unescape_url(raw: str) -> str:
    if not raw:
        return ""
    s = html.unescape(raw.strip())
    # Repeatedly decode common JS/JSON escapes
    s = (
        s.replace("\\u002F", "/")
        .replace("\\u002f", "/")
        .replace("\\u0026", "&")
        .replace("\\u003d", "=")
        .replace("\\u003D", "=")
        .replace("\\u003f", "?")
        .replace("\\u003F", "?")
        .replace("\\x2f", "/")
        .replace("\\x2F", "/")
        .replace("\\x26", "&")
        .replace("\\/", "/")
    )
    return s.strip().rstrip("\"',;)>\\")


def has_template_placeholder(url: str) -> bool:
    if not url:
        return False
    return bool(TEMPLATE_PLACEHOLDER_RE.search(url))


def is_noise_url(url: str) -> bool:
    if not url:
        return True
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    if any(tok in host for tok in NOISE_HOST_SUBSTRINGS):
        return True
    if any(tok in path for tok in NOISE_PATH_SUBSTRINGS):
        return True
    return False


def is_segment_url(url: str) -> bool:
    if not url:
        return False
    path = urlparse(url).path.lower()
    return any(path.endswith(ext) for ext in SEGMENT_EXTS)


def has_static_asset_ext(url: str) -> bool:
    if not url:
        return False
    path = urlparse(url).path.lower()
    return any(path.endswith(ext) for ext in STATIC_ASSET_EXTS)


def extract_proxy_inner_url(url: str) -> str | None:
    if not url or is_noise_url(url):
        return None
    parsed = urlparse(url)
    path = (parsed.path or "").lower()
    qs = parse_qs(parsed.query)
    # Require proxy-like endpoint path or exact "url" param without noise path
    looks_like_proxy_path = any(
        k in path for k in ("proxy", "stream", "hls", "live", "play", "m3u8", "api/")
    )
    for key in PROXY_PARAM_NAMES:
        values = qs.get(key)
        if not values:
            continue
        inner = unescape_url(unquote(values[0]))
        if not inner.lower().startswith(("http://", "https://")):
            continue
        if key != "url" and not looks_like_proxy_path:
            continue
        if is_noise_url(inner) or has_template_placeholder(inner):
            continue
        inner_lower = inner.lower()
        if any(tok in inner_lower for tok in (".m3u8", ".mpd", "playlist.m3u8", "manifest", "chunklist")):
            return inner
        if "/live/" in inner_lower and not has_static_asset_ext(inner):
            return inner
    return None


def is_proxy_stream_url(url: str) -> bool:
    return extract_proxy_inner_url(url) is not None


def looks_like_stream(url: str) -> bool:
    if not url:
        return False
    cleaned = unescape_url(url)
    lower = cleaned.lower()
    if not lower.startswith(("http://", "https://")):
        return False
    if has_template_placeholder(cleaned):
        return False
    if is_noise_url(cleaned):
        return False

    # Genuine proxy endpoint carrying an inner stream URL
    inner = extract_proxy_inner_url(cleaned)
    if inner:
        return not is_segment_url(inner) and not has_static_asset_ext(inner)

    # Raw media segments are tracked only for parent correlation, never as standalone streams
    if is_segment_url(cleaned):
        return False

    # Static assets (hls.min.js, index.js, styles.css, images, manifest.json, etc.) NEVER pass
    if has_static_asset_ext(cleaned):
        return False

    parsed = urlparse(cleaned)
    path = (parsed.path or "").lower()
    query = (parsed.query or "").lower()

    if path.endswith(".m3u8") or ".m3u8" in path:
        return True
    if path.endswith(".mpd") or ".mpd" in path:
        return True
    if "format=m3u8" in query or "type=m3u8" in query or "format=hls" in query:
        return True
    if "format=mpd" in query or "format=dash" in query:
        return True
    if any(tok in path for tok in ("chunklist", "manifest.m3u8", "/manifest/", "playlist.m3u8", "playlist_dvr")):
        return True
    if path.endswith("/manifest") and ("video" in path or "hls" in path or "dash" in path or "live" in path):
        return True
    if "/live/" in path and any(k in path for k in ("m3u8", "mpd", "playlist", "index", "master")):
        return True
    return False


def is_likely_child_playlist(url: str) -> bool:
    lower = urlparse(url).path.lower()
    if not lower.endswith(".m3u8") and ".m3u8" not in lower:
        return False
    return bool(
        re.search(r"(chunks|chunklist|_(?:\d{3,4}p|hd|sd|ld|source|audio)|/(?:\d{3,4}p)/out\.m3u8|out\.m3u8)", lower)
    )


def is_master_path(url: str) -> bool:
    target = extract_proxy_inner_url(url) or url
    path = urlparse(target).path.lower()
    if is_likely_child_playlist(target):
        return False
    if path.endswith(".m3u8") or ".m3u8" in path:
        return any(tok in path for tok in ("master", "playlist", "index", "live", ".smil"))
    return False


def build_referer(source_url: str, final_page_url: str | None) -> str:
    target = final_page_url or source_url
    parsed = urlparse(target)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}/"
    return source_url


def build_origin(target_url: str | None) -> str | None:
    if not target_url:
        return None
    parsed = urlparse(target_url)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return None


def is_challenge_title(title: str | None) -> bool:
    if not title:
        return False
    t = title.strip().lower()
    return any(k in t for k in CHALLENGE_TITLES)


def is_legal_or_geo_title(title: str | None) -> bool:
    if not title:
        return False
    t = title.strip().lower()
    return any(k in t for k in LEGAL_OR_GEO_TITLES)


def extract_channel_num(source_url: str) -> str | None:
    qs = parse_qs(urlparse(source_url).query)
    for key in ("tv", "channel", "ch", "id"):
        if key in qs and qs[key]:
            val = str(qs[key][0]).strip()
            if val.isdigit():
                return val
    m = re.search(
        r"(?:^|[^a-z0-9])(?:tv|channel|ch|live)[=_-]?(\d+)(?:$|[^0-9])",
        source_url,
        flags=re.IGNORECASE,
    )
    return m.group(1) if m else None


def matches_channel_num(url: str, channel_num: str | None) -> bool:
    if not channel_num:
        return False
    target = unquote(extract_proxy_inner_url(url) or url)
    # Require digit boundaries so "1" never matches "10", "1080", timestamps, etc.
    return bool(re.search(rf"(?<![0-9]){re.escape(channel_num)}(?![0-9])", target))


def extract_channel_profile(ch_id: str | None, channel_name: str | None, source_url: str) -> dict[str, Any]:
    tokens: set[str] = set()
    id_text = (ch_id or "").lower()
    name_text = (channel_name or "").strip()
    url_text = unquote(source_url or "").lower()

    for raw_tok in re.split(r"[^a-z0-9]+", id_text):
        if len(raw_tok) >= 3 and raw_tok not in ("live", "stream", "channel", "com", "www", "net", "org"):
            tokens.add(raw_tok)
            if raw_tok in ("sa", "jo", "tv"):
                tokens.discard(raw_tok)

    # Add URL path slugs
    path_slugs = re.split(r"[^a-z0-9]+", urlparse(url_text).path)
    for slug in path_slugs:
        if len(slug) >= 4 and slug not in ("live", "stream", "watch", "izle", "index", "player", "video"):
            tokens.add(slug)

    # Arabic alias mapping
    for ar_word, aliases in AR_KEYWORD_ALIASES.items():
        if ar_word in name_text:
            tokens.update(aliases)

    combined = f"{id_text} {name_text.lower()} {url_text}"
    wants_sport = any(k in combined for k in ("sport", "رياض", "alwan"))
    wants_news = any(k in combined for k in ("news", "اخبار", "إخبار", "ekhbariya"))
    wants_radio = any(k in combined for k in ("radio", "اذاع", "إذاع", "راديو", "fm"))

    # Add useful composite tokens (e.g. "jordan" + "sport" -> "jordansport")
    if "jordan" in tokens and wants_sport:
        tokens.update(("jordansport", "jordansporthd"))
    if "roya" in tokens and wants_news:
        tokens.update(("royanews", "royanewslive"))
    if "roya" in tokens and not wants_news:
        tokens.update(("royatv", "royatvlive"))

    return {
        "tokens": tokens,
        "wants_sport": wants_sport,
        "wants_news": wants_news,
        "wants_radio": wants_radio,
        "channel_num": extract_channel_num(source_url),
    }


def safe_b64decode(data: str) -> bytes | None:
    cleaned = re.sub(r"\s+", "", data or "")
    if not cleaned:
        return None
    # Handle URL-safe base64 too
    cleaned = cleaned.replace("-", "+").replace("_", "/")
    pad_len = (-len(cleaned)) % 4
    if pad_len == 3:
        return None
    try:
        return base64.b64decode(cleaned + ("=" * pad_len))
    except Exception:
        return None


def extract_token_exp(url: str) -> int | None:
    if not url:
        return None
    target = extract_proxy_inner_url(url) or url
    # Akamai hdnts=/hdntl= exp=1798979344
    m = re.search(r"(?:^|[~&?;=/])exp=(\d{10,12})(?:$|[~&?;/])", target, flags=re.IGNORECASE)
    if m:
        return int(m.group(1))
    # Generic expires= query param
    m = re.search(r"[?&](?:expires|expire|exp_time|valid_until)=(\d{10,12})(?:&|$)", target, flags=re.IGNORECASE)
    if m:
        return int(m.group(1))
    # JWT in URL path or query (e.g., Brightcove path token)
    for seg in re.findall(r"eyJ[A-Za-z0-9_-]{10,}\.([A-Za-z0-9_-]{10,})\.[A-Za-z0-9_-]{10,}", target):
        decoded = safe_b64decode(seg)
        if not decoded:
            continue
        try:
            payload = json.loads(decoded.decode("utf-8", errors="ignore"))
            exp = payload.get("exp")
            if isinstance(exp, (int, float)) and exp > 1_000_000_000:
                return int(exp)
        except Exception:
            pass
    return None


def format_android_uri(
    stream_url: str,
    user_agent: str | None = None,
    referer: str | None = None,
    origin: str | None = None,
    cookie: str | None = None,
) -> str:
    """Format stream URL compatible with PlayerActivity.java (`url|hdr:ua=...&ref=...&org=...&ck=...`)."""
    parts: list[str] = []
    if user_agent:
        parts.append(f"ua={quote(user_agent, safe='')}")
    if referer:
        parts.append(f"ref={quote(referer, safe='')}")
    if origin:
        parts.append(f"org={quote(origin, safe='')}")
    if cookie:
        parts.append(f"ck={quote(cookie, safe='')}")
    return f"{stream_url}|hdr:{'&'.join(parts)}" if parts else stream_url


def extract_session_tokens(url: str) -> set[str]:
    tokens: set[str] = set()
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    for key in ("rid", "token", "sid", "session", "hdnts", "hdntl"):
        vals = qs.get(key)
        if vals and vals[0]:
            tokens.add(f"{key}={vals[0][:40]}")
    for m in re.findall(r"(hdntl|hdnts)=([^/&]+)", url, flags=re.IGNORECASE):
        tokens.add(f"{m[0].lower()}={m[1][:40]}")
    return tokens


def url_dir_prefix(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path
    parent = path.rsplit("/", 1)[0] if "/" in path else ""
    return f"{parsed.scheme}://{parsed.netloc}{parent}".lower()


def parse_hls_manifest(body: str, base_url: str) -> dict[str, Any]:
    """Parse HLS M3U8 manifest body for master/variant/live/DRM/resolution metadata."""
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    if not lines or not lines[0].startswith("#EXTM3U"):
        return {"ok": False}

    is_master = False
    is_live = True
    has_drm = False
    encryption: str | None = None
    variants_count = 0
    max_height = 0
    max_bandwidth = 0
    best_variant_url: str | None = None
    best_variant_score = -1
    variant_urls: list[dict[str, Any]] = []
    first_segment_url: str | None = None

    pending_inf: dict[str, Any] | None = None
    expect_segment = False

    for ln in lines:
        if ln.startswith("#EXT-X-ENDLIST"):
            is_live = False
        elif ln.startswith("#EXT-X-KEY:") or ln.startswith("#EXT-X-SESSION-KEY:"):
            mm = re.search(r'METHOD=([^,\s"]+)', ln, flags=re.IGNORECASE)
            method = (mm.group(1).upper() if mm else "UNKNOWN")
            encryption = method
            if method not in PLAYABLE_DRM_KEY_METHODS:
                has_drm = True
            if re.search(r"(com\.widevine|com\.microsoft\.playready|com\.apple\.streamingkeydelivery|skd://)", ln, re.IGNORECASE):
                has_drm = True
        elif ln.startswith("#EXT-X-STREAM-INF:"):
            is_master = True
            variants_count += 1
            bw_m = re.search(r"BANDWIDTH=(\d+)", ln)
            res_m = re.search(r"RESOLUTION=(\d+)x(\d+)", ln)
            bw = int(bw_m.group(1)) if bw_m else 0
            height = int(res_m.group(2)) if res_m else 0
            if bw > max_bandwidth:
                max_bandwidth = bw
            if height > max_height:
                max_height = height
            pending_inf = {"bw": bw, "height": height}
        elif ln.startswith("#EXTINF:"):
            expect_segment = True
        elif not ln.startswith("#"):
            resolved = urljoin(base_url, ln)
            if pending_inf is not None:
                # Prefer highest reasonable resolution (prefer <= 1080p for Android compatibility)
                h = pending_inf["height"]
                bw = pending_inf["bw"]
                if not h:
                    hm = re.search(r"(?:^|[^0-9])(2160|1440|1080|720|576|540|480|360|240|144)p(?:$|[^a-z0-9])", resolved, re.IGNORECASE)
                    if hm:
                        h = int(hm.group(1))
                        if h > max_height:
                            max_height = h
                variant_urls.append({"url": resolved, "height": h or None, "bw": bw or None})
                rank = (1_000_000 if 480 <= h <= 1080 else 0) + h * 100 + (bw // 1000)
                if rank > best_variant_score:
                    best_variant_score = rank
                    best_variant_url = resolved
                pending_inf = None
            elif expect_segment and not first_segment_url:
                first_segment_url = resolved
                expect_segment = False

    return {
        "ok": True,
        "stream_type": "hls",
        "is_master": is_master,
        "is_live": is_live,
        "has_drm": has_drm,
        "encryption": encryption,
        "variants_count": variants_count,
        "max_height": max_height or None,
        "bandwidth": max_bandwidth or None,
        "first_variant_url": best_variant_url,
        "variant_urls": variant_urls,
        "first_segment_url": first_segment_url,
    }


def parse_dash_manifest(body: str) -> dict[str, Any]:
    snippet = body[:65536]
    if "<MPD" not in snippet and "<mpd" not in snippet:
        return {"ok": False}
    is_live = bool(re.search(r'type=["\']dynamic["\']', snippet, flags=re.IGNORECASE))
    has_drm = bool(re.search(r"<ContentProtection\b", snippet, flags=re.IGNORECASE))
    heights = [int(h) for h in re.findall(r'height=["\'](\d+)["\']', snippet, flags=re.IGNORECASE) if h.isdigit()]
    bws = [int(b) for b in re.findall(r'bandwidth=["\'](\d+)["\']', snippet, flags=re.IGNORECASE) if b.isdigit()]
    return {
        "ok": True,
        "stream_type": "dash",
        "is_master": True,
        "is_live": is_live,
        "has_drm": has_drm,
        "encryption": "drm" if has_drm else None,
        "variants_count": len(re.findall(r"<Representation\b", snippet, flags=re.IGNORECASE)),
        "max_height": max(heights) if heights else None,
        "bandwidth": max(bws) if bws else None,
        "first_variant_url": None,
        "first_segment_url": None,
    }


def apply_manifest_info(cand: Candidate, info: dict[str, Any]):
    if not info or not info.get("ok"):
        return
    cand.stream_type = info.get("stream_type") or cand.stream_type
    cand.is_master = bool(info.get("is_master"))
    if info.get("is_live") is not None:
        cand.is_live = bool(info.get("is_live"))
    if info.get("has_drm"):
        cand.has_drm = True
    if info.get("encryption"):
        cand.encryption = info.get("encryption")
    if info.get("variants_count"):
        cand.variants_count = max(cand.variants_count, int(info["variants_count"]))
    if info.get("max_height"):
        cand.max_height = max(cand.max_height or 0, int(info["max_height"]))
    if info.get("bandwidth"):
        cand.bandwidth = max(cand.bandwidth or 0, int(info["bandwidth"]))
    if info.get("first_variant_url") and not cand.first_variant_url:
        cand.first_variant_url = info["first_variant_url"]
    if info.get("variant_urls"):
        cand.variant_urls = list(info["variant_urls"])
    if info.get("first_segment_url") and not cand.first_segment_url:
        cand.first_segment_url = info["first_segment_url"]


class _LimitedRedirectHandler(HTTPRedirectHandler):
    def __init__(self, max_redirects: int = 5):
        self.max_redirects = max_redirects
        self.count = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.count += 1
        if self.count > self.max_redirects:
            raise HTTPError(newurl, code, "Too many redirects", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _http_fetch(
    url: str,
    headers: dict[str, str],
    timeout: float = PROBE_TIMEOUT,
    max_bytes: int = MAX_MANIFEST_BYTES,
    verify_tls: bool = True,
) -> tuple[int | None, str, str, bytes, str | None]:
    ctx = ssl.create_default_context() if verify_tls else ssl._create_unverified_context()
    opener = build_opener(_LimitedRedirectHandler(5), HTTPSHandler(context=ctx))
    req = Request(url, headers=headers, method="GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            final_url = resp.geturl() or url
            ct = (resp.headers.get("Content-Type") or "").lower()
            data = resp.read(max_bytes)
            return int(status), final_url, ct, data, None
    except HTTPError as e:
        return int(e.code), url, (e.headers.get("Content-Type") or "").lower() if e.headers else "", b"", f"http_{e.code}"
    except URLError as e:
        return None, url, "", b"", f"url_error:{e.reason}"
    except Exception as e:
        return None, url, "", b"", f"err:{type(e).__name__}"


def _build_probe_headers(
    user_agent: str | None,
    referer: str | None = None,
    origin: str | None = None,
    cookie: str | None = None,
    byte_range: bool = False,
) -> dict[str, str]:
    h = {
        "User-Agent": user_agent or DEFAULT_USER_AGENT,
        "Accept": "*/*",
        "Accept-Language": "ar,en-US;q=0.9,en;q=0.8",
    }
    if referer:
        h["Referer"] = referer
    if origin:
        h["Origin"] = origin
    if cookie:
        h["Cookie"] = cookie
    if byte_range:
        h["Range"] = "bytes=0-2047"
    return h


def verify_candidate(cand: Candidate, fallback_referer: str, cookie_header: str | None = None) -> None:
    """Verify a candidate URL via standalone HTTP request simulating an Android player."""
    t0 = time.monotonic()
    ua = cand.user_agent or DEFAULT_USER_AGENT
    ref = cand.referer or fallback_referer
    org = None if cand.origin_omitted else (cand.origin or build_origin(ref))
    used_org = org

    headers = _build_probe_headers(ua, ref, used_org)
    status, final_url, ct, data, err = _http_fetch(cand.url, headers, verify_tls=True)

    # Retry once with insecure TLS only if TLS verification failed (record it clearly)
    if err and "CERTIFICATE_VERIFY_FAILED" in err.upper():
        status, final_url, ct, data, err = _http_fetch(cand.url, headers, verify_tls=False)
        if status and 200 <= status < 400:
            cand.tls_insecure = True

    # Retry without Origin if 401/403 (e.g. Akamai hdntl minted without Origin returns 403 when Origin is sent!)
    if status in (401, 403) and used_org is not None:
        no_org_headers = _build_probe_headers(ua, ref, None)
        no_status, no_final, no_ct, no_data, no_err = _http_fetch(
            cand.url, no_org_headers, verify_tls=not cand.tls_insecure
        )
        if no_status and 200 <= no_status < 400:
            status, final_url, ct, data, err = no_status, no_final, no_ct, no_data, no_err
            used_org = None
            cand.origin = None
            cand.origin_omitted = True

    # Retry once with browser cookies if standalone header request got 401/403
    if status in (401, 403) and cookie_header:
        c_headers = _build_probe_headers(ua, ref, used_org, cookie=cookie_header)
        c_status, c_final, c_ct, c_data, c_err = _http_fetch(
            cand.url, c_headers, verify_tls=not cand.tls_insecure
        )
        if c_status and 200 <= c_status < 400:
            status, final_url, ct, data, err = c_status, c_final, c_ct, c_data, c_err
            cand.used_cookie = True
            cand.cookie_header = cookie_header

    cand.verified = True
    cand.verify_http = status
    cand.verify_error = err
    cand.probe_ms = int((time.monotonic() - t0) * 1000)

    if not status or not (200 <= status < 400) or not data:
        return

    cand.final_url = final_url
    cand.content_type = ct or cand.content_type
    cand.token_exp = extract_token_exp(final_url) or extract_token_exp(cand.url) or cand.token_exp
    cand.verified_ua = ua
    cand.verified_referer = ref
    cand.verified_origin = used_org

    text = data.decode("utf-8", errors="ignore").lstrip()
    if text.startswith("#EXTM3U"):
        info = parse_hls_manifest(text, final_url)
        if info.get("ok"):
            cand.verify_hls_ok = True
            apply_manifest_info(cand, info)
    elif "<MPD" in text[:4096] or "<mpd" in text[:4096] or any(m in ct for m in DASH_MIME_SUBSTRINGS):
        info = parse_dash_manifest(text)
        if info.get("ok"):
            cand.verify_hls_ok = True
            apply_manifest_info(cand, info)
    else:
        cand.verify_error = "not_a_manifest"
        return

    # Verify one media playlist / first segment so 403 token-bound segments are caught!
    if cand.stream_type == "hls" and not cand.has_drm:
        seg_url = cand.first_segment_url
        if cand.is_master and cand.first_variant_url:
            v_headers = _build_probe_headers(ua, ref, used_org, cookie=cand.cookie_header)
            v_status, v_final, _, v_data, _ = _http_fetch(
                cand.first_variant_url, v_headers, timeout=min(PROBE_TIMEOUT, 5.0), verify_tls=not cand.tls_insecure
            )
            if v_status and 200 <= v_status < 400 and v_data:
                v_info = parse_hls_manifest(v_data.decode("utf-8", errors="ignore").lstrip(), v_final)
                if v_info.get("ok"):
                    if v_info.get("is_live") is not None:
                        cand.is_live = bool(v_info["is_live"])
                    if v_info.get("has_drm"):
                        cand.has_drm = True
                        cand.encryption = v_info.get("encryption") or cand.encryption
                    seg_url = v_info.get("first_segment_url")
            else:
                cand.first_segment_ok = False
                return

        if seg_url:
            s_headers = _build_probe_headers(ua, ref, used_org, cookie=cand.cookie_header, byte_range=True)
            s_status, _, _, s_data, _ = _http_fetch(
                seg_url,
                s_headers,
                timeout=min(PROBE_TIMEOUT, 5.0),
                max_bytes=2048,
                verify_tls=not cand.tls_insecure,
            )
            cand.first_segment_ok = bool(s_status and 200 <= s_status < 400 and len(s_data) > 0)


def promote_long_lived_variants(
    candidates: dict[str, Candidate],
    record_candidate,
    fallback_referer: str,
    cookie_header: str | None = None,
) -> list[Candidate]:
    """Promote durable variant URLs (e.g. 24h Akamai hdntl=) discovered inside short-lived masters (e.g. 20s hdnts=)."""
    now = int(time.time())
    promoted: list[Candidate] = []
    for cand in list(candidates.values()):
        if not (cand.verify_hls_ok and cand.is_master and not cand.has_drm and cand.variant_urls):
            continue
        master_exp = cand.token_exp
        if master_exp is None or (master_exp - now) >= SHORT_TOKEN_TTL_SECONDS:
            continue
        for vinfo in cand.variant_urls:
            v_url = vinfo.get("url")
            if not v_url:
                continue
            v_exp = extract_token_exp(v_url)
            if not v_exp or v_exp < (now + SHORT_TOKEN_TTL_SECONDS) or v_exp <= (master_exp + 300):
                continue
            v_cand = record_candidate(
                v_url,
                "promoted_variant",
                base_url=cand.effective_url(),
                referer=cand.verified_referer or cand.referer or fallback_referer,
                origin=None if cand.origin_omitted else (cand.verified_origin or cand.origin),
                user_agent=cand.verified_ua or cand.user_agent or DEFAULT_USER_AGENT,
            )
            if not v_cand:
                continue
            if cand.origin_omitted:
                v_cand.origin_omitted = True
                v_cand.origin = None
            elif cand.verified_origin:
                v_cand.origin = cand.verified_origin
                v_cand.origin_omitted = False
            if cand.verified_ua:
                v_cand.user_agent = cand.verified_ua
            if cand.verified_referer:
                v_cand.referer = cand.verified_referer
            if vinfo.get("height"):
                v_cand.max_height = max(v_cand.max_height or 0, int(vinfo["height"]))
            if vinfo.get("bw"):
                v_cand.bandwidth = max(v_cand.bandwidth or 0, int(vinfo["bw"]))
            if cand.is_live is not None and v_cand.is_live is None:
                v_cand.is_live = cand.is_live
            if not v_cand.verified:
                verify_candidate(v_cand, fallback_referer, cookie_header=cookie_header or cand.cookie_header)
            promoted.append(v_cand)
    return promoted


def check_requires_headers(cand: Candidate) -> bool | None:
    if not cand.verify_hls_ok:
        return None
    if cand.used_cookie:
        return True
    # Use a generic player UA with no Origin/Referer/Cookie so UA-bound tokens (e.g. Akamai hdntl)
    # are accurately flagged as requiring exact headers.
    status, _, _, data, _ = _http_fetch(
        cand.effective_url(),
        {"User-Agent": GENERIC_PLAYER_UA},
        timeout=min(PROBE_TIMEOUT, 4.0),
        max_bytes=4096,
        verify_tls=not cand.tls_insecure,
    )
    if status and 200 <= status < 400 and data:
        txt = data.decode("utf-8", errors="ignore").lstrip()
        if txt.startswith("#EXTM3U") or "<MPD" in txt[:2048] or "<mpd" in txt[:2048]:
            return False
    return True


def score_candidate(
    cand: Candidate,
    profile: dict[str, Any],
    total: int = 1,
    include_verification: bool = True,
) -> int:
    url = cand.effective_url()
    lower = url.lower()
    inner = extract_proxy_inner_url(url)
    inner_lower = (inner or url).lower()
    inner_parsed = urlparse(inner or url)
    path_lower = inner_parsed.path.lower()
    s = 0

    # Provenance score: take strongest source + small bonus for corroborating sources
    if cand.sources:
        best_prov = max(PROVENANCE_WEIGHTS.get(src, 0) for src in cand.sources)
        s += best_prov + min((len(cand.sources) - 1) * 4, 12)

    # Strongest signal in multi-channel pages (like JRTV): browser actually requested child segments/variants!
    if cand.child_hits > 0:
        s += 40 + min(cand.child_hits * 6, 30)

    # Verification results (dominant when available)
    if include_verification and cand.verified:
        if cand.verify_hls_ok:
            s += 60
        elif cand.verify_http and cand.verify_http >= 400:
            s -= 80
        elif cand.verify_error == "not_a_manifest":
            s -= 75
        else:
            s -= 40

        if cand.first_segment_ok is True:
            s += 30
        elif cand.first_segment_ok is False:
            s -= 50

        if cand.used_cookie:
            # Prefer streams that work without browser session cookies on Android players
            s -= 18
        if cand.tls_insecure:
            s -= 10

    # Direct vs proxy: direct stream is strongly preferred over fragile 3rd-party web proxies
    if inner:
        s -= 8
    elif "proxy_direct" in cand.sources:
        s += 8

    # Manifest format
    if ".m3u8" in path_lower or cand.stream_type == "hls":
        s += 18
    elif ".mpd" in path_lower or cand.stream_type == "dash":
        s += 14

    # Live vs VOD
    if cand.is_live is True:
        s += 22
    elif cand.is_live is False:
        s -= 50

    # DRM penalty (non-clear DRM won't play in generic Android IPTV players)
    if cand.has_drm:
        s -= 120
    elif cand.encryption == "AES-128":
        s -= 5

    # Master vs variant & resolution
    if cand.is_master or is_master_path(url):
        s += 25
    elif is_likely_child_playlist(url):
        s -= 18

    if cand.max_height:
        if cand.max_height >= 720:
            s += 14
        elif cand.max_height >= 480:
            s += 8
        elif cand.max_height <= 360:
            s -= 12
    else:
        if re.search(r"(?:^|[^0-9])(1080p|720p|fhd|hd)(?:$|[^a-z0-9])", path_lower):
            s += 6
        elif re.search(r"(?:^|[^0-9])(360p|240p|144p|ld)(?:$|[^a-z0-9])", path_lower):
            s -= 10

    # Inner URL port check (fixes bug checking outer proxy port)
    if inner_parsed.port in (None, 80, 443):
        s += 6
    else:
        s -= 10

    # Channel keyword / sibling mismatch scoring
    tokens: set[str] = profile.get("tokens") or set()
    url_words = set(re.split(r"[^a-z0-9]+", unquote(inner_lower)))
    token_hits = 0
    for tok in tokens:
        if len(tok) >= 4 and tok in path_lower:
            token_hits += 1
    if token_hits:
        s += min(token_hits * 22, 44)
        cand.sibling_matched = True

    if profile.get("wants_sport"):
        if "sport" in path_lower:
            s += 25
    else:
        if "sport" in url_words:
            s -= 20

    if profile.get("wants_news"):
        if "news" in path_lower or "akhbar" in path_lower:
            s += 25
    else:
        if "news" in url_words and "roya" in tokens:
            s -= 20

    if not profile.get("wants_radio") and "radio" in path_lower:
        s -= 35

    # Strict digit-boundary channel number match
    ch_num = profile.get("channel_num")
    if ch_num and matches_channel_num(url, ch_num):
        s += 25

    # Bad/promo/fallback word penalty (word-boundary only!)
    if BAD_WORD_RE.search(inner_lower):
        s -= 20

    # Penalize expired and short-lived tokens (e.g. Akamai hdnts= expires in ~2-30s);
    # reward durable tokens (e.g. Akamai hdntl= valid for 24h).
    if cand.token_exp:
        ttl = cand.token_exp - int(time.time())
        if ttl <= 0:
            s -= 120
        elif ttl < VERY_SHORT_TOKEN_TTL_SECONDS:
            s -= 95
        elif ttl < SHORT_TOKEN_TTL_SECONDS:
            s -= 45
        elif ttl >= 6 * 3600:
            s += 12

    # Tiny tie-breaker favoring later-captured active requests slightly
    if total > 1:
        s += min(int((cand.first_seen_order / max(1, total)) * 4), 4)

    return s


def rank_candidates(
    candidates: dict[str, Candidate],
    profile: dict[str, Any],
    include_verification: bool = True,
) -> list[Candidate]:
    items = list(candidates.values())
    total = len(items)
    scored = [
        (score_candidate(c, profile, total=total, include_verification=include_verification), c.child_hits, c.first_seen_order, c)
        for c in items
    ]
    scored.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return [item[3] for item in scored]


def extract_urls_from_json(obj: Any, found: list[str], depth: int = 0):
    if depth > 8 or len(found) > 200:
        return
    if isinstance(obj, str):
        if "http://" in obj or "https://" in obj:
            for m in URL_IN_TEXT_RE.findall(obj):
                found.append(unescape_url(m))
    elif isinstance(obj, dict):
        for v in obj.values():
            extract_urls_from_json(v, found, depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            extract_urls_from_json(item, found, depth + 1)


def click_channel_button(page, channel_name: str | None, channel_num: str | None):
    if not channel_name and not channel_num:
        return False

    js_click = """({ chName, chNum }) => {
        const escapeRe = (s) => s.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&');
        const targetName = (chName || '').trim().toLowerCase();
        const targetNum = (chNum || '').trim();
        const numRe = targetNum ? new RegExp('(?:^|[^0-9])' + escapeRe(targetNum) + '(?:$|[^0-9])') : null;
        const candidates = Array.from(document.querySelectorAll('button, a, div, span, li, .channel-item, .tv-item'));

        const matches = [];
        for (const el of candidates) {
            const rect = el.getBoundingClientRect();
            if (!rect || rect.width === 0 || rect.height === 0) continue;
            const text = (el.innerText || el.textContent || '').trim();
            const textLower = text.toLowerCase();
            if (!text || text.length > 100) continue;

            const attrs = [
                el.getAttribute('data-channel') || '',
                el.getAttribute('data-ch') || '',
                el.getAttribute('data-tv') || '',
                el.getAttribute('href') || '',
                el.getAttribute('onclick') || '',
                el.id || '',
                typeof el.className === 'string' ? el.className : ''
            ].join(' ');

            const nameMatch = targetName && (textLower === targetName || (textLower.length >= 3 && textLower.includes(targetName)));
            const numMatch = numRe && (numRe.test(attrs) || textLower === targetNum);

            if (nameMatch || numMatch) {
                matches.push({ el, area: rect.width * rect.height, nameMatch, numMatch });
            }
        }

        if (!matches.length) return false;
        matches.sort((a, b) => {
            const scoreA = (a.nameMatch ? 25 : 0) + (a.numMatch ? 15 : 0) - Math.min(a.area / 10000, 10);
            const scoreB = (b.nameMatch ? 25 : 0) + (b.numMatch ? 15 : 0) - Math.min(b.area / 10000, 10);
            return scoreB - scoreA;
        });

        try {
            matches[0].el.scrollIntoView({ block: 'center' });
            matches[0].el.click();
            return true;
        } catch (e) {
            return false;
        }
    }"""

    clicked = False
    for frame in [page.main_frame] + [f for f in page.frames if f != page.main_frame]:
        try:
            if frame.evaluate(js_click, {"chName": channel_name, "chNum": channel_num}):
                clicked = True
                break
        except Exception:
            pass

    if clicked:
        page.wait_for_timeout(2500)
    return clicked


def collect_frame_urls(frame, record_candidate):
    try:
        if frame.url and frame.url != "about:blank":
            record_candidate(frame.url, "dom_video", frame.url)
    except Exception:
        pass

    try:
        res = frame.evaluate(
            """() => {
                const videoUrls = [];
                const scriptUrls = [];
                const iframes = [];
                const resourceUrls = [];

                document.querySelectorAll('iframe').forEach(el => {
                    const src = el.getAttribute('src') || el.getAttribute('data-src') || el.getAttribute('data-url') || el.src || '';
                    if (src) iframes.push(src);
                });

                document.querySelectorAll('video, source, audio').forEach(el => {
                    if (el.src) videoUrls.push(el.src);
                    if (el.currentSrc) videoUrls.push(el.currentSrc);
                    for (const attr of ['data-src', 'data-url', 'data-stream', 'data-hls', 'data-player', 'data-setup', 'data-file']) {
                        const v = el.getAttribute(attr);
                        if (v) videoUrls.push(v);
                    }
                });

                document.querySelectorAll('script').forEach(s => {
                    const text = s.textContent || s.innerText || '';
                    if (!text || text.length > 500000) return;
                    const normalized = text.replace(/\\\\u002F/gi, '/').replace(/\\\\\\//g, '/').replace(/\\\\u0026/gi, '&');
                    const urlMatches = normalized.match(/https?:\\/\\/[^"'\\s<>\\\\]+\\.(?:m3u8|mpd|m3u)(?:\\?[^"'\\s<>\\\\]*)?/gi) || [];
                    urlMatches.forEach(u => scriptUrls.push(u));

                    const keyMatches = normalized.match(/(?:file|source|stream|hls|dash|playlist|manifest|m3u8|src|url)\\s*[:=]\\s*["'](https?:\\/\\/[^"']+)["']/gi) || [];
                    keyMatches.forEach(km => {
                        const m = km.match(/["'](https?:\\/\\/[^"']+)["']/);
                        if (m && m[1]) scriptUrls.push(m[1]);
                    });
                });

                const htmlText = (document.documentElement ? document.documentElement.innerHTML : '') || '';
                const normHtml = htmlText.length <= 800000
                    ? htmlText.replace(/\\\\\\//g, '/').replace(/\\\\u002F/gi, '/').replace(/\\\\u0026/gi, '&')
                    : '';
                if (normHtml) {
                    const m3u8Matches = normHtml.match(/https?:\\/\\/[^"'\\s<>\\\\]+\\.m3u8(?:\\?[^"'\\s<>\\\\]*)?/gi) || [];
                    const mpdMatches = normHtml.match(/https?:\\/\\/[^"'\\s<>\\\\]+\\.mpd(?:\\?[^"'\\s<>\\\\]*)?/gi) || [];
                    m3u8Matches.concat(mpdMatches).forEach(u => scriptUrls.push(u));
                }

                const atobMatches = [];
                const b64Regex = /atob\\s*\\(\\s*["']([A-Za-z0-9+\\/_=-]{16,})["']\\s*\\)/gi;
                let m;
                const scanTarget = normHtml || htmlText.slice(0, 400000);
                while ((m = b64Regex.exec(scanTarget)) !== null && atobMatches.length < 20) {
                    atobMatches.push(m[1]);
                }

                try {
                    const entries = performance.getEntriesByType('resource') || [];
                    for (const e of entries) {
                        if (e && e.name && /\\.m3u8|\\.mpd|manifest|playlist|proxy\\?url=/i.test(e.name)) {
                            resourceUrls.push(e.name);
                        }
                    }
                } catch (err) {}

                return {
                    videoUrls: videoUrls.slice(0, 40),
                    scriptUrls: scriptUrls.slice(0, 80),
                    resourceUrls: resourceUrls.slice(0, 60),
                    b64: atobMatches,
                    iframes: iframes.slice(0, 16),
                    video_count: document.querySelectorAll('video').length,
                    iframe_count: document.querySelectorAll('iframe').length
                };
            }"""
        )
        if not isinstance(res, dict):
            return {}

        frame_base = frame.url if (frame.url and frame.url.startswith("http")) else None
        for item in res.get("videoUrls") or []:
            record_candidate(item, "dom_video", frame_base)
        for item in res.get("resourceUrls") or []:
            record_candidate(item, "dom_resource", frame_base)
        for item in res.get("scriptUrls") or []:
            record_candidate(item, "dom_script", frame_base)
        for b64_item in res.get("b64") or []:
            decoded_bytes = safe_b64decode(b64_item)
            if not decoded_bytes:
                continue
            decoded = decoded_bytes.decode("utf-8", errors="ignore")
            for u in URL_IN_TEXT_RE.findall(decoded):
                record_candidate(u, "dom_atob", frame_base)
        return res
    except Exception:
        return {}


def collect_ytdlp_candidates(source_url: str, record_candidate) -> None:
    try:
        import yt_dlp
    except ImportError:
        return

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 15,
        "http_headers": {"User-Agent": DEFAULT_USER_AGENT},
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(source_url, download=False)
    except Exception as e:
        print(f"   [yt-dlp] skip: {type(e).__name__}: {str(e)[:120]}")
        return

    if not isinstance(info, dict):
        return

    formats = info.get("formats") or []
    seen_manifests: set[str] = set()

    for f in formats:
        if not isinstance(f, dict):
            continue
        hdrs = f.get("http_headers") or {}
        ref = hdrs.get("Referer") or hdrs.get("referer")
        org = hdrs.get("Origin") or hdrs.get("origin")
        ua = hdrs.get("User-Agent") or hdrs.get("user-agent") or DEFAULT_USER_AGENT

        # Prefer manifest_url (the master playlist) over single low-res rendition urls!
        m_url = f.get("manifest_url")
        if m_url and m_url not in seen_manifests:
            seen_manifests.add(m_url)
            cand = record_candidate(m_url, "yt_dlp_manifest", source_url, referer=ref, origin=org, user_agent=ua)
            if cand and info.get("is_live") is not None:
                cand.is_live = bool(info.get("is_live"))

        f_url = f.get("url")
        if f_url:
            cand = record_candidate(f_url, "yt_dlp_format", source_url, referer=ref, origin=org, user_agent=ua)
            if cand:
                if f.get("height"):
                    cand.max_height = max(cand.max_height or 0, int(f["height"]))
                if f.get("tbr"):
                    cand.bandwidth = max(cand.bandwidth or 0, int(float(f["tbr"]) * 1000))
                if info.get("is_live") is not None and cand.is_live is None:
                    cand.is_live = bool(info.get("is_live"))

    # Top-level fallback fields
    top_manifest = info.get("manifest_url")
    if top_manifest and top_manifest not in seen_manifests:
        record_candidate(top_manifest, "yt_dlp_manifest", source_url)
    top_url = info.get("url")
    if top_url:
        hdrs = info.get("http_headers") or {}
        record_candidate(
            top_url,
            "yt_dlp_format",
            source_url,
            referer=hdrs.get("Referer") or hdrs.get("referer"),
            origin=hdrs.get("Origin") or hdrs.get("origin"),
            user_agent=hdrs.get("User-Agent") or hdrs.get("user-agent"),
        )


def _format_cookies_for_url(cookies: list[dict[str, Any]], target_url: str) -> str | None:
    if not cookies:
        return None
    host = (urlparse(target_url).hostname or "").lower()
    if not host:
        return None
    pairs: list[str] = []
    for c in cookies:
        domain = (c.get("domain") or "").lstrip(".").lower()
        if not domain:
            continue
        if host == domain or host.endswith("." + domain):
            name = c.get("name")
            value = c.get("value")
            if name and value is not None:
                pairs.append(f"{name}={value}")
    return "; ".join(pairs) if pairs else None


def extract_stream_from_page(
    page,
    source_url: str,
    channel_id: str | None = None,
    channel_name: str | None = None,
    wait_seconds: int = WAIT_SECONDS,
    skip_ytdlp: bool = False,
    skip_verify: bool = False,
):
    profile = extract_channel_profile(channel_id, channel_name, source_url)
    candidates: dict[str, Candidate] = {}
    order_counter = 0
    interesting_requests: list[str] = []
    seen_interesting: set[str] = set()
    recent_children: list[str] = []
    page_http_status: int | None = None

    def correlate_child(child_url: str):
        child_tokens = extract_session_tokens(child_url)
        child_prefix = url_dir_prefix(child_url)
        child_host = (urlparse(child_url).hostname or "").lower()
        child_base = re.sub(r"_(?:\d{3,4}p|hd|sd|ld|source|audio)(?=\.m3u8)", "", urlparse(child_url).path.lower())

        for cand in candidates.values():
            cand_target = extract_proxy_inner_url(cand.url) or cand.url
            if cand_target == child_url:
                continue
            cand_host = (urlparse(cand_target).hostname or "").lower()
            if not cand_host or cand_host != child_host:
                continue
            cand_prefix = url_dir_prefix(cand_target)
            cand_tokens = extract_session_tokens(cand_target)
            cand_path = urlparse(cand_target).path.lower()

            matched = False
            if child_tokens and cand_tokens and (child_tokens & cand_tokens):
                matched = True
            elif child_prefix == cand_prefix or child_prefix.startswith(cand_prefix + "/"):
                if not is_likely_child_playlist(cand_target):
                    matched = True
            elif child_base and child_base == cand_path:
                matched = True

            if matched:
                cand.child_hits += 1

    def record_candidate(
        raw_url: str,
        source_tag: str,
        base_url: str | None = None,
        referer: str | None = None,
        origin: str | None = None,
        user_agent: str | None = None,
        status_code: int | None = None,
        content_type: str | None = None,
        manifest_info: dict[str, Any] | None = None,
    ) -> Candidate | None:
        nonlocal order_counter
        if not raw_url:
            return None
        cleaned = unescape_url(raw_url)
        if not cleaned or cleaned.startswith(("data:", "blob:", "javascript:")):
            return None
        full_url = urljoin(base_url or source_url, cleaned)
        lower = full_url.lower()

        # Track media segment / child playlist activity for active-stream correlation
        if source_tag in ("network_req", "network_manifest"):
            if is_segment_url(full_url) or is_likely_child_playlist(full_url):
                recent_children.append(full_url)
                correlate_child(full_url)

        if any(
            k in lower
            for k in ("m3u8", "mpd", "player", "live", "hls", "manifest", "proxy?url=", "api/")
        ):
            if not is_noise_url(full_url) and full_url not in seen_interesting and len(interesting_requests) < 20:
                seen_interesting.add(full_url)
                interesting_requests.append(full_url)

        force_accept = bool(manifest_info and manifest_info.get("ok"))
        if not force_accept and not looks_like_stream(full_url):
            return None
        if force_accept and (is_noise_url(full_url) or has_template_placeholder(full_url)):
            return None

        cand = candidates.get(full_url)
        if not cand:
            order_counter += 1
            cand = Candidate(
                url=full_url,
                first_seen_order=order_counter,
                token_exp=extract_token_exp(full_url),
            )
            candidates[full_url] = cand
            # Retroactively correlate against already-seen children
            for ch in recent_children[-40:]:
                if (urlparse(ch).hostname or "").lower() == (urlparse(full_url).hostname or "").lower():
                    correlate_child(ch)

        cand.sources.add(source_tag)
        if referer and not cand.referer:
            cand.referer = referer
        if origin and not cand.origin and not cand.origin_omitted:
            cand.origin = origin
        if user_agent and not cand.user_agent:
            cand.user_agent = user_agent
        if status_code is not None:
            cand.status_code = status_code
        if content_type:
            cand.content_type = content_type
        if manifest_info:
            apply_manifest_info(cand, manifest_info)
        return cand

    # Stage 1: yt-dlp (collects ALL formats + manifest_url; never short-circuits low-res/unverified/short-lived)
    if not skip_ytdlp:
        collect_ytdlp_candidates(source_url, record_candidate)
        if candidates and not skip_verify:
            prelim_yt = rank_candidates(candidates, profile, include_verification=False)
            top_yt = prelim_yt[:3]
            for c in top_yt:
                verify_candidate(c, build_referer(source_url, source_url))
            promote_long_lived_variants(candidates, record_candidate, build_referer(source_url, source_url))
            best_yt = rank_candidates(candidates, profile, include_verification=True)[0]
            yt_ttl = (best_yt.token_exp - int(time.time())) if best_yt.token_exp else None
            yt_durable = (yt_ttl is None) or (yt_ttl >= SHORT_TOKEN_TTL_SECONDS)
            yt_good_quality = (best_yt.is_master and best_yt.variants_count >= 2) or (best_yt.max_height or 0) >= 720
            # Early return ONLY if yt-dlp found a verified, live, durable, multi-variant/HD playable stream!
            if (
                best_yt.verify_hls_ok
                and best_yt.first_segment_ok is not False
                and best_yt.is_live is not False
                and not best_yt.has_drm
                and yt_durable
                and yt_good_quality
            ):
                best_yt.requires_headers = check_requires_headers(best_yt)
                fallbacks = [
                    c.effective_url()
                    for c in rank_candidates(candidates, profile, include_verification=True)
                    if c.effective_url() != best_yt.effective_url() and not c.has_drm
                ][:MAX_FALLBACKS]
                return (
                    best_yt,
                    source_url,
                    list(candidates.values()),
                    "ok",
                    {
                        "title": "yt-dlp",
                        "fallbacks": fallbacks,
                        "captured_urls": [c.url for c in candidates.values()],
                    },
                )

    # Stage 2: Deep Playwright capture
    def on_request(request):
        try:
            hdrs = request.headers or {}
            record_candidate(
                request.url,
                "network_req",
                base_url=source_url,
                referer=hdrs.get("referer"),
                origin=hdrs.get("origin"),
                user_agent=hdrs.get("user-agent"),
            )
        except Exception:
            pass

    def on_response(response):
        nonlocal page_http_status
        try:
            url = response.url
            status = response.status
            headers = response.headers or {}
            ct = (headers.get("content-type") or "").lower()
            req_hdrs = response.request.headers if response.request else {}

            if url.rstrip("/") == source_url.rstrip("/") and page_http_status is None:
                page_http_status = status

            if is_noise_url(url):
                return

            # Fast path: detect HLS/DASH manifest by MIME type even without .m3u8 extension!
            is_hls_mime = any(m in ct for m in HLS_MIME_SUBSTRINGS)
            is_dash_mime = any(m in ct for m in DASH_MIME_SUBSTRINGS)
            if is_hls_mime or is_dash_mime:
                manifest_info = None
                if 200 <= status < 300:
                    try:
                        body = response.body()
                        if body and len(body) <= MAX_RESPONSE_BODY_BYTES:
                            txt = body.decode("utf-8", errors="ignore").lstrip()
                            manifest_info = (
                                parse_hls_manifest(txt, url)
                                if txt.startswith("#EXTM3U")
                                else parse_dash_manifest(txt)
                            )
                    except Exception:
                        pass
                record_candidate(
                    url,
                    "network_manifest",
                    base_url=source_url,
                    referer=req_hdrs.get("referer"),
                    origin=req_hdrs.get("origin"),
                    user_agent=req_hdrs.get("user-agent"),
                    status_code=status,
                    content_type=ct,
                    manifest_info=manifest_info,
                )
                return

            record_candidate(
                url,
                "network_req",
                base_url=source_url,
                referer=req_hdrs.get("referer"),
                origin=req_hdrs.get("origin"),
                user_agent=req_hdrs.get("user-agent"),
                status_code=status,
                content_type=ct,
            )

            # Skip reading bodies of static assets, images, fonts, or binary segments
            if status < 200 or status >= 300:
                return
            if has_static_asset_ext(url) and not url.lower().endswith(".json"):
                return
            if is_segment_url(url):
                return
            cl_str = headers.get("content-length")
            if cl_str and cl_str.isdigit() and int(cl_str) > MAX_RESPONSE_BODY_BYTES:
                return

            should_scan = (
                "json" in ct
                or "text/plain" in ct
                or "text/html" in ct
                or "mpegurl" in ct
                or "dash" in ct
                or looks_like_stream(url)
            )
            if not should_scan:
                return

            body = response.body()
            if not body or len(body) > MAX_RESPONSE_BODY_BYTES:
                return
            text = body.decode("utf-8", errors="ignore")
            stripped = text.lstrip()

            if stripped.startswith("#EXTM3U"):
                info = parse_hls_manifest(stripped, url)
                record_candidate(
                    url,
                    "network_manifest",
                    base_url=source_url,
                    referer=req_hdrs.get("referer"),
                    origin=req_hdrs.get("origin"),
                    user_agent=req_hdrs.get("user-agent"),
                    status_code=status,
                    content_type=ct,
                    manifest_info=info,
                )
                return

            if "<MPD" in stripped[:4096] or "<mpd" in stripped[:4096]:
                info = parse_dash_manifest(stripped)
                record_candidate(
                    url,
                    "network_manifest",
                    base_url=source_url,
                    referer=req_hdrs.get("referer"),
                    origin=req_hdrs.get("origin"),
                    user_agent=req_hdrs.get("user-agent"),
                    status_code=status,
                    content_type=ct,
                    manifest_info=info,
                )
                return

            if "json" in ct:
                extracted: list[str] = []
                try:
                    parsed_json = json.loads(text)
                    extract_urls_from_json(parsed_json, extracted)
                except Exception:
                    normalized = unescape_url(text)
                    extracted.extend(STREAM_EXT_IN_TEXT_RE.findall(normalized))
                for u in extracted:
                    record_candidate(u, "api_json", base_url=url, referer=req_hdrs.get("referer") or source_url)
            else:
                normalized = unescape_url(text)
                for u in STREAM_EXT_IN_TEXT_RE.findall(normalized):
                    record_candidate(u, "response_body", base_url=url, referer=req_hdrs.get("referer") or source_url)
        except Exception:
            pass

    page.on("request", on_request)
    page.on("response", on_response)

    try:
        resp = page.goto(source_url, wait_until="domcontentloaded", timeout=40000)
        if resp is not None:
            page_http_status = resp.status
    except Exception as e:
        page.remove_listener("request", on_request)
        page.remove_listener("response", on_response)
        return None, source_url, list(candidates.values()), f"goto_error: {e}", {}

    def has_active_live_manifest() -> bool:
        return any(
            "network_manifest" in c.sources
            and not c.has_drm
            and c.is_live is not False
            and (c.child_hits > 0 or c.is_master)
            for c in candidates.values()
        )

    # Wait past any initial loading / challenge title
    for i in range(25):
        try:
            title = page.title() or ""
        except Exception:
            title = ""
        if is_legal_or_geo_title(title) or page_http_status == 451:
            break
        if not is_challenge_title(title) and has_active_live_manifest():
            break
        if not is_challenge_title(title) and i >= 4:
            break
        page.wait_for_timeout(1000)

    try:
        initial_title = page.title() or ""
    except Exception:
        initial_title = ""

    final_page_url = page.url or source_url
    if page_http_status == 451 or is_legal_or_geo_title(initial_title):
        page.remove_listener("request", on_request)
        page.remove_listener("response", on_response)
        return None, final_page_url, list(candidates.values()), "http_451_geo_or_legal", {
            "title": initial_title,
            "page_http_status": page_http_status,
        }

    # Click channel button ONLY if needed (no active manifest yet)
    if not has_active_live_manifest():
        click_channel_button(page, channel_name, profile.get("channel_num"))

    # Targeted player control clicks (NO bare "button" or "div[role='button']")
    if not has_active_live_manifest():
        frames = [page.main_frame] + [f for f in page.frames if f != page.main_frame]
        for frame in frames:
            if has_active_live_manifest():
                break
            f_url = (frame.url or "").lower()
            if any(h in f_url for h in NOISE_HOST_SUBSTRINGS):
                continue
            for sel in PLAY_SELECTORS:
                if has_active_live_manifest():
                    break
                try:
                    loc = frame.locator(sel).first
                    if loc.count() > 0:
                        loc.click(timeout=1500, force=True)
                        page.wait_for_timeout(400)
                except Exception:
                    pass

    # Wait for playback manifests and child segment requests to arrive
    for _ in range(wait_seconds):
        if any(
            "network_manifest" in c.sources and c.child_hits > 0 and not c.has_drm and c.is_live is not False
            for c in candidates.values()
        ):
            page.wait_for_timeout(1500)
            break
        try:
            page.evaluate("window.scrollBy(0, 120)")
        except Exception:
            pass
        page.wait_for_timeout(1000)

    # DOM + script + base64 + performance resource inspection across frames
    all_iframes: list[str] = []
    total_videos = 0
    total_iframes = 0
    page_title = ""
    try:
        page_title = page.title() or ""
    except Exception:
        pass

    for frame in [page.main_frame] + [f for f in page.frames if f != page.main_frame]:
        if is_noise_url(frame.url or ""):
            continue
        info = collect_frame_urls(frame, record_candidate)
        if isinstance(info, dict):
            total_videos += int(info.get("video_count") or 0)
            total_iframes += int(info.get("iframe_count") or 0)
            for ifr in info.get("iframes") or []:
                full_ifr = urljoin(final_page_url, unescape_url(ifr))
                if not is_noise_url(full_ifr) and full_ifr not in all_iframes:
                    all_iframes.append(full_ifr)

    frame_urls_list: list[str] = []
    for f in page.frames:
        if f.url and f.url != "about:blank" and not is_noise_url(f.url) and f.url not in frame_urls_list:
            frame_urls_list.append(f.url)

    # Grab cookies from browser context (used ONLY as a fallback probe if header-only fails with 401/403)
    browser_cookies: list[dict[str, Any]] = []
    try:
        browser_cookies = page.context.cookies() or []
    except Exception:
        pass

    final_page_url = page.url or source_url
    try:
        page.remove_listener("request", on_request)
        page.remove_listener("response", on_response)
    except Exception:
        pass

    # For any proxy candidate, ALSO add its direct inner URL so Android plays directly whenever possible!
    for cand in list(candidates.values()):
        inner = extract_proxy_inner_url(cand.url)
        if inner and inner not in candidates and looks_like_stream(inner):
            d_cand = record_candidate(
                inner,
                "proxy_direct",
                base_url=final_page_url,
                referer=cand.referer or build_referer(source_url, final_page_url),
                origin=cand.origin or build_origin(cand.referer or final_page_url),
                user_agent=cand.user_agent or DEFAULT_USER_AGENT,
            )
            if d_cand:
                d_cand.from_proxy_url = cand.url

    # Stage 3: Standalone Android-like HTTP verification of top candidates
    if candidates and not skip_verify:
        default_ref = build_referer(source_url, final_page_url)
        prelim = rank_candidates(candidates, profile, include_verification=False)
        for cand in prelim[:MAX_PROBE_CANDIDATES]:
            cookie_hdr = _format_cookies_for_url(browser_cookies, cand.url)
            verify_candidate(cand, default_ref, cookie_header=cookie_hdr)
        promote_long_lived_variants(candidates, record_candidate, default_ref)

    ranked = rank_candidates(candidates, profile, include_verification=not skip_verify)
    best_cand: Candidate | None = ranked[0] if ranked else None

    if best_cand and not skip_verify and best_cand.verify_hls_ok:
        best_cand.requires_headers = check_requires_headers(best_cand)

    # Determine status cleanly
    if not best_cand:
        status = "blocked_challenge" if is_challenge_title(page_title) else "no_stream_found"
    elif best_cand.has_drm:
        status = "drm_protected"
    elif not skip_verify and not best_cand.verify_hls_ok:
        status = "unverified"
    elif not skip_verify and best_cand.first_segment_ok is False:
        status = "segment_failed"
    elif not skip_verify and best_cand.token_exp and best_cand.token_exp <= int(time.time()) + 60:
        status = "token_expired"
    else:
        status = "ok"

    fallbacks = []
    if best_cand:
        best_eff = best_cand.effective_url()
        for c in ranked[1:]:
            eff = c.effective_url()
            if eff == best_eff or c.has_drm:
                continue
            if not skip_verify and not c.verify_hls_ok:
                continue
            if eff not in fallbacks:
                fallbacks.append(eff)
            if len(fallbacks) >= MAX_FALLBACKS:
                break

    dom_info = {
        "title": page_title,
        "page_http_status": page_http_status,
        "video_count": total_videos,
        "iframe_count": total_iframes,
        "iframes": all_iframes[:8],
        "loaded_frames": frame_urls_list[:8],
        "captured_urls": [c.effective_url() for c in ranked[:12]],
        "fallbacks": fallbacks,
        "interesting_sample": interesting_requests[:10],
    }

    return best_cand, final_page_url, ranked, status, dom_info


def _load_previous_links(path: str) -> dict[str, dict[str, Any]]:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def main():
    if not os.path.exists(SOURCES_FILE):
        raise FileNotFoundError(f"لم يتم العثور على {SOURCES_FILE}")

    with open(SOURCES_FILE, "r", encoding="utf-8") as f:
        sources = json.load(f)

    previous_results = _load_previous_links(OUTPUT_FILE)
    results: dict[str, dict[str, Any]] = {}
    seen_streams: dict[str, str] = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--autoplay-policy=no-user-gesture-required",
            ],
        )

        for item in sources:
            ch_id = item.get("id") or item.get("name") or item.get("url")
            name = item.get("name", ch_id)
            url = item.get("url")
            if not url:
                continue

            print(f"[IPTV] Extracting: {name} ({url})")
            context = browser.new_context(
                user_agent=DEFAULT_USER_AGENT,
                viewport={"width": 1280, "height": 720},
                ignore_https_errors=True,
                locale="ar",
            )
            page = context.new_page()
            try:
                best_cand, final_page_url, all_found, status, debug_info = extract_stream_from_page(
                    page,
                    url,
                    channel_id=ch_id,
                    channel_name=name,
                    wait_seconds=WAIT_SECONDS,
                )
            finally:
                try:
                    page.close()
                    context.close()
                except Exception:
                    pass

            now_iso = datetime.now(timezone.utc).isoformat()
            prev = previous_results.get(ch_id) or {}

            stream_url = best_cand.effective_url() if best_cand else None
            is_good = status == "ok" and bool(stream_url)
            referer = (
                best_cand.verified_referer or best_cand.referer or build_referer(url, final_page_url)
            ) if best_cand else None
            origin = (
                None
                if best_cand.origin_omitted
                else (best_cand.verified_origin or best_cand.origin or build_origin(referer))
            ) if best_cand else None
            user_agent = (
                best_cand.verified_ua or best_cand.user_agent or DEFAULT_USER_AGENT
            ) if best_cand else None
            cookie = best_cand.cookie_header if (best_cand and best_cand.used_cookie) else None

            token_exp_iso = None
            if best_cand and best_cand.token_exp:
                try:
                    token_exp_iso = datetime.fromtimestamp(best_cand.token_exp, tz=timezone.utc).isoformat()
                except Exception:
                    token_exp_iso = None

            duplicate_of = None
            if is_good and stream_url:
                if stream_url in seen_streams:
                    duplicate_of = seen_streams[stream_url]
                else:
                    seen_streams[stream_url] = ch_id

            # Preserve last known working link on failure instead of overwriting with None
            if is_good:
                last_extracted_stream = stream_url
                last_good_updated_at = now_iso
            else:
                last_extracted_stream = prev.get("last_extracted_stream") or prev.get("stream_url")
                last_good_updated_at = prev.get("last_good_updated_at")

            android_uri = (
                format_android_uri(
                    stream_url,
                    user_agent=user_agent,
                    referer=referer,
                    origin=origin,
                    cookie=cookie,
                )
                if stream_url
                else None
            )

            entry: dict[str, Any] = {
                "id": ch_id,
                "name": name,
                "source_url": url,
                "page_url": final_page_url,
                "stream_url": stream_url,
                "referer": referer,
                "origin": origin,
                "user_agent": user_agent,
                "cookie": cookie,
                "android_uri": android_uri,
                "stream_type": best_cand.stream_type if best_cand else None,
                "is_master": bool(best_cand.is_master) if best_cand else False,
                "is_live": best_cand.is_live if best_cand else None,
                "has_drm": bool(best_cand.has_drm) if best_cand else False,
                "encryption": best_cand.encryption if best_cand else None,
                "max_height": best_cand.max_height if best_cand else None,
                "variants_count": best_cand.variants_count if best_cand else 0,
                "verified": bool(best_cand.verified) if best_cand else False,
                "verify_http": best_cand.verify_http if best_cand else None,
                "verify_error": best_cand.verify_error if best_cand else None,
                "first_segment_ok": best_cand.first_segment_ok if best_cand else None,
                "requires_headers": best_cand.requires_headers if best_cand else None,
                "token_expires_at": token_exp_iso,
                "selected_from": sorted(best_cand.sources) if best_cand else [],
                "child_hits": best_cand.child_hits if best_cand else 0,
                "fallback_urls": debug_info.get("fallbacks") or [],
                "duplicate_of": duplicate_of,
                "last_extracted_stream": last_extracted_stream,
                "last_good_updated_at": last_good_updated_at,
                "candidates_count": len(all_found),
                "status": status,
                "updated_at": now_iso,
            }
            if item.get("group"):
                entry["group"] = item["group"]

            results[ch_id] = entry

            dup_note = f" | DUP_OF={duplicate_of}" if duplicate_of else ""
            print(
                f"   -> status={status} | http={entry['verify_http']} | seg={entry['first_segment_ok']} "
                f"| live={entry['is_live']} | master={entry['is_master']} | h={entry['max_height']} "
                f"| drm={entry['has_drm']} | req_hdr={entry['requires_headers']} "
                f"| from={entry['selected_from']}{dup_note}"
            )
            print(f"   -> stream_url={stream_url}")
            if debug_info:
                print(
                    f"   -> title={debug_info.get('title')} | "
                    f"candidates={len(all_found)} | "
                    f"top={debug_info.get('captured_urls', [])[:5]}"
                )

        browser.close()

    os.makedirs(os.path.dirname(OUTPUT_FILE) or ".", exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

    ok_count = sum(1 for v in results.values() if v.get("status") == "ok")
    dup_count = sum(1 for v in results.values() if v.get("duplicate_of"))
    print(f"[IPTV] Saved {len(results)} channels to {OUTPUT_FILE} (ok={ok_count}, duplicates={dup_count})")


if __name__ == "__main__":
    main()
