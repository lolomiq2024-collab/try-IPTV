import json
import os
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
        return any(ext in inner for ext in [".m3u8", ".mpd", ".ts", "/live/"])
    return False


def looks_like_stream(url: str) -> bool:
    if not url:
        return False
    if is_proxy_stream_url(url):
        return True

    lower = url.lower()
    if any(ext in lower for ext in [".m3u8", ".mpd"]):
        return True
    if any(key in lower for key in ["playlist.m3u8", "chunklist", "manifest", "live"]) and (
        "http://" in lower or "https://" in lower
    ):
        if any(
            lower.endswith(bad) or f"{bad}?" in lower
            for bad in [
                ".js",
                ".css",
                ".png",
                ".jpg",
                ".jpeg",
                ".gif",
                ".svg",
                ".ico",
                ".woff",
                ".woff2",
                ".ttf",
            ]
        ):
            return False
        return "m3u8" in lower or "mpd" in lower or "/live/" in lower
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
    return "just a moment" in t or "attention required" in t or "checking your browser" in t


def pick_best_stream(captured_urls: list[str]) -> str | None:
    if not captured_urls:
        return None

    proxy_urls = [u for u in captured_urls if is_proxy_stream_url(u)]
    pool = proxy_urls if proxy_urls else captured_urls

    def score(u: str) -> int:
        parsed = urlparse(u)
        s = 0
        if is_proxy_stream_url(u):
            s += 25
        if ".m3u8" in u.lower():
            s += 10
        if parsed.port in (None, 80, 443):
            s += 8
        else:
            s -= 12
        return s

    return sorted(pool, key=score, reverse=True)[0]


def extract_stream_from_page(page, source_url: str, wait_seconds: int = 12):
    captured_urls = []
    interesting_requests = []
    seen = set()
    seen_interesting = set()

    def record_url(candidate: str):
        if not candidate:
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

    def handle_request(request):
        record_url(request.url)

    def handle_response(response):
        record_url(response.url)

    page.on("request", handle_request)
    page.on("response", handle_response)

    try:
        page.goto(source_url, wait_until="domcontentloaded", timeout=30000)
    except Exception as e:
        page.remove_listener("request", handle_request)
        page.remove_listener("response", handle_response)
        return None, source_url, captured_urls, f"goto_error: {e}", {}

    max_challenge_wait = 22
    for _ in range(max_challenge_wait):
        try:
            current_title = page.title()
        except Exception:
            current_title = ""
        if not is_challenge_title(current_title) and not captured_urls:
            break
        if captured_urls:
            break
        page.wait_for_timeout(1000)

    play_selectors = [
        "button[aria-label*='play' i]",
        ".vjs-big-play-button",
        ".jw-icon-display",
        ".plyr__control--overlaid",
        "video",
    ]
    for sel in play_selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                loc.click(timeout=2000)
        except Exception:
            pass

    steps = max(1, wait_seconds)
    for _ in range(steps):
        if len(captured_urls) >= 2 and any(is_proxy_stream_url(u) for u in captured_urls):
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
                    const dataSrc = el.getAttribute('data-src') || el.getAttribute('data-url');
                    if (dataSrc) found.push(dataSrc);
                });
                const html = document.documentElement.innerHTML || '';
                const matches = html.match(/https?:\\/\\/[^"'\\s<>]+\\.m3u8[^"'\\s<>]*/gi) || [];
                return {
                    candidates: found.concat(matches),
                    title: document.title || '',
                    video_count: document.querySelectorAll('video').length,
                    iframe_count: document.querySelectorAll('iframe').length,
                    iframes: iframes.slice(0, 5)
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

    page.remove_listener("request", handle_request)
    page.remove_listener("response", handle_response)

    best_url = pick_best_stream(captured_urls)
    status = "ok" if best_url else "no_stream_found"
    return best_url, final_page_url, captured_urls, status, dom_info


def main():
    if not os.path.exists(SOURCES_FILE):
        raise FileNotFoundError(f"لم يتم العثور على {SOURCES_FILE}")

    with open(SOURCES_FILE, "r", encoding="utf-8") as f:
        sources = json.load(f)

    existing_output = {}
    if os.path.exists(OUTPUT_FILE):
        try:
            with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
                existing_output = json.load(f)
        except Exception:
            existing_output = {}

    now_iso = datetime.now(timezone.utc).isoformat()
    results = existing_output if isinstance(existing_output, dict) else {}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(user_agent=DEFAULT_USER_AGENT)
        page = context.new_page()

        for item in sources:
            ch_id = item.get("id") or item.get("name") or item.get("url")
            name = item.get("name", ch_id)
            url = item.get("url")
            if not url:
                continue

            print(f"[IPTV] Extracting: {name} ({url})")
            stream_url, final_page_url, all_found, status, debug_info = extract_stream_from_page(
                page, url, wait_seconds=12
            )

            prev = results.get(ch_id, {})
            final_stream = stream_url or prev.get("stream_url")
            current_referer = build_referer(url, final_page_url) if stream_url else None
            final_referer = current_referer or (prev.get("referer") if final_stream else None)
            final_ua = DEFAULT_USER_AGENT if final_stream else None

            results[ch_id] = {
                "id": ch_id,
                "name": name,
                "source_url": url,
                "page_url": final_page_url,
                "stream_url": final_stream,
                "referer": final_referer,
                "user_agent": final_ua,
                "last_extracted_stream": stream_url,
                "candidates_count": len(all_found),
                "status": status,
                "updated_at": now_iso,
            }
            print(
                f"   -> status={status}, page_url={final_page_url}, "
                f"stream_url={stream_url}, referer={final_referer}"
            )
            if debug_info:
                print(f"   -> debug={json.dumps(debug_info, ensure_ascii=False)}")

        browser.close()

    os.makedirs(os.path.dirname(OUTPUT_FILE), exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

    print(f"[IPTV] Saved results to {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
