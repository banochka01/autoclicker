"""iPhone Remote — экран айфона на ПК, управление мышью и клавиатурой, автокликер.

Работает через WebDriverAgent (на айфоне) и go-ios (на ПК), без джейлбрейка.
Запуск: python iphone_remote.py            — сам поднимет туннель и WDA через go-ios
        python iphone_remote.py --no-device — только подключиться к уже работающему WDA на localhost
"""
import io
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

import requests
from PIL import Image, ImageTk

HERE = os.path.dirname(os.path.abspath(__file__))
IOS = os.path.join(HERE, "tools", "ios.exe" if os.name == "nt" else "ios")
CONFIG_PATH = os.path.join(HERE, "config.json")
WDA_PORT = 8100
MJPEG_PORT = 9100
WDA_URL = f"http://127.0.0.1:{WDA_PORT}"
MJPEG_URL = f"http://127.0.0.1:{MJPEG_PORT}"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

DEFAULT_CONFIG = {
    "bundle_id": "",          # пусто = найти автоматически (…WebDriverAgentRunner…xctrunner)
    "fps": 30,
    "quality": 50,            # качество JPEG картинки 1..100
    "scale": 50,              # масштаб картинки с айфона в %, меньше = быстрее
    "interval_ms": 200,
    "points": [],
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def port_open(port):
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


# --------------------------------------------------------------------------- go-ios
class Bridge:
    """Запускает go-ios: туннель (iOS 17+), образ разработчика, WebDriverAgent, проброс портов."""

    def __init__(self, log):
        self.log = log
        self.procs = []

    def run(self, *args, timeout=120):
        try:
            r = subprocess.run([IOS, *args], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout, creationflags=NO_WINDOW)
            return r.returncode, (r.stdout or "") + (r.stderr or "")
        except subprocess.TimeoutExpired:
            return -1, "timeout"

    def spawn(self, name, *args):
        p = subprocess.Popen([IOS, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        self.procs.append(p)

        def pump():
            for line in p.stdout:
                line = line.strip()
                if line:
                    self.log(f"[{name}] {line[:300]}")
            self.log(f"[{name}] завершён (код {p.wait()})")

        threading.Thread(target=pump, daemon=True).start()
        return p

    def stop(self):
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
        self.procs.clear()

    def find_device(self):
        _, out = self.run("list", timeout=20)
        m = re.search(r'"deviceList"\s*:\s*\[\s*"([^"]+)"', out)
        return m.group(1) if m else None

    def ios_major(self):
        _, out = self.run("info", timeout=30)
        m = re.search(r'"ProductVersion"\s*:\s*"(\d+)', out)
        return int(m.group(1)) if m else 0

    def find_wda_bundle(self):
        _, out = self.run("apps", timeout=60)
        ids = set(re.findall(r'"CFBundleIdentifier"\s*:\s*"([^"]+)"', out))
        ids |= set(re.findall(r"[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+", out))
        good = [i for i in ids if "webdriveragent" in i.lower() or i.lower().endswith(".xctrunner")]
        good.sort(key=lambda i: (not i.lower().endswith(".xctrunner"), len(i)))
        return good[0] if good else None

    def tunnel_up(self, udid):
        # go-ios печатает предупреждения с udid, поэтому смотрим только JSON-список туннелей
        _, out = self.run("tunnel", "ls", timeout=10)
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("["):
                try:
                    return any(t.get("udid") == udid for t in json.loads(line))
                except ValueError:
                    pass
        return False


# --------------------------------------------------------------------------- WebDriverAgent
class WDA:
    def __init__(self, cfg):
        self.cfg = cfg
        self.http = requests.Session()
        self.lock = threading.Lock()
        self.sid = None
        self.size = (390, 844)      # размер экрана в точках iOS
        self.tap_mode = 0           # 0: /wda/tap  1: /wda/tap/0  2: W3C actions

    def status(self):
        try:
            return self.http.get(WDA_URL + "/status", timeout=2).ok
        except requests.RequestException:
            return False

    def _raw(self, method, path, body=None, timeout=30):
        r = self.http.request(method, WDA_URL + path, json=body, timeout=timeout)
        try:
            data = r.json()
        except ValueError:
            data = {}
        val = data.get("value") if isinstance(data, dict) else None
        err = isinstance(val, dict) and "error" in val
        return r.ok and not err, data, (val.get("error", "") if err else "")

    def call(self, method, path, body=None, session=True, timeout=30):
        with self.lock:
            if session and not self.sid:
                self._new_session()
            full = f"/session/{self.sid}{path}" if session else path
            ok, data, err = self._raw(method, full, body, timeout)
            if session and not ok and "session" in err:
                self._new_session()
                ok, data, err = self._raw(method, f"/session/{self.sid}{path}", body, timeout)
            return ok, data

    def _new_session(self):
        caps = {"capabilities": {"alwaysMatch": {"shouldWaitForQuiescence": False}, "firstMatch": [{}]}}
        _, data, err = self._raw("POST", "/session", caps, timeout=90)
        sid = data.get("sessionId") or (data.get("value") or {}).get("sessionId")
        if not sid:
            raise RuntimeError(f"WDA не создал сессию: {err or data}")
        self.sid = sid
        self._raw("POST", f"/session/{sid}/appium/settings", {"settings": {
            "mjpegServerFramerate": int(self.cfg["fps"]),
            "mjpegServerScreenshotQuality": int(self.cfg["quality"]),
            "mjpegScalingFactor": int(self.cfg["scale"]),
            "waitForIdleTimeout": 0,
            "animationCoolOffTimeout": 0,
        }})
        ok, data, _ = self._raw("GET", f"/session/{sid}/window/size")
        if ok:
            v = data["value"]
            self.size = (float(v["width"]), float(v["height"]))

    def connect(self):
        with self.lock:
            self._new_session()

    # --- жесты (координаты в точках iOS)
    def _actions(self, steps):
        return self.call("POST", "/actions", {"actions": [{
            "type": "pointer", "id": "finger1",
            "parameters": {"pointerType": "touch"}, "actions": steps}]})[0]

    def tap(self, x, y):
        x, y = round(x, 1), round(y, 1)
        while True:
            if self.tap_mode == 0:
                ok = self.call("POST", "/wda/tap", {"x": x, "y": y})[0]
            elif self.tap_mode == 1:
                ok = self.call("POST", "/wda/tap/0", {"x": x, "y": y})[0]
            else:
                return self._actions([
                    {"type": "pointerMove", "duration": 0, "x": x, "y": y},
                    {"type": "pointerDown", "button": 0},
                    {"type": "pause", "duration": 30},
                    {"type": "pointerUp", "button": 0}])
            if ok:
                return True
            self.tap_mode += 1

    def swipe(self, x1, y1, x2, y2, duration_ms):
        return self._actions([
            {"type": "pointerMove", "duration": 0, "x": round(x1, 1), "y": round(y1, 1)},
            {"type": "pointerDown", "button": 0},
            {"type": "pointerMove", "duration": int(duration_ms), "x": round(x2, 1), "y": round(y2, 1)},
            {"type": "pointerUp", "button": 0}])

    def long_press(self, x, y, ms=800):
        return self._actions([
            {"type": "pointerMove", "duration": 0, "x": round(x, 1), "y": round(y, 1)},
            {"type": "pointerDown", "button": 0},
            {"type": "pause", "duration": ms},
            {"type": "pointerUp", "button": 0}])

    def type_text(self, text):
        return self.call("POST", "/wda/keys", {"value": list(text)})[0]

    def home(self):
        return self.call("POST", "/wda/homescreen", session=False)[0]

    def button(self, name):
        return self.call("POST", "/wda/pressButton", {"name": name})[0]

    def toggle_lock(self):
        ok, data = self.call("GET", "/wda/locked", session=False)
        locked = ok and data.get("value") is True
        return self.call("POST", "/wda/unlock" if locked else "/wda/lock", session=False)[0]


# --------------------------------------------------------------------------- окно
class App:
    def __init__(self, root, use_device=True):
        self.root = root
        self.cfg = load_config()
        self.use_device = use_device
        self.bridge = Bridge(self.log)
        self.wda = WDA(self.cfg)
        self.connected = False
        self.closing = False

        self.frame_jpeg = None
        self.frame_seq = 0
        self.shown_seq = 0
        self.frames_this_sec = 0
        self.fps_shown = 0
        self.photo = None
        self.view = (0, 0, 1, 1)   # x, y, w, h картинки на холсте
        self.frame_px = (0, 0)

        self.points = [tuple(p) for p in self.cfg.get("points", [])]
        self.point_mode = False
        self.auto_on = False
        self.clicks = 0
        self.press = None
        self.text_buf = ""
        self.text_job = None
        self.busy = threading.Semaphore(1)  # не копим очередь жестов колесом мыши

        self._build_ui()
        threading.Thread(target=self._connect_thread, daemon=True).start()
        threading.Thread(target=self._mjpeg_thread, daemon=True).start()
        self.root.after(15, self._render_tick)
        self.root.after(1000, self._stats_tick)

    # ---------- UI
    def _build_ui(self):
        r = self.root
        r.title("iPhone Remote")
        r.configure(bg="#111")
        r.protocol("WM_DELETE_WINDOW", self.on_close)
        sh = r.winfo_screenheight()
        h = int(sh * 0.82)
        r.geometry(f"{int(h * 0.5) + 20}x{h}")
        r.minsize(360, 420)

        bar = ttk.Frame(r, padding=4)
        bar.pack(side=tk.TOP, fill=tk.X)
        ttk.Button(bar, text="⌂ Домой", width=8, command=lambda: self.bg(self.wda.home)).pack(side=tk.LEFT)
        ttk.Button(bar, text="🔒", width=3, command=lambda: self.bg(self.wda.toggle_lock)).pack(side=tk.LEFT)
        ttk.Button(bar, text="🔉", width=3, command=lambda: self.bg(self.wda.button, "volumeDown")).pack(side=tk.LEFT)
        ttk.Button(bar, text="🔊", width=3, command=lambda: self.bg(self.wda.button, "volumeUp")).pack(side=tk.LEFT)
        ttk.Button(bar, text="Лог", width=4, command=self.toggle_log).pack(side=tk.RIGHT)
        self.status_var = tk.StringVar(value="Подключение…")
        ttk.Label(bar, textvariable=self.status_var).pack(side=tk.RIGHT, padx=6)

        ac = ttk.Frame(r, padding=(4, 0, 4, 4))
        ac.pack(side=tk.TOP, fill=tk.X)
        self.pt_btn = ttk.Button(ac, text="Точки (F7)", command=self.toggle_point_mode)
        self.pt_btn.pack(side=tk.LEFT)
        ttk.Button(ac, text="Очистить", command=self.clear_points).pack(side=tk.LEFT, padx=2)
        ttk.Label(ac, text="Интервал, мс").pack(side=tk.LEFT, padx=(8, 2))
        self.interval_var = tk.StringVar(value=str(self.cfg.get("interval_ms", 200)))
        sp = ttk.Spinbox(ac, from_=0, to=60000, increment=50, width=7, textvariable=self.interval_var)
        sp.pack(side=tk.LEFT)
        self.auto_btn = ttk.Button(ac, text="▶ Старт (F6)", command=self.toggle_auto)
        self.auto_btn.pack(side=tk.LEFT, padx=6)
        self.clicks_var = tk.StringVar(value="")
        ttk.Label(ac, textvariable=self.clicks_var).pack(side=tk.LEFT)

        self.log_box = tk.Text(r, height=7, bg="#1b1b1b", fg="#bbb", font=("Consolas", 8), wrap="word")
        self.log_box.pack(side=tk.BOTTOM, fill=tk.X)
        self.log_visible = True

        self.canvas = tk.Canvas(r, bg="#000", highlightthickness=0, cursor="hand2")
        self.canvas.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.img_item = self.canvas.create_image(0, 0, anchor="nw")
        self.hint_item = self.canvas.create_text(10, 10, anchor="nw", fill="#888", font=("Segoe UI", 10),
                                                 text="Подключаю айфон… подробности в логе ниже.")

        c = self.canvas
        c.bind("<Configure>", lambda e: self._redraw_points())
        c.bind("<ButtonPress-1>", self.on_press)
        c.bind("<ButtonRelease-1>", self.on_release)
        c.bind("<ButtonPress-3>", self.on_right)
        c.bind("<MouseWheel>", self.on_wheel)
        c.bind("<Button-4>", lambda e: self.on_wheel(e, 120))
        c.bind("<Button-5>", lambda e: self.on_wheel(e, -120))
        r.bind("<Key>", self.on_key)
        r.bind("<Escape>", lambda e: self.bg(self.wda.home))
        r.bind("<F1>", lambda e: self.bg(self.wda.home))
        r.bind("<F2>", lambda e: self.bg(self.wda.button, "volumeDown"))
        r.bind("<F3>", lambda e: self.bg(self.wda.button, "volumeUp"))
        r.bind("<F4>", lambda e: self.bg(self.wda.toggle_lock))
        r.bind("<F5>", lambda e: threading.Thread(target=self._connect_thread, daemon=True).start())
        r.bind("<F6>", lambda e: self.toggle_auto())
        r.bind("<F7>", lambda e: self.toggle_point_mode())
        r.bind("<Control-v>", self.on_paste)
        r.bind("<Control-V>", self.on_paste)
        self.log("Управление: клик = тап, протянуть = свайп, колесо = прокрутка, ПКМ = долгое нажатие,\n"
                 "  клавиатура = ввод текста, Esc/F1 = Домой, F2/F3 = громкость, F4 = блокировка,\n"
                 "  F5 = переподключить, F6 = автокликер, F7 = режим точек (ПКМ по точке — удалить).")

    def toggle_log(self):
        if self.log_visible:
            self.log_box.pack_forget()
        else:
            self.log_box.pack(side=tk.BOTTOM, fill=tk.X, before=self.canvas)
        self.log_visible = not self.log_visible

    def log(self, msg):
        def put():
            self.log_box.insert(tk.END, msg + "\n")
            if int(self.log_box.index("end-1c").split(".")[0]) > 500:
                self.log_box.delete("1.0", "100.0")
            self.log_box.see(tk.END)
        try:
            self.root.after(0, put)
        except RuntimeError:
            pass

    def set_status(self, text):
        self.root.after(0, self.status_var.set, text)

    def bg(self, fn, *args, drop_if_busy=False):
        """Выполнить запрос к WDA в фоне, не подвешивая окно."""
        if not self.connected:
            return
        if drop_if_busy and not self.busy.acquire(blocking=False):
            return

        def work():
            try:
                fn(*args)
            except Exception as e:  # noqa: BLE001
                self.log(f"Ошибка: {e}")
            finally:
                if drop_if_busy:
                    self.busy.release()

        threading.Thread(target=work, daemon=True).start()

    # ---------- подключение
    def _connect_thread(self):
        self.connected = False
        try:
            if self.use_device:
                self._start_device()
            self.set_status("Жду WebDriverAgent…")
            for _ in range(90):
                if self.wda.status():
                    break
                if self.closing:
                    return
                time.sleep(1)
            else:
                raise RuntimeError("WebDriverAgent не отвечает на :8100. Смотрите лог выше.")
            self.wda.connect()
            self.connected = True
            w, h = self.wda.size
            self.log(f"Готово. Экран {w:g}×{h:g} точек.")
            self.set_status("Подключено")
            self.root.after(0, self.canvas.itemconfigure, self.hint_item, text="")
        except Exception as e:  # noqa: BLE001
            self.log(f"ОШИБКА: {e}")
            self.set_status("Нет связи (F5 — повторить)")

    def _start_device(self):
        b = self.bridge
        if not os.path.exists(IOS):
            raise RuntimeError(f"Нет {IOS}. Запустите setup.ps1.")
        if self.wda.status():
            self.log("WebDriverAgent уже доступен на :8100.")
            return
        b.stop()
        self.set_status("Ищу айфон…")
        udid = b.find_device()
        if not udid:
            raise RuntimeError("Айфон не найден. Подключите кабелем, разблокируйте, нажмите «Доверять». "
                               "На ПК нужен iTunes или «Apple Devices» из Microsoft Store.")
        major = b.ios_major()
        self.log(f"Айфон {udid}, iOS {major or '?'}")
        if major >= 17 and not b.tunnel_up(udid):
            self.set_status("Поднимаю туннель…")
            b.spawn("tunnel", "tunnel", "start", "--userspace")
            for _ in range(40):
                time.sleep(1)
                if b.tunnel_up(udid):
                    break
            else:
                self.log("Туннель не поднялся за 40 с, пробую дальше.")
        self.set_status("Образ разработчика…")
        rc, out = b.run("image", "auto", timeout=600)
        low = out.lower()
        if "error mounting image" in low or "failed to mount" in low:
            self.log(f"[image] {out.strip()[-500:]}")
            if "certificate" in low or "x509" in low:
                raise RuntimeError("Windows не доверяет сертификату Apple (gs.apple.com). "
                                   "Запустите setup.ps1 ещё раз — он добавит Apple Root CA.")
            if "developer mode" in low or "devmode" in low:
                raise RuntimeError("Включите «Режим разработчика»: Настройки → Конфиденциальность и безопасность.")
            raise RuntimeError("Не удалось смонтировать образ разработчика (см. лог). "
                               "Айфон должен быть разблокирован, нужен интернет.")
        self.log("Образ разработчика смонтирован.")
        bundle = self.cfg.get("bundle_id") or b.find_wda_bundle()
        if not bundle:
            raise RuntimeError("WebDriverAgent не установлен на айфоне. Подпишите и установите WebDriverAgent.ipa.")
        self.log(f"WDA: {bundle}")
        self.set_status("Запускаю WebDriverAgent…")
        b.spawn("wda", "runwda", f"--bundleid={bundle}", f"--testrunnerbundleid={bundle}",
                "--xctestconfig=WebDriverAgentRunner.xctest")
        for port in (WDA_PORT, MJPEG_PORT):
            if not port_open(port):
                b.spawn(f"fwd{port}", "forward", str(port), str(port))

    # ---------- видео
    def _mjpeg_thread(self):
        while not self.closing:
            if not self.connected:
                time.sleep(0.5)
                continue
            try:
                with requests.get(MJPEG_URL, stream=True, timeout=(3, 10)) as r:
                    buf = b""
                    for chunk in r.iter_content(65536):
                        if self.closing or not self.connected:
                            break
                        buf += chunk
                        while True:
                            a = buf.find(b"\xff\xd8")
                            if a < 0:
                                buf = buf[-1:]
                                break
                            e = buf.find(b"\xff\xd9", a + 2)
                            if e < 0:
                                buf = buf[a:]
                                break
                            self.frame_jpeg = buf[a:e + 2]
                            self.frame_seq += 1
                            buf = buf[e + 2:]
            except requests.RequestException:
                time.sleep(1)

    def _render_tick(self):
        if self.closing:
            return
        if self.frame_seq != self.shown_seq and self.frame_jpeg:
            self.shown_seq = self.frame_seq
            try:
                img = Image.open(io.BytesIO(self.frame_jpeg))
                img.load()
                self._show(img)
                self.frames_this_sec += 1
            except Exception:  # noqa: BLE001
                pass
        self.root.after(10, self._render_tick)

    def _show(self, img):
        cw, ch = max(self.canvas.winfo_width(), 1), max(self.canvas.winfo_height(), 1)
        fw, fh = img.size
        k = min(cw / fw, ch / fh)
        w, h = max(int(fw * k), 1), max(int(fh * k), 1)
        x, y = (cw - w) // 2, (ch - h) // 2
        changed = (x, y, w, h) != self.view or (fw, fh) != self.frame_px
        self.view, self.frame_px = (x, y, w, h), (fw, fh)
        self.photo = ImageTk.PhotoImage(img.resize((w, h), Image.BILINEAR))
        self.canvas.itemconfigure(self.img_item, image=self.photo)
        self.canvas.coords(self.img_item, x, y)
        if changed:
            self._redraw_points()

    def _stats_tick(self):
        if self.closing:
            return
        self.fps_shown, self.frames_this_sec = self.frames_this_sec, 0
        if self.connected:
            self.status_var.set(f"Подключено · {self.fps_shown} к/с")
        if self.auto_on or self.clicks:
            self.clicks_var.set(f"кликов: {self.clicks}")
        self.root.after(1000, self._stats_tick)

    # ---------- координаты
    def _dev_size(self):
        w, h = self.wda.size
        fw, fh = self.frame_px
        if fw and fh and (fw > fh) != (w > h):
            w, h = h, w
        return w, h

    def to_device(self, cx, cy):
        x, y, w, h = self.view
        if not (x <= cx <= x + w and y <= cy <= y + h):
            return None
        dw, dh = self._dev_size()
        return (cx - x) / w * dw, (cy - y) / h * dh

    def to_canvas(self, px, py):
        x, y, w, h = self.view
        dw, dh = self._dev_size()
        return x + px / dw * w, y + py / dh * h

    # ---------- мышь и клавиатура
    def on_press(self, e):
        self.canvas.focus_set()
        p = self.to_device(e.x, e.y)
        if p is None:
            return
        if self.point_mode:
            self.points.append(p)
            self._save_points()
            return
        self.press = (p, time.time())

    def on_release(self, e):
        if self.point_mode or not self.press:
            return
        (x1, y1), t0 = self.press
        self.press = None
        p = self.to_device(e.x, e.y)
        if p is None:
            x, y, w, h = self.view
            p = self.to_device(min(max(e.x, x), x + w), min(max(e.y, y), y + h))
        x2, y2 = p
        dw, _ = self._dev_size()
        if abs(x2 - x1) + abs(y2 - y1) < dw * 0.02:
            self.bg(self.wda.tap, x1, y1)
        else:
            dur = min(max((time.time() - t0) * 1000, 80), 2000)
            self.bg(self.wda.swipe, x1, y1, x2, y2, dur)

    def on_right(self, e):
        p = self.to_device(e.x, e.y)
        if p is None:
            return
        if self.point_mode:
            if self.points:
                i = min(range(len(self.points)),
                        key=lambda k: (self.points[k][0] - p[0]) ** 2 + (self.points[k][1] - p[1]) ** 2)
                self.points.pop(i)
                self._save_points()
            return
        self.bg(self.wda.long_press, *p)

    def on_wheel(self, e, delta=None):
        p = self.to_device(e.x, e.y)
        if p is None:
            return
        d = delta if delta is not None else e.delta
        _, dh = self._dev_size()
        step = dh * 0.25 * (1 if d > 0 else -1)
        x, y = p
        y1 = min(max(y - step / 2, dh * 0.15), dh * 0.85)
        self.bg(self.wda.swipe, x, y1, x, y1 + step, 150, drop_if_busy=True)

    def on_key(self, e):
        if isinstance(e.widget, (tk.Entry, ttk.Entry, ttk.Spinbox, tk.Text)):
            return
        if e.state & 0x4:  # Ctrl
            return
        special = {"BackSpace": "\b", "Return": "\n", "KP_Enter": "\n", "Tab": "\t", "Delete": "\u007f"}
        ch = special.get(e.keysym, e.char)
        if not ch or (len(ch) == 1 and ord(ch) < 32 and ch not in "\b\n\t"):
            return
        self.text_buf += ch
        if self.text_job:
            self.root.after_cancel(self.text_job)
        self.text_job = self.root.after(120, self._flush_text)
        return "break"

    def _flush_text(self):
        self.text_job = None
        text, self.text_buf = self.text_buf, ""
        if text:
            self.bg(self.wda.type_text, text)

    def on_paste(self, e):
        if isinstance(e.widget, (tk.Entry, ttk.Entry, ttk.Spinbox)):
            return
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            return "break"
        if text:
            self.bg(self.wda.type_text, text)
        return "break"

    # ---------- автокликер
    def toggle_point_mode(self):
        self.point_mode = not self.point_mode
        if self.point_mode and self.auto_on:
            self.toggle_auto()
        self.pt_btn.configure(text="✓ Готово (F7)" if self.point_mode else "Точки (F7)")
        self.canvas.configure(cursor="crosshair" if self.point_mode else "hand2")
        if self.point_mode:
            self.log("Режим точек: ЛКМ — поставить точку, ПКМ — удалить ближайшую.")
        self._redraw_points()

    def clear_points(self):
        self.points.clear()
        self._save_points()

    def _save_points(self):
        self.cfg["points"] = [list(p) for p in self.points]
        save_config(self.cfg)
        self._redraw_points()

    def _redraw_points(self):
        c = self.canvas
        c.delete("pt")
        if not self.frame_px[0]:
            return
        color = "#ff3b30" if self.auto_on else ("#0a84ff" if self.point_mode else "#30d158")
        for i, (px, py) in enumerate(self.points, 1):
            x, y = self.to_canvas(px, py)
            c.create_oval(x - 13, y - 13, x + 13, y + 13, outline="white", width=2, fill=color,
                          stipple="gray50", tags="pt")
            c.create_text(x, y, text=str(i), fill="white", font=("Segoe UI", 9, "bold"), tags="pt")

    def toggle_auto(self):
        if self.auto_on:
            self.auto_on = False
            self.auto_btn.configure(text="▶ Старт (F6)")
            self._redraw_points()
            return
        if not self.points:
            messagebox.showinfo("Автокликер", "Сначала поставьте точки: «Точки (F7)», затем клики по экрану.")
            return
        if not self.connected:
            messagebox.showinfo("Автокликер", "Айфон ещё не подключён.")
            return
        try:
            interval = max(int(float(self.interval_var.get())), 0)
        except ValueError:
            interval = 200
        self.cfg["interval_ms"] = interval
        save_config(self.cfg)
        if self.point_mode:
            self.toggle_point_mode()
        self.auto_on = True
        self.clicks = 0
        self.auto_btn.configure(text="■ Стоп (F6)")
        self._redraw_points()
        threading.Thread(target=self._auto_loop, args=(interval,), daemon=True).start()

    def _auto_loop(self, interval_ms):
        errors = 0
        while self.auto_on and not self.closing:
            t0 = time.time()
            for p in list(self.points):
                if not self.auto_on:
                    break
                try:
                    self.wda.tap(*p)
                    self.clicks += 1
                    errors = 0
                except Exception as e:  # noqa: BLE001
                    errors += 1
                    self.log(f"Автокликер: {e}")
                    if errors >= 5:
                        self.auto_on = False
                        self.root.after(0, self.auto_btn.configure, {"text": "▶ Старт (F6)"})
                        self.root.after(0, self._redraw_points)
                        return
                    time.sleep(1)
            rest = interval_ms / 1000 - (time.time() - t0)
            if rest > 0:
                time.sleep(rest)

    # ---------- выход
    def on_close(self):
        self.closing = True
        self.auto_on = False
        self.bridge.stop()
        self.root.destroy()


def main():
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if os.name == "nt" else "clam")
    except tk.TclError:
        pass
    App(root, use_device="--no-device" not in sys.argv)
    root.mainloop()


if __name__ == "__main__":
    main()
