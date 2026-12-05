"""
SNMP v3 with the User-based Security Model, for the built-in client in nettools.py.

  RFC 3412  message format: version 3, header (msgID, maxSize, flags, securityModel 3),
            security parameters, scoped PDU (plain, or encrypted as an OCTET STRING)
  RFC 3414  USM: engine discovery (an empty request answered by a Report carrying the agent's
            engine ID / boots / time), password-to-key and key localisation, HMAC-MD5-96,
            HMAC-SHA-96 and DES-CBC privacy
  RFC 7860  HMAC-SHA-256-192 (usmHMAC192SHA256AuthProtocol)
  RFC 3826  AES-128-CFB privacy

Security levels: noAuthNoPriv, authNoPriv, authPriv. Read-only like the v2c client.
Not yet verified against real devices: built from the RFCs and tested with their test vectors.
"""
import os
import time
from dataclasses import dataclass
from functools import lru_cache

from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
from cryptography.hazmat.primitives import constant_time, hashes
from cryptography.hazmat.primitives import hmac as chmac
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

try:                                              # cryptography ≥ 47 moved CFB to "decrepit"
    from cryptography.hazmat.decrepit.ciphers.modes import CFB
except ImportError:  # pragma: no cover
    CFB = modes.CFB

from app.services.nettools import (GET, INT, OCTETS, SEQ, SnmpError, build_pdu, enc_int, parse_pdu, pdu_fields, read_tlv,
                                   tlv)

REPORT = 0xA8
MAX_SIZE = 65507
F_AUTH, F_PRIV, F_REPORTABLE = 0x01, 0x02, 0x04
USM = 3

# name: (hash, MAC length on the wire)
AUTH = {"md5": (hashes.MD5, 12), "sha": (hashes.SHA1, 12), "sha256": (hashes.SHA256, 24)}
PRIV = ("des", "aes")
AUTH_PROTOCOLS = ("none", *AUTH)
PRIV_PROTOCOLS = ("none", *PRIV)

_STATS = "1.3.6.1.6.3.15.1.1."
UNSUPPORTED_LEVEL, NOT_IN_TIME, UNKNOWN_USER, UNKNOWN_ENGINE, WRONG_DIGEST, DECRYPT_ERROR = (
    _STATS + f"{i}.0" for i in range(1, 7))
REPORT_ERRORS = {
    UNSUPPORTED_LEVEL: "The device doesn't allow this security level for the user",
    NOT_IN_TIME: "The device's SNMP engine clock didn't match (not in time window)",
    UNKNOWN_USER: "Unknown SNMP v3 user name",
    UNKNOWN_ENGINE: "SNMP engine ID mismatch",
    WRONG_DIGEST: "Wrong auth passphrase or auth protocol",
    DECRYPT_ERROR: "Wrong privacy passphrase or privacy protocol",
}


@dataclass(frozen=True)
class V3User:
    username: str
    auth_proto: str = "none"          # none | md5 | sha | sha256
    auth_pass: str = ""
    priv_proto: str = "none"          # none | des | aes
    priv_pass: str = ""
    context: str = ""

    def __post_init__(self):
        if not self.username:
            raise SnmpError("Enter the SNMP v3 user name")
        if self.auth_proto not in AUTH_PROTOCOLS or self.priv_proto not in PRIV_PROTOCOLS:
            raise SnmpError("Unknown SNMP v3 auth or privacy protocol")
        if self.priv_proto != "none" and self.auth_proto == "none":
            raise SnmpError("Privacy (encryption) needs an auth protocol too")
        if self.auth_proto != "none" and len(self.auth_pass) < 8:
            raise SnmpError("The auth passphrase must be at least 8 characters")
        if self.priv_proto != "none" and len(self.priv_pass) < 8:
            raise SnmpError("The privacy passphrase must be at least 8 characters")

    @property
    def auth(self) -> bool:
        return self.auth_proto != "none"

    @property
    def priv(self) -> bool:
        return self.priv_proto != "none"

    @property
    def level(self) -> str:
        return "authPriv" if self.priv else "authNoPriv" if self.auth else "noAuthNoPriv"


# ── keys (RFC 3414 A.2) ──

def _digest(proto: str, *parts: bytes) -> bytes:
    h = hashes.Hash(AUTH[proto][0]())
    for p in parts:
        h.update(p)
    return h.finalize()


def password_to_key(proto: str, password: bytes) -> bytes:
    """Hash of the password repeated to 1 MB (RFC 3414 A.2.1 / A.2.2; RFC 7860 for SHA-256)."""
    if not password:
        raise SnmpError("Empty SNMP v3 passphrase")
    reps = 1048576 // len(password) + 1
    return _digest(proto, (password * reps)[:1048576])


def localize_key(proto: str, ku: bytes, engine_id: bytes) -> bytes:
    return _digest(proto, ku, engine_id, ku)


@lru_cache(maxsize=256)
def local_key(proto: str, password: str, engine_id: bytes) -> bytes:
    return localize_key(proto, password_to_key(proto, password.encode()), engine_id)


def mac(proto: str, key: bytes, msg: bytes) -> bytes:
    """HMAC-MD5-96 / HMAC-SHA-96 / HMAC-SHA-256-192 of the whole message."""
    h = chmac.HMAC(key, AUTH[proto][0]())
    h.update(msg)
    return h.finalize()[:AUTH[proto][1]]


# ── privacy ──

def des_encrypt(key: bytes, boots: int, salt: int, plain: bytes) -> tuple[bytes, bytes]:
    """DES-CBC (RFC 3414 8.1.1): key = first 8 bytes, pre-IV = next 8; salt = boots ‖ counter. → (cipher, privParameters)"""
    priv = boots.to_bytes(4, "big") + (salt & 0xFFFFFFFF).to_bytes(4, "big")
    iv = bytes(a ^ b for a, b in zip(key[8:16], priv))
    plain += b"\0" * (-len(plain) % 8)
    enc = Cipher(TripleDES(key[:8] * 3), modes.CBC(iv)).encryptor()        # 3DES with K1=K2=K3 is single DES
    return enc.update(plain) + enc.finalize(), priv


def des_decrypt(key: bytes, priv: bytes, data: bytes) -> bytes:
    if len(priv) != 8 or not data or len(data) % 8:
        raise SnmpError("Bad DES-encrypted SNMP reply")
    iv = bytes(a ^ b for a, b in zip(key[8:16], priv))
    dec = Cipher(TripleDES(key[:8] * 3), modes.CBC(iv)).decryptor()
    return dec.update(data) + dec.finalize()


def aes_encrypt(key: bytes, boots: int, etime: int, salt: int, plain: bytes) -> tuple[bytes, bytes]:
    """AES-128-CFB (RFC 3826): IV = boots ‖ time ‖ 64-bit salt; privParameters = the salt."""
    priv = (salt & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "big")
    iv = boots.to_bytes(4, "big") + etime.to_bytes(4, "big") + priv
    enc = Cipher(algorithms.AES(key[:16]), CFB(iv)).encryptor()
    return enc.update(plain) + enc.finalize(), priv


def aes_decrypt(key: bytes, boots: int, etime: int, priv: bytes, data: bytes) -> bytes:
    if len(priv) != 8:
        raise SnmpError("Bad AES-encrypted SNMP reply")
    iv = boots.to_bytes(4, "big") + etime.to_bytes(4, "big") + priv
    dec = Cipher(algorithms.AES(key[:16]), CFB(iv)).decryptor()
    return dec.update(data) + dec.finalize()


# ── messages ──

def scoped_pdu(engine_id: bytes, context: str, pdu: bytes) -> bytes:
    return tlv(SEQ, tlv(OCTETS, engine_id) + tlv(OCTETS, context.encode()) + pdu)


def encode_message(user: V3User | None, engine_id: bytes, boots: int, etime: int, msg_id: int, scoped: bytes,
                   salt: int = 0, reportable: bool = True) -> bytes:
    """A whole v3 message. `user` None sends noAuthNoPriv with an empty user name (engine discovery)."""
    auth, priv = bool(user and user.auth), bool(user and user.priv)
    flags = (F_REPORTABLE if reportable else 0) | (F_AUTH if auth else 0) | (F_PRIV if priv else 0)
    header = tlv(SEQ, enc_int(msg_id) + enc_int(MAX_SIZE) + tlv(OCTETS, bytes([flags])) + enc_int(USM))
    privp = b""
    data = scoped
    if priv:
        k = local_key(user.auth_proto, user.priv_pass, engine_id)
        if user.priv_proto == "des":
            ct, privp = des_encrypt(k, boots, salt, scoped)
        else:
            ct, privp = aes_encrypt(k, boots, etime, salt, scoped)
        data = tlv(OCTETS, ct)
    n = AUTH[user.auth_proto][1] if auth else 0
    sp_pre = tlv(OCTETS, engine_id) + enc_int(boots) + enc_int(etime) + tlv(OCTETS, (user.username if user else "").encode())
    auth_tlv = tlv(OCTETS, b"\0" * n)
    sp_inner = sp_pre + auth_tlv + tlv(OCTETS, privp)
    sp = tlv(SEQ, sp_inner)
    sp_oct = tlv(OCTETS, sp)
    ver = enc_int(3)
    body = ver + header + sp_oct + data
    msg = tlv(SEQ, body)
    if auth:
        off = (len(msg) - len(body)) + len(ver) + len(header) + (len(sp_oct) - len(sp)) + (len(sp) - len(sp_inner)) \
            + len(sp_pre) + (len(auth_tlv) - n)
        digest = mac(user.auth_proto, local_key(user.auth_proto, user.auth_pass, engine_id), msg)
        msg = msg[:off] + digest + msg[off + n:]
    return msg


def _int(tag: int, raw: bytes, what: str) -> int:
    if tag != INT or not 1 <= len(raw) <= 5:
        raise SnmpError(f"Bad {what} in SNMP v3 reply")
    return int.from_bytes(raw, "big", signed=True)


def _octets(tag: int, raw: bytes, what: str, limit: int = 255) -> bytes:
    if tag != OCTETS or len(raw) > limit:
        raise SnmpError(f"Bad {what} in SNMP v3 reply")
    return raw


def decode_message(data: bytes) -> dict:
    """Split a v3 message into its fields; auth_off is where the MAC sits in `data`. Checks nothing cryptographic."""
    tag, msg, end = read_tlv(data, 0)
    if tag != SEQ:
        raise SnmpError("Not an SNMP reply")
    base = end - len(msg)
    t, ver, p = read_tlv(msg, 0)
    if _int(t, ver, "version") != 3:
        raise SnmpError("Not an SNMP v3 reply")
    t, hdr, p = read_tlv(msg, p)
    if t != SEQ:
        raise SnmpError("Bad SNMP v3 header")
    t, mid, q = read_tlv(hdr, 0)
    msg_id = _int(t, mid, "message id")
    t, _mx, q = read_tlv(hdr, q)
    t, fl, q = read_tlv(hdr, q)
    if t != OCTETS or len(fl) != 1:
        raise SnmpError("Bad SNMP v3 flags")
    t, sm, q = read_tlv(hdr, q)
    if _int(t, sm, "security model") != USM:
        raise SnmpError("Unsupported SNMP v3 security model")
    t, sp_raw, p = read_tlv(msg, p)
    if t != OCTETS:
        raise SnmpError("Bad SNMP v3 security parameters")
    sp_base = base + p - len(sp_raw)
    t, sp, q = read_tlv(sp_raw, 0)
    if t != SEQ:
        raise SnmpError("Bad SNMP v3 security parameters")
    seq_base = sp_base + q - len(sp)
    t, v, r = read_tlv(sp, 0)
    engine_id = _octets(t, v, "engine ID", 32)
    t, v, r = read_tlv(sp, r)
    boots = _int(t, v, "engine boots")
    t, v, r = read_tlv(sp, r)
    etime = _int(t, v, "engine time")
    t, v, r = read_tlv(sp, r)
    username = _octets(t, v, "user name", 32)
    t, auth, r = read_tlv(sp, r)
    _octets(t, auth, "auth parameters", 64)
    auth_off = seq_base + r - len(auth)
    t, privp, r = read_tlv(sp, r)
    _octets(t, privp, "privacy parameters", 64)
    dtag, scoped, _ = read_tlv(msg, p)
    return {"msg_id": msg_id, "flags": fl[0], "engine_id": engine_id, "boots": boots, "time": etime, "user": username,
            "auth": auth, "auth_off": auth_off, "priv": privp, "data_tag": dtag, "data": scoped}


def unprotect(user: V3User | None, m: dict, raw: bytes) -> bytes:
    """Verify the MAC and decrypt as the message's flags say; returns the scoped PDU's encoding."""
    if m["flags"] & F_AUTH:
        if user is None or not user.auth:
            raise SnmpError("Authenticated SNMP v3 reply for a user without auth")
        n = AUTH[user.auth_proto][1]
        if len(m["auth"]) != n:
            raise SnmpError("Bad SNMP v3 auth parameters")
        off = m["auth_off"]
        want = mac(user.auth_proto, local_key(user.auth_proto, user.auth_pass, m["engine_id"]), raw[:off] + b"\0" * n + raw[off + n:])
        if not constant_time.bytes_eq(want, m["auth"]):
            raise SnmpError("SNMP v3 reply failed authentication (wrong auth passphrase?)")
    if m["flags"] & F_PRIV:
        if not m["flags"] & F_AUTH or user is None or not user.priv:
            raise SnmpError("Encrypted SNMP v3 reply for a user without privacy")
        if m["data_tag"] != OCTETS:
            raise SnmpError("Bad encrypted SNMP v3 reply")
        k = local_key(user.auth_proto, user.priv_pass, m["engine_id"])
        if user.priv_proto == "des":
            plain = des_decrypt(k, m["priv"], m["data"])
        else:
            plain = aes_decrypt(k, m["boots"], m["time"], m["priv"], m["data"])
        try:
            tag, body, end = read_tlv(plain, 0)                 # DES padding follows the scoped PDU
        except SnmpError:
            raise SnmpError("Can't decrypt the SNMP v3 reply (wrong privacy passphrase?)")
        if tag != SEQ:
            raise SnmpError("Can't decrypt the SNMP v3 reply (wrong privacy passphrase?)")
        return plain[:end]
    if m["data_tag"] != SEQ:
        raise SnmpError("Bad SNMP v3 reply")
    return tlv(SEQ, m["data"])


def split_scoped(scoped: bytes) -> tuple[bytes, bytes, int, bytes]:
    """(contextEngineID, contextName, pdu tag, pdu contents)."""
    _, body, _ = read_tlv(scoped, 0)
    t, ceid, p = read_tlv(body, 0)
    t2, cname, p = read_tlv(body, p)
    if t != OCTETS or t2 != OCTETS:
        raise SnmpError("Bad SNMP v3 scoped PDU")
    tag, pdu, _ = read_tlv(body, p)
    return ceid, cname, tag, pdu


class UsmSession:
    """One user talking to one agent: remembers the agent's engine ID, boots and clock."""

    def __init__(self, user: V3User):
        self.user = user
        self.engine_id: bytes | None = None
        self.boots = self.etime = 0
        self.t0 = time.monotonic()
        self.salt = int.from_bytes(os.urandom(8), "big")

    def _now(self) -> int:
        return min(2**31 - 1, self.etime + int(time.monotonic() - self.t0))

    def _clock(self, boots: int, etime: int) -> None:
        self.boots, self.etime, self.t0 = max(0, boots), max(0, etime), time.monotonic()

    def _next_salt(self) -> int:
        self.salt = (self.salt + 1) & 0xFFFFFFFFFFFFFFFF
        return self.salt

    def discover(self, transport, msg_id: int) -> None:
        pkt = encode_message(None, b"", 0, 0, msg_id, scoped_pdu(b"", "", build_pdu(GET, msg_id, [])))
        m = decode_message(transport(pkt))
        if m["msg_id"] != msg_id:
            raise SnmpError("Reply to another request")
        if not m["engine_id"]:
            raise SnmpError("The device didn't report its SNMP engine ID")
        self.engine_id = m["engine_id"]
        self._clock(m["boots"], m["time"])

    def request(self, transport, pdu_tag: int, req_id: int, oids: list[str], a: int = 0, b: int = 0):
        if self.engine_id is None:
            self.discover(transport, req_id)
        pdu = build_pdu(pdu_tag, req_id, oids, a, b)
        for attempt in range(2):
            pkt = encode_message(self.user, self.engine_id, self.boots, self._now(), req_id,
                                 scoped_pdu(self.engine_id, self.user.context, pdu), self._next_salt())
            raw = transport(pkt)
            m = decode_message(raw)
            if m["msg_id"] != req_id:
                raise SnmpError("Reply to another request")
            authed = bool(m["flags"] & F_AUTH)
            scoped = unprotect(self.user, m, raw)
            _, _, tag, body = split_scoped(scoped)
            if authed:
                self._clock(m["boots"], m["time"])
            if tag == REPORT:
                _, _, binds = pdu_fields(body)
                oid = binds[0][0] if binds else ""
                if attempt == 0 and oid == NOT_IN_TIME and authed:
                    continue                                    # clock now synced from the authenticated report
                if attempt == 0 and oid == UNKNOWN_ENGINE:
                    self.engine_id = None
                    self.discover(transport, req_id)
                    continue
                raise SnmpError(REPORT_ERRORS.get(oid, f"SNMP v3 report {oid or '(empty)'}"))
            if self.user.auth and not authed:
                raise SnmpError("Unauthenticated SNMP v3 reply")
            if self.user.priv and not m["flags"] & F_PRIV:
                raise SnmpError("Unencrypted SNMP v3 reply")
            return parse_pdu(tag, body, req_id)
        raise SnmpError("SNMP v3 request failed after resynchronising with the device")
