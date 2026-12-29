import ctypes
import os
from dataclasses import dataclass
from typing import Any
from iqpilot.common.swaglog import cloudlog

EGL_LINUX_DMA_BUF_EXT = 0x3270
EGL_WIDTH = 0x3057
EGL_HEIGHT = 0x3056
EGL_LINUX_DRM_FOURCC_EXT = 0x3271
EGL_DMA_BUF_PLANE0_FD_EXT = 0x3272
EGL_DMA_BUF_PLANE0_OFFSET_EXT = 0x3273
EGL_DMA_BUF_PLANE0_PITCH_EXT = 0x3274
EGL_DMA_BUF_PLANE1_FD_EXT = 0x3275
EGL_DMA_BUF_PLANE1_OFFSET_EXT = 0x3276
EGL_DMA_BUF_PLANE1_PITCH_EXT = 0x3277
EGL_NONE = 0x3038
GL_TEXTURE0 = 0x84C0
GL_TEXTURE_EXTERNAL_OES = 0x8D65
GL_TEXTURE_MIN_FILTER = 0x2801
GL_TEXTURE_MAG_FILTER = 0x2800
GL_TEXTURE_WRAP_S = 0x2802
GL_TEXTURE_WRAP_T = 0x2803
GL_LINEAR = 0x2601
GL_CLAMP_TO_EDGE = 0x812F

DRM_FORMAT_NV12 = 842094158


@dataclass
class EGLImage:

  egl_image: Any
  fd: int


@dataclass
class EGLState:

  initialized: bool = False
  egl_lib: Any = None
  gles_lib: Any = None

  display: Any = None

  NO_CONTEXT: Any = None
  NO_DISPLAY: Any = None
  NO_IMAGE_KHR: Any = None

  get_current_display: Any = None
  create_image_khr: Any = None
  destroy_image_khr: Any = None
  image_target_texture: Any = None
  get_error: Any = None
  swap_interval: Any = None
  bind_texture: Any = None
  active_texture: Any = None
  flush: Any = None
  finish: Any = None


_egl = EGLState()


def _load_extension(name: str, restype: Any, argtypes: tuple, lib: Any) -> Any:
  try:
    return getattr(lib, name)
  except AttributeError:
    pass

  addr = _egl.egl_lib.eglGetProcAddress(name.encode())
  if not addr:
    raise RuntimeError(f"EGL extension entry point not available: {name}")
  return ctypes.CFUNCTYPE(restype, *argtypes)(addr)


def _bind(lib: Any, name: str, restype: Any, argtypes: tuple) -> Any:
  function = getattr(lib, name)
  function.restype = restype
  function.argtypes = argtypes
  return function


def init_egl() -> bool:
  global _egl

  if _egl.initialized:
    return True

  try:
    void_p, c_int, c_uint = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint

    _egl.egl_lib = ctypes.CDLL("libEGL.so")
    _egl.gles_lib = ctypes.CDLL("libGLESv2.so")

    _egl.NO_CONTEXT = None
    _egl.NO_DISPLAY = None
    _egl.NO_IMAGE_KHR = None

    _bind(_egl.egl_lib, "eglGetProcAddress", void_p, (ctypes.c_char_p,))
    _egl.get_current_display = _bind(_egl.egl_lib, "eglGetCurrentDisplay", void_p, ())
    _egl.swap_interval = _bind(_egl.egl_lib, "eglSwapInterval", c_uint, (void_p, c_int))
    _egl.get_error = _bind(_egl.egl_lib, "eglGetError", c_int, ())
    _egl.bind_texture = _bind(_egl.gles_lib, "glBindTexture", None, (c_uint, c_uint))
    _egl.active_texture = _bind(_egl.gles_lib, "glActiveTexture", None, (c_uint,))
    _egl.flush = _bind(_egl.gles_lib, "glFlush", None, ())
    _egl.finish = _bind(_egl.gles_lib, "glFinish", None, ())
    _bind(_egl.gles_lib, "glGenTextures", None, (c_int, ctypes.POINTER(c_uint)))
    _bind(_egl.gles_lib, "glDeleteTextures", None, (c_int, ctypes.POINTER(c_uint)))
    _bind(_egl.gles_lib, "glTexParameteri", None, (c_uint, c_uint, c_int))

    _egl.create_image_khr = _load_extension(
      "eglCreateImageKHR", void_p, (void_p, void_p, c_uint, void_p, ctypes.POINTER(c_int)), _egl.egl_lib)
    _egl.destroy_image_khr = _load_extension(
      "eglDestroyImageKHR", c_uint, (void_p, void_p), _egl.egl_lib)
    _egl.image_target_texture = _load_extension(
      "glEGLImageTargetTexture2DOES", None, (c_uint, void_p), _egl.gles_lib)

    _egl.display = _egl.get_current_display()
    if _egl.display == _egl.NO_DISPLAY:
      raise RuntimeError("Failed to get EGL display")

    _egl.initialized = True
    return True
  except Exception as e:
    cloudlog.exception(f"EGL initialization failed: {e}")
    _egl.initialized = False
    return False


def create_egl_image(width: int, height: int, stride: int, fd: int, uv_offset: int) -> EGLImage | None:
  assert _egl.initialized, "EGL not initialized"

  try:
    dup_fd = os.dup(fd)
  except OSError as e:
    cloudlog.exception(f"Failed to duplicate frame fd when creating EGL image: {e}")
    return None

  img_attrs = [
    EGL_WIDTH, width,
    EGL_HEIGHT, height,
    EGL_LINUX_DRM_FOURCC_EXT, DRM_FORMAT_NV12,
    EGL_DMA_BUF_PLANE0_FD_EXT, dup_fd,
    EGL_DMA_BUF_PLANE0_OFFSET_EXT, 0,
    EGL_DMA_BUF_PLANE0_PITCH_EXT, stride,
    EGL_DMA_BUF_PLANE1_FD_EXT, dup_fd,
    EGL_DMA_BUF_PLANE1_OFFSET_EXT, uv_offset,
    EGL_DMA_BUF_PLANE1_PITCH_EXT, stride,
    EGL_NONE
  ]

  attr_array = (ctypes.c_int * len(img_attrs))(*img_attrs)
  egl_image = _egl.create_image_khr(_egl.display, _egl.NO_CONTEXT, EGL_LINUX_DMA_BUF_EXT, None, attr_array)

  if egl_image == _egl.NO_IMAGE_KHR:
    cloudlog.error(f"Failed to create EGL image: {_egl.get_error()}")
    os.close(dup_fd)
    return None

  return EGLImage(egl_image=egl_image, fd=dup_fd)


def destroy_egl_image(egl_image: EGLImage) -> None:
  assert _egl.initialized, "EGL not initialized"

  _egl.destroy_image_khr(_egl.display, egl_image.egl_image)

  try:
    os.close(egl_image.fd)
  except OSError:
    pass


def create_external_texture() -> int:
  assert _egl.initialized, "EGL not initialized"
  texture = ctypes.c_uint(0)
  _egl.gles_lib.glGenTextures(1, ctypes.byref(texture))
  _egl.active_texture(GL_TEXTURE0)
  _egl.bind_texture(GL_TEXTURE_EXTERNAL_OES, texture.value)
  for parameter, value in ((GL_TEXTURE_MIN_FILTER, GL_LINEAR), (GL_TEXTURE_MAG_FILTER, GL_LINEAR),
                           (GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE), (GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)):
    _egl.gles_lib.glTexParameteri(GL_TEXTURE_EXTERNAL_OES, parameter, value)
  return int(texture.value)


def destroy_external_texture(texture_id: int) -> None:
  assert _egl.initialized, "EGL not initialized"
  _egl.gles_lib.glDeleteTextures(1, ctypes.byref(ctypes.c_uint(texture_id)))


def bind_egl_image_to_texture(texture_id: int, egl_image: EGLImage) -> None:
  assert _egl.initialized, "EGL not initialized"

  _egl.active_texture(GL_TEXTURE0)
  _egl.bind_texture(GL_TEXTURE_EXTERNAL_OES, texture_id)
  _egl.image_target_texture(GL_TEXTURE_EXTERNAL_OES, egl_image.egl_image)
  _egl.flush()


_frame_libs: tuple[Any, Any] | None = None


def _load_frame_libs() -> tuple[Any, Any] | None:
  global _frame_libs
  if _frame_libs is None:
    try:
      egl = ctypes.CDLL("libEGL.so")
      gles = ctypes.CDLL("libGLESv2.so")
    except OSError as e:
      cloudlog.exception(f"EGL load failed: {e}")
      return None
    egl.eglGetCurrentDisplay.restype = ctypes.c_void_p
    egl.eglGetCurrentDisplay.argtypes = ()
    egl.eglSwapInterval.restype = ctypes.c_uint
    egl.eglSwapInterval.argtypes = (ctypes.c_void_p, ctypes.c_int)
    gles.glFinish.restype = None
    gles.glFinish.argtypes = ()
    _frame_libs = (egl, gles)
  return _frame_libs


def set_swap_interval(interval: int) -> bool:
  libs = _load_frame_libs()
  if libs is None:
    return False
  egl = libs[0]
  display = egl.eglGetCurrentDisplay()
  if not display:
    return False
  return bool(egl.eglSwapInterval(display, max(0, int(interval))))


def finish_gl() -> bool:
  libs = _load_frame_libs()
  if libs is None:
    return False
  libs[1].glFinish()
  return True
