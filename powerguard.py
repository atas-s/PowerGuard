#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PowerGuard - basit gorsel guc tuketim izleyici + GPU guc-limiti koruyucusu.

Sensör kaynaklari:
  * GPU  : nvidia-smi (guc, sicaklik, kullanim, limit)
  * CPU  : Windows "Energy Meter" / RAPL sayaci (typeperf) - yonetici gerekmez
  * Ek   : LibreHardwareMonitor (calisiyorsa, web sunucusu uzerinden) - opsiyonel

Koruma:
  Toplam guc esigi asilirsa, nvidia-smi -pl <dusuk limit> ile GPU guc limiti
  dusurulur. Uygulama DURMAZ, sadece yavaslar. Guc esigin altina inince eski
  limit geri yuklenir.

Kullanim:
  python powerguard.py                  # GUI (yonetici onerilir)
  python powerguard.py --selftest       # sensorleri test et ve cik
  python powerguard.py --status         # anlik durum (metin)
  python powerguard.py --set-limit 110  # GPU limitini elle dusur (yonetici)
  python powerguard.py --restore-limit  # varsayilan limite don (yonetici)

  Windows'ta yonetici olarak baslatmak icin PowerGuard.bat kullanin.
"""

import os
import sys
import csv
import json
import time
import math
import threading
import subprocess
import urllib.request
from collections import deque
from datetime import datetime

import tkinter as tk
from tkinter import ttk, messagebox

try:
    import psutil
except Exception:  # pragma: no cover
    psutil = None

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
HISTORY_PATH = os.path.join(APP_DIR, "history.csv")
EVENTS_PATH = os.path.join(APP_DIR, "events.log")

if os.name == "nt":
    CREATE_NO_WINDOW = 0x08000000
else:
    CREATE_NO_WINDOW = 0

NVIDIA_SMI = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
if not os.path.exists(NVIDIA_SMI):
    NVIDIA_SMI = "nvidia-smi"

# Grafik pencereleri (etiket, saniye)
WINDOWS = [
    ("30 sn", 30), ("60 sn", 60), ("2 dk", 120), ("3 dk", 180), ("4 dk", 240),
    ("5 dk", 300), ("10 dk", 600), ("15 dk", 900),
    ("1 saat", 3600), ("2 saat", 7200), ("4 saat", 14400), ("8 saat", 28800),
    ("12 saat", 43200), ("18 saat", 64800), ("24 saat", 86400),
]

# Hazir profiller (tek tikla uygulanir)
PROFILES = {
    "temkinli": {
        "label": "Temkinli",
        "caption": "210 W -> 95 W",
        "threshold_w": 210.0, "low_limit_w": 95.0, "hold_sec": 3.0,
        "restore_sec": 60.0, "hysteresis_w": 20.0, "auto_limit": True,
    },
    "dengeli": {
        "label": "Dengeli",
        "caption": "230 W -> 120 W",
        "threshold_w": 230.0, "low_limit_w": 120.0, "hold_sec": 5.0,
        "restore_sec": 30.0, "hysteresis_w": 20.0, "auto_limit": True,
    },
    "izle": {
        "label": "Sadece izle",
        "caption": "otomatik limit kapali",
        "threshold_w": 230.0, "low_limit_w": 120.0, "hold_sec": 5.0,
        "restore_sec": 30.0, "hysteresis_w": 20.0, "auto_limit": False,
    },
}

PROFILE_COLORS = {
    "temkinli": "#4caf50",
    "dengeli": "#4fc3f7",
    "izle": "#8b93a1",
}

# Yardim penceresinin icerigi: (etiket, satir)
HELP_LINES = [
    ("h1", "PowerGuard nasil calisiyor?"),
    ("body", "Program saniyede bir olcum alir: GPU gucu (nvidia-smi), CPU gucu "
             "(Windows Energy Meter / RAPL) ve sabit bir taban pay (varsayilan 45 W)."),
    ("mono", "TOPLAM  =  GPU  +  CPU  +  taban"),
    ("body", "Toplam guc esigi asarsa GPU'nun guc limiti dusurulur. Uygulamalar "
             "DURMAZ, sadece yavaslar."),

    ("h2", "1) Esik bir tavan degil, TETIKLEYICIDIR"),
    ("bullet", "Toplam guc esigi astiginda program hemen kismaz; \"Bekleme\" suresi "
               "kadar ust uste asarsa mudahale eder."),
    ("bullet", "Bu yuzden toplam kisa sureligine esigin ustune cikabilir "
               "(ornek: 230 W -> 250 W). Bu normaldir."),
    ("bullet", "Yazilimla \"asla gecmesin\" garantisi verilemez: olcum 1 sn aralikli "
               "ve tahminidir. Kesin tavan icin akilli priz veya daha guclu PSU gerekir."),

    ("h2", "2) Ayarlarin anlami"),
    ("bullet", "Esik (W): Mudahaleyi baslatacak toplam guc. Ornek: 230."),
    ("bullet", "Dusuk limit (W): Mudahalede GPU'ya uygulanan YENI guc tavani "
               "(nvidia-smi -pl). Ornek: 120."),
    ("bullet", "Bekleme (sn): Esigin ustunde kesintisiz bu kadar kalirsa mudahale et. "
               "Tek karelik ziplolari yok sayar. Kucuk deger = gereksiz mudahale, "
               "buyuk deger = gec mudahale."),
    ("bullet", "Geri yukleme (sn): Toplam bu kadar sure rahat kalirsa eski limit "
               "(166 W) geri verilir."),
    ("bullet", "Histerezis (W): Geri yukleme esigi = Esik - Histerezis. "
               "Ornek: 230 - 20 = 210 W. Toplam 210'un altina inmedikce "
               "\"rahatladi\" sayilmaz. Boylece limit surekli acilip kapanmaz."),

    ("h2", "3) Ornek zaman cizelgesi (230 / 120 / 5 sn / 30 sn / 20 W)"),
    ("mono", "12:00:00   228 W   normal, dokunmaz"),
    ("mono", "12:00:03   241 W   sayac basladi (1/5 sn)"),
    ("mono", "12:00:07   238 W   5 sn doldu -> GPU limiti 120 W'a dusuruldu"),
    ("mono", "12:00:09   176 W   uretim DEVAM ediyor, sadece yavasladi"),
    ("mono", "12:00:40   176 W   30 sn'dir 210'un altinda -> limit 166 W'a dondu"),

    ("h2", "4) Salinim olmamasi icin kural"),
    ("body", "Dusuk limit + CPU + taban  <  Esik - Histerezis  olmali."),
    ("body", "Bu sistemde: 110 + 18 + 45 = 173  <  230 - 20 = 210   (uygun)"),
    ("warn", "Degerleri degistirdikten sonra bu kurali kontrol edin; aksi halde "
             "limit saniyeler icinde acilip kapanir."),

    ("h2", "5) Hangi uygulama kisiliyor?"),
    ("bullet", "nvidia-smi -pl karta uygulanir, surece degil. GPU'yu kullanan "
               "TUM uygulamalar ayni tavana tabi olur."),
    ("bullet", "Pratikte GPU'yu dolduran ComfyUI oldugu icin etki onda gorulur. "
               "Uretim durmaz, hata vermez; sadece goruntu basina sure artar."),

    ("h2", "6) Hazir profiller"),
    ("bullet", "Temkinli: Esik 210 W, limit 95 W, bekleme 3 sn, geri yukleme 60 sn. "
               "En guvenli, en yavas."),
    ("bullet", "Dengeli: Esik 230 W, limit 120 W, bekleme 5 sn, geri yukleme 30 sn. "
               "Onerilen."),
    ("bullet", "Sadece izle: Otomatik limit kapali. Olcer ve grafik cizer, "
               "hicbir seye dokunmaz."),

    ("h2", "7) Sensorler ve sinirlari"),
    ("bullet", "GPU: nvidia-smi (guc, sicaklik, kullanim, limit)."),
    ("bullet", "CPU: Windows Energy Meter / RAPL sayaci (typeperf)."),
    ("bullet", "Ek: LibreHardwareMonitor calisiyorsa ondan okur (rozet: LHM bagli)."),
    ("warn", "Toplam guc TAHMINIDIR. Taban degeri (varsayilan 45 W) anakart, disk "
             "ve fanlara ayrilan paydir. Gercek priz olcumu yazilimla alinamaz."),
    ("warn", "GPU limitini degistirmek icin YONETICI yetkisi gerekir (UAC). "
             "Yetki yoksa program izler ama mudahele edemez."),

    ("h2", "8) Grafikler"),
    ("bullet", "Ustteki dugmelerle 30 sn'den 24 saate kadar 15 farkli pencere."),
    ("bullet", "Mavi = Toplam, turuncu = GPU, yesil = CPU, kirmizi kesikli = esik."),
    ("bullet", "Gecmis history.csv dosyasinda tutulur; program kapansa da "
               "son 26 saate kadar veri korunur."),

    ("h2", "9) Dugmeler"),
    ("bullet", "Uygula: alanlardaki degerleri kaydeder."),
    ("bullet", "Limiti geri yukle: GPU'yu varsayilan limitine (166 W) dondurur "
               "(panik cikisi)."),
    ("bullet", "Yonetici olarak yeniden baslat: UAC ile yukseltilmis kopya acar."),
    ("bullet", "?: Bu yardim penceresi."),
]


DEFAULT_CONFIG = {
    "threshold_w": 230.0,     # toplam guc esigi (W) - "Dengeli" profil
    "low_limit_w": 120.0,     # esik asilinca uygulanacak GPU limiti (W)
    "hold_sec": 5.0,          # esigin ustunde bu kadar kalirsa mudahale
    "restore_sec": 30.0,      # esigin altinda bu kadar kalirsa geri yukle
    "hysteresis_w": 20.0,     # geri yukleme icin ekstra pay
    "sample_ms": 1000,        # ornekleme araligi
    "baseline_w": 45.0,       # CPU+GPU disi tahmini taban tuketim (anakart, disk, fan)
    "auto_limit": True,
    "profile": "dengeli",     # secili hazir profil (temkinli/dengeli/izle)
    "lhm_url": "http://127.0.0.1:8085/data.json",
}

# ---------------- renkler ----------------
C_BG = "#14161b"
C_PANEL = "#1d2027"
C_PANEL2 = "#242832"
C_TEXT = "#e8eaed"
C_MUTED = "#8b93a1"
C_ACCENT = "#4fc3f7"
C_GOOD = "#4caf50"
C_WARN = "#ffb300"
C_BAD = "#ef5350"
C_GRID = "#2a2f39"
C_GPU = "#ffb300"
C_CPU = "#66bb6a"


# ---------------- yardimcilar ----------------
def run_cmd(cmd, timeout=5.0):
    """Komutu calistir, (ok, stdout+stderr) dondur."""
    try:
        p = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        out = (p.stdout or "") + (p.stderr or "")
        return p.returncode == 0, out.strip()
    except Exception as e:
        return False, str(e)


def to_float(s):
    if s is None:
        return None
    s = str(s).strip().strip('"')
    if not s or "N/A" in s.upper():
        return None
    try:
        return float(s.replace(",", ""))
    except ValueError:
        try:
            return float(s.replace(",", "."))
        except ValueError:
            return None


def is_admin():
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin(script_path):
    try:
        import ctypes
        params = '"%s"' % script_path
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, None, 1)
        return rc > 32
    except Exception:
        return False


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            for k in DEFAULT_CONFIG:
                if k in data:
                    cfg[k] = data[k]
        except Exception:
            pass
    return cfg


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


# ---------------- GPU ----------------
class GpuReader:
    FIELDS = ("power.draw,power.limit,power.default_limit,power.min_limit,"
              "power.max_limit,temperature.gpu,utilization.gpu,"
              "memory.used,memory.total,fan.speed")

    def read(self):
        ok, out = run_cmd([NVIDIA_SMI, "--query-gpu=" + self.FIELDS,
                           "--format=csv,noheader,nounits"], timeout=4)
        if not ok or not out:
            return None
        line = out.splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 10:
            return None
        vals = [to_float(p) for p in parts]
        return {
            "gpu_w": vals[0],
            "limit_w": vals[1],
            "default_limit_w": vals[2],
            "min_limit_w": vals[3],
            "max_limit_w": vals[4],
            "temp_c": vals[5],
            "util_pct": vals[6],
            "mem_used": vals[7],
            "mem_total": vals[8],
            "fan_pct": vals[9],
        }

    def set_power_limit(self, watts):
        ok, out = run_cmd([NVIDIA_SMI, "-pl", str(int(round(watts)))], timeout=8)
        return ok, out

    def top_process(self):
        """GPU'yu en cok kullanan gercek uygulamayi dondur.

        GPU Engine sayaclari her motor (3D/Copy/Video) icin ayri satir uretir;
        bu yuzden PID bazinda toplanir. dwm/explorer/WUDFHost gibi sistem
        surecleri elenir ki ComfyUI gibi gercek yuk gorunsun.
        """
        cmd = [
            "powershell", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
            "$s=(Get-Counter '\\GPU Engine(*)\\Utilization Percentage' -ErrorAction SilentlyContinue).CounterSamples;"
            "$g=@{};"
            "foreach($x in $s){ if($x.InstanceName -match 'pid_(\\d+)'){"
            "  $p=[int]$Matches[1];"
            "  if($g.ContainsKey($p)){ $g[$p]=$g[$p]+$x.CookedValue } else { $g[$p]=$x.CookedValue } } };"
            "$g.GetEnumerator() | Sort-Object Value -Descending | Select-Object -First 12 | "
            "ForEach-Object { '{0}|{1}' -f $_.Key, $_.Value }"
        ]
        ok, out = run_cmd(cmd, timeout=8)
        if not ok or not out.strip():
            return None

        skip = {"dwm.exe", "wudfhost.exe", "explorer.exe", "shellexperiencehost.exe",
                "searchhost.exe", "startmenuexperiencehost.exe", "shelthost.exe",
                "csrss.exe", "winlogon.exe", "system", "registry",
                "msmpeng.exe", "textinputhost.exe", "crossdeviceresume.exe",
                "applicationframehost.exe", "nvidia share.exe", "nvidia web helper.exe",
                "taskmgr.exe", "pythonw.exe"}
        best = None
        for line in out.splitlines():
            line = line.strip()
            if "|" not in line:
                continue
            pid_s, val_s = line.rsplit("|", 1)
            pid = to_float(pid_s)
            val = to_float(val_s)
            if pid is None or val is None or val < 1.0:
                continue
            pid = int(pid)
            name = "?"
            if psutil:
                try:
                    name = psutil.Process(pid).name()
                except Exception:
                    continue
            if name.lower() in skip:
                continue
            if best is None or val > best["util"]:
                best = {"pid": pid, "name": name, "util": val}
        return best


# ---------------- CPU (Energy Meter / RAPL) ----------------
class CpuPowerReader(threading.Thread):
    """typeperf ile kalici 'Energy Meter' guc sayacini okur (mW -> W)."""

    def __init__(self):
        super().__init__(daemon=True)
        self.value = None          # watt
        self.source = "yok"
        self._stop = threading.Event()
        self._proc = None

    def stop(self):
        self._stop.set()
        try:
            if self._proc:
                self._proc.terminate()
        except Exception:
            pass

    def run(self):
        try:
            self._proc = subprocess.Popen(
                ["typeperf", r"\Energy Meter(*)\Power", "-si", "1"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, creationflags=CREATE_NO_WINDOW,
            )
        except Exception:
            self.source = "yok"
            return

        pkg_idx = None
        for line in self._proc.stdout:
            if self._stop.is_set():
                break
            line = line.strip()
            if not line or not line.startswith('"'):
                continue
            try:
                row = next(csv.reader([line]))
            except Exception:
                continue
            if row and row[0].startswith("(PDH-CSV"):
                # baslik: paket gucu sutununu bul
                for i, h in enumerate(row):
                    hu = h.upper()
                    if i > 0 and "PKG" in hu and "CORE" not in hu:
                        pkg_idx = i
                        break
                if pkg_idx is not None:
                    self.source = "RAPL (Energy Meter)"
                continue
            if pkg_idx is None or pkg_idx >= len(row):
                continue
            v = to_float(row[pkg_idx])
            if v is not None:
                self.value = v / 1000.0  # mW -> W
        self.source = "yok"


# ---------------- LibreHardwareMonitor (opsiyonel) ----------------
class LhmReader:
    """LHM calisiyorsa web sunucusundan (data.json) guc sensorlerini okur."""

    def __init__(self, url):
        self.url = url
        self.available = False
        self.cpu_w = None
        self.gpu_w = None
        self._last_try = 0.0

    @staticmethod
    def _walk(node, path):
        text = node.get("Text", "") or ""
        children = node.get("Children", []) or []
        if not children:
            yield path + [text], node
        else:
            for c in children:
                yield from LhmReader._walk(c, path + [text])

    @staticmethod
    def _num(value):
        if not value:
            return None
        s = str(value).replace("\u00a0", " ").strip()
        s = s.replace(",", ".")
        num = ""
        for ch in s:
            if ch.isdigit() or ch in ".-":
                num += ch
            elif num:
                break
        try:
            return float(num)
        except Exception:
            return None

    def poll(self, force=False):
        now = time.time()
        if not force and now - self._last_try < 10:
            return
        self._last_try = now
        try:
            with urllib.request.urlopen(self.url, timeout=0.8) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except Exception:
            self.available = False
            self.cpu_w = None
            self.gpu_w = None
            return
        self.available = True
        cpu_w = None
        gpu_w = None
        for path, node in self._walk(data, []):
            if "Value" not in node:
                continue
            text = (node.get("Text") or "").lower()
            joined = " / ".join(path).lower()
            if "power" not in joined and "powers" not in joined:
                continue
            v = self._num(node.get("Value"))
            if v is None:
                continue
            if ("package" in text or text == "cpu package") and ("cpu" in joined or "ryzen" in joined or "amd" in joined):
                cpu_w = v
            elif ("gpu power" in text or text == "power") and ("gpu" in joined or "nvidia" in joined or "geforce" in joined):
                gpu_w = v
        self.cpu_w = cpu_w
        self.gpu_w = gpu_w


# ---------------- gecmis / grafik verisi ----------------
class History:
    MAX_AGE = 26 * 3600  # 26 saat tut

    def __init__(self):
        self.lock = threading.Lock()
        self.samples = deque()   # (ts, total, gpu, cpu)
        self._last_compact = time.time()
        self.load()

    def load(self):
        if not os.path.exists(HISTORY_PATH):
            return
        cutoff = time.time() - self.MAX_AGE
        try:
            with open(HISTORY_PATH, "r", encoding="utf-8", errors="replace") as f:
                for row in csv.reader(f):
                    if len(row) < 4:
                        continue
                    try:
                        ts = float(row[0])
                    except Exception:
                        continue
                    if ts < cutoff:
                        continue
                    total = to_float(row[1])
                    gpu = to_float(row[2])
                    cpu = to_float(row[3])
                    if total is None:
                        continue
                    self.samples.append((ts, total, gpu or 0.0, cpu or 0.0))
        except Exception:
            pass

    def add(self, ts, total, gpu, cpu):
        with self.lock:
            self.samples.append((ts, total, gpu or 0.0, cpu or 0.0))
            cutoff = ts - self.MAX_AGE
            while self.samples and self.samples[0][0] < cutoff:
                self.samples.popleft()
        # CSV'ye ekle
        try:
            with open(HISTORY_PATH, "a", encoding="utf-8", newline="") as f:
                f.write("%.3f,%.2f,%.2f,%.2f\n" % (ts, total, gpu or 0.0, cpu or 0.0))
        except Exception:
            pass
        # ara sira dosyayi kucult
        if time.time() - self._last_compact > 1800:
            self._last_compact = time.time()
            self.compact()

    def compact(self):
        with self.lock:
            rows = list(self.samples)
        try:
            tmp = HISTORY_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                for ts, total, gpu, cpu in rows:
                    f.write("%.3f,%.2f,%.2f,%.2f\n" % (ts, total, gpu, cpu))
            os.replace(tmp, HISTORY_PATH)
        except Exception:
            pass

    def window(self, seconds):
        cutoff = time.time() - seconds
        with self.lock:
            return [s for s in self.samples if s[0] >= cutoff]

    def latest(self):
        with self.lock:
            return self.samples[-1] if self.samples else None


# ---------------- koruma (guard) ----------------
class Guard:
    def __init__(self, cfg, gpu_reader):
        self.cfg = cfg
        self.gpu = gpu_reader
        self.state = "normal"       # normal | limited | error | off
        self.original_limit = None
        self.over_since = None
        self.under_since = None
        self.last_error = ""
        self.cooldown_until = 0.0
        self.on_event = None        # callback(level, text)

    def _emit(self, level, text):
        if self.on_event:
            self.on_event(level, text)

    def restore_original(self):
        if self.original_limit is not None:
            ok, out = self.gpu.set_power_limit(self.original_limit)
            if ok:
                self._emit("ok", "GPU limiti geri yuklendi: %.0f W" % self.original_limit)
            else:
                self._emit("err", "Limit geri yukleme basarisiz: %s" % out)
        self.state = "normal"

    def update(self, total_w, gpu_info):
        if not self.cfg.get("auto_limit", True):
            self.state = "off"
            return
        if self.original_limit is None and gpu_info:
            self.original_limit = gpu_info.get("default_limit_w") or gpu_info.get("limit_w")

        thr = float(self.cfg["threshold_w"])
        low = float(self.cfg["low_limit_w"])
        hyst = float(self.cfg["hysteresis_w"])
        now = time.time()

        if self.state in ("normal", "off", "error"):
            if total_w >= thr:
                if self.over_since is None:
                    self.over_since = now
                elif now - self.over_since >= float(self.cfg["hold_sec"]):
                    if now < self.cooldown_until:
                        return
                    ok, out = self.gpu.set_power_limit(low)
                    if ok:
                        self.state = "limited"
                        self.under_since = None
                        self.over_since = None
                        self._emit("warn", "Esik asildi (%.0f W >= %.0f W) -> GPU limiti %.0f W'a dusuruldu"
                                   % (total_w, thr, low))
                    else:
                        self.state = "error"
                        self.last_error = out
                        self.cooldown_until = now + 30
                        self.over_since = None
                        self._emit("err", "Limit uygulanamadi: %s" % out)
                        self._emit("err", "Ipucu: uygulamayi yonetici olarak calistirin.")
            else:
                self.over_since = None
        elif self.state == "limited":
            if total_w <= thr - hyst:
                if self.under_since is None:
                    self.under_since = now
                elif now - self.under_since >= float(self.cfg["restore_sec"]):
                    self.restore_original()
            else:
                self.under_since = None


# ---------------- izleme dongusu ----------------
class Monitor(threading.Thread):
    def __init__(self, cfg, history, guard, gpu_reader, cpu_reader, lhm_reader):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.history = history
        self.guard = guard
        self.gpu_reader = gpu_reader
        self.cpu_reader = cpu_reader
        self.lhm = lhm_reader
        self._stop = threading.Event()
        self.latest = {}
        self.lock = threading.Lock()
        self._proc_timer = 0.0
        self.top_proc = None

    def stop(self):
        self._stop.set()

    def run(self):
        while not self._stop.is_set():
            t0 = time.time()
            gpu = self.gpu_reader.read()

            # LHM varsa CPU/GPU gucunu tercih et
            self.lhm.poll()
            cpu_w = None
            cpu_src = "yok"
            if self.cpu_reader.value is not None:
                cpu_w = self.cpu_reader.value
                cpu_src = self.cpu_reader.source
            if self.lhm.available and self.lhm.cpu_w is not None:
                cpu_w = self.lhm.cpu_w
                cpu_src = "LHM"

            gpu_w = None
            if gpu:
                gpu_w = gpu.get("gpu_w")
            if self.lhm.available and self.lhm.gpu_w is not None:
                gpu_w = self.lhm.gpu_w

            baseline = float(self.cfg.get("baseline_w", 45.0))
            total = (gpu_w or 0.0) + (cpu_w or 0.0) + baseline

            # en cok GPU kullanan surec (5 sn'de bir)
            if time.time() - self._proc_timer > 5:
                self._proc_timer = time.time()
                self.top_proc = self.gpu_reader.top_process()

            ts = time.time()
            self.history.add(ts, total, gpu_w, cpu_w)

            self.guard.update(total, gpu)

            snapshot = {
                "ts": ts,
                "total": total,
                "gpu_w": gpu_w,
                "cpu_w": cpu_w,
                "cpu_src": cpu_src,
                "gpu": gpu or {},
                "top_proc": self.top_proc,
                "lhm": self.lhm.available,
                "state": self.guard.state,
                "error": self.guard.last_error,
            }
            with self.lock:
                self.latest = snapshot

            dt = time.time() - t0
            wait = float(self.cfg.get("sample_ms", 1000)) / 1000.0 - dt
            if wait > 0:
                self._stop.wait(wait)

    def get_latest(self):
        with self.lock:
            return dict(self.latest)


# ---------------- grafik ----------------
class Chart(tk.Canvas):
    def __init__(self, master, cfg, history, **kw):
        super().__init__(master, bg=C_PANEL, highlightthickness=0, **kw)
        self.cfg = cfg
        self.history = history
        self.window = 60
        self.bind("<Configure>", lambda e: self.redraw())

    @staticmethod
    def _bucket(samples, window, n):
        """Zaman penceresini ~n esit kovaya bolup ortalama al (performans icin)."""
        if not samples:
            return []
        if len(samples) <= n:
            return [(s[0], s[1], s[2], s[3]) for s in samples]
        now = samples[-1][0]
        start = now - window
        span = max(window, 1e-6)
        counts = [0] * n
        sums = [[0.0, 0.0, 0.0, 0.0] for _ in range(n)]
        for ts, total, gpu, cpu in samples:
            idx = int((ts - start) / span * n)
            idx = min(max(idx, 0), n - 1)
            sums[idx][0] += ts
            sums[idx][1] += total
            sums[idx][2] += gpu
            sums[idx][3] += cpu
            counts[idx] += 1
        out = []
        for i in range(n):
            if counts[i]:
                out.append((sums[i][0] / counts[i], sums[i][1] / counts[i],
                            sums[i][2] / counts[i], sums[i][3] / counts[i]))
        return out

    def redraw(self):
        w = self.winfo_width()
        h = self.winfo_height()
        if w < 60 or h < 60:
            return
        self.delete("all")

        lm, rm, tm, bm = 58, 14, 30, 26
        x0, y0 = lm, tm
        x1, y1 = w - rm, h - bm

        samples = self.history.window(self.window)
        data = self._bucket(samples, self.window, 320)

        # eksen araligi
        ymax = max([d[1] for d in data] + [float(self.cfg["threshold_w"]), 100.0])
        ymax = ymax * 1.12
        ymax = math.ceil(ymax / 25.0) * 25.0

        # izgara + y etiketleri
        steps = 5
        for i in range(steps + 1):
            val = ymax * i / steps
            y = y1 - (y1 - y0) * (i / steps)
            self.create_line(x0, y, x1, y, fill=C_GRID)
            self.create_text(x0 - 8, y, text="%d" % val, anchor="e",
                             fill=C_MUTED, font=("Segoe UI", 8))

        self.create_text(10, 10, text="W", anchor="w", fill=C_MUTED,
                         font=("Segoe UI", 8, "bold"))

        # x etiketleri
        if data:
            t_start, t_end = data[0][0], data[-1][0]
            span = max(t_end - t_start, 1)
            fmt = "%H:%M:%S" if self.window <= 3600 else "%H:%M"
            for i in range(5):
                frac = i / 4.0
                ts = t_start + span * frac
                x = x0 + (x1 - x0) * frac
                anchor = "w" if i == 0 else ("e" if i == 4 else "center")
                self.create_text(x, y1 + 12, text=datetime.fromtimestamp(ts).strftime(fmt),
                                 anchor=anchor, fill=C_MUTED, font=("Segoe UI", 8))

        # esik cizgisi
        thr = float(self.cfg["threshold_w"])
        ythr = y1 - (y1 - y0) * min(thr / ymax, 1.0)
        self.create_line(x0, ythr, x1, ythr, fill=C_BAD, dash=(6, 4))
        self.create_text(x1 - 4, ythr - 8, text="esik %d W" % thr, anchor="e",
                         fill=C_BAD, font=("Segoe UI", 8))

        if len(data) < 2:
            self.create_text((x0 + x1) / 2, (y0 + y1) / 2,
                             text="veri toplaniyor...", fill=C_MUTED,
                             font=("Segoe UI", 11))
            return

        def px(ts):
            t_start, t_end = data[0][0], data[-1][0]
            span = max(t_end - t_start, 1e-6)
            return x0 + (x1 - x0) * (ts - t_start) / span

        def py(v):
            return y1 - (y1 - y0) * min(max(v / ymax, 0.0), 1.0)

        # toplam alan dolgusu
        poly = [x0, y1]
        for ts, total, gpu, cpu in data:
            poly += [px(ts), py(total)]
        poly += [x1, y1]
        self.create_polygon(poly, fill="#1b3a4a", outline="")

        # cizgiler
        for idx, color, width in ((1, C_ACCENT, 2), (2, C_GPU, 1), (3, C_CPU, 1)):
            pts = []
            for s in data:
                pts += [px(s[0]), py(s[idx])]
            if len(pts) >= 4:
                self.create_line(*pts, fill=color, width=width, smooth=False)

        # son nokta
        last = data[-1]
        self.create_oval(px(last[0]) - 3, py(last[1]) - 3,
                         px(last[0]) + 3, py(last[1]) + 3,
                         fill=C_ACCENT, outline="")

        # lejant
        lx = x0 + 6
        ly = y0 + 6
        for label, color in (("Toplam", C_ACCENT), ("GPU", C_GPU), ("CPU", C_CPU)):
            self.create_line(lx, ly, lx + 16, ly, fill=color, width=2)
            self.create_text(lx + 20, ly, text=label, anchor="w",
                             fill=C_MUTED, font=("Segoe UI", 8))
            lx += 66

        # sag ust ozet
        vals = [d[1] for d in data]
        cur = vals[-1]
        mn, mx, avg = min(vals), max(vals), sum(vals) / len(vals)
        self.create_text(x1 - 4, y0 + 6,
                         text="son %.0f  ort %.0f  maks %.0f W" % (cur, avg, mx),
                         anchor="e", fill=C_MUTED, font=("Segoe UI", 8))


# ---------------- GUI ----------------
class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.history = History()

        self.gpu_reader = GpuReader()
        self.cpu_reader = CpuPowerReader()
        self.cpu_reader.start()
        self.lhm = LhmReader(self.cfg.get("lhm_url", DEFAULT_CONFIG["lhm_url"]))
        self.guard = Guard(self.cfg, self.gpu_reader)
        self.guard.on_event = self._on_guard_event
        self.monitor = Monitor(self.cfg, self.history, self.guard,
                               self.gpu_reader, self.cpu_reader, self.lhm)
        self.monitor.start()

        self.admin = is_admin()
        self._build_ui()
        self._log("info", "PowerGuard basladi. Yonetici: %s" % ("evet" if self.admin else "HAYIR"))
        if not self.admin:
            self._log("err", "GPU limiti uygulamak icin yonetici yetkisi gerekir.")
        self.root.after(500, self._tick)

    # ---- UI ----
    def _build_ui(self):
        r = self.root
        r.title("PowerGuard - Guc Izleyici")
        r.configure(bg=C_BG)
        r.geometry("1160x820")
        r.minsize(980, 700)

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TFrame", background=C_BG)
        style.configure("Panel.TFrame", background=C_PANEL)
        style.configure("TLabel", background=C_BG, foreground=C_TEXT, font=("Segoe UI", 9))
        style.configure("Card.TLabel", background=C_PANEL, foreground=C_TEXT)
        style.configure("Muted.TLabel", background=C_PANEL, foreground=C_MUTED)
        style.configure("Big.TLabel", background=C_PANEL, foreground=C_TEXT, font=("Segoe UI", 22, "bold"))
        style.configure("TButton", font=("Segoe UI", 9))
        style.configure("TCheckbutton", background=C_BG, foreground=C_TEXT)
        style.map("TCheckbutton", background=[("active", C_BG)])

        # ust bar
        top = ttk.Frame(r, style="Panel.TFrame")
        top.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 6))
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="PowerGuard", style="Card.TLabel",
                  font=("Segoe UI", 14, "bold")).grid(row=0, column=0, padx=12, pady=8, sticky="w")

        self.badges = ttk.Frame(top, style="Panel.TFrame")
        self.badges.grid(row=0, column=1, sticky="e", padx=8)
        self.badge_admin = tk.Label(self.badges, text="", bg=C_PANEL2, fg=C_MUTED,
                                    font=("Segoe UI", 8, "bold"), padx=8, pady=3)
        self.badge_admin.pack(side="left", padx=3)
        self.badge_lhm = tk.Label(self.badges, text="", bg=C_PANEL2, fg=C_MUTED,
                                  font=("Segoe UI", 8, "bold"), padx=8, pady=3)
        self.badge_lhm.pack(side="left", padx=3)
        self.badge_state = tk.Label(self.badges, text="", bg=C_PANEL2, fg=C_MUTED,
                                    font=("Segoe UI", 8, "bold"), padx=8, pady=3)
        self.badge_state.pack(side="left", padx=3)

        self.btn_elevate = ttk.Button(top, text="Yonetici olarak yeniden baslat",
                                      command=self._elevate)
        self.btn_elevate.grid(row=0, column=2, padx=8, pady=8)
        if self.admin:
            self.btn_elevate.state(["disabled"])

        # canli kartlar
        cards = ttk.Frame(r, style="Panel.TFrame")
        cards.grid(row=1, column=0, sticky="ew", padx=10, pady=6)
        for i in range(6):
            cards.columnconfigure(i, weight=1, uniform="card")

        self.card_vals = {}
        specs = [
            ("total", "TOPLAM", C_ACCENT),
            ("gpu", "GPU", C_GPU),
            ("cpu", "CPU", C_CPU),
            ("temp", "GPU SICAKLIK", C_TEXT),
            ("util", "GPU KULLANIM", C_TEXT),
            ("limit", "GPU LIMIT", C_TEXT),
        ]
        for i, (key, title, color) in enumerate(specs):
            f = tk.Frame(cards, bg=C_PANEL2, bd=0)
            f.grid(row=0, column=i, sticky="nsew", padx=4, pady=4)
            tk.Label(f, text=title, bg=C_PANEL2, fg=C_MUTED,
                     font=("Segoe UI", 8, "bold")).pack(anchor="w", padx=10, pady=(8, 0))
            v = tk.Label(f, text="--", bg=C_PANEL2, fg=color,
                         font=("Segoe UI", 20, "bold"))
            v.pack(anchor="w", padx=10, pady=(0, 8))
            self.card_vals[key] = v

        # grafik karti
        chart_card = ttk.Frame(r, style="Panel.TFrame")
        chart_card.grid(row=2, column=0, sticky="nsew", padx=10, pady=6)
        r.rowconfigure(2, weight=1)
        chart_card.rowconfigure(1, weight=1)
        chart_card.columnconfigure(0, weight=1)

        bar = ttk.Frame(chart_card, style="Panel.TFrame")
        bar.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 2))
        ttk.Label(bar, text="Guc tuketimi", style="Card.TLabel",
                  font=("Segoe UI", 10, "bold")).pack(side="left", padx=4)
        self.win_buttons = {}
        self.active_win = 60
        btnbox = ttk.Frame(bar, style="Panel.TFrame")
        btnbox.pack(side="right")
        for label, sec in WINDOWS:
            b = tk.Button(btnbox, text=label, relief="flat", bd=0,
                          bg=C_PANEL2, fg=C_TEXT, activebackground=C_ACCENT,
                          activeforeground="#000", font=("Segoe UI", 8),
                          padx=6, pady=3, command=lambda s=sec: self._set_window(s))
            b.pack(side="left", padx=1)
            self.win_buttons[sec] = b

        self.chart = Chart(chart_card, self.cfg, self.history)
        self.chart.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 8))
        self._set_window(60)

        # kontrol karti (ust satir: hazir profiller + yardim, alt satir: ayar alanlari)
        ctl = ttk.Frame(r, style="Panel.TFrame")
        ctl.grid(row=3, column=0, sticky="ew", padx=10, pady=6)
        ctl.columnconfigure(0, weight=1)

        prow = ttk.Frame(ctl, style="Panel.TFrame")
        prow.grid(row=0, column=0, sticky="ew", padx=6, pady=(8, 0))
        ttk.Label(prow, text="Hazir profil:", style="Muted.TLabel").pack(side="left", padx=(6, 8))

        self.profile_buttons = {}
        for key in ("temkinli", "dengeli", "izle"):
            p = PROFILES[key]
            b = tk.Button(prow, text="%s  (%s)" % (p["label"], p["caption"]),
                          relief="flat", bd=0, bg=C_PANEL2, fg=PROFILE_COLORS[key],
                          activebackground=PROFILE_COLORS[key], activeforeground="#001018",
                          font=("Segoe UI", 9, "bold"), padx=10, pady=4, cursor="hand2",
                          command=lambda k=key: self._apply_profile(k))
            b.pack(side="left", padx=3)
            self.profile_buttons[key] = b

        self.lbl_profile = tk.Label(prow, text="", bg=C_PANEL, fg=C_MUTED,
                                    font=("Segoe UI", 9))
        self.lbl_profile.pack(side="left", padx=12)

        help_btn = tk.Button(prow, text="?  Yardim", relief="flat", bd=0,
                             bg=C_PANEL2, fg=C_ACCENT, activebackground=C_ACCENT,
                             activeforeground="#001018", font=("Segoe UI", 9, "bold"),
                             padx=12, pady=4, cursor="hand2", command=self._show_help)
        help_btn.pack(side="right", padx=6)

        arow = ttk.Frame(ctl, style="Panel.TFrame")
        arow.grid(row=1, column=0, sticky="ew", padx=6, pady=(2, 8))

        def add_field(parent, label, key, width=7):
            f = ttk.Frame(parent, style="Panel.TFrame")
            f.pack(side="left", padx=6, pady=4)
            ttk.Label(f, text=label, style="Muted.TLabel").pack(anchor="w")
            e = tk.Entry(f, width=width, bg=C_PANEL2, fg=C_TEXT, insertbackground=C_TEXT,
                         relief="flat", font=("Segoe UI", 10))
            e.insert(0, str(self.cfg[key]))
            e.pack()
            return e

        self.e_thresh = add_field(arow, "Esik (W)", "threshold_w")
        self.e_low = add_field(arow, "Dusuk limit (W)", "low_limit_w")
        self.e_hold = add_field(arow, "Bekleme (sn)", "hold_sec")
        self.e_restore = add_field(arow, "Geri yukleme (sn)", "restore_sec")
        self.e_hyst = add_field(arow, "Histerezis (W)", "hysteresis_w")
        self.e_base = add_field(arow, "Taban (W)", "baseline_w")

        self.var_auto = tk.BooleanVar(value=bool(self.cfg.get("auto_limit", True)))
        chk = tk.Checkbutton(arow, text="Otomatik limit", variable=self.var_auto,
                             bg=C_PANEL, fg=C_TEXT, selectcolor=C_PANEL2,
                             activebackground=C_PANEL, activeforeground=C_TEXT,
                             font=("Segoe UI", 9))
        chk.pack(side="left", padx=10)

        ttk.Button(arow, text="Uygula", command=self._apply_cfg).pack(side="left", padx=6)
        ttk.Button(arow, text="Limiti geri yukle",
                   command=self._manual_restore).pack(side="left", padx=6)

        self._mark_profile(self._detect_profile())

        # alt bilgi + olay kaydi
        logf = ttk.Frame(r, style="Panel.TFrame")
        logf.grid(row=4, column=0, sticky="ew", padx=10, pady=(0, 10))
        logf.columnconfigure(0, weight=1)
        self.info = tk.Label(logf, text="", bg=C_PANEL, fg=C_MUTED, anchor="w",
                             font=("Segoe UI", 8))
        self.info.grid(row=0, column=0, sticky="w", padx=10, pady=(6, 0))
        self.log = tk.Text(logf, height=5, bg=C_PANEL2, fg=C_TEXT, relief="flat",
                           font=("Consolas", 9), insertbackground=C_TEXT, wrap="none")
        self.log.grid(row=1, column=0, sticky="ew", padx=8, pady=6)
        self.log.configure(state="disabled")

    def _set_window(self, seconds):
        self.active_win = seconds
        self.chart.window = seconds
        for sec, b in self.win_buttons.items():
            if sec == seconds:
                b.configure(bg=C_ACCENT, fg="#001018")
            else:
                b.configure(bg=C_PANEL2, fg=C_TEXT)
        self.chart.redraw()

    def _log(self, level, text):
        ts = datetime.now().strftime("%H:%M:%S")
        prefix = {"ok": "[OK]  ", "warn": "[!]   ", "err": "[HATA]", "info": "[bilgi]"}.get(level, "")
        line = "%s %s %s" % (ts, prefix, text)
        try:
            self.log.configure(state="normal")
            self.log.insert("end", line + "\n")
            self.log.see("end")
            self.log.configure(state="disabled")
        except Exception:
            pass
        try:
            with open(EVENTS_PATH, "a", encoding="utf-8") as f:
                f.write(datetime.now().isoformat(timespec="seconds") + " " + prefix + " " + text + "\n")
        except Exception:
            pass

    def _on_guard_event(self, level, text):
        # arka plan thread'inden -> tkinter'a guvenli devret
        self.root.after(0, lambda: self._log(level, text))

    def _elevate(self):
        if relaunch_as_admin(os.path.abspath(__file__)):
            self.root.after(300, self._quit)
        else:
            messagebox.showerror("Yetki", "Yonetici olarak yeniden baslatilamadi.")

    def _read_field(self, entry, key):
        try:
            return float(entry.get().replace(",", "."))
        except Exception:
            return float(self.cfg[key])

    # ---- hazir profiller ----
    def _detect_profile(self):
        """Mevcut ayarlar bir hazir profille birebir eslesiyor mu?"""
        keys = ("threshold_w", "low_limit_w", "hold_sec", "restore_sec", "hysteresis_w")
        for key, p in PROFILES.items():
            if all(abs(float(self.cfg.get(k, -1)) - float(p[k])) < 0.01 for k in keys) \
                    and bool(self.cfg.get("auto_limit", True)) == bool(p["auto_limit"]):
                return key
        return "_ozel"

    def _mark_profile(self, key):
        color = PROFILE_COLORS.get(key, C_MUTED)
        for k, b in getattr(self, "profile_buttons", {}).items():
            if k == key:
                b.configure(bg=PROFILE_COLORS[k], fg="#001018")
            else:
                b.configure(bg=C_PANEL2, fg=PROFILE_COLORS[k])
        label = PROFILES[key]["label"] if key in PROFILES else "Ozel (elle girilmis)"
        self.lbl_profile.configure(text="Aktif: %s" % label,
                                   fg=(color if key in PROFILES else C_MUTED))
        self.cfg["profile"] = key if key in PROFILES else ""

    def _sync_fields(self):
        for entry, key in ((self.e_thresh, "threshold_w"), (self.e_low, "low_limit_w"),
                           (self.e_hold, "hold_sec"), (self.e_restore, "restore_sec"),
                           (self.e_hyst, "hysteresis_w"), (self.e_base, "baseline_w")):
            entry.delete(0, "end")
            entry.insert(0, str(self.cfg[key]))
        self.var_auto.set(bool(self.cfg.get("auto_limit", True)))

    def _apply_profile(self, key):
        p = PROFILES[key]
        for k in ("threshold_w", "low_limit_w", "hold_sec", "restore_sec", "hysteresis_w"):
            self.cfg[k] = float(p[k])
        self.cfg["auto_limit"] = bool(p["auto_limit"])

        self._sync_fields()
        self._mark_profile(key)
        save_config(self.cfg)

        # "Sadece izle" secildiginde limitli kaldiysak normal limite don
        if not p["auto_limit"] and self.guard.state == "limited":
            self.guard.restore_original()

        self._log("info", "Profil: %s (esik %.0f W, limit %.0f W, bekleme %.0f sn, "
                          "geri yukleme %.0f sn, otomatik=%s)"
                  % (p["label"], self.cfg["threshold_w"], self.cfg["low_limit_w"],
                     self.cfg["hold_sec"], self.cfg["restore_sec"], self.cfg["auto_limit"]))

    # ---- yardim penceresi ----
    def _show_help(self):
        win = getattr(self, "help_win", None)
        if win is not None and win.winfo_exists():
            win.lift()
            win.focus_force()
            return

        win = tk.Toplevel(self.root)
        self.help_win = win
        win.title("PowerGuard - Yardim")
        win.configure(bg=C_BG)
        win.geometry("880x720")
        win.minsize(620, 420)
        win.transient(self.root)

        frame = ttk.Frame(win, style="Panel.TFrame")
        frame.pack(fill="both", expand=True, padx=10, pady=(10, 6))

        sb = ttk.Scrollbar(frame, orient="vertical")
        txt = tk.Text(frame, bg=C_PANEL2, fg=C_TEXT, relief="flat", wrap="word",
                      font=("Segoe UI", 10), padx=18, pady=14,
                      insertbackground=C_TEXT, spacing3=3,
                      yscrollcommand=sb.set, cursor="arrow")
        sb.configure(command=txt.yview)
        sb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)

        txt.tag_configure("h1", font=("Segoe UI", 17, "bold"), foreground=C_ACCENT,
                          spacing1=4, spacing3=12)
        txt.tag_configure("h2", font=("Segoe UI", 11, "bold"), foreground="#ffffff",
                          spacing1=14, spacing3=5)
        txt.tag_configure("body", font=("Segoe UI", 10), foreground=C_TEXT,
                          lmargin1=10, lmargin2=10, spacing3=4)
        txt.tag_configure("bullet", font=("Segoe UI", 10), foreground=C_TEXT,
                          lmargin1=22, lmargin2=34, spacing3=4)
        txt.tag_configure("mono", font=("Consolas", 9), foreground=C_ACCENT,
                          background="#1b1f27", lmargin1=30, lmargin2=30, spacing3=2)
        txt.tag_configure("warn", font=("Segoe UI", 10), foreground=C_WARN,
                          lmargin1=10, lmargin2=10, spacing3=4)

        for tag, line in HELP_LINES:
            if tag == "bullet":
                txt.insert("end", "•  " + line + "\n", "bullet")
            else:
                txt.insert("end", line + "\n", tag)
        txt.configure(state="disabled")

        bar2 = ttk.Frame(win, style="Panel.TFrame")
        bar2.pack(fill="x", padx=10, pady=(0, 10))
        ttk.Button(bar2, text="Kapat", command=win.destroy).pack(side="right")
        win.bind("<Escape>", lambda e: win.destroy())

    def _apply_cfg(self):
        self.cfg["threshold_w"] = self._read_field(self.e_thresh, "threshold_w")
        self.cfg["low_limit_w"] = self._read_field(self.e_low, "low_limit_w")
        self.cfg["hold_sec"] = self._read_field(self.e_hold, "hold_sec")
        self.cfg["restore_sec"] = self._read_field(self.e_restore, "restore_sec")
        self.cfg["hysteresis_w"] = self._read_field(self.e_hyst, "hysteresis_w")
        self.cfg["baseline_w"] = self._read_field(self.e_base, "baseline_w")
        self.cfg["auto_limit"] = bool(self.var_auto.get())
        self._mark_profile(self._detect_profile())
        save_config(self.cfg)
        self._log("info", "Ayarlar kaydedildi: esik %.0f W, dusuk limit %.0f W, otomatik=%s"
                  % (self.cfg["threshold_w"], self.cfg["low_limit_w"], self.cfg["auto_limit"]))

        # salinim kontrolu
        low_total = (self.cfg["low_limit_w"] + (self.cfg["baseline_w"] or 0)
                     + 18.0)  # CPU icin kaba pay
        restore_at = self.cfg["threshold_w"] - self.cfg["hysteresis_w"]
        if self.cfg["auto_limit"] and low_total >= restore_at:
            self._log("warn", "UYARI: dusuk limit + CPU + taban (%.0f W) geri yukleme "
                              "esiginden (%.0f W) yuksek; limit acilip kapanabilir."
                      % (low_total, restore_at))

    def _manual_restore(self):
        self.guard.restore_original()
        self._log("info", "Elle geri yukleme istendi.")

    def _tick(self):
        snap = self.monitor.get_latest()
        if snap:
            self.card_vals["total"].configure(
                text="%d W" % snap["total"],
                fg=C_BAD if snap["total"] >= float(self.cfg["threshold_w"]) else C_ACCENT)
            gw = snap.get("gpu_w")
            cw = snap.get("cpu_w")
            self.card_vals["gpu"].configure(text=("%d W" % gw) if gw is not None else "--")
            self.card_vals["cpu"].configure(text=("%d W" % cw) if cw is not None else "--")
            g = snap.get("gpu") or {}
            self.card_vals["temp"].configure(
                text=("%d C" % g["temp_c"]) if g.get("temp_c") is not None else "--")
            self.card_vals["util"].configure(
                text=("%d%%" % g["util_pct"]) if g.get("util_pct") is not None else "--")
            self.card_vals["limit"].configure(
                text=("%d W" % g["limit_w"]) if g.get("limit_w") is not None else "--")

            # rozetler
            self.badge_admin.configure(
                text=("YONETICI" if self.admin else "YETKI YOK"),
                fg=(C_GOOD if self.admin else C_BAD))
            self.badge_lhm.configure(
                text=("LHM bagli" if snap.get("lhm") else "LHM yok"),
                fg=(C_GOOD if snap.get("lhm") else C_MUTED))
            st = snap.get("state", "normal")
            st_text = {"normal": "Normal", "limited": "LIMITLI",
                       "error": "HATA", "off": "KAPALI"}.get(st, st)
            st_color = {"normal": C_GOOD, "limited": C_WARN,
                        "error": C_BAD, "off": C_MUTED}.get(st, C_MUTED)
            self.badge_state.configure(text=st_text, fg=st_color)

            proc = snap.get("top_proc")
            info = "CPU kaynagi: %s" % snap.get("cpu_src", "?")
            if proc:
                info += "   |   GPU'yu en cok kullanan: %s (PID %d, ~%.0f%%)" % (
                    proc["name"], proc["pid"], proc.get("util") or 0)
            self.info.configure(text=info)

        self.chart.redraw()
        self.root.after(1000, self._tick)

    def _quit(self):
        try:
            if self.guard.state == "limited":
                self.guard.restore_original()
        except Exception:
            pass
        try:
            self.monitor.stop()
            self.cpu_reader.stop()
        except Exception:
            pass
        self.root.destroy()


# ---------------- selftest ----------------
def selftest():
    print("PowerGuard selftest")
    print("Yonetici:", is_admin())
    gpu = GpuReader()
    g = gpu.read()
    print("GPU:", json.dumps(g, ensure_ascii=False))
    cpu = CpuPowerReader()
    cpu.start()
    print("CPU gucu okunuyor (3 sn)...")
    time.sleep(3.5)
    print("CPU gucu:", cpu.value, "W  kaynak:", cpu.source)
    cpu.stop()
    lhm = LhmReader(DEFAULT_CONFIG["lhm_url"])
    lhm.poll(force=True)
    print("LHM:", lhm.available, "cpu:", lhm.cpu_w, "gpu:", lhm.gpu_w)
    if g:
        total = (g.get("gpu_w") or 0) + (cpu.value or 0) + DEFAULT_CONFIG["baseline_w"]
        print("Tahmini toplam: %.1f W" % total)
    tp = gpu.top_process()
    print("Top GPU surec:", tp)


def cli():
    """Kucuk komut satiri arayuzu (test / otomasyon icin)."""
    args = sys.argv[1:]
    gpu = GpuReader()

    if "--status" in args:
        g = gpu.read()
        cpu = CpuPowerReader()
        cpu.start()
        time.sleep(2.5)
        cpu_w = cpu.value
        cpu.stop()
        total = (g or {}).get("gpu_w") or 0.0
        total += (cpu_w or 0.0) + float(load_config().get("baseline_w", 45.0))
        print("Yonetici: %s" % is_admin())
        print("GPU: %s" % json.dumps(g, ensure_ascii=False))
        print("CPU gucu: %s W" % (("%.1f" % cpu_w) if cpu_w is not None else "?"))
        print("Tahmini toplam: %.1f W" % total)
        return 0

    if "--set-limit" in args:
        i = args.index("--set-limit")
        try:
            watts = float(args[i + 1])
        except Exception:
            print("Kullanim: --set-limit <watt>")
            return 2
        ok, out = gpu.set_power_limit(watts)
        print(("OK  " if ok else "HATA ") + (out or ""))
        return 0 if ok else 1

    if "--restore-limit" in args:
        g = gpu.read()
        if not g:
            print("GPU okunamadi.")
            return 1
        watts = g.get("default_limit_w") or g.get("max_limit_w")
        ok, out = gpu.set_power_limit(watts)
        print(("OK  " if ok else "HATA ") + (out or ""))
        return 0 if ok else 1

    return None


def main():
    if "--selftest" in sys.argv[1:]:
        selftest()
        return
    rc = cli()
    if rc is not None:
        sys.exit(rc)
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    app = App(root)
    root.protocol("WM_DELETE_WINDOW", app._quit)
    root.mainloop()


if __name__ == "__main__":
    main()
