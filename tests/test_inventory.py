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
    inventory._state.update(t=0.0, ready=None, running=False)
    assert inventory.collect() == {}                      # started, not finished yet
    for _ in range(50):
        out = inventory.collect()
        if out:
            break
        time.sleep(0.02)
    assert out == {"inventory_info": {"collected_at": "now", "cpu": {"threads": 4}}}
    assert inventory.collect() == {}                      # not again until INTERVAL passes
