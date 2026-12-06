"""Win32 helpers to see and act on a window without bringing it to the front.

- capture(): PrintWindow(PW_RENDERFULLCONTENT) renders a window into a bitmap
  even when other windows cover it. A minimized window is restored for a moment
  without activation, fully transparent and without animation, captured, then
  minimized again, so nothing visible changes on screen and focus stays put.
- post_click(): sends mouse messages straight to the child window under a point,
  without moving the real cursor. Works for classic Win32/MFC controls (WinCC
  Explorer, its editors); WPF and some custom-drawn controls ignore posted mouse
  messages, so callers should prefer UI Automation patterns for those.
"""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

from PIL import Image as PILImage

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")

HWND, HDC, HBITMAP, HGDIOBJ = wintypes.HWND, wintypes.HDC, wintypes.HBITMAP, wintypes.HGDIOBJ

user32.GetWindowRect.argtypes = [HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowDC.argtypes = [HWND]
user32.GetWindowDC.restype = HDC
user32.ReleaseDC.argtypes = [HWND, HDC]
user32.PrintWindow.argtypes = [HWND, HDC, wintypes.UINT]
user32.PrintWindow.restype = wintypes.BOOL
user32.IsIconic.argtypes = [HWND]
user32.IsWindow.argtypes = [HWND]
user32.IsWindowVisible.argtypes = [HWND]
user32.ShowWindow.argtypes = [HWND, ctypes.c_int]
user32.GetWindowLongPtrW.argtypes = [HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetLayeredWindowAttributes.argtypes = [HWND, ctypes.POINTER(wintypes.COLORREF),
                                              ctypes.POINTER(ctypes.c_ubyte), ctypes.POINTER(wintypes.DWORD)]
user32.SetLayeredWindowAttributes.argtypes = [HWND, wintypes.COLORREF, ctypes.c_ubyte, wintypes.DWORD]
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = HWND
user32.GetAncestor.argtypes = [HWND, wintypes.UINT]
user32.GetAncestor.restype = HWND
user32.ScreenToClient.argtypes = [HWND, ctypes.POINTER(wintypes.POINT)]
user32.ChildWindowFromPointEx.argtypes = [HWND, wintypes.POINT, wintypes.UINT]
user32.ChildWindowFromPointEx.restype = HWND
user32.PostMessageW.argtypes = [HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.GetForegroundWindow.restype = HWND
gdi32.CreateCompatibleDC.argtypes = [HDC]
gdi32.CreateCompatibleDC.restype = HDC
gdi32.CreateCompatibleBitmap.argtypes = [HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = HBITMAP
gdi32.SelectObject.argtypes = [HDC, HGDIOBJ]
gdi32.SelectObject.restype = HGDIOBJ
gdi32.DeleteObject.argtypes = [HGDIOBJ]
gdi32.DeleteDC.argtypes = [HDC]
gdi32.GetDIBits.argtypes = [HDC, HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                            ctypes.c_void_p, wintypes.UINT]
dwmapi.DwmSetWindowAttribute.argtypes = [HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]

PW_RENDERFULLCONTENT = 0x2
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
user32.SetForegroundWindow.argtypes = [HWND]
LWA_ALPHA = 0x2
SW_SHOWNOACTIVATE = 4
SW_SHOWMINNOACTIVE = 7
DWMWA_TRANSITIONS_FORCEDISABLED = 3
GA_ROOT = 2
CWP_SKIPINVISIBLE = 0x1
CWP_SKIPTRANSPARENT = 0x4


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
        raise OSError(f"GetWindowRect failed for handle {hwnd}")
    return r.left, r.top, r.right, r.bottom


def is_minimized(hwnd: int) -> bool:
    return bool(user32.IsIconic(hwnd))


def is_foreground(hwnd: int) -> bool:
    return user32.GetForegroundWindow() == hwnd


def root_at(x: int, y: int) -> int | None:
    """Top-level window that is actually visible at screen point (x, y)."""
    h = user32.WindowFromPoint(wintypes.POINT(x, y))
    return user32.GetAncestor(h, GA_ROOT) if h else None


user32.GetDpiForWindow.argtypes = [HWND]
user32.GetDpiForWindow.restype = wintypes.UINT
user32.MonitorFromWindow.argtypes = [HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HMONITOR
_shcore = ctypes.WinDLL("shcore")
_shcore.GetDpiForMonitor.argtypes = [wintypes.HMONITOR, ctypes.c_int, ctypes.POINTER(wintypes.UINT),
                                     ctypes.POINTER(wintypes.UINT)]


def dpi_ratio(hwnd: int) -> float:
    """Monitor DPI / window DPI. >1 for DPI-unaware (or system-aware) windows on a scaled monitor:
    PrintWindow then renders them at their unscaled size, smaller than their on-screen rectangle."""
    try:
        win_dpi = user32.GetDpiForWindow(hwnd)
        mon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
        mx, my = wintypes.UINT(), wintypes.UINT()
        if win_dpi and _shcore.GetDpiForMonitor(mon, 0, ctypes.byref(mx), ctypes.byref(my)) == 0 and mx.value:
            return mx.value / win_dpi
    except Exception:
        pass
    return 1.0


def _print_window(hwnd: int) -> PILImage.Image:
    """Render the window; the result always has the size of its physical on-screen rectangle,
    so image pixels map 1:1 to screen pixels."""
    left, top, right, bottom = window_rect(hwnd)
    w, h = right - left, bottom - top
    if w <= 0 or h <= 0:
        raise OSError(f"Window {hwnd} has an empty rectangle")
    hdc_win = user32.GetWindowDC(hwnd)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_win)
    bmp = gdi32.CreateCompatibleBitmap(hdc_win, w, h)
    old = gdi32.SelectObject(hdc_mem, bmp)
    try:
        if not user32.PrintWindow(hwnd, hdc_mem, PW_RENDERFULLCONTENT):
            raise OSError("PrintWindow failed")
        bmi = BITMAPINFOHEADER(biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=w, biHeight=-h,
                               biPlanes=1, biBitCount=32, biCompression=0)
        buf = ctypes.create_string_buffer(w * h * 4)
        if not gdi32.GetDIBits(hdc_mem, bmp, 0, h, buf, ctypes.byref(bmi), 0):
            raise OSError("GetDIBits failed")
        img = PILImage.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1).copy()
        ratio = dpi_ratio(hwnd)
        if abs(ratio - 1.0) > 0.01:
            # DPI-virtualized window: content was drawn at logical size in the top-left corner.
            lw, lh = min(w, round(w / ratio)), min(h, round(h / ratio))
            img = img.crop((0, 0, lw, lh)).resize((w, h), PILImage.LANCZOS)
        return img
    finally:
        gdi32.SelectObject(hdc_mem, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(hwnd, hdc_win)


def _set_transitions(hwnd: int, disabled: bool) -> None:
    val = ctypes.c_int(1 if disabled else 0)
    dwmapi.DwmSetWindowAttribute(hwnd, DWMWA_TRANSITIONS_FORCEDISABLED, ctypes.byref(val), ctypes.sizeof(val))


def capture(hwnd: int, settle: float = 0.6) -> tuple[PILImage.Image, tuple[int, int, int, int], bool]:
    """Render a window without bringing it forward.

    Returns (image, window rect at capture time, was_minimized). For a minimized
    window the rect is its restored position (where it will be when restored).
    """
    if not user32.IsWindow(hwnd):
        raise OSError(f"No window with handle {hwnd}")
    if not is_minimized(hwnd):
        return _print_window(hwnd), window_rect(hwnd), False

    ex = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    had_layered = bool(ex & WS_EX_LAYERED)
    key, alpha, flags = wintypes.COLORREF(), ctypes.c_ubyte(255), wintypes.DWORD(0)
    if had_layered:
        user32.GetLayeredWindowAttributes(hwnd, ctypes.byref(key), ctypes.byref(alpha), ctypes.byref(flags))
    fg_before = user32.GetForegroundWindow()
    _set_transitions(hwnd, True)
    try:
        # NOACTIVATE: restoring a minimized window would otherwise make it the active window.
        user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex | WS_EX_LAYERED | WS_EX_NOACTIVATE)
        if not user32.SetLayeredWindowAttributes(hwnd, 0, 1, LWA_ALPHA):
            raise OSError("Cannot make the window transparent (is it running elevated?); "
                          "restore it with focus_window instead.")
        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        time.sleep(settle)  # let the application repaint after restore
        img, rect = _print_window(hwnd), window_rect(hwnd)
    finally:
        user32.ShowWindow(hwnd, SW_SHOWMINNOACTIVE)
        if had_layered:
            user32.SetLayeredWindowAttributes(hwnd, key, alpha.value, flags.value)
        user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex)  # also drops LAYERED if it was not there
        _set_transitions(hwnd, False)
        if fg_before and user32.GetForegroundWindow() != fg_before:
            user32.SetForegroundWindow(fg_before)  # give focus back if Windows moved it anyway
    return img, rect, True


def looks_blank(img: PILImage.Image) -> bool:
    """True if the capture is a single flat colour (app did not render for PrintWindow)."""
    lo_hi = img.convert("L").getextrema()
    return lo_hi[1] - lo_hi[0] < 4


# ------------------------------------------------------------ posted clicks

WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK = 0x200, 0x201, 0x202, 0x203
WM_RBUTTONDOWN, WM_RBUTTONUP, WM_RBUTTONDBLCLK = 0x204, 0x205, 0x206
MK_LBUTTON, MK_RBUTTON = 0x1, 0x2


def child_at(root: int, x: int, y: int) -> tuple[int, int, int]:
    """Deepest visible child window of `root` under screen point (x, y), with client coords."""
    hwnd = root
    while True:
        pt = wintypes.POINT(x, y)
        user32.ScreenToClient(hwnd, ctypes.byref(pt))
        child = user32.ChildWindowFromPointEx(hwnd, pt, CWP_SKIPINVISIBLE | CWP_SKIPTRANSPARENT)
        if not child or child == hwnd:
            return hwnd, pt.x, pt.y
        hwnd = child


def post_click(root: int, x: int, y: int, button: str = "left", double: bool = False,
               dpi_scale: bool = True) -> int:
    """Post a click to the child window under screen point (x, y). Returns the target hwnd.

    dpi_scale: convert to logical coordinates for DPI-unaware windows (right for plain
    WinForms/Win32). Some apps (TIA Portal's project tree) report DPI-unaware but hit-test
    in physical pixels: pass False for those (see app_quirks.json).
    """
    hwnd, cx, cy = child_at(root, x, y)
    ratio = dpi_ratio(hwnd)  # DPI-unaware windows expect unscaled (logical) client coordinates
    if dpi_scale and abs(ratio - 1.0) > 0.01:
        cx, cy = round(cx / ratio), round(cy / ratio)
    lp = (cy & 0xFFFF) << 16 | (cx & 0xFFFF)
    if button == "left":
        down, up, dbl, mk = WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK, MK_LBUTTON
    elif button == "right":
        down, up, dbl, mk = WM_RBUTTONDOWN, WM_RBUTTONUP, WM_RBUTTONDBLCLK, MK_RBUTTON
    else:
        raise ValueError(f"Unsupported button {button!r}")
    seq = [(WM_MOUSEMOVE, 0), (down, mk), (up, 0)]
    if double:
        seq += [(dbl, mk), (up, 0)]
    for msg, wp in seq:
        if not user32.PostMessageW(hwnd, msg, wp, lp):
            raise OSError(f"PostMessage failed ({ctypes.get_last_error()})")
        time.sleep(0.02)
    return hwnd
