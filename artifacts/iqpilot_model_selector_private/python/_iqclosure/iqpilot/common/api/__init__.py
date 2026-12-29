import sys as _iq_sys, os as _iq_os
__path__ = list(__path__) + [_iq_d for _iq_d in (_iq_os.path.join(_iq_e, *__name__.split(".")) for _iq_e in _iq_sys.path
                                                  if isinstance(_iq_e, str) and _iq_e)
                             if _iq_os.path.isdir(_iq_d) and _iq_d not in __path__]
del _iq_sys, _iq_os
# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
import os
import unicodedata
from datetime import datetime, timedelta, UTC
from functools import lru_cache
from iqpilot.common import custodian_client
from iqpilot.system.hardware.hw import Paths
from iqpilot.system.version import get_version

KONN3KT_DEFAULT_HOST = 'https://api-iqlabs.konn3kt.com'
API_HOST = KONN3KT_DEFAULT_HOST
DEVICE_API_HOST = KONN3KT_DEFAULT_HOST


TLS_TRUST_VARIABLES = ("WEBSOCKET_CLIENT_CA_BUNDLE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "SSL_CERT_FILE", "SSL_CERT_DIR")


def scrub_tls_environment() -> None:
  for name in TLS_TRUST_VARIABLES:
    os.environ.pop(name, None)


scrub_tls_environment()


def konn3kt_ca_bundle() -> str:
  import certifi
  return certifi.where()


def konn3kt_ssl_context():
  import ssl
  context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
  context.minimum_version = ssl.TLSVersion.TLSv1_2
  context.load_verify_locations(cafile=konn3kt_ca_bundle())
  return context


def konn3kt_api_host() -> str:
  return KONN3KT_DEFAULT_HOST


KEYS = {"id_rsa": "RS256",
        "id_ecdsa": "ES256"}

_CUSTODIAN_KEY = object()
DEVICE_PERSIST_ROOTS = ("/persist", "/data/persist")
_IQKEEPER_SOCKET = "/run/iqkeeper/iqkeeper.sock"


def _custodian_available() -> bool:
  import stat
  try:
    return stat.S_ISSOCK(os.stat(_IQKEEPER_SOCKET).st_mode)
  except OSError:
    return False


def _custodian_sign_jwt(dongle_id: str, payload: dict, alg: str) -> str:
  return custodian_client.custodian_sign_jwt(dongle_id, payload, alg, _IQKEEPER_SOCKET)


def sign_device_jwt(dongle_id: str, payload: dict, alg: str, private_key=_CUSTODIAN_KEY) -> str:
  if private_key is _CUSTODIAN_KEY:
    return custodian_client.sign_device_jwt(dongle_id, payload, alg, custodian=_custodian_sign_jwt, socket_path=_IQKEEPER_SOCKET)
  return custodian_client.sign_device_jwt(dongle_id, payload, alg, key_text=private_key)


def _custodian_decrypt_token(envelope: str, scheme: str) -> str:
  import base64
  import json
  import socket
  nonce = base64.b64encode(os.urandom(16)).decode()
  packet = json.dumps({"v": 1, "op": "decrypt_token", "scheme": scheme or "", "envelope": envelope, "nonce": nonce}).encode()
  with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as sock:
    sock.settimeout(25.0)
    sock.connect(_IQKEEPER_SOCKET)
    sock.send(packet)
    reply_data = sock.recv(65536)
  reply = json.loads(reply_data) if reply_data else {}
  if reply.get("nonce") != nonce or not reply.get("ok"):
    raise PermissionError(f"custodian decrypt failed: {reply.get('error', 'unknown')}")
  return reply["token"]


def _key_identity(private_key) -> str:
  if private_key is _CUSTODIAN_KEY:
    return "custodian"
  if private_key is None:
    return "none"
  import hashlib
  material = private_key.encode() if isinstance(private_key, str) else repr(private_key).encode()
  return hashlib.sha256(material).hexdigest()


@lru_cache(maxsize=4)
def load_signing_key(private_key: str):
  try:
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    return load_pem_private_key(private_key.encode(), password=None)
  except Exception:
    return private_key


class BaseApi:
  def __init__(self, dongle_id, api_host, user_agent="openpilot-", *, transport=None):
    self.dongle_id = dongle_id
    self.api_host = api_host
    self.user_agent = user_agent
    self._transport = transport
    self.jwt_algorithm, self.private_key, _ = self.get_key_pair()

  def get(self, *args, **kwargs):
    return self.request('GET', *args, **kwargs)

  def post(self, *args, **kwargs):
    return self.request('POST', *args, **kwargs)

  def request_options(self, method, endpoint, *, timeout=None, access_token=None, json=None, **params):
    identity = unicodedata.normalize('NFD', f'{self.user_agent}{get_version()}')
    headers = {'User-Agent': ''.join(character for character in identity if 32 <= ord(character) <= 126)}
    if access_token is not None:
      headers['Authorization'] = f'JWT {access_token}'
    return {'method': method, 'url': f"{self.api_host.rstrip('/')}/{endpoint.lstrip('/')}",
            'timeout': timeout, 'headers': headers, 'json': json, 'params': params, 'verify': konn3kt_ca_bundle()}

  def request(self, method, endpoint, timeout=None, access_token=None, *, session=None, json=None, **params):
    options = self.request_options(method, endpoint, timeout=timeout, access_token=access_token, json=json, **params)
    transport = session if session is not None else self._transport
    if transport is None:
      import requests
      with requests.Session() as session:
        session.trust_env = False
        return session.request(**options)
    return transport.request(**options)

  def _get_token(self, payload_extra=None, expiry_hours=1, **extra_payload):
    now = datetime.now(UTC)
    lifetime = timedelta(hours=expiry_hours)
    payload = {
      'identity': self.dongle_id,
      'nbf': now,
      'iat': now,
      'exp': now + lifetime,
      **extra_payload
    }
    if payload_extra is not None:
      payload.update(payload_extra)
    if self.jwt_algorithm is None:
      raise PermissionError(f"{custodian_client.SIGN_REFUSAL}{custodian_client.NO_DEVICE_KEY}")
    signer = sign_device_jwt
    fixed = set(extra_payload) | set(payload_extra or ())
    key = custodian_client.token_cache_key(self.dongle_id, self.jwt_algorithm, _key_identity(self.private_key), payload,
                                           lifetime.total_seconds(), fixed)

    def sign():
      return signer(self.dongle_id, payload, self.jwt_algorithm, self.private_key)

    if key is None:
      return sign()
    return custodian_client.DEVICE_TOKENS.token(key, payload, sign, signer)

  @staticmethod
  def invalidate_tokens() -> None:
    custodian_client.invalidate_device_tokens()

  def get_token(self, payload_extra=None, expiry_hours=1):
    return self._get_token(payload_extra, expiry_hours)

  def api_get(self, endpoint, method='GET', timeout=None, access_token=None, session=None, json=None, **params):
    return self.request(method, endpoint, timeout, access_token, session=session, json=json, **params)

  @staticmethod
  def key_roots() -> list[str]:
    root = Paths.persist_root()
    if root not in DEVICE_PERSIST_ROOTS:
      return [root]
    return [root, *(other for other in DEVICE_PERSIST_ROOTS if other != root)]

  @staticmethod
  def key_paths():
    for root in BaseApi.key_roots():
      for key in KEYS:
        priv_path = root + f'/comma/{key}'
        yield key, priv_path, priv_path + '.pub'

  @staticmethod
  def get_key_pair() -> tuple[str, str | object, str] | tuple[None, None, None]:
    custodian = _custodian_available()
    for key, priv_path, pub_path in BaseApi.key_paths():
      if not os.path.isfile(priv_path) or not os.path.isfile(pub_path):
        continue
      try:
        with open(pub_path) as public:
          pub = public.read()
      except OSError:
        continue
      if custodian:
        return KEYS[key], _CUSTODIAN_KEY, pub
      try:
        with open(priv_path) as private:
          return KEYS[key], private.read(), pub
      except PermissionError:
        import time
        for _attempt in range(10):
          if _custodian_available():
            return KEYS[key], _CUSTODIAN_KEY, pub
          time.sleep(0.5)
        continue
    return None, None, None


class Api(BaseApi):
  def __init__(self, dongle_id, api_host=None):
    super().__init__(dongle_id, api_host or API_HOST)


def direct_session():
  import requests
  session = requests.Session()
  session.trust_env = False
  return session


class Konn3ktApi(BaseApi):
  def __init__(self, dongle_id):
    super().__init__(dongle_id, DEVICE_API_HOST, user_agent="konn3kt-device-", transport=direct_session())

  def get_token(self, expiry_hours=1):
    return super()._get_token(expiry_hours=expiry_hours)


def api_get(endpoint, method='GET', timeout=None, access_token=None, session=None, api_host=None, **params):
  return Api(None, api_host).api_get(endpoint, method, timeout, access_token, session, **params)


def get_key_pair() -> tuple[str, str | object, str] | tuple[None, None, None]:
  return BaseApi.get_key_pair()
