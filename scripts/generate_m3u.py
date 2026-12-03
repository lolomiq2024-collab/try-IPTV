import json
import os
from urllib.parse import unquote, urlsplit

INPUT_FILE = "channels/iptv_links.json"
OUTPUT_M3U = "channels/iptv.m3u"


def is_raw_ts_segment(stream_url: str) -> bool:
    """يتحقق مما إذا كان الرابط يشير إلى مقطع .ts خام مؤقت"""
    if not stream_url:
        return False

    target = stream_url
    if "url=" in stream_url:
        raw_part = stream_url.split("url=", 1)[1].split("&", 1)[0]
        target = unquote(raw_part)

    path = urlsplit(target).path.lower()
    return path.endswith(".ts")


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

    for item in items:
        if not isinstance(item, dict):
            continue

        status = (item.get("status") or "").strip().lower()
        if status and status != "ok":
            continue

        stream_url = (item.get("stream_url") or "").strip()
        if not stream_url:
            continue

        if is_raw_ts_segment(stream_url):
            skipped_ts += 1
            continue

        ch_id = (item.get("id") or f"ch_{count + 1}").strip()
        name = (item.get("name") or ch_id).strip()
        referer = (item.get("referer") or "").strip()
        user_agent = (item.get("user_agent") or "").strip()

        extinf_attrs = f'tvg-id="{ch_id}" tvg-name="{name}"'
        if referer:
            extinf_attrs += f' http-referrer="{referer}"'
        if user_agent:
            extinf_attrs += f' http-user-agent="{user_agent}"'

        lines.append(f"#EXTINF:-1 {extinf_attrs},{name}")
        if referer:
            lines.append(f"#EXTVLCOPT:http-referrer={referer}")
        if user_agent:
            lines.append(f"#EXTVLCOPT:http-user-agent={user_agent}")
        lines.append(stream_url)
        count += 1

    os.makedirs(os.path.dirname(OUTPUT_M3U), exist_ok=True)
    with open(OUTPUT_M3U, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")

    print(f"[M3U] Generated {OUTPUT_M3U} with {count} channels (skipped {skipped_ts} raw .ts links).")


if __name__ == "__main__":
    main()
