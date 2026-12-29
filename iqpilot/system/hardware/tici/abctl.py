#!/usr/bin/env python3
import struct
import sys
import os
import zlib
import ctypes
import fcntl
import hashlib
import uuid

SECTOR_SIZE = 4096

ATTR_PRIORITY_MASK = 0x3 << 48
ATTR_ACTIVE        = 1 << 50
ATTR_TRIES_MASK    = 0x7 << 51
ATTR_SUCCESS       = 1 << 54
ATTR_UNBOOTABLE    = 1 << 55

MAX_PRIORITY    = 3
MAX_RETRY_COUNT = 3

CAPABILITIES_FILES = ('/usr/share/iqos/abl_capabilities', os.path.join(os.path.dirname(os.path.realpath(__file__)), 'abl_capabilities'))
ABL_IMAGE_SIZE = 270336

AB_DEVICES = os.environ.get('ABCTL_AB_DEVICES', '/dev/sda,/dev/sde').split(',')
BOOT_DEVICE = os.environ.get('ABCTL_BOOT_DEVICE', '/dev/sde')

BOOT_LUN_A = 1
BOOT_LUN_B = 2

INACTIVE_GUID = '77036cd4-03d5-42bb-8ed1-37e5a88baa34'
INACTIVE_MARKERS = (INACTIVE_GUID, '4114b077-005d-4e12-ac8c-b493bda684fb')
FACTORY_GUIDS = {
  'system': '97d7b011-54da-4835-b3c4-917ad6e73d74',
  'aop': 'd69e90a5-4cab-0071-f6df-ab977f141a7f',
  'tz': 'a053aa7f-40b8-4b1c-ba08-2f68ac71a4f4',
  'hyp': 'e1a6a689-0c8d-4cc6-b4e8-55a4320fbd8a',
  'modem': 'ebd0a0a2-b9e5-4433-87c0-68b6b72699c7',
  'bluetooth': '6cb747f1-c2ef-4092-add0-ca39f79c7af4',
  'mdtpsecapp': 'ea02d680-8712-4552-a3be-e6087829c1e6',
  'mdtp': '3878408a-e263-4b67-b878-6340b35b11e3',
  'abl': 'bd6928a1-4ce0-a038-4f3a-1495e3eddffb',
  'dsp': '7efe5010-2a1a-4a1a-b8bc-990257813512',
  'keymaster': 'a11d2a7c-d82a-4c2f-8a01-1805240e6626',  # gitleaks:allow -- public Qualcomm partition type GUID
  'boot': '20117f86-e985-4357-b9ee-374bc1d8487d',
  'cmnlib': '73471795-ab54-43f9-a847-4f72ea5cbef5',
  'cmnlib64': '8ea64893-1267-4a1b-947c-7c362acaad2c',
  'devcfg': 'f65d4b16-343d-4e25-aafc-be99b6556a6d',
  'qupfw': '21d1219f-2ed1-4ab4-930a-41a16ae75f7f',
  'storsec': '02db45fe-ad1b-4cb6-aecc-0042c637defa',
  'ImageFv': '17911177-c9e6-4372-933c-804b678e666f',
}
FACTORY_ONLY = ('tz', 'hyp', 'keymaster', 'qupfw', 'storsec', 'cmnlib', 'cmnlib64', 'modem', 'dsp', 'bluetooth',
                'mdtp', 'mdtpsecapp', 'ImageFv')
SLOT_CHOSEN = ('boot', 'system')
PARTLABEL_DIR = os.environ.get('ABCTL_PARTLABEL_DIR', '/dev/disk/by-partlabel')
LOCK_FILE = os.environ.get('ABCTL_LOCK_FILE', '/run/abctl.lock')


def parse_slot_arg(value):
  if value == '0':
    return '_a'
  if value == '1':
    return '_b'
  raise ValueError(f"Invalid slot {value!r}: expected 0 or 1")


def boot_lun_for_slot(slot):
  if slot == '_a':
    return BOOT_LUN_A
  if slot == '_b':
    return BOOT_LUN_B
  raise ValueError(f"Invalid slot suffix {slot!r}")


def get_current_slot():
  with open('/proc/cmdline') as f:
    for part in f.read().split():
      if part.startswith('androidboot.slot_suffix='):
        return part.split('=')[1]
  raise RuntimeError("Could not determine boot slot")


def _read_gpt(f, header_lba):
  f.seek(header_lba * SECTOR_SIZE)
  header = bytearray(f.read(SECTOR_SIZE))
  if len(header) != SECTOR_SIZE or header[:8] != b'EFI PART':
    return None, None, 0, 0
  header_size = struct.unpack_from('<I', header, 12)[0]
  if not 92 <= header_size <= SECTOR_SIZE:
    raise RuntimeError("Invalid GPT header size")
  checked_header = bytearray(header[:header_size])
  expected_crc = struct.unpack_from('<I', checked_header, 16)[0]
  struct.pack_into('<I', checked_header, 16, 0)
  if zlib.crc32(checked_header) != expected_crc:
    raise RuntimeError("Invalid GPT header checksum")
  if struct.unpack_from('<Q', header, 24)[0] != header_lba:
    raise RuntimeError("Invalid GPT header location")
  part_lba = struct.unpack('<Q', header[72:80])[0]
  num_entries = struct.unpack('<I', header[80:84])[0]
  entry_size = struct.unpack('<I', header[84:88])[0]
  disk_size = f.seek(0, os.SEEK_END)
  entries_size = num_entries * entry_size
  if (num_entries == 0 or entry_size < 128 or entry_size % 128
      or part_lba * SECTOR_SIZE + entries_size > disk_size):
    raise RuntimeError("Invalid GPT partition table geometry")
  f.seek(part_lba * SECTOR_SIZE)
  entries = bytearray(f.read(entries_size))
  if len(entries) != entries_size or zlib.crc32(entries) != struct.unpack_from('<I', header, 88)[0]:
    raise RuntimeError("Invalid GPT partition table checksum")
  return header, entries, num_entries, entry_size


def _write_gpt(f, header_lba, header, entries):
  part_lba = struct.unpack('<Q', header[72:80])[0]
  entries_crc = zlib.crc32(entries) & 0xFFFFFFFF
  struct.pack_into('<I', header, 88, entries_crc)
  struct.pack_into('<I', header, 16, 0)
  header_size = struct.unpack('<I', header[12:16])[0]
  struct.pack_into('<I', header, 16, zlib.crc32(header[:header_size]) & 0xFFFFFFFF)
  f.seek(part_lba * SECTOR_SIZE)
  f.write(entries)
  _sync(f)
  f.seek(header_lba * SECTOR_SIZE)
  f.write(header)
  _sync(f)


def _sync(f):
  f.flush()
  os.fsync(f.fileno())
  if hasattr(os, 'posix_fadvise'):
    os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def _read_gpt_pair(f):
  primary = _read_gpt(f, 1)
  primary_header, _, primary_count, primary_entry_size = primary
  if primary_header is None:
    raise RuntimeError("Invalid primary GPT")

  backup_lba = struct.unpack('<Q', primary_header[32:40])[0]
  backup = _read_gpt(f, backup_lba)
  backup_header, _, backup_count, backup_entry_size = backup
  if backup_header is None:
    raise RuntimeError("Invalid backup GPT")
  if (primary_count, primary_entry_size) != (backup_count, backup_entry_size):
    raise RuntimeError("Primary and backup GPT geometry differ")

  return primary, backup_lba, backup


def _modify_entries(entries, num_entries, entry_size, slot, modify_fn):
  modified = False
  for i in range(num_entries):
    off = i * entry_size
    if entries[off:off+16] == b'\x00' * 16:
      continue
    name = entries[off+56:off+128].decode('utf-16-le').rstrip('\x00')
    if name.endswith(slot):
      attrs = struct.unpack('<Q', entries[off+48:off+56])[0]
      new_attrs = modify_fn(name, attrs)
      if new_attrs != attrs:
        struct.pack_into('<Q', entries, off+48, new_attrs)
        modified = True
  return modified


def get_gpt_active_slot():
  with open(BOOT_DEVICE, 'rb') as f:
    header, entries, num_entries, entry_size = _read_gpt(f, 1)
    if header is None:
      return None
    best_slot, best_priority = None, -1
    for i in range(num_entries):
      off = i * entry_size
      if entries[off:off+16] == b'\x00' * 16:
        continue
      name = entries[off+56:off+128].decode('utf-16-le').rstrip('\x00')
      if not name.startswith('boot_'):
        continue
      attrs = struct.unpack('<Q', entries[off+48:off+56])[0]
      active = (attrs >> 50) & 1
      priority = (attrs >> 48) & 0x3
      if active and priority > best_priority:
        best_priority = priority
        best_slot = '_' + name[-1]
    return best_slot


def get_boot_attributes():
  with open(BOOT_DEVICE, 'rb') as f:
    header, entries, num_entries, entry_size = _read_gpt(f, 1)
    if header is None:
      raise RuntimeError("Could not read GPT")
    out = {}
    for i in range(num_entries):
      off = i * entry_size
      if entries[off:off+16] == b'\x00' * 16:
        continue
      name = entries[off+56:off+128].decode('utf-16-le').rstrip('\x00')
      if name.startswith('boot_'):
        out['_' + name[-1]] = struct.unpack('<Q', entries[off+48:off+56])[0]
    return out


def describe_slot(slot, attrs):
  return (f"{slot[1]}: priority={(attrs >> 48) & 0x3} active={(attrs >> 50) & 1} "
          f"tries={(attrs >> 51) & 0x7} successful={(attrs >> 54) & 1} unbootable={(attrs >> 55) & 1}")


def modify_gpt_attributes(device, slot, modify_fn):
  rewrite_gpt(device, lambda entries, num_entries, entry_size:
              _modify_entries(entries, num_entries, entry_size, slot, modify_fn))


def rewrite_gpt(device, edit):
  with open(device, 'r+b') as f:
    primary, backup_lba, backup = _read_gpt_pair(f)
    primary_header, primary_entries, num_entries, entry_size = primary
    backup_header, backup_entries, _, _ = backup

    entries = bytearray(primary_entries)
    edit(entries, num_entries, entry_size)
    if entries == primary_entries and entries == backup_entries:
      return

    for header_lba, header in ((backup_lba, backup_header), (1, primary_header)):
      _write_gpt(f, header_lba, header, bytearray(entries))
      if _read_gpt(f, header_lba)[1] != entries:
        raise RuntimeError(f"{device}: GPT at LBA {header_lba} did not read back")


def repair_backup_gpt(device):
  with open(device, 'r+b') as f:
    primary_header, primary_entries, _, _ = _read_gpt(f, 1)
    if primary_header is None:
      raise RuntimeError("Invalid primary GPT")
    backup_lba = struct.unpack_from('<Q', primary_header, 32)[0]
    last_usable = struct.unpack_from('<Q', primary_header, 48)[0]
    backup_entries_lba = last_usable + 1
    f.seek(backup_lba * SECTOR_SIZE)
    old_backup = f.read(SECTOR_SIZE)
    if old_backup[:8] == b'EFI PART' and struct.unpack_from('<Q', old_backup, 24)[0] == backup_lba:
      old_entries_lba = struct.unpack_from('<Q', old_backup, 72)[0]
      if old_entries_lba > last_usable:
        backup_entries_lba = old_entries_lba
    if backup_lba <= last_usable:
      raise RuntimeError("backup GPT header would overlap usable sectors")
    if (backup_lba + 1) * SECTOR_SIZE > f.seek(0, os.SEEK_END):
      raise RuntimeError("backup GPT header would be past the end of the device")
    primary_entries_end = struct.unpack_from('<Q', primary_header, 72)[0] * SECTOR_SIZE + len(primary_entries)
    if backup_entries_lba * SECTOR_SIZE < max(primary_entries_end, 2 * SECTOR_SIZE):
      raise RuntimeError("backup GPT entries would overlap the primary GPT")
    if backup_entries_lba * SECTOR_SIZE + len(primary_entries) > backup_lba * SECTOR_SIZE:
      raise RuntimeError("backup GPT entries would overlap the backup header")
    backup_header = bytearray(primary_header)
    struct.pack_into('<Q', backup_header, 24, backup_lba)
    struct.pack_into('<Q', backup_header, 32, 1)
    struct.pack_into('<Q', backup_header, 72, backup_entries_lba)
    _write_gpt(f, backup_lba, backup_header, bytearray(primary_entries))
    f.flush()
    os.fsync(f.fileno())


def validate_slot_devices():
  for device in AB_DEVICES:
    with open(device, 'rb') as f:
      try:
        _read_gpt_pair(f)
        continue
      except RuntimeError as e:
        primary_header = _read_gpt(f, 1)[0]
        if primary_header is None:
          raise
        try:
          backup_valid = _read_gpt(f, struct.unpack_from('<Q', primary_header, 32)[0])[0] is not None
        except RuntimeError:
          backup_valid = False
        if backup_valid:
          raise
        print(f"{device}: backup GPT invalid ({e}), rebuilding it from the primary", file=sys.stderr)
    repair_backup_gpt(device)
    with open(device, 'rb') as f:
      _read_gpt_pair(f)


def modify_slot_attributes(slot, modify_fn):
  validate_slot_devices()
  for device in AB_DEVICES:
    modify_gpt_attributes(device, slot, modify_fn)


def mark_successful(name, attrs):
  return (attrs | ATTR_SUCCESS) & ~ATTR_UNBOOTABLE


def abl_capabilities(slot):
  try:
    with open(f'/dev/disk/by-partlabel/abl{slot}', 'rb') as f:
      digest = hashlib.sha256(f.read(ABL_IMAGE_SIZE)).hexdigest()
    for path in CAPABILITIES_FILES:
      if not os.path.exists(path):
        continue
      with open(path) as f:
        for line in f:
          parts = line.split()
          if len(parts) >= 2 and parts[0] == digest:
            return set(parts[1:])
  except OSError:
    pass
  return set()


def attribute_switch_supported():
  if os.environ.get('ABCTL_FORCE_ATTR_SWITCH') == '1':
    return True
  return all('attrswitch' in abl_capabilities(s) for s in ('_a', '_b'))


def switch_slot_attributes(slot, other, place_guids=False):
  def modify(name, attrs):
    if not name.startswith('boot'):
      return attrs
    if name.endswith(slot):
      return (attrs & ~(ATTR_PRIORITY_MASK | ATTR_ACTIVE | ATTR_TRIES_MASK | ATTR_SUCCESS | ATTR_UNBOOTABLE)) \
             | (MAX_PRIORITY << 48) | ATTR_ACTIVE | (MAX_RETRY_COUNT << 51)
    if name.endswith(other):
      return (attrs & ~(ATTR_PRIORITY_MASK | ATTR_ACTIVE)) | ((MAX_PRIORITY - 1) << 48)
    return attrs
  def edit(entries, num_entries, entry_size):
    changed = _modify_entries(entries, num_entries, entry_size, '', modify)
    return bool(place_guids and _place_entry_guids(entries, num_entries, entry_size, slot)) or changed
  rewrite_gpt(BOOT_DEVICE, edit)
  if place_guids and guid_slot(BOOT_DEVICE) != slot:
    raise RuntimeError(f"firmware GUIDs did not read back on slot {slot}: {guid_slot(BOOT_DEVICE)}")
  after = get_boot_attributes()
  want = (MAX_PRIORITY << 48) | ATTR_ACTIVE | (MAX_RETRY_COUNT << 51)
  if (after.get(slot, 0) & (ATTR_PRIORITY_MASK | ATTR_ACTIVE | ATTR_TRIES_MASK | ATTR_SUCCESS | ATTR_UNBOOTABLE)) != want:
    raise RuntimeError(f"slot {slot} attributes did not read back: {describe_slot(slot, after.get(slot, 0))}")
  if after.get(other, 0) & ATTR_ACTIVE:
    raise RuntimeError(f"slot {other} is still active: {describe_slot(other, after.get(other, 0))}")


def _swap_entry_guids(entries, num_entries, entry_size):
  pairs = {}
  for i in range(num_entries):
    off = i * entry_size
    if entries[off:off+16] == b'\x00' * 16:
      continue
    name = entries[off+56:off+128].decode('utf-16-le').rstrip('\x00')
    if name.endswith('_a') or name.endswith('_b'):
      pairs.setdefault(name[:-2], {})[name[-1]] = off

  modified = False
  for slots in pairs.values():
    if 'a' in slots and 'b' in slots:
      a, b = slots['a'], slots['b']
      temp = bytes(entries[a:a+16])
      entries[a:a+16] = entries[b:b+16]
      entries[b:b+16] = temp
      modified = True
  return modified


def _ab_pairs(entries, num_entries, entry_size):
  pairs = {}
  for i in range(num_entries):
    off = i * entry_size
    if entries[off:off+16] == b'\x00' * 16:
      continue
    name = entries[off+56:off+128].decode('utf-16-le').rstrip('\x00')
    if name[-2:] in ('_a', '_b'):
      pairs.setdefault(name[:-2], {})[name[-1]] = off
  return {base: offs for base, offs in pairs.items() if len(offs) == 2}


def _real_guid(base, guid_a, guid_b):
  if guid_a == guid_b:
    return None
  markers = {uuid.UUID(g).bytes_le for g in INACTIVE_MARKERS}
  own = [g for g in (guid_a, guid_b) if g not in markers]
  factory = uuid.UUID(FACTORY_GUIDS[base]).bytes_le if base in FACTORY_GUIDS else None
  if len(own) == 2 and factory in own:
    own = [factory]
  if len(own) != 1:
    raise RuntimeError(f"{base}: cannot tell which copy carries the partition's own GUID")
  return own[0]


def _guid_holders(entries, num_entries, entry_size):
  out = {}
  for base, offs in _ab_pairs(entries, num_entries, entry_size).items():
    guids = {s: bytes(entries[off:off+16]) for s, off in offs.items()}
    real = _real_guid(base, guids['a'], guids['b'])
    if real is not None:
      out[base] = next((s for s, g in guids.items() if g == real), None)
  return out


def _place_entry_guids(entries, num_entries, entry_size, slot):
  inactive = uuid.UUID(INACTIVE_GUID).bytes_le
  changed = []
  for base, offs in _ab_pairs(entries, num_entries, entry_size).items():
    real = _real_guid(base, bytes(entries[offs['a']:offs['a']+16]), bytes(entries[offs['b']:offs['b']+16]))
    if real is None:
      continue
    for s, off in offs.items():
      want = real if s == slot[1] else inactive
      if entries[off:off+16] != want:
        entries[off:off+16] = want
        changed.append(f"{base}_{s}")
  return changed


def guid_holders(device):
  with open(device, 'rb') as f:
    _, entries, num_entries, entry_size = _read_gpt(f, 1)
    if entries is None:
      raise RuntimeError(f"{device}: no primary GPT")
    return _guid_holders(entries, num_entries, entry_size)


def guid_slot(*devices):
  holders = set()
  for device in devices or AB_DEVICES:
    holders |= set(guid_holders(device).values())
  return f"_{holders.pop()}" if len(holders) == 1 and None not in holders else None


def place_slot_guids(device, slot):
  changed = set()
  def edit(entries, num_entries, entry_size):
    names = _place_entry_guids(entries, num_entries, entry_size, slot)
    changed.update(names)
    return bool(names)
  rewrite_gpt(device, edit)
  return sorted(changed)


def _partition_digest(name):
  h = hashlib.sha256()
  with open(os.path.join(PARTLABEL_DIR, name), 'rb') as f:
    for chunk in iter(lambda: f.read(1 << 20), b''):
      h.update(chunk)
  return h.digest()


def _partition_size(name):
  with open(os.path.join(PARTLABEL_DIR, name), 'rb') as f:
    return f.seek(0, os.SEEK_END)


def differing_copies(bases):
  return [b for b in bases if _partition_digest(f"{b}_a") != _partition_digest(f"{b}_b")]


def sync_factory_firmware(bases):
  holders = guid_holders(BOOT_DEVICE)
  synced = []
  for base in differing_copies([b for b in bases if b in FACTORY_ONLY]):
    live = holders.get(base)
    if live is None:
      raise RuntimeError(f"{base}: neither copy carries its own GUID, so neither is known to be the live one")
    spare = 'b' if live == 'a' else 'a'
    sizes = {s: _partition_size(f"{base}_{s}") for s in (live, spare)}
    if len(set(sizes.values())) != 1:
      raise RuntimeError(f"{base}: the two copies are different sizes ({sizes})")
    with open(os.path.join(PARTLABEL_DIR, f"{base}_{live}"), 'rb') as src, \
         open(os.path.join(PARTLABEL_DIR, f"{base}_{spare}"), 'r+b') as dst:
      for chunk in iter(lambda: src.read(1 << 20), b''):
        dst.write(chunk)
      _sync(dst)
    if _partition_digest(f"{base}_{spare}") != _partition_digest(f"{base}_{live}"):
      raise RuntimeError(f"{base}_{spare} did not read back after copying {base}_{live} over it")
    synced.append(f"{base}_{spare}")
  return synced


def attribute_switch_to(slot):
  return os.environ.get('ABCTL_FORCE_ATTR_SWITCH') == '1' or 'attrswitch' in abl_capabilities(slot)


def firmware_moves_to(slot):
  moves = set()
  for device in AB_DEVICES:
    moves |= {base for base, holder in guid_holders(device).items() if holder != slot[1]}
  return sorted(moves - set(SLOT_CHOSEN))


def place_off_boot_lun(slot):
  moved = []
  for device in AB_DEVICES:
    if device != BOOT_DEVICE:
      moved += place_slot_guids(device, slot)
  return moved


def swap_slot_guids(device):
  rewrite_gpt(device, _swap_entry_guids)


def _find_boot_sg_dev():
  try:
    for name in os.listdir('/sys/block/sdb/device/scsi_generic'):
      return f'/dev/{name}'
  except OSError:
    return None


def _set_boot_lun_ufs_ioctl(lun_id):
  sg_dev = _find_boot_sg_dev()
  if sg_dev is None:
    return False
  UFS_IOCTL_QUERY = 0x5388
  UPIU_QUERY_OPCODE_WRITE_ATTR = 0x4
  buf = bytearray(12)
  struct.pack_into('<I', buf, 0, UPIU_QUERY_OPCODE_WRITE_ATTR)
  buf[4] = 0x0
  buf[7] = 4
  struct.pack_into('<I', buf, 8, lun_id)
  fd = os.open(sg_dev, os.O_RDWR)
  try:
    fcntl.ioctl(fd, UFS_IOCTL_QUERY, buf, True)
  except OSError:
    return False
  finally:
    os.close(fd)
  return True


def _set_boot_lun_bsg(lun_id):
  bsg_dev = None
  try:
    for name in os.listdir('/dev/bsg'):
      if name in ('ufs-bsg', 'ufs-bsg0'):
        bsg_dev = f'/dev/bsg/{name}'
        break
  except OSError:
    pass
  if bsg_dev is None:
    return False

  SG_IO = 0x2285

  req = bytearray(36)
  struct.pack_into('<I', req, 0, 0x16)
  struct.pack_into('>I', req, 4, 0x16 << 24)
  struct.pack_into('>I', req, 8, 0x81 << 16)
  req[16] = 0x4
  req[17] = 0x0
  struct.pack_into('>I', req, 24, lun_id)

  rsp = bytearray(40)

  req_c = (ctypes.c_ubyte * len(req)).from_buffer(req)
  rsp_c = (ctypes.c_ubyte * len(rsp)).from_buffer(rsp)

  sg = bytearray(160)
  struct.pack_into('=i', sg, 0, ord('Q'))
  struct.pack_into('=I', sg, 4, 0)
  struct.pack_into('=I', sg, 8, 2)
  struct.pack_into('=I', sg, 12, len(req))
  struct.pack_into('=Q', sg, 16, ctypes.addressof(req_c))
  struct.pack_into('=I', sg, 44, len(rsp))
  struct.pack_into('=Q', sg, 48, ctypes.addressof(rsp_c))
  struct.pack_into('=I', sg, 88, 10000)

  fd = os.open(bsg_dev, os.O_RDWR)
  try:
    fcntl.ioctl(fd, SG_IO, sg, True)
  except OSError:
    return False
  finally:
    os.close(fd)

  info = struct.unpack_from('=I', sg, 124)[0]
  driver_status, transport_status, device_status = struct.unpack_from('=III', sg, 108)
  response_len = struct.unpack_from('=I', sg, 132)[0]
  result = struct.unpack_from('<I', rsp, 0)[0]
  if info or result or driver_status or transport_status or device_status or response_len != len(rsp):
    raise RuntimeError(
      f"UFS BSG ioctl failed: info={info}, result={result}, driver={driver_status}, "
      f"transport={transport_status}, device={device_status}, response_len={response_len}")
  if rsp[8] != 0x36 or rsp[14] != 0 or rsp[20:24] != req[16:20]:
    raise RuntimeError("UFS BSG boot-LUN write returned an invalid query response")
  return True


def set_boot_lun(lun_id):
  if os.environ.get('ABCTL_NO_LUN') == '1':
    print(f"(test) boot lun {lun_id} not written")
    return
  if _set_boot_lun_ufs_ioctl(lun_id):
    return
  if _set_boot_lun_bsg(lun_id):
    return
  raise RuntimeError("Cannot set boot LUN: no working UFS ioctl or BSG device found")


def main():
  if os.geteuid() != 0 and len(sys.argv) >= 2 and sys.argv[1] in ('--set_success', '--set_active', '--set_unbootable'):
    os.execvp('sudo', ['sudo', '-n', sys.executable, os.path.realpath(__file__), *sys.argv[1:]])

  if len(sys.argv) < 2:
    print("Usage: abctl <command>")
    print("  --boot_slot            Print current boot slot")
    print("  --set_success          Mark current slot as successful")
    print("  --set_active <0|1>     Set active slot (0=a, 1=b)")
    print("  --set_unbootable <0|1> Mark slot as unbootable (0=a, 1=b)")
    print("  --is_successful        Exit 0 if the booted slot is marked successful")
    print("  --slot_status          Print the boot flags of both slots")
    print("  --capabilities         Print what the loader in each abl partition supports")
    print("  --align                Move the firmware GUIDs to the booted slot where that changes no firmware")
    print("  --guid_slot            Print which slot the firmware loads from, or 'mixed'")
    sys.exit(1)

  cmd = sys.argv[1]
  if cmd in ('--set_success', '--set_active', '--set_unbootable', '--align'):
    lock = open(LOCK_FILE, 'a')
    try:
      fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if cmd == '--align' else 0))
    except BlockingIOError:
      print("another slot change is running; leaving the GUIDs alone")
      sys.exit(0)

  if cmd == '--boot_slot':
    print(get_current_slot())

  elif cmd == '--is_successful':
    attrs = get_boot_attributes().get(get_current_slot())
    if attrs is None:
      print("no boot partition for the booted slot", file=sys.stderr)
      sys.exit(2)
    successful = bool(attrs & ATTR_SUCCESS)
    print(int(successful))
    sys.exit(0 if successful else 1)

  elif cmd == '--slot_status':
    for slot, attrs in sorted(get_boot_attributes().items()):
      print(describe_slot(slot, attrs))

  elif cmd == '--set_success':
    modify_slot_attributes(get_current_slot(), mark_successful)

  elif cmd == '--set_active' and len(sys.argv) == 3:
    try:
      slot = parse_slot_arg(sys.argv[2])
    except ValueError as e:
      print(e, file=sys.stderr)
      sys.exit(1)
    other = '_b' if slot == '_a' else '_a'
    validate_slot_devices()

    if attribute_switch_to(slot):
      current = get_gpt_active_slot()
      if current is None:
        raise RuntimeError("Cannot set active slot: GPT has no active boot slot")
      set_boot_lun(boot_lun_for_slot(current))
      synced = sync_factory_firmware(firmware_moves_to(slot))
      if synced:
        print(f"copied the live factory firmware over {', '.join(synced)}")
      place_off_boot_lun(slot)
      switch_slot_attributes(slot, other, place_guids=True)
      set_boot_lun(boot_lun_for_slot(slot))
      print(f"attribute switch: {describe_slot(slot, get_boot_attributes()[slot])}")
      print(f"firmware slot: {(guid_slot() or 'mixed').lstrip('_')}")
      print(f"setting xbl{slot} lun as boot lun")
      sys.exit(0)

    def activate(name, attrs):
      if name.startswith('boot'):
        return (attrs & ~(ATTR_PRIORITY_MASK | ATTR_ACTIVE | ATTR_TRIES_MASK | ATTR_SUCCESS | ATTR_UNBOOTABLE)) \
               | (MAX_PRIORITY << 48) | ATTR_ACTIVE | (MAX_RETRY_COUNT << 51)
      return attrs | ATTR_ACTIVE

    def deactivate(name, attrs):
      if name.startswith('boot'):
        return (attrs & ~(ATTR_PRIORITY_MASK | ATTR_ACTIVE)) | ((MAX_PRIORITY - 1) << 48)
      return attrs & ~ATTR_ACTIVE

    current = get_gpt_active_slot()
    if current is None:
      raise RuntimeError("Cannot set active slot: GPT has no active boot slot")

    set_boot_lun(boot_lun_for_slot(current))

    if current != slot:
      for dev in AB_DEVICES:
        swap_slot_guids(dev)

    modify_slot_attributes(slot, activate)
    modify_slot_attributes(other, deactivate)

    set_boot_lun(boot_lun_for_slot(slot))
    print(f"setting xbl{slot} lun as boot lun")

  elif cmd == '--is_bootable' and len(sys.argv) == 3:
    try:
      slot = parse_slot_arg(sys.argv[2])
    except ValueError as e:
      print(e, file=sys.stderr)
      sys.exit(1)
    attrs = get_boot_attributes().get(slot)
    if attrs is None:
      print("no boot partition for that slot", file=sys.stderr)
      sys.exit(2)
    ok = bool(attrs & ATTR_SUCCESS) and not bool(attrs & ATTR_UNBOOTABLE)
    print(int(ok))
    sys.exit(0 if ok else 1)

  elif cmd == '--capabilities':
    for s_ in ('_a', '_b'):
      print(f"{s_[1]}: {' '.join(sorted(abl_capabilities(s_))) or 'legacy (guid swap)'}")
    print(f"attribute switch: {int(attribute_switch_supported())}")

  elif cmd == '--guid_slot':
    slot = guid_slot()
    print(slot[1] if slot else 'mixed')
    sys.exit(0 if slot else 1)

  elif cmd == '--align':
    booted = get_current_slot()
    if get_gpt_active_slot() != booted:
      print(f"a switch away from {booted[1]} is pending; leaving the GUIDs alone")
      sys.exit(0)
    if not attribute_switch_to(booted):
      print("the booted slot's loader is not ours; leaving the GUIDs alone")
      sys.exit(0)
    moves = firmware_moves_to(booted)
    if not moves and guid_slot() == booted:
      print(f"firmware slot: {booted[1]}")
      sys.exit(0)
    synced = sync_factory_firmware(moves)
    if synced:
      print(f"copied the live factory firmware over {', '.join(synced)}")
    differ = differing_copies(moves)
    if differ:
      print(f"firmware differs between the slots ({', '.join(differ)}); leaving the GUIDs alone", file=sys.stderr)
      sys.exit(1)
    moved = place_off_boot_lun(booted) + place_slot_guids(BOOT_DEVICE, booted)
    print(f"moved {', '.join(moved) or 'nothing'}; firmware slot: {(guid_slot() or 'mixed').lstrip('_')}")

  elif cmd == '--other_slot':
    print('1' if get_current_slot() == '_a' else '0')

  elif cmd == '--set_unbootable' and len(sys.argv) == 3:
    try:
      slot = parse_slot_arg(sys.argv[2])
    except ValueError as e:
      print(e, file=sys.stderr)
      sys.exit(1)
    modify_slot_attributes(slot, lambda name, a: a | ATTR_UNBOOTABLE)

  else:
    print(f"Unknown: {cmd}", file=sys.stderr)
    sys.exit(1)


if __name__ == '__main__':
  main()
