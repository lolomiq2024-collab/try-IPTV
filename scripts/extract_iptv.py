import json
import os
from datetime import datetime, timezone
from urllib.parse import parse_qs, unquote, urljoin, urlparse
from playwright.sync_api import sync_playwright

SOURCES_FILE = "قنوات.json"  # أو "channels/iptv_sources.json" حسب مسار مشروعك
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
        ".svg", ".ico", ".woff", ".woff2", ".ttf", ".webp"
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


def score_stream(url: str, channel_num: str | None = None) -> int:
    parsed = urlparse(url)
    lower = url.lower()
    s = 0

    if is_proxy_stream_url(url):
        s += 25
    if ".m3u8" in lower or "playlist.m3u8" in lower:
        s += 15
    elif ".mpd" in lower or "manifest" in lower:
        s += 12
    if ".ts" in lower and ".m3u8" not in lower:
        s -= 10
    if parsed.port in (None, 80, 443):
        s += 8
    else:
        s -= 10

    # تفضيل الرابط الذي يحتوي على رقم القناة إن وُجد (مفيد لقنوات مثل ألوان)
    if channel_num:
        if f"channel={channel_num}" in lower or f"/ch{channel_num}" in lower or f"_{channel_num}" in lower:
            s += 20

    # تقليل أولوية الروابط العامة الواضحة مثل default/fallback/ad
    if any(w in lower for w in ["default", "fallback", "promo", "preroll", "ads"]):
        s -= 15

    return s


def pick_best_stream(captured_urls: list[str], source_url: str) -> str | None:
    if not captured_urls:
        return None
    qs = parse_qs(urlparse(source_url).query)
    ch_num = qs.get("channel", [None])[0]
    return sorted(captured_urls, key=lambda u: score_stream(u, ch_num), reverse=True)[0]


def extract_stream_from_page(page, source_url: str, wait_seconds: int = 15):
    captured_urls = []
    interesting_requests = []
    seen = set()
    seen_interesting = set()

    def record_url(candidate: str):
        if not candidate or candidate.startswith("data:") or candidate.startswith("blob:"):
            return
        full_url = urljoin(source_url, candidate.strip())
        lower = full_url.lower()
        if any(k in lower for k in ["m3u8", "mpd", "stream", "player", "live", "hls", "manifest", "workers.dev"]):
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

    page.on("request", on_request)
    page.on("response", on_response)

    try:
        page.goto(source_url, wait_until="domcontentloaded", timeout=35000)
    except Exception as e:
        page.remove_listener("request", on_request)
        page.remove_listener("response", on_response)
        return None, source_url, captured_urls, f"goto_error: {e}", {}

    # انتظار تجاوز صفحة التحقق إن وجدت
    for _ in range(25):
        try:
            title = page.title()
        except Exception:
            title = ""
        if not is_challenge_title(title) and captured_urls:
            break
        if not is_challenge_title(title) and _ >= 3:
            break
        page.wait_for_timeout(1000)

    # محاولة النقر على أزرار التشغيل في الصفحة الرئيسية وداخل الـ frames
    play_selectors = [
        "button[aria-label*='play' i]",
        ".vjs-big-play-button",
        ".jw-icon-display",
        ".plyr__control--overlaid",
        "video",
    ]
    for frame in [page.main_frame] + [f for f in page.frames if f != page.main_frame]:
        for sel in play_selectors:
            try:
                loc = frame.locator(sel).first
                if loc.count() > 0 and loc.is_visible():
                    loc.click(timeout=1500)
            except Exception:
                pass

    for _ in range(wait_seconds):
        if len(captured_urls) >= 2 and any(".m3u8" in u.lower() or ".mpd" in u.lower() for u in captured_urls):
            page.wait_for_timeout(1500)
            break
        page.wait_for_timeout(1000)

    dom_info = {}
    try:
        eval_res = page.evaluate(
            """() => {
                const found = [];
                const iframes = [];
                document.querySelectorAll('iframe').forEach(el => {
                    const src = el.getAttribute('src') || el.src || '';
                    if (src) iframes.push(src);
                    if (el.src) found.push(el.src);
                });
                document.querySelectorAll('video, source').forEach(el => {
                    if (el.src) found.push(el.src);
                    if (el.currentSrc) found.push(el.currentSrc);
                    for (const attr of ['data-src', 'data-url', 'data-stream', 'data-hls']) {
                        const v = el.getAttribute(attr);
                        if (v) found.push(v);
                    }
                });
                const html = document.documentElement.innerHTML || '';
                const m3u8Matches = html.match(/https?:\\/\\/[^"'\\s<>]+\\.m3u8[^"'\\s<>]*/gi) || [];
                const mpdMatches = html.match(/https?:\\/\\/[^"'\\s<>]+\\.mpd[^"'\\s<>]*/gi) || [];
                return {
                    candidates: found.concat(m3u8Matches, mpdMatches),
                    title: document.title || '',
                    video_count: document.querySelectorAll('video').length,
                    iframe_count: document.querySelectorAll('iframe').length,
                    iframes: iframes.slice(0, 6)
                };
            }"""
        )
        if isinstance(eval_res, dict):
            for item in eval_res.get("candidates") or []:
                record_url(item)
            dom_info = {
                "title": eval_res.get("title", ""),
                "video_count": eval_res.get("video_count", 0),
                "iframe_count": eval_res.get("iframe_count", 0),
                "iframes": eval_res.get("iframes", []),
                "captured_urls": captured_urls,
                "interesting_sample": interesting_requests[:8],
            }
    except Exception:
        pass

    final_page_url = page.url or source_url
    page.remove_listener("request", on_request)
    page.remove_listener("response", on_response)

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
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"]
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
            )
            page = context.new_page()
            try:
                stream_url, final_page_url, all_found, status, debug_info = extract_stream_from_page(
                    page, url, wait_seconds=15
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
                print(f"   -> captured={debug_info.get('captured_urls')} | interesting={debug_info.get('interesting_sample')}")

        browser.close()

    os.makedirs(os.path.dirname(OUTPUT_FILE) or ".", exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

    print(f"[IPTV] Saved results to {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
