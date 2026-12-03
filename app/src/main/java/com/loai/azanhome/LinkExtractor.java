package com.loai.azanhome;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.graphics.Color;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.os.Message;
import android.os.SystemClock;
import android.view.MotionEvent;
import android.view.ViewGroup;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;

import org.json.JSONArray;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * مستخرج روابط الفيديو (نسخة أندرويد من أداة extractor.py).
 *
 * يفتح الصفحة في WebView مخفي، ويلتقط من طلبات الشبكة أي رابط mp4 / m3u8 / m3u،
 * ثم يدخل كل مشغّل مضمَّن (iframe) مع Referer الصفحة ويحاول الضغط على زر التشغيل.
 * النتيجة قائمة روابط جاهزة للمشغّل (PlayerActivity): كل رابط بصيغة url|hdr:ref=..&ua=..
 */
final class LinkExtractor {

    interface Callback {
        /** entries فارغة إن لم يُعثر على شيء. status نص قصير لسبب الفشل. */
        void onDone(List<String> entries, String status);
    }

    private static final Pattern VIDEO = Pattern.compile(
            "https?://[^\\s\"'<>\\\\]+?\\.(?:mp4|m3u8|m3u)(?:[?#][^\\s\"'<>\\\\]*)?",
            Pattern.CASE_INSENSITIVE);

    private static final int MAX_EMBEDS = 10;
    private static final long TOTAL_TIMEOUT_MS = 75_000;
    private static final long PAGE_WAIT_MS = 7_000;
    private static final long GRACE_AFTER_FOUND_MS = 2_500;

    /** يضغط على أزرار التشغيل الشائعة ويشغّل عناصر video، ويعيد روابط iframe الموجودة. */
    private static final String PLAY_JS =
            "(function(){try{"
            + "var v=document.querySelectorAll('video');"
            + "for(var i=0;i<v.length;i++){try{v[i].muted=true;var p=v[i].play();if(p&&p.catch)p.catch(function(){});}catch(e){}}"
            + "var sel=['.jw-icon-display','.vjs-big-play-button','.plyr__control--overlaid','.fp-play',"
            + "'.play-button','.play-btn','.play','[aria-label*=\"play\" i]','[title*=\"play\" i]','#player','video'];"
            + "for(var j=0;j<sel.length;j++){var e=document.querySelector(sel[j]);"
            + "if(e){try{e.click();}catch(x){}}}"
            + "var f=document.querySelectorAll('iframe[src]'),r=[];"
            + "for(var k=0;k<f.length;k++){r.push(f[k].src);}"
            + "return JSON.stringify(r);}catch(e){return '[]';}})();";

    private final Activity activity;
    private final ViewGroup host;
    private final String pageUrl;
    private final Callback callback;
    private final int maxHeight;
    private final Handler ui = new Handler(Looper.getMainLooper());

    private WebView web;
    private String userAgent = "";
    private boolean finished = false;
    private boolean cancelled = false;

    /** url -> referer (بالترتيب) */
    private final Map<String, String> found = new LinkedHashMap<>();
    private final List<String> queue = new ArrayList<>();
    private final List<String> visited = new ArrayList<>();
    private String currentPage;
    private long foundAt = 0;
    private int embedsOpened = 0;

    private final Runnable timeout = () -> finish("انتهت المهلة دون العثور على رابط");

    LinkExtractor(Activity activity, ViewGroup host, String pageUrl, Callback callback) {
        this(activity, host, pageUrl, 0, callback);
    }

    /** maxHeight > 0: عند وجود عدة روابط بجودات مختلفة يُقدَّم الأعلى جودة دون هذا الارتفاع. */
    LinkExtractor(Activity activity, ViewGroup host, String pageUrl, int maxHeight, Callback callback) {
        this.activity = activity;
        this.host = host;
        this.pageUrl = pageUrl;
        this.maxHeight = maxHeight;
        this.callback = callback;
    }

    @SuppressLint("SetJavaScriptEnabled")
    void start() {
        web = new WebView(activity);
        web.setBackgroundColor(Color.BLACK);
        web.setFocusable(false);
        web.setFocusableInTouchMode(false);
        web.setAlpha(0f);   // مخفي لكنه يعمل (حجمه حقيقي كي تعمل أزرار التشغيل)
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        s.setJavaScriptCanOpenWindowsAutomatically(false);
        s.setSupportMultipleWindows(false);
        userAgent = s.getUserAgentString();

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onCreateWindow(WebView v, boolean dialog, boolean gesture, Message msg) {
                return false;   // لا نافذة منبثقة (إعلانات)
            }
        });
        web.setWebViewClient(new WebViewClient() {
            @Override
            public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
                try {
                    String u = r.getUrl().toString();
                    if (isVideoUrl(u)) {
                        Map<String, String> h = r.getRequestHeaders();
                        String ref = h == null ? null : h.get("Referer");
                        record(u, ref);
                    }
                } catch (Throwable ignored) {
                }
                return null;   // لا نحجب شيئاً
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                // نمنع تحويلات الإعلانات في الصفحة الرئيسية: لا ننتقل إلا بأوامرنا نحن
                return r.isForMainFrame();
            }

            @Override
            public void onPageFinished(WebView v, String url) {
                schedulePlayAttempts();
            }

            @Override
            public boolean onRenderProcessGone(WebView v, RenderProcessGoneDetail d) {
                finish("انهارت عملية عرض الصفحة");
                return true;
            }
        });

        // حجم حقيقي خلف كل شيء، شفاف
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(1280, 720);
        host.addView(web, 0, lp);

        ui.postDelayed(timeout, TOTAL_TIMEOUT_MS);
        visited.add(pageUrl);
        load(pageUrl, null);
    }

    void cancel() {
        cancelled = true;
        finish("أُلغي");
    }

    // ---------- التقاط الروابط ----------

    private static boolean isVideoUrl(String u) {
        if (u == null) return false;
        String path = u;
        int q = path.indexOf('?');
        if (q > 0) path = path.substring(0, q);
        path = path.toLowerCase(Locale.ROOT);
        return path.endsWith(".m3u8") || path.endsWith(".mp4") || path.endsWith(".m3u");
    }

    /** يُستدعى من خيط الشبكة. */
    private void record(final String url, final String referer) {
        ui.post(() -> {
            if (finished || found.containsKey(url)) return;
            found.put(url, referer != null && !referer.isEmpty() ? referer : currentPage);
            if (foundAt == 0) {
                foundAt = SystemClock.uptimeMillis();
                // مهلة قصيرة لالتقاط رابط master بعد أول رابط
                ui.postDelayed(() -> finish(null), GRACE_AFTER_FOUND_MS);
            }
        });
    }

    // ---------- التنقل والتشغيل ----------

    private void load(String url, String referer) {
        if (finished || web == null) return;
        currentPage = url;
        Map<String, String> headers = new HashMap<>();
        if (referer != null) headers.put("Referer", referer);
        web.loadUrl(url, headers);
        // إن لم تُلتقط روابط خلال المهلة ننتقل إلى المشغّل التالي
        ui.postDelayed(() -> nextEmbed(url), PAGE_WAIT_MS + 1500);
    }

    private void schedulePlayAttempts() {
        final String page = currentPage;
        for (int i = 1; i <= 3; i++) {
            final int round = i;
            ui.postDelayed(() -> {
                if (finished || web == null || !page.equals(currentPage)) return;
                web.evaluateJavascript(PLAY_JS, value -> collectIframes(value));
                tapCenter();
            }, 1200L * round + (round == 1 ? 600 : 0));
        }
    }

    /** نقرة حقيقية في منتصف الشاشة لتشغيل المشغّلات داخل iframe من نطاق آخر. */
    private void tapCenter() {
        if (web == null) return;
        long t = SystemClock.uptimeMillis();
        float x = 640f, y = 360f;
        try {
            MotionEvent down = MotionEvent.obtain(t, t, MotionEvent.ACTION_DOWN, x, y, 0);
            MotionEvent up = MotionEvent.obtain(t, t + 60, MotionEvent.ACTION_UP, x, y, 0);
            web.dispatchTouchEvent(down);
            web.dispatchTouchEvent(up);
            down.recycle();
            up.recycle();
        } catch (Throwable ignored) {
        }
    }

    private void collectIframes(String jsValue) {
        if (jsValue == null || finished) return;
        try {
            // evaluateJavascript يعيد نصاً JSON مُغلَّفاً بعلامات اقتباس
            String raw = new JSONArray("[" + jsValue + "]").getString(0);
            JSONArray arr = new JSONArray(raw);
            for (int i = 0; i < arr.length(); i++) {
                String src = arr.getString(i);
                if (src == null || !src.startsWith("http")) continue;
                if (visited.contains(src) || queue.contains(src)) continue;
                queue.add(src);
            }
        } catch (Exception ignored) {
        }
    }

    private void nextEmbed(String fromPage) {
        if (finished || !fromPage.equals(currentPage)) return;
        if (foundAt != 0) return;   // وُجد رابط، ننتظر النهاية
        // أول مرة نتجاوز الصفحة الأصلية نضمن جمع روابط iframe منها
        if (queue.isEmpty() || embedsOpened >= MAX_EMBEDS) {
            finish("لم يتم العثور على رابط فيديو");
            return;
        }
        String next = queue.remove(0);
        visited.add(next);
        embedsOpened++;
        load(next, pageUrl);   // المشغّل يتطلب Referer الصفحة الأصلية
    }

    // ---------- الإنهاء ----------

    private void finish(String failStatus) {
        if (finished) return;
        finished = true;
        ui.removeCallbacksAndMessages(null);
        final List<String> out = buildEntries();
        if (web != null) {
            try {
                host.removeView(web);
                web.stopLoading();
                web.destroy();
            } catch (Throwable ignored) {
            }
            web = null;
        }
        if (cancelled) return;
        callback.onDone(out, out.isEmpty() ? (failStatus != null ? failStatus : "لا توجد روابط") : null);
    }

    /** master أولاً ثم بقية m3u8 ثم mp4، كلٌّ مع الترويسات. */
    private List<String> buildEntries() {
        List<String> urls = new ArrayList<>(found.keySet());
        List<String> sorted = new ArrayList<>();
        for (String u : urls) if (isMaster(u)) sorted.add(u);
        for (String u : urls) if (!sorted.contains(u) && u.toLowerCase(Locale.ROOT).contains(".m3u8")) sorted.add(u);
        for (String u : urls) if (!sorted.contains(u)) sorted.add(u);
        if (maxHeight > 0) sorted = byQuality(sorted);
        List<String> out = new ArrayList<>();
        for (String u : sorted) {
            String ref = found.get(u);
            out.add(u + "|hdr:ref=" + Uri.encode(ref == null ? pageUrl : ref)
                    + "&ua=" + Uri.encode(userAgent));
        }
        return out;
    }

    private static final Pattern QUALITY = Pattern.compile("(?<![0-9])(2160|1440|1080|720|576|480|360|240)(?![0-9])");

    /** الارتفاع المذكور في مسار الرابط (مثل 480 أو 720p)، أو 0 إن لم يُذكر. */
    private static int heightOf(String u) {
        String path = u;
        int q = path.indexOf('?');
        if (q > 0) path = path.substring(0, q);
        Matcher m = QUALITY.matcher(path.toLowerCase(Locale.ROOT));
        int h = 0;
        while (m.find()) h = Integer.parseInt(m.group(1));
        return h;
    }

    /**
     * ترتيب لسقف الجودة: master أولاً (المشغّل يختار منه دون السقف)، ثم الروابط المعلنة جودتها دون السقف
     * من الأعلى للأدنى (480 قبل 360)، ثم غير المعلنة، وأخيراً الأعلى من السقف كاحتياط.
     */
    private List<String> byQuality(List<String> in) {
        List<String> master = new ArrayList<>();
        List<String> within = new ArrayList<>();
        List<String> unknown = new ArrayList<>();
        List<String> above = new ArrayList<>();
        for (String u : in) {
            int h = heightOf(u);
            if (isMaster(u)) master.add(u);
            else if (h == 0) unknown.add(u);
            else if (h <= maxHeight) within.add(u);
            else above.add(u);
        }
        java.util.Collections.sort(within, (a, b) -> heightOf(b) - heightOf(a));   // ثابت: يحفظ ترتيب المتساوي
        List<String> out = new ArrayList<>(master);
        out.addAll(within);
        out.addAll(unknown);
        out.addAll(above);
        return out;
    }

    private static boolean isMaster(String u) {
        Matcher m = Pattern.compile("master|playlist", Pattern.CASE_INSENSITIVE).matcher(u);
        return m.find() && u.toLowerCase(Locale.ROOT).contains(".m3u8");
    }
}
