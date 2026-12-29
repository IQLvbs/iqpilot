# Copyright (c) 2026 IQ.Lvbs. All rights reserved.
import ctypes
import functools
import os
import subprocess
from pathlib import Path

from iqpilot.common import native_objcache as objcache
from iqpilot.system.ui.soft import canvas

HERE = Path(__file__).resolve().parent
SOFT = canvas.HERE
QUIRC = HERE.parents[3] / "third_party" / "quirc" / "lib"
QR_HW = HERE.parents[3] / "system" / "hardware" / "tici" / "qr_decode_quirc.c"
QUIRC_SRC = (QR_HW, QUIRC / "identify.c", QUIRC / "decode.c", QUIRC / "version_db.c")
SOURCES = (HERE / "scene.c", HERE / "scene.h", HERE / "label.c", HERE / "label.h", HERE / "hud.c", HERE / "torque.c", HERE / "model.c",
           HERE.parent / "geom.c", HERE / "placement.c", HERE / "placement.h", SOFT / "hud_ops.c", SOFT / "hud_ops.h",
           HERE / "overlay.c", HERE / "overlay.h", SOFT / "raster.c", SOFT / "raster.h", HERE / "env.c", HERE / "nav.c", HERE / "tiles.c", HERE / "navstate.c",
           HERE / "state.c", HERE / "assets.c", HERE / "assets.h", HERE / "store.c", HERE / "alertstate.c", HERE / "alertstate.h", HERE / "truespeed.c",
           HERE / "hudstate.c", HERE / "hudstate.h", HERE / "calib.c", HERE / "calib.h", HERE.parents[3] / "common" / "indigo_camera.h", HERE / "uistate.c",
           HERE / "uistate.h", HERE / "navpanel.c", HERE / "navpanel.h", HERE / "inputs.h", HERE / "navcard.c", HERE / "navtiles.c", HERE / "navtiles.h",
           SOFT / "displaylist.c",
           SOFT / "displaylist.h", HERE / "onroad.c", HERE / "onroad.h", HERE / "caption.c", HERE / "caption.h", HERE / "lfg_relay.h", HERE / "lfg_load.c", HERE / "verified_probe.c", HERE / "verified_probe.h", HERE / "mici.c", HERE / "mici.h", HERE / "micictl.c", HERE / "micictl.h",
           HERE / "unicase.c", HERE / "unicase.h", HERE / "unicase_table.h", HERE / "emoji.c", HERE / "emoji.h", HERE / "sidebar.c",
           HERE / "sidebar.h", HERE / "taps.c", HERE / "taps.h", HERE / "i18n.c", HERE / "i18n.h", HERE / "scroll.c", HERE / "scroll.h",
           HERE / "toggle.c", HERE / "toggle.h", HERE / "button.c", HERE / "button.h", HERE / "scroller.c", HERE / "scroller.h",
           HERE / "html.c", HERE / "html.h", HERE / "ulabel.c", HERE / "ulabel.h",
           HERE / "listitem.c", HERE / "listitem.h", HERE / "wlabel.c", HERE / "wlabel.h",
           HERE / "dialog.c", HERE / "dialog.h", HERE / "keyboard.c", HERE / "keyboard.h", HERE / "iqtoggle.c", HERE / "iqtoggle.h",
           HERE / "iqlistitem.c", HERE / "iqlistitem.h", HERE / "iqbutton.c", HERE / "iqbutton.h",
           HERE / "iqmulti.c", HERE / "iqmulti.h", HERE / "iqoption.c", HERE / "iqoption.h",
           HERE / "iqprogress.c", HERE / "iqprogress.h", HERE / "picker.c", HERE / "picker.h", HERE / "fold_table.h", HERE / "notice.c", HERE / "notice.h",
           HERE / "prompt.c", HERE / "prompt.h", HERE / "settingspill.c", HERE / "settingspill.h", HERE / "screenheader.c", HERE / "screenheader.h",
           HERE / "settingshub.c", HERE / "settingshub.h", HERE / "panel.c", HERE / "panel.h", HERE / "visuals.c", HERE / "visuals.h",
           HERE / "egpudock.c", HERE / "egpudock.h", HERE / "steering.c", HERE / "steering.h", HERE / "toggles.c", HERE / "toggles.h",
           HERE / "device.c", HERE / "device.h", HERE / "developer.c", HERE / "developer.h", HERE / "software.c", HERE / "software.h", HERE / "vehiclecat.c", HERE / "vehiclecat.h", HERE / "vehicle_flags.h",
           HERE / "models.c", HERE / "models.h", HERE / "models_abi.h", HERE / "modelsrc.c", HERE / "modelsrc.h", HERE / "network.c", HERE / "network.h", HERE / "wifipage.c", HERE / "wifipage.h", HERE / "mwifi.c", HERE / "mwifi.h", HERE / "netsrc.c", HERE / "netsrc.h", HERE / "netstat.c", HERE / "netstat.h", HERE / "netmin.c", HERE / "netmin.h", HERE / "netspeed.c", HERE / "netspeed.h", HERE / "vehicle.c", HERE / "vehicle.h", HERE / "profiles.c", HERE / "profiles.h",
           HERE / "paramfile.c", HERE / "paramfile.h", HERE / "qr.c", HERE / "qr.h", HERE / "pairdialog.c", HERE / "pairdialog.h", HERE / "tsdialog.c", HERE / "tsdialog.h", HERE / "esimqr.c", HERE / "esimqr.h", HERE / "esimrpc.c", HERE / "esimrpc.h", HERE / "routes.c", HERE / "routes.h", HERE / "videoplayer.c", HERE / "videoplayer.h", HERE / "drivercam.c", HERE / "drivercam.h", HERE / "esimscan.c", HERE / "esimscan.h", *QUIRC_SRC,
           HERE / "settingshost.c", HERE / "settingshost.h", HERE / "stats.c", HERE / "stats.h", HERE / "onboarding.c", HERE / "onboarding.h", HERE / "home.c", HERE / "home.h", HERE / "moffalerts.c", HERE / "moffalerts.h", HERE / "mstockbtn.c", HERE / "mstockbtn.h", HERE / "mnavscroll.c", HERE / "mnavscroll.h", HERE / "msettings.c", HERE / "msettings.h", HERE / "mtoggles.c", HERE / "mtoggles.h", HERE / "mcruise.c", HERE / "mcruise.h", HERE / "mlabel.c", HERE / "mlabel.h", HERE / "mnonudge.c", HERE / "mnonudge.h", HERE / "msteering.c", HERE / "msteering.h", HERE / "mdevice.c", HERE / "mdevice.h", HERE / "mdeveloper.c", HERE / "mdeveloper.h", HERE / "msoftware.c", HERE / "msoftware.h", HERE / "mvehicle.c", HERE / "mvehicle.h", HERE / "mmodels.c", HERE / "mmodels.h", HERE / "mnetwork.c", HERE / "mnetwork.h", HERE / "sprofiles.c", HERE / "sprofiles.h", HERE / "mprofiles.c", HERE / "mprofiles.h", HERE / "mpager.c", HERE / "mpager.h", HERE / "msbtn.c", HERE / "msbtn.h", HERE / "msld.c", HERE / "msld.h", HERE / "mterms.c", HERE / "mterms.h", HERE / "mnav.c", HERE / "mnav.h", HERE / "mnav2.c", HERE / "mnav2.h", HERE / "mkb.c", HERE / "mkb.h", HERE / "minput.c", HERE / "minput.h", HERE / "mconfirm.c", HERE / "mconfirm.h", HERE / "mstack.c", HERE / "mstack.h", HERE / "mwifiui.c", HERE / "mwifiui.h", HERE / "mwifihost.c", HERE / "mwifihost.h", HERE / "msdlg.c", HERE / "msdlg.h", HERE / "monbd.c", HERE / "monbd.h", HERE / "micionb.c", HERE / "micionb.h", HERE / "mdialog.c", HERE / "mdialog.h", HERE / "mmulti.c", HERE / "mmulti.h", HERE / "bootframe.c", HERE / "bootframe.h", HERE / "bighome.c", HERE / "bighome.h", HERE / "spinner.c", HERE / "spinner.h", HERE / "textbox.c", HERE / "textbox.h", HERE / "reset.c", HERE / "reset.h", HERE / "setup.c", HERE / "setup.h", HERE / "updater.c", HERE / "updater.h", HERE / "navfav.c", HERE / "navfav.h", HERE / "routes_local.c", HERE / "routes_local.h", HERE / "cloudroutes.c", HERE / "cloudroutes.h", HERE / "cloudroutes_verified.c", HERE / "cloudroutes_verified.h", HERE / "amap_verified.c", HERE / "amap_verified.h", HERE / "mesim.c", HERE / "mesim.h", HERE / "mvlist.c", HERE / "mvlist.h", HERE / "mtr.c", HERE / "mtr.h", HERE / "mtailscale.c", HERE / "mtailscale.h", HERE / "mdrivercam.c", HERE / "mdrivercam.h")
INPUTS = (HERE / "scene.c", HERE / "label.c", HERE / "hud.c", HERE / "torque.c", HERE / "model.c", HERE.parent / "geom.c", HERE / "placement.c",
          SOFT / "hud_ops.c", HERE / "overlay.c", SOFT / "raster.c", HERE / "env.c", HERE / "nav.c", HERE / "tiles.c", HERE / "navstate.c", HERE / "state.c",
          HERE / "assets.c", HERE / "store.c", HERE / "alertstate.c", HERE / "truespeed.c",
          HERE / "hudstate.c", HERE / "calib.c", HERE / "uistate.c", HERE / "navpanel.c", HERE / "navcard.c", HERE / "navtiles.c", SOFT / "displaylist.c",
          HERE / "caption.c", HERE / "onroad.c", HERE / "lfg_load.c", HERE / "verified_probe.c", HERE / "mici.c", HERE / "micictl.c", HERE / "unicase.c", HERE / "emoji.c", HERE / "sidebar.c", HERE / "taps.c",
          HERE / "i18n.c", HERE / "scroll.c", HERE / "toggle.c", HERE / "button.c", HERE / "scroller.c", HERE / "html.c", HERE / "ulabel.c",
          HERE / "listitem.c", HERE / "wlabel.c", HERE / "dialog.c", HERE / "keyboard.c", HERE / "iqtoggle.c", HERE / "iqlistitem.c", HERE / "iqbutton.c",
          HERE / "iqmulti.c", HERE / "iqoption.c", HERE / "iqprogress.c", HERE / "picker.c", HERE / "notice.c", HERE / "prompt.c",
          HERE / "settingspill.c", HERE / "screenheader.c", HERE / "settingshub.c", HERE / "panel.c", HERE / "visuals.c", HERE / "egpudock.c",
          HERE / "steering.c", HERE / "toggles.c", HERE / "device.c", HERE / "developer.c", HERE / "software.c", HERE / "vehiclecat.c", HERE / "models.c", HERE / "modelsrc.c", HERE / "network.c", HERE / "wifipage.c", HERE / "mwifi.c", HERE / "netsrc.c", HERE / "netstat.c", HERE / "netmin.c", HERE / "netspeed.c", HERE / "vehicle.c", HERE / "profiles.c", HERE / "paramfile.c", HERE / "qr.c", HERE / "pairdialog.c", HERE / "tsdialog.c", HERE / "esimqr.c", HERE / "esimrpc.c", HERE / "routes.c", HERE / "videoplayer.c", HERE / "drivercam.c", HERE / "esimscan.c", HERE / "settingshost.c", HERE / "stats.c", HERE / "onboarding.c", HERE / "home.c", HERE / "moffalerts.c", HERE / "mstockbtn.c", HERE / "mnavscroll.c", HERE / "msettings.c", HERE / "mtoggles.c", HERE / "mcruise.c", HERE / "mlabel.c", HERE / "mnonudge.c", HERE / "msteering.c", HERE / "mdevice.c", HERE / "mdeveloper.c", HERE / "msoftware.c", HERE / "mvehicle.c", HERE / "mmodels.c", HERE / "mnetwork.c", HERE / "sprofiles.c", HERE / "mprofiles.c", HERE / "mpager.c", HERE / "msbtn.c", HERE / "msld.c", HERE / "mterms.c", HERE / "mnav.c", HERE / "mnav2.c", HERE / "mkb.c", HERE / "minput.c", HERE / "mconfirm.c", HERE / "mstack.c", HERE / "mwifiui.c", HERE / "mwifihost.c", HERE / "msdlg.c", HERE / "monbd.c", HERE / "micionb.c", HERE / "mdialog.c", HERE / "mmulti.c", HERE / "bootframe.c", HERE / "bighome.c", HERE / "spinner.c", HERE / "textbox.c", HERE / "reset.c", HERE / "setup.c", HERE / "updater.c", HERE / "navfav.c", HERE / "routes_local.c", HERE / "cloudroutes.c", HERE / "cloudroutes_verified.c", HERE / "amap_verified.c", *QUIRC_SRC, HERE / "mesim.c", HERE / "mvlist.c", HERE / "mtr.c", HERE / "mtailscale.c", HERE / "mdrivercam.c")
SANITIZE = os.environ.get("IQ_NATIVE_SANITIZE") == "1"
SANITIZE_FLAGS = ["-O1", "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=undefined", "-fno-omit-frame-pointer"]
LIB_NAME = "libiqonroad_asan.so" if SANITIZE else "libiqonroad.so"


class Ops(ctypes.Structure):
  _fields_ = [("buf", ctypes.c_void_p), ("pos", ctypes.c_int64), ("lim", ctypes.c_int64), ("count", ctypes.c_int64)]


class View(ctypes.Structure):
  _fields_ = [("rot", ctypes.c_int32), ("pw", ctypes.c_double)]


class Placement(ctypes.Structure):
  _fields_ = [("cpu_mask", ctypes.c_uint64), ("policy", ctypes.c_int32), ("priority", ctypes.c_int32)]


class Rect(ctypes.Structure):
  _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double), ("w", ctypes.c_double), ("h", ctypes.c_double)]


class HudFont(ctypes.Structure):
  _fields_ = [("base_size", ctypes.c_double), ("glyphs", ctypes.c_void_p), ("count", ctypes.c_int)]


class Font(ctypes.Structure):
  _fields_ = [("metrics", HudFont), ("atlas_id", ctypes.c_uint64), ("atlas_addr", ctypes.c_uint64), ("fallback", ctypes.c_void_p)]


class Text(ctypes.Structure):
  _fields_ = [("cp", ctypes.c_void_p), ("n", ctypes.c_int32), ("emoji", ctypes.c_int32),
              ("measure_cp", ctypes.c_void_p), ("measure_n", ctypes.c_int32), ("pad", ctypes.c_int32)]


class AlertDraw(ctypes.Structure):
  _fields_ = [("size", ctypes.c_int32), ("status", ctypes.c_int32), ("maps_visible", ctypes.c_int32), ("pad", ctypes.c_int32),
              ("progress", ctypes.c_double), ("elapsed", ctypes.c_double), ("font_scale", ctypes.c_double),
              ("title", Text), ("subtitle", Text), ("bold", Font), ("regular", Font), ("body_bold", Font)]


class Texture(ctypes.Structure):
  _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double), ("id", ctypes.c_uint64), ("gen", ctypes.c_uint32),
              ("pad", ctypes.c_uint32)]


EMOJI_LOOKUP = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_int, ctypes.POINTER(Texture))
EMOJI_SCALED = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_void_p, ctypes.c_uint64, ctypes.c_double, ctypes.c_double)


class Emoji(ctypes.Structure):
  _fields_ = [("ctx", ctypes.c_void_p), ("lookup", EMOJI_LOOKUP), ("scaled", EMOJI_SCALED)]


class EmojiStats(ctypes.Structure):
  _fields_ = [("strings", ctypes.c_int32), ("textures", ctypes.c_int32), ("registered", ctypes.c_int32), ("scaled", ctypes.c_int32),
              ("retired", ctypes.c_int32), ("font", ctypes.c_int32), ("renders", ctypes.c_int64), ("resamples", ctypes.c_int64),
              ("flips", ctypes.c_int64), ("evictions", ctypes.c_int64)]


class Label(ctypes.Structure):
  _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double), ("w", ctypes.c_double), ("h", ctypes.c_double),
              ("font_size", ctypes.c_double), ("font_scale", ctypes.c_double), ("line_scale", ctypes.c_double),
              ("padding", ctypes.c_double), ("align", ctypes.c_int32), ("valign", ctypes.c_int32), ("tint", ctypes.c_uint32),
              ("pad", ctypes.c_uint32)]


class Image(ctypes.Structure):
  _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double), ("id", ctypes.c_uint64), ("addr", ctypes.c_uint64),
              ("gen", ctypes.c_uint32), ("pad", ctypes.c_uint32)]


TORQUE_MAX_POINTS = 512


class TorqueBuilt(ctypes.Structure):
  _fields_ = [("bg_n", ctypes.c_int32), ("sl_n", ctypes.c_int32), ("bg", ctypes.c_float * (2 * TORQUE_MAX_POINTS)),
              ("sl", ctypes.c_float * (2 * TORQUE_MAX_POINTS)), ("bg_colour", ctypes.c_uint32), ("grad_from", ctypes.c_uint32),
              ("grad_to", ctypes.c_uint32), ("dot_colour", ctypes.c_uint32), ("grad_start", ctypes.c_double), ("grad_end", ctypes.c_float),
              ("has_dot", ctypes.c_int32), ("dot_x", ctypes.c_double), ("dot_y", ctypes.c_double), ("dot_r", ctypes.c_double)]


class DevMetrics(ctypes.Structure):
  _fields_ = [("accel", Text), ("labels", Text * 4), ("values", Text * 4), ("colours", ctypes.c_uint32 * 4), ("face", Font),
              ("label_face", Font), ("font_scale", ctypes.c_double)]


class HudText(ctypes.Structure):
  _fields_ = [("label", Text), ("value", Text), ("extra", Text), ("medium", Font), ("bold", Font), ("semi_bold", Font),
              ("font_scale", ctypes.c_double)]


class EmacStatus(ctypes.Structure):
  _fields_ = [("kind", ctypes.c_int32), ("state", ctypes.c_int32), ("time", ctypes.c_double), ("font_scale", ctypes.c_double),
              ("label", Text), ("power", Text), ("font", Font), ("power_font", Font), ("icons", Image * 3)]


MODEL_MAX_LINE = 256
MODEL_MAX_POLY = 2 * (MODEL_MAX_LINE + 1)
MODEL_MAX_STOPS = 20


class ModelLine(ctypes.Structure):
  _fields_ = [("xyz", ctypes.c_void_p), ("n", ctypes.c_int32), ("pad", ctypes.c_int32)]


class ModelInput(ctypes.Structure):
  _fields_ = [("path", ModelLine), ("lanes", ModelLine * 4), ("edges", ModelLine * 2), ("backup", ModelLine),
              ("lane_probs", ctypes.c_float * 4), ("edge_stds", ctypes.c_float * 2), ("transform", ctypes.c_float * 9),
              ("camera_offset", ctypes.c_float), ("lead_status", ctypes.c_int32), ("pad", ctypes.c_int32), ("lead_drel", ctypes.c_double),
              ("path_offset_z", ctypes.c_double), ("rect", Rect), ("lead_scale", ctypes.c_double)]


class ModelPoly(ctypes.Structure):
  _fields_ = [("n", ctypes.c_int32), ("pad", ctypes.c_int32), ("xy", ctypes.c_float * (2 * MODEL_MAX_POLY))]


class ModelBuilt(ctypes.Structure):
  _fields_ = [("path", ModelPoly), ("lanes", ModelPoly * 4), ("glow", (ModelPoly * 2) * 4), ("edges", ModelPoly * 2), ("backup", ModelPoly),
              ("glow_n", ctypes.c_int32 * 4), ("lane_probs", ctypes.c_float * 4), ("edge_probs", ctypes.c_float * 2)]


class ModelDraw(ctypes.Structure):
  _fields_ = [("status", ctypes.c_int32), ("experimental", ctypes.c_int32), ("exp_n", ctypes.c_int32), ("pad", ctypes.c_int32),
              ("blend_x", ctypes.c_double), ("backup_alpha", ctypes.c_double), ("exp_stops", ctypes.c_double * MODEL_MAX_STOPS),
              ("exp_cols", ctypes.c_uint32 * MODEL_MAX_STOPS)]


class ModelLeads(ctypes.Structure):
  _fields_ = [("has", ctypes.c_int32 * 2), ("cx", ctypes.c_double * 2), ("cy", ctypes.c_double * 2), ("width", ctypes.c_double * 2),
              ("glow", ctypes.c_double)]


class LeadAssist(ctypes.Structure):
  _fields_ = [("progress", ctypes.c_double), ("last", ctypes.c_double), ("slot", ctypes.c_int32), ("has_last", ctypes.c_int32)]


class ModelDot(ctypes.Structure):
  _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double), ("radius", ctypes.c_double), ("alpha", ctypes.c_double),
              ("has_rgb", ctypes.c_int32), ("rgb", ctypes.c_uint32)]


class ModelRadar(ctypes.Structure):
  _fields_ = [("status", ctypes.c_int32 * 2), ("drel", ctypes.c_double * 2), ("yrel", ctypes.c_double * 2), ("vrel", ctypes.c_double * 2)]


MODEL_MAX_DOTS = 128
CHEVRON_LABEL = 64


class NavDetails(ctypes.Structure):
  _fields_ = [("screen_w", ctypes.c_double), ("screen_h", ctypes.c_double), ("next_distance", ctypes.c_double), ("font_scale", ctypes.c_double),
              ("icon_valid", ctypes.c_int32), ("pad", ctypes.c_int32), ("fade", Image), ("icon", Image), ("font", Font)]


class NavRoute(ctypes.Structure):
  _fields_ = [("nav_active", ctypes.c_int32), ("has_route_camera", ctypes.c_int32), ("n_points", ctypes.c_int32), ("has_texture", ctypes.c_int32),
              ("points", ctypes.c_void_p), ("screen", ctypes.c_void_p), ("runs", ctypes.c_void_p),
              ("route_lat", ctypes.c_double), ("route_lon", ctypes.c_double), ("route_zoom", ctypes.c_double), ("route_w", ctypes.c_double),
              ("route_h", ctypes.c_double), ("pose_lat", ctypes.c_double), ("pose_lon", ctypes.c_double), ("center_lat", ctypes.c_double),
              ("center_lon", ctypes.c_double), ("display_zoom", ctypes.c_double), ("dest_lat", ctypes.c_double), ("dest_lon", ctypes.c_double),
              ("datum_lat", ctypes.c_double), ("datum_lon", ctypes.c_double), ("dest", Image)]


class TileKey(ctypes.Structure):
  _fields_ = [("z", ctypes.c_int32), ("x", ctypes.c_int32), ("y", ctypes.c_int32)]


class TileView(ctypes.Structure):
  _fields_ = [("max_tile_zoom", ctypes.c_int32), ("held_z", ctypes.c_int32), ("min_zoom", ctypes.c_int32), ("max_zoom", ctypes.c_int32),
              ("z", ctypes.c_int32), ("pad", ctypes.c_int32), ("scale", ctypes.c_double), ("center_x", ctypes.c_double),
              ("center_y", ctypes.c_double)]


TILE_LOOKUP = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.POINTER(Image))
TILE_SCALED = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, *([ctypes.c_double] * 6))


class TileSource(ctypes.Structure):
  _fields_ = [("ctx", ctypes.c_void_p), ("lookup", TILE_LOOKUP), ("scaled", TILE_SCALED)]


class MarkerMotion(ctypes.Structure):
  _fields_ = [("has_pose", ctypes.c_int32), ("has_fix", ctypes.c_int32), ("pose", ctypes.c_double * 3), ("predicted", ctypes.c_double * 3),
              ("fix", ctypes.c_double * 4), ("updated_at", ctypes.c_double)]


IN_TEXT = 512
IN_ROUTE = 4096


class InText(ctypes.Structure):
  _fields_ = [("n", ctypes.c_int32), ("truncated", ctypes.c_int32), ("bytes", ctypes.c_uint8 * IN_TEXT)]


NAV_OP = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.POINTER(ctypes.c_double), ctypes.c_int32)
NAV_QUERY = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32)
NAV_DATUM = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_double))
NAV_VOID = ctypes.CFUNCTYPE(None, ctypes.c_void_p)
NAV_POSITION = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_double))
NAV_PARAMS = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int32))
NAV_PUT = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int32)
NAV_DRAW = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.POINTER(Ops), ctypes.c_int32, ctypes.POINTER(Rect), ctypes.c_double,
                            ctypes.c_double, ctypes.c_double)


class NavHost(ctypes.Structure):
  _fields_ = [("ctx", ctypes.c_void_p), ("op", NAV_OP), ("query", NAV_QUERY), ("datum", NAV_DATUM), ("datum_reset", NAV_VOID),
              ("position", NAV_POSITION), ("params", NAV_PARAMS), ("put_bool", NAV_PUT), ("draw_tiles", NAV_DRAW)]


class TileResponse(ctypes.Structure):
  _fields_ = [("status", ctypes.c_int32), ("pad", ctypes.c_int32), ("body", ctypes.c_void_p), ("len", ctypes.c_size_t)]


TILES_NOW = ctypes.CFUNCTYPE(ctypes.c_double, ctypes.c_void_p)
TILES_TOKEN = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int32)
TILES_FETCH = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_int32, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int32, ctypes.c_int32,
                               ctypes.c_int32, ctypes.c_double, ctypes.POINTER(TileResponse))
TILES_DATUM_UPDATE = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_double, ctypes.c_double)


class NavTilesIo(ctypes.Structure):
  _fields_ = [("ctx", ctypes.c_void_p), ("now", TILES_NOW), ("token", TILES_TOKEN), ("fetch", TILES_FETCH), ("datum_update", TILES_DATUM_UPDATE),
              ("datum", NAV_DATUM)]


class NavTilesConfig(ctypes.Structure):
  _fields_ = [("cache_root", ctypes.c_char_p), ("offline_mbtiles", ctypes.c_char_p), ("offline_tile_root", ctypes.c_char_p),
              ("default_tile_root", ctypes.c_char_p), ("default_map_root", ctypes.c_char_p), ("cache_limit", ctypes.c_int32),
              ("inline_jobs", ctypes.c_int32), ("mapbox_disabled", ctypes.c_int32), ("cache_disabled", ctypes.c_int32),
              ("workers", ctypes.c_int32), ("pad", ctypes.c_int32)]


class NavTilesInfo(ctypes.Structure):
  _fields_ = [(n, ctypes.c_int32) for n in ("status", "generation", "epoch", "viewport_complete", "held_z", "style", "day", "rotated",
                                            "n_textures", "n_pending", "n_inflight", "n_retry", "n_misses", "min_zoom", "max_zoom", "active")] + [
    ("rejected_until", ctypes.c_double), ("source_recheck_at", ctypes.c_double), ("has_rejected", ctypes.c_int32), ("n_visible_source", ctypes.c_int32)]


class NavTileEntry(ctypes.Structure):
  _fields_ = [("key", TileKey), ("pad", ctypes.c_int32), ("n", ctypes.c_int64), ("t", ctypes.c_double)]


class NavPointerIn(ctypes.Structure):
  _fields_ = [("now", ctypes.c_double), ("v_ego", ctypes.c_double), ("yaw_rate", ctypes.c_double), ("motion_valid", ctypes.c_int32),
              ("has_dest", ctypes.c_int32), ("dest", Image)]


class NavPanelIn(ctypes.Structure):
  _fields_ = [("now", ctypes.c_double), ("frame", ctypes.c_int64)] + \
             [(n, ctypes.c_int32) for n in ("big_ui", "force_visible", "model_updated", "render_updated", "nav_updated", "live_updated")] + \
             [("render", ctypes.c_void_p), ("nav", ctypes.c_void_p), ("road_name", ctypes.c_void_p)]


NAV_PANEL_DOUBLES = ("current_latitude", "current_longitude", "bearing_deg", "zoom_hint", "destination_latitude", "destination_longitude",
                     "render_center_latitude", "render_center_longitude", "render_zoom", "display_center_latitude", "display_center_longitude",
                     "display_zoom", "display_bearing", "next_distance", "viewport_width", "viewport_height", "last_params_refresh",
                     "last_fallback_position_update", "last_nav_fix", "last_position_change", "last_mapbox_update", "last_offline_update",
                     "last_projection_update", "offline_idle_since", "last_split_render")


class NavPanel(ctypes.Structure):
  _fields_ = [(n, ctypes.c_int32) for n in ("active", "maps_enabled", "online", "offline", "mapbox_mode_released", "heading_up",
                                            "has_render_fix", "released", "nav_active", "next_valid", "next_direction", "next_type",
                                            "route_ahead_index", "n_route", "n_projected", "has_projected_key", "has_route_camera",
                                            "split_reset", "has_map_camera", "has_soft_pose")] + \
             [("heavy_work_frame", ctypes.c_int64)] + [(n, ctypes.c_double) for n in NAV_PANEL_DOUBLES] + \
             [("projected_key", ctypes.c_double * 5), ("projected_key_index", ctypes.c_int32), ("projected_key_n", ctypes.c_int32),
              ("route_camera", ctypes.c_double * 5), ("map_camera", ctypes.c_double * 4), ("soft_pose", ctypes.c_double * 3),
              ("marker", MarkerMotion), ("next_description", InText), ("road_name", InText),
              ("route", ctypes.c_double * (2 * IN_ROUTE)), ("projected", ctypes.c_double * (2 * IN_ROUTE)),
              ("screen", ctypes.c_double * (2 * IN_ROUTE)), ("runs", ctypes.c_int32 * (2 * (IN_ROUTE // 2 + 2)))]


class Filter(ctypes.Structure):
  _fields_ = [("x", ctypes.c_double), ("dt", ctypes.c_double), ("alpha", ctypes.c_double), ("initialized", ctypes.c_int32), ("pad", ctypes.c_int32)]


DEV_TEXT = 64


class DevIn(ctypes.Structure):
  _fields_ = [("lat_active", ctypes.c_int32), ("steering_pressed", ctypes.c_int32), ("lateral_which", ctypes.c_int32), ("pad", ctypes.c_int32)] + \
             [(n, ctypes.c_double) for n in ("a_ego", "steering_angle_deg", "angle_offset", "roll", "curvature", "desired_curvature", "v_ego",
                                             "pid_desired", "angle_desired", "actuator_angle")]


class DevColours(ctypes.Structure):
  _fields_ = [(n, ctypes.c_uint32) for n in ("white", "red", "amber", "teal", "grey", "pad")]


class DevOut(ctypes.Structure):
  _fields_ = [("accel_n", ctypes.c_int32), ("n", ctypes.c_int32 * 4), ("colour", ctypes.c_uint32 * 4), ("accel", ctypes.c_uint32 * DEV_TEXT),
              ("text", (ctypes.c_uint32 * DEV_TEXT) * 4)]


class Glyph(ctypes.Structure):
  _fields_ = [(n, ctypes.c_int32) for n in ("codepoint", "x", "y", "w", "h", "xoff", "yoff", "xadv")]


class BmFont(ctypes.Structure):
  _fields_ = [("glyphs", ctypes.POINTER(Glyph)), ("count", ctypes.c_int32), ("name_n", ctypes.c_int32), ("page_n", ctypes.c_int32),
              ("pad", ctypes.c_int32), ("base_size", ctypes.c_double), ("line_height", ctypes.c_double), ("name", ctypes.c_char * 128),
              ("page", ctypes.c_char * 256)]


class ImageBuf(ctypes.Structure):
  _fields_ = [("rgba", ctypes.POINTER(ctypes.c_uint8)), ("width", ctypes.c_int32), ("height", ctypes.c_int32), ("has_alpha", ctypes.c_int32),
              ("pad", ctypes.c_int32)]


class Tex(ctypes.Structure):
  _fields_ = [("bitmap", canvas._Bitmap), ("pixels", ctypes.POINTER(ctypes.c_uint8)), ("rows", ctypes.POINTER(ctypes.c_uint8)),
              ("width", ctypes.c_int32), ("height", ctypes.c_int32), ("rot", ctypes.c_int32), ("pad", ctypes.c_int32)]


class AtlasRef(ctypes.Structure):
  _fields_ = [("bitmap", ctypes.c_void_p), ("glyphs", ctypes.c_void_p), ("count", ctypes.c_int32), ("pad", ctypes.c_int32)]


class StoreFont(ctypes.Structure):
  _fields_ = [("bm", BmFont), ("bitmap", canvas._Bitmap), ("pixels", ctypes.POINTER(ctypes.c_uint8)), ("ref", AtlasRef), ("scene", Font)]


ALERT_TEXT = 512


class AlertText(ctypes.Structure):
  _fields_ = [("nb", ctypes.c_int32), ("n", ctypes.c_int32), ("bytes", ctypes.c_uint8 * ALERT_TEXT), ("cp", ctypes.c_uint32 * ALERT_TEXT)]


class AlertSel(ctypes.Structure):
  _fields_ = [("size", ctypes.c_int32), ("status", ctypes.c_int32), ("text1", AlertText), ("text2", AlertText), ("event", AlertText)]


class AlertIn(ctypes.Structure):
  _fields_ = [(n, ctypes.c_int32) for n in ("ss_updated", "enabled", "alert_size", "alert_status", "tici", "controls_failed")] + [
    ("recv_frame", ctypes.c_int64), ("started_frame", ctypes.c_int64), ("now", ctypes.c_double), ("started_time", ctypes.c_double),
    ("recv_time", ctypes.c_double), ("text1", ctypes.c_char_p), ("text2", ctypes.c_char_p), ("type", ctypes.c_char_p),
    ("n1", ctypes.c_int32), ("n2", ctypes.c_int32), ("n_type", ctypes.c_int32), ("pad2", ctypes.c_int32), ("constants", ctypes.POINTER(AlertSel))]


class AlertState(ctypes.Structure):
  _fields_ = [("has_key", ctypes.c_int32), ("key_calibration", ctypes.c_int32), ("has_visible", ctypes.c_int32), ("dismissed", ctypes.c_int32),
              ("appeared_at", ctypes.c_double), ("dismissed_at", ctypes.c_double), ("dismiss_progress", ctypes.c_double), ("key", AlertSel),
              ("visible", AlertSel)]


class AlertFrame(ctypes.Structure):
  _fields_ = [("draw", ctypes.c_int32), ("active", ctypes.c_int32), ("size", ctypes.c_int32), ("status", ctypes.c_int32),
              ("progress", ctypes.c_double), ("elapsed", ctypes.c_double), ("alert", ctypes.POINTER(AlertSel))]


class TrueSpeed(ctypes.Structure):
  _fields_ = [("enabled", ctypes.c_int32), ("n", ctypes.c_int32), ("centers", ctypes.c_double * 4), ("means", ctypes.c_double * 4)]


class HudIn(ctypes.Structure):
  _fields_ = [(n, ctypes.c_int32) for n in ("cs_fresh", "metric", "vw_cluster", "plan_updated", "limit_valid", "limit_last_valid",
                                             "assist_state", "pad")] + [
    (n, ctypes.c_double) for n in ("v_cruise_cluster", "v_cruise_deprecated", "v_ego_cluster", "v_ego", "limit", "limit_last", "limit_offset",
                                   "limit_final_last", "now")] + [("true_speed", ctypes.POINTER(TrueSpeed))]


HUD_TEXT = 32


class HudState(ctypes.Structure):
  _fields_ = [(n, ctypes.c_int32) for n in ("cruise_set", "cruise_available", "cluster_seen", "overlay_cluster_live")] + [
    (n, ctypes.c_double) for n in ("set_speed", "speed", "overlay_speed")] + [
    (n, ctypes.c_int32) for n in ("sl_valid", "sl_last_valid", "sl_assist", "pad")] + [
    (n, ctypes.c_double) for n in ("sl_limit", "sl_last", "sl_offset", "sl_final_last", "sl_speed")] + [
    (n, ctypes.c_int32) for n in ("has_key", "key_has", "limit_available", "has_shown")] + [
    ("key_last", ctypes.c_double), ("key_offset", ctypes.c_double), ("shown", ctypes.c_int64), ("last_displayed", ctypes.c_int64)] + [
    (n, ctypes.c_int32) for n in ("has_last_displayed", "direction", "speed_text_n", "offset_text_n")] + [
    ("pulse_started", ctypes.c_double), ("speed_text", ctypes.c_uint32 * HUD_TEXT), ("offset_text", ctypes.c_uint32 * HUD_TEXT)]


class CamConfig(ctypes.Structure):
  _fields_ = [("width", ctypes.c_int32), ("height", ctypes.c_int32), ("focal_length", ctypes.c_double)]


class RoadCamera(ctypes.Structure):
  _fields_ = [("has_device", ctypes.c_int32), ("pad", ctypes.c_int32), ("calibration_frame", ctypes.c_int64), ("road", ctypes.c_double * 9),
              ("wide", ctypes.c_double * 9), ("fcam", CamConfig), ("ecam", CamConfig)]


class EngagementIn(ctypes.Structure):
  _fields_ = [(n, ctypes.c_int32) for n in ("enabled", "state", "aol_state", "aol_enabled", "aol_available", "override_long",
                                                "eps_steering", "lat_requested", "lateral_off")]


class EpsDisplay(ctypes.Structure):
  _fields_ = [(n, ctypes.c_int32) for n in ("confirmed", "missing", "requested_seen", "holding")] + [
    (n, ctypes.c_double) for n in ("missing_since", "requested_at", "hold_until")]


class UiStatus(ctypes.Structure):
  _fields_ = [(n, ctypes.c_int32) for n in ("status", "last_non_disengaged", "started_prev", "engaged_prev")] + [
    ("started_frame", ctypes.c_int64), ("started_time", ctypes.c_double), ("eps", EpsDisplay)]


class TurnSignals(ctypes.Structure):
  _fields_ = [("active", ctypes.c_int32 * 2), ("remembered", ctypes.c_int32), ("pad", ctypes.c_int32), ("epoch", ctypes.c_double * 2)]


class EnvLine(ctypes.Structure):
  _fields_ = [("x", ctypes.c_void_p), ("y", ctypes.c_void_p), ("z", ctypes.c_void_p), ("n", ctypes.c_int32), ("pad", ctypes.c_int32)]


class EnvObject(ctypes.Structure):
  _fields_ = [("label", ctypes.c_int32), ("x", ctypes.c_float), ("y", ctypes.c_float), ("z", ctypes.c_float), ("width", ctypes.c_float),
              ("height", ctypes.c_float), ("length", ctypes.c_float), ("prob", ctypes.c_float)]


class EnvInput(ctypes.Structure):
  _fields_ = [("mode", ctypes.c_int32), ("calibrated", ctypes.c_int32), ("model_valid", ctypes.c_int32), ("objects_valid", ctypes.c_int32),
              ("n_lanes", ctypes.c_int32), ("n_edges", ctypes.c_int32), ("n_objects", ctypes.c_int32), ("pad", ctypes.c_int32),
              ("transform", ctypes.c_float * 9), ("lane_probs", ctypes.c_float * 4), ("lanes", EnvLine * 4), ("edges", EnvLine * 2),
              ("path", EnvLine), ("objects", ctypes.c_void_p)]


class RoadOverlay(ctypes.Structure):
  _fields_ = [("key", ctypes.c_void_p), ("key_len", ctypes.c_size_t), ("key_cap", ctypes.c_size_t), ("key_clip", Rect),
              ("has_key", ctypes.c_int32), ("drawn_valid", ctypes.c_int32), ("drawn0", ctypes.c_int32), ("drawn1", ctypes.c_int32),
              ("track", ctypes.c_void_p)]


class VisionTrack(ctypes.Structure):
  _fields_ = [("label", ctypes.c_int32), ("x1", ctypes.c_float), ("y1", ctypes.c_float), ("x2", ctypes.c_float), ("y2", ctypes.c_float)]


class VisionFrame(ctypes.Structure):
  _fields_ = [("visible", ctypes.c_int32), ("frame_width", ctypes.c_int32), ("frame_height", ctypes.c_int32), ("n_tracks", ctypes.c_int32),
              ("frame_id", ctypes.c_int64), ("transform", ctypes.c_float * 9), ("pad", ctypes.c_int32)]


class VisionDots(ctypes.Structure):
  _fields_ = [("n", ctypes.c_int32), ("pad", ctypes.c_int32), ("frame", ctypes.c_int64), ("dots", ModelDot * MODEL_MAX_DOTS),
              ("tx", ctypes.c_double * MODEL_MAX_DOTS), ("ty", ctypes.c_double * MODEL_MAX_DOTS),
              ("tradius", ctypes.c_double * MODEL_MAX_DOTS), ("talpha", ctypes.c_double * MODEL_MAX_DOTS)]


class ChevronState(ctypes.Structure):
  _fields_ = [("mode", ctypes.c_int32), ("metric", ctypes.c_int32), ("torque_bar", ctypes.c_int32), ("big", ctypes.c_int32),
              ("v_ego", ctypes.c_double), ("font_scale", ctypes.c_double), ("font", Font)]


def record_shipped_library() -> None:
  lib = HERE / LIB_NAME
  if not lib.is_file() or lib.stat().st_size == 0:
    raise FileNotFoundError(f"{lib} was not built")
  canvas._digest_path(lib).write_text(f"{canvas._sources_digest(list(SOURCES))} {canvas._file_digest(lib)}\n")


def _build() -> Path:
  out = HERE / LIB_NAME
  sources = list(SOURCES)
  if canvas._fresh(out, sources):
    return out
  target = canvas.build_target(out)
  if canvas._fresh(target, sources):
    return target
  return _compile(target, sources)


def _compile(target: Path, sources: list[Path]) -> Path:
  with canvas.BUILD_LOCK:
    digest = canvas._sources_digest(sources)
    canvas._invalidate(target)
    tmp = canvas._private_tmp(target)
    try:
      opt = [*(SANITIZE_FLAGS if SANITIZE else ["-O2"]), *os.environ.get("IQ_NATIVE_CFLAGS", "").split()]
      objs = objcache.compile_all([(["cc", *opt, "-fPIC", f"-I{SOFT}", f"-I{HERE}", f"-I{QUIRC}"], src) for src in INPUTS])
      link = ["-fsanitize=address,undefined"] if SANITIZE else []
      subprocess.run(["cc", "-shared", *link, "-o", str(tmp), *map(str, objs), "-lm", "-lz", "-lpthread", "-lsqlite3", "-ldl"], check=True)
      os.replace(tmp, target)
    finally:
      tmp.unlink(missing_ok=True)
    canvas._digest_path(target).write_text(f"{digest} {canvas._file_digest(target)}\n")
    return target


@functools.cache
def lib() -> ctypes.CDLL:
  lib = ctypes.CDLL(str(_build()))
  P = ctypes.POINTER
  lib.iq_scene_border.argtypes = [P(Ops), P(View), Rect, ctypes.c_int, ctypes.c_int]
  lib.iq_scene_border.restype = ctypes.c_int
  lib.iq_scene_camera_corners.argtypes = [P(Ops), P(View), Rect, ctypes.c_double]
  lib.iq_scene_camera_corners.restype = ctypes.c_int
  lib.iq_scene_alert_card.argtypes = [P(Ops), P(View), Rect, P(AlertDraw)]
  lib.iq_scene_alert_card.restype = ctypes.c_int
  lib.iq_scene_alert_full.argtypes = [P(Ops), P(View), Rect, P(AlertDraw), P(Emoji)]
  lib.iq_scene_alert_full.restype = ctypes.c_int
  lib.iq_scene_label.argtypes = [P(Ops), P(Font), ctypes.c_void_p, ctypes.c_int, P(Label), P(Emoji)]
  lib.iq_scene_label.restype = ctypes.c_int
  lib.iq_scene_wrap.argtypes = [P(Font), ctypes.c_void_p, ctypes.c_int, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
  lib.iq_scene_wrap.restype = ctypes.c_int
  lib.iq_scene_wrap_faces.argtypes = [P(Font), P(Font), ctypes.c_void_p, ctypes.c_int, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                                      ctypes.c_double, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
  lib.iq_scene_wrap_faces.restype = ctypes.c_int
  lib.iq_scene_bold_face.argtypes = [P(Font), P(Font), ctypes.c_void_p, ctypes.c_int]
  lib.iq_scene_bold_face.restype = P(Font)
  lib.iq_scene_label_faces.argtypes = [P(Ops), P(Font), P(Font), ctypes.c_void_p, ctypes.c_int, P(Label), P(Emoji)]
  lib.iq_scene_label_faces.restype = ctypes.c_int
  lib.iq_scene_measure.argtypes = [P(Font), ctypes.c_void_p, ctypes.c_int, ctypes.c_double, ctypes.c_double]
  lib.iq_scene_measure.restype = ctypes.c_double
  lib.iq_scene_wrap_sp.argtypes = [P(Font), ctypes.c_void_p, ctypes.c_int, ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                                   ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
  lib.iq_scene_wrap_sp.restype = ctypes.c_int
  lib.iq_scene_measure_sp.argtypes = [P(Font), ctypes.c_void_p, ctypes.c_int, ctypes.c_double, ctypes.c_double, ctypes.c_double]
  lib.iq_scene_measure_sp.restype = ctypes.c_double
  lib.iq_scene_is_emoji.argtypes = [ctypes.c_uint32]
  lib.iq_scene_is_space.argtypes = [ctypes.c_uint32]
  lib.iq_py_floordiv.argtypes = [ctypes.c_double, ctypes.c_double]
  lib.iq_py_floordiv.restype = ctypes.c_double
  lib.iq_scene_hud_header.argtypes = [P(Ops), Rect]
  lib.iq_scene_set_speed.argtypes = [P(Ops), Rect, P(HudText)]
  lib.iq_scene_limit_sign.argtypes = [P(Ops), Rect, P(HudText), ctypes.c_int, ctypes.c_uint32, ctypes.c_double]
  lib.iq_scene_current_speed.argtypes = [P(Ops), Rect, P(HudText)]
  lib.iq_scene_exp_button.argtypes = [P(Ops), Rect, ctypes.c_double, ctypes.c_int, P(Image)]
  lib.iq_scene_cruise_fault.argtypes = [P(Ops), Rect, P(Image)]
  lib.iq_torque_build.argtypes = [P(TorqueBuilt), Rect, Rect, ctypes.c_double, ctypes.c_double, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_double]
  lib.iq_torque_build_mici.argtypes = [P(TorqueBuilt), Rect, Rect, ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_double]
  lib.iq_torque_draw.argtypes = [P(Ops), P(View), P(TorqueBuilt), Rect]
  lib.iq_mici_vignette_alpha.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_char_p]
  lib.iq_torque_cache_reset.restype = None
  lib.iq_torque_arc.argtypes = [ctypes.c_int, ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                                ctypes.c_int, ctypes.c_void_p]
  lib.iq_scene_clip_to_width.argtypes = [P(Font), P(Font), ctypes.c_void_p, ctypes.c_int, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                                         ctypes.c_void_p]
  lib.iq_scene_road_name.argtypes = [P(Ops), Rect, P(Text), P(Font), P(Font), ctypes.c_double]
  lib.iq_turn_lamp_alpha.argtypes = [ctypes.c_double, ctypes.c_double]
  lib.iq_turn_lamp_alpha.restype = ctypes.c_uint32
  lib.iq_scene_turn_lamp.argtypes = [P(Ops), Rect, ctypes.c_uint32, P(Image)]
  lib.iq_scene_dev_metrics.argtypes = [P(Ops), Rect, P(DevMetrics)]
  lib.iq_ease_out.argtypes = [ctypes.c_double, ctypes.c_double, ctypes.c_double]
  lib.iq_ease_out.restype = ctypes.c_double
  lib.iq_warning_colour.argtypes = [ctypes.c_double]
  lib.iq_warning_colour.restype = ctypes.c_uint32
  lib.iq_scene_soft_warning.argtypes = [P(Ops), Rect, ctypes.c_double, P(Image)]
  lib.iq_model_build.argtypes = [P(ModelBuilt), P(ModelInput)]
  lib.iq_model_draw.argtypes = [P(Ops), P(View), Rect, P(ModelBuilt), P(ModelDraw)]
  lib.iq_model_leads_build.argtypes = [P(ModelLeads), P(ModelInput), P(ModelRadar)]
  lib.iq_model_stop_corners.argtypes = [ctypes.c_void_p, P(ModelInput), ctypes.c_int, ctypes.c_double, ctypes.c_double]
  lib.iq_model_exp_gradient.argtypes = [P(ModelDraw), P(ModelBuilt), Rect, ctypes.c_void_p, ctypes.c_int]
  lib.iq_model_leads.argtypes = [P(Ops), ctypes.c_int, P(ModelLeads)]
  lib.iq_model_leads_assist.argtypes = [P(Ops), ctypes.c_int, P(ModelLeads), ctypes.c_int, ctypes.c_double]
  lib.iq_lead_assist_init.argtypes = [P(LeadAssist)]
  lib.iq_lead_assist_clear.argtypes = [P(LeadAssist)]
  lib.iq_lead_assist_level.argtypes = [P(LeadAssist)]
  lib.iq_lead_assist_level.restype = ctypes.c_double
  lib.iq_lead_assist_update.argtypes = [P(LeadAssist), ctypes.c_double, ctypes.c_int, ctypes.c_int, ctypes.c_int, P(ctypes.c_int32 * 2)]
  lib.iq_lead_assist_update.restype = ctypes.c_double
  lib.iq_model_dots.argtypes = [P(Ops), ctypes.c_void_p, ctypes.c_int]
  lib.iq_model_stop_point.argtypes = [P(Ops), P(View), ctypes.c_void_p, ctypes.c_double]
  lib.iq_model_chevron.argtypes = [P(Ops), Rect, P(Text), P(Font), ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
                                   ctypes.c_int]
  lib.iq_nav_fallback_background.argtypes = [P(Ops), Rect]
  lib.iq_nav_ego_arrow.argtypes = [P(Ops), P(View), ctypes.c_double, ctypes.c_double, ctypes.c_double]
  lib.iq_nav_distance_text.argtypes = [ctypes.c_double, ctypes.c_void_p]
  lib.iq_nav_details.argtypes = [P(Ops), Rect, P(NavDetails)]
  lib.iq_py_hypot.argtypes = [ctypes.c_double, ctypes.c_double]
  lib.iq_py_hypot.restype = ctypes.c_double
  lib.iq_nav_mercator_px.argtypes = [ctypes.c_double] * 5 + [ctypes.c_void_p]
  lib.iq_nav_mercator_px.restype = None
  lib.iq_nav_project_point.argtypes = [ctypes.c_double] * 10 + [ctypes.c_void_p]
  lib.iq_nav_project_point.restype = None
  lib.iq_nav_route_overlay.argtypes = [P(Ops), Rect, P(NavRoute)]
  lib.iq_nav_map_surface_begin.argtypes = [P(Ops), Rect]
  lib.iq_nav_map_surface_end.argtypes = [P(Ops), Rect, ctypes.c_int]
  lib.iq_tiles_visible.argtypes = [P(TileView)] + [ctypes.c_double] * 5 + [ctypes.c_int, ctypes.c_double, ctypes.c_double, ctypes.c_void_p,
                                                                             ctypes.c_int]
  lib.iq_tiles_fallback.argtypes = [P(TileSource), ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
  lib.iq_tiles_draw_online.argtypes = [P(Ops), Rect, P(TileView), P(TileSource), ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
                                       P(ctypes.c_int)]
  lib.iq_tiles_draw_offline.argtypes = [P(Ops), Rect, P(TileView), P(TileSource), ctypes.c_void_p, ctypes.c_int, P(ctypes.c_int)]
  lib.iq_tiles_source_tile.argtypes = [P(TileView), TileKey, P(TileKey), P(ctypes.c_int)]
  lib.iq_tiles_source_tile.restype = None
  lib.iq_nav_lerp.argtypes = [ctypes.c_double] * 3
  lib.iq_nav_lerp.restype = ctypes.c_double
  lib.iq_nav_lerp_angle.argtypes = [ctypes.c_double] * 3
  lib.iq_nav_lerp_angle.restype = ctypes.c_double
  lib.iq_nav_destination_point.argtypes = [ctypes.c_double] * 4 + [ctypes.c_void_p]
  lib.iq_marker_motion_update.argtypes = [P(MarkerMotion)] + [ctypes.c_double] * 7 + [ctypes.c_int, ctypes.c_void_p]
  lib.iq_marker_motion_reset.argtypes = [P(MarkerMotion)]
  lib.iq_marker_motion_reset.restype = None
  lib.iq_nav_fit_zoom.argtypes = [ctypes.c_void_p, ctypes.c_int] + [ctypes.c_double] * 7 + [ctypes.c_void_p]
  lib.iq_nav_choose_camera.argtypes = [ctypes.c_double] * 3 + [ctypes.c_void_p, ctypes.c_int] + [ctypes.c_double] * 5 + [ctypes.c_void_p]
  lib.iq_nav_route_ahead_index.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_double, ctypes.c_double]
  lib.iq_nav_project_polyline.argtypes = [ctypes.c_void_p, ctypes.c_int] + [ctypes.c_double] * 8 + [ctypes.c_void_p]
  lib.iq_nav_project_polyline.restype = None
  lib.iq_nav_turn_shift.argtypes = [ctypes.c_double] * 8 + [ctypes.c_void_p]
  lib.iq_round_digits.argtypes = [ctypes.c_double, ctypes.c_int]
  lib.iq_round_digits.restype = ctypes.c_double
  lib.iq_filter_init.argtypes = [P(Filter), ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_int]
  lib.iq_filter_init.restype = None
  lib.iq_filter_update.argtypes = [P(Filter), ctypes.c_double]
  lib.iq_filter_update.restype = ctypes.c_double
  lib.iq_torque_target.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_double, ctypes.c_double, ctypes.c_double]
  lib.iq_torque_target.restype = ctypes.c_double
  lib.iq_format_fixed.argtypes = [ctypes.c_double, ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_int]
  lib.iq_dev_readouts.argtypes = [P(DevIn), P(DevColours), P(DevOut)]
  lib.iq_png_decode.argtypes = [ctypes.c_char_p, ctypes.c_size_t, P(ImageBuf)]
  lib.iq_png_decode_alpha.argtypes = [ctypes.c_char_p, ctypes.c_size_t, P(ImageBuf)]
  lib.iq_image_free.argtypes = [P(ImageBuf)]
  lib.iq_image_free.restype = None
  lib.iq_bmfont_parse.argtypes = [ctypes.c_char_p, ctypes.c_size_t, P(BmFont)]
  lib.iq_bmfont_free.argtypes = [P(BmFont)]
  lib.iq_bmfont_free.restype = None
  lib.iq_image_resample.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
  lib.iq_image_resample_soft.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
  lib.iq_emoji_new.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_uint64]
  lib.iq_emoji_new.restype = ctypes.c_void_p
  lib.iq_emoji_free.argtypes = [ctypes.c_void_p]
  lib.iq_emoji_set_layout.argtypes = [ctypes.c_void_p, ctypes.c_int]
  lib.iq_emoji_set_layout.restype = None
  lib.iq_emoji_layout.argtypes = [ctypes.c_void_p]
  lib.iq_emoji_free.restype = None
  lib.iq_emoji_frame.argtypes = [ctypes.c_void_p]
  lib.iq_emoji_frame.restype = None
  lib.iq_emoji_render.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
  lib.iq_emoji_lookup.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, P(Texture)]
  lib.iq_emoji_scaled.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_double, ctypes.c_double]
  lib.iq_emoji_scaled.restype = ctypes.c_uint64
  lib.iq_emoji_bitmap.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
  lib.iq_emoji_bitmap.restype = ctypes.c_void_p
  lib.iq_emoji_scene.argtypes = [ctypes.c_void_p, P(Emoji)]
  lib.iq_emoji_scene.restype = None
  lib.iq_emoji_stats.argtypes = [ctypes.c_void_p, P(EmojiStats)]
  lib.iq_emoji_stats.restype = None
  lib.iq_image_load.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, P(ImageBuf)]
  lib.iq_tex_init.argtypes = [P(Tex), ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
  lib.iq_tex_free.argtypes = [P(Tex)]
  lib.iq_tex_free.restype = None
  lib.iq_tex_pack.argtypes = [P(Tex)]
  lib.iq_tex_scene.argtypes = [P(Tex), ctypes.c_uint64, P(Image)]
  lib.iq_tex_scene.restype = None
  lib.iq_font_load.argtypes = [P(StoreFont), ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_uint64]
  lib.iq_font_free.argtypes = [P(StoreFont)]
  lib.iq_font_free.restype = None
  lib.iq_utf8_decode.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
  lib.iq_alert_make.argtypes = [P(AlertSel), ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
  lib.iq_alert_select.argtypes = [P(AlertIn), P(AlertSel)]
  lib.iq_alert_step.argtypes = [P(AlertState), P(AlertIn), P(AlertFrame)]
  lib.iq_alert_reset.argtypes = [P(AlertState)]
  lib.iq_alert_reset.restype = None
  lib.iq_np_interp.argtypes = [ctypes.c_double, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
  lib.iq_np_interp.restype = ctypes.c_double
  lib.iq_true_speed_load.argtypes = [P(TrueSpeed), ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
  lib.iq_displayed_speed.argtypes = [P(TrueSpeed), ctypes.c_double, ctypes.c_double]
  lib.iq_displayed_speed.restype = ctypes.c_double
  lib.iq_hud_state_init.argtypes = [P(HudState)]
  lib.iq_hud_state_init.restype = None
  lib.iq_hud_state_update.argtypes = [P(HudState), P(HudIn)]
  lib.iq_mat3_mul.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
  lib.iq_mat3_mul.restype = None
  lib.iq_rot_from_euler.argtypes = [ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_void_p]
  lib.iq_rot_from_euler.restype = None
  lib.iq_road_camera_init.argtypes = [P(RoadCamera)]
  lib.iq_road_camera_init.restype = None
  lib.iq_road_camera_device.argtypes = [P(RoadCamera), ctypes.c_char_p, ctypes.c_char_p]
  lib.iq_road_camera_update.argtypes = [P(RoadCamera), ctypes.c_int, ctypes.c_int64, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
                                        ctypes.c_void_p, ctypes.c_int]
  lib.iq_road_camera_transforms.argtypes = [P(RoadCamera), ctypes.c_int] + [ctypes.c_double] * 6 + [ctypes.c_void_p] * 3
  lib.iq_road_camera_transforms.restype = None
  lib.iq_render_path_height.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
  lib.iq_render_path_height.restype = ctypes.c_double
  lib.iq_engagement.argtypes = [P(EngagementIn), P(ctypes.c_int)]
  lib.iq_eps_lateral_off.argtypes = [P(EpsDisplay), ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_double]
  lib.iq_ui_status_init.argtypes = [P(UiStatus)]
  lib.iq_ui_status_init.restype = None
  lib.iq_ui_status_update.argtypes = [P(UiStatus), ctypes.c_int, ctypes.c_int, P(EngagementIn), ctypes.c_int64, ctypes.c_double]
  lib.iq_turn_signals_init.argtypes = [P(TurnSignals)]
  lib.iq_turn_signals_init.restype = None
  lib.iq_turn_signals_update.argtypes = [P(TurnSignals), ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_double]
  lib.iq_turn_signals_update.restype = None
  lib.iq_scene_environment.argtypes = [P(Ops), P(View), Rect, P(EnvInput)]
  lib.iq_road_overlay_init.argtypes = [P(RoadOverlay)]
  lib.iq_road_overlay_init.restype = None
  lib.iq_road_overlay_free.argtypes = [P(RoadOverlay)]
  lib.iq_road_overlay_free.restype = None
  lib.iq_road_overlay_forget.argtypes = [P(RoadOverlay)]
  lib.iq_road_overlay_forget.restype = None
  lib.iq_road_overlay_changed.argtypes = [P(RoadOverlay), ctypes.c_void_p, ctypes.c_size_t, Rect]
  lib.iq_road_overlay_draw.argtypes = [P(RoadOverlay), ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, Rect,
                                       P(ctypes.c_int * 2)]
  lib.iq_vision_dots_reset.argtypes = [P(VisionDots)]
  lib.iq_vision_dots_reset.restype = None
  lib.iq_vision_dots_update.argtypes = [P(VisionDots), P(VisionFrame), ctypes.c_void_p, P(ModelLeads), Rect]
  lib.iq_chevron_labels.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_void_p]
  lib.iq_chevron_alpha.argtypes = [ctypes.c_double, ctypes.c_int]
  lib.iq_chevron_alpha.restype = ctypes.c_double
  lib.iq_model_lead_status.argtypes = [P(Ops), Rect, P(ChevronState), P(ctypes.c_double), P(ModelRadar), P(ModelLeads)]
  lib.iq_scene_emac_status.argtypes = [P(Ops), Rect, P(EmacStatus)]
  lib.iq_emac_power_text.argtypes = [ctypes.c_double, ctypes.c_void_p]
  lib.iq_scene_live_audio_badge.argtypes = [P(Ops), Rect, P(Text), P(Font), ctypes.c_double, ctypes.c_int, ctypes.c_int]
  lib.iq_limit_highlight.argtypes = [ctypes.c_int, ctypes.c_double, ctypes.c_double, P(ctypes.c_uint32), P(ctypes.c_double)]
  lib.iq_round_text.argtypes = [ctypes.c_double, ctypes.c_int, ctypes.c_void_p]
  lib.iq_onroad_placement.argtypes = [ctypes.c_int, P(Placement)]
  lib.iq_onroad_placement_ok.argtypes = [P(Placement)]
  lib.iq_onroad_apply_placement.argtypes = [ctypes.c_int]
  assert lib.iq_sizeof_scene_view() == ctypes.sizeof(View)
  assert lib.iq_sizeof_alert_draw() == ctypes.sizeof(AlertDraw)
  assert lib.iq_sizeof_scene_label() == ctypes.sizeof(Label)
  assert lib.iq_sizeof_hud_text() == ctypes.sizeof(HudText)
  assert lib.iq_sizeof_torque_built() == ctypes.sizeof(TorqueBuilt)
  assert lib.iq_sizeof_emac_status() == ctypes.sizeof(EmacStatus)
  assert lib.iq_sizeof_model_input() == ctypes.sizeof(ModelInput)
  assert lib.iq_sizeof_model_built() == ctypes.sizeof(ModelBuilt)
  assert lib.iq_sizeof_model_draw() == ctypes.sizeof(ModelDraw)
  assert lib.iq_sizeof_model_leads() == ctypes.sizeof(ModelLeads)
  assert lib.iq_sizeof_lead_assist() == ctypes.sizeof(LeadAssist)
  assert lib.iq_sizeof_model_dot() == ctypes.sizeof(ModelDot)
  assert lib.iq_sizeof_model_radar() == ctypes.sizeof(ModelRadar)
  assert lib.iq_sizeof_vision_frame() == ctypes.sizeof(VisionFrame)
  assert lib.iq_sizeof_vision_dots() == ctypes.sizeof(VisionDots)
  assert lib.iq_sizeof_chevron_state() == ctypes.sizeof(ChevronState)
  assert lib.iq_sizeof_road_overlay() == ctypes.sizeof(RoadOverlay)
  assert lib.iq_sizeof_env_input() == ctypes.sizeof(EnvInput)
  assert lib.iq_sizeof_nav_details() == ctypes.sizeof(NavDetails)
  assert lib.iq_sizeof_nav_route() == ctypes.sizeof(NavRoute)
  assert lib.iq_sizeof_tile_view() == ctypes.sizeof(TileView)
  assert lib.iq_sizeof_marker_motion() == ctypes.sizeof(MarkerMotion)
  assert lib.iq_sizeof_dev_in() == ctypes.sizeof(DevIn)
  assert lib.iq_sizeof_dev_out() == ctypes.sizeof(DevOut)
  assert lib.iq_sizeof_filter() == ctypes.sizeof(Filter)
  assert lib.iq_sizeof_bmfont() == ctypes.sizeof(BmFont)
  assert lib.iq_sizeof_image() == ctypes.sizeof(ImageBuf)
  assert lib.iq_sizeof_tex() == ctypes.sizeof(Tex)
  assert lib.iq_sizeof_alert_state() == ctypes.sizeof(AlertState)
  assert lib.iq_sizeof_true_speed() == ctypes.sizeof(TrueSpeed)
  assert lib.iq_sizeof_road_camera() == ctypes.sizeof(RoadCamera)
  assert lib.iq_sizeof_engagement_in() == ctypes.sizeof(EngagementIn)
  assert lib.iq_sizeof_ui_status() == ctypes.sizeof(UiStatus)
  assert lib.iq_sizeof_turn_signals() == ctypes.sizeof(TurnSignals)
  assert lib.iq_sizeof_hud_in() == ctypes.sizeof(HudIn)
  assert lib.iq_sizeof_hud_state() == ctypes.sizeof(HudState)
  assert lib.iq_sizeof_alert_in() == ctypes.sizeof(AlertIn)
  assert lib.iq_sizeof_alert_frame() == ctypes.sizeof(AlertFrame)
  assert lib.iq_sizeof_font() == ctypes.sizeof(StoreFont)
  lib.iq_nav_panel_init.argtypes = [P(NavPanel)]
  lib.iq_nav_panel_init.restype = None
  lib.iq_nav_panel_update.argtypes = [P(NavPanel), P(NavPanelIn), P(NavHost)]
  lib.iq_nav_panel_maps_enabled.argtypes = [P(NavPanel), ctypes.c_double, ctypes.c_int, ctypes.c_int, P(NavHost)]
  lib.iq_py_round_digits.argtypes = [ctypes.c_double, ctypes.c_int]
  lib.iq_py_round_digits.restype = ctypes.c_double
  assert lib.iq_sizeof_nav_panel() == ctypes.sizeof(NavPanel)
  assert lib.iq_sizeof_nav_panel_in() == ctypes.sizeof(NavPanelIn)
  assert lib.iq_sizeof_nav_host() == ctypes.sizeof(NavHost)
  assert lib.iq_sizeof_nav_pointer_in() == ctypes.sizeof(NavPointerIn)
  lib.iq_nav_display_next_valid.argtypes = [P(NavPanel)]
  lib.iq_nav_icon_index.argtypes = [P(NavPanel)]
  lib.iq_nav_split_scene.argtypes = [P(Ops), P(NavPanel), Rect, P(NavHost)]
  lib.iq_nav_live_pointer.argtypes = [P(Ops), P(View), P(NavPanel), Rect, P(NavPointerIn), P(NavHost)]
  lib.iq_nav_turn_scene.argtypes = [P(Ops), P(NavPanel), Rect, P(NavPointerIn), P(NavHost)]
  lib.iq_nav_details_card.argtypes = [P(Ops), P(NavPanel), Rect, P(NavDetails), ctypes.c_void_p]
  lib.iq_nav_card_new.argtypes = [ctypes.c_int, ctypes.c_int]
  lib.iq_nav_card_new.restype = ctypes.c_void_p
  lib.iq_nav_card_free.argtypes = [ctypes.c_void_p]
  lib.iq_nav_card_free.restype = None
  lib.iq_nav_card_cancel_job.argtypes = [ctypes.c_void_p]
  lib.iq_nav_card_cancel_job.restype = None
  lib.iq_nav_card_sync.argtypes = [ctypes.c_void_p, P(NavPanel)]
  lib.iq_nav_card_sync.restype = None
  lib.iq_nav_card_run_job.argtypes = [ctypes.c_void_p, P(NavPanel), ctypes.c_double, P(NavPointerIn), P(NavHost)]
  lib.iq_nav_card_wait.argtypes = [ctypes.c_void_p]
  lib.iq_nav_render_split.argtypes = [P(Ops), P(View), ctypes.c_void_p, P(NavPanel), Rect, P(NavPointerIn), P(NavPanelIn), P(NavHost)]
  lib.iq_nav_card_target.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int64), ctypes.POINTER(ctypes.c_void_p),
                                     ctypes.POINTER(Image)]
  lib.iq_nav_card_stats.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int64)]
  lib.iq_nav_card_stats.restype = None
  assert lib.iq_sizeof_nav_tiles_info() == ctypes.sizeof(NavTilesInfo)
  assert lib.iq_sizeof_nav_tiles_config() == ctypes.sizeof(NavTilesConfig)
  assert lib.iq_sizeof_nav_tiles_io() == ctypes.sizeof(NavTilesIo)
  lib.iq_nav_tiles_new.argtypes = [P(NavTilesConfig), P(NavTilesIo), ctypes.c_int]
  lib.iq_nav_tiles_new.restype = ctypes.c_void_p
  lib.iq_nav_tiles_free.argtypes = [ctypes.c_void_p]
  lib.iq_nav_tiles_free.restype = None
  lib.iq_nav_tiles_host.argtypes = [ctypes.c_void_p, ctypes.c_void_p, P(NavHost)]
  lib.iq_nav_tiles_host.restype = None
  lib.iq_nav_tiles_op.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.POINTER(ctypes.c_double), ctypes.c_int32]
  lib.iq_nav_tiles_op.restype = None
  lib.iq_nav_tiles_query.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32]
  lib.iq_nav_tiles_draw.argtypes = [ctypes.c_void_p, P(Ops), ctypes.c_int32, P(Rect), ctypes.c_double, ctypes.c_double, ctypes.c_double]
  lib.iq_nav_tiles_wait.argtypes = [ctypes.c_void_p]
  lib.iq_nav_tiles_wait.restype = None
  lib.iq_nav_tiles_info.argtypes = [ctypes.c_void_p, ctypes.c_int, P(NavTilesInfo)]
  lib.iq_nav_tiles_list.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, P(NavTileEntry), ctypes.c_int]
  lib.iq_nav_tiles_texture.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, P(Image), ctypes.POINTER(ctypes.c_void_p),
                                       ctypes.POINTER(ctypes.c_int32), ctypes.POINTER(ctypes.c_int32)]
  lib.iq_nav_tiles_offline_paths.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_double, ctypes.c_double, ctypes.c_int, ctypes.c_char_p,
                                             ctypes.c_char_p, ctypes.c_size_t]
  lib.iq_nav_tiles_rejected.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
  lib.iq_tile_decode.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int, P(Tex)]
  lib.iq_tile_cache_path.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, TileKey, ctypes.c_char_p, ctypes.c_size_t]
  return lib
