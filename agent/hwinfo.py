"""
Hardware sensors for the InfraPulse agent: CPU temperature and GPUs
(NVIDIA, AMD, Intel) on Linux and Windows.

Everything is best effort: a sensor that doesn't exist gives None, never an
error. Nothing here needs extra packages.

Each GPU also carries "engines": {name: busy %} for the engines that GPU has,
e.g. 3D, Copy, Video Decode, Video Encode, Video Processing, Compute (Windows,
every vendor: the same list Task Manager shows), Graphics / Compute, Memory
controller, Video Encode / Decode (NVIDIA), Graphics and Memory controller
(AMD on Linux), Render/3D, Blitter, Video, Video Enhance, Compute (Intel on
Linux with intel_gpu_top). Different GPUs have different engines, so the
dashboard lists whatever arrives.

  Linux    CPU temperature  psutil / /sys/class/thermal (Intel coretemp, AMD
                            k10temp/zenpower, ARM, ACPI)
           GPUs             /sys/class/drm (AMD: load, VRAM, temperature, power,
                            clock; Intel: clock, temperature, load via
                            intel_gpu_top when present); NVIDIA via NVML
                            (pynvml) or nvidia-smi
  Windows  CPU temperature  "Thermal Zone Information" performance counters
           GPUs             DXGI (names, memory sizes), "GPU Engine" / "GPU
                            Adapter Memory" counters (the numbers Task Manager
                            shows), D3DKMT adapter performance data
                            (temperature); NVIDIA via NVML or nvidia-smi
"""
import glob
import logging
import os
import re
import shutil
import subprocess
import sys
import time

log = logging.getLogger("agent")
IS_WIN = sys.platform == "win32"
VENDORS = {0x10DE: "nvidia", 0x1002: "amd", 0x1022: "amd", 0x8086: "intel"}
SYS = "/sys"                                       # tests point this at a fake tree
_NO_WINDOW = 0x08000000 if IS_WIN else 0          # don't flash a console from the windowed app


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return None


def _num(value, scale=1.0):
    try:
        return float(value) / scale
    except (TypeError, ValueError):
        return None


def _plausible(t):
    return t is not None and 0 < t < 125


# ── CPU temperature ──────────────────────────────────────────────────────────

_LINUX_CPU_SENSORS = ("coretemp", "k10temp", "zenpower", "cpu_thermal", "cpu-thermal", "soc_thermal",
                      "x86_pkg_temp", "acpitz")
_PREFERRED_LABELS = ("package id", "tctl", "tdie", "cpu")


def cpu_temperature():
    """CPU temperature in °C, or None when this machine doesn't expose one."""
    try:
        return _win_cpu_temp() if IS_WIN else _linux_cpu_temp()
    except Exception as e:  # never let a sensor break reporting
        log.debug("CPU temperature: %s", e)
        return None


def _linux_cpu_temp():
    try:
        import psutil
        temps = psutil.sensors_temperatures() or {}
    except (ImportError, AttributeError, OSError):
        temps = {}
    for name in _LINUX_CPU_SENSORS:
        entries = [t for t in temps.get(name, []) if _plausible(t.current)]
        if not entries:
            continue
        for want in _PREFERRED_LABELS:
            for t in entries:
                if (t.label or "").lower().startswith(want):
                    return round(t.current, 1)
        return round(max(t.current for t in entries), 1)
    for zone in sorted(glob.glob(SYS + "/class/thermal/thermal_zone*")):
        if (_read(zone + "/type") or "").lower() in _LINUX_CPU_SENSORS:
            t = _num(_read(zone + "/temp"), 1000)
            if _plausible(t):
                return round(t, 1)
    return None


def _win_cpu_temp():
    vals = _pdh().read()
    zones = vals.get("zone_hp") or {}
    kelvins = [v / 10 for v in zones.values() if v] or [v for v in (vals.get("zone") or {}).values() if v]
    temps = [k - 273.15 for k in kelvins if _plausible(k - 273.15)]
    return round(max(temps), 1) if temps else None


# ── Windows performance counters (no admin needed) ───────────────────────────

class _Pdh:
    """Wildcard performance counters → {key: {instance: value}}."""
    FMT = 0x00000200 | 0x00008000           # PDH_FMT_DOUBLE | PDH_FMT_NOCAP100
    MORE_DATA = 0x800007D2

    def __init__(self, paths):
        import ctypes
        self.c = ctypes
        self.pdh = ctypes.WinDLL("pdh")
        for fn in ("PdhOpenQueryW", "PdhAddEnglishCounterW", "PdhCollectQueryData", "PdhGetFormattedCounterArrayW"):
            getattr(self.pdh, fn).restype = ctypes.c_ulong       # PDH status codes are unsigned
        self.q = ctypes.c_void_p()
        if self.pdh.PdhOpenQueryW(None, None, ctypes.byref(self.q)):
            raise OSError("PdhOpenQuery failed")
        self.counters = {}
        for key, path in paths.items():
            h = ctypes.c_void_p()
            if self.pdh.PdhAddEnglishCounterW(self.q, ctypes.c_wchar_p(path), None, ctypes.byref(h)) == 0:
                self.counters[key] = h

        class Val(ctypes.Structure):
            _fields_ = [("CStatus", ctypes.c_ulong), ("doubleValue", ctypes.c_double)]

        class Item(ctypes.Structure):
            _fields_ = [("szName", ctypes.c_wchar_p), ("FmtValue", Val)]
        self.Item = Item
        self.pdh.PdhCollectQueryData(self.q)      # rates (GPU load) need two samples
        self._cache, self._at = {}, 0.0

    def read(self):
        if time.monotonic() - self._at < 1.0:       # CPU temp and GPUs read in the same report
            return self._cache
        c = self.c
        out = {}
        if self.pdh.PdhCollectQueryData(self.q) == 0:
            for key, h in self.counters.items():
                size, count = c.c_ulong(0), c.c_ulong(0)
                if self.pdh.PdhGetFormattedCounterArrayW(h, self.FMT, c.byref(size), c.byref(count), None) != self.MORE_DATA:
                    out[key] = {}
                    continue
                buf = (c.c_byte * size.value)()
                if self.pdh.PdhGetFormattedCounterArrayW(h, self.FMT, c.byref(size), c.byref(count), buf):
                    out[key] = {}
                    continue
                items = c.cast(buf, c.POINTER(self.Item))
                vals = {}
                for i in range(count.value):
                    if items[i].FmtValue.CStatus in (0, 1):     # valid / new data
                        name = items[i].szName or ""
                        vals[name] = vals.get(name, 0.0) + items[i].FmtValue.doubleValue
                out[key] = vals
        self._cache, self._at = out, time.monotonic()
        return out


_PDH = None


def _pdh():
    global _PDH
    if _PDH is None:
        _PDH = _Pdh({
            "zone_hp": r"\Thermal Zone Information(*)\High Precision Temperature",   # tenths of kelvin
            "zone": r"\Thermal Zone Information(*)\Temperature",                     # kelvin
            "engine": r"\GPU Engine(*)\Utilization Percentage",
            "dedicated": r"\GPU Adapter Memory(*)\Dedicated Usage",
            "shared": r"\GPU Adapter Memory(*)\Shared Usage",
        })
    return _PDH


# ── GPUs ─────────────────────────────────────────────────────────────────────

def gpus():
    """Every GPU found, as dicts the dashboard understands (see the README)."""
    try:
        found = _win_gpus() if IS_WIN else _linux_gpus()
    except Exception as e:  # never let a sensor break reporting
        log.debug("GPU detection: %s", e)
        found = []
    for i, g in enumerate(found):
        g["index"] = i
        total, used = g.get("mem_total_mb"), g.get("mem_used_mb")
        if total and used is not None and g.get("mem_percent") is None:
            g["mem_percent"] = round(used / total * 100, 1)
    return found


_ENGINE_NAMES = {
    "3d": "3D", "render3d": "3D", "render": "3D", "graphics": "Graphics", "copy": "Copy", "blitter": "Copy (blitter)",
    "videodecode": "Video Decode", "videoencode": "Video Encode", "videoprocessing": "Video Processing",
    "video": "Video", "videoenhance": "Video Enhance", "videocodec": "Video Codec", "compute": "Compute", "cuda": "CUDA",
    "security": "Security", "legacyoverlay": "Overlay", "vr": "VR", "highpriority3d": "High Priority 3D",
    "highprioritycompute": "High Priority Compute", "jpeg": "JPEG", "ofa": "Optical Flow", "timer": "Timer",
}


def engine_name(raw):
    """'VideoDecode' / 'Compute_1' / 'Render/3D/0' → 'Video Decode' / 'Compute 1' / '3D'."""
    raw = (raw or "").strip()
    m = re.match(r"^(.*?)(?:[_/ ](\d+))?$", raw)
    base, idx = (m.group(1), m.group(2)) if m else (raw, None)
    key = re.sub(r"[^a-z0-9]", "", base.lower())
    name = _ENGINE_NAMES.get(key) or re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base).replace("_", " ").replace("/", " ").strip() or raw
    return f"{name} {idx}" if idx and idx != "0" else name


def _add_engine(engines, raw, value):
    """Engines with the same name (several of one kind) show the busiest, like Task Manager."""
    if value is None or not (raw or "").strip():
        return
    name = engine_name(raw)
    engines[name] = round(min(100.0, max(engines.get(name, 0.0), float(value))), 1)


def _try(fn, *args):
    try:
        return fn(*args)
    except Exception:
        return None


def _gpu(name, kind, **kw):
    g = {"name": name, "type": kind, "index": 0, "gpu_percent": None, "temp_c": None,
         "mem_used_mb": None, "mem_total_mb": None, "mem_percent": None}
    g.update({k: v for k, v in kw.items() if v is not None})
    return g


# NVIDIA: NVML if the Python binding is installed, else nvidia-smi (ships with the driver).

def _nvidia():
    try:
        import pynvml
        pynvml.nvmlInit()
        out = []
        for i in range(pynvml.nvmlDeviceGetCount()):
            h = pynvml.nvmlDeviceGetHandleByIndex(i)
            name = pynvml.nvmlDeviceGetName(h)
            util = pynvml.nvmlDeviceGetUtilizationRates(h)
            mem = pynvml.nvmlDeviceGetMemoryInfo(h)
            g = _gpu(name.decode() if isinstance(name, bytes) else name, "nvidia",
                     gpu_percent=util.gpu, temp_c=pynvml.nvmlDeviceGetTemperature(h, 0),
                     mem_used_mb=mem.used // 1024 ** 2, mem_total_mb=mem.total // 1024 ** 2)
            try:
                g["power_w"] = round(pynvml.nvmlDeviceGetPowerUsage(h) / 1000, 1)
                g["freq_mhz"] = pynvml.nvmlDeviceGetClockInfo(h, 0)
            except pynvml.NVMLError:
                pass
            # Each engine on its own: a call this GPU or driver doesn't support is simply left out.
            eng = {"Graphics / Compute": float(util.gpu), "Memory controller": float(util.memory)}
            for label, fn in (("Video Encode", "nvmlDeviceGetEncoderUtilization"), ("Video Decode", "nvmlDeviceGetDecoderUtilization"),
                              ("JPEG", "nvmlDeviceGetJpgUtilization"), ("Optical Flow", "nvmlDeviceGetOfaUtilization")):
                r = _try(getattr(pynvml, fn, None), h) if hasattr(pynvml, fn) else None
                if r is not None:
                    _add_engine(eng, label, r[0] if isinstance(r, (list, tuple)) else getattr(r, "util", None))
            g["engines"] = eng
            pl = _try(pynvml.nvmlDeviceGetEnforcedPowerLimit, h)
            ps = _try(pynvml.nvmlDeviceGetPerformanceState, h)
            es = _try(pynvml.nvmlDeviceGetEncoderStats, h)
            tx, rx = _try(pynvml.nvmlDeviceGetPcieThroughput, h, 0), _try(pynvml.nvmlDeviceGetPcieThroughput, h, 1)
            g.update({k: v for k, v in {
                "fan_percent": _try(pynvml.nvmlDeviceGetFanSpeed, h),
                "power_limit_w": round(pl / 1000, 1) if pl else None,
                "mem_clock_mhz": _try(pynvml.nvmlDeviceGetClockInfo, h, 2),
                "video_clock_mhz": _try(pynvml.nvmlDeviceGetClockInfo, h, 3),
                "pstate": f"P{ps}" if ps is not None else None,
                "encoder_sessions": int(es[0]) if es else None,
                "pcie_tx_kbs": tx, "pcie_rx_kbs": rx,
            }.items() if v is not None})
            out.append(g)
        return out
    except Exception:
        pass
    smi = shutil.which("nvidia-smi")
    if not smi and IS_WIN:
        smi = next((p for p in (os.path.expandvars(r"%SystemRoot%\System32\nvidia-smi.exe"),
                                os.path.expandvars(r"%ProgramFiles%\NVIDIA Corporation\NVSMI\nvidia-smi.exe"))
                    if os.path.exists(p)), None)
    if not smi:
        return []
    try:
        r = subprocess.run([smi, "--query-gpu=name,temperature.gpu,utilization.gpu,memory.used,memory.total,"
                                 "power.draw,clocks.gr", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=8, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in r.stdout.splitlines():
        f = [x.strip() for x in line.split(",")]
        if len(f) < 7:
            continue
        out.append(_gpu(f[0], "nvidia", temp_c=_num(f[1]), gpu_percent=_num(f[2]), mem_used_mb=_num(f[3]),
                        mem_total_mb=_num(f[4]), power_w=_num(f[5]), freq_mhz=_num(f[6])))
    for g, extra in zip(out, _nvidia_smi_extra(smi)):
        eng = {"Graphics / Compute": g["gpu_percent"]} if g.get("gpu_percent") is not None else {}
        for label in ("Memory controller", "Video Encode", "Video Decode"):
            _add_engine(eng, label, extra.pop(label, None))
        g["engines"] = eng
        g.update({k: v for k, v in extra.items() if v is not None})
    return out


# Newer fields; older drivers reject a field they don't know, so fall back to a shorter list.
_SMI_EXTRA = [("utilization.memory", "Memory controller"), ("utilization.encoder", "Video Encode"),
              ("utilization.decoder", "Video Decode"), ("fan.speed", "fan_percent"), ("power.limit", "power_limit_w"),
              ("clocks.mem", "mem_clock_mhz"), ("clocks.video", "video_clock_mhz"), ("pstate", "pstate"),
              ("encoder.stats.sessionCount", "encoder_sessions")]


def _nvidia_smi_extra(smi):
    for fields in (_SMI_EXTRA, [f for f in _SMI_EXTRA if f[0] in ("utilization.memory", "fan.speed", "power.limit", "clocks.mem", "pstate")]):
        try:
            r = subprocess.run([smi, "--query-gpu=" + ",".join(f for f, _ in fields), "--format=csv,noheader,nounits"],
                               capture_output=True, text=True, timeout=8, creationflags=_NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            return []
        if r.returncode != 0:
            continue
        rows = []
        for line in r.stdout.splitlines():
            vals = [x.strip() for x in line.split(",")]
            if len(vals) != len(fields):
                continue
            row = {key: (v if key == "pstate" and v.startswith("P") else _num(v)) for (_, key), v in zip(fields, vals)}
            if row.get("encoder_sessions") is not None:
                row["encoder_sessions"] = int(row["encoder_sessions"])
            rows.append(row)
        return rows
    return []


# Linux: /sys/class/drm

def _linux_gpus():
    out, seen, nvidia_cards = [], set(), 0
    for card in sorted(glob.glob(SYS + "/class/drm/card[0-9]*")):
        if "-" in os.path.basename(card):                 # connectors (card0-HDMI-A-1)
            continue
        dev = os.path.realpath(card + "/device")
        if dev in seen:
            continue
        seen.add(dev)
        kind = VENDORS.get(int(_read(dev + "/vendor") or "0", 16))
        if kind == "nvidia":
            nvidia_cards += 1
            continue                                      # NVML / nvidia-smi below
        if not kind:
            continue
        name = _linux_pci_name(dev, kind)
        hwmon = (glob.glob(dev + "/hwmon/hwmon*") or [None])[0]
        temp = _num(_read(hwmon + "/temp1_input"), 1000) if hwmon else None
        if kind == "amd":
            power = _num(_read(hwmon + "/power1_average"), 1e6) if hwmon else None
            if power is None and hwmon:
                power = _num(_read(hwmon + "/power1_input"), 1e6)
            busy, mem_busy = _num(_read(dev + "/gpu_busy_percent")), _num(_read(dev + "/mem_busy_percent"))
            eng = {}
            _add_engine(eng, "Graphics", busy)
            _add_engine(eng, "Memory controller", mem_busy)
            cap = _num(_read(hwmon + "/power1_cap"), 1e6) if hwmon else None
            temps = _amd_temps(hwmon) if hwmon else {}
            out.append(_gpu(name, "amd", temp_c=temp if _plausible(temp) else None,
                            gpu_percent=busy,
                            mem_used_mb=_num(_read(dev + "/mem_info_vram_used"), 1024 ** 2),
                            mem_total_mb=_num(_read(dev + "/mem_info_vram_total"), 1024 ** 2),
                            power_w=round(power, 1) if power else None, freq_mhz=_amd_sclk(dev),
                            engines=eng or None, power_limit_w=round(cap, 1) if cap else None,
                            mem_clock_mhz=_amd_sclk(dev, "pp_dpm_mclk"),
                            fan_rpm=_num(_read(hwmon + "/fan1_input")) if hwmon else None,
                            junction_temp_c=temps.get("junction"), mem_temp_c=temps.get("mem"),
                            shared_used_mb=_num(_read(dev + "/mem_info_gtt_used"), 1024 ** 2),
                            shared_total_mb=_num(_read(dev + "/mem_info_gtt_total"), 1024 ** 2)))
        else:                                             # intel (i915 or xe)
            freq = (_num(_read(card + "/gt_act_freq_mhz"))
                    or _num(_read(card + "/device/tile0/gt0/freq0/act_freq")))
            g = _gpu(name, "intel", temp_c=temp if _plausible(temp) else None, freq_actual_mhz=freq)
            stats = _intel_gpu_top()
            if stats:
                g.update(stats)
            out.append(g)
    if nvidia_cards or shutil.which("nvidia-smi"):
        out = _nvidia() + out
    return out


def _linux_pci_name(dev, kind):
    slot = os.path.basename(dev)
    if shutil.which("lspci"):
        try:
            line = subprocess.run(["lspci", "-s", slot], capture_output=True, text=True, timeout=5).stdout.strip()
            if ": " in line:
                return line.split(": ", 1)[1]
        except (OSError, subprocess.SubprocessError):
            pass
    device = (_read(dev + "/device") or "").replace("0x", "")
    return f"{kind.upper() if kind == 'amd' else kind.title()} GPU {device}".strip()


def _amd_temps(hwmon):
    """{'edge' | 'junction' | 'mem': °C} from the labelled amdgpu sensors."""
    out = {}
    for lbl in glob.glob(hwmon + "/temp*_label"):
        t = _num(_read(lbl.replace("_label", "_input")), 1000)
        if _plausible(t):
            out[(_read(lbl) or "").lower()] = round(t, 1)
    return out


def _amd_sclk(dev, file="pp_dpm_sclk"):
    for line in (_read(dev + "/" + file) or "").splitlines():
        if line.strip().endswith("*"):
            m = re.search(r"(\d+)\s*Mhz", line, re.I)
            if m:
                return float(m.group(1))
    return None


def _intel_gpu_top():
    """Load breakdown from intel_gpu_top (needs root; the Linux service runs as root)."""
    if not shutil.which("intel_gpu_top"):
        return None
    try:
        import json
        cmd = ["intel_gpu_top", "-l", "1", "-J"]
        if shutil.which("timeout"):
            cmd = ["timeout", "2"] + cmd
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
        start, end = out.find("{"), out.rfind("}")
        if start < 0 or end < 0:
            return None
        text = out[start:end + 1]
        if text.count("{") > 1 and not text.lstrip().startswith("["):
            text = "[" + text + "]"
        data = json.loads(text)
        sample = data[-1] if isinstance(data, list) else data
        eng = sample.get("engines", {})

        def busy(prefix):
            return round(max([v.get("busy", 0) for k, v in eng.items() if k.lower().startswith(prefix)] or [0]), 1)
        render, video, compute = busy("render"), busy("video"), busy("compute")
        engines = {}
        for k, v in eng.items():
            _add_engine(engines, k, v.get("busy"))
        return {"engines": engines,"gpu_percent": round(max(render, video, compute, busy("blitter"), busy("videoenhance")), 1),
                "render_3d_percent": render, "video_percent": video, "compute_percent": compute,
                "rc6_idle_percent": round(sample.get("rc6", {}).get("value", 0), 1),
                "freq_actual_mhz": round(sample.get("frequency", {}).get("actual", 0), 0),
                "freq_requested_mhz": round(sample.get("frequency", {}).get("requested", 0), 0),
                "power_gpu_w": round(sample.get("power", {}).get("GPU", 0), 2),
                "power_package_w": round(sample.get("power", {}).get("Package", 0), 2)}
    except Exception as e:
        log.debug("intel_gpu_top: %s", e)
        return None


# Windows: DXGI + performance counters + D3DKMT

_ADAPTERS, _ADAPTERS_AT = None, 0.0


def _win_adapters():
    """[{name, vendor, luid, dedicated_mb, shared_mb}] for real (non-software) adapters; cached 10 min."""
    global _ADAPTERS, _ADAPTERS_AT
    if _ADAPTERS is not None and time.monotonic() - _ADAPTERS_AT < 600:
        return _ADAPTERS
    import ctypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort),
                    ("Data4", ctypes.c_ubyte * 8)]

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", ctypes.c_ulong), ("HighPart", ctypes.c_long)]

    class Desc1(ctypes.Structure):
        _fields_ = [("Description", ctypes.c_wchar * 128), ("VendorId", ctypes.c_uint), ("DeviceId", ctypes.c_uint),
                    ("SubSysId", ctypes.c_uint), ("Revision", ctypes.c_uint),
                    ("DedicatedVideoMemory", ctypes.c_size_t), ("DedicatedSystemMemory", ctypes.c_size_t),
                    ("SharedSystemMemory", ctypes.c_size_t), ("AdapterLuid", LUID), ("Flags", ctypes.c_uint)]

    def method(obj, index, *argtypes):
        vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(vtbl[index])

    iid = GUID(0x770AAE78, 0xF26F, 0x4DBA, (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87))
    factory = ctypes.c_void_p()
    if ctypes.windll.dxgi.CreateDXGIFactory1(ctypes.byref(iid), ctypes.byref(factory)) != 0:
        return []
    found = []
    try:
        i = 0
        while True:
            adapter = ctypes.c_void_p()
            if method(factory, 12, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))(factory, i, ctypes.byref(adapter)) != 0:
                break                                       # DXGI_ERROR_NOT_FOUND: no more adapters
            i += 1
            d = Desc1()
            ok = method(adapter, 10, ctypes.POINTER(Desc1))(adapter, ctypes.byref(d)) == 0
            method(adapter, 2)(adapter)                     # Release
            if not ok or d.Flags & 2 or d.VendorId == 0x1414:   # software / Microsoft Basic Render
                continue
            found.append({"name": d.Description.strip(), "vendor": VENDORS.get(d.VendorId, "other"),
                          "luid": f"0x{d.AdapterLuid.HighPart & 0xFFFFFFFF:08x}_0x{d.AdapterLuid.LowPart:08x}",
                          "luid_parts": (d.AdapterLuid.LowPart, d.AdapterLuid.HighPart),
                          "dedicated_mb": d.DedicatedVideoMemory / 1024 ** 2,
                          "shared_mb": d.SharedSystemMemory / 1024 ** 2})
    finally:
        method(factory, 2)(factory)
    _ADAPTERS, _ADAPTERS_AT = found, time.monotonic()
    return found


def _win_gpu_temp(luid_parts):
    """GPU temperature from the driver (what Task Manager shows), or None."""
    import ctypes

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", ctypes.c_ulong), ("HighPart", ctypes.c_long)]

    class OpenFromLuid(ctypes.Structure):
        _fields_ = [("AdapterLuid", LUID), ("hAdapter", ctypes.c_uint)]

    class PerfData(ctypes.Structure):
        _fields_ = [("PhysicalAdapterIndex", ctypes.c_uint), ("MemoryFrequency", ctypes.c_ulonglong),
                    ("MaxMemoryFrequency", ctypes.c_ulonglong), ("MaxMemoryFrequencyOC", ctypes.c_ulonglong),
                    ("MemoryBandwidth", ctypes.c_ulonglong), ("PCIEBandwidth", ctypes.c_ulonglong),
                    ("FanRPM", ctypes.c_ulong), ("Power", ctypes.c_ulong), ("Temperature", ctypes.c_ulong),
                    ("PowerStateOverride", ctypes.c_ubyte)]

    class Query(ctypes.Structure):
        _fields_ = [("hAdapter", ctypes.c_uint), ("Type", ctypes.c_int), ("pPrivateDriverData", ctypes.c_void_p),
                    ("PrivateDriverDataSize", ctypes.c_uint)]

    gdi = ctypes.windll.gdi32
    op = OpenFromLuid(LUID(*luid_parts), 0)
    if gdi.D3DKMTOpenAdapterFromLuid(ctypes.byref(op)) != 0:
        return None
    try:
        perf = PerfData(PhysicalAdapterIndex=0)
        q = Query(op.hAdapter, 62, ctypes.cast(ctypes.byref(perf), ctypes.c_void_p), ctypes.sizeof(perf))  # ADAPTERPERFDATA
        if gdi.D3DKMTQueryAdapterInfo(ctypes.byref(q)) != 0:
            return None
        t = perf.Temperature / 10                                 # deci-°C
        return round(t, 1) if _plausible(t) else None
    finally:
        gdi.D3DKMTCloseAdapter(ctypes.byref(ctypes.c_uint(op.hAdapter)))


_LUID_RE = re.compile(r"luid_(0x[0-9a-f]+_0x[0-9a-f]+)", re.I)
_ENGTYPE_RE = re.compile(r"engtype_(.*)$", re.I)


def _win_gpus():
    adapters = _win_adapters()
    if not adapters:
        return []
    vals = _pdh().read()
    # Load: per adapter, sum each engine type over processes; the busiest type is the load (as Task Manager).
    per_type: dict = {}
    for inst, v in (vals.get("engine") or {}).items():
        m, e = _LUID_RE.search(inst), _ENGTYPE_RE.search(inst)
        if m and e:
            key = (m.group(1).lower(), e.group(1))
            per_type[key] = per_type.get(key, 0.0) + v
    mem: dict = {}
    for kind in ("dedicated", "shared"):
        for inst, v in (vals.get(kind) or {}).items():
            m = _LUID_RE.search(inst)
            if m:
                mem.setdefault(m.group(1).lower(), {}).setdefault(kind, 0.0)
                mem[m.group(1).lower()][kind] += v
    nv = iter(_nvidia()) if any(a["vendor"] == "nvidia" for a in adapters) else iter(())
    out = []
    for a in adapters:
        loads = [v for (luid, _), v in per_type.items() if luid == a["luid"]]
        discrete = a["dedicated_mb"] >= 256
        used_b = mem.get(a["luid"], {}).get("dedicated" if discrete else "shared")
        try:
            temp = _win_gpu_temp(a["luid_parts"])
        except Exception:
            temp = None
        engines = {}
        for (luid, etype), v in sorted(per_type.items()):
            if luid == a["luid"]:
                _add_engine(engines, etype, v)
        shared_b = mem.get(a["luid"], {}).get("shared")
        g = _gpu(a["name"], a["vendor"] if a["vendor"] != "other" else "gpu",
                 gpu_percent=round(min(100.0, max(loads)), 1) if loads else 0.0, temp_c=temp,
                 mem_used_mb=round(used_b / 1024 ** 2) if used_b is not None else None,
                 mem_total_mb=round(a["dedicated_mb"] if discrete else a["shared_mb"]) or None,
                 engines=engines or None,
                 shared_used_mb=round(shared_b / 1024 ** 2) if discrete and shared_b is not None else None,
                 shared_total_mb=round(a["shared_mb"]) if discrete else None)
        if a["vendor"] == "nvidia":                    # NVIDIA's own numbers are more complete
            extra = next(nv, None)
            if extra:
                nv_eng = extra.pop("engines", None) or {}
                g.update({k: v for k, v in extra.items() if v is not None and k not in ("name", "index")})
                # Windows already lists every engine (3D, Copy, Video Decode ...); add only what it lacks.
                for k, v in nv_eng.items():
                    if k != "Graphics / Compute" or not engines:
                        g.setdefault("engines", {}).setdefault(k, v)
        out.append(g)
    return out


def summary():
    """One line for the startup log."""
    found = gpus()
    t = cpu_temperature()
    names = ", ".join(f"{g['name']} ({g['type']})" for g in found) or "none found"
    return f"GPUs: {names}  |  CPU temperature: {f'{t:.0f}°C' if t is not None else 'not available'}"


if __name__ == "__main__":                              # python hwinfo.py → print what this machine reports
    import json
    logging.basicConfig(level=logging.DEBUG)
    cpu_temperature(), gpus()
    time.sleep(1.5)                                     # GPU load needs two samples
    print(json.dumps({"cpu_temp": cpu_temperature(), "gpus": gpus()}, indent=2, default=str))
