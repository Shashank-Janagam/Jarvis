"""Present a Tk window with per-pixel alpha on Windows."""
import ctypes as ct
import uuid
from ctypes import wintypes as wt

from PIL import Image


class _GUID(ct.Structure):
    _fields_ = [("d1", ct.c_uint32), ("d2", ct.c_uint16), ("d3", ct.c_uint16), ("d4", ct.c_ubyte * 8)]


def _guid(text: str) -> _GUID:
    return _GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


def _taskbar_list_call(hwnd, slot: int) -> bool:
    """Invoke ITaskbarList slot (4=AddTab, 5=DeleteTab) safely via ole32 COM."""
    if not hwnd:
        return False
    ole32 = ct.WinDLL("ole32")
    ole32.CoInitialize(None)
    ptr = ct.c_void_p()
    clsid = _guid("{56FDF344-FD6D-11d0-958A-006097C9A090}")
    iid = _guid("{56FDF342-FD6D-11d0-958A-006097C9A090}")
    hr = ole32.CoCreateInstance(ct.byref(clsid), None, 1, ct.byref(iid), ct.byref(ptr))
    if hr != 0 or not ptr.value:
        return False
    try:
        vtbl = ct.cast(ptr, ct.POINTER(ct.POINTER(ct.c_void_p))).contents
        hr_init = ct.WINFUNCTYPE(ct.c_long, ct.c_void_p)(vtbl[3])
        if hr_init(ptr) != 0:
            return False
        fn = ct.WINFUNCTYPE(ct.c_long, ct.c_void_p, wt.HWND)(vtbl[slot])
        return fn(ptr, hwnd) == 0
    finally:
        vtbl = ct.cast(ptr, ct.POINTER(ct.POINTER(ct.c_void_p))).contents
        release = ct.WINFUNCTYPE(ct.c_ulong, ct.c_void_p)(vtbl[2])
        release(ptr)


def add_taskbar_tab(hwnd) -> bool:
    """Explicitly register a borderless layered HWND on the Windows taskbar."""
    return _taskbar_list_call(hwnd, 4)


def remove_taskbar_tab(hwnd) -> bool:
    """Remove a previously registered HWND from the Windows taskbar."""
    return _taskbar_list_call(hwnd, 5)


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
user.GetDC.argtypes = [wt.HWND]
user.GetDC.restype = wt.HDC
user.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
user.GetWindowLongW.argtypes = [wt.HWND, ct.c_int]
user.SetWindowLongW.argtypes = [wt.HWND, ct.c_int, wt.LONG]
user.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.UINT]
user.SetWindowPos.restype = wt.BOOL
user.ShowWindow.argtypes = [wt.HWND, ct.c_int]
user.ShowWindow.restype = wt.BOOL
user.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ct.c_int, ct.c_int, wt.UINT]
user.LoadImageW.restype = wt.HANDLE
user.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user.SendMessageW.restype = ct.c_ssize_t
user.DestroyIcon.argtypes = [wt.HANDLE]
user.DestroyIcon.restype = wt.BOOL
_ICON_HANDLES: list[int] = []


def set_app_user_model_id(app_id: str) -> bool:
    """Give this process its own Windows taskbar identity instead of python.exe."""
    try:
        shell32 = ct.WinDLL("shell32")
        shell32.SetCurrentProcessExplicitAppUserModelID.argtypes = [wt.LPCWSTR]
        shell32.SetCurrentProcessExplicitAppUserModelID.restype = ct.c_long
        return shell32.SetCurrentProcessExplicitAppUserModelID(str(app_id)) == 0
    except Exception:
        return False


def set_window_icon(hwnd, icon_path: str) -> bool:
    """Assign small & big native HICONs directly on the outer HWND via WM_SETICON."""
    if not hwnd or not icon_path:
        return False
    ok = False
    for icon_slot, px in ((0, 16), (1, 32)):  # ICON_SMALL=0, ICON_BIG=1
        hicon = user.LoadImageW(None, str(icon_path), 1, px, px, 0x00000010)  # IMAGE_ICON, LR_LOADFROMFILE
        if hicon:
            _ICON_HANDLES.append(int(hicon))
            user.SendMessageW(hwnd, 0x0080, icon_slot, int(hicon))  # WM_SETICON
            ok = True
    return ok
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
gdi.BitBlt.argtypes = [wt.HDC, ct.c_int, ct.c_int, ct.c_int, ct.c_int,
                       wt.HDC, ct.c_int, ct.c_int, wt.DWORD]


def screen_luma(left: int, top: int, width: int, height: int) -> Image.Image:
    """Sample just the overlay footprint instead of capturing every monitor."""
    screen = user.GetDC(None)
    if not screen:
        raise ct.WinError(ct.get_last_error())
    dc = bitmap = old = None
    try:
        dc = gdi.CreateCompatibleDC(screen)
        if not dc:
            raise ct.WinError(ct.get_last_error())
        header = BitmapHeader(ct.sizeof(BitmapHeader), width, -height, 1, 32)
        bits = ct.c_void_p()
        bitmap = gdi.CreateDIBSection(dc, header, 0, ct.byref(bits), None, 0)
        if not bitmap or not bits.value:
            raise ct.WinError(ct.get_last_error())
        old = gdi.SelectObject(dc, bitmap)
        if not old or not gdi.BitBlt(dc, 0, 0, width, height, screen, left, top, 0x00CC0020):
            raise ct.WinError(ct.get_last_error())
        gdi.GdiFlush()
        data = ct.string_at(bits, width * height * 4)
        return Image.frombytes("RGB", (width, height), data, "raw", "BGRX").convert("L")
    finally:
        if old:
            gdi.SelectObject(dc, old)
        if bitmap:
            gdi.DeleteObject(bitmap)
        if dc:
            gdi.DeleteDC(dc)
        user.ReleaseDC(None, screen)


def is_valid(hwnd) -> bool:
    """Return True when hwnd refers to an existing native window."""
    return bool(hwnd and user.IsWindow(hwnd))


def enable(root, click_through: bool = False, show_in_taskbar: bool = False, *, activatable: bool = False):
    root.update_idletasks()
    hwnd = user.GetParent(root.winfo_id())
    # WS_EX_LAYERED | WS_EX_NOACTIVATE keeps alpha & focus untouched; WS_EX_TRANSPARENT passes clicks through.
    # show_in_taskbar swaps WS_EX_TOOLWINDOW -> WS_EX_APPWINDOW so the main floating widget appears on the taskbar.
    styles = user.GetWindowLongW(hwnd, -20) | 0x00080000
    if not activatable:
        styles |= 0x08000000
    if show_in_taskbar:
        styles = (styles & ~0x00000080) | 0x00040000
    else:
        styles |= 0x00000080
    if click_through:
        styles |= 0x00000020
    user.SetWindowLongW(hwnd, -20, styles)
    if show_in_taskbar:
        # Refresh frame style only; never call ShowWindow before the first UpdateLayeredWindow or Windows rejects it (ERROR_INVALID_PARAMETER / 87).
        user.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020)
    return hwnd


def present(hwnd, frame, left, top):
    width, height = frame.size
    # Top-down 32-bit DIB. Windows requires premultiplied BGRA.
    data = frame.convert("RGBa").tobytes("raw", "BGRa")
    header = BitmapHeader(ct.sizeof(BitmapHeader), width, -height, 1, 32)
    bits = ct.c_void_p()
    dc = gdi.CreateCompatibleDC(None)
    if not dc:
        raise ct.WinError(ct.get_last_error())
    bitmap = old = None
    try:
        bitmap = gdi.CreateDIBSection(dc, header, 0, ct.byref(bits), None, 0)
        if not bitmap:
            raise ct.WinError(ct.get_last_error())
        old = gdi.SelectObject(dc, bitmap)
        if not old:
            raise ct.WinError(ct.get_last_error())
        ct.memmove(bits, data, len(data))
        if not user.UpdateLayeredWindow(hwnd, None, wt.POINT(left, top), wt.SIZE(width, height),
                                        dc, wt.POINT(), 0, Blend(0, 0, 255, 1), 2):
            raise ct.WinError(ct.get_last_error())
    finally:
        if old:
            gdi.SelectObject(dc, old)
        if bitmap:
            gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)
