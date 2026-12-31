"""يستخرج روابط m3u8 من صفحات البث الرسمية. التشغيل: python extract.py"""
import re

from playwright.sync_api import sync_playwright

CHANNELS = [  # (الاسم، المجموعة، صفحة البث الرسمية)
    ("التلفزيون الأردني", "الأردن", "https://www.jrtv.gov.jo/ar/live-tv"),
    ("القناة الرياضية الأردنية", "الأردن", "https://www.jrtv.gov.jo/ar/tv-izle/%D8%A7%D9%84%D9%82%D9%86%D8%A7%D8%A9-%D8%A7%D9%84%D8%B1%D9%8A%D8%A7%D8%B6%D9%8A%D8%A9/413703?list=943396&name=%D8%A7%D9%84%D8%A8%D8%AB-%D8%A7%D9%84%D9%85%D8%A8%D8%A7%D8%B4%D8%B1"),
    ("المملكة", "الأردن", "https://almamlakatv.com/ar/live"),
    ("رؤيا", "رؤيا", "https://roya.tv/live-stream?lang=en"),
    ("رؤيا الإخبارية", "رؤيا", "https://roya.tv/live-stream/21?lang=en"),
    ("القرآن الكريم", "السعودية", "https://aloula.sba.sa/en/live/quran"),
    ("السنة النبوية", "السعودية", "https://aloula.sba.sa/en/live/sunna"),
]


def extract(browser, page_url):
    """يعيد (رابط البث، المرجع) أو None."""
    context = browser.new_context(locale="ar-JO")
    page = context.new_page()
    found = []
    context.on("request", lambda r: found.append((r.url, r.headers.get("referer", page_url)))
               if ".m3u8" in r.url.lower() else None)
    try:
        response = page.goto(page_url, wait_until="domcontentloaded", timeout=60000)
        for attempt in range(30):
            if found:
                break
            page.wait_for_timeout(1000)
            if attempt in (5, 10, 18):  # محاولة الضغط على زر التشغيل
                for frame in page.frames:
                    try:
                        frame.locator(".vjs-big-play-button, .jw-icon-display, "
                                      "[aria-label*='play' i], video").first.click(timeout=1500)
                    except Exception:
                        pass
        page.wait_for_timeout(2000)
        if not found:  # الرابط قد يكون مكتوباً في الصفحة دون أن يطلبه المشغّل
            for frame in page.frames:
                try:
                    html = frame.content().replace("\\/", "/").replace("\\u002F", "/")
                except Exception:
                    continue
                match = re.search(r"""https?://[^\s"'<>\\]+\.m3u8[^\s"'<>\\]*""", html)
                if match:
                    found.append((match.group(0).replace("&amp;", "&"), page_url))
                    break
        if not found:  # تشخيص سبب الفشل
            print("   الحالة:", response.status if response else "?", "| العنوان:", page.title())
            for frame in page.frames[1:]:
                print("   إطار:", frame.url[:150])
    except Exception as error:
        print("   خطأ:", str(error).splitlines()[0])
    finally:
        context.close()
    # أول طلب يكون عادة القائمة الرئيسية بكل الجودات
    return found[0] if found else None


def main():
    lines = ["#EXTM3U"]
    with sync_playwright() as p:
        args = ["--autoplay-policy=no-user-gesture-required"]
        try:  # Chrome يشغّل H.264 بخلاف Chromium
            browser = p.chromium.launch(channel="chrome", args=args)
        except Exception:
            browser = p.chromium.launch(args=args)
        for name, group, url in CHANNELS:
            result = extract(browser, url)
            print("✅" if result else "❌", name)
            if result:
                stream, referer = result
                lines += [f'#EXTINF:-1 group-title="{group}",{name}',
                          f"#EXTVLCOPT:http-referrer={referer}", stream]
        browser.close()
    with open("channels.m3u8", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
