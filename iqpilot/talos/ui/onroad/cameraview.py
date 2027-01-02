import platform
import numpy as np
import raylib_nb as rl

from iqpilot.cereal.visionipc import VisionStreamType
from msgq.visionipc import VisionIpcClient, VisionBuf
from iqpilot.common.swaglog import cloudlog
from iqpilot.system.hardware import EGL_DMA_BUF_SUPPORTED, egl_dma_buf_usable
from iqpilot.system.ui.lib.application import gui_app
from iqpilot.system.ui.lib.egl import (init_egl, create_egl_image, destroy_egl_image, bind_egl_image_to_texture,
                                       create_external_texture, destroy_external_texture, EGLImage)
from iqpilot.system.ui.widgets import Widget
from iqpilot.talos.ui.ui_state import ui_state

CONNECTION_RETRY_INTERVAL = 0.2
STREAM_STALL_S = 0.5
STREAM_GAP_S = 0.2
STREAM_RESUME_S = 0.25
STREAM_RETURN_S = 2.0
STREAM_RETURN_MAX_S = 30.0
ROAD_STREAMS = (VisionStreamType.VISION_STREAM_ROAD, VisionStreamType.VISION_STREAM_WIDE_ROAD)

VERSION = """
#version 300 es
precision mediump float;
"""
if platform.system() == "Darwin":
  VERSION = """
    #version 330 core
  """


VERTEX_SHADER = VERSION + """
in vec3 vertexPosition;
in vec2 vertexTexCoord;
in vec3 vertexNormal;
in vec4 vertexColor;
uniform mat4 mvp;
out vec2 fragTexCoord;
out vec4 fragColor;
void main() {
  fragTexCoord = vertexTexCoord;
  fragColor = vertexColor;
  gl_Position = mvp * vec4(vertexPosition, 1.0);
}
"""

if EGL_DMA_BUF_SUPPORTED:
  FRAME_FRAGMENT_SHADER = """
    #version 300 es
    #extension GL_OES_EGL_image_external_essl3 : enable
    precision mediump float;
    in vec2 fragTexCoord;
    uniform samplerExternalOES texture0;
    out vec4 fragColor;
    void main() {
      vec4 color = texture(texture0, fragTexCoord);
      fragColor = vec4(pow(color.rgb, vec3(1.0/1.28)), color.a);
    }
    """
else:
  FRAME_FRAGMENT_SHADER = VERSION + """
    in vec2 fragTexCoord;
    uniform sampler2D texture0;
    uniform sampler2D texture1;
    out vec4 fragColor;
    void main() {
      float y = texture(texture0, fragTexCoord).r;
      vec2 uv = texture(texture1, fragTexCoord).ra - 0.5;
      fragColor = vec4(y + 1.402*uv.y, y - 0.344*uv.x - 0.714*uv.y, y + 1.772*uv.x, 1.0);
    }
    """


class CameraView(Widget):
  _fragment_shader = FRAME_FRAGMENT_SHADER
  guard_streams = False
  _submitting = False
  _down = None
  _wanted = None
  _seen = 0.0
  _probe: VisionIpcClient | None = None
  _probe_stream = None
  _probe_since = _probe_last = _probe_tried = -1e9
  _waits: dict | None = None
  _returned: frozenset = frozenset()
  _shown_before = None
  _shown_mark = None

  def __init__(self, name: str, stream_type: VisionStreamType):
    super().__init__()
    self._name = name
    self._soft = getattr(rl, "Backend", None) is not None and getattr(rl.Backend, "app", None) is not None
    self.client = VisionIpcClient(name, stream_type, conflate=True)
    self._stream_type = stream_type
    self.available_streams: list[VisionStreamType] = []

    self._target_client: VisionIpcClient | None = None
    self._target_stream_type: VisionStreamType | None = None
    self._switching: bool = False

    self._texture_needs_update = True
    self.last_connection_attempt: float = 0.0
    self.shader = None
    if not self._soft:
      self._initialize_shader(stream_type)

    self.frame: VisionBuf | None = None
    self.texture_y: rl.Texture | None = None
    self.texture_uv: rl.Texture | None = None

    self.egl_images: dict[int, EGLImage] = {}
    self.egl_texture: rl.Texture | None = None
    self._external_texture_id = 0

    self._placeholder_color: rl.Color | None = None

    self._egl = egl_dma_buf_usable() and not self._soft
    if self._egl:
      if not init_egl():
        raise RuntimeError("Failed to initialize EGL")

    ui_state.add_offroad_transition_callback(self._offroad_transition)

  def _initialize_shader(self, stream_type: VisionStreamType) -> None:
    self.shader = rl.load_shader_from_memory(VERTEX_SHADER, self._fragment_shader)
    self._texture1_loc: int = rl.get_shader_location(self.shader, "texture1") if not egl_dma_buf_usable() else -1

  def _update_texture_color_filtering(self) -> None:
    pass

  @staticmethod
  def _quiesce_camera() -> None:
    app = getattr(getattr(rl, "Backend", None), "app", None)
    cam = getattr(app, "camera", None)
    if cam is not None and hasattr(cam, "quiesce"):
      cam.quiesce()

  def _offroad_transition(self):
    self._waits, self._returned = None, frozenset()
    if self.frame is not None or self._switching or (self.client and self.client.num_buffers):
      self._clear_textures()
      self.frame = None
      self.available_streams.clear()
      self._target_client = None
      self._target_stream_type = None
      self._switching = False
      self._reset_guard()
      if self.client:
        self._quiesce_camera()
        del self.client
      self.client = VisionIpcClient(self._name, self._stream_type, conflate=True)

  def _set_placeholder_color(self, color: rl.Color):
    self._placeholder_color = color

  @staticmethod
  def _other_stream(stream_type: VisionStreamType) -> VisionStreamType:
    road, wide = ROAD_STREAMS
    return road if stream_type == wide else wide

  def _guarded_stream(self, stream_type: VisionStreamType) -> VisionStreamType:
    if not self.guard_streams:
      self._down = None
      return stream_type
    self._wanted = stream_type
    if self._down != stream_type:
      return stream_type
    other = self._other_stream(stream_type)
    return other if other == ROAD_STREAMS[0] or other in self.available_streams else stream_type

  def switch_stream(self, stream_type: VisionStreamType) -> None:
    stream_type = self._guarded_stream(stream_type)
    if self._stream_type == stream_type:
      self._target_client = None
      self._target_stream_type = None
      self._switching = False
      return

    if self._switching and self._target_stream_type == stream_type:
      return

    cloudlog.debug(f'Preparing switch from {self._stream_type} to {stream_type}')

    if self._target_client:
      del self._target_client

    self._target_stream_type = stream_type
    self._target_client = VisionIpcClient(self._name, stream_type, conflate=True)
    self._switching = True

  @property
  def stream_type(self) -> VisionStreamType:
    return self._stream_type

  @property
  def geometry_stream(self) -> VisionStreamType:
    if self._shown_before is None or self._submitting:
      return self._stream_type
    camera = getattr(getattr(getattr(rl, "Backend", None), "app", None), "camera", None)
    if camera is None or camera.latest() is not self._shown_mark:
      self._shown_before = self._shown_mark = None
      return self._stream_type
    return self._shown_before

  def _drop_probe(self) -> None:
    self._probe = None
    self._probe_stream = None
    self._probe_since = self._probe_last = self._probe_tried = -1e9

  def _reset_guard(self) -> None:
    self._drop_probe()
    self._down = self._wanted = None
    self._waits, self._returned = None, frozenset()
    self._shown_before = self._shown_mark = None

  def _probe_frame(self, stream_type: VisionStreamType, now: float, steady: float):
    if self._probe is not None and self._probe_stream != stream_type:
      self._drop_probe()
    if self._probe is None:
      self._probe = VisionIpcClient(self._name, stream_type, conflate=True)
      self._probe_stream = stream_type
    if not self._probe.is_connected():
      if now - self._probe_tried < CONNECTION_RETRY_INTERVAL:
        return None
      self._probe_tried = now
      if not self._probe.connect(False) or not self._probe.num_buffers:
        return None
    frame = self._probe.recv(timeout_ms=0)
    if not frame:
      return None
    if now - self._probe_last > STREAM_GAP_S:
      self._probe_since = now
    self._probe_last = now
    return frame if now - self._probe_since >= steady else None

  def _watch_streams(self) -> None:
    if not self.guard_streams or self._switching or self._stream_type not in ROAD_STREAMS:
      self._drop_probe()
      return
    now = rl.get_time()
    other = self._other_stream(self._stream_type)
    stalled = now - self._seen > STREAM_STALL_S
    back = self._down is not None and self._down == self._wanted and self._down == other and not stalled
    if not (stalled or back) or (other != ROAD_STREAMS[0] and other not in self.available_streams):
      self._drop_probe()
      return
    waits = self._waits or {}
    frame = self._probe_frame(other, now, STREAM_RESUME_S if stalled else waits.get(other, STREAM_RETURN_S))
    if frame is None:
      return
    left = self._stream_type
    if not stalled:
      self._returned |= {other}
    elif left in self._returned:
      self._waits = {**waits, left: min(waits.get(left, STREAM_RETURN_S) * 2, STREAM_RETURN_MAX_S)}
      self._returned -= {left}
    self._down = left if stalled else None
    self._target_client = self._probe
    self._target_stream_type = other
    self._drop_probe()
    self.frame = frame
    self._complete_switch()

  def close(self) -> None:
    ui_state.remove_offroad_transition_callback(self._offroad_transition)
    self._clear_textures()

    if self.shader and self.shader.id:
      rl.unload_shader(self.shader)
      self.shader.id = 0

    if self._soft and (self.client is not None or self._target_client is not None):
      self._quiesce_camera()
    self.frame = None
    self.available_streams.clear()
    self.client = None
    self._target_client = None
    self._target_stream_type = None
    self._switching = False
    self._reset_guard()

  def __del__(self):
    self.close()

  def _calc_frame_matrix(self, rect: rl.Rectangle) -> np.ndarray:
    if not self.frame:
      return np.eye(3)

    widget_aspect_ratio = rect.width / rect.height
    frame_aspect_ratio = self.frame.width / self.frame.height

    zx = min(frame_aspect_ratio / widget_aspect_ratio, 1.0)
    zy = min(widget_aspect_ratio / frame_aspect_ratio, 1.0)

    return np.array([
      [zx, 0.0, 0.0],
      [0.0, zy, 0.0],
      [0.0, 0.0, 1.0]
    ])

  def _render(self, rect: rl.Rectangle):
    if self._switching:
      self._handle_switch()

    if not self._ensure_connection():
      self._draw_placeholder(rect)
      return

    buffer = self.client.recv(timeout_ms=0)
    if buffer:
      self._texture_needs_update = True
      self.frame = buffer
      self._seen = rl.get_time()
    elif not self.client.is_connected():
      self.frame = None
      self._down = None

    self._watch_streams()

    if not self.frame:
      self._draw_placeholder(rect)
      return

    self._submitting = True
    transform = self._calc_frame_matrix(rect)
    self._submitting = False
    src_rect = rl.Rectangle(0, 0, float(self.frame.width), float(self.frame.height))
    if self._stream_type == VisionStreamType.VISION_STREAM_DRIVER:
      src_rect.width = -src_rect.width

    scale_x = rect.width * transform[0, 0]
    scale_y = rect.height * transform[1, 1]

    x_offset = rect.x + (rect.width - scale_x) / 2
    y_offset = rect.y + (rect.height - scale_y) / 2

    x_offset += transform[0, 2] * rect.width / 2
    y_offset += transform[1, 2] * rect.height / 2

    dst_rect = rl.Rectangle(x_offset, y_offset, scale_x, scale_y)

    if self._soft:
      self._render_plane(dst_rect)
    elif self._egl:
      self._render_egl(src_rect, dst_rect)
    else:
      self._render_textures(src_rect, dst_rect)

    if self.geometry_stream != self._stream_type:
      self._calc_frame_matrix(rect)

  def _render_plane(self, dst_rect: rl.Rectangle) -> None:
    app = rl.Backend.app
    app.camera_marked_frame = rl.Backend._frames
    if self._texture_needs_update or app.camera is None or app.camera.latest() is None:
      app.show_camera(self.frame, (dst_rect.x, dst_rect.y, dst_rect.width, dst_rect.height))
      self._texture_needs_update = False
    if app.camera is not None and app.camera.latest() is not None:
      hole = app.camera_hole
      if hole is not None:
        rl.clear_camera_hole(hole[0], hole[1], hole[0] + hole[2], hole[1] + hole[3])
      else:
        rl.Backend.canvas.clear_rect(dst_rect.x, dst_rect.y, dst_rect.width, dst_rect.height)

  def _draw_placeholder(self, rect: rl.Rectangle):
    if self._placeholder_color:
      rl.draw_rectangle_rec(rect, self._placeholder_color)

  def _render_egl(self, src_rect: rl.Rectangle, dst_rect: rl.Rectangle) -> None:
    if self.frame is None or self.egl_texture is None:
      return

    idx = self.frame.idx
    egl_image = self.egl_images.get(idx)

    if egl_image is None:
      egl_image = create_egl_image(self.frame.width, self.frame.height, self.frame.stride, self.frame.fd, self.frame.uv_offset)
      if egl_image:
        self.egl_images[idx] = egl_image
      else:
        return

    self.egl_texture.width = self.frame.width
    self.egl_texture.height = self.frame.height

    bind_egl_image_to_texture(self._external_texture_id, egl_image)

    rl.begin_shader_mode(self.shader)
    self._update_texture_color_filtering()
    rl.draw_texture_pro(self.egl_texture, src_rect, dst_rect, rl.Vector2(0, 0), 0.0, rl.WHITE)
    rl.end_shader_mode()

  def _render_textures(self, src_rect: rl.Rectangle, dst_rect: rl.Rectangle) -> None:
    if not self.texture_y or not self.texture_uv or self.frame is None:
      return

    if self._texture_needs_update:
      y_data = self.frame.data[: self.frame.uv_offset]
      uv_data = self.frame.data[self.frame.uv_offset:]

      rl.update_texture(self.texture_y, y_data)
      rl.update_texture(self.texture_uv, uv_data)
      self._texture_needs_update = False

    rl.begin_shader_mode(self.shader)
    self._update_texture_color_filtering()
    rl.set_shader_value_texture(self.shader, self._texture1_loc, self.texture_uv)
    rl.draw_texture_pro(self.texture_y, src_rect, dst_rect, rl.Vector2(0, 0), 0.0, rl.WHITE)
    rl.end_shader_mode()

  def _ensure_connection(self) -> bool:
    if not self.client.is_connected():
      self.frame = None
      self.available_streams.clear()

      current_time = rl.get_time()
      if current_time - self.last_connection_attempt < CONNECTION_RETRY_INTERVAL:
        return False
      self.last_connection_attempt = current_time

      if not self.client.connect(False) or not self.client.num_buffers:
        return False

      cloudlog.debug(f"Connected to {self._name} stream: {self._stream_type}, buffers: {self.client.num_buffers}")
      self._initialize_textures()
      self.available_streams = self.client.available_streams(self._name, block=False)
      self._seen = rl.get_time()

    return True

  def _handle_switch(self) -> None:
    if not self._target_client or not self._switching:
      return

    if not self._target_client.is_connected():
      if not self._target_client.connect(False) or not self._target_client.num_buffers:
        return

      cloudlog.debug(f"Target stream connected: {self._target_stream_type}")

    target_frame = self._target_client.recv(timeout_ms=0)
    if target_frame:
      self.frame = target_frame
      self._complete_switch()

  def _complete_switch(self) -> None:
    cloudlog.debug(f"Switching to {self._target_stream_type}")
    if self.client:
      self._quiesce_camera()
      del self.client
    if self.guard_streams and self._soft:
      camera = getattr(rl.Backend.app, "camera", None)
      mark = camera.latest() if camera is not None else None
      if mark is not None:
        if self._shown_before is None or mark is not self._shown_mark:
          self._shown_before = self._stream_type
        self._shown_mark = mark
    self._seen = rl.get_time()

    self.client = self._target_client
    self._stream_type = self._target_stream_type
    self._texture_needs_update = True

    self._target_client = None
    self._target_stream_type = None
    self._switching = False

    self._initialize_textures()

  def _initialize_textures(self):
    self._clear_textures()
    if self._soft:
      return
    if self._egl:
      image = rl.gen_image_color(1, 1, rl.BLACK)
      try:
        self.egl_texture = rl.load_texture_from_image(image)
      finally:
        rl.unload_image(image)
      self._external_texture_id = create_external_texture()
    else:
      self.texture_y = rl.load_texture_from_image(rl.Image(None, int(self.client.stride),
        int(self.client.height), 1, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_GRAYSCALE))
      self.texture_uv = rl.load_texture_from_image(rl.Image(None, int(self.client.stride // 2),
        int(self.client.height // 2), 1, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_GRAY_ALPHA))

  def _clear_textures(self):
    if self.texture_y and self.texture_y.id:
      rl.unload_texture(self.texture_y)
      self.texture_y = None

    if self.texture_uv and self.texture_uv.id:
      rl.unload_texture(self.texture_uv)
      self.texture_uv = None

    if self._egl:
      for data in self.egl_images.values():
        destroy_egl_image(data)
      self.egl_images = {}
      if self._external_texture_id:
        destroy_external_texture(self._external_texture_id)
        self._external_texture_id = 0
      if self.egl_texture:
        rl.unload_texture(self.egl_texture)
        self.egl_texture = None


if __name__ == "__main__":
  gui_app.init_window("camera view")
  road = CameraView("camerad", VisionStreamType.VISION_STREAM_ROAD)
  for _ in gui_app.render():
    road.render(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
