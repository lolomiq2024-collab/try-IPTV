import argparse
import json
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright
from tools.extractor import (
    USER_AGENT,
    launch_browser,
    normalize_ar_url,
    resolve_watch_url_in_context,
)


def upgrade_single_json(
    json_path: Path, context, wait_seconds: int = 5
) -> bool:
    data = json.loads(json_path.read_text(encoding="utf-8"))
    changed = False

    items = data if isinstance(data, list) else [data]
    for item in items:
        if not isinstance(item, dict):
            continue
        for season in item.get("seasons", []):
            for ep in season.get("episodes", []):
                raw_url = ep.get("page_url", "")
                if not raw_url:
                    continue
                norm_url = normalize_ar_url(raw_url)
                if "/episode/" in urlparse(norm_url).path:
                    resolved = resolve_watch_url_in_context(
                        context, norm_url, wait_seconds=wait_seconds
                    )
                    if resolved != raw_url:
                        ep["page_url"] = resolved
                        changed = True
                elif norm_url != raw_url:
                    ep["page_url"] = norm_url
                    changed = True

    if changed:
        json_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    return changed


def upgrade_target(
    target_path: Path, wait_seconds: int = 5, headless: bool = True
) -> None:
    if not target_path.exists():
        raise FileNotFoundError(f"لم يتم العثور على المسار: {target_path}")

    if target_path.is_file():
        files = [target_path]
    else:
        files = sorted(target_path.rglob("*.json"))

    if not files:
        print(f"لم يتم العثور على ملفات JSON في: {target_path}")
        return

    with sync_playwright() as p:
        browser = launch_browser(p, headless=headless)
        context = browser.new_context(user_agent=USER_AGENT)
        try:
            for json_file in files:
                try:
                    updated = upgrade_single_json(
                        json_file, context, wait_seconds=wait_seconds
                    )
                    status = "تم التحديث" if updated else "لا يحتاج تعديل"
                    print(f"[{status}] {json_file}")
                except Exception as exc:
                    print(f"[خطأ] {json_file}: {exc}")
        finally:
            browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="تحويل روابط /episode/ إلى /watch/ داخل ملف JSON أو مجلد كامل"
    )
    parser.add_argument(
        "target",
        nargs="?",
        default="channels",
        help="مسار ملف JSON أو مجلد (الافتراضي: channels)",
    )
    parser.add_argument("--wait", type=int, default=5, help="ثواني الانتظار لكل صفحة")
    args = parser.parse_args()

    upgrade_target(Path(args.target), wait_seconds=args.wait, headless=True)