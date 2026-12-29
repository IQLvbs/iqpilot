# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import hashlib
import hmac
import json
import math
import os
import struct
import threading
from collections.abc import Callable
from typing import Any

from iqpilot.system.ui.lib import setup_cpace as cpace

VERSION = 2
SUITE = 1

HELLO, HELLO_ACK, MSG_A, MSG_B, CONFIRM, RECORD, ERROR = 0x01, 0x02, 0x03, 0x04, 0x05, 0x10, 0x7F

UNSUPPORTED_VERSION = 1
WRONG_SETUP_ID = 2
BAD_MESSAGE = 3
BUSY = 4
CODE_NOT_SHOWN = 5
WAIT = 6
LOCKED = 7
CONFIRM_FAILED = 8
SESSION_ENDED = 9

FRAGMENT_HEADER = struct.Struct(">IHH")
CHUNK = 172
MIN_MTU = 183
MAX_HANDSHAKE = 256
MAX_MESSAGE = 16384
MAX_LINKS = 4
MAX_PENDING = 4
MAX_RUNNING = 8
MAX_RECORDS = 2**20

TRIES_PER_CODE = 5
MAX_WRONG_TRIES = 20
TRY_GAP_S = 2.0
FIRST_PAUSE_S = 30.0
ANSWER_DELAY_S = 0.5
REQUEST_LIMIT_S = 10.0
FRAGMENT_LIMIT_S = 5.0
CLOSE_DELAY_S = 0.2
HELLO_LIMIT_S = 120.0
STEP_LIMIT_S = 10.0
IDLE_LIMIT_S = 120.0


def setup_id_for_serial(serial: str) -> str:
  return hashlib.sha256(f"k3setup:{serial}".encode()).hexdigest()[:16]


def _json_safe(value: Any) -> Any:
  if isinstance(value, float):
    return value if math.isfinite(value) else None
  if isinstance(value, dict):
    return {str(k): _json_safe(v) for k, v in value.items()}
  if isinstance(value, (list, tuple)):
    return [_json_safe(v) for v in value]
  return value


def _encode(body: Any) -> bytes:
  return json.dumps(_json_safe(body), separators=(",", ":"), allow_nan=False).encode()


class TryKeeper:
  def __init__(self, path: os.PathLike, *, clock: Callable[[], float], new_code: Callable[[], str]):
    self._path = os.fspath(path)
    self._clock = clock
    self._new_code = new_code
    self._last_try = -math.inf
    self._paused_until = -math.inf
    self._code = new_code()
    self._wrong = self._load()
    if self._wrong and self._wrong % TRIES_PER_CODE == 0:
      self._pause()

  @property
  def locked(self) -> bool:
    return self._wrong >= MAX_WRONG_TRIES

  @property
  def code(self) -> str:
    return "" if self.locked else self._code

  @property
  def notice(self) -> str:
    if self._paused_until > self._clock():
      return "wait"
    return "new" if self._wrong >= TRIES_PER_CODE else ""

  def _load(self) -> int:
    try:
      fd = os.open(self._path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
      return 0
    except OSError:
      return MAX_WRONG_TRIES
    try:
      with os.fdopen(fd, "rb") as f:
        if os.fstat(f.fileno()).st_uid != os.geteuid():
          return MAX_WRONG_TRIES
        text = f.read(16)
    except OSError:
      return MAX_WRONG_TRIES
    return int(text) if text.isdigit() else MAX_WRONG_TRIES

  def _save(self, wrong: int) -> bool:
    staged = f"{self._path}.new"
    try:
      if os.path.lexists(staged):
        os.unlink(staged)
      fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
      with os.fdopen(fd, "wb") as f:
        f.write(str(wrong).encode())
      os.replace(staged, self._path)
    except OSError:
      return False
    return True

  def _pause(self) -> None:
    self._paused_until = self._clock() + FIRST_PAUSE_S * 2 ** (self._wrong // TRIES_PER_CODE - 1)

  def refusal(self) -> tuple[int, int] | None:
    if self.locked:
      return LOCKED, 0
    remaining = max(self._paused_until, self._last_try + TRY_GAP_S) - self._clock()
    return (WAIT, math.ceil(remaining)) if remaining > 0 else None

  def count(self) -> bool:
    if not self._save(self._wrong + 1):
      self._wrong = MAX_WRONG_TRIES
      return False
    self._wrong += 1
    self._last_try = self._clock()
    if self._wrong % TRIES_PER_CODE == 0:
      self._code = self._new_code()
      self._pause()
    return True

  def give_back(self) -> None:
    if self._wrong % TRIES_PER_CODE == 0:
      self._paused_until = -math.inf
    self._wrong = max(0, self._wrong - 1)
    if not self._save(self._wrong):
      self._wrong = MAX_WRONG_TRIES


class _Link:
  def __init__(self, link_id: int, mtu: Callable[[], int], deadline: float):
    self.id = link_id
    self.mtu = mtu
    self.phase = "connected"
    self.deadline = deadline
    self.total = 0
    self.parts: list[bytes] = []
    self.partial_deadline = 0.0
    self.hello = b""
    self.ack = b""
    self.nonce = b""
    self.sid = b""
    self.isk = b""
    self.share = b""
    self.peer_share = b""
    self.send_key = b""
    self.receive_key = b""
    self.claim = ""
    self.sent = 0
    self.received = 0
    self.pending: set[object] = set()


class SetupProtocol:
  def __init__(self, *, serial: str, hardware: str, keeper: TryKeeper,
               send: Callable[[int, bytes], None], disconnect: Callable[[int], None],
               dispatch: Callable[[str, dict], Any], accepts_code: Callable[[], bool],
               clock: Callable[[], float], later: Callable[[float, Callable[[], None]], None],
               spawn: Callable[[Callable[[], None]], None], random_bytes: Callable[[int], bytes]):
    self.serial = serial
    self.hardware = hardware
    self.setup_id = bytes.fromhex(setup_id_for_serial(serial))
    self.keeper = keeper
    self.claim_id = ""
    self._send = send
    self._disconnect = disconnect
    self._dispatch = dispatch
    self._accepts_code = accepts_code
    self._clock = clock
    self._later = later
    self._spawn = spawn
    self._random_bytes = random_bytes
    self._links: dict[int, _Link] = {}
    self._running = 0
    self._lock = threading.RLock()

  @property
  def phone_active(self) -> bool:
    with self._lock:
      return any(link.phase == "session" for link in self._links.values())

  def connected(self, link_id: int, mtu: Callable[[], int]) -> None:
    with self._lock:
      if len(self._links) >= MAX_LINKS:
        self._disconnect(link_id)
        return
      self._links[link_id] = _Link(link_id, mtu, self._clock() + HELLO_LIMIT_S)

  def disconnected(self, link_id: int) -> None:
    with self._lock:
      self._links.pop(link_id, None)

  def received(self, link_id: int, fragment: bytes) -> None:
    with self._lock:
      link = self._links.get(link_id)
      if link is None or link.phase == "closed":
        return
      message = self._reassemble(link, fragment)
      if message is not None:
        self._message(link, message)

  def tick(self) -> None:
    with self._lock:
      now = self._clock()
      for link in list(self._links.values()):
        if link.phase == "closed":
          continue
        if link.parts and now >= link.partial_deadline:
          self._fail(link, BAD_MESSAGE)
        elif now >= link.deadline:
          self._fail(link, SESSION_ENDED)

  def notify_event(self, body: dict) -> None:
    with self._lock:
      for link in list(self._links.values()):
        if link.phase == "session":
          self._send_record(link, body)

  def _reassemble(self, link: _Link, fragment: bytes) -> bytes | None:
    if len(fragment) <= FRAGMENT_HEADER.size:
      return self._fail(link, BAD_MESSAGE)
    total, index, count = FRAGMENT_HEADER.unpack_from(fragment)
    chunk = fragment[FRAGMENT_HEADER.size:]
    limit = MAX_MESSAGE if link.phase == "session" else MAX_HANDSHAKE
    if not 0 < total <= limit or count != -(-total // CHUNK) or index != len(link.parts) or \
       (link.parts and total != link.total) or len(chunk) != min(CHUNK, total - index * CHUNK):
      return self._fail(link, BAD_MESSAGE)
    if not link.parts:
      link.total = total
      link.partial_deadline = self._clock() + FRAGMENT_LIMIT_S
    link.parts.append(chunk)
    if len(link.parts) < count:
      return None
    message = b"".join(link.parts)
    link.parts = []
    return message

  def _transmit(self, link: _Link, message: bytes) -> None:
    count = -(-len(message) // CHUNK)
    for index in range(count):
      self._send(link.id, FRAGMENT_HEADER.pack(len(message), index, count) + message[index * CHUNK:(index + 1) * CHUNK])

  def _fail(self, link: _Link, code: int, retry_after: int = 0) -> None:
    if link.phase == "session":
      code, retry_after = SESSION_ENDED, 0
    link.phase = "closed"
    link.parts = []
    self._transmit(link, struct.pack(">BBH", ERROR, code, retry_after))
    self._later(CLOSE_DELAY_S, lambda: self._close(link))

  def _close(self, link: _Link) -> None:
    with self._lock:
      if self._links.get(link.id) is link:
        self._disconnect(link.id)

  def _message(self, link: _Link, message: bytes) -> None:
    kind = message[0]
    if link.phase == "connected" and kind == HELLO:
      self._hello(link, message)
    elif link.phase == "greeted" and kind == MSG_A and len(message) == 33:
      self._msg_a(link, message[1:])
    elif link.phase == "answered" and kind == CONFIRM and len(message) == 1 + cpace.TAG_SIZE:
      self._confirm(link, message[1:])
    elif link.phase == "session" and kind == RECORD:
      self._record(link, message)
    else:
      self._fail(link, BAD_MESSAGE)

  def _hello(self, link: _Link, message: bytes) -> None:
    if len(message) < 2:
      return self._fail(link, BAD_MESSAGE)
    if message[1] != VERSION:
      return self._fail(link, UNSUPPORTED_VERSION)
    if len(message) != 26 or link.mtu() < MIN_MTU:
      return self._fail(link, BAD_MESSAGE)
    if message[2:10] != self.setup_id:
      return self._fail(link, WRONG_SETUP_ID)
    link.nonce = self._random_bytes(16)
    link.hello = message
    link.ack = bytes([HELLO_ACK, VERSION, SUITE]) + self.setup_id + link.nonce
    link.sid = message[10:] + link.nonce
    link.phase = "greeted"
    link.deadline = self._clock() + STEP_LIMIT_S
    self._transmit(link, link.ack)

  def _msg_a(self, link: _Link, peer_share: bytes) -> None:
    if any(other.phase in ("answering", "answered", "session") for other in self._links.values()):
      return self._fail(link, BUSY)
    if not self._accepts_code():
      return self._fail(link, CODE_NOT_SHOWN)
    refusal = self.keeper.refusal()
    if refusal is not None:
      return self._fail(link, *refusal)
    ci = cpace.lv_cat(cpace.PROTOCOL + b" CPACE-X25519-SHA512", b"app", b"device", link.hello, link.ack)
    scalar = self._random_bytes(cpace.SIZE)
    try:
      link.share = cpace.share(scalar, cpace.calculate_generator(self.keeper.code.encode(), ci, link.sid))
      secret = cpace.shared_secret(scalar, peer_share)
    except cpace.CpaceAbort:
      return self._fail(link, BAD_MESSAGE)
    if not self.keeper.count():
      return self._fail(link, LOCKED)
    link.isk = cpace.session_key(link.sid, secret, peer_share, link.share)
    link.peer_share = peer_share
    link.phase = "answering"
    link.deadline = self._clock() + STEP_LIMIT_S
    self._later(ANSWER_DELAY_S, lambda: self._answer(link))

  def _answer(self, link: _Link) -> None:
    with self._lock:
      if self._links.get(link.id) is not link or link.phase != "answering":
        return
      link.phase = "answered"
      link.deadline = self._clock() + STEP_LIMIT_S
      self._transmit(link, bytes([MSG_B]) + link.share + cpace.confirmation_tag(link.sid, link.isk, link.share))

  def _confirm(self, link: _Link, tag: bytes) -> None:
    if not hmac.compare_digest(tag, cpace.confirmation_tag(link.sid, link.isk, link.peer_share)):
      return self._fail(link, CONFIRM_FAILED)
    self.keeper.give_back()
    link.send_key = cpace.derive_key(link.sid, link.isk, b"device-to-app")
    link.receive_key = cpace.derive_key(link.sid, link.isk, b"app-to-device")
    link.claim = cpace.derive_key(link.sid, link.isk, b"claim-id").hex()
    link.isk = b""
    link.phase = "session"
    link.deadline = self._clock() + IDLE_LIMIT_S
    self._send_record(link, {"event": "ready", "serial": self.serial, "setupId": self.setup_id.hex(), "hardware": self.hardware})

  def _send_record(self, link: _Link, body: dict) -> None:
    limit = MAX_MESSAGE - cpace.RECORD_HEADER.size - cpace.AEAD_TAG_SIZE
    plaintext = _encode(body)
    if len(plaintext) > limit:
      if "id" not in body:
        return
      plaintext = _encode({"id": body["id"], "error": "too_large"})
    if len(plaintext) > limit or link.sent >= MAX_RECORDS:
      return self._fail(link, SESSION_ENDED)
    message = cpace.seal_record(link.send_key, link.sent, plaintext)
    link.sent += 1
    self._transmit(link, message)

  def _record(self, link: _Link, message: bytes) -> None:
    try:
      body = json.loads(cpace.open_record(link.receive_key, link.received, message))
      request_id, method, params = body["id"], body["method"], body["params"]
    except (cpace.CpaceAbort, ValueError, KeyError, TypeError, RecursionError):
      return self._fail(link, SESSION_ENDED)
    if type(request_id) is not int or not isinstance(method, str) or not isinstance(params, dict) or link.received >= MAX_RECORDS:
      return self._fail(link, SESSION_ENDED)
    link.received += 1
    link.deadline = self._clock() + IDLE_LIMIT_S
    self.claim_id = link.claim
    if len(link.pending) >= MAX_PENDING or self._running >= MAX_RUNNING:
      return self._send_record(link, {"id": request_id, "error": "busy"})
    token = object()
    link.pending.add(token)
    self._running += 1
    self._later(REQUEST_LIMIT_S, lambda: self._reply(link, token, {"id": request_id, "error": "timeout"}))
    self._spawn(lambda: self._run(link, token, request_id, method, params))

  def _run(self, link: _Link, token: object, request_id: int, method: str, params: dict) -> None:
    try:
      body = {"id": request_id, "result": self._dispatch(method, params)}
    except Exception as e:
      body = {"id": request_id, "error": str(e)}
    with self._lock:
      self._reply(link, token, body)
      self._running -= 1

  def _reply(self, link: _Link, token: object, body: dict) -> None:
    with self._lock:
      if token not in link.pending or self._links.get(link.id) is not link or link.phase != "session":
        return
      link.pending.discard(token)
      self._send_record(link, body)
