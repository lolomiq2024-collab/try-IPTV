import json
import os

INPUT_FILE = "channels/iptv_links.json"
OUTPUT_M3U = "channels/iptv.m3u"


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

    for item in items:
        if not isinstance(item, dict):
            continue

        stream_url = (item.get("stream_url") or "").strip()
        if not stream_url:
            continue

        ch_id = (item.get("id") or f"ch_{count + 1}").strip()
        name = (item.get("name") or ch_id).strip()
        referer = (item.get("referer") or "").strip()
        user_agent = (item.get("user_agent") or "").strip()

        lines.append(f'#EXTINF:-1 tvg-id="{ch_id}" tvg-name="{name}",{name}')
        if referer:
            lines.append(f"#EXTVLCOPT:http-referrer={referer}")
        if user_agent:
            lines.append(f"#EXTVLCOPT:http-user-agent={user_agent}")
        lines.append(stream_url)
        count += 1

    os.makedirs(os.path.dirname(OUTPUT_M3U), exist_ok=True)
    with open(OUTPUT_M3U, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")

    print(f"[M3U] Generated {OUTPUT_M3U} with {count} channels.")


if __name__ == "__main__":
    main()
