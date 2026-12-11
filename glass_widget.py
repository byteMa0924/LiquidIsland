"""
True iOS 26 Liquid Glass Dynamic Island Widget (PyQt6 + OpenGL GLSL Optical Refraction Shader).
- Upright, non-inverted real-time GPU convex rim refraction + RGB chromatic dispersion + mouse-following Fresnel sheen
- Free dragging anywhere on screen (multi-monitor safe) + magnetic top-center snap with smooth-min liquid meniscus
- Smooth cross-fading spring physics across 4 states:
  1) Idle (compact glass clock pill; expands on hover to show date & weekday)
  2) Playing Collapsed (cached rounded album art + synced scrolling lyrics with fade mask + equalizer)
  3) Expanded on Hover (glass card with cover, title/artist, dual-line animated lyrics, draggable progress bar, controls)
  4) Volume Pill (spring-smoothed draggable volume bar + click-to-mute speaker)
"""
import ctypes
import math
import os
import time
import urllib.parse
from datetime import datetime
from typing import Dict, Optional, Tuple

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
from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRegion,
)
from PyQt6.QtOpenGLWidgets import QOpenGLWidget

from backdrop import (
    BackdropCapturer,
    exclude_window_from_capture,
    get_window_physical_rect,
    is_fullscreen_app_active,
)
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
uniform vec2 uRes;          // canvas logical size (px)
uniform vec2 uPillSize;     // (width, height) in px
uniform float uPillTop;     // top y offset inside canvas (px)
uniform float uRadius;      // corner radius (px)
uniform float uTension;     // docked notch blend: 1.0 = top-flush straight-side notch, 0.0 = floating 4-corner pill
uniform float uLum;         // backdrop average luminance under pill [0..1]
uniform vec3 uAccent;       // subtle album art tint
uniform float uAccentAmt;   // 0 in idle, ~0.18 when playing
uniform vec2 uMouse;        // cursor position in canvas logical coords (px)
uniform float uMouseActive; // 0..1 smooth mouse hover intensity

float sdBox(vec2 p, vec2 b) {
    vec2 q = abs(p) - b;
    return min(max(q.x, q.y), 0.0) + length(max(q, 0.0));
}

// Per-corner rounded box: top corners use rTop, bottom corners use rBot
float sdNotchBox(vec2 p, vec2 b, float rTop, float rBot) {
    float rad = (p.y > 0.0) ? rBot : rTop;
    vec2 q = abs(p) - b + vec2(rad);
    return min(max(q.x, q.y), 0.0) + length(max(q, 0.0)) - rad;
}

float mapSDF(vec2 p) {
    float cx = uRes.x * 0.5;
    float docked = clamp(uTension, 0.0, 1.0);

    // Floating 4-corner rounded pill (when detached from screen top)
    vec2 floatCenter = vec2(cx, uPillTop + uPillSize.y * 0.5);
    float dFloat = sdNotchBox(p - floatCenter, uPillSize * 0.5, uRadius, uRadius);
    if (docked <= 0.001) {
        return dFloat;
    }

    // Graceful outward-sweeping elliptical S-curve notch:
    // - Bottom-left & bottom-right: smooth 1/4-circle arcs (rBot)
    // - Sides: clean vertical tangent (NO inward pinch!)
    // - Top-left & top-right: wide elliptical flare (earW > earH) sweeping organically into y = 0
    float hw = uPillSize.x * 0.5;
    float h = uPillSize.y;
    float earH = min(24.0, h * 0.47);
    float earW = earH * 1.65;
    float rBot = min(uRadius, max(8.0, h - earH - 1.5));
    float topExt = 30.0;

    float boxTop = uPillTop - topExt;
    float boxBot = uPillTop + h;
    vec2 boxSize = vec2(uPillSize.x, boxBot - boxTop);
    vec2 boxCenter = vec2(cx, (boxTop + boxBot) * 0.5);
    float dBody = sdNotchBox(p - boxCenter, boxSize * 0.5, 0.0, rBot);

    // Outward elliptical flare = top strip [-(hw+earW), +(hw+earW)] x [-topExt, earH] MINUS ellipse at (hw+earW, earH)
    float ax = abs(p.x - cx);
    float y = p.y - uPillTop;
    float stripH = earH + topExt;
    float dStrip = sdBox(vec2(ax, y - (earH - topExt) * 0.5), vec2(hw + earW, stripH * 0.5));
    vec2 eRad = vec2(earW, earH);
    vec2 eNorm = vec2(ax - (hw + earW), y - earH) / eRad;
    float k0 = length(eNorm);
    float k1 = length(eNorm / eRad);
    float dCut = (k0 > 0.0001) ? (k0 * (k0 - 1.0) / k1) : -min(earW, earH);
    float dEar = max(dStrip, -dCut);
    float dNotch = min(dBody, dEar);

    return mix(dFloat, dNotch, docked);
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
    // Top-down DIB row 0 (screen top) is uploaded to OpenGL texture v = 0.0.
    // pxPos.y = 0 is also screen top, so uv.y = pxPos.y / uRes.y maps upright (1:1, NOT flipped!).
    vec2 uv = clamp(pxPos / uRes, vec2(0.002), vec2(0.998));
    return texture2D(uBackdrop, uv).rgb;
}

void main() {
    // Convert vUv (y=0 bottom) to pixel coords (y=0 top)
    vec2 p = vec2(vUv.x * uRes.x, (1.0 - vUv.y) * uRes.y);
    float d = mapSDF(p);

    // Soft outer contact shadow for clear separation over bright webpages
    if (d > 0.9) {
        float sh = exp(-d * 0.24) * mix(0.28, 0.16, uLum);
        if (sh < 0.004) discard;
        gl_FragColor = vec4(0.0, 0.0, 0.02, sh);
        return;
    }

    float insideAlpha = smoothstep(0.9, -0.85, d);
    float distIn = max(-d, 0.0);

    // Optical glass rim zone: crystal clear & upright in center, gentle convex bend at rim
    float rimW = min(uPillSize.y * 0.44, 24.0);
    float edge = clamp(1.0 - distIn / rimW, 0.0, 1.0);
    vec2 grad = calcGrad(p);

    // Gentle convex lens magnification along rim (never folds/inverts image)
    float lensCurve = pow(edge, 2.35);
    vec2 refractShift = grad * lensCurve * 11.0;

    // Subtle RGB chromatic dispersion (iOS 26 Liquid Glass prism shimmer)
    vec2 pR = p - refractShift * 1.12;
    vec2 pG = p - refractShift * 1.00;
    vec2 pB = p - refractShift * 0.88;

    // Micro-softening along the bent rim only (keeps center transparent & sharp)
    float blurPx = 0.40 + lensCurve * 1.25;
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
    vec3 glass = mix(colCenter, colBlur, 0.20 + lensCurve * 0.26);

    // Fresnel specular glints (top-left studio key light + subtle bounce)
    float fresnel = pow(edge, 3.4);
    vec2 lightDir = normalize(vec2(-0.55, -0.83));
    float specTop = pow(max(dot(-grad, lightDir), 0.0), 2.5) * fresnel;
    float specBot = pow(max(dot(grad, lightDir), 0.0), 3.0) * fresnel * 0.52;

    // Dynamic mouse-following glass caustic highlight along the rim
    float mouseDist = length(p - uMouse);
    float mouseGlow = exp(-mouseDist * 0.018) * (fresnel * 0.55 + 0.06) * uMouseActive;

    // Hairline blown-glass edge highlight
    float hairline = smoothstep(1.85, 0.0, distIn);

    // Adaptive contrast veil (very subtle so it stays transparent, just enough for legibility)
    vec3 veilCol = mix(vec3(0.06, 0.08, 0.14), vec3(0.95, 0.97, 1.0), 0.35);
    glass = mix(glass, veilCol, mix(0.11, 0.07, uLum));

    // Faint album accent glow near rim when playing music
    glass += uAccent * (fresnel * 0.24 + 0.03) * uAccentAmt;

    // Add specular glints, mouse sheen & crisp glass rim
    float rimStrength = mix(0.62, 0.48, uLum);
    glass += vec3(1.0) * (specTop * 0.65 + specBot * 0.36 + hairline * rimStrength * 0.54 + mouseGlow * 0.38);

    // Subtle dark outer micro-outline on bright white backgrounds for razor-sharp edge
    float darkEdge = smoothstep(1.4, 0.0, distIn) * smoothstep(0.55, 0.92, uLum) * 0.17;
    glass = mix(glass, vec3(0.05, 0.07, 0.12), darkEdge);

    gl_FragColor = vec4(clamp(glass, 0.0, 1.0), insideAlpha);
}
"""


_WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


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
        if abs(self.value - self.target) < 0.02 and abs(self.vel) < 0.02:
            self.value = self.target
            self.vel = 0.0
        return self.value


class LiquidIslandWidget(QOpenGLWidget):
    CANVAS_W = 548
    CANVAS_H = 224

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

        # OpenGL handles (cached — no per-frame glGetAttribLocation!)
        self._program = 0
        self._vbo = 0
        self._tex = 0
        self._tex_w = 0
        self._tex_h = 0
        self._a_pos_loc = -1
        self._uniforms: Dict[str, int] = {}

        # Services
        self._capturer = BackdropCapturer()
        self._smtc = SMTCWorker()
        self._vol_ctrl = VolumeController()

        # Pre-cached fonts (avoids per-frame QFont allocations)
        self._font_clock = QFont("Segoe UI Variable Display", 11, QFont.Weight.DemiBold)
        self._font_clock.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.8)
        self._font_clock_sub = QFont("Microsoft YaHei UI", 9, QFont.Weight.Medium)
        self._font_lyric_pill = QFont("Microsoft YaHei UI", 10, QFont.Weight.DemiBold)
        self._font_title = QFont("Microsoft YaHei UI", 11, QFont.Weight.Bold)
        self._font_artist = QFont("Microsoft YaHei UI", 9, QFont.Weight.Normal)
        self._font_lyric_cur = QFont("Microsoft YaHei UI", 9, QFont.Weight.DemiBold)
        self._font_lyric_nxt = QFont("Microsoft YaHei UI", 8, QFont.Weight.Normal)
        self._font_time = QFont("Cascadia Mono", 8)
        self._font_vol = QFont("Segoe UI Variable Display", 9, QFont.Weight.DemiBold)

        # State & Springs
        self._w_spring = Spring(110.0, stiffness=260.0, damping=25.0)
        self._h_spring = Spring(31.0, stiffness=260.0, damping=25.0)
        self._top_spring = Spring(0.0, stiffness=240.0, damping=24.0)
        self._r_spring = Spring(15.5, stiffness=260.0, damping=25.0)
        self._tension_spring = Spring(1.0, stiffness=240.0, damping=24.0)

        # UI layer blend springs for silky cross-fade
        self._expand_spring = Spring(0.0, stiffness=230.0, damping=24.0)
        self._vol_spring = Spring(0.0, stiffness=280.0, damping=26.0)
        self._media_spring = Spring(0.0, stiffness=250.0, damping=25.0)
        self._idle_hover_spring = Spring(0.0, stiffness=240.0, damping=24.0)
        self._mouse_active_spring = Spring(0.0, stiffness=180.0, damping=22.0)

        self._lum_smooth = 0.25

        # Media & Cover Cache (pre-rounded QPixmaps keyed by (size, radius))
        self._media = MediaState()
        self._cover_key = ""
        self._cover_pixmap: Optional[QPixmap] = None
        self._cover_rounded_cache: Dict[Tuple[int, int], QPixmap] = {}
        self._accent_rgb = (0.35, 0.72, 1.0)

        # Lyric transition animation state
        self._last_lyric_text = ""
        self._lyric_anim_t = 1.0
        self._scroll_offset = 0.0
        self._scroll_pause = 0.0

        # Volume state
        self._vol_level, self._vol_muted = self._vol_ctrl.get_volume()
        self._vol_display_spring = Spring(0.0 if self._vol_muted else self._vol_level, stiffness=300.0, damping=28.0)
        self._vol_show_until = 0.0

        # Docking & Free Dragging state
        self._docked = True
        self._drag_pending = False
        self._dragging = False
        self._drag_was_expanded = False
        self._press_on_jump_target = False
        self._drag_press_global = QPoint()
        self._drag_win_start = QPoint()

        # Scrubbing state (progress bar & volume bar)
        self._scrubbing_prog = False
        self._scrub_frac = 0.0
        self._last_seek_send_ts = 0.0
        self._scrubbing_vol = False

        # Hover & Mouse state
        self._hovered = False
        self._hover_leave_ts = 0.0
        self._mouse_pos = QPointF(self.CANVAS_W * 0.5, 20.0)
        self._hover_btn = ""
        self._hover_prog = False
        self._hover_jump = False
        self._hover_vol_speaker = False

        # Fullscreen & Mask tracking
        self._fullscreen_hidden = False
        self._last_frame_ts = time.monotonic()
        self._last_mask_rect = (0, 0, 0, 0)

        # Interactive hitboxes (updated each paint)
        self._btn_prev = QRectF()
        self._btn_play = QRectF()
        self._btn_next = QRectF()
        self._prog_rect = QRectF()
        self._cover_rect = QRectF()
        self._title_rect = QRectF()
        self._vol_speaker_rect = QRectF()
        self._vol_bar_rect = QRectF()

        # Position centered at top of primary screen & watch screen geometry changes
        self.snap_to_top_center()
        app = QGuiApplication.instance()
        if app:
            app.screenAdded.connect(self._on_screen_changed)
            app.screenRemoved.connect(self._on_screen_changed)
            for sc in app.screens():
                sc.geometryChanged.connect(self._on_screen_changed)

        # 60 FPS animation loop
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start(16)

        # Check fullscreen & volume changes periodically
        self._fs_timer = QTimer(self)
        self._fs_timer.timeout.connect(self._check_system_state)
        self._fs_timer.start(180)

    def _on_screen_changed(self, *_args):
        if self._docked:
            self.snap_to_top_center()

    def snap_to_top_center(self, screen=None):
        """Dock the island cleanly at top-center of the given (or current/primary) monitor."""
        sc = screen or self.screen() or QGuiApplication.primaryScreen()
        if sc:
            geo = sc.geometry()
            x = geo.x() + (geo.width() - self.CANVAS_W) // 2
            y = geo.y()
            self._docked = True
            self.move(x, y)

    def showEvent(self, event):
        super().showEvent(event)
        if self._docked:
            self.snap_to_top_center()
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

        self._a_pos_loc = glGetAttribLocation(self._program, "aPos")
        for name in (
            "uBackdrop", "uRes", "uPillSize", "uPillTop", "uRadius",
            "uTension", "uLum", "uAccent", "uAccentAmt", "uMouse", "uMouseActive",
        ):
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
        # 1. Fullscreen auto-hide on the monitor containing the island
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen and not self._dragging:
            dpr = screen.devicePixelRatio()
            geo = screen.geometry()
            mon_l = int(round(geo.x() * dpr))
            mon_t = int(round(geo.y() * dpr))
            mon_w = int(round(geo.width() * dpr))
            mon_h = int(round(geo.height() * dpr))
            is_fs = is_fullscreen_app_active(int(self.winId()), mon_l, mon_t, mon_w, mon_h)
            if is_fs != self._fullscreen_hidden:
                self._fullscreen_hidden = is_fs
                if is_fs:
                    self.hide()
                else:
                    self.show()
                    exclude_window_from_capture(int(self.winId()))

        # 2. Detect external volume key changes (ignore while user is dragging volume bar)
        if not self._scrubbing_vol:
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
        self._cover_rounded_cache.clear()
        self._accent_rgb = (0.35, 0.72, 1.0)
        if media.thumbnail_bytes:
            img = QImage.fromData(media.thumbnail_bytes)
            if not img.isNull():
                self._cover_pixmap = QPixmap.fromImage(img)
                small = img.scaled(16, 16).convertToFormat(QImage.Format.Format_RGBA8888)
                ptr = small.bits()
                ptr.setsize(16 * 16 * 4)
                arr = np.frombuffer(ptr, dtype=np.uint8).reshape((16, 16, 4))
                rgb = arr[:, :, :3].mean(axis=(0, 1)) / 255.0
                self._accent_rgb = (float(rgb[0]), float(rgb[1]), float(rgb[2]))

    def _get_rounded_cover(self, size: int, radius: float) -> QPixmap:
        """Return pre-rendered rounded cover QPixmap (cached — zero per-frame CPU scaling!)."""
        key = (size, int(round(radius * 10)))
        cached = self._cover_rounded_cache.get(key)
        if cached is not None:
            return cached

        dpr = 2
        px = size * dpr
        out = QPixmap(px, px)
        out.fill(Qt.GlobalColor.transparent)
        out.setDevicePixelRatio(dpr)

        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = QRectF(0, 0, size, size)
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        p.setClipPath(path)

        if self._cover_pixmap and not self._cover_pixmap.isNull():
            scaled = self._cover_pixmap.scaled(
                px, px,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            sx = (scaled.width() - px) * 0.5
            sy = (scaled.height() - px) * 0.5
            p.drawPixmap(rect, scaled, QRectF(sx, sy, px, px))
        else:
            grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
            grad.setColorAt(0.0, QColor(90, 155, 255, 215))
            grad.setColorAt(1.0, QColor(180, 95, 255, 215))
            p.fillRect(rect, grad)

        p.setClipping(False)
        p.setPen(QPen(QColor(255, 255, 255, 95), 0.9))
        p.drawRoundedRect(rect.adjusted(0.45, 0.45, -0.45, -0.45), radius, radius)
        p.end()

        self._cover_rounded_cache[key] = out
        return out

    def _on_tick(self):
        if self._fullscreen_hidden:
            return
        now = time.monotonic()
        dt = min(now - self._last_frame_ts, 0.05)
        self._last_frame_ts = now

        self._media = self._smtc.get_state()
        self._update_cover_cache(self._media)

        # Determine active target mode
        vol_active = now < self._vol_show_until or self._scrubbing_vol
        has_media_playing = self._media.active and self._media.is_playing
        # Keep expanded card open throughout dragging if it was expanded!
        want_expand = (
            (self._hovered or self._scrubbing_prog or (self._dragging and self._drag_was_expanded))
            and self._media.active
        )

        # Grace delay when mouse leaves before collapsing
        if not self._hovered and not self._scrubbing_prog and not self._dragging and self._hover_leave_ts > 0 and (now - self._hover_leave_ts) < 0.24:
            if self._media.active:
                want_expand = True

        float_top = 0.0 if self._docked else 14.0
        dock_target = 1.0 if self._docked else 0.0

        if vol_active and not (want_expand and not self._scrubbing_vol):
            # Mode 4: Volume Liquid Pill
            self._w_spring.target = 252.0
            self._h_spring.target = 38.0
            self._top_spring.target = float_top
            self._r_spring.target = 19.0
            self._tension_spring.target = dock_target
            self._expand_spring.target = 0.0
            self._vol_spring.target = 1.0
            self._media_spring.target = 0.0
            self._idle_hover_spring.target = 0.0
        elif want_expand:
            # Mode 3: Expanded Media Glass Card
            self._w_spring.target = 418.0
            self._h_spring.target = 164.0
            self._top_spring.target = float_top
            self._r_spring.target = 28.0
            self._tension_spring.target = dock_target
            self._expand_spring.target = 1.0
            self._vol_spring.target = 0.0
            self._media_spring.target = 0.0
            self._idle_hover_spring.target = 0.0
        elif has_media_playing:
            # Mode 2: Playing Collapsed (Cover + Synced Scrolling Lyrics + Equalizer)
            self._w_spring.target = 348.0
            self._h_spring.target = 38.0
            self._top_spring.target = float_top
            self._r_spring.target = 19.0
            self._tension_spring.target = dock_target
            self._expand_spring.target = 0.0
            self._vol_spring.target = 0.0
            self._media_spring.target = 1.0
            self._idle_hover_spring.target = 0.0
        else:
            # Mode 1: Idle Liquid Glass Clock Pill (keeps expanded size while hovered or dragging)
            idle_hov = self._hovered or self._dragging
            self._w_spring.target = 176.0 if idle_hov else 110.0
            self._h_spring.target = 36.0 if idle_hov else 31.0
            self._top_spring.target = float_top
            self._r_spring.target = 18.0 if idle_hov else 15.5
            self._tension_spring.target = dock_target
            self._expand_spring.target = 0.0
            self._vol_spring.target = 0.0
            self._media_spring.target = 0.0
            self._idle_hover_spring.target = 1.0 if idle_hov else 0.0

        self._mouse_active_spring.target = 1.0 if (self._hovered or self._dragging) else 0.0
        self._vol_display_spring.target = 0.0 if self._vol_muted else self._vol_level

        for sp in (
            self._w_spring,
            self._h_spring,
            self._top_spring,
            self._r_spring,
            self._tension_spring,
            self._expand_spring,
            self._vol_spring,
            self._media_spring,
            self._idle_hover_spring,
            self._mouse_active_spring,
            self._vol_display_spring,
        ):
            sp.step(dt)

        # Smooth lyric change animation & marquee scroll
        cur_text = self._media.lyric_line if (self._media.has_lyrics and self._media.lyric_line) else self._media.title
        if cur_text != self._last_lyric_text:
            self._last_lyric_text = cur_text
            self._lyric_anim_t = 0.0
            self._scroll_offset = 0.0
            self._scroll_pause = 0.55
        else:
            if self._lyric_anim_t < 1.0:
                self._lyric_anim_t = min(1.0, self._lyric_anim_t + dt * 4.2)
            if self._scroll_pause > 0.0:
                self._scroll_pause = max(0.0, self._scroll_pause - dt)
            else:
                self._scroll_offset += dt * 36.0

        # Update click-through window mask so clicks outside the glass pill pass straight through
        pill = self._pill_rect()
        pad_x = 48
        mx = max(0, int(pill.left() - pad_x))
        my = 0 if self._docked else max(0, int(pill.top() - 14))
        mw = min(self.CANVAS_W - mx, int(pill.width() + pad_x * 2))
        mh = min(self.CANVAS_H - my, int(pill.bottom() - my + 16))
        m_tuple = (mx, my, mw, mh)
        if (
            abs(m_tuple[0] - self._last_mask_rect[0]) > 2
            or abs(m_tuple[1] - self._last_mask_rect[1]) > 2
            or abs(m_tuple[2] - self._last_mask_rect[2]) > 2
            or abs(m_tuple[3] - self._last_mask_rect[3]) > 2
        ):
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
        # Exact physical screen rect via Win32 GetWindowRect (multi-monitor & mixed-DPI safe!)
        win_rect = get_window_physical_rect(int(self.winId()))
        dpr = self.devicePixelRatioF()
        if win_rect is not None:
            phys_x, phys_y, phys_w, phys_h = win_rect
        else:
            phys_x = int(round(self.x() * dpr))
            phys_y = int(round(self.y() * dpr))
            phys_w = int(round(self.CANVAS_W * dpr))
            phys_h = int(round(self.CANVAS_H * dpr))

        # Sample luminance ONLY over the actual pill area (not the whole 520x224 canvas!)
        pill = self._pill_rect()
        sx = phys_w / float(self.CANVAS_W)
        sy = phys_h / float(self.CANVAS_H)
        lum_rect = (
            int(pill.left() * sx),
            int(pill.top() * sy),
            max(4, int(pill.width() * sx)),
            max(4, int(pill.height() * sy)),
        )

        # 1. Capture live desktop behind the island (<0.4ms, excluded from capture!)
        bgra, lum = self._capturer.capture(phys_x, phys_y, phys_w, phys_h, lum_rect=lum_rect)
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
        accent_amt = 0.22 if self._media.active and self._media.is_playing else 0.0
        glUniform1f(self._uniforms["uAccentAmt"], float(accent_amt))
        glUniform2f(self._uniforms["uMouse"], float(self._mouse_pos.x()), float(self._mouse_pos.y()))
        glUniform1f(self._uniforms["uMouseActive"], float(self._mouse_active_spring.value))

        glBindBuffer(GL_ARRAY_BUFFER, self._vbo)
        glEnableVertexAttribArray(self._a_pos_loc)
        glVertexAttribPointer(self._a_pos_loc, 2, GL_FLOAT, GL_FALSE, 0, ctypes.c_void_p(0))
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
        if self._lum_smooth > 0.62:
            primary = QColor(18, 22, 32, 242)
            secondary = QColor(45, 52, 68, 195)
            halo = QColor(255, 255, 255, 135)
            track_bg = QColor(0, 0, 0, 42)
            track_fg = QColor(20, 24, 34, 228)
        else:
            primary = QColor(255, 255, 255, 246)
            secondary = QColor(225, 232, 245, 192)
            halo = QColor(0, 0, 0, 150)
            track_bg = QColor(255, 255, 255, 56)
            track_fg = QColor(255, 255, 255, 242)
        return primary, secondary, halo, track_bg, track_fg

    def _draw_crisp_text(self, painter: QPainter, rect: QRectF, flags: int, text: str, color: QColor, halo: QColor):
        painter.setPen(halo)
        painter.drawText(rect.translated(0, 1), flags, text)
        painter.setPen(color)
        painter.drawText(rect, flags, text)

    def _paint_ui(self, painter: QPainter):
        pill = self._pill_rect()
        primary, secondary, halo, track_bg, track_fg = self._fg_colors()

        # Clip UI cleanly inside pill
        clip = QPainterPath()
        clip.addRoundedRect(
            pill.adjusted(2, 1, -2, -2),
            max(1.0, self._r_spring.value - 2),
            max(1.0, self._r_spring.value - 2),
        )
        painter.save()
        painter.setClipPath(clip)

        vol_w = max(0.0, min(1.0, self._vol_spring.value))
        exp_w = max(0.0, min(1.0, self._expand_spring.value)) if self._media.active else 0.0
        med_w = max(0.0, min(1.0, self._media_spring.value)) if self._media.active else 0.0
        idle_w = max(0.0, min(1.0, 1.0 - max(vol_w, exp_w, med_w)))

        # Smooth cross-fading layers instead of hard pop-in cuts
        if idle_w > 0.04:
            self._paint_idle_clock(painter, pill, primary, secondary, halo, idle_w)
        if med_w > 0.04 and pill.width() > 170:
            self._paint_collapsed_media(painter, pill, primary, halo, med_w)
        if exp_w > 0.04 and pill.height() > 75:
            self._paint_expanded_media(painter, pill, primary, secondary, halo, track_bg, track_fg, exp_w)
        if vol_w > 0.04:
            self._paint_volume_ui(painter, pill, primary, halo, track_bg, track_fg, vol_w)

        painter.restore()

    def _paint_idle_clock(
        self,
        painter: QPainter,
        pill: QRectF,
        primary: QColor,
        secondary: QColor,
        halo: QColor,
        opacity: float,
    ):
        now = datetime.now()
        hov = max(0.0, min(1.0, self._idle_hover_spring.value))

        # Compact HH:MM clock
        if hov < 0.96:
            painter.setOpacity(opacity * (1.0 - hov))
            painter.setFont(self._font_clock)
            self._draw_crisp_text(
                painter,
                pill.adjusted(0, 1, 0, 0),
                int(Qt.AlignmentFlag.AlignCenter),
                now.strftime("%H:%M"),
                primary,
                halo,
            )

        # Expanded hover idle: Date + Weekday + HH:MM
        if hov > 0.04:
            painter.setOpacity(opacity * hov)
            wd = _WEEKDAYS_ZH[now.weekday()]
            label = f"{now.month}月{now.day}日 {wd}  {now.strftime('%H:%M')}"
            painter.setFont(self._font_clock_sub)
            self._draw_crisp_text(
                painter,
                pill.adjusted(8, 1, -8, 0),
                int(Qt.AlignmentFlag.AlignCenter),
                label,
                primary,
                halo,
            )
        painter.setOpacity(1.0)

    def _paint_collapsed_media(
        self,
        painter: QPainter,
        pill: QRectF,
        primary: QColor,
        halo: QColor,
        opacity: float,
    ):
        painter.setOpacity(opacity)

        # Left: cached rounded album cover
        cov_size = 24
        cov_y = pill.center().y() - cov_size * 0.5
        cov_rect = QRectF(pill.left() + 11, cov_y, cov_size, cov_size)
        painter.drawPixmap(cov_rect.topLeft(), self._get_rounded_cover(cov_size, 6.5))

        # Right: smooth animated equalizer bars
        eq_x = pill.right() - 34
        eq_cy = pill.center().y()
        t = time.monotonic() * 6.5
        r, g, b = self._accent_rgb
        eq_col = QColor(int(min(255, r * 255 + 65)), int(min(255, g * 255 + 65)), int(min(255, b * 255 + 65)), 238)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(eq_col)
        for i in range(4):
            bar_h = 4.0 + (math.sin(t + i * 1.35) * 0.5 + 0.5) * 11.0
            bx = eq_x + i * 5.2
            painter.drawRoundedRect(QRectF(bx, eq_cy - bar_h * 0.5, 2.8, bar_h), 1.4, 1.4)

        # Center: Single-line synced scrolling lyrics (or song title if no lyrics) with smooth slide-in
        text = self._media.lyric_line if (self._media.has_lyrics and self._media.lyric_line) else self._media.title
        text_rect = QRectF(cov_rect.right() + 10, pill.top() + 1, eq_x - cov_rect.right() - 18, pill.height() - 2)
        painter.setFont(self._font_lyric_pill)
        fm = QFontMetrics(self._font_lyric_pill)
        tw = fm.horizontalAdvance(text)

        # Ease-out vertical slide on lyric change
        ease = 1.0 - (1.0 - self._lyric_anim_t) ** 3
        slide_y = (1.0 - ease) * 7.0
        lyric_alpha = opacity * (0.25 + 0.75 * ease)

        painter.save()
        painter.setClipRect(text_rect)
        painter.setOpacity(lyric_alpha)
        if tw <= text_rect.width():
            self._draw_crisp_text(
                painter,
                text_rect.translated(0, slide_y),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignCenter),
                text,
                primary,
                halo,
            )
        else:
            # Smooth marquee scroll rendered to offscreen buffer with soft left/right edge fade mask
            w_int = max(1, int(math.ceil(text_rect.width())))
            h_int = max(1, int(math.ceil(text_rect.height())))
            dpr = 2
            img = QImage(w_int * dpr, h_int * dpr, QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(0)
            img.setDevicePixelRatio(dpr)

            tp = QPainter(img)
            tp.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            tp.setFont(self._font_lyric_pill)

            gap = 44.0
            span = tw + gap
            offset = self._scroll_offset % span
            r1 = QRectF(-offset, slide_y, tw + 12, h_int)
            r2 = QRectF(-offset + span, slide_y, tw + 12, h_int)
            self._draw_crisp_text(tp, r1, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text, primary, halo)
            self._draw_crisp_text(tp, r2, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text, primary, halo)

            # Apply soft horizontal fade-out mask on left & right edges (14px each)
            tp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            fade = QLinearGradient(0, 0, w_int, 0)
            edge_f = min(0.14, 14.0 / max(1.0, float(w_int)))
            fade.setColorAt(0.0, QColor(0, 0, 0, 0))
            fade.setColorAt(edge_f, QColor(0, 0, 0, 255))
            fade.setColorAt(1.0 - edge_f, QColor(0, 0, 0, 255))
            fade.setColorAt(1.0, QColor(0, 0, 0, 0))
            tp.fillRect(0, 0, w_int, h_int, fade)
            tp.end()

            painter.drawImage(text_rect.topLeft(), img)
        painter.restore()
        painter.setOpacity(1.0)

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
        fade_in = max(0.0, min(1.0, (opacity - 0.18) / 0.82))
        if fade_in <= 0.01:
            return
        painter.setOpacity(fade_in)

        # Album Art (left, cached rounded) — clickable to jump to NetEase song page
        cov_size = 68
        cov_rect = QRectF(pill.left() + 18, pill.top() + 18, cov_size, cov_size)
        self._cover_rect = cov_rect
        painter.drawPixmap(cov_rect.topLeft(), self._get_rounded_cover(cov_size, 14.0))
        if self._hover_jump:
            painter.setPen(QPen(QColor(255, 255, 255, 165), 1.4))
            painter.setBrush(QColor(255, 255, 255, 22))
            painter.drawRoundedRect(cov_rect.adjusted(0.5, 0.5, -0.5, -0.5), 14.0, 14.0)

        # Title + Artist + Dual-line Synced Lyrics
        info_x = cov_rect.right() + 14
        info_w = max(40.0, pill.right() - info_x - 18)
        self._title_rect = QRectF(info_x - 4, pill.top() + 15, info_w + 4, 42)
        if self._hover_jump:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 24 if self._lum_smooth <= 0.62 else 22))
            painter.drawRoundedRect(self._title_rect, 8.0, 8.0)

        painter.setFont(self._font_title)
        title_elided = QFontMetrics(self._font_title).elidedText(
            self._media.title or "未在播放", Qt.TextElideMode.ElideRight, int(info_w)
        )
        self._draw_crisp_text(
            painter,
            QRectF(info_x, pill.top() + 17, info_w, 22),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            title_elided,
            primary,
            halo,
        )

        painter.setFont(self._font_artist)
        sub_label = self._media.artist or self._media.app_name or "正在播放"
        artist_elided = QFontMetrics(self._font_artist).elidedText(
            sub_label, Qt.TextElideMode.ElideRight, int(info_w)
        )
        self._draw_crisp_text(
            painter,
            QRectF(info_x, pill.top() + 39, info_w, 17),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            artist_elided,
            secondary,
            halo,
        )

        # Dual-line lyrics with gentle slide-in animation
        if self._media.has_lyrics and self._media.lyric_line:
            ease = 1.0 - (1.0 - self._lyric_anim_t) ** 3
            slide_y = (1.0 - ease) * 5.0
            painter.setFont(self._font_lyric_cur)
            cur_elided = QFontMetrics(self._font_lyric_cur).elidedText(
                self._media.lyric_line, Qt.TextElideMode.ElideRight, int(info_w)
            )
            painter.setOpacity(fade_in * (0.35 + 0.65 * ease))
            self._draw_crisp_text(
                painter,
                QRectF(info_x, pill.top() + 59 + slide_y, info_w, 18),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                cur_elided,
                primary,
                halo,
            )
            if self._media.next_lyric_line:
                painter.setFont(self._font_lyric_nxt)
                nxt_elided = QFontMetrics(self._font_lyric_nxt).elidedText(
                    self._media.next_lyric_line, Qt.TextElideMode.ElideRight, int(info_w)
                )
                painter.setOpacity(fade_in * 0.68)
                self._draw_crisp_text(
                    painter,
                    QRectF(info_x, pill.top() + 77 + slide_y * 0.6, info_w, 16),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    nxt_elided,
                    secondary,
                    halo,
                )
            painter.setOpacity(fade_in)

        # Progress bar (clickable & draggable!)
        dur = self._media.duration
        if self._scrubbing_prog and dur > 0.1:
            frac = self._scrub_frac
            pos = frac * dur
        else:
            pos = self._media.live_position()
            frac = (pos / dur) if dur > 0.1 else 0.0
            frac = max(0.0, min(1.0, frac))

        bar_y = pill.top() + 109
        bar_h = 6.2 if (self._hover_prog or self._scrubbing_prog) else 4.5
        self._prog_rect = QRectF(pill.left() + 56, bar_y - 8, pill.width() - 112, 20)
        bar_draw = QRectF(pill.left() + 56, bar_y - bar_h * 0.5 + 2.2, pill.width() - 112, bar_h)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_bg)
        painter.drawRoundedRect(bar_draw, bar_h * 0.5, bar_h * 0.5)
        if frac > 0.0:
            fill_w = max(bar_h, bar_draw.width() * frac)
            painter.setBrush(track_fg)
            painter.drawRoundedRect(QRectF(bar_draw.left(), bar_draw.top(), fill_w, bar_h), bar_h * 0.5, bar_h * 0.5)

        # Glowing thumb knob when hovering or dragging progress bar (only on seekable players)
        if self._media.can_seek and (self._hover_prog or self._scrubbing_prog) and dur > 0.1:
            knob_x = bar_draw.left() + bar_draw.width() * frac
            knob_y = bar_draw.center().y()
            painter.setBrush(QColor(255, 255, 255, 75))
            painter.drawEllipse(QPointF(knob_x, knob_y), 7.5, 7.5)
            painter.setBrush(track_fg)
            painter.drawEllipse(QPointF(knob_x, knob_y), 4.6, 4.6)

        # Time labels
        painter.setFont(self._font_time)
        self._draw_crisp_text(
            painter,
            QRectF(pill.left() + 14, bar_y - 6, 38, 16),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            self._fmt_time(pos),
            secondary,
            halo,
        )
        dur_text = self._fmt_time(dur) if dur > 0.5 else "--:--"
        self._draw_crisp_text(
            painter,
            QRectF(bar_draw.right() + 6, bar_y - 6, 40, 16),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            dur_text,
            secondary,
            halo,
        )

        # Media Control Buttons (Prev / Play-Pause / Next)
        btn_y = pill.top() + 124
        cx = pill.center().x()
        self._btn_prev = QRectF(cx - 74, btn_y, 34, 28)
        self._btn_play = QRectF(cx - 19, btn_y - 2, 38, 32)
        self._btn_next = QRectF(cx + 40, btn_y, 34, 28)

        for name, rect in (("prev", self._btn_prev), ("play", self._btn_play), ("next", self._btn_next)):
            if self._hover_btn == name:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, 52 if self._lum_smooth <= 0.62 else 38))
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
        fade = max(0.0, min(1.0, (opacity - 0.15) / 0.85))
        if fade <= 0.01:
            return
        painter.setOpacity(fade)
        cy = pill.center().y()

        # Clickable speaker icon (toggle mute)
        self._vol_speaker_rect = QRectF(pill.left() + 9, cy - 13, 28, 26)
        if self._hover_vol_speaker:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 45 if self._lum_smooth <= 0.62 else 34))
            painter.drawRoundedRect(self._vol_speaker_rect, 8, 8)
        self._draw_speaker_icon(
            painter,
            self._vol_speaker_rect.center(),
            primary,
            self._vol_muted or self._vol_level <= 0.001,
        )

        # Spring-smoothed clickable/draggable volume bar
        bar = QRectF(pill.left() + 43, cy - 3.2, pill.width() - 94, 6.4)
        self._vol_bar_rect = bar.adjusted(-4, -9, 4, 9)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_bg)
        painter.drawRoundedRect(bar, 3.2, 3.2)

        fill_frac = max(0.0, min(1.0, self._vol_display_spring.value))
        if fill_frac > 0.002:
            painter.setBrush(track_fg)
            painter.drawRoundedRect(QRectF(bar.left(), bar.top(), max(6.4, bar.width() * fill_frac), bar.height()), 3.2, 3.2)

        # Percentage readout
        pct_text = "静音" if self._vol_muted else f"{int(round(self._vol_level * 100))}%"
        painter.setFont(self._font_vol)
        self._draw_crisp_text(
            painter,
            QRectF(bar.right() + 6, pill.top(), 42, pill.height()),
            int(Qt.AlignmentFlag.AlignCenter),
            pct_text,
            primary,
            halo,
        )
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

    # ================= MOUSE, DRAG, SCRUB & WHEEL INTERACTION =================
    def _apply_prog_scrub(self, x: float, send_now: bool = False):
        if self._media.duration <= 0.1 or self._prog_rect.width() <= 1.0:
            return
        frac = (x - self._prog_rect.left()) / self._prog_rect.width()
        self._scrub_frac = max(0.0, min(1.0, frac))
        now = time.monotonic()
        if send_now or (now - self._last_seek_send_ts) > 0.12:
            self._last_seek_send_ts = now
            self._smtc.send_command("seek", self._scrub_frac * self._media.duration)

    def _apply_vol_scrub(self, x: float):
        bar_l = self._vol_bar_rect.left() + 4.0
        bar_w = max(1.0, self._vol_bar_rect.width() - 8.0)
        frac = max(0.0, min(1.0, (x - bar_l) / bar_w))
        self._vol_level = frac
        self._vol_muted = frac <= 0.001
        self._vol_ctrl.set_volume(frac)
        self._vol_show_until = time.monotonic() + 2.2

    def _open_netease_song_page(self):
        """Open the current song's page directly in NetEase CloudMusic client (fallback to web)."""
        try:
            if self._media.netease_song_id:
                os.startfile(f"orpheus://song/{self._media.netease_song_id}")
                return
            query = f"{self._media.title} {self._media.artist}".strip()
            if query:
                url = f"https://music.163.com/#/search/m/?s={urllib.parse.quote(query)}"
                os.startfile(url)
            else:
                os.startfile("orpheus://")
        except Exception:
            pass

    def mouseMoveEvent(self, event):
        pos = event.position()
        self._mouse_pos = pos

        # 1. Active progress bar drag
        if self._scrubbing_prog:
            self._apply_prog_scrub(pos.x(), send_now=False)
            return

        # 2. Active volume bar drag
        if self._scrubbing_vol:
            self._apply_vol_scrub(pos.x())
            return

        # 3. Active window drag (free positioning + magnetic top-center snap!)
        if self._drag_pending or self._dragging:
            gpos = event.globalPosition().toPoint()
            delta = gpos - self._drag_press_global
            if not self._dragging and delta.manhattanLength() >= 5:
                self._dragging = True
                self._docked = False
            if self._dragging:
                new_pos = self._drag_win_start + delta
                sc = QGuiApplication.screenAt(gpos) or self.screen() or QGuiApplication.primaryScreen()
                if sc:
                    geo = sc.geometry()
                    snap_x = geo.x() + (geo.width() - self.CANVAS_W) // 2
                    snap_y = geo.y()
                    # Magnetic snap to top-center when dragged near the top bezel center
                    if abs(new_pos.x() - snap_x) < 42 and (new_pos.y() - snap_y) <= 24:
                        new_pos = QPoint(snap_x, snap_y)
                        self._docked = True
                    else:
                        self._docked = False
                        # Keep pill comfortably inside screen bounds
                        pill_half = int(self._w_spring.value * 0.5)
                        min_x = geo.x() - (self.CANVAS_W // 2 - pill_half) + 8
                        max_x = geo.x() + geo.width() - (self.CANVAS_W // 2 + pill_half) - 8
                        min_y = geo.y() - 10
                        max_y = geo.y() + geo.height() - int(self._h_spring.value) - 24
                        new_pos = QPoint(
                            max(min_x, min(max_x, new_pos.x())),
                            max(min_y, min(max_y, new_pos.y())),
                        )
                self.move(new_pos)
                return

        # 4. Hover hit-testing
        pill = self._pill_rect().adjusted(-12, -6, 12, 12)
        in_pill = pill.contains(pos)
        if in_pill != self._hovered:
            self._hovered = in_pill
            if not in_pill:
                self._hover_leave_ts = time.monotonic()

        self._hover_btn = ""
        self._hover_prog = False
        self._hover_jump = False
        self._hover_vol_speaker = False

        if self._vol_spring.value > 0.45:
            self._hover_vol_speaker = self._vol_speaker_rect.contains(pos)
        elif self._expand_spring.value > 0.5:
            if self._btn_prev.contains(pos):
                self._hover_btn = "prev"
            elif self._btn_play.contains(pos):
                self._hover_btn = "play"
            elif self._btn_next.contains(pos):
                self._hover_btn = "next"
            elif self._prog_rect.contains(pos) and self._media.can_seek:
                self._hover_prog = True
            elif self._cover_rect.contains(pos) or self._title_rect.contains(pos):
                self._hover_jump = True

        # Update cursor hint for interactive controls
        if (
            self._hover_btn
            or self._hover_prog
            or self._hover_jump
            or self._hover_vol_speaker
            or (self._vol_spring.value > 0.45 and self._vol_bar_rect.contains(pos))
        ):
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def leaveEvent(self, event):
        if not self._dragging and not self._scrubbing_prog and not self._scrubbing_vol:
            self._hovered = False
            self._hover_leave_ts = time.monotonic()
            self._hover_btn = ""
            self._hover_prog = False
            self._hover_jump = False
            self._hover_vol_speaker = False
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        self._press_on_jump_target = False

        # 1. Volume pill controls
        if self._vol_spring.value > 0.45:
            if self._vol_speaker_rect.contains(pos):
                self._vol_level, self._vol_muted = self._vol_ctrl.toggle_mute()
                self._vol_show_until = time.monotonic() + 2.2
                return
            if self._vol_bar_rect.contains(pos):
                self._scrubbing_vol = True
                self._apply_vol_scrub(pos.x())
                return

        # 2. Expanded media controls & progress scrub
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
            if self._prog_rect.contains(pos) and self._media.can_seek and self._media.duration > 0.1:
                self._scrubbing_prog = True
                self._apply_prog_scrub(pos.x(), send_now=True)
                return
            if self._cover_rect.contains(pos) or self._title_rect.contains(pos):
                self._press_on_jump_target = True

        # 3. Otherwise start potential window drag (keeping expanded state if currently expanded)
        if self._pill_rect().adjusted(-8, -4, 8, 8).contains(pos):
            self._drag_pending = True
            self._dragging = False
            self._drag_was_expanded = self._expand_spring.value > 0.35
            self._drag_press_global = event.globalPosition().toPoint()
            self._drag_win_start = self.pos()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._scrubbing_prog:
            self._apply_prog_scrub(event.position().x(), send_now=True)
            self._scrubbing_prog = False
        if self._scrubbing_vol:
            self._scrubbing_vol = False
        # Single click (without drag) on cover or song title jumps to NetEase song page!
        if self._press_on_jump_target and not self._dragging and self._expand_spring.value > 0.5:
            self._open_netease_song_page()
        self._press_on_jump_target = False
        self._drag_pending = False
        self._dragging = False
        self._drag_was_expanded = False

    def mouseDoubleClickEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        # Ignore double-clicks on buttons / progress / cover / title / volume controls
        if self._expand_spring.value > 0.5 and (
            self._btn_prev.contains(pos)
            or self._btn_play.contains(pos)
            or self._btn_next.contains(pos)
            or self._prog_rect.contains(pos)
            or self._cover_rect.contains(pos)
            or self._title_rect.contains(pos)
        ):
            return
        if self._vol_spring.value > 0.45 and (self._vol_speaker_rect.contains(pos) or self._vol_bar_rect.contains(pos)):
            return
        # Double-click on glass body snaps back to top-center!
        self.snap_to_top_center()

    def wheelEvent(self, event):
        # Scroll wheel on the island adjusts master volume smoothly!
        delta = 0.04 if event.angleDelta().y() > 0 else -0.04
        self._vol_level, self._vol_muted = self._vol_ctrl.step_volume(delta)
        self._vol_show_until = time.monotonic() + 2.2
