import json
import os
from urllib.parse import quote, unquote, urlsplit, urlunsplit

INPUT_FILE = "channels/iptv_links.json"
OUTPUT_M3U = "channels/iptv.m3u"


def normalize_ts_to_m3u8_if_possible(stream_url: str) -> str:
    """
    إذا كان الرابط يشير إلى مقطع .ts داخل مسار tracks-v1a1/.../YYYY/MM/DD/HH/MM/SS-xxxx.ts
    يحاول تحويله إلى mono.ts.m3u8 سواء كان رابطاً مباشراً أو ممرراً عبر ?url=
    """
    if not stream_url:
        return stream_url

    parsed = urlsplit(stream_url)
    # إذا كان البث ممرراً عبر باراميتر ?url=
    if "url=" in parsed.query:
        parts = parsed.query.split("url=", 1)
        prefix = parts[0] + "url="
        raw_target = unquote(parts[1].split("&", 1)[0])
        rest_query = "&" + parts[1].split("&", 1)[1] if "&" in parts[1] else ""

        fixed_target = _replace_ts_segment_with_m3u8(raw_target)
        if fixed_target != raw_target:
            new_query = prefix + quote(fixed_target, safe="") + rest_query
            return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, parsed.fragment))

    return _replace_ts_segment_with_m3u8(stream_url)


def _replace_ts_segment_with_m3u8(url: str) -> str:
    low = url.lower().split("?", 1)[0]
    if low.endswith(".ts") and "/tracks-" in low:
        base_part = url.split("?", 1)[0]
        # استبدال المقطع الزمني الأخير بـ mono.ts.m3u8
        idx = base_part.rfind("/tracks-")
        if idx != -1:
            after_tracks = base_part[idx + 1 :]
            slash_pos = after_tracks.find("/")
            if slash_pos != -1:
                tracks_dir = after_tracks[:slash_pos]
                return f"{base_part[:idx + 1]}{tracks_dir}/mono.ts.m3u8"
    return url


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

        stream_url = normalize_ts_to_m3u8_if_possible(stream_url)

        # تجاهل الروابط التي تبقى منتهية بـ .ts لأنها مقاطع زمنية قصيرة
        clean_url_path = urlsplit(stream_url).path.lower()
        if "url=" in stream_url:
            inner = unquote(stream_url.split("url=", 1)[1].split("&", 1)[0])
            clean_url_path = urlsplit(inner).path.lower()

        if clean_url_path.endswith(".ts"):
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
