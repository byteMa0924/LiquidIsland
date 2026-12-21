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
import random
import time
import urllib.parse
from datetime import datetime
from typing import Callable, Dict, Optional, Tuple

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
    GL_RGBA,
    GL_RGBA8,
    GL_SRC_ALPHA,
    GL_STATIC_DRAW,
    GL_TEXTURE0,
    GL_TEXTURE1,
    GL_TEXTURE_2D,
    GL_TEXTURE_MAG_FILTER,
    GL_TEXTURE_MIN_FILTER,
    GL_TEXTURE_WRAP_S,
    GL_TEXTURE_WRAP_T,
    GL_TRIANGLE_STRIP,
    GL_UNPACK_ROW_LENGTH,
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
    glPixelStorei,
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
    QCursor,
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
    set_window_capture_excluded,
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
uniform sampler2D uWaterTex; // real-time 2D shallow-water PDE field: (nx, ny, height, crestEnergy)
uniform vec2 uRes;          // canvas logical size (px)
uniform vec2 uPillSize;     // (width, height) in px
uniform float uPillTop;     // top y offset inside canvas (px)
uniform float uRadius;      // corner radius (px)
uniform float uTension;     // liquid surface tension fillet radius at top edge (px)
uniform float uLum;         // backdrop average luminance under pill [0..1]
uniform vec3 uAccent;       // subtle album art tint
uniform float uAccentAmt;   // 0 in idle, ~0.18 when playing
uniform vec2 uMouse;        // cursor position in canvas logical coords (px)
uniform float uMouseActive; // 0..1 smooth mouse hover intensity
uniform vec2 uDropPos;      // top-center snap droplet tip in canvas logical coords (px)
uniform float uDropAmt;     // 0..1 metaball two-droplet liquid fusion strength
uniform float uRipple;      // 0..1 post-merge subtle optical ripple & top-edge shimmer
uniform float uRefract;     // 0..1 user-tunable glass refraction intensity & reach (0=flat clear glass, 0.5=default, 1.0=full-body lens)
uniform float uTime;        // continuous elapsed seconds for live ocean wave simulation
uniform float uOceanMode;   // 0..1 smooth blend between Liquid Glass (0) and Real Physics Water (1)
uniform float uOceanTint;   // 0..1 water blue absorption tint (0=pure crystal clear water, 1=deep sapphire sea)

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

// Horizontal segment at y = yLine for top-bezel liquid meniscus
float sdTopBezelAt(vec2 p, float cx, float halfSpan, float yLine) {
    float dx = max(abs(p.x - cx) - halfSpan, 0.0);
    float dy = max(p.y - yLine, 0.0);
    return length(vec2(dx, dy)) - 0.9;
}

// Authentic hanging liquid teardrop SDF (bulbous circle tip + smooth surface-tension neck to ceiling)
float sdHangingDrop(vec2 p, vec2 tipCenter, float r, float ceilingY) {
    float dBall = length(p - tipCenter) - r;
    float dCeil = sdTopBezelAt(p, tipCenter.x, r * 1.45, ceilingY);
    return smin(dBall, dCeil, r * 1.35);
}

float mapSDF(vec2 p) {
    float cx = uRes.x * 0.5;
    vec2 center = vec2(cx, uPillTop + uPillSize.y * 0.5);
    float d = sdRoundBox(p - center, uPillSize * 0.5, uRadius);
    if (uTension > 0.2) {
        float dTop = sdTopBezelAt(p, cx, uPillSize.x * 0.5 + uTension * 0.65, 0.0);
        d = smin(d, dTop, uTension);
    }
    // Live two-droplet metaball coalescence when dragging near the top-center snap droplet!
    if (uDropAmt > 0.01) {
        float dropR = 7.0 + uDropAmt * 4.5;
        float ceilY = uDropPos.y - (13.0 + uDropAmt * 7.0);
        float dDrop = sdHangingDrop(p, uDropPos, dropR, ceilY);
        float fuseK = 10.0 + uDropAmt * 24.0;
        d = smin(d, dDrop, fuseK);
    }
    return d;
}

// Smooth optical refraction field SDF: corners are at least as round as the bezel depth
// (eliminates all 45-degree faceted "gemstone" corner ridges inside large cards — Glisse / liquid-glass optics!)
float mapFieldSDF(vec2 p, float fieldR) {
    float cx = uRes.x * 0.5;
    vec2 center = vec2(cx, uPillTop + uPillSize.y * 0.5);
    float d = sdRoundBox(p - center, uPillSize * 0.5, fieldR);
    if (uTension > 0.2) {
        float dTop = sdTopBezelAt(p, cx, uPillSize.x * 0.5 + uTension * 0.65, 0.0);
        d = smin(d, dTop, uTension);
    }
    if (uDropAmt > 0.01) {
        float dropR = 7.0 + uDropAmt * 4.5;
        float ceilY = uDropPos.y - (13.0 + uDropAmt * 7.0);
        float dDrop = sdHangingDrop(p, uDropPos, dropR, ceilY);
        float fuseK = 10.0 + uDropAmt * 24.0;
        d = smin(d, dDrop, fuseK);
    }
    return d;
}

vec2 calcGrad(vec2 p) {
    float e = 1.25;
    float gx = mapSDF(p + vec2(e, 0.0)) - mapSDF(p - vec2(e, 0.0));
    float gy = mapSDF(p + vec2(0.0, e)) - mapSDF(p - vec2(0.0, e));
    vec2 g = vec2(gx, gy);
    float len = length(g);
    return len > 0.0001 ? (g / len) : vec2(0.0, 1.0);
}

vec2 calcFieldGrad(vec2 p, float fieldR) {
    float e = 1.5;
    float gx = mapFieldSDF(p + vec2(e, 0.0), fieldR) - mapFieldSDF(p - vec2(e, 0.0), fieldR);
    float gy = mapFieldSDF(p + vec2(0.0, e), fieldR) - mapFieldSDF(p - vec2(0.0, e), fieldR);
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

// ---------- True Real-Time 2D Shallow-Water Physics Renderer (Crisp B-Spline Anti-Aliased Lookup) ----------
// 4-tap sub-texel bilinear box (C1 smooth quadratic B-spline) removes grid facets WITHOUT blockiness or blur!
vec4 sampleWaterSmooth(vec2 uv) {
    vec2 d = vec2(0.45) / vec2(84.0, 84.0);
    vec4 c1 = texture2D(uWaterTex, clamp(uv + vec2( d.x,  d.y), vec2(0.004), vec2(0.996)));
    vec4 c2 = texture2D(uWaterTex, clamp(uv + vec2(-d.x,  d.y), vec2(0.004), vec2(0.996)));
    vec4 c3 = texture2D(uWaterTex, clamp(uv + vec2( d.x, -d.y), vec2(0.004), vec2(0.996)));
    vec4 c4 = texture2D(uWaterTex, clamp(uv + vec2(-d.x, -d.y), vec2(0.004), vec2(0.996)));
    return (c1 + c2 + c3 + c4) * 0.25;
}

vec3 renderPhysicsWater(vec2 p, vec2 pillCenter, float distIn, float bezelW, float rf, float rippleRing, float topKiss) {
    // Map pixel inside the pill/card to [0..1] physics tank coordinates
    vec2 pillMin = pillCenter - uPillSize * 0.5;
    vec2 wuv = clamp((p - pillMin) / max(uPillSize, vec2(1.0)), vec2(0.004), vec2(0.996));
    vec4 ws = sampleWaterSmooth(wuv);

    // Unpack real physical surface slope (dh/dx, dh/dy), wave height, and wave-crest curvature energy
    vec2 slope = (ws.rg * 2.0 - 1.0) * 1.85;
    float waveH = (ws.b * 2.0 - 1.0);
    float crestCurv = ws.a;

    // 3D physical water normal (top-down view onto the live wave surface)
    vec3 N = normalize(vec3(-slope.x, -slope.y, 1.0));
    vec3 V = vec3(0.0, 0.0, 1.0);
    vec3 L = normalize(vec3(-0.42, -0.55, 0.72));
    vec3 H = normalize(L + V);

    // 1) Physical Snell refraction of the desktop directly through the live heightfield normal
    float refractScale = 16.0 + rf * 44.0;
    vec2 waterRefractPos = p - N.xy * refractScale;
    vec2 spread = N.xy * (refractScale * 0.12);
    vec3 underBg;
    underBg.r = sampleBackdrop(waterRefractPos + spread).r;
    underBg.g = sampleBackdrop(waterRefractPos).g;
    underBg.b = sampleBackdrop(waterRefractPos - spread).b;

    // 2) User-tunable water absorption tint: 0% = pure crystal-clear colorless water, 100% = deep ocean blue
    float tint = clamp(uOceanTint, 0.0, 1.0);
    float crestT = clamp(waveH * 0.65 + 0.45, 0.0, 1.0);
    vec3 deepSea = vec3(0.02, 0.16, 0.29);
    vec3 midSea  = vec3(0.05, 0.36, 0.50);
    vec3 shallowTurquoise = vec3(0.12, 0.64, 0.70);
    vec3 seaBody = mix(deepSea, midSea, smoothstep(0.0, 0.85, crestT));

    vec3 tintedBg = mix(underBg, underBg * vec3(0.76, 0.96, 1.05), tint);
    float bodyMix = tint * mix(0.66, 0.50, crestT);
    vec3 col = mix(tintedBg, seaBody, bodyMix);

    // 3) True physics-coupled caustics: driven purely by live wave curvature (zero canned animation!)
    float caust = clamp(crestCurv * 1.45, 0.0, 1.0);
    vec3 caustCol = mix(vec3(0.96, 0.99, 1.0), vec3(0.28, 0.78, 0.88), tint);
    col += caustCol * (caust * mix(0.16, 0.30, tint));

    // 4) Subsurface scattering glowing softly through raised physical wave crests
    float sss = pow(clamp(waveH * 0.85, 0.0, 1.0), 1.6) * (0.45 + 0.55 * max(dot(N, L), 0.0));
    col += shallowTurquoise * (sss * 0.44 * tint);

    // 5) Real Fresnel sky reflection & crisp specular glints strictly on real steep wave faces
    float NdotV = max(dot(N, V), 0.0);
    float fresnel = 0.03 + 0.97 * pow(1.0 - NdotV, 4.0);
    vec3 clearRefl = mix(vec3(0.84, 0.90, 0.96), vec3(1.0, 1.0, 1.0), clamp(N.y * -0.5 + 0.5, 0.0, 1.0));
    vec3 seaRefl   = mix(vec3(0.30, 0.60, 0.82), vec3(0.84, 0.94, 1.0), clamp(N.y * -0.5 + 0.5, 0.0, 1.0));
    col = mix(col, mix(clearRefl, seaRefl, tint), clamp(fresnel * mix(0.30, 0.52, tint), 0.0, 0.62));

    float NdotH = max(dot(N, H), 0.0);
    float sunGlint = pow(NdotH, 88.0) * mix(0.85, 1.25, tint) + pow(NdotH, 18.0) * mix(0.08, 0.16, tint);
    col += vec3(1.0, 0.99, 0.96) * sunGlint;

    // 6) Natural whitecap shimmer ONLY where actual physics waves pile high & steep (e.g. real wall collision!)
    float steep = length(slope);
    float physFoam = smoothstep(0.52, 1.35, max(waveH, 0.0) * 0.75 + steep * 0.55 + crestCurv * 0.45);
    col = mix(col, vec3(0.96, 0.99, 1.0), physFoam * mix(0.38, 0.55, tint));

    // Clean liquid glass vessel rim + subtle top-merge ripple shimmer
    float edgeRim = smoothstep(1.8, 0.0, distIn);
    float innerRim = clamp(1.0 - distIn / min(bezelW * 0.55, 22.0), 0.0, 1.0);
    vec3 rimCol = mix(vec3(0.96, 0.98, 1.0), vec3(0.72, 0.92, 1.0), tint);
    col += rimCol * (edgeRim * 0.30 + pow(innerRim, 3.0) * 0.12);
    col += vec3(0.88, 0.96, 1.0) * (rippleRing * 0.24 + topKiss * 0.34);
    return col;
}

void main() {
    // Convert vUv (y=0 bottom) to pixel coords (y=0 top)
    vec2 p = vec2(vUv.x * uRes.x, (1.0 - vUv.y) * uRes.y);
    float d = mapSDF(p);

    // Soft outer contact shadow for clear separation over bright webpages
    if (d > 0.9) {
        float sh = exp(-d * 0.24) * mix(0.28, 0.16, uLum);
        float topFade = mix(1.0, smoothstep(0.0, 5.0, p.y), smoothstep(0.0, 2.0, uTension));
        sh *= topFade;
        if (sh < 0.004) discard;
        gl_FragColor = vec4(0.0, 0.0, 0.02, sh);
        return;
    }

    float insideAlpha = smoothstep(0.9, -0.85, d);
    float distIn = max(-d, 0.0);

    // Seamless concentric rounded-rectangle optical refraction:
    // - Uses true rounded-rect SDF depth `distIn` so refraction bands shrink strictly parallel to the border
    // - Uses continuous aspect-matched `relNorm = (p - center) / halfSize` so there are ZERO 45° corner seams
    //   and ZERO circular fisheye distortion!
    // - 0%: 100% flat clear glass | 50%: crisp liquid rim | 100%: full edge-to-center rectangular refraction
    float minHalf = min(uPillSize.x, uPillSize.y) * 0.5;
    float rf = clamp(uRefract, 0.0, 1.0);

    vec2 pillCenter = vec2(uRes.x * 0.5, uPillTop + uPillSize.y * 0.5);
    vec2 grad = calcGrad(p);
    // Keep ridge-free `way` only for smooth specular highlights (never used to split refraction!)
    vec2 way = calcFieldGrad(p, minHalf);

    // Refraction reach shrinks inward parallel to the exact rounded-rect border (reaches center at 100%)
    float bezelW = max(14.0, minHalf * mix(0.32, 1.0, rf));
    float x = clamp(distIn / bezelW, 0.0, 1.0);
    float rimCurve = pow(1.0 - x, mix(2.7, 1.25, rf));

    vec2 rel = p - pillCenter;
    vec2 relNorm = rel / max(uPillSize * 0.5, vec2(1.0));
    float pullMax = (14.0 + smoothstep(20.0, 85.0, minHalf) * 14.0) * (rf * 1.9);
    vec2 refractOffset = relNorm * (pullMax * rimCurve);
    vec2 basePos = p - refractOffset;

    // Subtle post-merge optical water ripple radiating from top-center merge point
    float rippleRing = 0.0;
    float topKiss = 0.0;
    if (uRipple > 0.001 && uRipple < 0.999) {
        vec2 mergePt = vec2(uRes.x * 0.5, 4.0);
        vec2 mVec = p - mergePt;
        float mDist = length(mVec);
        float ease = 1.0 - pow(1.0 - uRipple, 2.2);
        float ringR = ease * (uPillSize.x * 0.62 + 32.0);
        float fade = (1.0 - uRipple) * (1.0 - uRipple);
        rippleRing = exp(-pow((mDist - ringR) / 14.0, 2.0)) * fade;
        vec2 mDir = mDist > 0.001 ? (mVec / mDist) : vec2(0.0, 1.0);
        basePos -= mDir * rippleRing * 4.2;

        float pulse = sin(min(1.0, uRipple * 1.35) * 3.14159) * (1.0 - uRipple);
        topKiss = exp(-p.y * 0.14) * exp(-abs(p.x - uRes.x * 0.5) * 0.011) * pulse;
    }

    // 5-tap continuous spectral dispersion along the seamless refraction offset (zero seams, zero at 0%!)
    vec2 spread = refractOffset * (0.14 * mix(0.85, 1.15, rf));
    vec3 glass;
    if (dot(spread, spread) >= 0.06) {
        vec3 s0 = sampleBackdrop(basePos + spread);
        vec3 s1 = sampleBackdrop(basePos + spread * 0.5);
        vec3 s2 = sampleBackdrop(basePos);
        vec3 s3 = sampleBackdrop(basePos - spread * 0.5);
        vec3 s4 = sampleBackdrop(basePos - spread);
        glass = vec3(
            s0.r * 0.38 + s1.r * 0.42 + s2.r * 0.20,
            s1.g * 0.22 + s2.g * 0.56 + s3.g * 0.22,
            s2.b * 0.20 + s3.b * 0.42 + s4.b * 0.38
        );
    } else {
        glass = sampleBackdrop(basePos);
    }

    // Pure water-droplet clarity (natural color — no gaudy gemstone over-saturation!)
    float glassLuma = dot(glass, vec3(0.299, 0.587, 0.114));
    glass = mix(vec3(glassLuma), glass, 1.06);

    // Water-droplet Fresnel rim & smooth studio speculars (using ridge-free `way` normal!)
    float rimEdge = clamp(1.0 - distIn / min(bezelW * 0.65, 26.0), 0.0, 1.0);
    float fresnel = pow(rimEdge, 3.2);
    vec2 lightDir = normalize(vec2(-0.55, -0.83));
    float specTop = pow(max(dot(-way, lightDir), 0.0), 2.8) * fresnel;
    float specBot = pow(max(dot(way, lightDir), 0.0), 3.2) * fresnel * 0.48;

    // Subtle mouse-following water sheen
    float mouseDist = length(p - uMouse);
    float mouseGlow = exp(-mouseDist * 0.016) * (fresnel * 0.48 + 0.03) * uMouseActive;

    // Crisp hairline water-droplet rim highlight
    float hairline = smoothstep(1.65, 0.0, distIn);

    // Ultra-clean transparent water veil (keeps pure clear droplet look + legible white/dark text)
    vec3 veilCol = mix(vec3(0.05, 0.07, 0.11), vec3(0.96, 0.98, 1.0), 0.36);
    glass = mix(glass, veilCol, mix(0.09, 0.05, uLum));

    // Faint album accent reflection only along outer water rim when playing
    glass += uAccent * (fresnel * 0.18 + 0.015) * uAccentAmt;

    // Final pure-white water speculars & post-merge ripple shimmer
    float rimStrength = mix(0.58, 0.44, uLum);
    glass += vec3(1.0) * (specTop * 0.62 + specBot * 0.34 + hairline * rimStrength * 0.50 + mouseGlow * 0.34);
    glass += vec3(0.84, 0.94, 1.0) * (rippleRing * 0.22 + topKiss * 0.32);

    // Smoothly blend into Real Physics Water when Ocean Mode is enabled!
    if (uOceanMode > 0.001) {
        vec3 waterCol = renderPhysicsWater(p, pillCenter, distIn, bezelW, rf, rippleRing, topKiss);
        glass = mix(glass, waterCol, clamp(uOceanMode, 0.0, 1.0));
    }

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


class WaterPoolSim:
    """Real-time 2D Shallow-Water Wave Equation (PDE) Physics Simulator.
    - 9-point isotropic Laplacian with reflective Neumann vessel boundaries (real wall bounces!)
    - Inertial sloshing body force from window drag acceleration (whole water body tilts, crashes & rebounds!)
    - Click impulses physically depress the surface and radiate reflective ripples
    - Gentle non-repeating wind puffs keep the pool organically alive at rest
    """

    def __init__(self, w: int = 84, h: int = 84):
        self.w = w
        self.h = h
        self.u = np.zeros((h, w), dtype=np.float32)       # surface height
        self.v = np.zeros((h, w), dtype=np.float32)       # vertical velocity
        self._rgba = np.zeros((h, w, 4), dtype=np.uint8)
        self._rgba[:, :, 0] = 128
        self._rgba[:, :, 1] = 128
        self._rgba[:, :, 2] = 128

        # Normalized [-1, 1] spatial coordinates for real inertial sloshing body force
        xs = np.linspace(-1.0, 1.0, w, dtype=np.float32)
        ys = np.linspace(-1.0, 1.0, h, dtype=np.float32)
        self._gx, self._gy = np.meshgrid(xs, ys)
        self._acc_dt = 0.0
        self._wind_timer = 0.05
        # Non-repeating random-walk states for continuous physical wave-tank swells along edges
        self._swell_ph1 = random.uniform(0.0, 6.28)
        self._swell_ph2 = random.uniform(0.0, 6.28)
        self._swell_amp1 = 0.16
        self._swell_amp2 = 0.12
        self._edge_y = np.linspace(0.0, 1.0, h, dtype=np.float32)
        self._edge_x = np.linspace(0.0, 1.0, w, dtype=np.float32)

    def poke(self, u_norm: float, v_norm: float, strength: float = -0.68, radius: float = 4.6):
        """Physically depress or lift the water surface with a smooth cosine bell (clean single expanding ring, zero pixelated ringing!)."""
        cx = max(2.0, min(self.w - 3.0, u_norm * (self.w - 1)))
        cy = max(2.0, min(self.h - 3.0, v_norm * (self.h - 1)))
        rad = max(3.2, float(radius))
        r_int = int(math.ceil(rad))
        x0 = max(0, int(cx) - r_int)
        x1 = min(self.w, int(cx) + r_int + 1)
        y0 = max(0, int(cy) - r_int)
        y1 = min(self.h, int(cy) + r_int + 1)
        yy, xx = np.mgrid[y0:y1, x0:x1]
        dist = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
        mask = dist < rad
        # Smooth Hann/cosine bell has zero sharp frequency tail -> radiates one clean ring instead of jagged concentric echoes!
        bell = np.where(mask, 0.5 * (1.0 + np.cos(math.pi * np.minimum(dist / rad, 1.0))), 0.0).astype(np.float32)
        self.v[y0:y1, x0:x1] += bell * strength

    def poke_organic(self, u_norm: float, v_norm: float, strength: float = -0.18, radius: float = 4.2):
        """Drop a smooth random organic shape (circle, tilted ellipse, or irregular organic splash) with clean single-ring bell."""
        cx = max(3.0, min(self.w - 4.0, u_norm * (self.w - 1)))
        cy = max(3.0, min(self.h - 4.0, v_norm * (self.h - 1)))
        rad = max(3.4, float(radius))
        # Randomly choose aspect stretch & organic lobing so ripples aren't all identical circles
        aspect = random.uniform(1.0, 2.3)
        angle = random.uniform(0.0, math.pi * 2.0)
        lobe2 = random.uniform(-0.22, 0.22)
        lobe3 = random.uniform(-0.16, 0.16)
        phase3 = random.uniform(0.0, math.pi * 2.0)

        max_r = rad * aspect * 1.3
        r_int = int(math.ceil(max_r))
        x0 = max(0, int(cx) - r_int)
        x1 = min(self.w, int(cx) + r_int + 1)
        y0 = max(0, int(cy) - r_int)
        y1 = min(self.h, int(cy) + r_int + 1)
        yy, xx = np.mgrid[y0:y1, x0:x1]
        dx = xx - cx
        dy = yy - cy
        ca, sa = math.cos(angle), math.sin(angle)
        xr = (dx * ca + dy * sa) / aspect
        yr = (-dx * sa + dy * ca)
        theta = np.arctan2(yr, xr)
        local_rad = rad * (1.0 + lobe2 * np.cos(2.0 * theta) + lobe3 * np.sin(3.0 * theta + phase3))
        dist = np.sqrt(xr * xr + yr * yr)
        norm_d = np.minimum(dist / np.maximum(local_rad, 2.5), 1.0)
        bell = np.where(norm_d < 1.0, 0.5 * (1.0 + np.cos(math.pi * norm_d)), 0.0).astype(np.float32)
        self.v[y0:y1, x0:x1] += bell * strength

    def step(self, dt: float, slosh_x: float = 0.0, slosh_y: float = 0.0, freq_pct: int = 50):
        """Advance PDE with fixed physical substeps so wave speed is frame-rate independent and always calm & weighted."""
        self._acc_dt = min(0.05, self._acc_dt + dt)
        fixed_dt = 1.0 / 90.0

        # User-tunable auto-ripple frequency (0% = calm mirror pool, 50% = current default, 100% = lively brisk ripples)
        if freq_pct > 0:
            rate = (float(freq_pct) / 50.0) ** 1.35
            self._wind_timer -= dt * rate
            if self._wind_timer <= 0.0:
                self._wind_timer = random.uniform(0.08, 0.16)
                rx = random.uniform(0.06, 0.94)
                ry = random.uniform(0.06, 0.94)
                self.poke_organic(rx, ry, strength=random.uniform(-0.18, 0.18), radius=random.uniform(3.4, 5.0))

        # Apply container inertial sloshing force across the entire water body
        if abs(slosh_x) > 1e-4 or abs(slosh_y) > 1e-4:
            tilt = (self._gx * slosh_x + self._gy * slosh_y)
            self.v += tilt * (dt * 2.8)

        c2 = 0.18
        damp = 0.9915
        while self._acc_dt >= fixed_dt:
            self._acc_dt -= fixed_dt
            p = np.pad(self.u, 1, mode="edge")
            lap = (
                0.20 * (p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:])
                + 0.05 * (p[:-2, :-2] + p[:-2, 2:] + p[2:, :-2] + p[2:, 2:])
                - self.u
            )
            self.v = (self.v + lap * c2) * damp
            self.u = np.clip(self.u + self.v, -1.6, 1.6)
            self.u -= float(self.u.mean()) * 0.02

    def pack_rgba(self) -> np.ndarray:
        """Pack live (slope_x, slope_y, height, crest_curvature) into RGBA8 for hardware GL_LINEAR sampling."""
        p = np.pad(self.u, 1, mode="edge")
        gx = (p[1:-1, 2:] - p[1:-1, :-2]) * 1.45
        gy = (p[2:, 1:-1] - p[:-2, 1:-1]) * 1.45
        # Positive curvature at wave peaks focuses sunlight into real physics-coupled caustics
        lap = (p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:] - 4.0 * self.u)
        curv = np.clip(-lap * 2.4, 0.0, 1.0)

        self._rgba[:, :, 0] = np.clip((gx * 0.5 + 0.5) * 255.0, 0.0, 255.0).astype(np.uint8)
        self._rgba[:, :, 1] = np.clip((gy * 0.5 + 0.5) * 255.0, 0.0, 255.0).astype(np.uint8)
        self._rgba[:, :, 2] = np.clip((self.u * 0.42 + 0.5) * 255.0, 0.0, 255.0).astype(np.uint8)
        self._rgba[:, :, 3] = np.clip(curv * 255.0, 0.0, 255.0).astype(np.uint8)
        return self._rgba


DROP_FRAGMENT_SHADER_SRC = """
#version 120
varying vec2 vUv;

uniform sampler2D uBackdrop;
uniform vec2 uRes;
uniform vec2 uTipPos;    // hanging droplet center (px)
uniform float uDropR;    // bulbous droplet radius (px)
uniform float uAlpha;    // overall fade-in/out [0..1]
uniform float uLum;

float smin(float a, float b, float k) {
    if (k <= 0.001) return min(a, b);
    float h = clamp(0.5 + 0.5 * (b - a) / k, 0.0, 1.0);
    return mix(b, a, h) - k * h * (1.0 - h);
}

float sdTopBezel(vec2 p, float cx, float halfSpan) {
    float dx = max(abs(p.x - cx) - halfSpan, 0.0);
    float dy = max(p.y, 0.0);
    return length(vec2(dx, dy)) - 0.8;
}

float mapDropSDF(vec2 p) {
    // True pendant water droplet hanging from top bezel (y = 0)
    float dBall = length(p - uTipPos) - uDropR;
    float dCeil = sdTopBezel(p, uTipPos.x, uDropR * 1.5);
    return smin(dBall, dCeil, uDropR * 1.4);
}

vec2 calcGrad(vec2 p) {
    float e = 1.1;
    vec2 g = vec2(
        mapDropSDF(p + vec2(e, 0.0)) - mapDropSDF(p - vec2(e, 0.0)),
        mapDropSDF(p + vec2(0.0, e)) - mapDropSDF(p - vec2(0.0, e))
    );
    float len = length(g);
    return len > 0.0001 ? (g / len) : vec2(0.0, 1.0);
}

vec3 sampleBackdrop(vec2 pxPos) {
    vec2 uv = clamp(pxPos / uRes, vec2(0.002), vec2(0.998));
    return texture2D(uBackdrop, uv).rgb;
}

void main() {
    if (uAlpha <= 0.01 || uDropR <= 0.5) discard;
    vec2 p = vec2(vUv.x * uRes.x, (1.0 - vUv.y) * uRes.y);
    float d = mapDropSDF(p);

    if (d > 0.9) {
        float sh = exp(-d * 0.28) * mix(0.26, 0.14, uLum) * smoothstep(0.0, 4.0, p.y) * uAlpha;
        if (sh < 0.004) discard;
        gl_FragColor = vec4(0.0, 0.0, 0.02, sh);
        return;
    }

    float insideAlpha = smoothstep(0.9, -0.85, d) * uAlpha;
    float distIn = max(-d, 0.0);
    float rimW = max(4.0, uDropR * 0.95);
    float edge = clamp(1.0 - distIn / rimW, 0.0, 1.0);
    vec2 grad = calcGrad(p);

    // Spherical droplet optical refraction + subtle RGB dispersion
    float lens = pow(edge, 2.0);
    vec2 shift = grad * lens * 8.5;
    vec3 col = vec3(
        sampleBackdrop(p - shift * 1.14).r,
        sampleBackdrop(p - shift).g,
        sampleBackdrop(p - shift * 0.86).b
    );

    float fresnel = pow(edge, 2.8);
    vec2 lightDir = normalize(vec2(-0.55, -0.83));
    float specTop = pow(max(dot(-grad, lightDir), 0.0), 2.4) * fresnel;
    float specBot = pow(max(dot(grad, lightDir), 0.0), 3.0) * fresnel * 0.65;
    float hairline = smoothstep(1.6, 0.0, distIn);

    vec3 veilCol = mix(vec3(0.08, 0.12, 0.20), vec3(0.95, 0.98, 1.0), 0.40);
    col = mix(col, veilCol, mix(0.12, 0.08, uLum));
    col += vec3(0.65, 0.88, 1.0) * (fresnel * 0.28 + 0.04);
    col += vec3(1.0) * (specTop * 0.72 + specBot * 0.45 + hairline * 0.45);

    gl_FragColor = vec4(clamp(col, 0.0, 1.0), insideAlpha);
}
"""


class TopSnapDropIndicator(QOpenGLWidget):
    """
    Authentic hanging Liquid Glass teardrop at top-center of the active monitor.
    Only appears when the dragged island approaches close to the top-center magnetic zone,
    leaning slightly toward the island before seamlessly handing off to two-droplet metaball fusion.
    """

    CANVAS_W = 140
    CANVAS_H = 68

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedSize(self.CANVAS_W, self.CANVAS_H)

        self._program = 0
        self._vbo = 0
        self._tex = 0
        self._water_tex = 0
        self._tex_w = 0
        self._tex_h = 0
        self._a_pos_loc = -1
        self._uniforms: Dict[str, int] = {}
        self._capturer = BackdropCapturer()

        self._r_spring = Spring(0.5, stiffness=260.0, damping=21.0)
        self._y_spring = Spring(2.0, stiffness=260.0, damping=21.0)
        self._x_spring = Spring(self.CANVAS_W * 0.5, stiffness=220.0, damping=22.0)
        self._alpha_spring = Spring(0.0, stiffness=240.0, damping=22.0)
        self._lum_smooth = 0.25
        self._active = False
        self._last_ts = time.monotonic()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_tick)

    def show_on_screen(self, screen, proximity: float, lean_x: float = 0.0, handoff_fade: float = 1.0):
        """Show hanging teardrop at top-center of `screen` with proximity [0..1] and subtle X lean."""
        if screen is None:
            return
        geo = screen.geometry()
        x = geo.x() + (geo.width() - self.CANVAS_W) // 2
        y = geo.y()
        if self.pos() != QPoint(x, y):
            self.move(x, y)

        p = max(0.0, min(1.0, proximity))
        self._active = True
        self._r_spring.target = 5.5 + p * 5.8
        self._y_spring.target = 10.0 + p * 14.0
        self._x_spring.target = self.CANVAS_W * 0.5 + max(-18.0, min(18.0, lean_x * 0.18))
        self._alpha_spring.target = max(0.0, min(1.0, (0.35 + p * 0.65) * handoff_fade))

        if not self.isVisible():
            self._last_ts = time.monotonic()
            self.show()
            exclude_window_from_capture(int(self.winId()))
        if not self._timer.isActive():
            self._timer.start(16)

    def dismiss(self):
        self._active = False
        self._r_spring.target = 0.5
        self._y_spring.target = 2.0
        self._x_spring.target = self.CANVAS_W * 0.5
        self._alpha_spring.target = 0.0
        if self.isVisible() and not self._timer.isActive():
            self._timer.start(16)

    def closeEvent(self, event):
        self._timer.stop()
        self._capturer.release()
        super().closeEvent(event)

    def _on_tick(self):
        now = time.monotonic()
        dt = min(now - self._last_ts, 0.05)
        self._last_ts = now
        self._r_spring.step(dt)
        self._y_spring.step(dt)
        self._x_spring.step(dt)
        self._alpha_spring.step(dt)

        if not self._active and self._alpha_spring.value <= 0.02:
            self._timer.stop()
            self._capturer.release()
            self.hide()
            return
        self.update()

    def initializeGL(self):
        glClearColor(0.0, 0.0, 0.0, 0.0)
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)

        vs = self._compile(VERTEX_SHADER_SRC, GL_VERTEX_SHADER)
        fs = self._compile(DROP_FRAGMENT_SHADER_SRC, GL_FRAGMENT_SHADER)
        self._program = glCreateProgram()
        glAttachShader(self._program, vs)
        glAttachShader(self._program, fs)
        glLinkProgram(self._program)
        if not glGetProgramiv(self._program, GL_LINK_STATUS):
            raise RuntimeError(glGetProgramInfoLog(self._program).decode())
        glDeleteShader(vs)
        glDeleteShader(fs)

        self._a_pos_loc = glGetAttribLocation(self._program, "aPos")
        for name in ("uBackdrop", "uRes", "uTipPos", "uDropR", "uAlpha", "uLum"):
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

    @staticmethod
    def _compile(src: str, stype: int) -> int:
        s = glCreateShader(stype)
        glShaderSource(s, src)
        glCompileShader(s)
        if not glGetShaderiv(s, GL_COMPILE_STATUS):
            raise RuntimeError(glGetShaderInfoLog(s).decode())
        return s

    def paintGL(self):
        win_rect = get_window_physical_rect(int(self.winId()))
        dpr = self.devicePixelRatioF()
        if win_rect is not None:
            phys_x, phys_y, phys_w, phys_h = win_rect
        else:
            phys_x = int(round(self.x() * dpr))
            phys_y = int(round(self.y() * dpr))
            phys_w = int(round(self.CANVAS_W * dpr))
            phys_h = int(round(self.CANVAS_H * dpr))

        bgra, lum = self._capturer.capture(phys_x, phys_y, phys_w, phys_h)
        self._lum_smooth += (lum - self._lum_smooth) * 0.2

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

        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        glUseProgram(self._program)

        glUniform1i(self._uniforms["uBackdrop"], 0)
        glUniform2f(self._uniforms["uRes"], float(self.CANVAS_W), float(self.CANVAS_H))
        glUniform2f(self._uniforms["uTipPos"], float(self._x_spring.value), float(self._y_spring.value))
        glUniform1f(self._uniforms["uDropR"], float(max(0.5, self._r_spring.value)))
        glUniform1f(self._uniforms["uAlpha"], float(max(0.0, min(1.0, self._alpha_spring.value))))
        glUniform1f(self._uniforms["uLum"], float(self._lum_smooth))

        glBindBuffer(GL_ARRAY_BUFFER, self._vbo)
        glEnableVertexAttribArray(self._a_pos_loc)
        glVertexAttribPointer(self._a_pos_loc, 2, GL_FLOAT, GL_FALSE, 0, ctypes.c_void_p(0))
        glDrawArrays(GL_TRIANGLE_STRIP, 0, 4)

        glUseProgram(0)
        glBindBuffer(GL_ARRAY_BUFFER, 0)
        glBindTexture(GL_TEXTURE_2D, 0)


class LiquidIslandWidget(QOpenGLWidget):
    CANVAS_W = 568
    CANVAS_H = 510

    def __init__(
        self,
        smtc: Optional[SMTCWorker] = None,
        vol_ctrl: Optional[VolumeController] = None,
        target_screen=None,
        lyric_font_size: int = 10,
        exp_size: Optional[Tuple[float, float]] = None,
        on_exp_size_changed: Optional[Callable[[float, float], None]] = None,
        target_fps: int = 120,
        capture_mode: bool = False,
        refraction_pct: int = 50,
        ocean_mode: bool = False,
        ocean_tint_pct: int = 0,
        ocean_freq_pct: int = 50,
    ):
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
        self._water_tex = 0
        self._tex_w = 0
        self._tex_h = 0
        self._a_pos_loc = -1
        self._uniforms: Dict[str, int] = {}

        # Services (supports sharing a single SMTCWorker + VolumeController across multiple monitors)
        self._capturer = BackdropCapturer()
        self._owns_smtc = smtc is None
        self._smtc = smtc if smtc is not None else SMTCWorker()
        self._vol_ctrl = vol_ctrl if vol_ctrl is not None else VolumeController()

        # Pre-cached fonts (avoids per-frame QFont allocations)
        self._font_clock = QFont("Segoe UI Variable Display", 11, QFont.Weight.DemiBold)
        self._font_clock.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.8)
        self._font_clock_sub = QFont("Microsoft YaHei UI", 9, QFont.Weight.Medium)
        self._font_title = QFont("Microsoft YaHei UI", 11, QFont.Weight.Bold)
        self._font_artist = QFont("Microsoft YaHei UI", 9, QFont.Weight.Normal)
        self._font_time = QFont("Cascadia Mono", 8)
        self._font_vol = QFont("Segoe UI Variable Display", 9, QFont.Weight.DemiBold)
        self._lyric_font_size = 10
        self._font_lyric_pill = QFont("Microsoft YaHei UI", 10, QFont.Weight.DemiBold)
        self._font_lyric_cur = QFont("Microsoft YaHei UI", 9, QFont.Weight.DemiBold)
        self._font_lyric_nxt = QFont("Microsoft YaHei UI", 8, QFont.Weight.Normal)
        self.set_lyric_font_size(lyric_font_size)

        # State & Springs
        self._w_spring = Spring(110.0, stiffness=260.0, damping=25.0)
        self._h_spring = Spring(31.0, stiffness=260.0, damping=25.0)
        self._top_spring = Spring(0.0, stiffness=240.0, damping=24.0)
        self._r_spring = Spring(15.5, stiffness=260.0, damping=25.0)
        self._tension_spring = Spring(13.5, stiffness=220.0, damping=23.0)

        # UI layer blend springs for silky cross-fade
        self._expand_spring = Spring(0.0, stiffness=230.0, damping=24.0)
        self._vol_spring = Spring(0.0, stiffness=280.0, damping=26.0)
        self._media_spring = Spring(0.0, stiffness=250.0, damping=25.0)
        self._idle_hover_spring = Spring(0.0, stiffness=240.0, damping=24.0)
        self._mouse_active_spring = Spring(0.0, stiffness=180.0, damping=22.0)

        self._lum_smooth = 0.25

        # Media & Cover Cache (pre-rounded QPixmaps keyed by (size, radius))
        self._media = MediaState()
        self._cover_key = ("", "")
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

        # Docking, Multi-Monitor & Free Dragging state
        self._docked = True
        self._target_screen_name: Optional[str] = target_screen.name() if target_screen is not None else None
        self._snap_indicator = TopSnapDropIndicator()
        self._drag_pending = False
        self._dragging = False
        self._drag_was_expanded = False
        self._press_on_jump_target = False
        self._press_on_poster_stage = False
        self._drag_press_global = QPoint()
        self._drag_win_start = QPoint()

        # Two-droplet metaball fusion + smooth magnetic glide + post-merge ripple state
        self._drop_pos = QPointF(self.CANVAS_W * 0.5, 10.0)
        self._drop_amt_spring = Spring(0.0, stiffness=240.0, damping=22.0)
        self._merge_ripple_t = 1.0  # 1.0 = idle; resets to 0.0 on merge to play 0.68s ripple
        self._snap_pending = False
        self._snap_target_pos = QPoint()
        self._snap_target_screen = None
        self._snap_gliding = False
        self._glide_x = Spring(0.0, stiffness=210.0, damping=21.0)
        self._glide_y = Spring(0.0, stiffness=210.0, damping=21.0)

        # Scrubbing state (progress bar & volume bar)
        self._scrubbing_prog = False
        self._scrub_frac = 0.0
        self._last_seek_send_ts = 0.0
        self._scrubbing_vol = False

        # Stepless 4-corner card resize state
        self._custom_exp_w: Optional[float] = float(exp_size[0]) if exp_size else None
        self._custom_exp_h: Optional[float] = float(exp_size[1]) if exp_size else None
        self._on_exp_size_changed = on_exp_size_changed
        self._resizing_corner = ""
        self._hover_corner = ""
        self._resize_press_pos = QPointF()
        self._resize_start_w = 418.0
        self._resize_start_h = 164.0
        self._resize_orig_custom_w: Optional[float] = None
        self._resize_orig_custom_h: Optional[float] = None
        self._resize_squeeze: float = 0.0

        # Click-to-expand, click-outside-to-collapse & pin-to-stay-expanded state
        self._expanded = False
        self._pinned = False
        self._near_pin_zone = False
        self._pin_vis_spring = Spring(0.0, stiffness=220.0, damping=24.0)
        self._poster_lyrics_mode = False
        self._poster_lyrics_spring = Spring(0.0, stiffness=210.0, damping=24.0)
        self._poster_lrc_scroll_spring = Spring(0.0, stiffness=135.0, damping=20.0)
        self._last_poster_track_key = ""
        self._idle_expanded = False
        self._press_to_expand = False
        self._prev_mouse_btn_down = False

        # Hover & Mouse state
        self._hovered = False
        self._mouse_pos = QPointF(self.CANVAS_W * 0.5, 20.0)
        self._hover_btn = ""
        self._hover_prog = False
        self._hover_jump = False
        self._hover_stage = False
        self._hover_vol_speaker = False

        # Fullscreen & Mask tracking
        self._fullscreen_hidden = False
        self._capture_mode = bool(capture_mode)
        self._capture_freeze_pending = bool(capture_mode)
        self._refraction_pct = max(0, min(100, int(refraction_pct)))
        self._ocean_mode = bool(ocean_mode)
        self._ocean_tint_pct = max(0, min(100, int(ocean_tint_pct)))
        self._ocean_freq_pct = max(0, min(100, int(ocean_freq_pct)))
        self._ocean_spring = Spring(1.0 if self._ocean_mode else 0.0, stiffness=120.0, damping=20.0)
        self._shader_start_ts = time.monotonic()
        self._water_sim = WaterPoolSim(84, 84)
        self._last_win_pos = QPoint(self.x(), self.y())
        self._prev_drag_vx = 0.0
        self._prev_drag_vy = 0.0
        self._last_frame_ts = time.monotonic()
        self._last_mask_rect = (0, 0, 0, 0)

        # Interactive hitboxes (updated each paint)
        self._btn_prev = QRectF()
        self._btn_play = QRectF()
        self._btn_next = QRectF()
        self._btn_pin = QRectF()
        self._prog_rect = QRectF()
        self._cover_rect = QRectF()
        self._poster_stage_rect = QRectF()
        self._title_rect = QRectF()
        self._vol_speaker_rect = QRectF()
        self._vol_bar_rect = QRectF()
        self._card_vol_speaker_rect = QRectF()
        self._card_vol_bar_rect = QRectF()

        # Position centered at top of primary screen & watch screen geometry changes
        self.snap_to_top_center()
        app = QGuiApplication.instance()
        if app:
            app.screenAdded.connect(self._on_screen_changed)
            app.screenRemoved.connect(self._on_screen_changed)
            for sc in app.screens():
                sc.geometryChanged.connect(self._on_screen_changed)

        # Adaptive animation timer (30fps when completely static idle; 60fps or 120fps PreciseTimer when active!)
        self._target_fps = 120 if int(target_fps) >= 90 else 60
        self._timer_is_high_fps = True
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start(8 if self._target_fps >= 90 else 16)

        # Check fullscreen & volume changes periodically
        self._fs_timer = QTimer(self)
        self._fs_timer.timeout.connect(self._check_system_state)
        self._fs_timer.start(180)

    def set_target_fps(self, fps: int):
        """Switch active animation refresh rate between 60 FPS and 120 FPS (static idle stays 30 FPS)."""
        self._target_fps = 120 if int(fps) >= 90 else 60
        if self._timer.isActive() and self._timer_is_high_fps:
            self._timer.setTimerType(Qt.TimerType.PreciseTimer)
            self._timer.setInterval(8 if self._target_fps >= 90 else 16)

    def set_refraction_pct(self, pct: int):
        """Adjust glass refraction strength & inward reach (0 = flat clear glass, 50 = default, 100 = full-body lens)."""
        self._refraction_pct = max(0, min(100, int(pct)))
        self._wake_high_fps()
        self.update()

    def set_ocean_mode(self, enabled: bool):
        """Toggle between Liquid Glass and Top-Down Real-Time Ocean Surface shader mode."""
        self._ocean_mode = bool(enabled)
        self._ocean_spring.target = 1.0 if self._ocean_mode else 0.0
        self._wake_high_fps()
        self.update()

    def set_ocean_tint_pct(self, pct: int):
        """Adjust ocean blue tint (0 = pure colorless transparent flowing water, 100 = deep sapphire sea)."""
        self._ocean_tint_pct = max(0, min(100, int(pct)))
        self._wake_high_fps()
        self.update()

    def set_ocean_freq_pct(self, pct: int):
        """Adjust auto-ripple frequency (0 = completely calm until clicked/dragged, 50 = default, 100 = lively ripples)."""
        self._ocean_freq_pct = max(0, min(100, int(pct)))
        self._wake_high_fps()
        self.update()

    def set_capture_mode(self, enabled: bool):
        """Toggle screenshot/recording mode: freezes a clean full-canvas backdrop, disables WDA_EXCLUDEFROMCAPTURE & fullscreen auto-hide."""
        enabled = bool(enabled)
        if enabled == self._capture_mode:
            return
        self._capture_mode = enabled
        if enabled:
            self._fullscreen_hidden = False
            self._capture_freeze_pending = True
            # Keep excluded for 1 frame so paintGL grabs a clean full-canvas backdrop before exposing the window
            set_window_capture_excluded(int(self.winId()), True)
            if not self.isVisible():
                self.show()
            self.raise_()
        else:
            self._capture_freeze_pending = False
            set_window_capture_excluded(int(self.winId()), True)
        self._wake_high_fps()
        self.update()

    def _sync_timer_fps(self, want_high_fps: bool):
        if want_high_fps:
            interval = 8 if self._target_fps >= 90 else 16
            if not self._timer_is_high_fps or self._timer.interval() != interval:
                self._timer_is_high_fps = True
                self._timer.setTimerType(Qt.TimerType.PreciseTimer)
                self._timer.setInterval(interval)
        else:
            if self._timer_is_high_fps or self._timer.interval() != 33:
                self._timer_is_high_fps = False
                self._timer.setTimerType(Qt.TimerType.CoarseTimer)
                self._timer.setInterval(33)

    def _wake_high_fps(self):
        if self._timer.isActive() and not self._timer_is_high_fps:
            self._sync_timer_fps(True)

    def set_expanded_size(self, w: Optional[float], h: Optional[float]):
        """Set custom stepless expanded card size (None resets to default compact card)."""
        if w is None or h is None:
            self._custom_exp_w = None
            self._custom_exp_h = None
        else:
            self._custom_exp_w = max(300.0, min(480.0, float(w)))
            self._custom_exp_h = max(156.0, min(440.0, float(h)))
        self.update()

    def set_lyric_font_size(self, size_pt: int):
        """Scale ALL UI fonts proportionally (8..16pt) across clock, date, title, artist, album, lyrics & volume."""
        sz = max(8, min(16, int(size_pt)))
        self._lyric_font_size = sz
        self._font_clock = QFont("Segoe UI Variable Display", sz + 1, QFont.Weight.DemiBold)
        self._font_clock.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.8)
        self._font_clock_sub = QFont("Microsoft YaHei UI", max(8, sz - 1), QFont.Weight.Medium)
        self._font_lyric_pill = QFont("Microsoft YaHei UI", sz, QFont.Weight.DemiBold)
        self._font_title = QFont("Microsoft YaHei UI", sz + 1, QFont.Weight.Bold)
        self._font_artist = QFont("Microsoft YaHei UI", max(8, sz - 1), QFont.Weight.Normal)
        self._font_lyric_cur = QFont("Microsoft YaHei UI", max(8, sz - 1), QFont.Weight.DemiBold)
        self._font_lyric_nxt = QFont("Microsoft YaHei UI", max(7, sz - 2), QFont.Weight.Normal)
        self._font_time = QFont("Cascadia Mono", max(7, sz - 2))
        self._font_vol = QFont("Segoe UI Variable Display", max(8, sz - 1), QFont.Weight.DemiBold)
        self.update()

    def _find_target_screen(self):
        screens = QGuiApplication.screens()
        if self._target_screen_name:
            for sc in screens:
                if sc.name() == self._target_screen_name:
                    return sc
        return self.screen() or QGuiApplication.primaryScreen()

    def current_screen_name(self) -> str:
        sc = self._find_target_screen()
        return sc.name() if sc else ""

    def move_to_screen(self, screen):
        """Explicitly switch and dock the island onto the chosen monitor."""
        if screen is None:
            return
        self._target_screen_name = screen.name()
        self.snap_to_top_center(screen)
        if not self.isVisible():
            self.show()

    def _on_screen_changed(self, *_args):
        if self._docked:
            self.snap_to_top_center(self._find_target_screen())

    def _trigger_merge_ripple(self):
        """Play subtle optical ripple + top-seam shimmer + gentle elastic settle on dock."""
        self._merge_ripple_t = 0.0
        self._w_spring.vel += 120.0
        self._h_spring.vel -= 42.0

    def reveal_attention(self):
        """Bring the existing island to front with a gentle elastic ripple when re-launched."""
        self._fullscreen_hidden = False
        if not self.isVisible():
            self.show()
        self.raise_()
        self._wake_high_fps()
        self._trigger_merge_ripple()

    def snap_to_top_center(self, screen=None, with_ripple: bool = False):
        """Dock the island cleanly at top-center of the given (or chosen/current/primary) monitor."""
        sc = screen or self._find_target_screen()
        if sc:
            self._target_screen_name = sc.name()
            geo = sc.geometry()
            x = geo.x() + (geo.width() - self.CANVAS_W) // 2
            y = geo.y()
            self._docked = True
            self.move(x, y)
            if with_ripple:
                self._trigger_merge_ripple()

    def showEvent(self, event):
        super().showEvent(event)
        if self._docked:
            self.snap_to_top_center(self._find_target_screen())
        # Exclude our window from BitBlt desktop capture so refraction is 100% live & loop-free!
        # In capture mode, keep excluded for the first frame to grab a clean full backdrop, then paintGL exposes it.
        set_window_capture_excluded(int(self.winId()), True)
        if self._capture_mode:
            self._capture_freeze_pending = True
        if not self._timer.isActive():
            self._last_frame_ts = time.monotonic()
            self._timer_is_high_fps = True
            self._timer.setTimerType(Qt.TimerType.PreciseTimer)
            self._timer.start(8 if self._target_fps >= 90 else 16)
        if not self._fs_timer.isActive():
            self._fs_timer.start(180)

    def hideEvent(self, event):
        self._snap_indicator.dismiss()
        if not self._fullscreen_hidden:
            self._timer.stop()
            self._fs_timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event):
        self._timer.stop()
        self._fs_timer.stop()
        self._snap_indicator.close()
        if self._owns_smtc:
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
            "uBackdrop", "uWaterTex", "uRes", "uPillSize", "uPillTop", "uRadius",
            "uTension", "uLum", "uAccent", "uAccentAmt", "uMouse", "uMouseActive",
            "uDropPos", "uDropAmt", "uRipple", "uRefract",
            "uTime", "uOceanMode", "uOceanTint",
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

        self._water_tex = glGenTextures(1)
        glBindTexture(GL_TEXTURE_2D, self._water_tex)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
        init_rgba = self._water_sim.pack_rgba()
        glTexImage2D(
            GL_TEXTURE_2D, 0, GL_RGBA8, self._water_sim.w, self._water_sim.h, 0,
            GL_RGBA, GL_UNSIGNED_BYTE, init_rgba
        )

    def _compile_shader(self, src: str, stype: int) -> int:
        s = glCreateShader(stype)
        glShaderSource(s, src)
        glCompileShader(s)
        if not glGetShaderiv(s, GL_COMPILE_STATUS):
            raise RuntimeError(glGetShaderInfoLog(s).decode())
        return s

    # ================= STATE & TICK =================
    def _check_system_state(self):
        # 1. Fullscreen auto-hide on the monitor containing the island (paused in screenshot/recording mode)
        screen = self.screen() or QGuiApplication.primaryScreen()
        if self._capture_mode:
            if self._fullscreen_hidden:
                self._fullscreen_hidden = False
                self.show()
        elif screen and not self._dragging:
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
                    set_window_capture_excluded(int(self.winId()), True)

        # 2. Detect external volume key changes (ignore while user is dragging volume bar)
        if not self._scrubbing_vol:
            vol, muted = self._vol_ctrl.get_volume()
            if abs(vol - self._vol_level) > 0.008 or muted != self._vol_muted:
                self._vol_level = vol
                self._vol_muted = muted
                self._vol_show_until = time.monotonic() + 2.2

    def _update_cover_cache(self, media: MediaState):
        cache_key = (media.track_key, media.thumbnail_sig)
        if cache_key == self._cover_key:
            return
        self._cover_key = cache_key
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
        # Quantize large cover sizes slightly during stepless resize to keep cache tiny & fast
        q_size = size if size <= 72 else max(72, int(round(size / 4.0) * 4))
        key = (q_size, int(round(radius * 10)))
        cached = self._cover_rounded_cache.get(key)
        if cached is not None:
            return cached
        if len(self._cover_rounded_cache) > 10:
            self._cover_rounded_cache.clear()

        dpr = 2
        px = q_size * dpr
        out = QPixmap(px, px)
        out.fill(Qt.GlobalColor.transparent)
        out.setDevicePixelRatio(dpr)

        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = QRectF(0, 0, q_size, q_size)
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

        # Collapse expanded media card when user clicks anywhere OUTSIDE it (unless pinned)
        if not self._media.active:
            self._expanded = False
            self._pinned = False
        if self._expanded:
            l_down = bool(ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000)
            r_down = bool(ctypes.windll.user32.GetAsyncKeyState(0x02) & 0x8000)
            btn_down = l_down or r_down
            if btn_down and not self._prev_mouse_btn_down and not self._pinned:
                if not self._dragging and not self._resizing_corner and not self._scrubbing_prog and not self._scrubbing_vol:
                    gpos = QCursor.pos()
                    pill_now = self._pill_rect().adjusted(-10, -10, 10, 10)
                    top_left = self.mapToGlobal(pill_now.topLeft().toPoint())
                    bot_right = self.mapToGlobal(pill_now.bottomRight().toPoint())
                    inside_card = (
                        top_left.x() <= gpos.x() <= bot_right.x()
                        and top_left.y() <= gpos.y() <= bot_right.y()
                    )
                    if not inside_card:
                        self._expanded = False
                        self._pinned = False
            self._prev_mouse_btn_down = btn_down
        else:
            self._prev_mouse_btn_down = False
            self._pinned = False

        # Determine active target mode (strictly click-to-expand, NEVER hover-to-expand!)
        vol_active = (now < self._vol_show_until or self._scrubbing_vol) and not (self._expanded and self._media.active)
        has_media_playing = self._media.active and self._media.is_playing
        want_expand = self._expanded and self._media.active

        # Smooth magnetic spring glide into top-center after releasing inside the fusion zone
        if self._snap_gliding:
            gx = self._glide_x.step(dt)
            gy = self._glide_y.step(dt)
            self.move(int(round(gx)), int(round(gy)))
            dist_left = math.hypot(gx - self._glide_x.target, gy - self._glide_y.target)
            if dist_left < 1.2 and abs(self._glide_x.vel) < 8.0 and abs(self._glide_y.vel) < 8.0:
                self.move(self._snap_target_pos)
                self._snap_gliding = False
                self._docked = True
                self._drop_amt_spring.target = 0.0
                self._snap_indicator.dismiss()
                self._trigger_merge_ripple()

        if self._merge_ripple_t < 1.0:
            self._merge_ripple_t = min(1.0, self._merge_ripple_t + dt / 0.68)

        # Advance real 2D shallow-water PDE physics simulation using true window velocity & acceleration!
        cur_wpos = self.pos()
        if dt > 0.001:
            vx = (cur_wpos.x() - self._last_win_pos.x()) / max(dt, 0.006)
            vy = (cur_wpos.y() - self._last_win_pos.y()) / max(dt, 0.006)
            self._last_win_pos = cur_wpos
            # Smooth instantaneous velocity slightly to avoid discrete pixel-step spikes
            svx = self._prev_drag_vx * 0.55 + vx * 0.45
            svy = self._prev_drag_vy * 0.55 + vy * 0.45
            ax = (svx - self._prev_drag_vx) / max(dt, 0.012)
            ay = (svy - self._prev_drag_vy) / max(dt, 0.012)
            self._prev_drag_vx = svx
            self._prev_drag_vy = svy
            if self._ocean_mode or self._ocean_spring.value > 0.01:
                slosh_fx = max(-0.45, min(0.45, -ax / 5200.0))
                slosh_fy = max(-0.45, min(0.45, -ay / 5200.0))
                self._water_sim.step(dt, slosh_fx, slosh_fy, freq_pct=self._ocean_freq_pct)

        float_top = 0.0 if self._docked else 34.0

        font_delta = max(0, self._lyric_font_size - 10)

        if vol_active and not (want_expand and not self._scrubbing_vol):
            # Mode 4: Volume Liquid Pill (scales gently with global UI font size)
            vh = 38.0 + font_delta * 1.5
            self._w_spring.target = 252.0 + font_delta * 8.0
            self._h_spring.target = vh
            self._top_spring.target = float_top
            self._r_spring.target = vh * 0.5
            self._tension_spring.target = 14.0 if self._docked else 0.0
            self._expand_spring.target = 0.0
            self._vol_spring.target = 1.0
            self._media_spring.target = 0.0
            self._idle_hover_spring.target = 0.0
        elif want_expand:
            # Mode 3: Expanded Media Glass Card — detaches cleanly into a 4-corner rounded floating card!
            extra_h = font_delta * 8.5
            default_w = min(480.0, 418.0 + font_delta * 12.0)
            default_h = min(230.0, 164.0 + extra_h)
            target_w = self._custom_exp_w if self._custom_exp_w is not None else default_w
            target_h = self._custom_exp_h if self._custom_exp_h is not None else default_h
            sq = self._resize_squeeze if self._resizing_corner else 0.0
            if sq > 0.0:
                # Rubber-band liquid squeeze preview as user drags past min height toward pill collapse
                target_w = max(280.0, target_w - sq * 26.0)
                target_h = max(96.0, target_h - sq * 48.0)
                base_r = 28.0
                target_r = base_r + (target_h * 0.5 - base_r) * (sq * 0.72)
                self._top_spring.target = (8.0 * (1.0 - sq * 0.75)) if self._docked else 34.0
                self._tension_spring.target = (10.0 * sq) if self._docked else 0.0
                self._expand_spring.target = 1.0 - sq * 0.58
                self._media_spring.target = (sq * 0.35) if has_media_playing else 0.0
            else:
                target_r = 28.0 if target_h < 250.0 else 32.0
                self._top_spring.target = 8.0 if self._docked else 34.0
                self._tension_spring.target = 0.0
                self._expand_spring.target = 1.0
                self._media_spring.target = 0.0
            self._w_spring.target = target_w
            self._h_spring.target = target_h
            self._r_spring.target = target_r
            self._vol_spring.target = 0.0
            self._idle_hover_spring.target = 0.0
        elif has_media_playing:
            # Mode 2: Playing Collapsed (Cover + Synced Scrolling Lyrics + Equalizer)
            extra_pill_h = max(0, self._lyric_font_size - 11) * 2.5
            extra_pill_w = font_delta * 16.0
            ph = 38.0 + extra_pill_h
            self._w_spring.target = min(468.0, 348.0 + extra_pill_w)
            self._h_spring.target = ph
            self._top_spring.target = float_top
            self._r_spring.target = ph * 0.5
            self._tension_spring.target = 14.5 if self._docked else 0.0
            self._expand_spring.target = 0.0
            self._vol_spring.target = 0.0
            self._media_spring.target = 1.0
            self._idle_hover_spring.target = 0.0
        else:
            # Mode 1: Idle Liquid Glass Clock Pill (hover expands to show date/weekday; scales with UI font size)
            idle_hov = self._hovered or self._dragging
            ih = (36.0 + font_delta * 2.2) if idle_hov else (31.0 + font_delta * 2.2)
            iw = (176.0 + font_delta * 15.0) if idle_hov else (110.0 + font_delta * 8.0)
            self._w_spring.target = iw
            self._h_spring.target = ih
            self._top_spring.target = float_top
            self._r_spring.target = ih * 0.5
            self._tension_spring.target = 13.5 if self._docked else 0.0
            self._expand_spring.target = 0.0
            self._vol_spring.target = 0.0
            self._media_spring.target = 0.0
            self._idle_hover_spring.target = 1.0 if idle_hov else 0.0

        self._mouse_active_spring.target = 1.0 if (self._hovered or self._dragging) else 0.0
        self._vol_display_spring.target = 0.0 if self._vol_muted else self._vol_level
        self._pin_vis_spring.target = (
            1.0
            if (want_expand and self._hovered and self._near_pin_zone and not self._dragging and not self._resizing_corner)
            else 0.0
        )
        self._poster_lyrics_spring.target = 1.0 if (want_expand and self._poster_lyrics_mode) else 0.0
        target_lrc_idx = float(max(0, self._media.lyric_index))
        if self._media.track_key != self._last_poster_track_key:
            self._last_poster_track_key = self._media.track_key
            self._poster_lrc_scroll_spring.value = target_lrc_idx
            self._poster_lrc_scroll_spring.target = target_lrc_idx
            self._poster_lrc_scroll_spring.vel = 0.0
        else:
            self._poster_lrc_scroll_spring.target = target_lrc_idx

        springs = (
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
            self._drop_amt_spring,
            self._pin_vis_spring,
            self._poster_lyrics_spring,
            self._poster_lrc_scroll_spring,
            self._ocean_spring,
        )
        any_spring_moving = False
        for sp in springs:
            sp.step(dt)
            if abs(sp.value - sp.target) > 0.03 or abs(sp.vel) > 0.03:
                any_spring_moving = True

        # Zero-compromise adaptive refresh rate: 60/120fps whenever anything moves/plays/interacts (or live ocean waves), 30fps static idle
        need_high_fps = (
            self._ocean_mode
            or has_media_playing
            or want_expand
            or vol_active
            or self._hovered
            or self._dragging
            or bool(self._resizing_corner)
            or self._scrubbing_prog
            or self._scrubbing_vol
            or self._snap_gliding
            or self._merge_ripple_t < 1.0
            or any_spring_moving
        )
        self._sync_timer_fps(need_high_fps)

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
        # Keep top of canvas unmasked while two-droplet metaball bridge is active!
        my = 0 if (self._docked or self._drop_amt_spring.value > 0.02) else max(0, int(pill.top() - 16))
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

        # Compute active bounding sub-rect around pill (+48px margin for refraction pull, shadow & top drop)
        pill = self._pill_rect()
        sx = phys_w / float(self.CANVAS_W)
        sy = phys_h / float(self.CANVAS_H)

        glViewport(0, 0, phys_w, phys_h)
        glClearColor(0.0, 0.0, 0.0, 0.0)
        glClear(GL_COLOR_BUFFER_BIT)

        glActiveTexture(GL_TEXTURE0)
        glBindTexture(GL_TEXTURE_2D, self._tex)

        if self._capture_mode and not self._capture_freeze_pending and self._tex_w > 0 and self._tex_h > 0:
            # Frozen clean backdrop in screenshot/recording mode — skip BitBlt to prevent feedback loop
            pass
        elif self._capture_freeze_pending or phys_w != self._tex_w or phys_h != self._tex_h:
            # First frame, DPI change, or entering screenshot mode: full clean capture & texture allocation
            lum_rect = (
                int(pill.left() * sx),
                int(pill.top() * sy),
                max(4, int(pill.width() * sx)),
                max(4, int(pill.height() * sy)),
            )
            bgra, lum = self._capturer.capture(phys_x, phys_y, phys_w, phys_h, lum_rect=lum_rect)
            self._lum_smooth += (lum - self._lum_smooth) * 0.14
            self._tex_w, self._tex_h = phys_w, phys_h
            glPixelStorei(GL_UNPACK_ROW_LENGTH, self._capturer.stride_pixels)
            glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, phys_w, phys_h, 0, GL_BGRA, GL_UNSIGNED_BYTE, bgra)
            glPixelStorei(GL_UNPACK_ROW_LENGTH, 0)
            if self._capture_freeze_pending:
                self._capture_freeze_pending = False
                set_window_capture_excluded(int(self.winId()), False)
        else:
            # Sub-rect BitBlt + partial glTexSubImage2D: 100% pixel-identical, ~85% less bandwidth in idle/collapsed!
            pad = 48.0 + (self._refraction_pct / 100.0) * 28.0
            sub_x0 = max(0, int(math.floor((pill.left() - pad) * sx)))
            sub_y0 = 0 if (self._docked or self._drop_amt_spring.value > 0.02) else max(0, int(math.floor((pill.top() - pad) * sy)))
            sub_x1 = min(phys_w, int(math.ceil((pill.right() + pad) * sx)))
            sub_y1 = min(phys_h, int(math.ceil((pill.bottom() + pad) * sy)))
            sub_w = max(4, sub_x1 - sub_x0)
            sub_h = max(4, sub_y1 - sub_y0)

            lum_rect = (
                max(0, int(pill.left() * sx) - sub_x0),
                max(0, int(pill.top() * sy) - sub_y0),
                max(4, int(pill.width() * sx)),
                max(4, int(pill.height() * sy)),
            )
            bgra, lum = self._capturer.capture(phys_x + sub_x0, phys_y + sub_y0, sub_w, sub_h, lum_rect=lum_rect)
            self._lum_smooth += (lum - self._lum_smooth) * 0.14
            glPixelStorei(GL_UNPACK_ROW_LENGTH, self._capturer.stride_pixels)
            glTexSubImage2D(GL_TEXTURE_2D, 0, sub_x0, sub_y0, sub_w, sub_h, GL_BGRA, GL_UNSIGNED_BYTE, bgra)
            glPixelStorei(GL_UNPACK_ROW_LENGTH, 0)

        # Upload live 2D shallow-water PDE heightfield to GL_TEXTURE1 when Physics Water mode is active
        if self._ocean_spring.value > 0.001 and self._water_tex:
            glActiveTexture(GL_TEXTURE1)
            glBindTexture(GL_TEXTURE_2D, self._water_tex)
            water_rgba = self._water_sim.pack_rgba()
            glTexSubImage2D(
                GL_TEXTURE_2D, 0, 0, 0, self._water_sim.w, self._water_sim.h,
                GL_RGBA, GL_UNSIGNED_BYTE, water_rgba
            )
            glActiveTexture(GL_TEXTURE0)

        # 3. Render True Optical Liquid Glass / Real Physics Water Shader
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        glUseProgram(self._program)

        glUniform1i(self._uniforms["uBackdrop"], 0)
        glUniform1i(self._uniforms["uWaterTex"], 1)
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
        glUniform2f(self._uniforms["uDropPos"], float(self._drop_pos.x()), float(self._drop_pos.y()))
        glUniform1f(self._uniforms["uDropAmt"], float(max(0.0, min(1.0, self._drop_amt_spring.value))))
        glUniform1f(self._uniforms["uRipple"], float(self._merge_ripple_t if self._merge_ripple_t < 1.0 else 0.0))
        glUniform1f(self._uniforms["uRefract"], float(self._refraction_pct) / 100.0)
        glUniform1f(self._uniforms["uTime"], float(time.monotonic() - self._shader_start_ts))
        glUniform1f(self._uniforms["uOceanMode"], float(max(0.0, min(1.0, self._ocean_spring.value))))
        glUniform1f(self._uniforms["uOceanTint"], float(self._ocean_tint_pct) / 100.0)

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
        ocean_darken = max(0.0, min(1.0, self._ocean_spring.value)) * (self._ocean_tint_pct / 100.0) * 0.68
        effective_lum = self._lum_smooth * (1.0 - ocean_darken)
        if effective_lum > 0.62:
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

        # Smoothly morph between compact horizontal card (h <= 215) and iOS 26 large poster card (h >= 270)!
        poster_t = max(0.0, min(1.0, (pill.height() - 210.0) / 60.0))
        self._card_vol_speaker_rect = QRectF()
        self._card_vol_bar_rect = QRectF()
        self._poster_stage_rect = QRectF()

        if poster_t < 0.98:
            self._paint_expanded_compact(
                painter, pill, primary, secondary, halo, track_bg, track_fg, fade_in * (1.0 - poster_t)
            )
        if poster_t > 0.02:
            self._paint_expanded_poster(
                painter, pill, primary, secondary, halo, track_bg, track_fg, fade_in * poster_t
            )

        # Top-right floating Pin control: completely invisible until cursor approaches top-right
        pin_sz = 26.0
        self._btn_pin = QRectF(pill.right() - 16.0 - pin_sz, pill.top() + 16.0, pin_sz, pin_sz)
        pin_alpha = fade_in * max(0.0, min(1.0, self._pin_vis_spring.value))
        if pin_alpha > 0.01:
            painter.setOpacity(pin_alpha)
            self._draw_pin_icon(
                painter,
                self._btn_pin,
                primary,
                pinned=self._pinned,
                hovered=(self._hover_btn == "pin"),
            )

        # Delicate glass corner grip arc only on the corner being hovered or actively resized
        active_corner = self._resizing_corner or self._hover_corner
        if active_corner:
            painter.setOpacity(fade_in * 0.72)
            pen = QPen(primary, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            ins = 9.0
            arc_r = 16.0
            if active_corner == "tl":
                painter.drawArc(QRectF(pill.left() + ins, pill.top() + ins, arc_r, arc_r), 100 * 16, 70 * 16)
            elif active_corner == "tr":
                painter.drawArc(QRectF(pill.right() - ins - arc_r, pill.top() + ins, arc_r, arc_r), 10 * 16, 70 * 16)
            elif active_corner == "bl":
                painter.drawArc(QRectF(pill.left() + ins, pill.bottom() - ins - arc_r, arc_r, arc_r), 190 * 16, 70 * 16)
            elif active_corner == "br":
                painter.drawArc(QRectF(pill.right() - ins - arc_r, pill.bottom() - ins - arc_r, arc_r, arc_r), 280 * 16, 70 * 16)
        painter.setOpacity(1.0)

    def _paint_expanded_compact(
        self,
        painter: QPainter,
        pill: QRectF,
        primary: QColor,
        secondary: QColor,
        halo: QColor,
        track_bg: QColor,
        track_fg: QColor,
        fade_in: float,
    ):
        painter.setOpacity(fade_in)

        # Album Art (left, cached rounded) — clickable to jump to NetEase song page
        cov_size = 68
        cov_rect = QRectF(pill.left() + 18, pill.top() + 18, cov_size, cov_size)
        self._cover_rect = cov_rect
        painter.drawPixmap(cov_rect, self._get_rounded_cover(cov_size, 14.0), QRectF(0, 0, cov_size * 2, cov_size * 2))
        if self._hover_jump:
            painter.setPen(QPen(QColor(255, 255, 255, 165), 1.4))
            painter.setBrush(QColor(255, 255, 255, 22))
            painter.drawRoundedRect(cov_rect.adjusted(0.5, 0.5, -0.5, -0.5), 14.0, 14.0)

        # Title + Artist/Album + Dual-line Synced Lyrics (all scale cleanly with UI font size)
        fd = max(0, self._lyric_font_size - 10)
        title_h = 22.0 + fd * 2.0
        artist_h = 17.0 + fd * 1.6
        info_x = cov_rect.right() + 14
        info_w = max(40.0, pill.right() - info_x - 18)
        self._title_rect = QRectF(info_x - 4, pill.top() + 15, info_w + 4, title_h + artist_h + 3)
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
            QRectF(info_x, pill.top() + 16, info_w, title_h),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            title_elided,
            primary,
            halo,
        )

        painter.setFont(self._font_artist)
        if self._media.artist and self._media.album:
            sub_label = f"{self._media.artist} · {self._media.album}"
        else:
            sub_label = self._media.artist or self._media.album or self._media.app_name or "正在播放"
        artist_elided = QFontMetrics(self._font_artist).elidedText(
            sub_label, Qt.TextElideMode.ElideRight, int(info_w)
        )
        artist_y = pill.top() + 16 + title_h + 1
        self._draw_crisp_text(
            painter,
            QRectF(info_x, artist_y, info_w, artist_h),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            artist_elided,
            secondary,
            halo,
        )

        # Dual-line lyrics with gentle slide-in animation (scales cleanly with global UI font size)
        lrc_y = artist_y + artist_h + 3
        cur_lrc_h = 19.0 + fd * 1.8
        nxt_lrc_h = 17.0 + fd * 1.6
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
                QRectF(info_x, lrc_y + slide_y, info_w, cur_lrc_h),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                cur_elided,
                primary,
                halo,
            )
            if self._media.next_lyric_line and (lrc_y + cur_lrc_h + nxt_lrc_h) < (pill.bottom() - 62.0):
                painter.setFont(self._font_lyric_nxt)
                nxt_elided = QFontMetrics(self._font_lyric_nxt).elidedText(
                    self._media.next_lyric_line, Qt.TextElideMode.ElideRight, int(info_w)
                )
                painter.setOpacity(fade_in * 0.68)
                self._draw_crisp_text(
                    painter,
                    QRectF(info_x, lrc_y + cur_lrc_h + slide_y * 0.6, info_w, nxt_lrc_h),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    nxt_elided,
                    secondary,
                    halo,
                )
            painter.setOpacity(fade_in)

        # Progress bar (anchored cleanly near bottom)
        dur = self._media.duration
        if self._scrubbing_prog and dur > 0.1:
            frac = self._scrub_frac
            pos = frac * dur
        else:
            pos = self._media.live_position()
            frac = (pos / dur) if dur > 0.1 else 0.0
            frac = max(0.0, min(1.0, frac))

        bar_y = pill.bottom() - 55.0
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

        if self._media.can_seek and (self._hover_prog or self._scrubbing_prog) and dur > 0.1:
            knob_x = bar_draw.left() + bar_draw.width() * frac
            knob_y = bar_draw.center().y()
            painter.setBrush(QColor(255, 255, 255, 75))
            painter.drawEllipse(QPointF(knob_x, knob_y), 7.5, 7.5)
            painter.setBrush(track_fg)
            painter.drawEllipse(QPointF(knob_x, knob_y), 4.6, 4.6)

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
        btn_y = pill.bottom() - 40.0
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

    def _paint_expanded_poster(
        self,
        painter: QPainter,
        pill: QRectF,
        primary: QColor,
        secondary: QColor,
        halo: QColor,
        track_bg: QColor,
        track_fg: QColor,
        fade_in: float,
    ):
        """iOS 26 Large Poster Now-Playing Card (activated smoothly when dragged tall!)."""
        painter.setOpacity(fade_in)
        show_vol = pill.height() >= 340.0
        pad_x = 24.0
        inner_w = max(120.0, pill.width() - pad_x * 2)
        bottom_reserve = 190.0 if show_vol else 156.0
        cov_size = int(max(92.0, min(inner_w, pill.height() - bottom_reserve)))
        cov_x = pill.center().x() - cov_size * 0.5
        cov_y = pill.top() + 20.0
        cov_rect = QRectF(cov_x, cov_y, cov_size, cov_size)
        stage_rect = QRectF(pill.left() + pad_x, cov_y, inner_w, float(cov_size))
        self._cover_rect = cov_rect
        if fade_in > 0.4:
            self._poster_stage_rect = stage_rect

        lrc_t = max(0.0, min(1.0, self._poster_lyrics_spring.value))
        # 1) Album Art layer (cross-fades & subtly scales out when switching to immersive lyrics)
        if lrc_t < 0.99:
            cov_alpha = fade_in * (1.0 - lrc_t)
            shrink = cov_size * 0.045 * lrc_t
            draw_cov_rect = cov_rect.adjusted(shrink, shrink, -shrink, -shrink)
            painter.setOpacity(cov_alpha)
            cov_pix = self._get_rounded_cover(cov_size, 18.0)
            painter.drawPixmap(draw_cov_rect, cov_pix, QRectF(0, 0, cov_pix.width(), cov_pix.height()))
            if self._hover_stage and lrc_t < 0.25:
                painter.setPen(QPen(QColor(255, 255, 255, 155), 1.5))
                painter.setBrush(QColor(255, 255, 255, 18))
                painter.drawRoundedRect(draw_cov_rect.adjusted(0.5, 0.5, -0.5, -0.5), 18.0, 18.0)

        # 2) Apple Music style Immersive Scrolling Lyrics layer
        if lrc_t > 0.01:
            self._paint_poster_scrolling_lyrics(
                painter, stage_rect, primary, secondary, halo, fade_in * lrc_t
            )

        painter.setOpacity(fade_in)

        # Lyric / Title row (full width — clicking jumps to NetEase song page)
        fd = max(0, self._lyric_font_size - 10)
        top_line_h = 22.0 + fd * 2.0
        sub_line_h = 18.0 + fd * 1.6
        info_y = cov_rect.bottom() + 12.0
        info_w = max(60.0, inner_w)
        self._title_rect = QRectF(pill.left() + pad_x - 4, info_y - 2, info_w + 4, top_line_h + sub_line_h + 4)
        if self._hover_jump:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 26 if self._lum_smooth <= 0.62 else 22))
            painter.drawRoundedRect(self._title_rect, 8.0, 8.0)

        art_alb = (
            f"{self._media.artist} · {self._media.album}"
            if (self._media.artist and self._media.album)
            else (self._media.artist or self._media.album or self._media.app_name or "正在播放")
        )
        if not self._poster_lyrics_mode and self._media.has_lyrics and self._media.lyric_line:
            top_line = self._media.lyric_line
            sub_line = f"{self._media.title} — {art_alb}" if self._media.title else art_alb
            top_font = self._font_lyric_pill
        else:
            top_line = self._media.title or "未在播放"
            sub_line = art_alb
            top_font = self._font_title

        ease = 1.0 - (1.0 - self._lyric_anim_t) ** 3
        slide_y = (1.0 - ease) * 5.0 if (not self._poster_lyrics_mode and self._media.has_lyrics and self._media.lyric_line) else 0.0

        painter.setFont(top_font)
        top_elided = QFontMetrics(top_font).elidedText(top_line, Qt.TextElideMode.ElideRight, int(info_w))
        self._draw_crisp_text(
            painter,
            QRectF(pill.left() + pad_x, info_y + slide_y, info_w, top_line_h),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            top_elided,
            primary,
            halo,
        )

        painter.setFont(self._font_artist)
        sub_elided = QFontMetrics(self._font_artist).elidedText(sub_line, Qt.TextElideMode.ElideRight, int(info_w))
        self._draw_crisp_text(
            painter,
            QRectF(pill.left() + pad_x, info_y + top_line_h + 1, info_w, sub_line_h),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            sub_elided,
            secondary,
            halo,
        )

        # Full-width Progress Bar + Elapsed / Remaining Time
        dur = self._media.duration
        if self._scrubbing_prog and dur > 0.1:
            frac = self._scrub_frac
            pos = frac * dur
        else:
            pos = self._media.live_position()
            frac = (pos / dur) if dur > 0.1 else 0.0
            frac = max(0.0, min(1.0, frac))

        bar_y = info_y + top_line_h + sub_line_h + 10.0
        bar_h = 6.5 if (self._hover_prog or self._scrubbing_prog) else 5.0
        self._prog_rect = QRectF(pill.left() + pad_x, bar_y - 8, inner_w, 20)
        bar_draw = QRectF(pill.left() + pad_x, bar_y - bar_h * 0.5 + 2.5, inner_w, bar_h)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_bg)
        painter.drawRoundedRect(bar_draw, bar_h * 0.5, bar_h * 0.5)
        if frac > 0.0:
            fill_w = max(bar_h, bar_draw.width() * frac)
            painter.setBrush(track_fg)
            painter.drawRoundedRect(QRectF(bar_draw.left(), bar_draw.top(), fill_w, bar_h), bar_h * 0.5, bar_h * 0.5)

        if self._media.can_seek and (self._hover_prog or self._scrubbing_prog) and dur > 0.1:
            knob_x = bar_draw.left() + bar_draw.width() * frac
            knob_y = bar_draw.center().y()
            painter.setBrush(QColor(255, 255, 255, 75))
            painter.drawEllipse(QPointF(knob_x, knob_y), 7.5, 7.5)
            painter.setBrush(track_fg)
            painter.drawEllipse(QPointF(knob_x, knob_y), 4.6, 4.6)

        painter.setFont(self._font_time)
        self._draw_crisp_text(
            painter,
            QRectF(bar_draw.left(), bar_draw.bottom() + 4, 52, 14),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            self._fmt_time(pos),
            secondary,
            halo,
        )
        rem_text = f"-{self._fmt_time(max(0.0, dur - pos))}" if dur > 0.5 else "--:--"
        self._draw_crisp_text(
            painter,
            QRectF(bar_draw.right() - 56, bar_draw.bottom() + 4, 56, 14),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            rem_text,
            secondary,
            halo,
        )

        # Big Media Control Buttons (Prev / Play-Pause / Next)
        btn_y = bar_draw.bottom() + 24.0
        cx = pill.center().x()
        self._btn_prev = QRectF(cx - 86, btn_y, 40, 34)
        self._btn_play = QRectF(cx - 22, btn_y - 2, 44, 38)
        self._btn_next = QRectF(cx + 46, btn_y, 40, 34)

        for name, rect in (("prev", self._btn_prev), ("play", self._btn_play), ("next", self._btn_next)):
            if self._hover_btn == name:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, 52 if self._lum_smooth <= 0.62 else 38))
                painter.drawRoundedRect(rect, 12, 12)

        self._draw_prev_icon(painter, self._btn_prev.center(), primary)
        self._draw_play_pause_icon(painter, self._btn_play.center(), primary, self._media.is_playing)
        self._draw_next_icon(painter, self._btn_next.center(), primary)

        # Inline Volume Slider at bottom when tall enough (just like iOS 26 Now Playing card!)
        if show_vol:
            vy = pill.bottom() - 28.0
            self._card_vol_speaker_rect = QRectF(pill.left() + pad_x - 4, vy - 12, 26, 24)
            if self._hover_vol_speaker:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, 42))
                painter.drawRoundedRect(self._card_vol_speaker_rect, 8, 8)
            self._draw_speaker_icon(
                painter,
                self._card_vol_speaker_rect.center(),
                secondary,
                self._vol_muted or self._vol_level <= 0.001,
            )

            vbar = QRectF(pill.left() + pad_x + 28, vy - 2.6, inner_w - 56, 5.2)
            self._card_vol_bar_rect = vbar.adjusted(-4, -9, 4, 9)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(track_bg)
            painter.drawRoundedRect(vbar, 2.6, 2.6)
            vfill = max(0.0, min(1.0, self._vol_display_spring.value))
            if vfill > 0.002:
                painter.setBrush(track_fg)
                painter.drawRoundedRect(QRectF(vbar.left(), vbar.top(), max(5.2, vbar.width() * vfill), vbar.height()), 2.6, 2.6)

            self._draw_speaker_icon(painter, QPointF(pill.right() - pad_x - 9, vy), secondary, False)

    def _paint_poster_scrolling_lyrics(
        self,
        painter: QPainter,
        stage_rect: QRectF,
        primary: QColor,
        secondary: QColor,
        halo: QColor,
        opacity: float,
    ):
        """Render Apple Music style centered scrolling lyrics with smooth top/bottom feathered fade."""
        w_int = max(40, int(math.ceil(stage_rect.width())))
        h_int = max(40, int(math.ceil(stage_rect.height())))
        dpr = 2

        img = QImage(w_int * dpr, h_int * dpr, QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)

        tp = QPainter(img)
        tp.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        tp.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        lines = self._media.lyric_lines
        if not self._media.has_lyrics or not lines:
            base_pt = max(10, self._lyric_font_size)
            f_main = QFont("Microsoft YaHei UI", base_pt + 1, QFont.Weight.DemiBold)
            f_hint = QFont("Microsoft YaHei UI", max(8, base_pt - 1), QFont.Weight.Normal)
            tp.setFont(f_main)
            self._draw_crisp_text(
                tp,
                QRectF(8, h_int * 0.5 - 22, w_int - 16, 24),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                "纯音乐 / 暂无同步歌词",
                primary,
                halo,
            )
            hint_col = QColor(secondary)
            hint_col.setAlpha(int(hint_col.alpha() * 0.72))
            tp.setFont(f_hint)
            self._draw_crisp_text(
                tp,
                QRectF(8, h_int * 0.5 + 4, w_int - 16, 20),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                "点击返回封面",
                hint_col,
                halo,
            )
            tp.end()
            painter.save()
            painter.setOpacity(opacity)
            painter.drawImage(stage_rect.topLeft(), img)
            painter.restore()
            return

        scroll_idx = self._poster_lrc_scroll_spring.value
        base_pt = max(9, self._lyric_font_size)
        line_step = max(30.0, min(42.0, 22.0 + base_pt * 1.45))
        center_y = h_int * 0.48
        n_lines = len(lines)
        start_i = max(0, int(math.floor(scroll_idx)) - 4)
        end_i = min(n_lines - 1, int(math.ceil(scroll_idx)) + 4)

        f_active = QFont("Microsoft YaHei UI", base_pt + 3, QFont.Weight.Bold)
        f_other = QFont("Microsoft YaHei UI", base_pt, QFont.Weight.Medium)
        fm_active = QFontMetrics(f_active)
        fm_other = QFontMetrics(f_other)
        text_w = max(40.0, w_int - 16.0)

        for i in range(start_i, end_i + 1):
            txt = lines[i][1]
            if not txt:
                continue
            d = i - scroll_idx
            ad = abs(d)
            cy = center_y + d * line_step
            if cy < -line_step or cy > h_int + line_step:
                continue

            focus = max(0.0, 1.0 - ad)
            if focus > 0.45:
                font = f_active
                fm = fm_active
                col = QColor(primary)
                line_alpha = 0.72 + 0.28 * focus
            else:
                font = f_other
                fm = fm_other
                col = QColor(secondary)
                line_alpha = max(0.18, 0.72 - (ad - 0.55) * 0.26)

            col.setAlpha(int(max(0, min(255, col.alpha() * line_alpha))))
            elided = fm.elidedText(txt, Qt.TextElideMode.ElideRight, int(text_w))

            tp.save()
            scale = 1.0 + 0.05 * focus
            tp.translate(w_int * 0.5, cy)
            tp.scale(scale, scale)
            tp.setFont(font)
            line_h = line_step * 0.96
            self._draw_crisp_text(
                tp,
                QRectF(-text_w * 0.5, -line_h * 0.5, text_w, line_h),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                elided,
                col,
                halo,
            )
            tp.restore()

        # Soft vertical feathered mask so lines dissolve gracefully at top & bottom edges
        tp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        fade = QLinearGradient(0, 0, 0, h_int)
        edge = min(0.24, 34.0 / max(1.0, float(h_int)))
        fade.setColorAt(0.0, QColor(0, 0, 0, 0))
        fade.setColorAt(edge, QColor(0, 0, 0, 255))
        fade.setColorAt(1.0 - edge, QColor(0, 0, 0, 255))
        fade.setColorAt(1.0, QColor(0, 0, 0, 0))
        tp.fillRect(0, 0, w_int, h_int, fade)
        tp.end()

        painter.save()
        painter.setOpacity(opacity)
        painter.drawImage(stage_rect.topLeft(), img)
        painter.restore()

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

    def _draw_pin_icon(self, painter: QPainter, rect: QRectF, col: QColor, pinned: bool, hovered: bool):
        """Draw a crisp Apple SF-Symbols-inspired 45-degree pushpin (outline when unpinned, filled when pinned)."""
        c = rect.center()
        r = min(rect.width(), rect.height()) * 0.5
        is_light_bg = self._lum_smooth > 0.62

        # Subtle frosted circular pill backdrop on hover or when pinned
        if hovered or pinned:
            if is_light_bg:
                bg_alpha = 40 if hovered else 24
                border_alpha = 72 if hovered else 42
                bg_col = QColor(20, 26, 36, bg_alpha)
                border_col = QColor(20, 26, 36, border_alpha)
            else:
                bg_alpha = 56 if hovered else 36
                border_alpha = 115 if hovered else 70
                bg_col = QColor(255, 255, 255, bg_alpha)
                border_col = QColor(255, 255, 255, border_alpha)
            painter.setPen(QPen(border_col, 1.0))
            painter.setBrush(bg_col)
            painter.drawEllipse(c, r - 0.8, r - 0.8)

        painter.save()
        painter.translate(c)
        painter.rotate(42.0)

        # Pin head + tapered waist + collar (centered neatly inside 26x26)
        body = QPainterPath()
        body.moveTo(-3.2, -6.2)
        body.lineTo(3.2, -6.2)
        body.quadTo(3.8, -6.2, 3.8, -5.5)
        body.quadTo(3.8, -4.7, 2.6, -4.4)
        body.lineTo(2.1, -0.8)
        body.quadTo(4.2, -0.2, 4.4, 1.4)
        body.lineTo(-4.4, 1.4)
        body.quadTo(-4.2, -0.2, -2.1, -0.8)
        body.lineTo(-2.6, -4.4)
        body.quadTo(-3.8, -4.7, -3.8, -5.5)
        body.quadTo(-3.8, -6.2, -3.2, -6.2)
        body.closeSubpath()

        icon_col = QColor(col)
        if not pinned and not hovered:
            icon_col.setAlpha(int(icon_col.alpha() * 0.82))

        if pinned:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(icon_col)
            painter.drawPath(body)
            needle_pen = QPen(icon_col, 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(needle_pen)
            painter.drawLine(QPointF(0.0, 1.2), QPointF(0.0, 6.4))
        else:
            outline_pen = QPen(icon_col, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(outline_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(body)
            painter.drawLine(QPointF(0.0, 1.5), QPointF(0.0, 6.3))

        painter.restore()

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

    def _apply_vol_scrub(self, x: float, bar_rect: Optional[QRectF] = None):
        rect = bar_rect if (bar_rect is not None and not bar_rect.isEmpty()) else self._vol_bar_rect
        bar_l = rect.left() + 4.0
        bar_w = max(1.0, rect.width() - 8.0)
        frac = max(0.0, min(1.0, (x - bar_l) / bar_w))
        self._vol_level = frac
        self._vol_muted = frac <= 0.001
        self._vol_ctrl.set_volume(frac)
        if self._expand_spring.value <= 0.45:
            self._vol_show_until = time.monotonic() + 2.2

    def _hit_resize_corner(self, pos: QPointF, pill: QRectF) -> str:
        """Detect if cursor is inside any of the 4 corner resize zones of the expanded card."""
        if self._expand_spring.value < 0.65 or not self._media.active:
            return ""
        m = 20.0
        corners = (
            ("tl", QRectF(pill.left() - 4, pill.top() - 4, m, m)),
            ("tr", QRectF(pill.right() - m + 4, pill.top() - 4, m, m)),
            ("bl", QRectF(pill.left() - 4, pill.bottom() - m + 4, m, m)),
            ("br", QRectF(pill.right() - m + 4, pill.bottom() - m + 4, m, m)),
        )
        for name, rect in corners:
            if rect.contains(pos):
                return name
        return ""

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
        self._wake_high_fps()
        pos = event.position()
        self._mouse_pos = pos

        # 0. Active 4-corner stepless resize (rubber-band squeeze below min height -> silky morph into pill & unpin!)
        if self._resizing_corner:
            dx = pos.x() - self._resize_press_pos.x()
            dy = pos.y() - self._resize_press_pos.y()
            dw = (2.0 * dx) if ("r" in self._resizing_corner) else (-2.0 * dx)
            dh = dy if ("b" in self._resizing_corner) else (-dy)
            raw_h = self._resize_start_h + dh
            if raw_h < 48.0:
                # Restoring previous custom size so next expand keeps user's preferred card dimensions
                self._custom_exp_w = self._resize_orig_custom_w
                self._custom_exp_h = self._resize_orig_custom_h
                self._resize_squeeze = 0.0
                self._resizing_corner = ""
                self._expanded = False
                self._pinned = False
                self._near_pin_zone = False
                # Carry inward momentum seamlessly from the squeezed card straight into the pill
                self._h_spring.vel -= 220.0
                self.setCursor(Qt.CursorShape.ArrowCursor)
                return
            if raw_h < 156.0:
                sq = max(0.0, min(1.0, (156.0 - raw_h) / (156.0 - 48.0)))
                self._resize_squeeze = sq ** 0.85
            else:
                self._resize_squeeze = 0.0
            self._custom_exp_w = max(300.0, min(480.0, self._resize_start_w + dw))
            self._custom_exp_h = max(156.0, min(440.0, raw_h))
            return

        # 1. Active progress bar drag
        if self._scrubbing_prog:
            self._apply_prog_scrub(pos.x(), send_now=False)
            return

        # 2. Active volume bar drag (either volume pill or inline poster card volume bar)
        if self._scrubbing_vol:
            target_bar = self._card_vol_bar_rect if (self._expand_spring.value > 0.45 and not self._card_vol_bar_rect.isEmpty()) else self._vol_bar_rect
            self._apply_vol_scrub(pos.x(), target_bar)
            return

        # 3. Active window drag (free positioning + magnetic top-center snap!)
        if self._drag_pending or self._dragging:
            gpos = event.globalPosition().toPoint()
            delta = gpos - self._drag_press_global
            if not self._dragging and delta.manhattanLength() >= 5:
                self._dragging = True
                self._docked = False
            if self._dragging:
                self._snap_gliding = False
                new_pos = self._drag_win_start + delta
                sc = QGuiApplication.screenAt(gpos) or self._find_target_screen()
                if sc:
                    geo = sc.geometry()
                    snap_x = geo.x() + (geo.width() - self.CANVAS_W) // 2
                    snap_y = geo.y()

                    # Keep pill comfortably inside screen bounds while dragging
                    pill_half = int(self._w_spring.value * 0.5)
                    min_x = geo.x() - (self.CANVAS_W // 2 - pill_half) + 8
                    max_x = geo.x() + geo.width() - (self.CANVAS_W // 2 + pill_half) - 8
                    min_y = geo.y() - 26
                    max_y = geo.y() + geo.height() - int(self._h_spring.value) - 40
                    new_pos = QPoint(
                        max(min_x, min(max_x, new_pos.x())),
                        max(min_y, min(max_y, new_pos.y())),
                    )

                    # Measure distance from the top-center magnetic spot
                    dx_signed = (new_pos.x() - snap_x)
                    dx_snap = abs(dx_signed)
                    dy_snap = max(0, new_pos.y() - snap_y)
                    dist_snap = math.hypot(dx_snap, dy_snap)

                    self._docked = False
                    # Only emerge the top hanging teardrop when dragging CLOSE to top-center!
                    if dx_snap < 135 and dy_snap < 130:
                        prox = max(0.0, min(1.0, 1.0 - dist_snap / 155.0))
                        # Close-range two-droplet metaball liquid bridge inside the island's own shader!
                        fuse = max(0.0, min(1.0, 1.0 - max(0.0, dy_snap - 4.0) / 52.0)) * max(0.0, min(1.0, 1.0 - dx_snap / 95.0))
                        self._drop_amt_spring.target = fuse
                        # Position the hanging droplet tip in our canvas coordinates
                        drop_tip_screen_x = geo.x() + geo.width() * 0.5 + max(-18.0, min(18.0, dx_signed * 0.18))
                        drop_tip_screen_y = geo.y() + 10.0 + prox * 14.0
                        self._drop_pos = QPointF(
                            drop_tip_screen_x - new_pos.x(),
                            drop_tip_screen_y - new_pos.y(),
                        )
                        # Seamlessly hand off from the separate top teardrop window to the fused metaball shader
                        handoff_fade = max(0.0, min(1.0, 1.0 - fuse * 1.15))
                        if handoff_fade > 0.04:
                            self._snap_indicator.show_on_screen(sc, prox, lean_x=dx_signed, handoff_fade=handoff_fade)
                        else:
                            self._snap_indicator.dismiss()

                        # Mark snap-ready when released inside the liquid fusion zone
                        if dx_snap < 68 and dy_snap < 50:
                            self._snap_pending = True
                            self._snap_target_pos = QPoint(snap_x, snap_y)
                            self._snap_target_screen = sc
                        else:
                            self._snap_pending = False
                    else:
                        self._snap_pending = False
                        self._drop_amt_spring.target = 0.0
                        self._snap_indicator.dismiss()

                self.move(new_pos)
                return

        # 4. Hover hit-testing (visual cursor/highlight hints only — never triggers expand!)
        pill_raw = self._pill_rect()
        pill = pill_raw.adjusted(-12, -6, 12, 12)
        self._hovered = pill.contains(pos)
        pin_zone = QRectF(pill_raw.right() - 72.0, pill_raw.top() - 4.0, 78.0, 64.0)
        self._near_pin_zone = (self._expand_spring.value > 0.5) and pin_zone.contains(pos)

        self._hover_btn = ""
        self._hover_prog = False
        self._hover_jump = False
        self._hover_stage = False
        self._hover_vol_speaker = False
        self._hover_corner = self._hit_resize_corner(pos, pill_raw)

        if self._vol_spring.value > 0.45:
            self._hover_vol_speaker = self._vol_speaker_rect.contains(pos)
        elif self._expand_spring.value > 0.5 and not self._hover_corner:
            if not self._btn_pin.isEmpty() and self._btn_pin.contains(pos):
                self._hover_btn = "pin"
            elif self._btn_prev.contains(pos):
                self._hover_btn = "prev"
            elif self._btn_play.contains(pos):
                self._hover_btn = "play"
            elif self._btn_next.contains(pos):
                self._hover_btn = "next"
            elif self._prog_rect.contains(pos) and self._media.can_seek:
                self._hover_prog = True
            elif not self._card_vol_speaker_rect.isEmpty() and self._card_vol_speaker_rect.contains(pos):
                self._hover_vol_speaker = True
            elif not self._poster_stage_rect.isEmpty() and self._poster_stage_rect.contains(pos):
                self._hover_stage = True
            elif self._title_rect.contains(pos) or (self._poster_stage_rect.isEmpty() and self._cover_rect.contains(pos)):
                self._hover_jump = True

        # Update cursor hint for interactive controls & 4-corner stepless resize
        if self._hover_corner in ("tl", "br"):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif self._hover_corner in ("tr", "bl"):
            self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        elif (
            self._hover_btn
            or self._hover_prog
            or self._hover_jump
            or self._hover_stage
            or self._hover_vol_speaker
            or (self._vol_spring.value > 0.45 and self._vol_bar_rect.contains(pos))
            or (self._expand_spring.value > 0.5 and not self._card_vol_bar_rect.isEmpty() and self._card_vol_bar_rect.contains(pos))
            or (not self._expanded and self._media.active and self._hovered)
        ):
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def leaveEvent(self, event):
        if not self._dragging and not self._scrubbing_prog and not self._scrubbing_vol and not self._resizing_corner:
            self._hovered = False
            self._near_pin_zone = False
            self._hover_btn = ""
            self._hover_prog = False
            self._hover_jump = False
            self._hover_stage = False
            self._hover_vol_speaker = False
            self._hover_corner = ""
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._wake_high_fps()
        pos = event.position()
        if self._ocean_mode:
            pill_now = self._pill_rect()
            if pill_now.contains(pos) and pill_now.width() > 1.0 and pill_now.height() > 1.0:
                u_norm = (pos.x() - pill_now.left()) / pill_now.width()
                v_norm = (pos.y() - pill_now.top()) / pill_now.height()
                self._water_sim.poke(u_norm, v_norm, strength=-0.72, radius=4.8)
        self._press_on_jump_target = False
        self._press_on_poster_stage = False
        self._press_to_expand = False

        # 0. 4-corner stepless card resize
        corner = self._hit_resize_corner(pos, self._pill_rect())
        if corner:
            self._resizing_corner = corner
            self._resize_press_pos = pos
            self._resize_start_w = self._w_spring.value
            self._resize_start_h = self._h_spring.value
            self._resize_orig_custom_w = self._custom_exp_w
            self._resize_orig_custom_h = self._custom_exp_h
            return

        # 1. Volume pill controls
        if self._vol_spring.value > 0.45:
            if self._vol_speaker_rect.contains(pos):
                self._vol_level, self._vol_muted = self._vol_ctrl.toggle_mute()
                self._vol_show_until = time.monotonic() + 2.2
                return
            if self._vol_bar_rect.contains(pos):
                self._scrubbing_vol = True
                self._apply_vol_scrub(pos.x(), self._vol_bar_rect)
                return

        # 2. Expanded media controls, pin, inline poster volume & progress scrub
        if self._expand_spring.value > 0.5 and self._media.active:
            if not self._btn_pin.isEmpty() and self._btn_pin.contains(pos):
                self._pinned = not self._pinned
                return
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
            if not self._card_vol_speaker_rect.isEmpty() and self._card_vol_speaker_rect.contains(pos):
                self._vol_level, self._vol_muted = self._vol_ctrl.toggle_mute()
                return
            if not self._card_vol_bar_rect.isEmpty() and self._card_vol_bar_rect.contains(pos):
                self._scrubbing_vol = True
                self._apply_vol_scrub(pos.x(), self._card_vol_bar_rect)
                return
            if not self._poster_stage_rect.isEmpty() and self._poster_stage_rect.contains(pos):
                self._press_on_poster_stage = True
            elif self._title_rect.contains(pos) or (self._poster_stage_rect.isEmpty() and self._cover_rect.contains(pos)):
                self._press_on_jump_target = True

        # 3. Otherwise start potential window drag (or click-to-expand if released without dragging!)
        if self._pill_rect().adjusted(-8, -4, 8, 8).contains(pos):
            if not self._expanded:
                self._press_to_expand = True
            self._drag_pending = True
            self._dragging = False
            self._drag_was_expanded = self._expanded
            self._drag_press_global = event.globalPosition().toPoint()
            self._drag_win_start = self.pos()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._resizing_corner:
            self._resizing_corner = ""
            self._resize_squeeze = 0.0
            if self._on_exp_size_changed and self._custom_exp_w is not None and self._custom_exp_h is not None:
                self._on_exp_size_changed(self._custom_exp_w, self._custom_exp_h)
            return
        if self._scrubbing_prog:
            self._apply_prog_scrub(event.position().x(), send_now=True)
            self._scrubbing_prog = False
        if self._scrubbing_vol:
            self._scrubbing_vol = False
        # Single click (without drag) on collapsed media pill expands the card (idle click reserved for future)
        if self._press_to_expand and not self._dragging and self._media.active:
            self._expanded = True
        # Single click (without drag) on poster cover / lyrics stage toggles immersive scrolling lyrics!
        elif self._press_on_poster_stage and not self._dragging and self._expand_spring.value > 0.5:
            self._poster_lyrics_mode = not self._poster_lyrics_mode
        # Single click (without drag) on song title (or compact cover) jumps to NetEase song page!
        elif self._press_on_jump_target and not self._dragging and self._expand_spring.value > 0.5:
            self._open_netease_song_page()
        self._press_to_expand = False
        self._press_on_jump_target = False
        self._press_on_poster_stage = False
        self._drag_pending = False
        self._dragging = False
        self._drag_was_expanded = False
        self._snap_indicator.dismiss()
        if self._snap_pending and self._snap_target_screen is not None:
            # Smooth physical spring glide into top-center while the two droplets coalesce!
            self._snap_pending = False
            self._target_screen_name = self._snap_target_screen.name()
            self._glide_x.value = float(self.x())
            self._glide_x.target = float(self._snap_target_pos.x())
            self._glide_x.vel = 0.0
            self._glide_y.value = float(self.y())
            self._glide_y.target = float(self._snap_target_pos.y())
            self._glide_y.vel = 0.0
            self._snap_gliding = True
            self._docked = True
            self._drop_amt_spring.target = 0.0
        else:
            self._snap_pending = False
            self._drop_amt_spring.target = 0.0

    def mouseDoubleClickEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        # Double-clicking any corner resets custom card size back to default compact card!
        if self._hit_resize_corner(pos, self._pill_rect()):
            self.set_expanded_size(None, None)
            if self._on_exp_size_changed:
                self._on_exp_size_changed(0.0, 0.0)
            return
        # Ignore double-clicks on buttons / progress / cover / title / volume controls
        if self._expand_spring.value > 0.5 and (
            self._btn_pin.contains(pos)
            or self._btn_prev.contains(pos)
            or self._btn_play.contains(pos)
            or self._btn_next.contains(pos)
            or self._prog_rect.contains(pos)
            or self._cover_rect.contains(pos)
            or self._title_rect.contains(pos)
            or (not self._card_vol_bar_rect.isEmpty() and self._card_vol_bar_rect.contains(pos))
            or (not self._card_vol_speaker_rect.isEmpty() and self._card_vol_speaker_rect.contains(pos))
        ):
            return
        if self._vol_spring.value > 0.45 and (self._vol_speaker_rect.contains(pos) or self._vol_bar_rect.contains(pos)):
            return
        # Double-click on glass body snaps back to top-center with subtle merge ripple!
        self.snap_to_top_center(with_ripple=True)

    def wheelEvent(self, event):
        self._wake_high_fps()
        # Scroll wheel on the island adjusts master volume smoothly!
        delta = 0.04 if event.angleDelta().y() > 0 else -0.04
        self._vol_level, self._vol_muted = self._vol_ctrl.step_volume(delta)
        self._vol_show_until = time.monotonic() + 2.2
