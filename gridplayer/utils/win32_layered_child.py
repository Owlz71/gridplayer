"""Windows: a see-through child window kept where Qt puts it.

Qt draws a window with alpha by UpdateLayeredWindowIndirect, which moves it
too: to the window's place in native pixels, worked out as a top-level
window's is, from its screen's origin (qwindowsbackingstore.cpp). The
overlay over a hardware video is a child window of its cell
(OverlayBlockChild), whose place is in the cell. On a scaled screen that
doesn't start at 0, every paint put it outside the cell: on a 150% screen
right of a 1920 wide one, at (0 - 1920) * 1.5 + 1920 = -960, and the
controls were gone or cut off. Qt places a child window rightly as it
moves or resizes it: the call in its windows plugin's import table is
pointed here, where a child window is drawn and left where it is.
"""

import ctypes
import functools
import logging
import struct
from ctypes import wintypes

_log = logging.getLogger(__name__)

PLUGIN = "qwindows.dll"
_DLL = b"user32.dll"
_FUNCTION = b"UpdateLayeredWindowIndirect"
_FUNCTION_DIRECT = b"UpdateLayeredWindow"

_PE32_PLUS = 0x20B
_GWL_STYLE = -16
_WS_CHILD = 0x40000000
_PAGE_READWRITE = 0x04


class _UpdateInfo(ctypes.Structure):
    """UPDATELAYEREDWINDOWINFO"""

    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hdcDst", wintypes.HDC),
        ("pptDst", ctypes.c_void_p),
        ("psize", ctypes.c_void_p),
        ("hdcSrc", wintypes.HDC),
        ("pptSrc", ctypes.c_void_p),
        ("crKey", wintypes.DWORD),
        ("pblend", ctypes.c_void_p),
        ("dwFlags", wintypes.DWORD),
        ("prcDirty", ctypes.c_void_p),
    ]


_Update = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, ctypes.POINTER(_UpdateInfo))
_UpdateDirect = ctypes.WINFUNCTYPE(
    wintypes.BOOL,
    wintypes.HWND,
    wintypes.HDC,
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.HDC,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
)

_user32 = ctypes.WinDLL("user32")
_user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.GetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int)

# Windows' own (or a previous hook's), called on from ours
_original = None
_original_direct = None


def _is_child(hwnd) -> bool:
    return bool(_user32.GetWindowLongPtrW(hwnd, _GWL_STYLE) & _WS_CHILD)


def _update(hwnd, info):
    if info and _is_child(hwnd):
        staying = _UpdateInfo.from_buffer_copy(info.contents)
        staying.pptDst = None
        return _original(hwnd, ctypes.byref(staying))

    return _original(hwnd, info)


def _update_direct(
    hwnd, hdc_dst, ppt_dst, psize, hdc_src, ppt_src, cr_key, pblend, flags
):
    if _is_child(hwnd):
        ppt_dst = None

    return _original_direct(
        hwnd, hdc_dst, ppt_dst, psize, hdc_src, ppt_src, cr_key, pblend, flags
    )


# the import table points at them: kept for as long as the process runs
_hook = _Update(_update)
_hook_direct = _UpdateDirect(_update_direct)


def _patch_import(kernel32, base: int, function: bytes, hook_fn, fn_type, set_original):
    """Redirect `function` in `base`'s import table to `hook_fn`.

    Chains to whatever callable is already in the slot so a third-party hook
    installed earlier does not defeat the fix.
    """

    slot = import_slot(base, _DLL, function)
    pointer = ctypes.c_void_p.from_address(slot)
    hook = ctypes.cast(hook_fn, ctypes.c_void_p).value

    if pointer.value == hook:
        return

    if not pointer.value:
        raise ValueError(f"{function.decode()} import slot is null")

    # Set the chain target before exposing our hook in the import table.
    set_original(fn_type(pointer.value))

    old = wintypes.DWORD()
    size = ctypes.sizeof(ctypes.c_void_p)
    if not kernel32.VirtualProtect(slot, size, _PAGE_READWRITE, ctypes.byref(old)):
        raise OSError(f"VirtualProtect error {ctypes.get_last_error()}")

    pointer.value = hook
    kernel32.VirtualProtect(slot, size, old.value, ctypes.byref(old))


@functools.cache
def keep_layered_children_in_place(module_name: str = PLUGIN) -> bool:
    """Point the loaded module's layered-window calls at ours, once.
    Whether the primary UpdateLayeredWindowIndirect call was redirected."""

    def set_indirect(fn):
        global _original
        _original = fn

    def set_direct(fn):
        global _original_direct
        _original_direct = fn

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p
    kernel32.GetModuleHandleW.argtypes = (ctypes.c_wchar_p,)
    kernel32.VirtualProtect.argtypes = (
        ctypes.c_void_p,
        ctypes.c_size_t,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )

    base = kernel32.GetModuleHandleW(module_name)
    if not base:
        # another platform plugin: offscreen, say
        return False

    try:
        _patch_import(kernel32, base, _FUNCTION, _hook, _Update, set_indirect)
    except (ValueError, OSError) as err:
        _log.warning(f"Overlays drawn as Qt does: {err}")
        return False

    try:
        _patch_import(
            kernel32, base, _FUNCTION_DIRECT, _hook_direct, _UpdateDirect, set_direct
        )
    except (ValueError, OSError):
        pass

    _log.info("Overlays over hardware video kept in their cells")

    return True


def import_slot(base: int, dll: bytes, function: bytes) -> int:
    """Where the loaded 64-bit module keeps the address of a function it
    imports by name, read from its import table in memory."""

    def read(rva, fmt):
        return struct.unpack_from(fmt, ctypes.string_at(base + rva, 8))[0]

    pe = read(0x3C, "<I")
    if read(pe + 24, "<H") != _PE32_PLUS:
        raise ValueError("not a 64-bit module")

    # the optional header's data directory 1: the import table
    descriptor = read(pe + 24 + 120, "<I")

    while descriptor:
        lookup = read(descriptor, "<I")
        name = read(descriptor + 12, "<I")
        addresses = read(descriptor + 16, "<I")
        if not name:
            break
        if lookup and ctypes.string_at(base + name).lower() == dll.lower():
            # the lookup table names each one, the address table beside it
            # holds its address once loaded
            for i in range(0x10000):
                entry = read(lookup + 8 * i, "<Q")
                if not entry:
                    break
                # by name, not by ordinal: a hint, then the name
                is_named = not entry >> 63
                if (
                    is_named
                    and ctypes.string_at(base + (entry & 0x7FFFFFFF) + 2) == function
                ):
                    return base + addresses + 8 * i
        descriptor += 20

    raise ValueError(f"{function.decode()} not imported from {dll.decode()}")
