"""DNS checks: validation, and real lookups against a tiny DNS server on 127.0.0.1."""
import socket
import threading

import dns.message
import dns.rcode
import dns.rrset
import pytest

from app.services import checks as runner
from tests.conftest import HDR
from tests.test_auth import login

DNS = {"name": "Website DNS", "kind": "dns", "target": "example.com", "interval_secs": 60}

ZONE = {("example.com.", "A"): ["93.184.216.34", "93.184.216.35"],
        ("example.com.", "MX"): ["10 mail.example.com."],
        ("example.com.", "TXT"): ['"v=spf1 -all"']}


@pytest.fixture
def dns_server():
    """A UDP DNS server answering from ZONE: NXDOMAIN for unknown names, no answer for unknown types."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    stop = threading.Event()

    def serve():
        sock.settimeout(0.2)
        while not stop.is_set():
            try:
                data, addr = sock.recvfrom(4096)
            except OSError:
                continue
            q = dns.message.from_wire(data)
            r = dns.message.make_response(q)
            qn, qt = q.question[0].name.to_text(), dns.rdatatype.to_text(q.question[0].rdtype)
            if qn == "slow.example.com.":
                continue                                         # never answers
            if not any(n == qn for n, _ in ZONE):
                r.set_rcode(dns.rcode.NXDOMAIN)
            elif (qn, qt) in ZONE:
                r.answer.append(dns.rrset.from_text_list(qn, 300, "IN", qt, ZONE[(qn, qt)]))
            sock.sendto(r.to_wire(), addr)

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    yield f"127.0.0.1:{sock.getsockname()[1]}"
    stop.set()
    t.join(2)
    sock.close()


def check(server, **kw):
    return runner.probe({**DNS, "timeout_secs": 2, "keyword": "", "expected_status": "", "verify_tls": True,
                         "cert_warn_days": 14, "dns_record_type": "A", "dns_server": server, **kw})


def test_answers(dns_server):
    p = check(dns_server)
    assert p.ok and "93.184.216.34" in p.message and p.latency_ms is not None
    assert check(dns_server, dns_record_type="MX").message.startswith("MX 10 mail.example.com")
    assert "v=spf1 -all" in check(dns_server, dns_record_type="TXT").message


def test_expected_answer(dns_server):
    assert check(dns_server, keyword="93.184.216.35").ok
    p = check(dns_server, keyword="10.0.0.1")
    assert not p.ok and "none is" in p.message


def test_failures(dns_server):
    assert "NXDOMAIN" in check(dns_server, target="nope.example.org").message
    assert "No AAAA record" in check(dns_server, dns_record_type="AAAA").message
    p = check(dns_server, target="slow.example.com", timeout_secs=1)
    assert not p.ok and "No answer within" in p.message


def test_name_and_server_rules():
    assert runner.valid_dns_name("example.com") and runner.valid_dns_name("_sip._tcp.example.com")
    assert runner.valid_dns_name("10.0.0.5")                     # PTR
    assert not runner.valid_dns_name("-x.com") and not runner.valid_dns_name("a b.com")
    for ok in ("", "8.8.8.8", "1.1.1.1:53", "[2606:4700::1]:53", "2606:4700::1"):
        assert runner.valid_dns_server(ok), ok
    for bad in ("dns.google", "8.8.8.8:0", "-x"):
        assert not runner.valid_dns_server(bad), bad


@pytest.mark.parametrize("body, msg", [
    ({**DNS, "target": "not a name"}, "domain name"),
    ({**DNS, "dns_server": "dns.google"}, "DNS server"),
    ({**DNS, "dns_record_type": "XYZ"}, "Record type"),
])
def test_api_validation(client, body, msg):
    login(client, "admin", "Admin@123")
    r = client.post("/api/checks", json=body, headers=HDR)
    assert r.status_code == 422 and msg.lower() in r.text.lower()


def test_api_create(client):
    login(client, "admin", "Admin@123")
    r = client.post("/api/checks", json={**DNS, "dns_record_type": "mx", "dns_server": "8.8.8.8", "keyword": "mail"}, headers=HDR)
    assert r.status_code == 201
    c = r.json()
    assert (c["kind"], c["dns_record_type"], c["dns_server"], c["keyword"]) == ("dns", "MX", "8.8.8.8", "mail")
    d = client.get("/api/checks").json()
    assert "dns" in d["kinds"] and "MX" in d["dns_record_types"]
