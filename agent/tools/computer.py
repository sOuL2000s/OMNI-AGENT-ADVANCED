# agent/tools/computer.py
"""computer: see the screen and use the mouse and keyboard, like a person.

Needs `pip install pyautogui pillow` (both are in requirements.txt); macOS
needs only pillow (see agent/macgui.py). On macOS grant Screen Recording and Accessibility permission to the terminal or app that
runs Omni. Slam the mouse into a corner of the screen to abort any action.
"""
import io
import os
import sys
import time

from .registry import tool, attach_image, get_cancel
from .browser import shot_path
from ..safety import confirm

MAX_W = 1366
ACTIONS = ["screenshot", "zoom", "click", "double_click", "right_click", "move", "drag", "type", "key", "scroll", "wait"]
_mac = None
_state = {"scale": 1.0, "size": None}


def _gui():
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
    if sys.platform == "darwin":
        global _mac
        if _mac is None:
            from ..macgui import MacGui
            try:
                _mac = MacGui()
            except (OSError, AttributeError) as e:
                raise ValueError(f"macOS desktop control is not available: {e}")
        return _mac
    try:
        if "pyautogui" not in sys.modules:
            import importlib.util
            if importlib.util.find_spec("tkinter") is None:
                sys.modules.setdefault("mouseinfo", None)    # optional helper that exits without tkinter
        import pyautogui
    except ImportError:
        raise ValueError("Desktop control needs pyautogui: pip install pyautogui pillow")
    except (Exception, SystemExit) as e:
        raise ValueError(f"No desktop is available on this machine ({type(e).__name__}). For websites use the browser tool.")
    pyautogui.PAUSE = 0.05
    return pyautogui


def _grab():
    from PIL import ImageGrab
    try:
        return ImageGrab.grab()
    except Exception as e:
        extra = " On macOS allow Screen Recording for the app running Omni." if sys.platform == "darwin" else ""
        raise ValueError(f"the screen could not be captured ({e}).{extra}")


def _shoot(cfg, region=None):
    g = _gui()
    im = _grab()
    w, h = g.size()
    px = im.size[0] / w                      # Retina screens capture 2x pixels
    scale = min(1.0, MAX_W / w)
    _state.update(scale=scale, size=(round(w * scale), round(h * scale)))
    f = shot_path(cfg, "screen")
    if region:
        x0, y0, x1, y1 = [v / scale * px for v in region]
        crop = im.crop((int(min(x0, x1)), int(min(y0, y1)), int(max(x0, x1)), int(max(y0, y1))))
        k = min(3.0, 1400 / max(crop.size[0], 1))
        crop.resize((max(1, int(crop.size[0] * k)), max(1, int(crop.size[1] * k)))).convert("RGB").save(f)
        attach_image(f, "screen zoom")
        return f"Zoomed view of region {region}. For clicking, keep using full-screenshot coordinates."
    im.convert("RGB").resize(_state["size"]).save(f)
    attach_image(f, "screen screenshot")
    return (f"The screen is shown as a {_state['size'][0]}x{_state['size'][1]} image. "
            "Coordinates are pixels in that image, from the top left.")


@tool("computer",
      "Control the desktop of this computer: see the screen, move the mouse, click, type, press keys. Use it for apps "
      "that have no command line or file you can edit; for websites prefer `browser`, for files and commands prefer the "
      "other tools. Always start with action=screenshot. x,y are pixels in the latest screenshot. Every action returns a "
      "fresh screenshot: check that it did what you wanted before the next one. Actions: screenshot, zoom(x,y,x2,y2), "
      "click(x,y), double_click, right_click, move, drag(x,y,x2,y2), type(text), key(keys like ctrl+s, enter), "
      "scroll(x,y,amount; negative is down), wait(seconds).",
      {"action": {"type": "string", "enum": ACTIONS},
       "x": {"type": "integer"}, "y": {"type": "integer"}, "x2": {"type": "integer"}, "y2": {"type": "integer"},
       "text": {"type": "string"}, "keys": {"type": "string"},
       "amount": {"type": "integer"}, "seconds": {"type": "number"}},
      ["action"])
def computer(cfg, action="screenshot", x=None, y=None, x2=None, y2=None, text="", keys="", amount=-5, seconds=1):
    action = (action or "").strip().lower().replace("left_click", "click")
    if action not in ACTIONS:
        return f"ERROR: unknown action {action!r}. Use one of: {', '.join(ACTIONS)}"
    g = _gui()
    if action == "screenshot":
        confirm(cfg, "Look at your screen (take a screenshot)", tool="computer")
        return _shoot(cfg)
    if action == "zoom":
        if None in (x, y, x2, y2):
            return "ERROR: zoom needs x, y, x2, y2"
        return _shoot(cfg, (x, y, x2, y2))
    if action == "wait":
        end = time.time() + max(0.1, min(float(seconds or 1), 60))
        c = get_cancel()
        while time.time() < end and not (c is not None and c.is_set()):
            time.sleep(0.1)
        return _shoot(cfg)
    if _state["size"] is None:
        return "ERROR: take a screenshot first so coordinates have a meaning."
    needs_xy = action in ("click", "double_click", "right_click", "move", "drag")
    if needs_xy and (x is None or y is None):
        return f"ERROR: {action} needs x and y"

    def pt(a, b):
        sw, sh = _state["size"]
        if not (0 <= a <= sw and 0 <= b <= sh):
            raise ValueError(f"({a}, {b}) is outside the screenshot ({sw}x{sh})")
        return a / _state["scale"], b / _state["scale"]

    desc = {"type": f"type {text[:120]!r}", "key": f"press {keys or text}",
            "drag": f"drag ({x},{y}) to ({x2},{y2})", "scroll": f"scroll {amount}"}.get(action, f"{action} at ({x}, {y})")
    confirm(cfg, f"On your desktop: {desc}", tool="computer")
    try:
        if action == "click":
            g.click(*pt(x, y))
        elif action == "double_click":
            g.doubleClick(*pt(x, y))
        elif action == "right_click":
            g.rightClick(*pt(x, y))
        elif action == "move":
            g.moveTo(*pt(x, y))
        elif action == "drag":
            if x2 is None or y2 is None:
                return "ERROR: drag needs x2 and y2"
            g.moveTo(*pt(x, y))
            g.dragTo(*pt(x2, y2), duration=0.4, button="left")
        elif action == "scroll":
            if x is not None and y is not None:
                g.moveTo(*pt(x, y))
            g.scroll(int(amount or -5) * (120 if os.name == "nt" else 1))
        elif action == "type":
            if text.isascii() or sys.platform == "darwin":
                g.write(text, interval=0.01)
            else:                            # layouts cannot type every character: paste instead
                import pyperclip
                pyperclip.copy(text)
                g.hotkey("ctrl", "v")
        elif action == "key":
            names = {"cmd": "command", "meta": "win", "super": "win", "windows": "win", "control": "ctrl",
                     "return": "enter", "escape": "esc", "arrowup": "up", "arrowdown": "down",
                     "arrowleft": "left", "arrowright": "right"}
            combo = [names.get(k.strip().lower(), k.strip().lower()) for k in (keys or text).replace(" ", "+").split("+") if k.strip()]
            bad = [k for k in combo if k not in g.KEYBOARD_KEYS]
            if bad or not combo:
                return f"ERROR: unknown key(s): {', '.join(bad) or '(none given)'}"
            g.hotkey(*combo)
    except g.FailSafeException:
        return "ERROR: stopped. The user moved the mouse to a screen corner, which aborts desktop control. Do not retry; ask them."
    time.sleep(0.5)
    return f"Done: {desc}. " + _shoot(cfg)
