"""
Ultra-fast Win32 Desktop Backdrop Capture + WDA_EXCLUDEFROMCAPTURE + Fullscreen Detection.
Captures ONLY the small strip behind the Dynamic Island without capturing the island itself.
"""
import ctypes
from ctypes import wintypes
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


def exclude_window_from_capture(hwnd: int) -> bool:
    """Make this window invisible to BitBlt / desktop capture so refraction never loops."""
    try:
        return bool(user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), wintypes.DWORD(WDA_EXCLUDEFROMCAPTURE)))
    except Exception:
        return False


def is_fullscreen_app_active(own_hwnd: int, screen_w: int, screen_h: int) -> bool:
    """Return True if another foreground window covers the entire primary monitor."""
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

        # Must cover full screen (allow 2px tolerance)
        covers_w = (rect.right - rect.left) >= (screen_w - 2)
        covers_h = (rect.bottom - rect.top) >= (screen_h - 2)
        if not (covers_w and covers_h and rect.left <= 2 and rect.top <= 2):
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

    def _ensure_surface(self, w: int, h: int):
        if w == self._w and h == self._h and self._mem_dc:
            return
        self.release()
        self._w = max(1, w)
        self._h = max(1, h)

        screen_dc = user32.GetDC(0)
        self._mem_dc = gdi32.CreateCompatibleDC(screen_dc)

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self._w
        bmi.bmiHeader.biHeight = -self._h  # top-down DIB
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

    def capture(self, x: int, y: int, w: int, h: int):
        """
        Capture physical screen rectangle (x, y, w, h).
        Returns (bgra_numpy_array, average_luminance_0_to_1).
        """
        self._ensure_surface(w, h)
        screen_dc = user32.GetDC(0)
        gdi32.BitBlt(self._mem_dc, 0, 0, self._w, self._h, screen_dc, x, y, SRCCOPY)
        user32.ReleaseDC(0, screen_dc)

        # Fast subsampled perceived luminance (BGRA order)
        sample = self._buf[::8, ::8, :3]
        if sample.size > 0:
            # Y = 0.114*B + 0.587*G + 0.299*R
            lum = float((sample[:, :, 0].mean() * 0.114 + sample[:, :, 1].mean() * 0.587 + sample[:, :, 2].mean() * 0.299) / 255.0)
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
