import glob
import ipaddress
import os
import subprocess
import sys
import time
from functools import cached_property, lru_cache
from pathlib import Path

from iqpilot.cereal import log
from iqpilot.common.utils import sudo_read, sudo_write, on_mainline_kernel
from iqpilot.common.gpio import gpio_set, gpio_init, get_irqs_for_action
from iqpilot.system.hardware.base import HardwareBase, LPABase, ThermalConfig, ThermalZone
from iqpilot.system.hardware.tici.pins import GPIO
from iqpilot.system.hardware.tici.amplifier import Amplifier

MODEMD_STATE = "/run/iq-modem/state.json"
DWC3_DRIVER = "/sys/bus/platform/drivers/dwc3"
SHARED_CORES_HELPER = "/usr/libexec/iqos/iq-shared-cores"
USB_HOST_HELPER = "/usr/libexec/iqos/iq-usb-host"
RESET_STAGE_PARENT = "/tmp"
RESET_STAGE_PREFIX = "iq_reset."
RESET_UI_ENV = "IQ_RESET_UI"
RESET_UI_TEST_ENV = "IQ_RESET_UI_TEST"
RESET_UI_DIRS = ("assets", "assets/fonts", "assets/icons_mici", "assets/icons_mici/setup", "assets/icons_mici/setup/reset",
                 "assets/icons_mici/setup/small_slider")
RESET_UI_ASSETS = ("fonts/Oxanium-SemiBold.fnt", "fonts/Oxanium-SemiBold.png", "fonts/Inter-Bold.fnt", "fonts/Inter-Bold.png", "fonts/Inter-Regular.fnt", "fonts/Inter-Regular.png",
                   "fonts/Inter-Medium.fnt", "fonts/Inter-Medium.png", "icons_mici/setup/reset/small_button.png",
                   "icons_mici/setup/reset/small_button_pressed.png", "icons_mici/setup/reset/wide_button.png",
                   "icons_mici/setup/reset/wide_button_pressed.png", "icons_mici/setup/small_slider/slider_bg.png",
                   "icons_mici/setup/small_slider/slider_red_circle.png", "icons_mici/setup/small_slider/slider_arrow.png")
RESET_UI_SCRIPT = 'timeout --foreground -k 10 1800 "$0/reset" --reset format --assets "$0/assets"; touch /data/__system_reset__; sync; exec sudo -n reboot'


def reset_ui_binary(basedir: str) -> str:
  override = os.environ.get(RESET_UI_ENV)
  if override and os.environ.get(RESET_UI_TEST_ENV) == "1":
    return override
  return os.path.join(basedir, "iqpilot", "talos", "ui", "onroad", "native", "iqonroad")


def clear_old_stages(parent: str, prefix: str) -> None:
  import shutil
  import stat
  for name in os.listdir(parent):
    if not name.startswith(prefix):
      continue
    path = os.path.join(parent, name)
    st = os.lstat(path)
    if stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid():
      shutil.rmtree(path, ignore_errors=True)


def private_stage(parent: str, prefix: str) -> str:
  import stat
  import tempfile
  stage = tempfile.mkdtemp(prefix=prefix, dir=parent)
  st = os.lstat(stage)
  if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
    raise PermissionError(f"{stage} is not a private directory")
  return stage


def copy_new(src: str, dst: str, mode: int) -> None:
  import shutil
  with open(src, "rb") as fin, open(dst, "xb") as fout:
    os.fchmod(fout.fileno(), mode)
    shutil.copyfileobj(fin, fout)


def _scan_wifi(interface="wlan0"):
  result = []
  try:
    r = subprocess.check_output(["iwlist", interface, "scan"], encoding='utf8')

    mac = None
    for line in r.split('\n'):
      if "Address" in line:
        if mac is not None:
          result.append({"mac": mac})
          mac = None

        mac = line.split(' ')[-1]
      elif "dBm" in line:
        try:
          level = line.split('Signal level=')[1]
          rss = int(level.split(' ')[0])
          result.append({"mac": mac, "rss": rss})
          mac = None
        except ValueError:
          continue

    if mac is not None:
      result.append({"mac": mac})

    return result

  except Exception:
    return None


def usb_host_controller() -> str | None:
  for path in sorted(glob.glob(f"{DWC3_DRIVER}/*.usb")):
    if glob.glob(f"{path}/xhci-hcd.*"):
      return os.path.basename(path)
  return None


def modemd_state() -> dict | None:
  try:
    import json
    from iqpilot.system.daemon_client import open_regular
    with open_regular(MODEMD_STATE) as f:
      st = json.load(f)
  except (OSError, ValueError):
    return None
  if time.time() - float(st.get("updated", 0)) > 15:
    return None
  return st


def modem_resting() -> bool:
  rest = (modemd_state() or {}).get("rest") or {}
  return rest.get("state") in ("resting", "entering")


def networkd_state() -> dict | None:
  if not on_mainline_kernel():
    return None
  try:
    from iqpilot.system.network import client as iq_network
    return iq_network.state()
  except Exception:
    return None

KGSL_PATH = "/sys/class/kgsl/kgsl-3d0"
MAINLINE_GPU_DEVFREQ = "/sys/class/devfreq/5000000.gpu"
MAINLINE_ONROAD_MAX_FREQ_KHZ = {"0": 1478400, "4": 1766400}
POWER_SENSOR_DEVICE = "/sys/bus/i2c/devices/0-0040/hwmon"


def power_sensor_hwmon() -> str:
  candidates = sorted(glob.glob(f"{POWER_SENSOR_DEVICE}/hwmon*"))
  return candidates[0] if candidates else POWER_SENSOR_DEVICE

IR_LED_DIR = "/sys/class/leds/ir:flash"

IOS_HOTSPOT_NETWORK = ipaddress.ip_network("172.20.10.0/28")


def on_ios_hotspot(ip: str) -> bool:
  try:
    return ipaddress.ip_address(ip) in IOS_HOTSPOT_NETWORK
  except ValueError:
    return False


NetworkType = log.DeviceState.NetworkType
NetworkStrength = log.DeviceState.NetworkStrength

@lru_cache
def backlight_dir() -> str:
  preferred = "/sys/class/backlight/panel0-backlight"
  if os.path.isdir(preferred):
    return preferred
  found = sorted(glob.glob("/sys/class/backlight/*"))
  return found[0] if found else preferred


def affine_irq(val, action):
  irqs = get_irqs_for_action(action)
  if len(irqs) == 0:
    return

  for i in irqs:
    sudo_write(str(val), f"/proc/irq/{i}/smp_affinity_list")

@lru_cache
@lru_cache
def _void_os() -> bool:
  try:
    with open("/etc/os-release") as f:
      return any(line.strip().replace('"', "") == "ID=void" for line in f)
  except OSError:
    return False


def get_device_type():
  try:
    with open("/sys/firmware/devicetree/base/model") as f:
      model = f.read().strip('\x00')
  except FileNotFoundError:
    return "unknown"
  return model.split('comma ')[-1]

SIM_MISS_GRACE_S = 20.0
SIM_READ_RETRIES = 3
SIM_READ_RETRY_S = 2.0
SIM_REARM_ATTEMPTS = 10
SIM_REARM_RETRY_S = 3.0

class Tici(HardwareBase):
  @cached_property
  def amplifier(self):
    if self.get_device_type() == "mici":
      return None
    if os.path.exists('/tmp/lite_hw') or os.environ.get('LITE') == '1':
      return None
    return Amplifier()

  def get_os_version(self):
    with open("/VERSION") as f:
      return f.read().strip()

  def get_device_type(self):
    return get_device_type()

  def reboot(self, reason=None):
    subprocess.check_output(["sudo", "-n", "reboot"])

  def uninstall(self):
    if on_mainline_kernel():
      self._erase_with_tree_reset()
    Path("/data/__system_reset__").touch()
    os.sync()
    self.reboot()

  def _erase_with_tree_reset(self):
    try:
      binary = reset_ui_binary(str(Path(__file__).resolve().parents[4]))
      assets = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(binary)))), "assets")
      clear_old_stages(RESET_STAGE_PARENT, RESET_STAGE_PREFIX)
      stage = private_stage(RESET_STAGE_PARENT, RESET_STAGE_PREFIX)
      for directory in RESET_UI_DIRS:
        Path(stage, directory).mkdir(mode=0o700)
      copy_new(binary, os.path.join(stage, "reset"), 0o700)
      for name in RESET_UI_ASSETS:
        copy_new(os.path.join(assets, name), os.path.join(stage, "assets", name), 0o600)
    except Exception:
      return
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    os.chdir("/")
    os.execve("/bin/sh", ["/bin/sh", "-c", RESET_UI_SCRIPT, stage], env)

  def get_serial(self):
    return self.get_cmdline()['androidboot.serialno']

  def get_voltage(self):
    return self.read_param_file(f"{power_sensor_hwmon()}/in1_input", int)

  def get_current(self):
    return self.read_param_file(f"{power_sensor_hwmon()}/curr1_input", int)

  def set_ir_power(self, percent: int):
    if self.get_device_type() in ("tici", "tizi"):
      return

    if os.path.isdir(IR_LED_DIR):
      max_brightness = self.read_param_file(f"{IR_LED_DIR}/max_brightness", int, 255)
      with open(f"{IR_LED_DIR}/brightness", "w") as f:
        f.write(f"{int(min(max(percent, 0), 100) / 100 * max_brightness)}\n")
      return

    value = int((percent / 100) * 300)
    with open("/sys/class/leds/led:switch_2/brightness", "w") as f:
      f.write("0\n")
    with open("/sys/class/leds/led:torch_2/brightness", "w") as f:
      f.write(f"{value}\n")
    with open("/sys/class/leds/led:switch_2/brightness", "w") as f:
      f.write(f"{value}\n")

  def _modemd_network_type(self):
    st = modemd_state()
    if not st or st.get("data") != "connected":
      return NetworkType.none
    return {"lte": NetworkType.cell4G, "umts": NetworkType.cell3G}.get(st.get("access_technology"), NetworkType.cell2G)

  def get_network_type(self):
    wifi = (networkd_state() or {}).get("wifi", {})
    if wifi.get("connected") and wifi.get("ip"):
      return NetworkType.wifi
    return self._modemd_network_type()

  def get_sim_info(self):
    st = modemd_state() or {}
    sim = st.get("sim") or {}
    reg = st.get("registration") or {}
    mcc, mnc = reg.get("mcc"), reg.get("mnc")
    return {
      'sim_id': st.get("iccid", ""),
      'mcc_mnc': f"{mcc}{mnc:02d}" if mcc is not None and mnc is not None else None,
      'network_type': ["Unknown"] if not sim.get("present") else [st.get("access_technology", "unknown").upper()],
      'sim_state': ["READY"] if sim.get("present") else ["ABSENT"],
      'data_connected': st.get("data") == "connected",
    }

  def get_sim_lpa(self) -> LPABase:
    from iqpilot.system.hardware.tici.lpa import TiciLPA
    return TiciLPA()

  def get_imei(self, slot):
    if slot != 0:
      return ""

    return str(((modemd_state() or {}).get("modem") or {}).get("imei", ""))

  def get_network_info(self):
    if modem_resting():
      return getattr(self, "_rest_network_info", None)
    info = self._read_network_info()
    self._rest_network_info = info
    return info

  def _read_network_info(self):
    if self.get_device_type() == "mici":
      return None
    try:
      info = " ".join(self._at_lines("AT+QNWINFO"))
      extra = " ".join(self._at_lines('AT+QENG="servingcell"'))
      st = modemd_state() or {}
      state = "CONNECTED" if st.get("data") == "connected" else (
        "REGISTERED" if (st.get("registration") or {}).get("registration") == 1 else "SEARCHING")
    except Exception:
      return None

    if info and info.startswith('+QNWINFO: '):
      info = info.replace('+QNWINFO: ', '').replace('"', '').split(',')
      extra = "" if extra is None else extra.replace('+QENG: "servingcell",', '').replace('"', '')

      if len(info) != 4:
        return None

      technology, operator, band, channel = info

      return({
        'technology': technology,
        'operator': operator,
        'band': band,
        'channel': int(channel),
        'extra': extra,
        'state': state,
      })
    else:
      return None

  def parse_strength(self, percentage):
    if percentage < 25:
      return NetworkStrength.poor
    elif percentage < 50:
      return NetworkStrength.moderate
    elif percentage < 75:
      return NetworkStrength.good
    else:
      return NetworkStrength.great

  def get_network_strength(self, network_type):
    network_strength = NetworkStrength.unknown

    try:
      if network_type == NetworkType.none:
        pass
      elif network_type == NetworkType.wifi:
        network_strength = self.parse_strength(int((networkd_state() or {}).get("wifi", {}).get("signal", 0)))
      else:
        network_strength = self.parse_strength(int((modemd_state() or {}).get("signal_quality", 0)))
    except Exception:
      pass

    return network_strength

  def get_network_metered(self, network_type) -> bool:
    if network_type == NetworkType.wifi:
      state = networkd_state() or {}
      connected = [n for n in state.get("networks", []) if n.get("connected")]
      if any(n.get("metered") == "yes" for n in connected):
        return True
      if connected and all(n.get("metered") in (None, "unknown") for n in connected):
        return on_ios_hotspot((state.get("wifi") or {}).get("ip", ""))
      return False
    if network_type in [NetworkType.cell2G, NetworkType.cell3G, NetworkType.cell4G, NetworkType.cell5G]:
      from iqpilot.common.params import Params
      return Params().get_bool("GsmMetered")
    return super().get_network_metered(network_type)

  def _at_lines(self, cmd: str, timeout: float = 5.0) -> list[str]:
    from iqpilot.system.modem.at import AtPort
    with AtPort(timeout=timeout) as at:
      return at.command(cmd)

  def get_modem_version(self):
    return ((modemd_state() or {}).get("modem") or {}).get("revision")

  def get_modem_temperatures(self):
    if modem_resting():
      return list(getattr(self, "_rest_modem_temps", []))
    try:
      temps = next(ln for ln in self._at_lines("AT+QTEMP", timeout=1.0) if ln.startswith("+QTEMP"))
      self._rest_modem_temps = list(filter(lambda t: t != 255, map(int, temps.split(' ')[1].split(','))))
      return list(self._rest_modem_temps)
    except Exception:
      return []


  def get_current_power_draw(self):
    return (self.read_param_file(f"{power_sensor_hwmon()}/power1_input", int) / 1e6)

  def get_som_power_draw(self):
    return (self.read_param_file("/sys/class/power_supply/bms/voltage_now", int) * self.read_param_file("/sys/class/power_supply/bms/current_now", int) / 1e12)

  def shutdown(self):
    subprocess.run(["sudo", "-n", "poweroff"], check=False)

  def get_thermal_config(self):
    intake, exhaust, case = None, None, None
    if self.get_device_type() == "mici":
      case = ThermalZone("case")
      intake = ThermalZone("intake")
      exhaust = ThermalZone("exhaust")
    return ThermalConfig(cpu=[ThermalZone(f"cpu{i}-silver-usr") for i in range(4)] +
                             [ThermalZone(f"cpu{i}-gold-usr") for i in range(4)],
                         gpu=[ThermalZone("gpu0-usr"), ThermalZone("gpu1-usr")],
                         dsp=ThermalZone("compute-hvx-usr"),
                         memory=ThermalZone("ddr-usr"),
                         pmic=[ThermalZone("pm8998_tz"), ThermalZone("pm8005_tz")],
                         intake=intake,
                         exhaust=exhaust,
                         case=case)

  def set_display_power(self, on) -> bool:
    off = "1" if _void_os() else "4"
    try:
      with open(f"{backlight_dir()}/bl_power", "w") as f:
        f.write("0" if on else off)
    except Exception:
      return False
    return True

  def set_screen_brightness(self, percentage) -> bool:
    try:
      with open(f"{backlight_dir()}/max_brightness") as f:
        max_brightness = float(f.read().strip())

      val = int(percentage * (max_brightness / 100.))
      with open(f"{backlight_dir()}/brightness", "w") as f:
        f.write(str(val))
    except Exception:
      return False
    return True

  def get_screen_brightness(self):
    try:
      with open(f"{backlight_dir()}/max_brightness") as f:
        max_brightness = float(f.read().strip())

      with open(f"{backlight_dir()}/brightness") as f:
        return int(float(f.read()) / (max_brightness / 100.))
    except Exception:
      return 0

  def set_power_save(self, powersave_enabled, amplifier=True):
    if amplifier and self.amplifier is not None:
      self.amplifier.set_global_shutdown(amp_disabled=powersave_enabled)
      if not powersave_enabled:
        self.amplifier.initialize_configuration(self.get_device_type())


    for i in range(4, 8):
      val = '0' if powersave_enabled else '1'
      sudo_write(val, f'/sys/devices/system/cpu/cpu{i}/online')
    if not powersave_enabled and on_mainline_kernel():
      subprocess.Popen(["sudo", "-n", SHARED_CORES_HELPER],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    for n in ('0', '4'):
      if powersave_enabled and n == '4':
        continue
      gov = 'ondemand' if powersave_enabled else 'performance'
      sudo_write(gov, f'/sys/devices/system/cpu/cpufreq/policy{n}/scaling_governor')
      if on_mainline_kernel():
        policy = f'/sys/devices/system/cpu/cpufreq/policy{n}'
        try:
          with open(f'{policy}/cpuinfo_max_freq') as f:
            full = f.read().strip()
        except OSError:
          continue
        sudo_write(full if powersave_enabled else str(MAINLINE_ONROAD_MAX_FREQ_KHZ[n]), f'{policy}/scaling_max_freq')


    if powersave_enabled and on_mainline_kernel():
      return

    affine_irq(7, "gpu-irq" if on_mainline_kernel() else "kgsl-3d0")

    camera_irqs = ("a5", "cci", "cpas_camnoc", "cpas-cdm", "csid", "ife", "csid-lite", "ife-lite")
    for n in camera_irqs:
      affine_irq(6, n)

  def get_gpu_usage_percent(self):
    try:
      if on_mainline_kernel():
        return 0
      with open(f'{KGSL_PATH}/gpubusy') as f:
        used, total = f.read().strip().split()
      return 100.0 * int(used) / int(total)
    except Exception:
      return 0

  def initialize_hardware(self):
    if self.amplifier is not None:
      self.amplifier.initialize_configuration(self.get_device_type())

    gpio_init(GPIO.SOM_ST_IO, True)
    gpio_set(GPIO.SOM_ST_IO, 1)

    mainline = on_mainline_kernel()


    sudo_write("f", "/proc/irq/default_smp_affinity")

    affine_irq(1, "venus" if mainline else "msm_vidc")
    affine_irq(1, "i2c_geni")

    affine_irq(5, "s6sy761_irq" if mainline else "fts_ts")
    affine_irq(5, "msm" if mainline else "msm_drm")
    if mainline:
      sudo_write("performance", f"{MAINLINE_GPU_DEVFREQ}/governor")
    else:
      sudo_write("1", f"{KGSL_PATH}/min_pwrlevel")
      sudo_write("1", f"{KGSL_PATH}/max_pwrlevel")
      sudo_write("1", f"{KGSL_PATH}/force_bus_on")
      sudo_write("1", f"{KGSL_PATH}/force_clk_on")
      sudo_write("1", f"{KGSL_PATH}/force_rail_on")
      sudo_write("1000", f"{KGSL_PATH}/idle_timer")
      sudo_write("performance", f"{KGSL_PATH}/devfreq/governor")
      sudo_write("710", f"{KGSL_PATH}/max_clock_mhz")

      sudo_write("performance", "/sys/class/devfreq/soc:qcom,cpubw/governor")
      sudo_write("performance", "/sys/class/devfreq/soc:qcom,memlat-cpu0/governor")
      sudo_write("performance", "/sys/class/devfreq/soc:qcom,memlat-cpu4/governor")

      sudo_write("N", "/sys/kernel/debug/msm_vidc/clock_scaling")
      sudo_write("Y", "/sys/kernel/debug/msm_vidc/disable_thermal_mitigation")

    affine_irq(3, "spi_geni")
    if "tici" in self.get_device_type():
      affine_irq(3, "xhci-hcd:usb3")
      affine_irq(3, "xhci-hcd:usb1")

  def configure_modem(self):
    return

  def recover_sim_detection(self) -> bool:
    if modem_resting():
      return False
    if self.get_device_type() not in ("tici", "tizi"):
      self._sim_missing_since = None
      return False

    st = modemd_state() or {}
    if (st.get("sim") or {}).get("present") or not st.get("modem"):
      self._sim_missing_since = None
      return False
    now = time.monotonic()
    since = getattr(self, "_sim_missing_since", None)
    if since is None:
      self._sim_missing_since = now
      return False
    if now - since < SIM_MISS_GRACE_S:
      return False
    try:
      if self._sim_ready():
        self._sim_missing_since = None
        return False
      detect = " ".join(self._at_lines("AT+QSIMDET?"))
      if "+QSIMDET: 1" not in detect:
        return False
    except Exception:
      return False
    try:
      self._at_lines("AT+QSIMDET=0,0")
      subprocess.check_call([sys.executable, "-m", "iqpilot.system.modem.qmi", "uim-power-cycle"], timeout=30)
    except Exception:
      pass
    finally:
      if self.get_device_type() != "tizi":
        self._rearm_sim_detection()
    return True

  def _sim_ready(self) -> bool:
    for attempt in range(SIM_READ_RETRIES):
      if attempt:
        time.sleep(SIM_READ_RETRY_S)
      try:
        if "+CPIN: READY" in " ".join(self._at_lines("AT+CPIN?")):
          return True
      except RuntimeError:
        pass
    return False

  def _rearm_sim_detection(self) -> None:
    for cmd in ("AT+QSIMDET=1,0", "AT+QSIMSTAT=1"):
      for _ in range(SIM_REARM_ATTEMPTS):
        try:
          self._at_lines(cmd)
          break
        except Exception:
          time.sleep(SIM_REARM_RETRY_S)

  def reboot_modem(self):
    for state in (0, 1):
      try:
        self._at_lines(f"AT+CFUN={state}")
      except Exception:
        pass

  def get_networks(self):
    r = {}

    wlan = _scan_wifi()
    if wlan is not None:
      r['wlan'] = wlan

    lte_info = self.get_network_info()
    if lte_info is not None:
      extra = lte_info['extra']

      if 'LTE' in extra:
        extra = extra.split(',')
        try:
          r['lte'] = [{
            "mcc": int(extra[3]),
            "mnc": int(extra[4]),
            "cid": int(extra[5], 16),
            "nmr": [{"pci": int(extra[6]), "earfcn": int(extra[7])}],
          }]
        except (ValueError, IndexError):
          pass

    return r

  def get_modem_data_usage(self):
    try:
      with open("/sys/class/net/wwan0/statistics/tx_bytes") as f:
        tx = int(f.read())
      with open("/sys/class/net/wwan0/statistics/rx_bytes") as f:
        rx = int(f.read())
      return tx, rx
    except OSError:
      return -1, -1

  def has_internal_panda(self):
    return True

  def rescan_usb_host(self):
    controller = usb_host_controller()
    if controller is None:
      return

    try:
      subprocess.run(["sudo", "-n", USB_HOST_HELPER, "rescan"], capture_output=True, check=False, timeout=30)
    except subprocess.TimeoutExpired:
      pass

  def reset_internal_panda(self):
    gpio_init(GPIO.STM_RST_N, True)
    gpio_init(GPIO.STM_BOOT0, True)

    gpio_set(GPIO.STM_RST_N, 1)
    gpio_set(GPIO.STM_BOOT0, 0)
    time.sleep(1)
    gpio_set(GPIO.STM_RST_N, 0)
    self.rescan_usb_host()

  def recover_internal_panda(self):
    gpio_init(GPIO.STM_RST_N, True)
    gpio_init(GPIO.STM_BOOT0, True)

    gpio_set(GPIO.STM_RST_N, 1)
    gpio_set(GPIO.STM_BOOT0, 1)
    time.sleep(0.5)
    gpio_set(GPIO.STM_RST_N, 0)
    time.sleep(0.5)
    gpio_set(GPIO.STM_BOOT0, 0)
    self.rescan_usb_host()

  def booted(self):
    if on_mainline_kernel():
      return True
    encoder_state = sudo_read("/sys/kernel/debug/msm_vidc/core0/info")
    if "Core state: 0" in encoder_state and (time.monotonic() < 60*2):
      return False
    return True

if __name__ == "__main__":
  t = Tici()
  t.configure_modem()
  t.initialize_hardware()
  t.set_power_save(False)
  print(t.get_sim_info())
