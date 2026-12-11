"""
True iOS 26 Liquid Glass Dynamic Island Widget (PyQt6 + OpenGL GLSL Optical Refraction Shader).
- Real-time GPU fisheye rim refraction + RGB chromatic dispersion + Fresnel specular highlight
- Top-bezel liquid surface-tension attachment (smooth-min meniscus SDF)
- Damped spring physics for silky 60fps morphing across 4 states:
  1) Idle (compact top-attached transparent glass pill with minimalist clock)
  2) Playing Collapsed (album art + single-line synced scrolling lyrics + equalizer)
  3) Expanded on Hover (large glass card with cover, title/artist, scrubbable progress, controls)
  4) Volume Pill (smooth volume bar triggered by volume keys or mouse wheel)
"""
import ctypes
import ctypes.wintypes
import math
import time
from datetime import datetime
from typing import Optional

import numpy as np
from OpenGL.GL import (
    GL_ARRAY_BUFFER,
    GL_BGRA,
    GL_BLEND,
    GL_CLAMP_TO_EDGE,
    GL_COLOR_BUFFER_BIT,
    GL_COMPILE_STATUS,
    GL_FALSE,
    GL_FLOAT,
    GL_FRAGMENT_SHADER,
    GL_LINEAR,
    GL_LINK_STATUS,
    GL_ONE_MINUS_SRC_ALPHA,
    GL_RGBA8,
    GL_SRC_ALPHA,
    GL_STATIC_DRAW,
    GL_TEXTURE0,
    GL_TEXTURE_2D,
    GL_TEXTURE_MAG_FILTER,
    GL_TEXTURE_MIN_FILTER,
    GL_TEXTURE_WRAP_S,
    GL_TEXTURE_WRAP_T,
    GL_TRIANGLE_STRIP,
    GL_UNSIGNED_BYTE,
    GL_VERTEX_SHADER,
    glActiveTexture,
    glAttachShader,
    glBindBuffer,
    glBindTexture,
    glBlendFunc,
    glBufferData,
    glClear,
    glClearColor,
    glCompileShader,
    glCreateProgram,
    glCreateShader,
    glDeleteShader,
    glDisable,
    glDrawArrays,
    glEnable,
    glEnableVertexAttribArray,
    glGenBuffers,
    glGenTextures,
    glGetAttribLocation,
    glGetProgramInfoLog,
    glGetProgramiv,
    glGetShaderInfoLog,
    glGetShaderiv,
    glGetUniformLocation,
    glLinkProgram,
    glShaderSource,
    glTexImage2D,
    glTexParameteri,
    glTexSubImage2D,
    glUniform1f,
    glUniform1i,
    glUniform2f,
    glUniform3f,
    glUseProgram,
    glVertexAttribPointer,
    glViewport,
)
from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRegion,
)
from PyQt6.QtOpenGLWidgets import QOpenGLWidget

from backdrop import BackdropCapturer, exclude_window_from_capture, is_fullscreen_app_active
from media_service import MediaState, SMTCWorker, VolumeController


VERTEX_SHADER_SRC = """
#version 120
attribute vec2 aPos;
varying vec2 vUv;
void main() {
    vUv = aPos * 0.5 + 0.5;
    gl_Position = vec4(aPos, 0.0, 1.0);
}
"""

FRAGMENT_SHADER_SRC = """
#version 120
varying vec2 vUv;

uniform sampler2D uBackdrop;
uniform vec2 uRes;        // canvas logical size (px)
uniform vec2 uPillSize;   // (width, height) in px
uniform float uPillTop;   // top y offset from screen top (px)
uniform float uRadius;    // corner radius (px)
uniform float uTension;   // liquid surface tension fillet radius at top edge (px)
uniform float uLum;       // backdrop average luminance [0..1]
uniform vec3 uAccent;     // subtle album art tint
uniform float uAccentAmt; // 0 in idle, ~0.18 when playing

// Polynomial smooth minimum for organic liquid surface-tension attachment
float smin(float a, float b, float k) {
    if (k <= 0.001) return min(a, b);
    float h = clamp(0.5 + 0.5 * (b - a) / k, 0.0, 1.0);
    return mix(b, a, h) - k * h * (1.0 - h);
}

float sdRoundBox(vec2 p, vec2 b, float r) {
    vec2 q = abs(p) - b + vec2(r);
    return min(max(q.x, q.y), 0.0) + length(max(q, 0.0)) - r;
}

// Horizontal segment at y = 0 for top-bezel liquid meniscus
float sdTopBezel(vec2 p, float cx, float halfSpan) {
    float dx = max(abs(p.x - cx) - halfSpan, 0.0);
    float dy = max(p.y, 0.0);
    return length(vec2(dx, dy)) - 0.6;
}

float mapSDF(vec2 p) {
    float cx = uRes.x * 0.5;
    vec2 center = vec2(cx, uPillTop + uPillSize.y * 0.5);
    float dPill = sdRoundBox(p - center, uPillSize * 0.5, uRadius);
    if (uTension > 0.2) {
        float dTop = sdTopBezel(p, cx, uPillSize.x * 0.5 + uTension * 0.75);
        return smin(dPill, dTop, uTension);
    }
    return dPill;
}

vec2 calcGrad(vec2 p) {
    float e = 1.25;
    float gx = mapSDF(p + vec2(e, 0.0)) - mapSDF(p - vec2(e, 0.0));
    float gy = mapSDF(p + vec2(0.0, e)) - mapSDF(p - vec2(0.0, e));
    vec2 g = vec2(gx, gy);
    float len = length(g);
    return len > 0.0001 ? (g / len) : vec2(0.0, 1.0);
}

vec3 sampleBackdrop(vec2 pxPos) {
    vec2 uv = clamp(pxPos / uRes, vec2(0.002), vec2(0.998));
    // OpenGL texture v=0 is bottom, our DIB is top-down so flip y in UV
    return texture2D(uBackdrop, vec2(uv.x, 1.0 - uv.y)).rgb;
}

void main() {
    // Convert vUv (y=0 bottom) to pixel coords (y=0 top)
    vec2 p = vec2(vUv.x * uRes.x, (1.0 - vUv.y) * uRes.y);
    float d = mapSDF(p);

    // Soft outer contact shadow for clear separation over bright webpages
    if (d > 0.9) {
        float sh = exp(-d * 0.24) * mix(0.28, 0.16, uLum);
        // Keep shadow clean away from very top bezel
        sh *= smoothstep(0.0, 5.0, p.y);
        if (sh < 0.004) discard;
        gl_FragColor = vec4(0.0, 0.0, 0.02, sh);
        return;
    }

    float insideAlpha = smoothstep(0.9, -0.85, d);
    float distIn = max(-d, 0.0);

    // Optical glass-ball rim zone
    float rimW = min(uPillSize.y * 0.46, 28.0);
    float edge = clamp(1.0 - distIn / rimW, 0.0, 1.0);
    vec2 grad = calcGrad(p);

    // Spherical/fisheye lens curvature near the glass boundary, crystal clear in center
    float lensCurve = pow(edge, 2.15);
    vec2 refractShift = grad * lensCurve * 16.5;

    // Subtle RGB chromatic dispersion (iOS 26 Liquid Glass prism shimmer)
    vec2 pR = p - refractShift * 1.13;
    vec2 pG = p - refractShift * 1.00;
    vec2 pB = p - refractShift * 0.87;

    // Tiny micro-softening only along the bent rim (keeps center pure transparent!)
    float blurPx = 0.45 + lensCurve * 1.35;
    vec3 colCenter = vec3(
        sampleBackdrop(pR).r,
        sampleBackdrop(pG).g,
        sampleBackdrop(pB).b
    );
    vec3 colBlur = (
        sampleBackdrop(pG + vec2(blurPx, 0.0)) +
        sampleBackdrop(pG - vec2(blurPx, 0.0)) +
        sampleBackdrop(pG + vec2(0.0, blurPx)) +
        sampleBackdrop(pG - vec2(0.0, blurPx))
    ) * 0.25;
    vec3 glass = mix(colCenter, colBlur, 0.22 + lensCurve * 0.28);

    // Subtle internal optical luminance boost (pure liquid crystal, NOT milky gray)
    float fresnel = pow(edge, 3.6);
    vec2 lightDir = normalize(vec2(-0.55, -0.83));
    float specTop = pow(max(dot(-grad, lightDir), 0.0), 2.5) * fresnel;
    float specBot = pow(max(dot(grad, lightDir), 0.0), 3.0) * fresnel * 0.55;

    // Hairline glass edge highlight (like real blown glass / Apple Liquid Glass)
    float hairline = smoothstep(1.85, 0.0, distIn);

    // Adaptive contrast veil (very subtle so it stays transparent, just enough for legibility)
    vec3 veilCol = mix(vec3(0.06, 0.08, 0.14), vec3(0.95, 0.97, 1.0), 0.35);
    glass = mix(glass, veilCol, mix(0.10, 0.06, uLum));

    // Faint album accent glow near rim when playing music
    glass += uAccent * (fresnel * 0.22 + 0.03) * uAccentAmt;

    // Add specular glints & crisp glass rim
    float rimStrength = mix(0.62, 0.48, uLum);
    glass += vec3(1.0) * (specTop * 0.65 + specBot * 0.38 + hairline * rimStrength * 0.55);

    // Subtle dark outer micro-outline on bright white backgrounds for razor-sharp edge
    float darkEdge = smoothstep(1.4, 0.0, distIn) * smoothstep(0.55, 0.92, uLum) * 0.16;
    glass = mix(glass, vec3(0.05, 0.07, 0.12), darkEdge);

    gl_FragColor = vec4(clamp(glass, 0.0, 1.0), insideAlpha);
}
"""


class Spring:
    """Critically/slightly-underdamped spring for Apple-like fluid motion."""

    def __init__(self, value: float, stiffness: float = 240.0, damping: float = 24.0):
        self.value = value
        self.target = value
        self.vel = 0.0
        self.stiffness = stiffness
        self.damping = damping

    def step(self, dt: float) -> float:
        dt = min(dt, 0.033)
        acc = -self.stiffness * (self.value - self.target) - self.damping * self.vel
        self.vel += acc * dt
        self.value += self.vel * dt
        if abs(self.value - self.target) < 0.05 and abs(self.vel) < 0.05:
            self.value = self.target
            self.vel = 0.0
        return self.value


class LiquidIslandWidget(QOpenGLWidget):
    CANVAS_W = 520
    CANVAS_H = 196

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setMouseTracking(True)
        self.setFixedSize(self.CANVAS_W, self.CANVAS_H)

        # OpenGL handles
        self._program = 0
        self._vbo = 0
        self._tex = 0
        self._tex_w = 0
        self._tex_h = 0
        self._uniforms = {}

        # Services
        self._capturer = BackdropCapturer()
        self._smtc = SMTCWorker()
        self._vol_ctrl = VolumeController()

        # State & Springs
        self._w_spring = Spring(104.0, stiffness=260.0, damping=25.0)
        self._h_spring = Spring(32.0, stiffness=260.0, damping=25.0)
        self._top_spring = Spring(0.0, stiffness=240.0, damping=24.0)
        self._r_spring = Spring(16.0, stiffness=260.0, damping=25.0)
        self._tension_spring = Spring(11.0, stiffness=220.0, damping=23.0)
        self._expand_spring = Spring(0.0, stiffness=230.0, damping=24.0)
        self._vol_spring = Spring(0.0, stiffness=280.0, damping=26.0)
        self._lum_smooth = 0.25

        # Media & Cover Cache
        self._media = MediaState()
        self._cover_key = ""
        self._cover_pixmap: Optional[QPixmap] = None
        self._accent_rgb = (0.35, 0.72, 1.0)

        # Volume state
        self._vol_level, self._vol_muted = self._vol_ctrl.get_volume()
        self._vol_show_until = 0.0
        self._vol_poll_counter = 0

        # Interaction state
        self._hovered = False
        self._hover_leave_ts = 0.0
        self._fullscreen_hidden = False
        self._last_frame_ts = time.monotonic()
        self._scroll_offset = 0.0
        self._last_lyric_text = ""
        self._last_mask_rect = (0, 0, 0, 0)

        # Interactive hitboxes (updated each paint)
        self._btn_prev = QRectF()
        self._btn_play = QRectF()
        self._btn_next = QRectF()
        self._prog_rect = QRectF()
        self._hover_btn = ""

        # Position centered at top of primary screen
        self._position_top_center()

        # 60 FPS animation loop
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start(16)

        # Check fullscreen & volume changes periodically
        self._fs_timer = QTimer(self)
        self._fs_timer.timeout.connect(self._check_system_state)
        self._fs_timer.start(180)

    def _position_top_center(self):
        screen = self.screen()
        if screen:
            geo = screen.geometry()
            x = geo.x() + (geo.width() - self.CANVAS_W) // 2
            y = geo.y()
            self.move(x, y)

    def showEvent(self, event):
        super().showEvent(event)
        self._position_top_center()
        # Exclude our window from BitBlt desktop capture so refraction is 100% live & loop-free!
        exclude_window_from_capture(int(self.winId()))

    def closeEvent(self, event):
        self._timer.stop()
        self._fs_timer.stop()
        self._smtc.stop()
        self._capturer.release()
        super().closeEvent(event)

    # ================= OPENGL LIFECYCLE =================
    def initializeGL(self):
        glClearColor(0.0, 0.0, 0.0, 0.0)
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)

        vs = self._compile_shader(VERTEX_SHADER_SRC, GL_VERTEX_SHADER)
        fs = self._compile_shader(FRAGMENT_SHADER_SRC, GL_FRAGMENT_SHADER)
        self._program = glCreateProgram()
        glAttachShader(self._program, vs)
        glAttachShader(self._program, fs)
        glLinkProgram(self._program)
        if not glGetProgramiv(self._program, GL_LINK_STATUS):
            raise RuntimeError(glGetProgramInfoLog(self._program).decode())
        glDeleteShader(vs)
        glDeleteShader(fs)

        for name in ("uBackdrop", "uRes", "uPillSize", "uPillTop", "uRadius", "uTension", "uLum", "uAccent", "uAccentAmt"):
            self._uniforms[name] = glGetUniformLocation(self._program, name)

        quad = np.array([-1.0, -1.0, 1.0, -1.0, -1.0, 1.0, 1.0, 1.0], dtype=np.float32)
        self._vbo = glGenBuffers(1)
        glBindBuffer(GL_ARRAY_BUFFER, self._vbo)
        glBufferData(GL_ARRAY_BUFFER, quad.nbytes, quad, GL_STATIC_DRAW)

        self._tex = glGenTextures(1)
        glBindTexture(GL_TEXTURE_2D, self._tex)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)

    def _compile_shader(self, src: str, stype: int) -> int:
        s = glCreateShader(stype)
        glShaderSource(s, src)
        glCompileShader(s)
        if not glGetShaderiv(s, GL_COMPILE_STATUS):
            raise RuntimeError(glGetShaderInfoLog(s).decode())
        return s

    # ================= STATE & TICK =================
    def _check_system_state(self):
        # 1. Fullscreen auto-hide
        screen = self.screen()
        if screen:
            dpr = screen.devicePixelRatio()
            sw = int(screen.geometry().width() * dpr)
            sh = int(screen.geometry().height() * dpr)
            is_fs = is_fullscreen_app_active(int(self.winId()), sw, sh)
            if is_fs != self._fullscreen_hidden:
                self._fullscreen_hidden = is_fs
                if is_fs:
                    self.hide()
                else:
                    self.show()
                    exclude_window_from_capture(int(self.winId()))

        # 2. Detect external volume key changes
        vol, muted = self._vol_ctrl.get_volume()
        if abs(vol - self._vol_level) > 0.008 or muted != self._vol_muted:
            self._vol_level = vol
            self._vol_muted = muted
            self._vol_show_until = time.monotonic() + 2.2

    def _update_cover_cache(self, media: MediaState):
        if media.track_key == self._cover_key:
            return
        self._cover_key = media.track_key
        self._cover_pixmap = None
        self._accent_rgb = (0.35, 0.72, 1.0)
        if media.thumbnail_bytes:
            img = QImage.fromData(media.thumbnail_bytes)
            if not img.isNull():
                self._cover_pixmap = QPixmap.fromImage(img)
                # Extract vibrant average accent color from 16x16 downscale
                small = img.scaled(16, 16).convertToFormat(QImage.Format.Format_RGBA8888)
                ptr = small.bits()
                ptr.setsize(16 * 16 * 4)
                arr = np.frombuffer(ptr, dtype=np.uint8).reshape((16, 16, 4))
                rgb = arr[:, :, :3].mean(axis=(0, 1)) / 255.0
                self._accent_rgb = (float(rgb[0]), float(rgb[1]), float(rgb[2]))

    def _on_tick(self):
        if self._fullscreen_hidden:
            return
        now = time.monotonic()
        dt = now - self._last_frame_ts
        self._last_frame_ts = now

        self._media = self._smtc.get_state()
        self._update_cover_cache(self._media)

        # Determine active target mode
        vol_active = now < self._vol_show_until
        has_media = self._media.active and self._media.is_playing
        want_expand = self._hovered and (self._media.active or self._hovered)

        # Grace delay when mouse leaves before collapsing
        if not self._hovered and self._hover_leave_ts > 0 and (now - self._hover_leave_ts) < 0.22:
            want_expand = True

        if vol_active and not (self._hovered and self._media.active):
            # Mode 4: Volume Liquid Pill
            self._w_spring.target = 236.0
            self._h_spring.target = 36.0
            self._top_spring.target = 0.0
            self._r_spring.target = 18.0
            self._tension_spring.target = 11.0
            self._expand_spring.target = 0.0
            self._vol_spring.target = 1.0
        elif want_expand and self._media.active:
            # Mode 3: Expanded Media Glass Card
            self._w_spring.target = 410.0
            self._h_spring.target = 148.0
            self._top_spring.target = 6.0
            self._r_spring.target = 30.0
            self._tension_spring.target = 4.0
            self._expand_spring.target = 1.0
            self._vol_spring.target = 0.0
        elif has_media:
            # Mode 2: Playing Collapsed (Cover + Synced Scrolling Lyrics + Equalizer)
            self._w_spring.target = 336.0
            self._h_spring.target = 38.0
            self._top_spring.target = 0.0
            self._r_spring.target = 19.0
            self._tension_spring.target = 12.0
            self._expand_spring.target = 0.0
            self._vol_spring.target = 0.0
        else:
            # Mode 1: Idle Top-Attached Liquid Glass Clock Pill
            self._w_spring.target = 110.0 if not self._hovered else 142.0
            self._h_spring.target = 31.0 if not self._hovered else 36.0
            self._top_spring.target = 0.0
            self._r_spring.target = 15.5 if not self._hovered else 18.0
            self._tension_spring.target = 11.5
            self._expand_spring.target = 0.0
            self._vol_spring.target = 0.0

        self._w_spring.step(dt)
        self._h_spring.step(dt)
        self._top_spring.step(dt)
        self._r_spring.step(dt)
        self._tension_spring.step(dt)
        self._expand_spring.step(dt)
        self._vol_spring.step(dt)

        # Reset horizontal marquee scroll when lyric line changes
        cur_text = self._media.lyric_line if self._media.has_lyrics else self._media.title
        if cur_text != self._last_lyric_text:
            self._last_lyric_text = cur_text
            self._scroll_offset = 0.0
        else:
            self._scroll_offset += dt * 36.0

        # Update click-through window mask so clicks outside the glass pill pass straight through
        pill = self._pill_rect()
        pad_x = 18
        mx = max(0, int(pill.left() - pad_x))
        my = 0
        mw = min(self.CANVAS_W - mx, int(pill.width() + pad_x * 2))
        mh = min(self.CANVAS_H, int(pill.bottom() + 14))
        m_tuple = (mx, my, mw, mh)
        if abs(m_tuple[0] - self._last_mask_rect[0]) > 2 or abs(m_tuple[2] - self._last_mask_rect[2]) > 2 or abs(m_tuple[3] - self._last_mask_rect[3]) > 2:
            self._last_mask_rect = m_tuple
            self.setMask(QRegion(mx, my, mw, mh))

        self.update()

    def _pill_rect(self) -> QRectF:
        w = self._w_spring.value
        h = self._h_spring.value
        x = (self.CANVAS_W - w) * 0.5
        y = self._top_spring.value
        return QRectF(x, y, w, h)

    # ================= PAINT GL + CRISP QT OVERLAY =================
    def paintGL(self):
        dpr = self.devicePixelRatioF()
        phys_x = int(round(self.x() * dpr))
        phys_y = int(round(self.y() * dpr))
        phys_w = int(round(self.CANVAS_W * dpr))
        phys_h = int(round(self.CANVAS_H * dpr))

        # 1. Capture live desktop behind the island (<0.4ms, excluded from capture!)
        bgra, lum = self._capturer.capture(phys_x, phys_y, phys_w, phys_h)
        self._lum_smooth += (lum - self._lum_smooth) * 0.14

        # 2. Upload backdrop texture to GPU
        glViewport(0, 0, phys_w, phys_h)
        glClearColor(0.0, 0.0, 0.0, 0.0)
        glClear(GL_COLOR_BUFFER_BIT)

        glActiveTexture(GL_TEXTURE0)
        glBindTexture(GL_TEXTURE_2D, self._tex)
        if phys_w != self._tex_w or phys_h != self._tex_h:
            self._tex_w, self._tex_h = phys_w, phys_h
            glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, phys_w, phys_h, 0, GL_BGRA, GL_UNSIGNED_BYTE, bgra)
        else:
            glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, phys_w, phys_h, GL_BGRA, GL_UNSIGNED_BYTE, bgra)

        # 3. Render True Optical Liquid Glass Shader
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        glUseProgram(self._program)

        glUniform1i(self._uniforms["uBackdrop"], 0)
        glUniform2f(self._uniforms["uRes"], float(self.CANVAS_W), float(self.CANVAS_H))
        glUniform2f(self._uniforms["uPillSize"], float(self._w_spring.value), float(self._h_spring.value))
        glUniform1f(self._uniforms["uPillTop"], float(self._top_spring.value))
        glUniform1f(self._uniforms["uRadius"], float(self._r_spring.value))
        glUniform1f(self._uniforms["uTension"], float(self._tension_spring.value))
        glUniform1f(self._uniforms["uLum"], float(self._lum_smooth))
        glUniform3f(self._uniforms["uAccent"], *self._accent_rgb)
        accent_amt = 0.20 if self._media.active and self._media.is_playing else 0.0
        glUniform1f(self._uniforms["uAccentAmt"], float(accent_amt))

        glBindBuffer(GL_ARRAY_BUFFER, self._vbo)
        loc = glGetAttribLocation(self._program, "aPos")
        glEnableVertexAttribArray(loc)
        glVertexAttribPointer(loc, 2, GL_FLOAT, GL_FALSE, 0, ctypes.c_void_p(0))
        glDrawArrays(GL_TRIANGLE_STRIP, 0, 4)

        glUseProgram(0)
        glBindBuffer(GL_ARRAY_BUFFER, 0)
        glBindTexture(GL_TEXTURE_2D, 0)

        # 4. Crisp HiDPI Foreground UI via QPainter directly over the refracted glass
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        self._paint_ui(painter)
        painter.end()

    def _fg_colors(self):
        # Adaptive crisp text + subtle opposite halo so text is ALWAYS legible on pure transparent glass
        if self._lum_smooth > 0.62:
            primary = QColor(18, 22, 32, 240)
            secondary = QColor(45, 52, 68, 195)
            halo = QColor(255, 255, 255, 130)
            track_bg = QColor(0, 0, 0, 42)
            track_fg = QColor(20, 24, 34, 225)
        else:
            primary = QColor(255, 255, 255, 245)
            secondary = QColor(225, 232, 245, 195)
            halo = QColor(0, 0, 0, 145)
            track_bg = QColor(255, 255, 255, 55)
            track_fg = QColor(255, 255, 255, 240)
        return primary, secondary, halo, track_bg, track_fg

    def _draw_crisp_text(self, painter: QPainter, rect: QRectF, flags: int, text: str, color: QColor, halo: QColor):
        # 1px soft halo guarantees readability over busy wallpapers
        painter.setPen(halo)
        painter.drawText(rect.translated(0, 1), flags, text)
        painter.setPen(color)
        painter.drawText(rect, flags, text)

    def _draw_rounded_cover(self, painter: QPainter, rect: QRectF, radius: float):
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        painter.save()
        painter.setClipPath(path)
        if self._cover_pixmap and not self._cover_pixmap.isNull():
            scaled = self._cover_pixmap.scaled(
                int(rect.width() * 2),
                int(rect.height() * 2),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            painter.drawPixmap(rect, scaled, QRectF(0, 0, scaled.width(), scaled.height()))
        else:
            grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
            grad.setColorAt(0.0, QColor(90, 155, 255, 210))
            grad.setColorAt(1.0, QColor(180, 95, 255, 210))
            painter.fillRect(rect, grad)
        painter.restore()
        painter.setPen(QPen(QColor(255, 255, 255, 95), 0.9))
        painter.drawRoundedRect(rect, radius, radius)

    def _paint_ui(self, painter: QPainter):
        pill = self._pill_rect()
        primary, secondary, halo, track_bg, track_fg = self._fg_colors()

        # Clip UI cleanly inside pill
        clip = QPainterPath()
        clip.addRoundedRect(pill.adjusted(2, 1, -2, -2), max(1.0, self._r_spring.value - 2), max(1.0, self._r_spring.value - 2))
        painter.save()
        painter.setClipPath(clip)

        vol_t = self._vol_spring.value
        exp_t = self._expand_spring.value

        if vol_t > 0.45:
            self._paint_volume_ui(painter, pill, primary, halo, track_bg, track_fg, vol_t)
        elif exp_t > 0.35 and self._media.active:
            self._paint_expanded_media(painter, pill, primary, secondary, halo, track_bg, track_fg, exp_t)
        elif self._media.active and self._media.is_playing and pill.width() > 190:
            self._paint_collapsed_media(painter, pill, primary, halo)
        else:
            self._paint_idle_clock(painter, pill, primary, halo)

        painter.restore()

    def _paint_idle_clock(self, painter: QPainter, pill: QRectF, primary: QColor, halo: QColor):
        now_str = datetime.now().strftime("%H:%M")
        font = QFont("Segoe UI Variable Display", 11, QFont.Weight.DemiBold)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.8)
        painter.setFont(font)
        self._draw_crisp_text(painter, pill.adjusted(0, 1, 0, 0), int(Qt.AlignmentFlag.AlignCenter), now_str, primary, halo)

    def _paint_collapsed_media(self, painter: QPainter, pill: QRectF, primary: QColor, halo: QColor):
        # Left: compact rounded album cover
        cov_size = 24.0
        cov_y = pill.center().y() - cov_size * 0.5
        cov_rect = QRectF(pill.left() + 11, cov_y, cov_size, cov_size)
        self._draw_rounded_cover(painter, cov_rect, 6.5)

        # Right: smooth animated equalizer bars
        eq_x = pill.right() - 34
        eq_cy = pill.center().y()
        t = time.monotonic() * 6.5
        r, g, b = self._accent_rgb
        eq_col = QColor(int(min(255, r * 255 + 65)), int(min(255, g * 255 + 65)), int(min(255, b * 255 + 65)), 235)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(eq_col)
        for i in range(4):
            bar_h = 4.0 + (math.sin(t + i * 1.35) * 0.5 + 0.5) * 11.0
            bx = eq_x + i * 5.2
            painter.drawRoundedRect(QRectF(bx, eq_cy - bar_h * 0.5, 2.8, bar_h), 1.4, 1.4)

        # Center: Single-line synced scrolling lyrics (or song title if no lyrics)
        text = self._media.lyric_line if (self._media.has_lyrics and self._media.lyric_line) else self._media.title
        text_rect = QRectF(cov_rect.right() + 10, pill.top() + 1, eq_x - cov_rect.right() - 18, pill.height() - 2)
        font = QFont("Microsoft YaHei UI", 10, QFont.Weight.DemiBold)
        painter.setFont(font)
        fm = QFontMetrics(font)
        tw = fm.horizontalAdvance(text)

        painter.save()
        painter.setClipRect(text_rect)
        if tw <= text_rect.width():
            self._draw_crisp_text(painter, text_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignCenter), text, primary, halo)
        else:
            # Smooth marquee scroll for long lyric lines
            gap = 42.0
            span = tw + gap
            offset = self._scroll_offset % span
            r1 = QRectF(text_rect.left() - offset, text_rect.top(), tw + 10, text_rect.height())
            r2 = QRectF(text_rect.left() - offset + span, text_rect.top(), tw + 10, text_rect.height())
            self._draw_crisp_text(painter, r1, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text, primary, halo)
            self._draw_crisp_text(painter, r2, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text, primary, halo)
        painter.restore()

    def _paint_expanded_media(
        self,
        painter: QPainter,
        pill: QRectF,
        primary: QColor,
        secondary: QColor,
        halo: QColor,
        track_bg: QColor,
        track_fg: QColor,
        opacity: float,
    ):
        painter.setOpacity(max(0.0, min(1.0, (opacity - 0.35) / 0.65)))

        # Album Art (left)
        cov_rect = QRectF(pill.left() + 18, pill.top() + 18, 66, 66)
        self._draw_rounded_cover(painter, cov_rect, 14.0)

        # Title + Artist + Current Lyric
        info_x = cov_rect.right() + 14
        info_w = pill.right() - info_x - 18

        title_font = QFont("Microsoft YaHei UI", 11, QFont.Weight.Bold)
        painter.setFont(title_font)
        title_elided = QFontMetrics(title_font).elidedText(self._media.title or "未在播放", Qt.TextElideMode.ElideRight, int(info_w))
        self._draw_crisp_text(painter, QRectF(info_x, pill.top() + 20, info_w, 22), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), title_elided, primary, halo)

        artist_font = QFont("Microsoft YaHei UI", 9, QFont.Weight.Normal)
        painter.setFont(artist_font)
        artist_elided = QFontMetrics(artist_font).elidedText(self._media.artist or "网易云音乐", Qt.TextElideMode.ElideRight, int(info_w))
        self._draw_crisp_text(painter, QRectF(info_x, pill.top() + 43, info_w, 18), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), artist_elided, secondary, halo)

        if self._media.has_lyrics and self._media.lyric_line:
            lrc_font = QFont("Microsoft YaHei UI", 9, QFont.Weight.Medium)
            painter.setFont(lrc_font)
            lrc_elided = QFontMetrics(lrc_font).elidedText(self._media.lyric_line, Qt.TextElideMode.ElideRight, int(info_w))
            self._draw_crisp_text(painter, QRectF(info_x, pill.top() + 64, info_w, 18), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), lrc_elided, primary, halo)

        # Progress bar (scrubbable)
        pos = self._media.live_position()
        dur = self._media.duration
        frac = (pos / dur) if dur > 0.1 else 0.0
        frac = max(0.0, min(1.0, frac))

        bar_y = pill.top() + 97
        self._prog_rect = QRectF(pill.left() + 54, bar_y - 6, pill.width() - 108, 16)
        bar_draw = QRectF(pill.left() + 54, bar_y, pill.width() - 108, 4.5)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_bg)
        painter.drawRoundedRect(bar_draw, 2.25, 2.25)
        if frac > 0.0:
            painter.setBrush(track_fg)
            painter.drawRoundedRect(QRectF(bar_draw.left(), bar_draw.top(), bar_draw.width() * frac, bar_draw.height()), 2.25, 2.25)

        # Time labels
        t_font = QFont("Cascadia Mono", 8)
        painter.setFont(t_font)
        self._draw_crisp_text(painter, QRectF(pill.left() + 14, bar_y - 6, 36, 16), int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), self._fmt_time(pos), secondary, halo)
        self._draw_crisp_text(painter, QRectF(bar_draw.right() + 6, bar_y - 6, 38, 16), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), self._fmt_time(dur), secondary, halo)

        # Media Control Buttons (Prev / Play-Pause / Next)
        btn_y = pill.top() + 111
        cx = pill.center().x()
        self._btn_prev = QRectF(cx - 72, btn_y, 34, 28)
        self._btn_play = QRectF(cx - 19, btn_y - 2, 38, 32)
        self._btn_next = QRectF(cx + 38, btn_y, 34, 28)

        for name, rect in (("prev", self._btn_prev), ("play", self._btn_play), ("next", self._btn_next)):
            if self._hover_btn == name:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, 48 if self._lum_smooth <= 0.62 else 36))
                painter.drawRoundedRect(rect, 10, 10)

        self._draw_prev_icon(painter, self._btn_prev.center(), primary)
        self._draw_play_pause_icon(painter, self._btn_play.center(), primary, self._media.is_playing)
        self._draw_next_icon(painter, self._btn_next.center(), primary)
        painter.setOpacity(1.0)

    def _paint_volume_ui(
        self,
        painter: QPainter,
        pill: QRectF,
        primary: QColor,
        halo: QColor,
        track_bg: QColor,
        track_fg: QColor,
        opacity: float,
    ):
        painter.setOpacity(max(0.0, min(1.0, (opacity - 0.45) / 0.55)))
        cy = pill.center().y()
        # Speaker icon
        self._draw_speaker_icon(painter, QPointF(pill.left() + 22, cy), primary, self._vol_muted or self._vol_level <= 0.001)

        # Smooth volume bar
        bar = QRectF(pill.left() + 40, cy - 3.0, pill.width() - 88, 6.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_bg)
        painter.drawRoundedRect(bar, 3.0, 3.0)
        fill_frac = 0.0 if self._vol_muted else self._vol_level
        if fill_frac > 0:
            painter.setBrush(track_fg)
            painter.drawRoundedRect(QRectF(bar.left(), bar.top(), bar.width() * fill_frac, bar.height()), 3.0, 3.0)

        # Percentage readout
        pct_text = "静音" if self._vol_muted else f"{int(round(self._vol_level * 100))}%"
        painter.setFont(QFont("Segoe UI Variable Display", 9, QFont.Weight.DemiBold))
        self._draw_crisp_text(painter, QRectF(bar.right() + 6, pill.top(), 38, pill.height()), int(Qt.AlignmentFlag.AlignCenter), pct_text, primary, halo)
        painter.setOpacity(1.0)

    # ================= CRISP VECTOR ICONS =================
    def _draw_prev_icon(self, painter: QPainter, c: QPointF, col: QColor):
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(col)
        painter.drawRoundedRect(QRectF(c.x() - 7.5, c.y() - 6, 2.2, 12), 1, 1)
        path = QPainterPath()
        path.moveTo(c.x() - 4.5, c.y())
        path.lineTo(c.x() + 5.5, c.y() - 6.2)
        path.lineTo(c.x() + 5.5, c.y() + 6.2)
        path.closeSubpath()
        painter.drawPath(path)

    def _draw_next_icon(self, painter: QPainter, c: QPointF, col: QColor):
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(col)
        painter.drawRoundedRect(QRectF(c.x() + 5.3, c.y() - 6, 2.2, 12), 1, 1)
        path = QPainterPath()
        path.moveTo(c.x() + 4.5, c.y())
        path.lineTo(c.x() - 5.5, c.y() - 6.2)
        path.lineTo(c.x() - 5.5, c.y() + 6.2)
        path.closeSubpath()
        painter.drawPath(path)

    def _draw_play_pause_icon(self, painter: QPainter, c: QPointF, col: QColor, playing: bool):
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(col)
        if playing:
            painter.drawRoundedRect(QRectF(c.x() - 5.5, c.y() - 7.5, 3.6, 15), 1.6, 1.6)
            painter.drawRoundedRect(QRectF(c.x() + 1.9, c.y() - 7.5, 3.6, 15), 1.6, 1.6)
        else:
            path = QPainterPath()
            path.moveTo(c.x() - 4.5, c.y() - 7.8)
            path.lineTo(c.x() + 7.2, c.y())
            path.lineTo(c.x() - 4.5, c.y() + 7.8)
            path.closeSubpath()
            painter.drawPath(path)

    def _draw_speaker_icon(self, painter: QPainter, c: QPointF, col: QColor, muted: bool):
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(col)
        path = QPainterPath()
        path.moveTo(c.x() - 7, c.y() - 3)
        path.lineTo(c.x() - 3, c.y() - 3)
        path.lineTo(c.x() + 1.5, c.y() - 6.5)
        path.lineTo(c.x() + 1.5, c.y() + 6.5)
        path.lineTo(c.x() - 3, c.y() + 3)
        path.lineTo(c.x() - 7, c.y() + 3)
        path.closeSubpath()
        painter.drawPath(path)
        pen = QPen(col, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if muted:
            painter.drawLine(QPointF(c.x() + 4, c.y() - 3), QPointF(c.x() + 8.5, c.y() + 3))
            painter.drawLine(QPointF(c.x() + 8.5, c.y() - 3), QPointF(c.x() + 4, c.y() + 3))
        else:
            painter.drawArc(QRectF(c.x() + 1.5, c.y() - 4.5, 6, 9), -45 * 16, 90 * 16)

    @staticmethod
    def _fmt_time(sec: float) -> str:
        s = max(0, int(sec))
        return f"{s // 60}:{s % 60:02d}"

    # ================= MOUSE & WHEEL INTERACTION =================
    def mouseMoveEvent(self, event):
        pos = event.position()
        pill = self._pill_rect().adjusted(-12, -4, 12, 12)
        in_pill = pill.contains(pos)
        if in_pill != self._hovered:
            self._hovered = in_pill
            if not in_pill:
                self._hover_leave_ts = time.monotonic()

        self._hover_btn = ""
        if self._expand_spring.value > 0.5:
            if self._btn_prev.contains(pos):
                self._hover_btn = "prev"
            elif self._btn_play.contains(pos):
                self._hover_btn = "play"
            elif self._btn_next.contains(pos):
                self._hover_btn = "next"

    def leaveEvent(self, event):
        self._hovered = False
        self._hover_leave_ts = time.monotonic()
        self._hover_btn = ""

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        if self._expand_spring.value > 0.5 and self._media.active:
            if self._btn_prev.contains(pos):
                self._smtc.send_command("prev")
                return
            if self._btn_play.contains(pos):
                self._smtc.send_command("toggle")
                return
            if self._btn_next.contains(pos):
                self._smtc.send_command("next")
                return
            if self._prog_rect.contains(pos) and self._media.duration > 0:
                frac = (pos.x() - self._prog_rect.left()) / max(1.0, self._prog_rect.width())
                frac = max(0.0, min(1.0, frac))
                self._smtc.send_command("seek", frac * self._media.duration)
                return

    def wheelEvent(self, event):
        # Scroll wheel on the island adjusts master volume smoothly!
        delta = 0.04 if event.angleDelta().y() > 0 else -0.04
        self._vol_level, self._vol_muted = self._vol_ctrl.step_volume(delta)
        self._vol_show_until = time.monotonic() + 2.2
