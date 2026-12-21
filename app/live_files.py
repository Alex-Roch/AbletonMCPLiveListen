"""Windows bridge for Live 12's native Save command. No synthetic input."""

import asyncio
import ctypes
from pathlib import Path
import time

from bridge import check_copy
from listening import require
from versions import sha
import envelopes


def window(path):
    import win32api
    import win32gui
    import win32process

    windows = []

    def collect(hwnd, _):
        if win32gui.GetClassName(
            hwnd
        ) == "Ableton Live Window Class" and win32gui.IsWindowVisible(hwnd):
            windows.append(hwnd)

    win32gui.EnumWindows(collect, None)
    require(len(windows) == 1, "Need one visible Live window with a saved Set")
    hwnd = windows[0]
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    process = win32api.OpenProcess(0x410, False, pid)
    try:
        exe = Path(win32process.GetModuleFileNameEx(process, 0))
    finally:
        process.Close()
    title = win32gui.GetWindowText(hwnd)
    titles = (f"{path.stem} - {exe.stem}", f"{path.stem}* - {exe.stem}")
    require(
        exe.stem.startswith("Ableton Live 12 ")
        and title in titles
        and win32gui.IsWindowEnabled(hwnd),
        "Live window mismatch or dialog. Check Live before continuing.",
    )
    return hwnd, exe, title == titles[1]


def clean_window(path):
    import win32api

    _, exe, dirty = window(path)
    require(
        not dirty, "Unsaved changes. Save the verified remix before switching Sets."
    )
    require(
        Path(win32api.FindExecutable(str(path))[1]).samefile(exe),
        "Associate .als with the running Live build or use Save As",
    )


def select_save(items):
    # Command IDs can change as Live rebuilds its menu. Never cache one.
    matches = [
        cmd
        for cmd, title, state in items
        if title.replace("&", "") == "Save Live Set\tCtrl+S"
        and 0 < cmd < 65536
        and state >= 0
        and not state & 3
    ]
    require(len(matches) == 1, "Cannot identify an enabled Save Live Set command")
    return matches[0]


def save_command(hwnd):
    import win32gui as w
    import win32con as k

    menu = w.GetSubMenu(w.GetMenu(hwnd), 0)
    user = ctypes.WinDLL("user32", use_last_error=True)
    get_text = user.GetMenuStringW
    get_text.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_wchar_p,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    get_state = user.GetMenuState
    get_state.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
    items = []
    for i in range(w.GetMenuItemCount(menu)):
        buf = ctypes.create_unicode_buffer(256)
        get_text(menu, i, buf, len(buf), k.MF_BYPOSITION)
        items.append(
            (w.GetMenuItemID(menu, i), buf.value, get_state(menu, i, k.MF_BYPOSITION))
        )
    return select_save(items)


def send_save(hwnd, command):
    import win32gui as w
    import win32con as k

    # One synchronous request to that specific Live window, even in background.
    w.SendMessageTimeout(
        hwnd, k.WM_COMMAND, command, 0, k.SMTO_ABORTIFHUNG | k.SMTO_BLOCK, 10000
    )


async def checkpoint(b, expected_sha):
    """Caller holds the MCP lock and has verified the session and pending ticket."""
    path = b.expected
    before = b.song()
    check_copy(before, path)
    target = window(path)
    require(
        sha(path) == expected_sha, "Checkpoint changed on disk. Read targets again."
    )
    if not target[2]:
        return expected_sha
    command = save_command(target[0])
    previous = path.stat()
    current = b.song()
    check_copy(current, path)
    require(
        current["$id"] == before["$id"]
        and window(path) == target
        and sha(path) == expected_sha
        and save_command(target[0]) == command,
        "Set changed before Save",
    )
    b.mix_cache = b.candidate = None
    send_save(target[0], command)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        await asyncio.sleep(0.12)
        try:
            hwnd, _, dirty = window(path)
            info = path.stat()
            if dirty or (info.st_ino, info.st_mtime_ns) == (
                previous.st_ino,
                previous.st_mtime_ns,
            ):
                continue
            digest = sha(path)
            envelopes.read(path)
        except OSError:
            continue
        current = b.song()
        check_copy(current, path)
        require(
            current["$id"] == before["$id"]
            and hwnd == target[0]
            and window(path) == (hwnd, target[1], False)
            and sha(path) == digest,
            "Set changed during Save",
        )
        return digest
    raise RuntimeError("Save unconfirmed. Inspect Live before retrying.")
