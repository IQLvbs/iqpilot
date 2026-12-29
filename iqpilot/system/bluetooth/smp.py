# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms
from __future__ import annotations

import hmac
import json
import os
import struct
import threading
import time
from collections.abc import Callable
from pathlib import Path

from cryptography.hazmat.primitives import cmac
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

SMP_PAIRING_REQUEST = 0x01
SMP_PAIRING_RESPONSE = 0x02
SMP_PAIRING_CONFIRM = 0x03
SMP_PAIRING_RANDOM = 0x04
SMP_PAIRING_FAILED = 0x05
SMP_ENCRYPTION_INFORMATION = 0x06
SMP_MASTER_IDENTIFICATION = 0x07
SMP_IDENTITY_INFORMATION = 0x08
SMP_IDENTITY_ADDRESS_INFORMATION = 0x09
SMP_SIGNING_INFORMATION = 0x0A
SMP_PAIRING_PUBLIC_KEY = 0x0C
SMP_PAIRING_DHKEY_CHECK = 0x0D

REASON_PAIRING_NOT_SUPPORTED = 0x05
REASON_DHKEY_CHECK_FAILED = 0x0B
REASON_UNSPECIFIED = 0x08
REASON_AUTH_REQUIREMENTS = 0x03

IO_NO_INPUT_NO_OUTPUT = 0x03
AUTH_BONDING = 0x01
AUTH_SC = 0x08
KEYDIST_ID = 0x02

BOND_STORE = Path("/data/etc/iq-bluetooth/bonds.json")


def aes_cmac(key: bytes, msg: bytes) -> bytes:
  digest = cmac.CMAC(algorithms.AES(key))
  digest.update(msg)
  return digest.finalize()


def aes_128(key: bytes, block: bytes) -> bytes:
  encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
  return encryptor.update(block) + encryptor.finalize()


class P256Key:
  def __init__(self, private: int | None = None):
    self._key = ec.derive_private_key(private, ec.SECP256R1()) if private else ec.generate_private_key(ec.SECP256R1())

  def public_bytes(self) -> tuple[bytes, bytes]:
    public = self._key.public_key().public_numbers()
    return public.x.to_bytes(32, "big"), public.y.to_bytes(32, "big")

  def exchange(self, peer_x: bytes, peer_y: bytes) -> bytes:
    x, y = int.from_bytes(peer_x, "big"), int.from_bytes(peer_y, "big")
    if x <= 0 or y <= 0:
      raise ValueError("peer public key is not on P-256")
    try:
      peer = ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
    except ValueError as e:
      raise ValueError("peer public key is not on P-256") from e
    return self._key.exchange(ec.ECDH(), peer)


def f4(u: bytes, v: bytes, x: bytes, z: int) -> bytes:
  return aes_cmac(x, u + v + bytes([z]))


def f5(w: bytes, n1: bytes, n2: bytes, a1: bytes, a2: bytes) -> tuple[bytes, bytes]:
  salt = bytes.fromhex("6C888391AAF5A53860370BDB5A6083BE")
  t = aes_cmac(salt, w)
  key_id = b"btle"
  mac_key = aes_cmac(t, b"\x00" + key_id + n1 + n2 + a1 + a2 + b"\x01\x00")
  ltk = aes_cmac(t, b"\x01" + key_id + n1 + n2 + a1 + a2 + b"\x01\x00")
  return mac_key, ltk


def f6(w: bytes, n1: bytes, n2: bytes, r: bytes, io_cap: bytes, a1: bytes, a2: bytes) -> bytes:
  return aes_cmac(w, n1 + n2 + r + io_cap + a1 + a2)


def ah(irk: bytes, prand: bytes) -> bytes:
  return aes_128(irk, b"\0" * 13 + prand)[13:]


def be(data_le: bytes) -> bytes:
  return data_le[::-1]


def addr7(addr_le: bytes, addr_type: int) -> bytes:
  return bytes([addr_type]) + be(addr_le)


def resolve_rpa(addr_str: str, irk: bytes) -> bool:
  raw_be = bytes(int(x, 16) for x in addr_str.split(":"))
  if raw_be[0] >> 6 != 0b01:
    return False
  prand, hash_ = raw_be[:3], raw_be[3:]
  return ah(irk, prand) == hash_


class BondStore:
  def __init__(self, path: Path = BOND_STORE):
    self.path = path
    self.lock = threading.Lock()
    self.bonds: dict[str, dict] = {}
    self.load()

  def load(self) -> None:
    try:
      self.bonds = json.loads(self.path.read_text())
    except (OSError, ValueError):
      self.bonds = {}

  def save(self) -> None:
    with self.lock:
      try:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.bonds, indent=1))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)
      except OSError as e:
        print(f"bond store: cannot write {self.path}: {e}", flush=True)

  def put(self, identity: str, record: dict) -> None:
    with self.lock:
      self.bonds[identity] = {**self.bonds.get(identity, {}), **record, "updated": time.time()}
    self.save()

  def forget(self, identity: str) -> None:
    with self.lock:
      self.bonds.pop(identity, None)
    self.save()

  def identity_for(self, addr: str, addr_type: int) -> str | None:
    with self.lock:
      bonds = dict(self.bonds)
    if addr in bonds:
      return addr
    if addr_type == 1:
      for identity, rec in bonds.items():
        irk = rec.get("irk")
        if irk and resolve_rpa(addr, bytes.fromhex(irk)):
          return identity
    return None


class PairingSession:

  def __init__(self, own_addr_le: bytes, own_addr_type: int, peer_addr_le: bytes, peer_addr_type: int, bonding: bool = True):
    self.own = addr7(own_addr_le, own_addr_type)
    self.peer = addr7(peer_addr_le, peer_addr_type)
    self.priv = P256Key()
    self.pk_x_be, self.pk_y_be = self.priv.public_bytes()
    self.peer_pk_x_be = b""
    self.dhkey = b""
    self.nb = os.urandom(16)
    self.na = b""
    self.mac_key = b""
    self.ltk = b""
    self.preq = b""
    self.pres = b""
    self.bonding = bonding
    self.stage = "request"
    self.peer_irk = b""
    self.peer_identity: tuple[str, int] | None = None
    self.complete = False

  def io_cap(self, pdu: bytes) -> bytes:
    return bytes([pdu[3], pdu[2], pdu[1]])


class SecurityManager:
  def __init__(self, own_addr_le: bytes, own_addr_type: int, store: BondStore | None = None,
               send: Callable[[int, bytes], None] | None = None, log: Callable[[str], None] | None = None):
    self.own_addr_le = own_addr_le
    self.own_addr_type = own_addr_type
    self.store = store or BondStore()
    self.sessions: dict[int, PairingSession] = {}
    self.encrypted: dict[int, bool] = {}
    self.identities: dict[int, str] = {}
    self._send = send
    self._log = log or (lambda s: None)
    self.on_bonded: Callable[[int, str], None] | None = None

  def connection_opened(self, handle: int, peer_addr: str, peer_type: int) -> str | None:
    identity = self.store.identity_for(peer_addr, peer_type)
    if identity:
      self.identities[handle] = identity
    return identity

  def connection_closed(self, handle: int) -> None:
    self.sessions.pop(handle, None)
    self.encrypted.pop(handle, None)
    self.identities.pop(handle, None)

  def ltk_for_connection(self, conn) -> bytes | None:
    return self.ltk_for(conn.handle)

  def ltk_for(self, handle: int) -> bytes | None:
    session = self.sessions.get(handle)
    if session is not None and session.ltk:
      return session.ltk
    identity = self.identities.get(handle)
    if identity:
      rec = self.store.bonds.get(identity, {})
      if rec.get("ltk"):
        return bytes.fromhex(rec["ltk"])
    return None

  def encryption_changed(self, handle: int, enabled: bool) -> None:
    self.encrypted[handle] = enabled
    session = self.sessions.get(handle)
    if enabled and session is not None and session.stage == "dhkey_done":
      session.stage = "keys"
      if not session.bonding or session.peer_identity is not None or not session.pres[5] & KEYDIST_ID:
        self._finish(handle, session)

  def handle_pdu(self, handle: int, peer_addr_le: bytes, peer_type: int, pdu: bytes) -> None:
    if not pdu:
      return
    code = pdu[0]
    try:
      if code == SMP_PAIRING_REQUEST:
        self._on_request(handle, peer_addr_le, peer_type, pdu)
      elif code == SMP_PAIRING_PUBLIC_KEY:
        self._on_public_key(handle, pdu)
      elif code == SMP_PAIRING_RANDOM:
        self._on_random(handle, pdu)
      elif code == SMP_PAIRING_DHKEY_CHECK:
        self._on_dhkey_check(handle, pdu)
      elif code == SMP_IDENTITY_INFORMATION:
        session = self.sessions.get(handle)
        if session is not None:
          session.peer_irk = be(pdu[1:17])
      elif code == SMP_IDENTITY_ADDRESS_INFORMATION:
        session = self.sessions.get(handle)
        if session is not None:
          addr_type = pdu[1]
          addr = ":".join(f"{b:02X}" for b in be(pdu[2:8]))
          session.peer_identity = (addr, addr_type)
          if session.stage == "keys":
            self._finish(handle, session)
      elif code == SMP_PAIRING_FAILED:
        self._log(f"smp: peer failed pairing reason {pdu[1]:#04x}")
        self.sessions.pop(handle, None)
      elif code in (SMP_ENCRYPTION_INFORMATION, SMP_MASTER_IDENTIFICATION, SMP_SIGNING_INFORMATION):
        pass
      else:
        self._fail(handle, REASON_PAIRING_NOT_SUPPORTED)
    except Exception as e:
      self._log(f"smp: error {e!r}")
      self._fail(handle, REASON_UNSPECIFIED)

  def _fail(self, handle: int, reason: int) -> None:
    self.sessions.pop(handle, None)
    if self._send is not None:
      self._send(handle, bytes([SMP_PAIRING_FAILED, reason]))

  def _on_request(self, handle: int, peer_addr_le: bytes, peer_type: int, pdu: bytes) -> None:
    io, oob, auth, max_key, init_dist, resp_dist = struct.unpack_from("<BBBBBB", pdu, 1)
    if not auth & AUTH_SC:
      self._fail(handle, REASON_AUTH_REQUIREMENTS)
      return
    session = PairingSession(self.own_addr_le, self.own_addr_type, peer_addr_le, peer_type, bonding=bool(auth & AUTH_BONDING))
    session.preq = pdu[:7]
    our_auth = AUTH_SC | (AUTH_BONDING if session.bonding else 0)
    session.pres = bytes([SMP_PAIRING_RESPONSE, IO_NO_INPUT_NO_OUTPUT, 0x00, our_auth, 16, init_dist & KEYDIST_ID, 0x00])
    session.stage = "public_key"
    self.sessions[handle] = session
    self._send(handle, session.pres)

  def _on_public_key(self, handle: int, pdu: bytes) -> None:
    session = self.sessions[handle]
    if session.stage != "public_key":
      raise RuntimeError("unexpected public key")
    peer_x_be, peer_y_be = be(pdu[1:33]), be(pdu[33:65])
    if peer_x_be == session.pk_x_be:
      raise ValueError("peer public key equals ours")
    session.peer_pk_x_be = peer_x_be
    session.dhkey = session.priv.exchange(peer_x_be, peer_y_be)
    self._send(handle, bytes([SMP_PAIRING_PUBLIC_KEY]) + be(session.pk_x_be) + be(session.pk_y_be))
    confirm = f4(session.pk_x_be, session.peer_pk_x_be, session.nb, 0)
    session.stage = "random"
    self._send(handle, bytes([SMP_PAIRING_CONFIRM]) + be(confirm))

  def _on_random(self, handle: int, pdu: bytes) -> None:
    session = self.sessions[handle]
    if session.stage != "random":
      raise RuntimeError("unexpected random")
    session.na = be(pdu[1:17])
    self._send(handle, bytes([SMP_PAIRING_RANDOM]) + be(session.nb))
    session.mac_key, session.ltk = f5(session.dhkey, session.na, session.nb, session.peer, session.own)
    session.stage = "dhkey_check"

  def _on_dhkey_check(self, handle: int, pdu: bytes) -> None:
    session = self.sessions[handle]
    if session.stage != "dhkey_check":
      raise RuntimeError("unexpected dhkey check")
    ea = be(pdu[1:17])
    expected = f6(session.mac_key, session.na, session.nb, b"\0" * 16, session.io_cap(session.preq), session.peer, session.own)
    if not hmac.compare_digest(ea, expected):
      self._fail(handle, REASON_DHKEY_CHECK_FAILED)
      return
    eb = f6(session.mac_key, session.nb, session.na, b"\0" * 16, session.io_cap(session.pres), session.own, session.peer)
    self._send(handle, bytes([SMP_PAIRING_DHKEY_CHECK]) + be(eb))
    session.stage = "dhkey_done"

  def _finish(self, handle: int, session: PairingSession) -> None:
    session.complete = True
    if session.bonding:
      identity, id_type = session.peer_identity or (self._peer_addr_str(session), 1)
      self.store.put(identity, {"addr_type": id_type, "ltk": session.ltk.hex(), "irk": session.peer_irk.hex() if session.peer_irk else ""})
      self.identities[handle] = identity
      if self.on_bonded is not None:
        self.on_bonded(handle, identity)
    self.sessions.pop(handle, None)

  @staticmethod
  def _peer_addr_str(session: PairingSession) -> str:
    return ":".join(f"{b:02X}" for b in session.peer[1:])
