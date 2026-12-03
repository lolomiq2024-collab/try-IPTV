import argparse
import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone

from playwright.sync_api import sync_playwright

try:
    from tools.extractor import (
        SUPPORTED_EXTENSIONS,
        USER_AGENT,
        VIDEO_PATTERN,
        clean,
        detect_format,
        launch_browser,
        normalize_ar_url,
        resolve_watch_url_in_context,
        try_play,
    )
except ImportError:
    from extractor import (
        SUPPORTED_EXTENSIONS,
        USER_AGENT,
        VIDEO_PATTERN,
        clean,
        detect_format,
        launch_browser,
        normalize_ar_url,
        resolve_watch_url_in_context,
        try_play,
    )

DIRECT_EXT_RE = re.compile(
    rf"\.(?:{'|'.join(SUPPORTED_EXTENSIONS)})(?:[?#&]|$)",
    re.IGNORECASE,
)


def is_direct_media_url(url: str) -> bool:
    return bool(url and DIRECT_EXT_RE.search(url.strip()))


def is_link_alive(url: str, referer: str = "", timeout: int = 6) -> bool:
    if not url or not url.startswith("http"):
        return False
    headers = {"User-Agent": USER_AGENT, "Range": "bytes=0-1023"}
    if referer:
        headers["Referer"] = referer

    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = getattr(resp, "status", 200)
                if code in (200, 206):
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    if "text/html" in ctype:
                        return False
                    return True
        except urllib.error.HTTPError as e:
            if e.code == 405 and method == "HEAD":
                continue
            return False
        except Exception:
            if method == "HEAD":
                continue
            return False
    return False


def pick_best_stream(videos: list[dict]) -> dict | None:
    if not videos:
        return None
    for kw in ("master", "1080", "720"):
        for v in videos:
            if kw in v.get("url", "").lower():
                return v
    for ext in ("m3u8", "mp4"):
        for v in videos:
            if v.get("format") == ext:
                return v
    return videos[0]


def extract_with_shared_browser(
    context,
    page_url: str,
    wait_seconds: int = 6,
    max_embeds: int = 5,
    nav_timeout_ms: int = 15000,
) -> list[dict]:
    found: dict[str, dict] = {}

    def add(url: str, referer: str, source: str):
        url = clean(url)
        if url and url not in found:
            found[url] = {
                "url": url,
                "format": detect_format(url),
                "referer": referer,
                "source": source,
            }

    try:
        resolved_url = resolve_watch_url_in_context(
            context, page_url, wait_seconds=min(wait_seconds, 4)
        )
    except Exception:
        resolved_url = normalize_ar_url(page_url)

    current = {"referer": resolved_url, "source": "page"}

    def handle_response(response):
        try:
            req_url = response.url
            if VIDEO_PATTERN.search(req_url):
                add(
                    req_url,
                    response.request.headers.get("referer", current["referer"]),
                    current["source"],
                )
        except Exception:
            pass

    context.on("response", handle_response)
    page = context.new_page()
    page.set_default_timeout(nav_timeout_ms)
    embeds = []

    try:
        page.goto(resolved_url, wait_until="domcontentloaded", timeout=nav_timeout_ms)
        page.wait_for_timeout(wait_seconds * 1000)
        try_play(page, rounds=1)

        for frame in page.frames:
            try:
                html = clean(frame.content())
            except Exception:
                continue
            for m in VIDEO_PATTERN.findall(html):
                add(
                    m,
                    frame.url or resolved_url,
                    "page" if frame == page.main_frame else "iframe",
                )
            if frame != page.main_frame and frame.url.startswith("http"):
                embeds.append(frame.url)

        try:
            for src in page.eval_on_selector_all(
                "iframe[src]", "els => els.map(e => e.getAttribute('src'))"
            ):
                if src and src.startswith("http"):
                    embeds.append(clean(src))
        except Exception:
            pass
    except Exception as exc:
        print(f"  [!] تعذر إكمال الصفحة {resolved_url}: {str(exc)[:100]}", flush=True)
    finally:
        try:
            context.remove_listener("response", handle_response)
        except Exception:
            pass
        try:
            page.close()
        except Exception:
            pass

    embeds = list(dict.fromkeys(embeds))[:max_embeds]
    for embed_url in embeds:
        if found:
            break
        current["referer"] = embed_url
        current["source"] = embed_url
        context.on("response", handle_response)
        sub = context.new_page()
        sub.set_default_timeout(nav_timeout_ms)
        try:
            sub.set_extra_http_headers({"Referer": resolved_url})
            sub.goto(embed_url, wait_until="domcontentloaded", timeout=nav_timeout_ms)
            sub.wait_for_timeout(min(wait_seconds, 4) * 1000)
            try_play(sub, rounds=1)
            for frame in sub.frames:
                try:
                    html = clean(frame.content())
                except Exception:
                    continue
                for m in VIDEO_PATTERN.findall(html):
                    add(m, embed_url, embed_url)
        except Exception:
            pass
        finally:
            try:
                context.remove_listener("response", handle_response)
            except Exception:
                pass
            try:
                sub.close()
            except Exception:
                pass

    return list(found.values())


def load_json_file(path: str, default):
    if not path or not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read().strip()
            return json.loads(content) if content else default
    except Exception as exc:
        print(f"[!] تعذر قراءة {path}: {exc}", flush=True)
        return default


def save_output_file(output_path: str, results: dict[str, dict]):
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "updated_at": now_iso,
        "total": len(results),
        "items": results,
    }
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def build_tasks(movies_data: list, series_data: list, target_tmdb: str = "") -> list[dict]:
    tasks = []
    target_tmdb = str(target_tmdb or "").strip()

    for m in movies_data or []:
        tmdb = str(m.get("tmdb", "")).strip()
        if not tmdb or (target_tmdb and tmdb != target_tmdb):
            continue
        page_url = (m.get("url") or m.get("page_url") or "").strip()
        if not page_url:
            continue
        tasks.append(
            {
                "key": f"movie_{tmdb}",
                "type": "movie",
                "tmdb": int(tmdb) if tmdb.isdigit() else tmdb,
                "title": m.get("title", ""),
                "page_url": page_url,
            }
        )

    for s in series_data or []:
        tmdb = str(s.get("tmdb", "")).strip()
        if not tmdb or (target_tmdb and tmdb != target_tmdb):
            continue
        series_title = s.get("title", "")
        for season in s.get("seasons") or []:
            s_num = season.get("season_number", 1)
            for ep in season.get("episodes") or []:
                e_num = ep.get("episode_number")
                page_url = (ep.get("page_url") or ep.get("url") or "").strip()
                if e_num is None or not page_url:
                    continue
                tasks.append(
                    {
                        "key": f"tv_{tmdb}_s{s_num}_e{e_num}",
                        "type": "tv",
                        "tmdb": int(tmdb) if tmdb.isdigit() else tmdb,
                        "series_id": str(s.get("series_id", "")),
                        "series_title": series_title,
                        "season": s_num,
                        "episode": e_num,
                        "title": ep.get("title", f"{series_title} S{s_num}E{e_num}"),
                        "page_url": page_url,
                    }
                )

    return tasks


def main():
    parser = argparse.ArgumentParser(description="استخراج دفعي للروابط المباشرة")
    parser.add_argument("--input", default="channels/extract_list.json")
    parser.add_argument("--series-input", default="channels/series_list.json")
    parser.add_argument("--output", default="channels/links.json")
    parser.add_argument("--wait", type=int, default=6)
    parser.add_argument("--page-timeout", type=int, default=15, help="مهلة فتح الصفحة بالثواني")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--tmdb", default="")
    args = parser.parse_args()

    movies_data = load_json_file(args.input, [])
    series_data = load_json_file(args.series_input, [])
    existing_raw = load_json_file(args.output, {})

    existing_items: dict[str, dict] = {}
    if isinstance(existing_raw, dict):
        if isinstance(existing_raw.get("items"), dict):
            existing_items = existing_raw["items"]
        else:
            existing_items = {
                k: v for k, v in existing_raw.items() if isinstance(v, dict) and "direct_url" in v
            }

    tasks = build_tasks(movies_data, series_data, target_tmdb=args.tmdb)
    print(f"إجمالي العناصر المطلوب معالجتها: {len(tasks)}", flush=True)

    results: dict[str, dict] = dict(existing_items) if args.tmdb else {}
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    pending_browser_tasks = []

    for task in tasks:
        key = task["key"]
        page_url = normalize_ar_url(task["page_url"])

        if is_direct_media_url(page_url):
            print(f"[✓] رابط مباشر جاهز: {key}", flush=True)
            results[key] = {
                **task,
                "direct_url": page_url,
                "format": detect_format(page_url),
                "referer": page_url,
                "updated_at": now_iso,
            }
            continue

        old_entry = existing_items.get(key)
        if not args.force and old_entry and old_entry.get("direct_url"):
            if is_link_alive(old_entry["direct_url"], referer=old_entry.get("referer", "")):
                print(f"[↻] الرابط القديم صالح (تخطي): {key}", flush=True)
                results[key] = old_entry
                continue

        pending_browser_tasks.append(task)

    print(f"عدد الصفحات التي تحتاج المتصفح: {len(pending_browser_tasks)}", flush=True)

    if pending_browser_tasks and not args.no_browser:
        nav_ms = max(args.page_timeout, 5) * 1000
        with sync_playwright() as p:
            browser = launch_browser(p, headless=True)
            context = browser.new_context(user_agent=USER_AGENT)
            context.set_default_timeout(nav_ms)

            for idx, task in enumerate(pending_browser_tasks, start=1):
                key = task["key"]
                print(f"[{idx}/{len(pending_browser_tasks)}] استخراج: {key} -> {task['title']}", flush=True)
                videos = extract_with_shared_browser(
                    context,
                    task["page_url"],
                    wait_seconds=args.wait,
                    nav_timeout_ms=nav_ms,
                )
                best = pick_best_stream(videos)
                if best:
                    print(f"    [+] تم التقاط ({best['format']}): {best['url'][:80]}...", flush=True)
                    results[key] = {
                        **task,
                        "direct_url": best["url"],
                        "format": best["format"],
                        "referer": best.get("referer", task["page_url"]),
                        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    }
                else:
                    print(f"    [-] لم يتم العثور على رابط لـ: {key}", flush=True)
                    if key in existing_items:
                        results[key] = existing_items[key]

                if idx % 3 == 0 or idx == len(pending_browser_tasks):
                    save_output_file(args.output, results)

            browser.close()

    save_output_file(args.output, results)
    print(f"\nتم حفظ {len(results)} رابطاً في: {args.output}", flush=True)


if __name__ == "__main__":
    main()
