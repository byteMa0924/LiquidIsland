"""
Ultra-fast Win32 Desktop Backdrop Capture + WDA_EXCLUDEFROMCAPTURE + Fullscreen Detection.
Captures ONLY the small strip behind the Dynamic Island without capturing the island itself.
Supports exact physical coordinates across multi-monitor mixed-DPI setups and pill-local luminance sampling.
"""
import ctypes
from ctypes import wintypes
from typing import Optional, Tuple
import numpy as np

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32

# Explicit 64-bit Win32 signatures (prevents 32-bit handle truncation -> access violation!)
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = wintypes.LONG

gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.BitBlt.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
]
gdi32.BitBlt.restype = wintypes.BOOL

WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011
SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
BI_RGB = 0


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


def set_window_capture_excluded(hwnd: int, excluded: bool) -> bool:
    """Toggle WDA_EXCLUDEFROMCAPTURE so the window is either hidden from or visible to screen capture."""
    try:
        affinity = WDA_EXCLUDEFROMCAPTURE if excluded else WDA_NONE
        return bool(user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), wintypes.DWORD(affinity)))
    except Exception:
        return False


def exclude_window_from_capture(hwnd: int) -> bool:
    """Make this window invisible to BitBlt / desktop capture so refraction never loops."""
    return set_window_capture_excluded(hwnd, True)


def get_window_physical_rect(hwnd: int) -> Optional[Tuple[int, int, int, int]]:
    """Return (x, y, w, h) in exact physical screen pixels via Win32 GetWindowRect."""
    try:
        rect = RECT()
        if user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            return int(rect.left), int(rect.top), max(1, int(rect.right - rect.left)), max(1, int(rect.bottom - rect.top))
    except Exception:
        pass
    return None


def is_fullscreen_app_active(
    own_hwnd: int,
    mon_left: int,
    mon_top: int,
    mon_w: int,
    mon_h: int,
) -> bool:
    """Return True if another foreground window covers the entire monitor containing the island."""
    try:
        fg = user32.GetForegroundWindow()
        if not fg or fg == own_hwnd:
            return False

        cls_buf = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(fg, cls_buf, 64)
        cls_name = cls_buf.value
        if cls_name in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", ""):
            return False

        rect = RECT()
        if not user32.GetWindowRect(fg, ctypes.byref(rect)):
            return False

        mon_right = mon_left + mon_w
        mon_bottom = mon_top + mon_h
        covers = (
            rect.left <= mon_left + 2
            and rect.top <= mon_top + 2
            and rect.right >= mon_right - 2
            and rect.bottom >= mon_bottom - 2
        )
        if not covers:
            return False

        # Exclude normal maximized windows with a title bar (WS_CAPTION) unless borderless
        GWL_STYLE = -16
        WS_CAPTION = 0x00C00000
        WS_THICKFRAME = 0x00040000
        style = user32.GetWindowLongW(fg, GWL_STYLE)
        has_frame = bool((style & WS_CAPTION) == WS_CAPTION and (style & WS_THICKFRAME))
        return not has_frame
    except Exception:
        return False


class BackdropCapturer:
    """Reusable GDI DIBSection capturer for a small desktop region (<0.5ms per frame)."""

    def __init__(self):
        self._w = 0
        self._h = 0
        self._mem_dc = None
        self._bmp = None
        self._old_bmp = None
        self._bits = ctypes.c_void_p()
        self._buf = None

    @property
    def stride_pixels(self) -> int:
        return self._w

    def _ensure_surface(self, w: int, h: int):
        # Grow-only surface prevents DIB reallocations when capturing varying sub-rects!
        if self._mem_dc and w <= self._w and h <= self._h:
            return
        new_w = max(self._w, w, 1)
        new_h = max(self._h, h, 1)
        self.release()
        self._w = new_w
        self._h = new_h

        screen_dc = user32.GetDC(0)
        self._mem_dc = gdi32.CreateCompatibleDC(screen_dc)

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self._w
        bmi.bmiHeader.biHeight = -self._h  # top-down DIB (row 0 = top of screen)
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        self._bits = ctypes.c_void_p()
        self._bmp = gdi32.CreateDIBSection(
            screen_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(self._bits), None, 0
        )
        self._old_bmp = gdi32.SelectObject(self._mem_dc, self._bmp)
        user32.ReleaseDC(0, screen_dc)

        # Create numpy view directly over the DIB memory (zero-copy!)
        byte_count = self._w * self._h * 4
        arr_type = ctypes.c_uint8 * byte_count
        self._buf = np.frombuffer(arr_type.from_address(self._bits.value), dtype=np.uint8).reshape((self._h, self._w, 4))

    def capture(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        lum_rect: Optional[Tuple[int, int, int, int]] = None,
    ):
        """
        Capture physical screen rectangle (x, y, w, h) into top-left (0, 0, w, h) of the reusable DIB.
        Zero reallocation when (w, h) shrinks; caller reads stride via `stride_pixels` (GL_UNPACK_ROW_LENGTH).
        Returns (bgra_numpy_array, average_luminance_0_to_1).
        """
        cw = max(1, int(w))
        ch = max(1, int(h))
        self._ensure_surface(cw, ch)
        screen_dc = user32.GetDC(0)
        gdi32.BitBlt(self._mem_dc, 0, 0, cw, ch, screen_dc, x, y, SRCCOPY)
        user32.ReleaseDC(0, screen_dc)

        if lum_rect is not None:
            rx, ry, rw, rh = lum_rect
            x0 = max(0, min(cw - 1, rx))
            y0 = max(0, min(ch - 1, ry))
            x1 = max(x0 + 1, min(cw, rx + rw))
            y1 = max(y0 + 1, min(ch, ry + rh))
            region = self._buf[y0:y1:4, x0:x1:4, :3]
        else:
            region = self._buf[0:ch:8, 0:cw:8, :3]

        if region.size > 0:
            # Perceived luminance (BGRA order): Y = 0.114*B + 0.587*G + 0.299*R
            lum = float((region[:, :, 0].mean() * 0.114 + region[:, :, 1].mean() * 0.587 + region[:, :, 2].mean() * 0.299) / 255.0)
        else:
            lum = 0.2
        return self._buf, lum

    def release(self):
        if self._mem_dc:
            if self._old_bmp:
                gdi32.SelectObject(self._mem_dc, self._old_bmp)
                self._old_bmp = None
            if self._bmp:
                gdi32.DeleteObject(self._bmp)
                self._bmp = None
            gdi32.DeleteDC(self._mem_dc)
            self._mem_dc = None
        self._buf = None
        self._w = 0
        self._h = 0

    def __del__(self):
        self.release()
