"""agent/inventory.py: virtualization detection, ports, background collection."""
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "agent"))
import inventory  # noqa: E402


def test_virtualization_hints():
    assert inventory._virt_from_text("VMware, Inc.", "VMware Virtual Platform") == "VMware"
    assert inventory._virt_from_text("Microsoft Corporation", "Virtual Machine") == "Hyper-V"
    assert inventory._virt_from_text("QEMU", "Standard PC (Q35 + ICH9, 2009)") == "QEMU/KVM"
    assert inventory._virt_from_text("Amazon EC2", "t3.micro") == "AWS EC2"
    assert inventory._virt_from_text("Dell Inc.", "PowerEdge R740") is None


def test_listening_ports_shape():
    ports = inventory.listening_ports()
    assert isinstance(ports, list)
    for p in ports[:5]:
        assert {"address", "port", "process", "all_interfaces", "risky"} <= set(p)


def test_collect_runs_in_background(monkeypatch):
    monkeypatch.setattr(inventory, "snapshot", lambda: {"collected_at": "now", "cpu": {"threads": 4}})
    monkeypatch.setattr(inventory, "FIM_ON", False)
    monkeypatch.setattr(inventory, "FLOWS_ON", False)
    inventory._state.update(t=0.0, ready=None, running=False)
    assert inventory.collect() == {}                      # started, not finished yet
    for _ in range(50):
        out = inventory.collect()
        if out:
            break
        time.sleep(0.02)
    assert out == {"inventory_info": {"collected_at": "now", "cpu": {"threads": 4}}}
    assert inventory.collect() == {}                      # not again until INTERVAL passes


def test_fim_sends_only_on_change(monkeypatch, tmp_path):
    f = tmp_path / "sudoers"
    f.write_text("root ALL=(ALL) ALL" + chr(10))
    monkeypatch.setattr(inventory, "FIM_ON", True)
    monkeypatch.setattr(inventory, "FIM_INTERVAL", 0)
    monkeypatch.setattr(inventory, "fim_paths", lambda: [str(f)])
    inventory._fim.update(checked=0.0, sent=0.0, digest="")
    first = inventory.fim_collect()["fim_info"]["files"][str(f)]
    assert len(first) == 5 and len(first[0]) == 64 and first[1] == f.stat().st_size
    assert inventory.fim_collect() == {}                  # unchanged: nothing sent
    f.write_text("root ALL=(ALL) ALL" + chr(10) + "evil ALL=(ALL) NOPASSWD: ALL" + chr(10))
    assert inventory.fim_collect()["fim_info"]["files"][str(f)][0] != first[0]
    assert "evil" not in str(inventory.fim_collect())     # contents are never sent


def test_parse_hotfixes():
    out = "HotFixID\nKB5044281\r\nKB5043050  \nkb5044281\nnot-a-kb\nKB12\n"
    assert inventory.parse_hotfixes(out) == ["KB5043050", "KB5044281"]
    assert inventory.parse_hotfixes("") == []


def test_windows_product_names():
    wp = inventory.windows_product
    assert wp({"ProductName": "Windows Server 2022 Datacenter", "CurrentBuild": "20348", "DisplayVersion": "21H2"}) \
        == "Windows Server 2022 Datacenter"
    assert wp({"ProductName": "Windows 10 Pro", "CurrentBuild": "22631", "DisplayVersion": "23H2"}) == "Windows 11 23H2"
    assert wp({"ProductName": "Windows 10 Enterprise", "CurrentBuild": "19045", "DisplayVersion": "22H2"}) == "Windows 10 22H2"
    assert wp({"ProductName": "Windows 10 Enterprise LTSC 2019", "CurrentBuild": "17763", "ReleaseId": "1809"}) == "Windows 10 1809"


def test_windows_updates_cached_and_read_only(monkeypatch):
    calls = []
    monkeypatch.setattr(inventory, "IS_WIN", True)
    monkeypatch.setattr(inventory, "_reg_values", lambda path, names: {
        "ProductName": "Windows Server 2022 Standard", "InstallationType": "Server", "DisplayVersion": "21H2",
        "CurrentBuild": "20348", "UBR": 2849} if "NT" in path else {"PROCESSOR_ARCHITECTURE": "AMD64"})

    def run(cmd, timeout=20):
        calls.append((cmd, timeout))
        return "KB5044281\nKB5041948\n"
    monkeypatch.setattr(inventory, "_run", run)
    inventory._winupd.update(t=0.0, data=None)
    d = inventory.windows_updates()
    assert d["build"] == "20348.2849" and d["product"] == "Windows Server 2022 Standard" and d["arch"] == "AMD64"
    assert d["hotfixes"] == ["KB5041948", "KB5044281"] and d["hotfix_source"] == "Get-HotFix"
    assert "Get-HotFix" in calls[0][0][-1] and calls[0][1] <= 120          # bounded by a timeout
    assert inventory.windows_updates() is d and len(calls) == 1              # cached
    monkeypatch.setattr(inventory, "IS_WIN", False)
    assert inventory.windows_updates() is None
