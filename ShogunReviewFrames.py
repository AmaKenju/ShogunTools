# coding: utf-8
"""ShogunReviewFrames

フレームを登録しておき、ボタン1つでそのフレームへジャンプして
Shogun Live のレビューを再生するツール。

起動:
    python ShogunReviewFrames.py [ホスト名またはIP]
    (省略時は同じフォルダの shogun_settings.csv の1列目、無ければ localhost)

使い方:
    1. 「キャプチャ」「フレーム」「名前（任意）」を入れて 登録
       「現在位置」を押すと、Shogun Live でレビュー中のキャプチャと
       今表示しているフレームが入る
    2. 一覧の ▶ を押すと、そのキャプチャのレビューを開き、
       そのフレームへジャンプして再生する

キーボード（入力欄にカーソルが無いとき）:
    1〜9      一覧の 1〜9 番目へジャンプして再生
    Space     再生 / 一時停止
    Ctrl+Z    削除した項目を元に戻す
    Enter     （入力欄で）登録
    Esc       入力欄からカーソルを外す

一覧の項目を右クリック:
    ここから再生 / ジャンプのみ / 名前を変更 / フレームを変更 / 上へ / 下へ / 削除

登録内容はこのスクリプトと同じフォルダの review_frames.json に保存される。
"""

import csv
import json
import os
import sys
import time

import tkinter as tk
from tkinter import simpledialog, ttk

try:
    from vicon_core_api import Client
    from shogun_live_api import PlaybackServices, ViconTick135MHz
    HAS_SDK = True
except ImportError:  # SDKが無い環境でもUIの確認だけは出来るようにする
    Client = None
    PlaybackServices = None
    ViconTick135MHz = None
    HAS_SDK = False


# --- 設定 -------------------------------------------------------------------
# キャプチャ先頭フレームの番号。Shogun Live の表示と 1 ずれる場合は 1 にする。
FIRST_FRAME = 0
CONNECT_TIMEOUT = 3   # 接続を待つ最大秒数
LOAD_TIMEOUT = 5      # キャプチャを開いてから再生範囲が分かるまで待つ最大秒数

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(HERE, "review_frames.json")
SETTINGS_FILE = os.path.join(HERE, "shogun_settings.csv")

# --- 見た目の設定 (CaptureNameShogunUI.py と同じ Catppuccin Mocha 系) -------
BG = "#1E1E2E"
SURFACE = "#181825"
CARD = "#313244"
BUTTON = "#45475A"
BUTTON_HOVER = "#585B70"
TEXT = "#CDD6F4"
MUTED = "#6C7086"
ACCENT = "#89DCEB"
SUCCESS = "#A6E3A1"
ERROR = "#F38BA8"
INFO = "#89B4FA"
WARNING = "#FAB387"

FONT = "Yu Gothic UI"
MONO = "Consolas"


# =============================================================================
# Shogun Live 操作（UIから切り離した部分）
# =============================================================================
class ShogunError(Exception):
    """利用者に見せるエラー。"""


def _check(ret, what):
    """SDKの戻り値を確認し、失敗なら ShogunError。出力値があれば返す。"""
    if isinstance(ret, tuple):
        result, values = ret[0], ret[1:]
    else:
        result, values = ret, ()
    if not result:
        raise ShogunError(f"{what}に失敗しました（{result}）")
    if not values:
        return None
    return values[0] if len(values) == 1 else values


class ShogunReview:
    def __init__(self, host):
        self.host = host
        self.client = None
        self.playback = None

    # ---------------------------------------------------------------- 接続
    @property
    def connected(self):
        return self.client is not None and self.client.connected

    def connect(self):
        if not HAS_SDK:
            raise ShogunError("Shogun Live の Python SDK が見つかりません")
        self.disconnect()
        client = Client(self.host, connect_timeout_seconds=CONNECT_TIMEOUT,
                        client_failed_callback=None)
        if not client.connected:
            raise ShogunError(f"{self.host} の Shogun Live に接続できません")
        self.client = client
        self.playback = PlaybackServices(client)

    def disconnect(self):
        if self.client is not None:
            try:
                self.client.stop()
            except Exception:
                pass
        self.client = None
        self.playback = None

    def ensure_connected(self):
        if not self.connected:
            self.connect()

    # ---------------------------------------------------------------- 状態
    def state(self):
        return _check(self.playback.state(), "再生状態の取得")

    @staticmethod
    def is_review(state):
        return state.mode in (PlaybackServices.EOutputMode.EReviewPlaying,
                              PlaybackServices.EOutputMode.EReviewPaused)

    @staticmethod
    def frame_count(state):
        period = state.frame_period_in_ticks
        if period <= 0:
            return 0
        return max(0, (state.end_tick.tick - state.start_tick.tick) // period)

    def capture_names(self):
        """レビューフォルダのキャプチャ名（新しい順）。"""
        captures = _check(self.playback.capture_list(), "キャプチャ一覧の取得") or []
        captures = sorted(captures, key=lambda m: m.epoch_time, reverse=True)
        return [m.capture_name for m in captures]

    def current_position(self):
        """レビュー中のキャプチャ名と、今表示しているフレーム番号。"""
        st = self.state()
        if not self.is_review(st) or st.frame_period_in_ticks <= 0:
            raise ShogunError("Shogun Live がレビュー中ではありません")
        tick = _check(self.playback.tick(), "現在位置の取得")
        index = (tick.tick - st.start_tick.tick) // st.frame_period_in_ticks
        return st.capture_name, index + FIRST_FRAME

    # ---------------------------------------------------------------- 操作
    def open_capture(self, capture):
        """capture のレビューを開く（既に開いていれば何もしない）。"""
        st = self.state()
        if self.is_review(st) and st.capture_name == capture and self.frame_count(st) > 0:
            return st

        self.playback.exit_review()  # レビュー中でなければ失敗が返るだけなので無視
        _check(self.playback.enter_capture_review(capture), f"「{capture}」のレビュー開始")

        # 読み込みが終わって再生範囲が分かるまで待つ
        deadline = time.time() + LOAD_TIMEOUT
        while True:
            st = self.state()
            if self.frame_count(st) > 0 or time.time() >= deadline:
                return st
            time.sleep(0.05)

    def jump(self, capture, frame, play=True):
        """capture を開いて frame へ移動し、play なら再生する。

        capture が空なら、レビュー中のキャプチャ（レビュー中でなければ最新）を使う。
        戻り値: (キャプチャ名, 実際に移動したフレーム, 範囲外で丸めたか)
        """
        if capture:
            st = self.open_capture(capture)
        else:
            st = self.state()
            if not self.is_review(st):
                names = self.capture_names()
                if not names:
                    raise ShogunError("レビューできるキャプチャがありません")
                capture = names[0]
                st = self.open_capture(capture)

        total = self.frame_count(st)
        if total <= 0:
            raise ShogunError("再生範囲を取得できませんでした")

        index = frame - FIRST_FRAME
        clamped = min(max(index, 0), total)

        self.playback.pause()  # 再生中でも確実に位置を合わせるため一度止める
        tick = ViconTick135MHz(st.start_tick.tick + clamped * st.frame_period_in_ticks)
        _check(self.playback.set_tick(tick), "フレームの移動")
        if play:
            _check(self.playback.play(), "再生")
        return (st.capture_name or capture), clamped + FIRST_FRAME, clamped != index

    def toggle_play(self):
        """再生中なら一時停止、一時停止中なら再生。再生したら True。"""
        st = self.state()
        if st.mode == PlaybackServices.EOutputMode.EReviewPlaying:
            _check(self.playback.pause(), "一時停止")
            return False
        if st.mode == PlaybackServices.EOutputMode.EReviewPaused:
            _check(self.playback.play(), "再生")
            return True
        raise ShogunError("Shogun Live がレビュー中ではありません")

    def exit_review(self):
        if not self.is_review(self.state()):
            raise ShogunError("Shogun Live がレビュー中ではありません")
        _check(self.playback.exit_review(), "レビュー終了")


# =============================================================================
# 保存
# =============================================================================
def load_entries():
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    raw = data.get("frames", []) if isinstance(data, dict) else []
    entries = []
    for item in raw:
        try:
            entries.append({
                "name": str(item.get("name", "")),
                "frame": int(item["frame"]),
                "capture": str(item.get("capture", "")),
            })
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return entries


def save_entries(entries):
    try:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "frames": entries}, f, ensure_ascii=False, indent=2)
    except OSError as exc:
        print(f"review_frames.json を保存できませんでした: {exc}")


def resolve_host():
    if len(sys.argv) > 1 and sys.argv[1].strip():
        return sys.argv[1].strip()
    try:
        with open(SETTINGS_FILE, newline="") as f:
            row = next(csv.reader(f), None)
        if row and row[0].strip():
            return row[0].strip()
    except OSError:
        pass
    return "localhost"


# =============================================================================
# UI
# =============================================================================
class HoverButton(tk.Button):
    """ホバーで色が変わるボタン。"""

    def __init__(self, master, bg=BUTTON, hover=BUTTON_HOVER, **kwargs):
        kwargs.setdefault("takefocus", 0)
        super().__init__(
            master,
            bg=bg,
            activebackground=hover,
            relief="flat",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            **kwargs
        )
        self._bg = bg
        self._hover = hover
        self.bind("<Enter>", self._on_enter, add="+")
        self.bind("<Leave>", self._on_leave, add="+")

    def _on_enter(self, _event):
        if str(self["state"]) != "disabled":
            self.configure(bg=self._hover)

    def _on_leave(self, _event):
        self.configure(bg=self._bg)


class ReviewFramesApp:
    def __init__(self, root, host):
        self.root = root
        self.shogun = ShogunReview(host)
        self.entries = load_entries()
        self.active_index = None      # 最後にジャンプした項目
        self.last_deleted = None      # (index, entry) 元に戻す用
        self.row_frames = []

        self._build_ui()
        self._rebuild_rows()
        self.root.after(100, self._startup)

    # ------------------------------------------------------------------ UI
    def _setup_ttk(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(
            "Dark.TCombobox", fieldbackground=SURFACE, background=BUTTON,
            foreground=TEXT, arrowcolor=TEXT, bordercolor=BUTTON,
            lightcolor=SURFACE, darkcolor=SURFACE, insertcolor=TEXT, padding=5
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", SURFACE)],
            foreground=[("readonly", TEXT)],
            bordercolor=[("focus", ACCENT)],
            background=[("active", BUTTON_HOVER)],
        )
        style.configure(
            "Dark.Vertical.TScrollbar", background=BUTTON, troughcolor=SURFACE,
            bordercolor=SURFACE, arrowcolor=TEXT, lightcolor=BUTTON, darkcolor=BUTTON
        )
        style.map("Dark.Vertical.TScrollbar", background=[("active", BUTTON_HOVER)])
        self.root.option_add("*TCombobox*Listbox.background", CARD)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", INFO)
        self.root.option_add("*TCombobox*Listbox.selectForeground", SURFACE)
        self.root.option_add("*TCombobox*Listbox.font", (FONT, 11))

    def _entry(self, parent, var, **kwargs):
        e = tk.Entry(
            parent, textvariable=var, font=(FONT, 12), bg=SURFACE, fg=TEXT,
            insertbackground=TEXT, relief="flat", bd=0, highlightthickness=1,
            highlightbackground=BUTTON, highlightcolor=ACCENT, **kwargs
        )
        e.bind("<Return>", self.register)
        e.bind("<Escape>", lambda _e: self.root.focus_set())
        return e

    def _build_ui(self):
        r = self.root
        r.title("Review Frames - Shogun Live")
        r.geometry("600x720")
        r.minsize(520, 560)
        r.configure(bg=BG)
        self._setup_ttk()

        # ヘッダー
        header = tk.Frame(r, bg=SURFACE)
        header.pack(fill="x", side="top")
        tk.Label(
            header, text="Review Frames", font=(FONT, 18, "bold"),
            bg=SURFACE, fg=ACCENT
        ).pack(side="left", padx=20, pady=14)

        self.conn_var = tk.StringVar(value="● 未接続")
        self.conn_label = tk.Label(
            header, textvariable=self.conn_var, font=(FONT, 10, "bold"),
            bg=SURFACE, fg=MUTED, cursor="hand2"
        )
        self.conn_label.pack(side="right", padx=(4, 20))
        self.conn_label.bind("<Button-1>", lambda e: self.reconnect())
        tk.Label(
            header, text=self.shogun.host, font=(FONT, 9), bg=SURFACE, fg=MUTED
        ).pack(side="right")

        # ステータスバー / 再生操作（下から積む）
        self.status_var = tk.StringVar(value="準備中...")
        self.status_label = tk.Label(
            r, textvariable=self.status_var, font=(FONT, 10),
            bg=SURFACE, fg=MUTED, anchor="w"
        )
        self.status_label.pack(fill="x", side="bottom", ipady=7, ipadx=20)

        transport = tk.Frame(r, bg=BG)
        transport.pack(fill="x", side="bottom", padx=20, pady=(0, 12))
        transport.columnconfigure(0, weight=1)
        transport.columnconfigure(1, weight=1)
        HoverButton(
            transport, text="⏯  再生 / 一時停止", font=(FONT, 11, "bold"), fg=TEXT,
            pady=8, command=self.toggle_play
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))
        HoverButton(
            transport, text="⏹  レビュー終了", font=(FONT, 11, "bold"), fg=TEXT,
            pady=8, command=self.exit_review
        ).grid(row=0, column=1, sticky="ew", padx=(6, 0))

        body = tk.Frame(r, bg=BG)
        body.pack(fill="both", expand=True, padx=20, pady=(16, 12))

        # ---- 登録ボックス
        tk.Label(
            body, text="フレームを登録", font=(FONT, 10, "bold"), bg=BG, fg=MUTED
        ).pack(anchor="w")

        card = tk.Frame(body, bg=CARD)
        card.pack(fill="x", pady=(4, 16))
        form = tk.Frame(card, bg=CARD)
        form.pack(fill="x", padx=16, pady=14)
        form.columnconfigure(1, weight=1)

        def label(text, row):
            tk.Label(
                form, text=text, font=(FONT, 10, "bold"), bg=CARD, fg=MUTED,
                anchor="w"
            ).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=4)

        label("キャプチャ", 0)
        self.capture_var = tk.StringVar()
        self.capture_box = ttk.Combobox(
            form, textvariable=self.capture_var, style="Dark.TCombobox",
            font=(FONT, 11), postcommand=self._refresh_capture_values_quiet
        )
        self.capture_box.grid(row=0, column=1, sticky="ew", pady=4)
        self.capture_box.bind("<Return>", self.register)
        self.capture_box.bind("<Escape>", lambda _e: self.root.focus_set())
        HoverButton(
            form, text="↻", font=(FONT, 11, "bold"), fg=TEXT, width=3,
            command=lambda: self.refresh_captures(select_current=True)
        ).grid(row=0, column=2, sticky="nsew", padx=(6, 0), pady=4)

        label("フレーム", 1)
        self.frame_var = tk.StringVar()
        self.frame_entry = self._entry(form, self.frame_var, width=10)
        self.frame_entry.configure(font=(MONO, 13))
        self.frame_entry.grid(row=1, column=1, sticky="ew", pady=4, ipady=5)
        HoverButton(
            form, text="現在位置", font=(FONT, 9, "bold"), fg=TEXT, padx=8,
            command=self.use_current_position
        ).grid(row=1, column=2, sticky="nsew", padx=(6, 0), pady=4)

        label("名前", 2)
        self.name_var = tk.StringVar()
        self.name_entry = self._entry(form, self.name_var)
        self.name_entry.grid(row=2, column=1, sticky="ew", pady=4, ipady=5)
        HoverButton(
            form, text="＋ 登録", font=(FONT, 11, "bold"),
            bg=INFO, hover=ACCENT, fg=SURFACE, padx=10, command=self.register
        ).grid(row=2, column=2, sticky="nsew", padx=(6, 0), pady=4)

        # ---- 一覧
        list_head = tk.Frame(body, bg=BG)
        list_head.pack(fill="x")
        self.count_var = tk.StringVar(value="登録済み")
        tk.Label(
            list_head, textvariable=self.count_var, font=(FONT, 10, "bold"),
            bg=BG, fg=MUTED
        ).pack(side="left")
        tk.Label(
            list_head, text="1〜9キー / Space でも操作できます", font=(FONT, 9),
            bg=BG, fg=MUTED
        ).pack(side="right")

        list_wrap = tk.Frame(body, bg=SURFACE)
        list_wrap.pack(fill="both", expand=True, pady=(4, 0))

        self.canvas = tk.Canvas(list_wrap, bg=SURFACE, highlightthickness=0, bd=0)
        scroll = ttk.Scrollbar(
            list_wrap, orient="vertical", command=self.canvas.yview,
            style="Dark.Vertical.TScrollbar"
        )
        self.canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

        self.rows = tk.Frame(self.canvas, bg=SURFACE)
        self._rows_window = self.canvas.create_window((0, 0), window=self.rows, anchor="nw")
        self.rows.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        )
        self.canvas.bind(
            "<Configure>",
            lambda e: self.canvas.itemconfigure(self._rows_window, width=e.width)
        )
        self.canvas.bind("<Button-1>", lambda e: self.root.focus_set())
        list_wrap.bind("<Enter>", self._bind_wheel)
        list_wrap.bind("<Leave>", self._unbind_wheel)

        # 右クリックメニュー
        self.menu = tk.Menu(
            r, tearoff=0, bg=CARD, fg=TEXT, activebackground=INFO,
            activeforeground=SURFACE, bd=0, font=(FONT, 10)
        )
        self.menu_index = None
        self.menu.add_command(label="▶  ここから再生", command=lambda: self.play_entry(self.menu_index))
        self.menu.add_command(label="⤓  ジャンプのみ（一時停止）",
                              command=lambda: self.play_entry(self.menu_index, play=False))
        self.menu.add_separator()
        self.menu.add_command(label="名前を変更...", command=lambda: self.rename_entry(self.menu_index))
        self.menu.add_command(label="フレームを変更...", command=lambda: self.edit_frame(self.menu_index))
        self.menu.add_command(label="上へ", command=lambda: self.move_entry(self.menu_index, -1))
        self.menu.add_command(label="下へ", command=lambda: self.move_entry(self.menu_index, 1))
        self.menu.add_separator()
        self.menu.add_command(label="削除", command=lambda: self.delete_entry(self.menu_index))

        # キーボード
        r.bind("<Key>", self._on_key)
        r.bind("<Control-z>", lambda e: self.undo_delete())

    def _bind_wheel(self, _event):
        self.canvas.bind_all("<MouseWheel>", self._on_wheel)
        self.canvas.bind_all("<Button-4>", self._on_wheel)
        self.canvas.bind_all("<Button-5>", self._on_wheel)

    def _unbind_wheel(self, _event):
        self.canvas.unbind_all("<MouseWheel>")
        self.canvas.unbind_all("<Button-4>")
        self.canvas.unbind_all("<Button-5>")

    def _on_wheel(self, event):
        if self.rows.winfo_height() <= self.canvas.winfo_height():
            return
        if getattr(event, "num", None) == 4 or event.delta > 0:
            self.canvas.yview_scroll(-1, "units")
        else:
            self.canvas.yview_scroll(1, "units")

    def _typing(self):
        widget = self.root.focus_get()
        return isinstance(widget, (tk.Entry, ttk.Entry))

    def _on_key(self, event):
        if self._typing():
            return None
        if event.char and len(event.char) == 1 and event.char in "123456789":
            index = int(event.char) - 1
            if index < len(self.entries):
                self.play_entry(index)
            return "break"
        if event.keysym == "space":
            self.toggle_play()
            return "break"
        return None

    def set_status(self, message, color=MUTED):
        self.status_var.set(message)
        self.status_label.configure(fg=color)

    def _set_conn(self, ok):
        if not HAS_SDK:
            self.conn_var.set("● SDK なし")
            self.conn_label.configure(fg=ERROR)
        elif ok:
            self.conn_var.set("● 接続済み")
            self.conn_label.configure(fg=SUCCESS)
        else:
            self.conn_var.set("● 未接続（クリックで再接続）")
            self.conn_label.configure(fg=ERROR)

    # ----------------------------------------------------------- 一覧描画
    def _rebuild_rows(self):
        for child in self.rows.winfo_children():
            child.destroy()
        self.row_frames = []
        self.count_var.set(f"登録済み  {len(self.entries)}")

        if not self.entries:
            tk.Label(
                self.rows, text="まだ登録がありません\n上のボックスでフレームを登録してください",
                font=(FONT, 10), bg=SURFACE, fg=MUTED, justify="center"
            ).pack(pady=40)
            return

        for i, entry in enumerate(self.entries):
            row = tk.Frame(
                self.rows, bg=CARD, highlightthickness=2,
                highlightbackground=CARD, highlightcolor=CARD
            )
            row.pack(fill="x", padx=6, pady=(6 if i == 0 else 0, 6))

            num = tk.Label(
                row, text=str(i + 1) if i < 9 else "", font=(MONO, 10),
                bg=CARD, fg=MUTED, width=2
            )
            num.pack(side="left", padx=(8, 0))

            HoverButton(
                row, text="▶", font=(FONT, 13, "bold"), bg=INFO, hover=ACCENT,
                fg=SURFACE, width=3, command=lambda i=i: self.play_entry(i)
            ).pack(side="left", padx=(6, 12), pady=8)

            HoverButton(
                row, text="✕", font=(FONT, 10), bg=CARD, hover=BUTTON, fg=MUTED,
                width=3, command=lambda i=i: self.delete_entry(i)
            ).pack(side="right", padx=(4, 8), pady=8)

            text = tk.Frame(row, bg=CARD)
            text.pack(side="left", fill="x", expand=True)
            name = tk.Label(
                text, text=entry["name"], font=(FONT, 12, "bold"),
                bg=CARD, fg=TEXT, anchor="w"
            )
            name.pack(fill="x")
            capture = entry["capture"] or "レビュー中のキャプチャ"
            sub = tk.Label(
                text, text=f"Frame {entry['frame']}   ·   {capture}",
                font=(FONT, 9), bg=CARD, fg=MUTED, anchor="w"
            )
            sub.pack(fill="x")

            for widget in (row, num, text, name, sub):
                widget.bind("<Button-1>", lambda e: self.root.focus_set(), add="+")
                widget.bind("<Button-3>", lambda e, i=i: self._show_menu(e, i))
                widget.bind("<Double-Button-1>", lambda e, i=i: self.play_entry(i))

            self.row_frames.append(row)

        self._refresh_highlight()

    def _refresh_highlight(self):
        for i, row in enumerate(self.row_frames):
            color = ACCENT if i == self.active_index else CARD
            row.configure(highlightbackground=color, highlightcolor=color)

    def _show_menu(self, event, index):
        self.menu_index = index
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    # ------------------------------------------------------------ Shogun
    def _run(self, action, busy=None):
        """Shogun Live に対する操作を、接続とエラー表示込みで実行する。"""
        if busy:
            self.set_status(busy, INFO)
        self.root.configure(cursor="watch")
        self.root.update_idletasks()
        try:
            self.shogun.ensure_connected()
            return action()
        except ShogunError as exc:
            self.set_status(str(exc), ERROR)
        except Exception as exc:  # 通信が切れた等
            self.shogun.disconnect()
            self.set_status(f"Shogun Live との通信に失敗しました（右上をクリックで再接続）: {exc}", ERROR)
        finally:
            self.root.configure(cursor="")
            self._set_conn(self.shogun.connected)
        return None

    def _startup(self):
        if not HAS_SDK:
            self._set_conn(False)
            self.set_status("SDK が無いため登録の確認のみできます", WARNING)
            return
        self.refresh_captures(select_current=True, busy=f"{self.shogun.host} に接続しています...")

    def reconnect(self):
        self.shogun.disconnect()
        self.refresh_captures(select_current=True, busy=f"{self.shogun.host} に接続しています...")

    def refresh_captures(self, select_current=False, busy=None):
        def action():
            names = self.shogun.capture_names()
            self.capture_box["values"] = names
            if select_current or not self.capture_var.get().strip():
                st = self.shogun.state()
                if self.shogun.is_review(st) and st.capture_name:
                    self.capture_var.set(st.capture_name)
                elif names:
                    self.capture_var.set(names[0])
            self.set_status(f"接続しました（キャプチャ {len(names)} 件）", SUCCESS)
        self._run(action, busy=busy)

    def _refresh_capture_values_quiet(self):
        """ドロップダウンを開いた時に一覧を更新（接続済みの時だけ）。"""
        if not self.shogun.connected:
            return
        try:
            self.capture_box["values"] = self.shogun.capture_names()
        except Exception:
            pass

    def use_current_position(self):
        def action():
            capture, frame = self.shogun.current_position()
            self.capture_var.set(capture)
            self.frame_var.set(str(frame))
            self.name_entry.focus_set()
            self.name_entry.select_range(0, "end")
            shown = capture or "ライブバッファ"
            self.set_status(f"現在位置: {shown}  Frame {frame}（名前を入れて Enter で登録）", INFO)
        self._run(action)

    def play_entry(self, index, play=True):
        if index is None or not (0 <= index < len(self.entries)):
            return
        self.root.focus_set()
        entry = self.entries[index]

        def action():
            capture, frame, clamped = self.shogun.jump(entry["capture"], entry["frame"], play)
            self.active_index = index
            self._refresh_highlight()
            mark = "▶ 再生" if play else "⏸ 移動"
            message = f"{mark}: {entry['name']}（{capture}  Frame {frame}）"
            if clamped:
                self.set_status(message + "  ※範囲外のため端に移動", WARNING)
            else:
                self.set_status(message, SUCCESS)

        self._run(action, busy=f"「{entry['name']}」へ移動しています...")

    def toggle_play(self):
        def action():
            playing = self.shogun.toggle_play()
            self.set_status("▶ 再生" if playing else "⏸ 一時停止", SUCCESS)
        self._run(action)

    def exit_review(self):
        def action():
            self.shogun.exit_review()
            self.active_index = None
            self._refresh_highlight()
            self.set_status("レビューを終了しました", SUCCESS)
        self._run(action)

    # ------------------------------------------------------------- 登録編集
    def _parse_frame(self, text):
        text = text.strip().replace(",", "")
        try:
            return int(text)
        except ValueError:
            return None

    def register(self, _event=None):
        frame = self._parse_frame(self.frame_var.get())
        if frame is None:
            self.set_status("フレームは整数で入力してください", ERROR)
            self.frame_entry.focus_set()
            return "break"
        if frame < FIRST_FRAME:
            self.set_status(f"フレームは {FIRST_FRAME} 以上で入力してください", ERROR)
            self.frame_entry.focus_set()
            return "break"

        capture = self.capture_var.get().strip()
        name = self.name_var.get().strip() or f"Frame {frame}"
        self.entries.append({"name": name, "frame": frame, "capture": capture})
        save_entries(self.entries)
        self._rebuild_rows()
        self.root.after(50, lambda: self.canvas.yview_moveto(1.0))

        self.frame_var.set("")
        self.name_var.set("")
        self.frame_entry.focus_set()
        where = capture or "レビュー中のキャプチャ"
        self.set_status(f"登録しました: {name}（{where}  Frame {frame}）", SUCCESS)
        return "break"

    def rename_entry(self, index):
        if index is None:
            return
        entry = self.entries[index]
        name = simpledialog.askstring(
            "名前を変更", "新しい名前:", initialvalue=entry["name"], parent=self.root
        )
        if name is None or not name.strip():
            return
        entry["name"] = name.strip()
        save_entries(self.entries)
        self._rebuild_rows()

    def edit_frame(self, index):
        if index is None:
            return
        entry = self.entries[index]
        frame = simpledialog.askinteger(
            "フレームを変更", f"「{entry['name']}」のフレーム:",
            initialvalue=entry["frame"], minvalue=FIRST_FRAME, parent=self.root
        )
        if frame is None:
            return
        entry["frame"] = frame
        save_entries(self.entries)
        self._rebuild_rows()

    def move_entry(self, index, delta):
        if index is None:
            return
        target = index + delta
        if not (0 <= target < len(self.entries)):
            return
        self.entries[index], self.entries[target] = self.entries[target], self.entries[index]
        if self.active_index == index:
            self.active_index = target
        elif self.active_index == target:
            self.active_index = index
        save_entries(self.entries)
        self._rebuild_rows()

    def delete_entry(self, index):
        if index is None or not (0 <= index < len(self.entries)):
            return
        entry = self.entries.pop(index)
        self.last_deleted = (index, entry)
        if self.active_index == index:
            self.active_index = None
        elif self.active_index is not None and self.active_index > index:
            self.active_index -= 1
        save_entries(self.entries)
        self._rebuild_rows()
        self.set_status(f"削除しました: {entry['name']}（Ctrl+Z で元に戻す）", WARNING)

    def undo_delete(self):
        if self._typing() or self.last_deleted is None:
            return
        index, entry = self.last_deleted
        self.last_deleted = None
        index = min(index, len(self.entries))
        self.entries.insert(index, entry)
        if self.active_index is not None and self.active_index >= index:
            self.active_index += 1
        save_entries(self.entries)
        self._rebuild_rows()
        self.set_status(f"元に戻しました: {entry['name']}", SUCCESS)


def main():
    root = tk.Tk()
    ReviewFramesApp(root, resolve_host())
    root.mainloop()


if __name__ == "__main__":
    main()
