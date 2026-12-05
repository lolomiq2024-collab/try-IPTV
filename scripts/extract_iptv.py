import base64
import json
import os
import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, unquote, urljoin, urlparse
from playwright.sync_api import sync_playwright

SOURCES_FILE = "channels/iptv_sources.json"
OUTPUT_FILE = "channels/iptv_links.json"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


def is_proxy_stream_url(url: str) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    if "url" in qs and qs["url"]:
        inner = unquote(qs["url"][0]).lower()
        return any(ext in inner for ext in [".m3u8", ".mpd", ".ts", "/live/", "playlist", "manifest"])
    return False


def looks_like_stream(url: str) -> bool:
    if not url:
        return False
    if is_proxy_stream_url(url):
        return True

    lower = url.lower()
    bad_exts = (
        ".js", ".css", ".png", ".jpg", ".jpeg", ".gif",
        ".svg", ".ico", ".woff", ".woff2", ".ttf", ".webp", ".mp4", ".m4s"
    )
    if any(lower.endswith(ext) or f"{ext}?" in lower for ext in bad_exts):
        return False

    if any(tok in lower for tok in [".m3u8", ".mpd", "playlist.m3u8", "chunklist", "manifest"]):
        return True

    if "/live/" in lower and any(k in lower for k in ["m3u8", "mpd", "hls", "stream", "index"]):
        return True

    return False


def build_referer(source_url: str, final_page_url: str | None) -> str:
    target = final_page_url or source_url
    parsed = urlparse(target)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}/"
    return source_url


def is_challenge_title(title: str | None) -> bool:
    if not title:
        return False
    t = title.strip().lower()
    return any(k in t for k in ["just a moment", "attention required", "checking your browser", "ddos-guard"])


def extract_channel_num(source_url: str) -> str | None:
    qs = parse_qs(urlparse(source_url).query)
    if "channel" in qs and qs["channel"]:
        return str(qs["channel"][0]).strip()
    m = re.search(r"(?:channel|ch)[=_-]?(\d+)", source_url, flags=re.IGNORECASE)
    return m.group(1) if m else None


def score_stream(url: str, channel_num: str | None = None, index: int = 0, total: int = 1) -> int:
    parsed = urlparse(url)
    lower = url.lower()
    qs = parse_qs(parsed.query)
    inner_lower = unquote(qs["url"][0]).lower() if ("url" in qs and qs["url"]) else lower
    s = 0

    if is_proxy_stream_url(url):
        s += 14
    if ".m3u8" in inner_lower or "playlist.m3u8" in inner_lower:
        s += 15
    elif ".mpd" in inner_lower or "manifest" in inner_lower:
        s += 12
    if ".ts" in inner_lower and ".m3u8" not in inner_lower:
        s -= 10
    if parsed.port in (None, 80, 443):
        s += 8
    else:
        s -= 10

    if channel_num:
        patterns = [
            f"channel={channel_num}",
            f"ch={channel_num}",
            f"/ch{channel_num}",
            f"ch{channel_num}",
            f"_{channel_num}",
            f"-{channel_num}",
            f"/{channel_num}/",
            f"sport_{channel_num}",
            f"sport{channel_num}",
        ]
        if any(p in lower or p in inner_lower for p in patterns):
            s += 30

    if total > 1:
        s += int((index / (total - 1)) * 8)

    if any(w in inner_lower for w in ["default", "fallback", "promo", "preroll", "ads"]):
        s -= 15

    return s


def pick_best_stream(captured_urls: list[str], source_url: str) -> str | None:
    if not captured_urls:
        return None
    ch_num = extract_channel_num(source_url)
    total = len(captured_urls)
    scored = [
        (score_stream(u, ch_num, idx, total), idx, u)
        for idx, u in enumerate(captured_urls)
    ]
    return sorted(scored, key=lambda item: (item[0], item[1]), reverse=True)[0][2]


def click_channel_button(page, channel_num: str | None):
    if not channel_num:
        return False

    js_click = """(chNum) => {
        const targetText = String(chNum).trim();
        const candidates = Array.from(document.querySelectorAll('button, a, div, span, li'));
        for (const el of candidates) {
            const rect = el.getBoundingClientRect();
            if (!rect || rect.width === 0 || rect.height === 0) continue;
            const text = (el.innerText || el.textContent || '').trim();
            const attrs = [
                el.getAttribute('data-channel') || '',
                el.getAttribute('data-ch') || '',
                el.getAttribute('href') || '',
                el.getAttribute('onclick') || '',
                el.id || '',
                el.className || ''
            ].join(' ');
            const exactNum = text === targetText || new RegExp('(^|\\s|[^0-9])' + targetText + '($|\\s|[^0-9])').test(text);
            const attrMatch = new RegExp('(channel|ch)[=_:-]?' + targetText + '\\b', 'i').test(attrs);
            if ((exactNum || attrMatch) && text.length <= 40) {
                el.click();
                return true;
            }
        }
        return false;
    }"""

    clicked = False
    for frame in [page.main_frame] + [f for f in page.frames if f != page.main_frame]:
        try:
            if frame.evaluate(js_click, channel_num):
                clicked = True
                break
        except Exception:
            pass

    if clicked:
        page.wait_for_timeout(3000)
    return clicked


def collect_frame_urls(frame, record_url):
    try:
        if frame.url and frame.url != "about:blank":
            record_url(frame.url)
    except Exception:
        pass

    try:
        res = frame.evaluate(
            """() => {
                const found = [];
                const iframes = [];
                document.querySelectorAll('iframe').forEach(el => {
                    const src = el.getAttribute('src') || el.getAttribute('data-src') || el.src || '';
                    if (src) iframes.push(src);
                    if (src) found.push(src);
                });
                document.querySelectorAll('video, source').forEach(el => {
                    if (el.src) found.push(el.src);
                    if (el.currentSrc) found.push(el.currentSrc);
                    for (const attr of ['data-src', 'data-url', 'data-stream', 'data-hls', 'data-player']) {
                        const v = el.getAttribute(attr);
                        if (v) found.push(v);
                    }
                });
                const html = document.documentElement.innerHTML || '';
                const m3u8Matches = html.match(/https?:\/\/[^"'\s<>]+\.m3u8[^"'\s<>]*/gi) || [];
                const mpdMatches = html.match(/https?:\/\/[^"'\s<>]+\.mpd[^"'\s<>]*/gi) || [];
                const atobMatches = [];
                const b64Regex = /(?:atob\s*\(\s*["']([A-Za-z0-9+/=]{16,})["']\s*\))/gi;
                let m;
                while ((m = b64Regex.exec(html)) !== null) {
                    atobMatches.push(m[1]);
                }
                return {
                    candidates: found.concat(m3u8Matches, mpdMatches),
                    b64: atobMatches.slice(0, 8),
                    iframes: iframes.slice(0, 8),
                    video_count: document.querySelectorAll('video').length,
                    iframe_count: document.querySelectorAll('iframe').length
                };
            }"""
        )
        if isinstance(res, dict):
            for item in res.get("candidates") or []:
                record_url(item)
            for b64_item in res.get("b64") or []:
                try:
                    decoded = base64.b64decode(b64_item + "==").decode("utf-8", errors="ignore")
                    for u in re.findall(r"https?://[^\s<>]+", decoded):
                        clean_u = u.strip(chr(34) + chr(39))
                        record_url(clean_u)
                except Exception:
                    pass
            return res
    except Exception:
        pass
    return {}


def extract_stream_from_page(page, source_url: str, wait_seconds: int = 15):
    captured_urls = []
    interesting_requests = []
    seen = set()
    seen_interesting = set()
    ch_num = extract_channel_num(source_url)

    def record_url(candidate: str):
        if not candidate or candidate.startswith("data:") or candidate.startswith("blob:"):
            return
        full_url = urljoin(source_url, candidate.
