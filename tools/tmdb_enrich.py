#!/usr/bin/env python3
"""يقرأ قوائم channels ويجلب من TMDB معلومات العناصر التي فيها "tmdb":
extract_list.json (بلاطة VOD) -> vod_meta.json، وseries_list.json (بلاطة series) -> series_meta.json.
المفتاح من متغير البيئة TMDB_API_KEY (مفتاح v3 أو رمز v4)."""
import json
import os
import sys
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHANNELS = os.path.join(ROOT, "channels")

# (ملف القائمة، ملف المعلومات، النوع الافتراضي عند غياب "type" في العنصر)
SETS = [
    ("extract_list.json", "vod_meta.json", "movie"),
    ("series_list.json", "series_meta.json", "tv"),
]


def fetch(key, kind, ident, language):
    query = {"language": language}
    headers = {"Accept": "application/json"}
    if len(key) > 40:
        headers["Authorization"] = "Bearer " + key
    else:
        query["api_key"] = key
    url = "https://api.themoviedb.org/3/%s/%d?%s" % (kind, ident, urllib.parse.urlencode(query))
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
        return json.load(r)


def describe(key, kind, ident):
    d = fetch(key, kind, ident, "ar")
    overview = d.get("overview") or fetch(key, kind, ident, "en-US").get("overview", "")
    rating = d.get("vote_average") or 0
    return {
        "title": d.get("title") or d.get("name") or "",
        "year": (d.get("release_date") or d.get("first_air_date") or "")[:4],
        "rating": "%.1f" % rating if rating else "",
        "genres": "، ".join(g["name"] for g in d.get("genres", [])),
        "runtime": d.get("runtime") or 0,
        "seasons": d.get("number_of_seasons") or 0,
        "overview": overview,
        "poster": "https://image.tmdb.org/t/p/w500" + d["poster_path"] if d.get("poster_path") else "",
    }


def process(key, list_name, meta_name, default_kind):
    """يعالج قائمة واحدة. يعيد True عند وجود خطأ يستوجب فشل المهمة."""
    list_path = os.path.join(CHANNELS, list_name)
    meta_path = os.path.join(CHANNELS, meta_name)
    try:
        with open(list_path, encoding="utf-8") as f:
            items = json.load(f)
    except OSError:
        print("::notice::لا يوجد channels/%s، تُخطّى." % list_name)
        return False
    except ValueError as e:
        print("::error file=channels/%s::ملف القائمة ليس JSON صالحاً: %s" % (list_name, e))
        return True
    try:
        with open(meta_path, encoding="utf-8") as f:
            old = json.load(f)
    except (OSError, ValueError):
        old = {}

    wanted = []
    for item in items:
        if not item.get("tmdb"):
            continue
        kind = "tv" if (item.get("type") or default_kind) == "tv" else "movie"
        try:
            wanted.append((kind, int(item["tmdb"])))
        except (TypeError, ValueError):
            print("::warning::رقم tmdb غير صحيح: %r" % item["tmdb"])

    if wanted and not key:
        print("::warning::السر TMDB_API_KEY غير مضاف، فلم تُجلب معلومات %s." % list_name)
        return False

    meta, failed = {}, 0
    for kind, ident in wanted:
        name = "%s:%d" % (kind, ident)
        try:
            meta[name] = describe(key, kind, ident)
        except Exception as e:  # عنصر واحد معطوب لا يوقف البقية
            failed += 1
            print("::warning::تعذّر جلب %s: %s" % (name, e))
            if name in old:
                meta[name] = old[name]

    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    print("%s: عناصر بمعلومات: %d، تعذّر: %d" % (meta_name, len(meta), failed))
    if wanted and failed == len(wanted):
        print("::error::تعذّر جلب كل عناصر %s، تحقق من المفتاح والأرقام." % list_name)
        return True
    return False


def main():
    key = os.environ.get("TMDB_API_KEY", "").strip()
    bad = False
    for list_name, meta_name, default_kind in SETS:
        if process(key, list_name, meta_name, default_kind):
            bad = True
    if bad:
        sys.exit(1)


if __name__ == "__main__":
    main()
