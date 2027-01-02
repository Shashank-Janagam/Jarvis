"""Present a Tk window with per-pixel alpha on Windows."""
import ctypes as ct
from ctypes import wintypes as wt


class BitmapHeader(ct.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("width", wt.LONG), ("height", wt.LONG),
        ("planes", wt.WORD), ("bits", wt.WORD), ("compression", wt.DWORD),
        ("image_size", wt.DWORD), ("xppm", wt.LONG), ("yppm", wt.LONG),
        ("used", wt.DWORD), ("important", wt.DWORD),
    ]


class Blend(ct.Structure):
    _fields_ = [(key, ct.c_ubyte) for key in ("op", "flags", "opacity", "alpha")]


user = ct.WinDLL("user32", use_last_error=True)
gdi = ct.WinDLL("gdi32", use_last_error=True)
user.IsWindow.argtypes = [wt.HWND]
user.IsWindow.restype = wt.BOOL
user.GetParent.argtypes = [wt.HWND]
user.GetParent.restype = wt.HWND
user.GetWindowLongW.argtypes = [wt.HWND, ct.c_int]
user.SetWindowLongW.argtypes = [wt.HWND, ct.c_int, wt.LONG]
user.UpdateLayeredWindow.argtypes = [
    wt.HWND, wt.HDC, ct.POINTER(wt.POINT), ct.POINTER(wt.SIZE),
    wt.HDC, ct.POINTER(wt.POINT), wt.DWORD, ct.POINTER(Blend), wt.DWORD,
]
gdi.CreateCompatibleDC.argtypes = [wt.HDC]
gdi.CreateCompatibleDC.restype = wt.HDC
gdi.CreateDIBSection.argtypes = [
    wt.HDC, ct.POINTER(BitmapHeader), wt.UINT, ct.POINTER(ct.c_void_p), wt.HANDLE, wt.DWORD,
]
gdi.CreateDIBSection.restype = wt.HBITMAP
gdi.SelectObject.argtypes = [wt.HDC, wt.HANDLE]
gdi.SelectObject.restype = wt.HANDLE
gdi.DeleteObject.argtypes = [wt.HANDLE]
gdi.DeleteDC.argtypes = [wt.HDC]


def is_valid(hwnd) -> bool:
    """Return True when hwnd refers to an existing native window."""
    return bool(hwnd and user.IsWindow(hwnd))


def enable(root, click_through: bool = False, no_activate: bool = True):
    root.update_idletasks()
    hwnd = user.GetParent(root.winfo_id())
    # WS_EX_LAYERED | WS_EX_TOOLWINDOW; optional WS_EX_NOACTIVATE keeps background focus untouched when True.
    styles = user.GetWindowLongW(hwnd, -20) | 0x00080000 | 0x00000080
    if no_activate:
        styles |= 0x08000000
    else:
        styles &= ~0x08000000
    if click_through:
        styles |= 0x00000020
    user.SetWindowLongW(hwnd, -20, styles)
    return hwnd


# Reusable per-HWND DIBSection surface pool avoids CreateDIBSection/DeleteObject every animation frame
_DIB_POOL: dict[int, tuple[int, int, wt.HDC, wt.HBITMAP, wt.HANDLE, ct.c_void_p]] = {}


def _free_dib_entry(entry) -> None:
    _w, _h, dc, bmp, old, _bits = entry
    try:
        if old:
            gdi.SelectObject(dc, old)
    except Exception:
        pass
    try:
        if bmp:
            gdi.DeleteObject(bmp)
    except Exception:
        pass
    try:
        if dc:
            gdi.DeleteDC(dc)
    except Exception:
        pass


def release(hwnd) -> None:
    """Release any cached GDI DIB buffer associated with hwnd on window hide/destroy."""
    try:
        key = int(hwnd or 0)
    except Exception:
        return
    entry = _DIB_POOL.pop(key, None)
    if entry is not None:
        _free_dib_entry(entry)


def _get_dib_surface(hwnd: int, width: int, height: int):
    entry = _DIB_POOL.get(hwnd)
    if entry is not None:
        ew, eh, dc, bmp, old, bits = entry
        if ew == width and eh == height and dc and bmp and bits:
            return dc, bits
        _free_dib_entry(_DIB_POOL.pop(hwnd))

    dc = gdi.CreateCompatibleDC(None)
    if not dc:
        raise ct.WinError(ct.get_last_error())
    header = BitmapHeader(ct.sizeof(BitmapHeader), width, -height, 1, 32)
    bits = ct.c_void_p()
    bmp = old = None
    try:
        bmp = gdi.CreateDIBSection(dc, header, 0, ct.byref(bits), None, 0)
        if not bmp:
            raise ct.WinError(ct.get_last_error())
        old = gdi.SelectObject(dc, bmp)
        if not old:
            raise ct.WinError(ct.get_last_error())
        _DIB_POOL[hwnd] = (width, height, dc, bmp, old, bits)
        if len(_DIB_POOL) > 32:
            for stale_hw in [k for k in list(_DIB_POOL) if k != hwnd and not is_valid(k)]:
                st_ent = _DIB_POOL.pop(stale_hw, None)
                if st_ent is not None:
                    _free_dib_entry(st_ent)
        return dc, bits
    except Exception:
        if old:
            gdi.SelectObject(dc, old)
        if bmp:
            gdi.DeleteObject(bmp)
        gdi.DeleteDC(dc)
        raise


def present(hwnd, frame, left, top, opacity: int = 255):
    width, height = frame.size
    alpha_const = max(0, min(255, int(opacity)))
    # Top-down 32-bit DIB. Windows requires premultiplied BGRA.
    data = (frame if frame.mode == "RGBa" else frame.convert("RGBa")).tobytes("raw", "BGRa")
    hw_i = int(hwnd)
    dc, bits = _get_dib_surface(hw_i, width, height)
    ct.memmove(bits, data, len(data))
    if not user.UpdateLayeredWindow(hwnd, None, wt.POINT(round(left), round(top)), wt.SIZE(width, height),
                                    dc, wt.POINT(), 0, Blend(0, 0, alpha_const, 1), 2):
        # Retry once cleanly with a fresh DIB if display mode / DC changed
        release(hw_i)
        dc, bits = _get_dib_surface(hw_i, width, height)
        ct.memmove(bits, data, len(data))
        if not user.UpdateLayeredWindow(hwnd, None, wt.POINT(round(left), round(top)), wt.SIZE(width, height),
                                        dc, wt.POINT(), 0, Blend(0, 0, alpha_const, 1), 2):
            raise ct.WinError(ct.get_last_error())


def update_transform(hwnd, left: int, top: int, opacity: int = 255):
    """Hardware-composite layered window position and global alpha (~0.1ms) without re-uploading pixels."""
    alpha_const = max(0, min(255, int(opacity)))
    if not user.UpdateLayeredWindow(hwnd, None, wt.POINT(round(left), round(top)), None,
                                    None, None, 0, Blend(0, 0, alpha_const, 1), 2):
        raise ct.WinError(ct.get_last_error())
