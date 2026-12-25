# agent/macgui.py
"""Mouse and keyboard on macOS through CoreGraphics, using only ctypes.

pyautogui needs pyobjc on a Mac, and pyobjc cannot be packed into a plain
command-line build (Nuitka insists on an .app bundle for it). The few system
calls Omni needs are declared here instead. The class offers the same names as
the parts of pyautogui that agent/tools/computer.py uses.
"""
import ctypes
import time

_KEYS = {c: i for i, c in enumerate("asdfhgzxcv")}
_KEYS.update({"b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22,
              "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34,
              "p": 35, "enter": 36, "return": 36, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44,
              "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49, "`": 50, "backspace": 51, "esc": 53, "escape": 53,
              "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109,
              "f11": 103, "f12": 111, "home": 115, "pageup": 116, "delete": 117, "end": 119, "pagedown": 121,
              "left": 123, "right": 124, "down": 125, "up": 126})
_MODS = {"shift": (56, 1 << 17), "ctrl": (59, 1 << 18), "alt": (58, 1 << 19), "option": (58, 1 << 19),
         "command": (55, 1 << 20), "win": (55, 1 << 20)}


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class FailSafe(Exception):
    """The mouse was pushed into a corner of the screen."""


def _load():
    """Load the frameworks and declare every signature (pointers are 64-bit)."""
    base = "/System/Library/Frameworks/"
    cg = ctypes.CDLL(base + "ApplicationServices.framework/ApplicationServices")
    cf = ctypes.CDLL(base + "CoreFoundation.framework/CoreFoundation")
    P, U32, I32 = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int32
    for lib, name, res, args in (
            (cg, "AXIsProcessTrusted", ctypes.c_bool, []),
            (cg, "CGMainDisplayID", U32, []),
            (cg, "CGDisplayPixelsWide", ctypes.c_size_t, [U32]),
            (cg, "CGDisplayPixelsHigh", ctypes.c_size_t, [U32]),
            (cg, "CGEventCreate", P, [P]),
            (cg, "CGEventGetLocation", _Point, [P]),
            (cg, "CGEventCreateMouseEvent", P, [P, U32, _Point, U32]),
            (cg, "CGEventCreateKeyboardEvent", P, [P, ctypes.c_uint16, ctypes.c_bool]),
            (cg, "CGEventKeyboardSetUnicodeString", None, [P, ctypes.c_ulong, P]),
            # the "2" variant is not variadic; the original breaks through ctypes on Apple Silicon
            (cg, "CGEventCreateScrollWheelEvent2", P, [P, U32, U32, I32, I32, I32]),
            (cg, "CGEventSetIntegerValueField", None, [P, U32, ctypes.c_int64]),
            (cg, "CGEventSetFlags", None, [P, ctypes.c_uint64]),
            (cg, "CGEventPost", None, [U32, P]),
            (cf, "CFRelease", None, [P])):
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = res, args
    return cg, cf


class MacGui:
    FailSafeException = FailSafe
    KEYBOARD_KEYS = sorted(set(_KEYS) | set(_MODS))

    def __init__(self, libs=None):
        self.cg, self.cf = libs or _load()

    def size(self):
        d = self.cg.CGMainDisplayID()
        return int(self.cg.CGDisplayPixelsWide(d)), int(self.cg.CGDisplayPixelsHigh(d))

    # ---- plumbing
    def _ready(self):
        if not self.cg.AXIsProcessTrusted():
            raise ValueError("macOS is blocking mouse and keyboard control. Open System Settings, Privacy & Security, "
                             "Accessibility, and allow the app that runs Omni (for example Terminal). Then try again.")
        ev = self.cg.CGEventCreate(None)
        at = self.cg.CGEventGetLocation(ev)
        self.cf.CFRelease(ev)
        w, h = self.size()
        if at.x in (0, w - 1) and at.y in (0, h - 1):
            raise FailSafe()

    def _post(self, ev, flags=None):
        if flags is not None:
            self.cg.CGEventSetFlags(ev, flags)
        self.cg.CGEventPost(0, ev)
        self.cf.CFRelease(ev)
        time.sleep(0.02)

    def _mouse(self, kind, x, y, button=0, count=0):
        ev = self.cg.CGEventCreateMouseEvent(None, kind, _Point(x, y), button)
        if count:
            self.cg.CGEventSetIntegerValueField(ev, 1, count)      # kCGMouseEventClickState
        self._post(ev)

    # ---- the pyautogui names computer.py uses
    def moveTo(self, x, y):
        self._ready()
        self._mouse(5, x, y)

    def click(self, x, y):
        self.moveTo(x, y)
        self._mouse(1, x, y, 0, 1)
        self._mouse(2, x, y, 0, 1)

    def doubleClick(self, x, y):
        self.click(x, y)
        self._mouse(1, x, y, 0, 2)
        self._mouse(2, x, y, 0, 2)

    def rightClick(self, x, y):
        self.moveTo(x, y)
        self._mouse(3, x, y, 1, 1)
        self._mouse(4, x, y, 1, 1)

    def dragTo(self, x, y, duration=0.4, button="left"):
        self._ready()
        ev = self.cg.CGEventCreate(None)
        a = self.cg.CGEventGetLocation(ev)
        self.cf.CFRelease(ev)
        self._mouse(1, a.x, a.y, 0, 1)
        for i in range(1, 21):
            self._mouse(6, a.x + (x - a.x) * i / 20, a.y + (y - a.y) * i / 20)
            time.sleep(duration / 20)
        self._mouse(2, x, y, 0, 1)

    def scroll(self, amount):
        self._ready()
        self._post(self.cg.CGEventCreateScrollWheelEvent2(None, 1, 1, int(amount), 0, 0))

    def _key(self, code, flags=0):
        for down in (True, False):
            self._post(self.cg.CGEventCreateKeyboardEvent(None, code, down), flags)

    def write(self, text, interval=0.01):
        """Type any Unicode text, whatever the keyboard layout is."""
        self._ready()
        for ch in text.replace("\r\n", "\n"):
            if ch in "\n\t":
                self._key(36 if ch == "\n" else 48)
                continue
            raw = ch.encode("utf-16-le")
            buf = (ctypes.c_uint16 * (len(raw) // 2)).from_buffer_copy(raw)
            for down in (True, False):
                ev = self.cg.CGEventCreateKeyboardEvent(None, 0, down)
                self.cg.CGEventKeyboardSetUnicodeString(ev, len(buf), ctypes.cast(buf, ctypes.c_void_p))
                self._post(ev, 0)

    def hotkey(self, *keys):
        self._ready()
        mods = [_MODS[k] for k in keys if k in _MODS]
        flags = 0
        for code, bit in mods:
            flags |= bit
            self._post(self.cg.CGEventCreateKeyboardEvent(None, code, True), flags)
        for k in keys:
            if k not in _MODS:
                self._key(_KEYS[k], flags)
        for code, bit in reversed(mods):
            flags &= ~bit
            self._post(self.cg.CGEventCreateKeyboardEvent(None, code, False), flags)
