package com.loai.azanhome;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.ColorDrawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.StateListDrawable;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.widget.AbsListView;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.GridView;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * أفلام ومسلسلات: قوائم يوتيوب تُعرض فوق الصفحة بملء الشاشة داخل MainActivity وتُشغَّل بمشغّل أصلي (NativeQueuePlayer) دون WebView.
 * عند الأذان تُخفى اللوحة ويتوقف الفيديو (hold)، وبعد انتهائه تعود ويكمل من مكانه (release).
 */
final class MoviesPanel {

    // رابط ملف القوائم على GitHub: عدّل الملف هناك فتتحدث القوائم تلقائياً دون إعادة بناء التطبيق
    private static final String CONFIG_URL =
            "https://raw.githubusercontent.com/lolomiq2024-collab/yt-playlists/main/playlists.json";

    // احتياط أخير إن تعذّرت قراءة الملف المرفق assets/playlists.json: {الاسم, المعرّف, النوع}
    // النوع: p = قائمة تشغيل ، v = فيديو مفرد
    private static final String[][] DEFAULTS = {
            {"مايا النحلة", "PL6qk-0ihmmB4O53zIbVntvbJIy_qgtbJk", "p"}
    };

    private static final String PREFS = "yt_playlists";
    private static final String KEY_USER = "user_lists";
    private static final String KEY_REMOTE = "remote_json";
    private static final String KEY_LAST_ID = "last_id";

    private static final long REFRESH_INTERVAL_MS = 10 * 60 * 1000L;
    /** يختفي شريط تحكم اللمس بعد هذه المدة من آخر لمسة. */
    private static final long CONTROLS_MS = 5_000;

    private static final int BG = 0xFF121212;
    private static final int ACCENT = 0xFFF5B301;

    /** ألوان بلاطات القوائم (بتدرج)، وهي ألوان بلاطات الشاشة الرئيسية وتتكرر بالترتيب. */
    private static final int[][] TILE_COLORS = {
            {0xFFA2909D, 0xFF6B596A}, {0xFFE0457B, 0xFF8A1C4F}, {0xFF14937F, 0xFF0B5560},
            {0xFFC98A2C, 0xFF7A4510}, {0xFFF28D4E, 0xFFD6552A}, {0xFF1D9BC0, 0xFF0C5F85},
            {0xFF2FA070, 0xFF166A45}
    };
    private static final int TILE_HEIGHT_DP = 128;
    private static final int TILE_RADIUS_DP = 30;

    private static final Pattern LIST_PARAM = Pattern.compile("[?&]list=([A-Za-z0-9_-]+)");
    private static final Pattern VIDEO_URL =
            Pattern.compile("(?:[?&]v=|youtu\\.be/|/shorts/|/live/|/embed/)([A-Za-z0-9_-]{11})");
    private static final Pattern LIST_ID = Pattern.compile("^(PL|UU|OL|FL|LL)[A-Za-z0-9_-]{10,}$");
    private static final Pattern VIDEO_ID = Pattern.compile("^[A-Za-z0-9_-]{11}$");
    private static final Pattern VALID_ID = Pattern.compile("^[A-Za-z0-9_-]{10,}$");

    private final ArrayList<String[]> remote = new ArrayList<>();
    private final ArrayList<String[]> user = new ArrayList<>();
    private final ArrayList<String[]> lists = new ArrayList<>();
    private int current = -1;
    private String currentId = null;
    private boolean playing = false;
    private long lastFetch = 0;

    private final Activity activity;
    private final Runnable onClose;
    private boolean held = false;       // الأذان يعمل الآن
    private boolean destroyed = false;
    private AlertDialog dialog;
    private GridView grid;

    private final FrameLayout rootFrame;
    private LinearLayout content;
    private FrameLayout playerHolder;
    private NativeQueuePlayer qp;     // مشغّل أصلي بلا WebView
    private BaseAdapter adapter;
    private LinearLayout controls;    // أزرار التحكم باللمس أثناء التشغيل
    private TextView playButton;
    private final Runnable hideControls = () -> {
        if (controls != null) controls.setVisibility(View.GONE);
    };

    MoviesPanel(Activity activity, Runnable onClose) {
        this.activity = activity;
        this.onClose = onClose;

        loadLists();
        setupAdapter();
        qp = new NativeQueuePlayer(activity);
        qp.view().setOnClickListener(v -> toggleControls());   // لمس الفيديو
        qp.view().setFocusable(false);

        rootFrame = new FrameLayout(activity);
        rootFrame.setBackgroundColor(BG);
        rootFrame.setClickable(true);   // لا تمرّ اللمسات إلى الصفحة التي تحتها
        buildLayout();

        fetchRemote();
    }

    View view() {
        return rootFrame;
    }

    // ---------- بيانات القوائم ----------

    private SharedPreferences prefs() {
        return activity.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    private void loadLists() {
        SharedPreferences sp = prefs();

        remote.clear();
        String cached = sp.getString(KEY_REMOTE, null);
        if (cached == null || !parseRemote(cached, remote)) {
            remote.clear();
            // قبل أول تحميل ناجح: النسخة المرفقة بالتطبيق من ملف القوائم
            String bundled = readBundled();
            if (bundled == null || !parseRemote(bundled, remote)) {
                for (String[] d : DEFAULTS) remote.add(d);
            }
        }

        user.clear();
        String raw = sp.getString(KEY_USER, null);
        if (raw != null) {
            try {
                JSONArray arr = new JSONArray(raw);
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject o = arr.getJSONObject(i);
                    user.add(new String[]{o.getString("name"), o.getString("id"), o.optString("type", "p")});
                }
            } catch (Exception ignored) {
            }
        }
        rebuild();
    }

    private String readBundled() {
        try (InputStream in = activity.getAssets().open("playlists.json")) {
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            int n;
            while ((n = in.read(buf)) > 0) bos.write(buf, 0, n);
            return bos.toString("UTF-8");
        } catch (Exception e) {
            return null;
        }
    }

    private void saveUser() {
        try {
            JSONArray arr = new JSONArray();
            for (String[] l : user) {
                JSONObject o = new JSONObject();
                o.put("name", l[0]);
                o.put("id", l[1]);
                o.put("type", l[2]);
                arr.put(o);
            }
            prefs().edit().putString(KEY_USER, arr.toString()).apply();
        } catch (Exception ignored) {
        }
    }

    private void rebuild() {
        lists.clear();
        lists.addAll(remote);
        lists.addAll(user);
        current = indexOfId(currentId);
    }

    private int indexOfId(String id) {
        if (id == null) return -1;
        for (int i = 0; i < lists.size(); i++) {
            if (lists.get(i)[1].equals(id)) return i;
        }
        return -1;
    }

    // يستخرج {المعرّف, النوع} من رابط يوتيوب (قائمة أو فيديو) أو من معرّف مجرّد
    private static String[] extractTarget(String input) {
        if (input == null) return null;
        input = input.trim();
        if (input.isEmpty()) return null;
        Matcher m = LIST_PARAM.matcher(input);
        if (m.find()) return new String[]{m.group(1), "p"};
        m = VIDEO_URL.matcher(input);
        if (m.find()) return new String[]{m.group(1), "v"};
        if (LIST_ID.matcher(input).matches()) return new String[]{input, "p"};
        if (VIDEO_ID.matcher(input).matches()) return new String[]{input, "v"};
        return null;
    }

    private static boolean parseRemote(String raw, ArrayList<String[]> out) {
        try {
            String text = raw.trim();
            if (text.startsWith("﻿")) text = text.substring(1);
            JSONObject root = new JSONObject(text);
            JSONArray arr = root.getJSONArray("playlists");
            ArrayList<String[]> tmp = new ArrayList<>();
            for (int i = 0; i < arr.length(); i++) {
                JSONObject o = arr.getJSONObject(i);
                String name = o.getString("name").trim();
                String[] t = null;
                if (o.has("url")) {
                    t = extractTarget(o.getString("url"));
                } else if (o.has("video")) {
                    String v = o.getString("video").trim();
                    if (VIDEO_ID.matcher(v).matches()) t = new String[]{v, "v"};
                } else if (o.has("id")) {
                    String id = o.getString("id").trim();
                    if (VALID_ID.matcher(id).matches()) t = new String[]{id, "p"};
                }
                if (!name.isEmpty() && t != null) {
                    tmp.add(new String[]{name, t[0], t[1]});
                }
            }
            if (tmp.isEmpty()) return false;
            out.clear();
            out.addAll(tmp);
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    // تحميل ملف القوائم من الإنترنت وتحديث القائمة دون مقاطعة التشغيل الحالي
    private void fetchRemote() {
        lastFetch = System.currentTimeMillis();
        new Thread(() -> {
            HttpURLConnection c = null;
            try {
                c = (HttpURLConnection) new URL(CONFIG_URL + "?t=" + System.currentTimeMillis()).openConnection();
                c.setConnectTimeout(8000);
                c.setReadTimeout(8000);
                c.setUseCaches(false);
                Tls.apply(activity, c);
                if (c.getResponseCode() != 200) return;
                InputStream in = c.getInputStream();
                ByteArrayOutputStream bos = new ByteArrayOutputStream();
                byte[] buf = new byte[4096];
                int n;
                while ((n = in.read(buf)) > 0) bos.write(buf, 0, n);
                String raw = bos.toString("UTF-8");

                ArrayList<String[]> parsed = new ArrayList<>();
                if (!parseRemote(raw, parsed)) return;

                prefs().edit().putString(KEY_REMOTE, raw).apply();

                activity.runOnUiThread(() -> {
                    if (destroyed) return;
                    remote.clear();
                    remote.addAll(parsed);
                    rebuild();
                    adapter.notifyDataSetChanged();
                });
            } catch (Exception ignored) {
            } finally {
                if (c != null) c.disconnect();
            }
        }).start();
    }

    // ---------- المشغّل ----------

    private void play(int index) {
        if (index < 0 || index >= lists.size()) return;
        String[] item = lists.get(index);
        current = index;
        currentId = item[1];
        prefs().edit().putString(KEY_LAST_ID, currentId).apply();
        adapter.notifyDataSetChanged();
        playing = true;
        buildLayout();
        qp.start(item[1], item[2]);
    }

    // العودة إلى قائمة القوائم وإيقاف التشغيل
    private void goHome() {
        playing = false;
        currentId = null;
        current = -1;
        qp.stop();
        buildLayout();
        adapter.notifyDataSetChanged();
        grid.requestFocus();
    }

    // ---------- الواجهة ----------

    private int dp(int v) {
        return Math.round(v * activity.getResources().getDisplayMetrics().density);
    }

    private void setupAdapter() {
        adapter = new BaseAdapter() {
            @Override
            public int getCount() {
                return lists.size();
            }

            @Override
            public Object getItem(int i) {
                return lists.get(i);
            }

            @Override
            public long getItemId(int i) {
                return i;
            }

            @Override
            public View getView(int i, View convert, ViewGroup parent) {
                TextView t = (convert instanceof TextView) ? (TextView) convert : new TextView(activity);
                t.setLayoutParams(new AbsListView.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT, dp(TILE_HEIGHT_DP)));
                t.setPadding(dp(16), dp(10), dp(16), dp(10));
                t.setTextSize(20);
                t.setTypeface(Typeface.DEFAULT_BOLD);
                t.setGravity(Gravity.CENTER);
                t.setMaxLines(3);
                t.setEllipsize(TextUtils.TruncateAt.END);
                t.setShadowLayer(dp(3), 0, dp(1), 0x80000000);
                boolean sel = i == current;
                t.setText((sel ? "▶  " : "") + lists.get(i)[0]);
                t.setTextColor(Color.WHITE);
                GradientDrawable bg = new GradientDrawable(GradientDrawable.Orientation.TL_BR,
                        TILE_COLORS[i % TILE_COLORS.length].clone());
                bg.setCornerRadius(dp(TILE_RADIUS_DP));
                if (sel) bg.setStroke(dp(3), ACCENT);
                t.setBackground(bg);
                return t;
            }
        };
    }

    private void buildLayout() {
        if (qp.view().getParent() != null) ((ViewGroup) qp.view().getParent()).removeView(qp.view());
        if (content != null) rootFrame.removeView(content);

        content = new LinearLayout(activity);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setBackgroundColor(BG);
        content.setLayoutDirection(View.LAYOUT_DIRECTION_RTL);

        playerHolder = new FrameLayout(activity);
        playerHolder.setBackgroundColor(Color.BLACK);
        playerHolder.addView(qp.view(), new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        TextView toggle = new TextView(activity);
        toggle.setText("☰");
        toggle.setTextColor(Color.WHITE);
        toggle.setTextSize(22);
        toggle.setGravity(Gravity.CENTER);
        toggle.setBackgroundColor(0x66000000);
        toggle.setOnClickListener(v -> goHome());
        playerHolder.addView(toggle, new FrameLayout.LayoutParams(
                dp(44), dp(44), Gravity.LEFT | Gravity.CENTER_VERTICAL));

        if (current >= 0 && "p".equals(lists.get(current)[2])) {
            TextView episodes = new TextView(activity);
            episodes.setText("الحلقات");
            episodes.setTextColor(Color.WHITE);
            episodes.setTextSize(18);
            episodes.setPadding(dp(16), dp(8), dp(16), dp(8));
            episodes.setBackgroundColor(0x99000000);
            episodes.setOnClickListener(v -> showEpisodes());
            FrameLayout.LayoutParams epLp = new FrameLayout.LayoutParams(
                    ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT,
                    Gravity.TOP | Gravity.LEFT);
            epLp.setMargins(dp(12), dp(12), 0, 0);
            playerHolder.addView(episodes, epLp);
        }

        addControls();

        LinearLayout side = new LinearLayout(activity);
        side.setOrientation(LinearLayout.VERTICAL);

        Button add = new Button(activity);
        add.setText("+ إضافة رابط");
        add.setTextColor(Color.BLACK);
        add.setBackground(focusable(ACCENT));
        add.setOnClickListener(v -> showAddDialog());
        Button exit = new Button(activity);
        exit.setText("✕ رجوع");
        exit.setTextColor(Color.WHITE);
        exit.setBackground(focusable(0xFF333333));
        exit.setOnClickListener(v -> close());

        TextView title = new TextView(activity);
        title.setText("أفلام ومسلسلات");
        title.setTextColor(ACCENT);
        title.setTextSize(24);

        LinearLayout header = new LinearLayout(activity);
        header.setGravity(Gravity.CENTER_VERTICAL);
        header.addView(title, new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        header.addView(add);
        LinearLayout.LayoutParams exitLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        exitLp.setMarginStart(dp(12));
        header.addView(exit, exitLp);
        LinearLayout.LayoutParams headerLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        headerLp.setMargins(dp(16), dp(12), dp(16), dp(8));
        side.addView(header, headerLp);

        grid = new GridView(activity);
        // إطار أبيض فوق البلاطة المحددة بالريموت أو الملموسة
        GradientDrawable frame = new GradientDrawable();
        frame.setColor(0x1FFFFFFF);
        frame.setStroke(dp(4), Color.WHITE);
        frame.setCornerRadius(dp(TILE_RADIUS_DP));
        grid.setSelector(frame);
        grid.setDrawSelectorOnTop(true);
        grid.setColumnWidth(dp(200));
        grid.setNumColumns(GridView.AUTO_FIT);
        grid.setStretchMode(GridView.STRETCH_COLUMN_WIDTH);
        grid.setHorizontalSpacing(dp(14));
        grid.setVerticalSpacing(dp(14));
        grid.setPadding(dp(16), dp(8), dp(16), dp(16));
        grid.setClipToPadding(false);
        grid.setAdapter(adapter);
        grid.setOnItemClickListener((p, v, pos, id) -> play(pos));
        grid.setOnItemLongClickListener((p, v, pos, id) -> {
            if (pos >= remote.size()) confirmDelete(pos);
            return true;
        });
        side.addView(grid, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        if (playing) {
            content.addView(playerHolder, new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        } else {
            content.addView(side, new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        }

        rootFrame.addView(content, 0, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
    }

    // ---------- التحكم باللمس ----------

    /** شريط أسفل الفيديو: تشغيل/إيقاف وتقديم وتأخير، ومع القوائم الحلقة السابقة والتالية. يبقى مخفياً حتى يُلمس الفيديو. */
    private void addControls() {
        rootFrame.removeCallbacks(hideControls);
        controls = new LinearLayout(activity);
        controls.setLayoutDirection(View.LAYOUT_DIRECTION_LTR);
        controls.setVisibility(View.GONE);

        boolean list = current >= 0 && "p".equals(lists.get(current)[2]);
        if (list) controlButton("السابقة", () -> qp.previous());
        controlButton("« 10", () -> qp.seekBy(-1));
        playButton = controlButton("إيقاف", () -> qp.togglePlay());
        controlButton("10 »", () -> qp.seekBy(1));
        if (list) controlButton("التالية", () -> qp.next());

        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
        lp.setMargins(0, 0, 0, dp(24));
        playerHolder.addView(controls, lp);
    }

    private TextView controlButton(String text, Runnable action) {
        TextView b = new TextView(activity);
        b.setText(text);
        b.setTextColor(Color.WHITE);
        b.setTextSize(18);
        b.setGravity(Gravity.CENTER);
        b.setMinWidth(dp(88));
        b.setMinHeight(dp(56));
        b.setPadding(dp(14), dp(8), dp(14), dp(8));
        b.setBackgroundColor(0x99000000);
        b.setOnClickListener(v -> {
            action.run();
            showControls();
        });
        b.setFocusable(false);   // الريموت يتحكم بالأزرار مباشرة (handleKey)
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(dp(5), 0, dp(5), 0);
        controls.addView(b, lp);
        return b;
    }

    private void toggleControls() {
        if (controls == null || !playing) return;
        if (controls.getVisibility() == View.VISIBLE) {
            rootFrame.removeCallbacks(hideControls);
            hideControls.run();
        } else {
            showControls();
        }
    }

    private void showControls() {
        playButton.setText(qp.isPlaying() ? "إيقاف" : "تشغيل");
        controls.setVisibility(View.VISIBLE);
        rootFrame.removeCallbacks(hideControls);
        rootFrame.postDelayed(hideControls, CONTROLS_MS);
    }

    /** خلفية زر بإطار أبيض عند التركيز عليه بالريموت. */
    private StateListDrawable focusable(int color) {
        GradientDrawable on = new GradientDrawable();
        on.setColor(color);
        on.setStroke(dp(3), Color.WHITE);
        StateListDrawable d = new StateListDrawable();
        d.addState(new int[]{android.R.attr.state_focused}, on);
        d.addState(new int[]{}, new ColorDrawable(color));
        return d;
    }

    private void showAddDialog() {
        LinearLayout box = new LinearLayout(activity);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(20), dp(12), dp(20), 0);
        box.setLayoutDirection(View.LAYOUT_DIRECTION_RTL);

        TextView nameLabel = new TextView(activity);
        nameLabel.setText("الاسم");
        EditText nameInput = new EditText(activity);
        nameInput.setSingleLine(true);

        TextView linkLabel = new TextView(activity);
        linkLabel.setText("رابط القائمة أو الفيديو");
        EditText linkInput = new EditText(activity);
        linkInput.setSingleLine(true);

        box.addView(nameLabel);
        box.addView(nameInput);
        box.addView(linkLabel);
        box.addView(linkInput);

        dialog = new AlertDialog.Builder(activity)
                .setTitle("إضافة رابط")
                .setView(box)
                .setPositiveButton("إضافة", (d, w) -> {
                    String[] t = extractTarget(linkInput.getText().toString());
                    if (t == null) {
                        Toast.makeText(activity, "الرابط غير صحيح", Toast.LENGTH_SHORT).show();
                        return;
                    }
                    String name = nameInput.getText().toString().trim();
                    if (name.isEmpty()) {
                        name = ("v".equals(t[1]) ? "فيديو " : "قائمة ") + (lists.size() + 1);
                    }
                    user.add(new String[]{name, t[0], t[1]});
                    saveUser();
                    rebuild();
                    adapter.notifyDataSetChanged();
                    play(lists.size() - 1);
                })
                .setNegativeButton("إلغاء", null)
                .show();
    }

    private void confirmDelete(int pos) {
        dialog = new AlertDialog.Builder(activity)
                .setTitle(lists.get(pos)[0])
                .setMessage("حذف هذا العنصر؟")
                .setPositiveButton("حذف", (d, w) -> {
                    int userIndex = pos - remote.size();
                    if (userIndex < 0 || userIndex >= user.size()) return;
                    boolean wasCurrent = pos == current;
                    user.remove(userIndex);
                    saveUser();
                    rebuild();
                    if (wasCurrent) {
                        currentId = null;
                        current = -1;
                    }
                    adapter.notifyDataSetChanged();
                })
                .setNegativeButton("إلغاء", null)
                .show();
    }

    // ---------- اختيار الحلقة ----------

    void showEpisodes() {
        if (!playing || held || destroyed) return;
        if (dialog != null && dialog.isShowing()) return;
        final int count = qp.count();
        if (count < 2) {
            Toast.makeText(activity, "قائمة الحلقات غير متاحة الآن", Toast.LENGTH_SHORT).show();
            return;
        }
        dialog = new AlertDialog.Builder(activity)
                .setTitle("اختر الحلقة")
                .setSingleChoiceItems(qp.titles(),
                        Math.max(0, Math.min(qp.currentIndex(), count - 1)), (d, which) -> {
                            d.dismiss();
                            qp.playAt(which);
                        })
                .setNegativeButton("إلغاء", null)
                .show();
    }

    // ---------- الأذان ----------

    /** بداية الأذان: إيقاف الفيديو في مكانه وإخفاء اللوحة ليظهر الأذان. */
    void hold() {
        if (held || destroyed) return;
        held = true;
        if (dialog != null) {
            dialog.dismiss();   // النافذة المنبثقة تغطي شاشة الأذان
            dialog = null;
        }
        rootFrame.setVisibility(View.GONE);
        qp.hold();
    }

    /** انتهاء الأذان: تعود اللوحة ويكمل الفيديو من حيث توقف. */
    void release() {
        if (!held || destroyed) return;
        held = false;
        rootFrame.setVisibility(View.VISIBLE);
        qp.release();
        focus();
    }

    boolean isHeld() {
        return held;
    }

    void focus() {
        if (!playing && grid != null) grid.requestFocus();
    }

    // ---------- الريموت ----------

    void back() {
        if (playing) {
            goHome();
        } else {
            close();
        }
    }

    /** أثناء التشغيل: موافق = تشغيل/إيقاف، ◄► = تقديم وتأخير، ▲ أو القائمة = الحلقات، ▼ = التالية. */
    boolean handleKey(KeyEvent e) {
        int k = e.getKeyCode();
        if (!playing) return moveInRow(e, k);
        if (k == KeyEvent.KEYCODE_DPAD_UP || k == KeyEvent.KEYCODE_MENU) {
            // عند رفع الزر، كي لا يصل الحدث إلى النافذة المنبثقة
            if (e.getAction() == KeyEvent.ACTION_UP) showEpisodes();
            return true;
        }
        boolean down = e.getAction() == KeyEvent.ACTION_DOWN && e.getRepeatCount() == 0;
        switch (k) {
            case KeyEvent.KEYCODE_DPAD_CENTER:
            case KeyEvent.KEYCODE_ENTER:
            case KeyEvent.KEYCODE_NUMPAD_ENTER:
            case KeyEvent.KEYCODE_SPACE:
            case KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE:
                if (down) qp.togglePlay();
                return true;
            case KeyEvent.KEYCODE_MEDIA_PLAY:
                if (down) qp.play();
                return true;
            case KeyEvent.KEYCODE_MEDIA_PAUSE:
                if (down) qp.pause();
                return true;
            case KeyEvent.KEYCODE_DPAD_LEFT:
            case KeyEvent.KEYCODE_MEDIA_REWIND:
                if (e.getAction() == KeyEvent.ACTION_DOWN) qp.seekBy(-1);
                return true;
            case KeyEvent.KEYCODE_DPAD_RIGHT:
            case KeyEvent.KEYCODE_MEDIA_FAST_FORWARD:
                if (e.getAction() == KeyEvent.ACTION_DOWN) qp.seekBy(1);
                return true;
            case KeyEvent.KEYCODE_MEDIA_PREVIOUS:
                if (down) qp.previous();
                return true;
            case KeyEvent.KEYCODE_DPAD_DOWN:
            case KeyEvent.KEYCODE_MEDIA_NEXT:
                if (down) qp.next();
                return true;
            default:
                return false;
        }
    }

    /** ◄► في شبكة البلاطات. الشبكة من اليمين إلى اليسار (وبعض إصدارات أندرويد القديمة تعكس الأسهم). */
    private boolean moveInRow(KeyEvent e, int k) {
        if (k != KeyEvent.KEYCODE_DPAD_LEFT && k != KeyEvent.KEYCODE_DPAD_RIGHT) return false;
        if (grid == null || !grid.isFocused()) return false;
        if (e.getAction() == KeyEvent.ACTION_DOWN && !lists.isEmpty()) {
            int pos = grid.getSelectedItemPosition() + (k == KeyEvent.KEYCODE_DPAD_LEFT ? 1 : -1);
            grid.setSelection(Math.max(0, Math.min(lists.size() - 1, pos)));
        }
        return true;
    }

    // ---------- دورة الحياة ----------

    void onPause() {
        if (!destroyed) qp.onPause();
    }

    void onResume() {
        if (destroyed) return;
        qp.onResume();
        if (System.currentTimeMillis() - lastFetch > REFRESH_INTERVAL_MS) fetchRemote();
    }

    void close() {
        if (destroyed) return;
        destroy();
        onClose.run();
    }

    void destroy() {
        if (destroyed) return;
        destroyed = true;
        rootFrame.removeCallbacks(hideControls);
        if (dialog != null) dialog.dismiss();
        if (qp.view().getParent() != null) ((ViewGroup) qp.view().getParent()).removeView(qp.view());
        qp.destroy();
    }
}
