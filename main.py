#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
课代表收作业语音播报器 (Homework Voice Announcer)

Windows 小工具:到点全屏闪红提示 + Windows 原生中文语音(SAPI5/pyttsx3)播报。
时间表与文案在界面里增删改,存本地 JSON,重启不丢。
支持立即试听、最小化到托盘、可选开机自启。

打包:PyInstaller --onefile --windowed(见 .github/workflows/build-windows.yml)
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import queue
import re
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

APP_NAME = "课代表收作业语音播报器"
APP_ID = "HomeworkVoiceAnnouncer"
VERSION = "1.0.0"
CONFIG_FILENAME = "config.json"
AUTOSTART_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

# 高对比配色:深红底 + 亮黄字
COLOR_BG = "#6E0000"
COLOR_PANEL = "#8B0000"
COLOR_DARK = "#2B0000"
COLOR_YELLOW = "#FFE600"
COLOR_WHITE = "#FFFDE7"
COLOR_FLASH_ON = "#FF0000"
COLOR_FLASH_OFF = "#7F0000"

DEFAULT_CONFIG = {
    "schedules": [
        {"time": "07:55", "text": "请各组组长收齐语文作业，交到讲台", "enabled": True},
        {"time": "13:45", "text": "请各组组长收齐数学作业，交到讲台", "enabled": True},
    ],
    "settings": {
        "rate": 175,               # 语速(字/分钟量级,pyttsx3 rate)
        "volume": 100,             # 音量 0-100
        "repeat": 2,               # 到点播报次数
        "flash_enabled": True,     # 全屏闪红
        "flash_seconds": 60,       # 全屏提示自动关闭秒数
        "topmost": True,           # 窗口置顶
        "minimize_to_tray": True,  # 关闭时最小化到托盘
        "autostart": False,        # 开机自启
    },
}

_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


# --------------------------------------------------------------------------
# 纯逻辑(可单元测试,不依赖 GUI / Windows)
# --------------------------------------------------------------------------

def parse_time_str(value):
    """把 'H:MM' / 'HH:MM' 解析为 (hour, minute),非法返回 None。"""
    if not isinstance(value, str):
        return None
    m = _TIME_RE.match(value.strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def normalize_time_str(value):
    """规范化为 HH:MM,非法返回 None。"""
    parsed = parse_time_str(value)
    if parsed is None:
        return None
    return "%02d:%02d" % parsed


def validate_entry(time_str, text):
    """校验一条时间表,返回 (规范化时间, 文案) 或抛出 ValueError。"""
    normalized = normalize_time_str(time_str)
    if normalized is None:
        raise ValueError("时间格式不对,请用 HH:MM,例如 07:55")
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError("播报文案不能为空")
    if len(cleaned) > 200:
        raise ValueError("播报文案太长了(最多 200 字)")
    return normalized, cleaned


def next_occurrence(schedules, now=None):
    """返回下一次播报 (datetime, entry);没有启用的条目返回 None。"""
    now = now or datetime.now()
    best = None
    for entry in schedules or []:
        if not entry.get("enabled", True):
            continue
        parsed = parse_time_str(entry.get("time", ""))
        if parsed is None:
            continue
        candidate = now.replace(hour=parsed[0], minute=parsed[1], second=0, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        if best is None or candidate < best[0]:
            best = (candidate, entry)
    return best


def due_entries(schedules, now, fired_keys):
    """返回此刻到期且本分钟还没播过的条目列表。"""
    due = []
    hhmm = now.strftime("%H:%M")
    for entry in schedules or []:
        if not entry.get("enabled", True):
            continue
        if normalize_time_str(entry.get("time", "")) != hhmm:
            continue
        key = "%s %s %s" % (now.strftime("%Y-%m-%d"), hhmm, entry.get("text", ""))
        if key in fired_keys:
            continue
        due.append((key, entry))
    return due


def merge_config(raw):
    """把磁盘上的配置与默认值合并,容忍缺字段/坏数据。"""
    config = copy.deepcopy(DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        return config
    schedules = raw.get("schedules")
    if isinstance(schedules, list):
        cleaned = []
        for item in schedules:
            if not isinstance(item, dict):
                continue
            try:
                t, text = validate_entry(item.get("time", ""), item.get("text", ""))
            except ValueError:
                continue
            cleaned.append({"time": t, "text": text, "enabled": bool(item.get("enabled", True))})
        config["schedules"] = cleaned
    settings = raw.get("settings")
    if isinstance(settings, dict):
        for key in config["settings"]:
            if key in settings:
                config["settings"][key] = settings[key]
    # 数值钳制
    s = config["settings"]

    def clamp(key, default, lo, hi):
        try:
            value = int(s.get(key, default))
        except (TypeError, ValueError):
            value = default
        return max(lo, min(hi, value))

    s["rate"] = clamp("rate", 175, 80, 320)
    s["volume"] = clamp("volume", 100, 0, 100)
    s["repeat"] = clamp("repeat", 2, 1, 5)
    s["flash_seconds"] = clamp("flash_seconds", 60, 5, 600)
    for key in ("flash_enabled", "topmost", "minimize_to_tray", "autostart"):
        s[key] = bool(s.get(key))
    config["schedules"].sort(key=lambda e: e["time"])
    return config


def app_base_dir():
    """exe 所在目录(打包后)或脚本目录;不可写时退回 %APPDATA%。"""
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parent
    try:
        probe = base / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return base
    except OSError:
        appdata = os.environ.get("APPDATA") or str(Path.home())
        fallback = Path(appdata) / APP_ID
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def config_path():
    return app_base_dir() / CONFIG_FILENAME


def load_config(path=None):
    path = Path(path) if path else config_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return copy.deepcopy(DEFAULT_CONFIG)
    return merge_config(raw)


def save_config(config, path=None):
    path = Path(path) if path else config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


# --------------------------------------------------------------------------
# 语音播报(pyttsx3 / Windows SAPI5)
# --------------------------------------------------------------------------

_CHINESE_VOICE_HINTS = ("zh", "chinese", "huihui", "yaoyao", "kangkang", "中文", "普通话")


def pick_chinese_voice(engine):
    """在 SAPI5 语音列表里挑中文语音,返回 voice id 或 None。"""
    try:
        voices = engine.getProperty("voices") or []
    except Exception:
        return None
    for voice in voices:
        haystack = " ".join(
            str(getattr(voice, attr, "") or "") for attr in ("id", "name")
        ).lower()
        languages = getattr(voice, "languages", None) or []
        haystack += " " + " ".join(str(x).lower() for x in languages)
        if any(hint in haystack for hint in _CHINESE_VOICE_HINTS):
            return voice.id
    return None


class Speaker:
    """单线程语音队列,避免多条播报重叠;每次播报新建引擎,避开 COM 线程坑。"""

    def __init__(self, status_callback=None):
        self._queue = queue.Queue()
        self._status = status_callback or (lambda msg: None)
        self._thread = threading.Thread(target=self._worker, name="speaker", daemon=True)
        self._thread.start()

    def say(self, text, rate=175, volume=100, repeat=1):
        self._queue.put((text, int(rate), int(volume), max(1, int(repeat))))

    def _worker(self):
        while True:
            text, rate, volume, repeat = self._queue.get()
            try:
                self._speak_once(text, rate, volume, repeat)
            except Exception as exc:  # 播报失败不能拖垮主程序
                self._status("播报失败:%s(请检查中文语音包是否已安装)" % exc)
            finally:
                self._queue.task_done()

    def _speak_once(self, text, rate, volume, repeat):
        try:
            import pythoncom  # pywin32,pyttsx3 在 Windows 上的依赖
            pythoncom.CoInitialize()
        except Exception:
            pythoncom = None
        try:
            import pyttsx3
            engine = pyttsx3.init("sapi5") if sys.platform == "win32" else pyttsx3.init()
            voice_id = pick_chinese_voice(engine)
            if voice_id:
                engine.setProperty("voice", voice_id)
            else:
                self._status("没找到中文语音,可能读不准:请按 README 装中文语音包")
            engine.setProperty("rate", rate)
            engine.setProperty("volume", max(0.0, min(1.0, volume / 100.0)))
            for _ in range(repeat):
                engine.say(text)
            engine.runAndWait()
            engine.stop()
        finally:
            if pythoncom is not None:
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass


# --------------------------------------------------------------------------
# 开机自启(Windows 注册表 HKCU Run)
# --------------------------------------------------------------------------

def _autostart_command():
    if getattr(sys, "frozen", False):
        return '"%s"' % sys.executable
    return '"%s" "%s"' % (sys.executable, Path(__file__).resolve())


def get_autostart():
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY) as key:
            winreg.QueryValueEx(key, APP_ID)
            return True
    except OSError:
        return False


def set_autostart(enabled):
    if sys.platform != "win32":
        raise RuntimeError("开机自启仅支持 Windows")
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY) as key:
        if enabled:
            winreg.SetValueEx(key, APP_ID, 0, winreg.REG_SZ, _autostart_command())
        else:
            try:
                winreg.DeleteValue(key, APP_ID)
            except OSError:
                pass


def acquire_single_instance():
    """Windows 命名互斥体防重复打开;非 Windows 直接放行。"""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, "Global\\" + APP_ID)
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            return False
        # 句柄不关闭,进程存活期间一直占用
        acquire_single_instance._handle = handle
        return True
    except Exception:
        return True


# --------------------------------------------------------------------------
# GUI(tkinter)
# --------------------------------------------------------------------------

def run_gui():
    import tkinter as tk
    from tkinter import messagebox

    config = load_config()
    settings = config["settings"]
    ui_queue = queue.Queue()

    root = tk.Tk()
    root.title("%s v%s" % (APP_NAME, VERSION))
    root.geometry("1020x720")
    root.minsize(900, 640)
    root.configure(bg=COLOR_BG)
    root.attributes("-topmost", bool(settings["topmost"]))

    font_title = ("Microsoft YaHei UI", 30, "bold")
    font_big = ("Microsoft YaHei UI", 17, "bold")
    font_mid = ("Microsoft YaHei UI", 14)
    font_mid_bold = ("Microsoft YaHei UI", 14, "bold")
    font_small = ("Microsoft YaHei UI", 12)

    def label(parent, text, font=font_mid, fg=COLOR_YELLOW, bg=COLOR_BG, **kw):
        return tk.Label(parent, text=text, font=font, fg=fg, bg=bg, **kw)

    def button(parent, text, command, font=font_mid_bold):
        return tk.Button(
            parent, text=text, command=command, font=font,
            bg=COLOR_YELLOW, fg="#5E0000", activebackground=COLOR_WHITE,
            activeforeground="#5E0000", relief="flat", padx=14, pady=7,
            cursor="hand2",
        )

    def entry(parent, font=font_big, width=10):
        return tk.Entry(
            parent, font=font, width=width, bg=COLOR_DARK, fg=COLOR_YELLOW,
            insertbackground=COLOR_YELLOW, relief="flat",
            highlightthickness=2, highlightbackground=COLOR_YELLOW,
            highlightcolor=COLOR_WHITE,
        )

    def check(parent, text, var, command=None):
        return tk.Checkbutton(
            parent, text=text, variable=var, command=command, font=font_mid,
            fg=COLOR_YELLOW, bg=COLOR_BG, selectcolor=COLOR_DARK,
            activebackground=COLOR_BG, activeforeground=COLOR_WHITE,
            cursor="hand2",
        )

    # ---- 顶部:标题 + 时钟 + 下一次 ----
    label(root, APP_NAME, font=font_title).pack(pady=(16, 2))
    clock_var = tk.StringVar(value="--:--:--")
    label(root, "", font=("Microsoft YaHei UI", 22, "bold"), fg=COLOR_WHITE).pack()
    clock_label = root.winfo_children()[-1]
    clock_label.configure(textvariable=clock_var)
    next_var = tk.StringVar(value="")
    next_label = label(root, "", font=font_big, fg=COLOR_WHITE)
    next_label.configure(textvariable=next_var)
    next_label.pack(pady=(0, 10))

    # ---- 中部:左列表 右编辑 ----
    middle = tk.Frame(root, bg=COLOR_BG)
    middle.pack(fill="both", expand=True, padx=18)

    left = tk.Frame(middle, bg=COLOR_BG)
    left.pack(side="left", fill="both", expand=True)
    label(left, "播报时间表(点一条可编辑)", font=font_big).pack(anchor="w")
    listbox = tk.Listbox(
        left, font=("Microsoft YaHei UI", 16), bg=COLOR_DARK, fg=COLOR_YELLOW,
        selectbackground=COLOR_YELLOW, selectforeground="#5E0000",
        relief="flat", highlightthickness=2, highlightbackground=COLOR_YELLOW,
        activestyle="none", height=9,
    )
    listbox.pack(fill="both", expand=True, pady=6)

    right = tk.Frame(middle, bg=COLOR_BG)
    right.pack(side="left", fill="y", padx=(18, 0))
    label(right, "时间 HH:MM", font=font_big).pack(anchor="w")
    time_entry = entry(right, width=10)
    time_entry.pack(anchor="w", pady=(2, 10))
    label(right, "播报文案", font=font_big).pack(anchor="w")
    text_entry = entry(right, font=font_mid, width=34)
    text_entry.pack(anchor="w", pady=(2, 6))
    enabled_var = tk.BooleanVar(value=True)
    check(right, "启用这一条", enabled_var).pack(anchor="w", pady=(0, 10))

    btn_row1 = tk.Frame(right, bg=COLOR_BG)
    btn_row1.pack(anchor="w", pady=3)
    btn_row2 = tk.Frame(right, bg=COLOR_BG)
    btn_row2.pack(anchor="w", pady=3)

    # ---- 底部:设置 ----
    settings_frame = tk.Frame(root, bg=COLOR_PANEL)
    settings_frame.pack(fill="x", padx=18, pady=(10, 6))
    inner = tk.Frame(settings_frame, bg=COLOR_PANEL)
    inner.pack(padx=12, pady=10, anchor="w")

    rate_var = tk.IntVar(value=settings["rate"])
    volume_var = tk.IntVar(value=settings["volume"])
    repeat_var = tk.IntVar(value=settings["repeat"])
    flash_seconds_var = tk.IntVar(value=settings["flash_seconds"])
    flash_var = tk.BooleanVar(value=settings["flash_enabled"])
    tray_var = tk.BooleanVar(value=settings["minimize_to_tray"])
    topmost_var = tk.BooleanVar(value=settings["topmost"])
    autostart_var = tk.BooleanVar(value=get_autostart() if sys.platform == "win32" else settings["autostart"])

    def scale(parent, text, var, lo, hi, col):
        label(parent, text, font=font_mid, bg=COLOR_PANEL).grid(row=0, column=col, sticky="w", padx=(0, 6))
        tk.Scale(
            parent, variable=var, from_=lo, to=hi, orient="horizontal", length=150,
            font=font_small, fg=COLOR_YELLOW, bg=COLOR_PANEL, troughcolor=COLOR_DARK,
            highlightthickness=0, command=lambda _v: persist_settings(),
        ).grid(row=0, column=col + 1, sticky="w", padx=(0, 16))

    scale(inner, "语速", rate_var, 100, 280, 0)
    scale(inner, "音量", volume_var, 0, 100, 2)
    label(inner, "播报次数", font=font_mid, bg=COLOR_PANEL).grid(row=0, column=4, sticky="w", padx=(0, 6))
    tk.Spinbox(
        inner, textvariable=repeat_var, from_=1, to=5, width=4, font=font_mid,
        bg=COLOR_DARK, fg=COLOR_YELLOW, buttonbackground=COLOR_YELLOW,
        command=lambda: persist_settings(),
    ).grid(row=0, column=5, sticky="w", padx=(0, 16))
    label(inner, "全屏秒数", font=font_mid, bg=COLOR_PANEL).grid(row=0, column=6, sticky="w", padx=(0, 6))
    tk.Spinbox(
        inner, textvariable=flash_seconds_var, from_=5, to=600, increment=5, width=5,
        font=font_mid, bg=COLOR_DARK, fg=COLOR_YELLOW, buttonbackground=COLOR_YELLOW,
        command=lambda: persist_settings(),
    ).grid(row=0, column=7, sticky="w")

    checks_row = tk.Frame(root, bg=COLOR_BG)
    checks_row.pack(anchor="w", padx=18)
    check(checks_row, "到点全屏闪红", flash_var, lambda: persist_settings()).pack(side="left", padx=(0, 18))
    check(checks_row, "关闭时最小化到托盘", tray_var, lambda: persist_settings()).pack(side="left", padx=(0, 18))
    check(checks_row, "窗口置顶", topmost_var, lambda: on_topmost()).pack(side="left", padx=(0, 18))
    check(checks_row, "开机自启", autostart_var, lambda: on_autostart()).pack(side="left")

    status_var = tk.StringVar(value="就绪。配置保存在:%s" % config_path())
    status_label = label(root, "", font=font_small, fg=COLOR_WHITE)
    status_label.configure(textvariable=status_var)
    status_label.pack(anchor="w", padx=18, pady=(8, 4))

    bottom_row = tk.Frame(root, bg=COLOR_BG)
    bottom_row.pack(anchor="e", padx=18, pady=(0, 14))
    button(bottom_row, "最小化到托盘", lambda: minimize_to_tray()).pack(side="left", padx=6)
    button(bottom_row, "退出", lambda: quit_app()).pack(side="left", padx=6)

    speaker = Speaker(status_callback=lambda msg: ui_queue.put(("status", msg)))
    fired_keys = set()
    alert_state = {"window": None, "after_id": None, "close_id": None}

    # ---- 数据操作 ----
    def refresh_list(select_index=None):
        listbox.delete(0, "end")
        for item in config["schedules"]:
            mark = "●" if item["enabled"] else "○"
            listbox.insert("end", "%s %s  %s" % (mark, item["time"], item["text"]))
        if select_index is not None and 0 <= select_index < listbox.size():
            listbox.selection_set(select_index)
            listbox.see(select_index)
        update_next_label()

    def update_next_label():
        nxt = next_occurrence(config["schedules"])
        if nxt is None:
            next_var.set("下一次播报:无(时间表为空或全部停用)")
        else:
            when, item = nxt
            day = "今天" if when.date() == datetime.now().date() else "明天"
            next_var.set("下一次播报:%s %s「%s」" % (day, when.strftime("%H:%M"), item["text"]))

    def persist():
        config["schedules"].sort(key=lambda e: e["time"])
        try:
            save_config(config)
        except OSError as exc:
            messagebox.showerror(APP_NAME, "保存配置失败:%s" % exc)

    def persist_settings():
        s = config["settings"]
        s["rate"] = int(rate_var.get())
        s["volume"] = int(volume_var.get())
        s["repeat"] = int(repeat_var.get())
        s["flash_seconds"] = int(flash_seconds_var.get())
        s["flash_enabled"] = bool(flash_var.get())
        s["minimize_to_tray"] = bool(tray_var.get())
        s["topmost"] = bool(topmost_var.get())
        s["autostart"] = bool(autostart_var.get())
        persist()

    def selected_index():
        sel = listbox.curselection()
        return sel[0] if sel else None

    def on_select(_event=None):
        idx = selected_index()
        if idx is None:
            return
        item = config["schedules"][idx]
        time_entry.delete(0, "end")
        time_entry.insert(0, item["time"])
        text_entry.delete(0, "end")
        text_entry.insert(0, item["text"])
        enabled_var.set(item["enabled"])

    def read_form():
        return validate_entry(time_entry.get(), text_entry.get())

    def add_entry():
        try:
            t, text = read_form()
        except ValueError as exc:
            messagebox.showwarning(APP_NAME, str(exc))
            return
        config["schedules"].append({"time": t, "text": text, "enabled": bool(enabled_var.get())})
        persist()
        idx = next(i for i, e in enumerate(config["schedules"]) if e["time"] == t and e["text"] == text)
        refresh_list(idx)
        status_var.set("已新增 %s「%s」" % (t, text))

    def update_entry():
        idx = selected_index()
        if idx is None:
            messagebox.showwarning(APP_NAME, "先在左边点选一条再保存修改")
            return
        try:
            t, text = read_form()
        except ValueError as exc:
            messagebox.showwarning(APP_NAME, str(exc))
            return
        config["schedules"][idx] = {"time": t, "text": text, "enabled": bool(enabled_var.get())}
        persist()
        new_idx = next(i for i, e in enumerate(config["schedules"]) if e["time"] == t and e["text"] == text)
        refresh_list(new_idx)
        status_var.set("已修改为 %s「%s」" % (t, text))

    def delete_entry():
        idx = selected_index()
        if idx is None:
            messagebox.showwarning(APP_NAME, "先在左边点选一条再删除")
            return
        removed = config["schedules"].pop(idx)
        persist()
        refresh_list(min(idx, len(config["schedules"]) - 1) if config["schedules"] else None)
        status_var.set("已删除 %s「%s」" % (removed["time"], removed["text"]))

    def current_text_or_selected():
        text = text_entry.get().strip()
        if text:
            return text
        idx = selected_index()
        if idx is not None:
            return config["schedules"][idx]["text"]
        return "请各组组长收齐作业，交到讲台"

    def try_listen():
        text = current_text_or_selected()
        status_var.set("试听中:「%s」" % text)
        speaker.say(text, rate_var.get(), volume_var.get(), repeat=1)

    def announce(text, when_label):
        """到点动作:全屏闪红 + 语音播报。"""
        show_alert(text, when_label)
        speaker.say(text, rate_var.get(), volume_var.get(), repeat=int(repeat_var.get()))
        status_var.set("%s 已播报:「%s」" % (when_label, text))

    def test_alert():
        announce(current_text_or_selected(), datetime.now().strftime("%H:%M"))

    # ---- 全屏闪红 ----
    def close_alert():
        win = alert_state["window"]
        if win is not None:
            for key in ("after_id", "close_id"):
                if alert_state[key]:
                    try:
                        root.after_cancel(alert_state[key])
                    except Exception:
                        pass
                    alert_state[key] = None
            try:
                win.destroy()
            except Exception:
                pass
            alert_state["window"] = None

    def show_alert(text, when_label):
        close_alert()
        win = tk.Toplevel(root)
        alert_state["window"] = win
        win.configure(bg=COLOR_FLASH_ON)
        win.attributes("-fullscreen", True)
        win.attributes("-topmost", True)
        win.focus_force()

        big = tk.Label(
            win, text=text, font=("Microsoft YaHei UI", 54, "bold"),
            fg=COLOR_YELLOW, bg=COLOR_FLASH_ON, wraplength=win.winfo_screenwidth() - 160,
            justify="center",
        )
        big.pack(expand=True)
        sub = tk.Label(
            win, text="%s · 收作业啦!点任意处或按 Esc 关闭" % when_label,
            font=("Microsoft YaHei UI", 24, "bold"), fg=COLOR_WHITE, bg=COLOR_FLASH_ON,
        )
        sub.pack(pady=(0, 60))

        def set_bg(color):
            win.configure(bg=color)
            big.configure(bg=color)
            sub.configure(bg=color)

        state = {"on": True}

        def flash():
            if alert_state["window"] is not win:
                return
            state["on"] = not state["on"]
            set_bg(COLOR_FLASH_ON if state["on"] else COLOR_FLASH_OFF)
            alert_state["after_id"] = root.after(350, flash)  # 约 1.4Hz,醒目不刺眼

        if flash_var.get():
            alert_state["after_id"] = root.after(350, flash)
        else:
            set_bg("#B00000")

        win.bind("<Escape>", lambda _e: close_alert())
        win.bind("<Button-1>", lambda _e: close_alert())
        alert_state["close_id"] = root.after(int(flash_seconds_var.get()) * 1000, close_alert)

    # ---- 托盘 ----
    tray = {"icon": None}

    def make_tray_image():
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (64, 64), (160, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse((6, 6, 58, 58), fill=(255, 230, 0))
        draw.rectangle((29, 16, 35, 40), fill=(160, 0, 0))
        draw.ellipse((29, 44, 35, 50), fill=(160, 0, 0))
        return img

    def start_tray():
        if tray["icon"] is not None:
            return True
        try:
            import pystray
        except Exception:
            return False
        menu = pystray.Menu(
            pystray.MenuItem("显示窗口", lambda *_: ui_queue.put(("show", None)), default=True),
            pystray.MenuItem("立即试听", lambda *_: ui_queue.put(("listen", None))),
            pystray.MenuItem("退出", lambda *_: ui_queue.put(("quit", None))),
        )
        icon = pystray.Icon(APP_ID, make_tray_image(), APP_NAME, menu)
        tray["icon"] = icon
        threading.Thread(target=icon.run, name="tray", daemon=True).start()
        return True

    def show_window():
        root.deiconify()
        root.lift()
        root.focus_force()

    def minimize_to_tray():
        if start_tray():
            root.withdraw()
            status_var.set("已最小化到托盘,到点照样播报")
        else:
            root.iconify()
            status_var.set("托盘不可用,已最小化到任务栏")

    def quit_app():
        close_alert()
        if tray["icon"] is not None:
            try:
                tray["icon"].stop()
            except Exception:
                pass
        root.destroy()

    def on_close():
        persist_settings()
        if tray_var.get():
            minimize_to_tray()
        else:
            quit_app()

    def on_topmost():
        root.attributes("-topmost", bool(topmost_var.get()))
        persist_settings()

    def on_autostart():
        want = bool(autostart_var.get())
        try:
            set_autostart(want)
            status_var.set("开机自启已%s" % ("开启" if want else "关闭"))
        except Exception as exc:
            autostart_var.set(not want)
            messagebox.showwarning(APP_NAME, "设置开机自启失败:%s" % exc)
        persist_settings()

    button(btn_row1, "新增", add_entry).pack(side="left", padx=(0, 8))
    button(btn_row1, "保存修改", update_entry).pack(side="left", padx=(0, 8))
    button(btn_row1, "删除", delete_entry).pack(side="left")
    button(btn_row2, "立即试听", try_listen, font=font_big).pack(side="left", padx=(0, 8))
    button(btn_row2, "全屏提示测试", test_alert, font=font_big).pack(side="left")

    listbox.bind("<<ListboxSelect>>", on_select)
    root.protocol("WM_DELETE_WINDOW", on_close)

    # 预填第一条,方便直接试听
    refresh_list(0 if config["schedules"] else None)
    if config["schedules"]:
        on_select()

    # ---- 主循环节拍:时钟、到点检查、托盘/语音消息 ----
    def tick():
        now = datetime.now()
        clock_var.set(now.strftime("%Y-%m-%d  %H:%M:%S"))
        for key, item in due_entries(config["schedules"], now, fired_keys):
            fired_keys.add(key)
            announce(item["text"], item["time"])
            update_next_label()
        # 清掉昨天的已播标记,防无限增长
        today = now.strftime("%Y-%m-%d")
        for key in [k for k in fired_keys if not k.startswith(today)]:
            fired_keys.discard(key)
        while True:
            try:
                action, payload = ui_queue.get_nowait()
            except queue.Empty:
                break
            if action == "status":
                status_var.set(payload)
            elif action == "show":
                show_window()
            elif action == "listen":
                try_listen()
            elif action == "quit":
                quit_app()
                return
        root.after(500, tick)

    root.after(200, tick)
    root.mainloop()
    return 0


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------

def self_test():
    """无 GUI 自检(CI 在 Windows 上跑 exe --self-test 验证打包可用)。"""
    import tempfile
    assert normalize_time_str("7:55") == "07:55"
    assert normalize_time_str("24:00") is None
    assert validate_entry("13:45", " 收作业 ") == ("13:45", "收作业")
    now = datetime(2026, 12, 29, 7, 50)
    nxt = next_occurrence(DEFAULT_CONFIG["schedules"], now)
    assert nxt[0] == datetime(2026, 12, 29, 7, 55), nxt
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "config.json"
        save_config(merge_config({"schedules": [{"time": "8:00", "text": "交作业"}]}), path)
        loaded = load_config(path)
        assert loaded["schedules"][0]["time"] == "08:00"
    print("SELF-TEST OK %s %s" % (APP_NAME, VERSION))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--self-test", action="store_true", help="无 GUI 自检后退出")
    parser.add_argument("--version", action="store_true", help="打印版本")
    args = parser.parse_args(argv)
    if args.version:
        print("%s %s" % (APP_NAME, VERSION))
        return 0
    if args.self_test:
        return self_test()
    if not acquire_single_instance():
        try:
            import tkinter as tk
            from tkinter import messagebox
            hidden = tk.Tk()
            hidden.withdraw()
            messagebox.showinfo(APP_NAME, "已经在运行了,请看任务栏右下角托盘图标。")
            hidden.destroy()
        except Exception:
            pass
        return 0
    return run_gui()


if __name__ == "__main__":
    sys.exit(main())
