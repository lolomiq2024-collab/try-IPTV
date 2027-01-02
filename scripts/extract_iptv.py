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
        if not any(k in lower for k in ["live", "stream", "playlist", "hls"]):
            return False

    if any(tok in lower for tok in [".m3u8", ".mpd", "playlist.m3u8", "chunklist", "manifest", "hls"]):
        return True

    if "/live/" in lower and any(k in lower for k in ["m3u8", "mpd", "hls", "stream", "index", "playlist"]):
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
    return any(k in t for k in ["just a moment", "attention required", "checking your browser", "ddos-guard", "cloudflare"])


def extract_channel_num(source_url: str) -> str | None:
    qs = parse_qs(urlparse(source_url).query)
    for key in ("tv", "channel", "ch", "id"):
        if key in qs and qs[key]:
            return str(qs[key][0]).strip()
    m = re.search(r"(?:tv|channel|ch)[=_-]?(\d+)", source_url, flags=re.IGNORECASE)
    return m.group(1) if m else None


def score_stream(url: str, channel_num: str | None = None, index: int = 0, total: int = 1) -> int:
    parsed = urlparse(url)
    lower = url.lower()
    qs = parse_qs(parsed.query)
    inner_lower = unquote(qs["url"][0]).lower() if ("url" in qs and qs["url"]) else lower
    s = 0

    is_proxy = is_proxy_stream_url(url)
    if is_proxy:
        s += 14

    if ".m3u8" in inner_lower or "playlist.m3u8" in inner_lower:
        s += 20
    elif ".mpd" in inner_lower or "manifest" in inner_lower:
        s += 15

    if "master" in inner_lower or "playlist" in inner_lower:
        s += 10

    if ".ts" in inner_lower and ".m3u8" not in inner_lower:
        s -= 12

    if parsed.port in (None, 80, 443):
        s += 8
    else:
        s -= 10

    if channel_num:
        if channel_num in lower or channel_num in inner_lower:
            s += 35

    if total > 1:
        s += int((index / max(1, total - 1)) * 8)

    if any(w in inner_lower for w in ["default", "fallback", "promo", "preroll", "ads"]):
        s -= 15

    return s


def is_master_stream(url: str) -> bool:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    target = unquote(qs["url"][0]) if "url" in qs and qs["url"] else url
    path = urlparse(target).path.lower()
    return (path.endswith(".m3u8") or ".m3u8" in path) and any(token in path for token in ("master", "playlist", "index", "live"))


def pick_best_stream(captured_urls: list[str], source_url: str) -> str | None:
    if not captured_urls:
        return None
    masters = [url for url in captured_urls if is_master_stream(url)]
    candidates = masters or captured_urls
    ch_num = extract_channel_num(source_url)
    total = len(candidates)
    scored = [
        (score_stream(u, ch_num, idx, total), idx, u)
        for idx, u in enumerate(candidates)
    ]
    return sorted(scored, key=lambda item: (item[0], item[1]), reverse=True)[0][2]


def click_channel_button(page, channel_name: str | None, channel_num: str | None):
    if not channel_name and not channel_num:
        return False

    js_click = """({ chName, chNum }) => {
        const targetName = (chName || '').trim().toLowerCase();
        const targetNum = (chNum || '').trim();
        const candidates = Array.from(document.querySelectorAll('button, a, div, span, li, .channel-item, .tv-item'));

        const matches = [];
        for (const el of candidates) {
            const rect = el.getBoundingClientRect();
            if (!rect || rect.width === 0 || rect.height === 0) continue;
            const text = (el.innerText || el.textContent || '').trim();
            const textLower = text.toLowerCase();
            const attrs = [
                el.getAttribute('data-channel') || '',
                el.getAttribute('data-ch') || '',
                el.getAttribute('data-tv') || '',
                el.getAttribute('href') || '',
                el.getAttribute('onclick') || '',
                el.id || '',
                el.className || ''
            ].join(' ');

            const nameMatch = targetName && (textLower.includes(targetName) || targetName.includes(textLower));
            const numMatch = targetNum && new RegExp('\\\\b' + targetNum + '\\\\b').test(attrs + ' ' + text);

            if ((nameMatch || numMatch) && text.length > 0 && text.length <= 120) {
                matches.push({ el, area: rect.width * rect.height, nameMatch, numMatch });
            }
        }

        if (!matches.length) return false;
        matches.sort((a, b) => {
            const scoreA = (a.nameMatch ? 20 : 0) + (a.numMatch ? 15 : 0) - Math.min(a.area / 10000, 10);
            const scoreB = (b.nameMatch ? 20 : 0) + (b.numMatch ? 15 : 0) - Math.min(b.area / 10000, 10);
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
                    const src = el.getAttribute('src') || el.getAttribute('data-src') || el.getAttribute('data-url') || el.src || '';
                    if (src) { iframes.push(src); found.push(src); }
                });
                document.querySelectorAll('video, source, audio').forEach(el => {
                    if (el.src) found.push(el.src);
                    if (el.currentSrc) found.push(el.currentSrc);
                    for (const attr of ['data-src', 'data-url', 'data-stream', 'data-hls', 'data-player', 'data-setup']) {
                        const v = el.getAttribute(attr);
                        if (v) found.push(v);
                    }
                });

                document.querySelectorAll('script').forEach(s => {
                    const text = s.textContent || s.innerText || '';
                    if (text) {
                        const urlMatches = text.match(/https?:\\/\\/[^"'\\s<>]+\\.(?:m3u8|mpd|ts|m3u)[^"'\\s<>]*/gi) || [];
                        urlMatches.forEach(u => found.push(u.replace(/\\\\u002F/g, '/').replace(/\\\\\\//g, '/')));
                        
                        const jsonMatches = text.match(/(?:file|source|stream|hls|dash|playlist|url)\\s*[:=]\\s*["'](https?:\\/\\/[^"']+)["']/gi) || [];
                        jsonMatches.forEach(jm => {
                            const m = jm.match(/["'](https?:\\/\\/[^"']+)["']/);
                            if (m && m[1]) found.push(m[1].replace(/\\\\u002F/g, '/').replace(/\\\\\\//g, '/'));
                        });
                    }
                });

                const html = (document.documentElement.innerHTML || '').replace(/\\\\\\//g, '/').replace(/\\\\u002F/g, '/');
                const m3u8Matches = html.match(/https?:\\/\\/[^"'\\s<>]+\\.m3u8[^"'\\s<>]*/gi) || [];
                const mpdMatches = html.match(/https?:\\/\\/[^"'\\s<>]+\\.mpd[^"'\\s<>]*/gi) || [];
                
                const atobMatches = [];
                const b64Regex = /(?:atob\\s*\\(\\s*["']([A-Za-z0-9+\\/=]{16,})["']\\s*\\))/gi;
                let m;
                while ((m = b64Regex.exec(html)) !== null) {
                    atobMatches.push(m[1]);
                }

                return {
                    candidates: found.concat(m3u8Matches, mpdMatches),
                    b64: atobMatches.slice(0, 12),
                    iframes: iframes.slice(0, 12),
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


def extract_stream_from_page(page, source_url: str, channel_name: str | None = None, wait_seconds: int = 15):
    captured_urls = []
    
    # Try yt-dlp first for fast and robust extraction
    try:
        import yt_dlp
        ydl_opts = {"quiet": True, "skip_download": True}
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(source_url, download=False)
            if info:
                formats = info.get("formats") or [info]
                for f in formats:
                    u = f.get("url")
                    if u and looks_like_stream(u):
                        captured_urls.append(u)
                if not captured_urls and info.get("url") and looks_like_stream(info.get("url")):
                    captured_urls.append(info.get("url"))
    except Exception:
        pass

    if captured_urls:
        best_url = pick_best_stream(captured_urls, source_url)
        if best_url:
            return best_url, source_url, captured_urls, "ok", {"title": "yt-dlp", "captured_urls": captured_urls}

    interesting_requests = []
    seen = set()
    seen_interesting = set()
    ch_num = extract_channel_num(source_url)

    def record_url(candidate: str):
        if not candidate or candidate.startswith("data:") or candidate.startswith("blob:"):
            return
        full_url = urljoin(source_url, candidate.strip())
        lower = full_url.lower()
        if any(k in lower for k in ["m3u8", "mpd", "stream", "player", "live", "hls", "manifest", "workers.dev", "embed", "channel", "tv=", "playlist"]):
            if full_url not in seen_interesting:
                seen_interesting.add(full_url)
                interesting_requests.append(full_url)
        if full_url not in seen and looks_like_stream(full_url):
            seen.add(full_url)
            captured_urls.append(full_url)

    def on_request(request):
        record_url(request.url)

    def on_response(response):
        record_url(response.url)
        try:
            ct = response.headers.get("content-type", "").lower()
            if "json" in ct or "text" in ct:
                body = response.text()
                for u in re.findall(r"https?://[^\s\"'<>]+\.(?:m3u8|mpd|ts)[^\s\"'<>]*", body, re.IGNORECASE):
                    record_url(u)
        except Exception:
            pass

    page.on("request", on_request)
    page.on("response", on_response)

    try:
        page.goto(source_url, wait_until="domcontentloaded", timeout=40000)
    except Exception as e:
        page.remove_listener("request", on_request)
        page.remove_listener("response", on_response)
        return None, source_url, captured_urls, f"goto_error: {e}", {}

    for _ in range(30):
        try:
            title = page.title()
        except Exception:
            title = ""
        if not is_challenge_title(title) and captured_urls:
            break
        if not is_challenge_title(title) and _ >= 4:
            break
        page.wait_for_timeout(1000)

    click_channel_button(page, channel_name, ch_num)

    play_selectors = [
        "button[aria-label*='play' i]",
        ".vjs-big-play-button",
        ".jw-icon-display",
        ".plyr__control--overlaid",
        ".fp-play",
        ".play-btn",
        "video",
        "button",
        "div[role='button']"
    ]
    for frame in [page.main_frame] + [f for f in page.frames if f != page.main_frame]:
        for sel in play_selectors:
            try:
                loc = frame.locator(sel).first
                if loc.count() > 0:
                    loc.click(timeout=1500, force=True)
            except Exception:
                pass

    for _ in range(wait_seconds):
        try:
            page.evaluate("window.scrollBy(0, 100)")
        except Exception:
            pass
        if len(captured_urls) >= 4 and any(".m3u8" in u.lower() or ".mpd" in u.lower() for u in captured_urls):
            page.wait_for_timeout(1500)
            break
        page.wait_for_timeout(1000)

    all_iframes = []
    total_videos = 0
    total_iframes = 0
    page_title = ""
    try:
        page_title = page.title() or ""
    except Exception:
        pass

    for frame in [page.main_frame] + [f for f in page.frames if f != page.main_frame]:
        info = collect_frame_urls(frame, record_url)
        if isinstance(info, dict):
            total_videos += int(info.get("video_count") or 0)
            total_iframes += int(info.get("iframe_count") or 0)
            for ifr in info.get("iframes") or []:
                full_ifr = urljoin(source_url, ifr.strip())
                if full_ifr not in all_iframes:
                    all_iframes.append(full_ifr)

    frame_urls_list = []
    for f in page.frames:
        if f.url and f.url != "about:blank" and f.url not in frame_urls_list:
            frame_urls_list.append(f.url)

    dom_info = {
        "title": page_title,
        "video_count": total_videos,
        "iframe_count": total_iframes,
        "iframes": all_iframes[:8],
        "loaded_frames": frame_urls_list[:8],
        "captured_urls": captured_urls,
        "interesting_sample": interesting_requests[:10],
    }

    final_page_url = page.url or source_url
    try:
        page.remove_listener("request", on_request)
        page.remove_listener("response", on_response)
    except Exception:
        pass

    best_url = pick_best_stream(captured_urls, source_url)
    status = "ok" if best_url else "no_stream_found"
    return best_url, final_page_url, captured_urls, status, dom_info


def main():
    if not os.path.exists(SOURCES_FILE):
        raise FileNotFoundError(f"لم يتم العثور على {SOURCES_FILE}")

    with open(SOURCES_FILE, "r", encoding="utf-8") as f:
        sources = json.load(f)

    now_iso = datetime.now(timezone.utc).isoformat()
    results = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox", "--autoplay-policy=no-user-gesture-required"]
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
                stream_url, final_page_url, all_found, status, debug_info = extract_stream_from_page(
                    page, url, channel_name=name, wait_seconds=18
                )
            finally:
                try:
                    page.close()
                    context.close()
                except Exception:
                    pass

            current_referer = build_referer(url, final_page_url) if stream_url else None
            final_ua = DEFAULT_USER_AGENT if stream_url else None

            results[ch_id] = {
                "id": ch_id,
                "name": name,
                "source_url": url,
                "page_url": final_page_url,
                "stream_url": stream_url,
                "referer": current_referer,
                "user_agent": final_ua,
                "last_extracted_stream": stream_url,
                "candidates_count": len(all_found),
                "status": status,
                "updated_at": now_iso,
            }
            print(f"   -> status={status} | stream_url={stream_url}")
            if debug_info:
                print(
                    f"   -> title={debug_info.get('title')} | "
                    f"iframes={debug_info.get('iframes')} | "
                    f"loaded_frames={debug_info.get('loaded_frames')} | "
                    f"captured={debug_info.get('captured_urls')} | "
                    f"interesting={debug_info.get('interesting_sample')}"
                )

        browser.close()

    os.makedirs(os.path.dirname(OUTPUT_FILE) or ".", exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

    print(f"[IPTV] Saved results to {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
