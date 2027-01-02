import json
import os
from urllib.parse import unquote, urlsplit

INPUT_FILE = os.environ.get("IPTV_LINKS_FILE", "channels/iptv_links.json")
OUTPUT_M3U = os.environ.get("IPTV_OUTPUT_M3U", "channels/iptv.m3u")


def _clean_attr(value: str) -> str:
    return (value or "").replace('"', "'").replace("\r", " ").replace("\n", " ").strip()


def _clean_opt(value: str) -> str:
    return (value or "").replace("\r", "").replace("\n", "").strip()


def is_raw_ts_segment(stream_url: str) -> bool:
    """Check whether the URL points to a temporary raw media segment (.ts/.m4s)."""
    if not stream_url:
        return False

    target = stream_url
    if "url=" in stream_url:
        raw_part = stream_url.split("url=", 1)[1].split("&", 1)[0]
        target = unquote(raw_part)

    path = urlsplit(target).path.lower()
    return path.endswith((".ts", ".m4s", ".cmfa", ".cmfv"))


def main():
    if not os.path.exists(INPUT_FILE):
        raise FileNotFoundError(f"لم يتم العثور على {INPUT_FILE}")

    with open(INPUT_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, dict):
        items = list(data.values())
    elif isinstance(data, list):
        items = data
    else:
        items = []

    lines = ["#EXTM3U"]
    count = 0
    skipped_ts = 0
    skipped_drm = 0
    skipped_status = 0

    for item in items:
        if not isinstance(item, dict):
            continue

        status = (item.get("status") or "").strip().lower()
        if status and status != "ok":
            skipped_status += 1
            continue

        if item.get("has_drm"):
            skipped_drm += 1
            continue

        stream_url = (item.get("stream_url") or "").strip()
        if not stream_url:
            continue

        if is_raw_ts_segment(stream_url):
            skipped_ts += 1
            continue

        ch_id = _clean_attr(item.get("id") or f"ch_{count + 1}")
        name = _clean_attr(item.get("name") or ch_id)
        group = _clean_attr(item.get("group") or "")
        referer = _clean_opt(item.get("referer") or "")
        origin = _clean_opt(item.get("origin") or "")
        user_agent = _clean_opt(item.get("user_agent") or "")
        cookie = _clean_opt(item.get("cookie") or "")

        extinf_attrs = [f'tvg-id="{ch_id}"', f'tvg-name="{name}"']
        if group:
            extinf_attrs.append(f'group-title="{group}"')
        if referer:
            extinf_attrs.append(f'http-referrer="{_clean_attr(referer)}"')
        if origin:
            extinf_attrs.append(f'http-origin="{_clean_attr(origin)}"')
        if user_agent:
            extinf_attrs.append(f'http-user-agent="{_clean_attr(user_agent)}"')

        lines.append(f"#EXTINF:-1 {' '.join(extinf_attrs)},{name}")
        if referer:
            lines.append(f"#EXTVLCOPT:http-referrer={referer}")
        if origin:
            lines.append(f"#EXTVLCOPT:http-origin={origin}")
        if user_agent:
            lines.append(f"#EXTVLCOPT:http-user-agent={user_agent}")
        if cookie:
            lines.append(f"#EXTVLCOPT:http-cookie={cookie}")
        lines.append(stream_url)
        count += 1

    os.makedirs(os.path.dirname(OUTPUT_M3U) or ".", exist_ok=True)
    with open(OUTPUT_M3U, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")

    print(
        f"[M3U] Generated {OUTPUT_M3U} with {count} channels "
        f"(skipped: {skipped_ts} raw segments, {skipped_drm} DRM, {skipped_status} non-ok)."
    )


if __name__ == "__main__":
    main()
