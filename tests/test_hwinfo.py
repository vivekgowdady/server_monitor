"""agent/hwinfo.py on Linux: AMD / Intel GPUs and CPU temperature from a fake /sys tree."""
import pathlib
import sys
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "agent"))
import hwinfo  # noqa: E402


def _write(root, rel, text):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def _fake_sys(tmp_path, monkeypatch):
    amd = "class/drm/card1/device"
    _write(tmp_path, f"{amd}/vendor", "0x1002\n")
    _write(tmp_path, f"{amd}/device", "0x73bf\n")
    _write(tmp_path, f"{amd}/gpu_busy_percent", "37\n")
    _write(tmp_path, f"{amd}/mem_info_vram_used", str(2 * 1024 ** 3))
    _write(tmp_path, f"{amd}/mem_info_vram_total", str(8 * 1024 ** 3))
    _write(tmp_path, f"{amd}/hwmon/hwmon3/temp1_input", "61000\n")
    _write(tmp_path, f"{amd}/hwmon/hwmon3/power1_average", "45500000\n")
    _write(tmp_path, f"{amd}/pp_dpm_sclk", "0: 500Mhz\n1: 2100Mhz *\n")
    intel = "class/drm/card0"
    _write(tmp_path, f"{intel}/device/vendor", "0x8086\n")
    _write(tmp_path, f"{intel}/device/device", "0x9a49\n")
    _write(tmp_path, f"{intel}/gt_act_freq_mhz", "1300\n")
    _write(tmp_path, "class/drm/card0-HDMI-A-1/status", "connected\n")       # a connector, not a GPU
    _write(tmp_path, "class/thermal/thermal_zone0/type", "x86_pkg_temp\n")
    _write(tmp_path, "class/thermal/thermal_zone0/temp", "52000\n")
    monkeypatch.setattr(hwinfo, "SYS", str(tmp_path))
    monkeypatch.setattr(hwinfo, "IS_WIN", False)
    monkeypatch.setattr(hwinfo.shutil, "which", lambda name: None)          # no lspci / nvidia-smi / intel_gpu_top


def test_amd_and_intel_gpus(tmp_path, monkeypatch):
    _fake_sys(tmp_path, monkeypatch)
    g = {x["type"]: x for x in hwinfo.gpus()}
    assert set(g) == {"amd", "intel"}
    amd = g["amd"]
    assert (amd["gpu_percent"], amd["temp_c"], amd["mem_used_mb"], amd["mem_total_mb"]) == (37, 61, 2048, 8192)
    assert amd["mem_percent"] == 25.0 and amd["power_w"] == 45.5 and amd["freq_mhz"] == 2100
    intel = g["intel"]
    assert intel["freq_actual_mhz"] == 1300 and intel["temp_c"] is None and "73bf" in amd["name"]
    assert sorted(x["index"] for x in g.values()) == [0, 1]


def test_cpu_temperature_sources(tmp_path, monkeypatch):
    _fake_sys(tmp_path, monkeypatch)
    import psutil
    t = lambda label, cur: SimpleNamespace(label=label, current=cur)  # noqa: E731
    monkeypatch.setattr(psutil, "sensors_temperatures", lambda: {"k10temp": [t("Tccd1", 70), t("Tctl", 64.5)]}, raising=False)
    assert hwinfo.cpu_temperature() == 64.5                                  # AMD: Tctl preferred
    monkeypatch.setattr(psutil, "sensors_temperatures", lambda: {"coretemp": [t("Core 0", 50), t("Package id 0", 55)]}, raising=False)
    assert hwinfo.cpu_temperature() == 55                                    # Intel: package
    monkeypatch.setattr(psutil, "sensors_temperatures", lambda: {}, raising=False)
    assert hwinfo.cpu_temperature() == 52                                    # thermal zone fallback


def test_broken_sensors_never_raise(monkeypatch):
    monkeypatch.setattr(hwinfo, "IS_WIN", False)
    monkeypatch.setattr(hwinfo, "_linux_gpus", lambda: 1 / 0)
    assert hwinfo.gpus() == []
