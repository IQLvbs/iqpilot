# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import hashlib
import hmac
import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.hashes import SHA512
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

FIELD = 2**255 - 19
CURVE_A = 486662
DSI = b"CPace255"
DSI_ISK = b"CPace255_ISK"
HASH_BLOCK = 128
SIZE = 32
TAG_SIZE = 64
PROTOCOL = b"konn3kt-setup-v2"
RECORD_TYPE = 0x10
RECORD_HEADER = struct.Struct(">BQ")
AEAD_TAG_SIZE = 16


class CpaceAbort(Exception):
  pass


def _prepend_len(data: bytes) -> bytes:
  length, encoded = len(data), bytearray()
  while length >= 0x80:
    encoded.append(length & 0x7F | 0x80)
    length >>= 7
  encoded.append(length)
  return bytes(encoded) + data


def lv_cat(*parts: bytes) -> bytes:
  return b"".join(_prepend_len(part) for part in parts)


def generator_string(prs: bytes, ci: bytes, sid: bytes) -> bytes:
  padding = max(0, HASH_BLOCK - 1 - len(_prepend_len(prs)) - len(_prepend_len(DSI)))
  return lv_cat(DSI, prs, bytes(padding), ci, sid)


def elligator2(encoded: bytes) -> bytes:
  r = (int.from_bytes(encoded, "little") & (2**255 - 1)) % FIELD
  v = -CURVE_A * pow(1 + 2 * r * r, -1, FIELD) % FIELD
  is_square = pow(v * (v * v + CURVE_A * v + 1), (FIELD - 1) // 2, FIELD) == 1
  return (v if is_square else (-v - CURVE_A) % FIELD).to_bytes(SIZE, "little")


def calculate_generator(prs: bytes, ci: bytes, sid: bytes) -> bytes:
  return elligator2(hashlib.sha512(generator_string(prs, ci, sid)).digest()[:SIZE])


def _x25519(scalar: bytes, point: bytes) -> bytes:
  try:
    result = X25519PrivateKey.from_private_bytes(scalar).exchange(X25519PublicKey.from_public_bytes(point))
  except ValueError as e:
    raise CpaceAbort("invalid_point") from e
  if result == bytes(SIZE):
    raise CpaceAbort("invalid_point")
  return result


def share(scalar: bytes, generator: bytes) -> bytes:
  return _x25519(scalar, generator)


def shared_secret(scalar: bytes, peer_share: bytes) -> bytes:
  return _x25519(scalar, peer_share)


def session_key(sid: bytes, secret: bytes, ya_share: bytes, yb_share: bytes, ada: bytes = b"", adb: bytes = b"") -> bytes:
  return hashlib.sha512(lv_cat(DSI_ISK, sid, secret) + lv_cat(ya_share, ada) + lv_cat(yb_share, adb)).digest()


def confirmation_tag(sid: bytes, isk: bytes, own_share: bytes, ad: bytes = b"") -> bytes:
  mac_key = hashlib.sha512(b"CPaceMac" + sid + isk).digest()
  return hmac.new(mac_key, lv_cat(own_share, ad), hashlib.sha512).digest()


def derive_key(sid: bytes, isk: bytes, label: bytes) -> bytes:
  return HKDF(algorithm=SHA512(), length=SIZE, salt=sid, info=lv_cat(PROTOCOL, label)).derive(isk)


def _nonce(counter: int) -> bytes:
  return bytes(4) + counter.to_bytes(8, "big")


def seal_record(key: bytes, counter: int, plaintext: bytes) -> bytes:
  header = RECORD_HEADER.pack(RECORD_TYPE, counter)
  return header + ChaCha20Poly1305(key).encrypt(_nonce(counter), plaintext, header)


def open_record(key: bytes, expected_counter: int, message: bytes) -> bytes:
  header = RECORD_HEADER.pack(RECORD_TYPE, expected_counter)
  if len(message) < RECORD_HEADER.size + AEAD_TAG_SIZE or message[:RECORD_HEADER.size] != header:
    raise CpaceAbort("unexpected_record")
  try:
    return ChaCha20Poly1305(key).decrypt(_nonce(expected_counter), message[RECORD_HEADER.size:], header)
  except InvalidTag as e:
    raise CpaceAbort("bad_record") from e
