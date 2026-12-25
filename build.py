# build.py
"""Build a standalone Omni (no Python needed for end users).

  python build.py                 -> dist/omni.dist/   (folder, fast startup)  [DEFAULT]
  python build.py --onefile       -> dist/omni.exe     (single file, slower startup)
  python build.py --with-browser  -> also bundle selenium + webdriver_manager so the
                                     built exe can render JS pages via AGENT_BROWSER=selenium
  python build.py --clean         -> wipe dist/ and the Nuitka cache first

Both outputs are fully self-contained: the end user does NOT need Python,
pip, or any of the project's dependencies installed.

Modes supported by the built binary:
  omni            GUI launcher (Terminal chat / Web UI / Single prompt buttons)
  omni chat       terminal chat
  omni ui         web UI (opens browser)
  omni run "..."  one-shot task
  omni check      test keys
  omni provider   key management

Notes
-----
* `--standalone` (always on) is what makes `sys.argv[0]` inside the frozen
  exe point at `omni.exe` rather than the embedded `python.exe`. The
  launcher's "Terminal chat" button relies on this: it re-execs
  `sys.argv[0]` with `chat` to open a real console window. Under
  `--onefile`, `sys.argv[0]` still resolves to the original exe, so
  re-exec works there too.
* `--windows-console-mode=force` (Windows) keeps a console attached to the
  parent so the CLI modes (`run`, `check`, `provider`) print to it, and so
  the child console spawned by "Terminal chat" inherits a working stdin.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from agent import __version__ as VERSION  # noqa: E402


def _have_tk():
    try:
        import tkinter, _tkinter  # noqa: F401
        return True
    except Exception:
        return False


def ensure_nuitka():
    try:
        import nuitka  # noqa: F401
    except ImportError:
        print("Installing Nuitka and its helpers…")
        subprocess.check_call([sys.executable, "-m", "pip", "install",
                               "-r", str(ROOT / "requirements-build.txt")])


def ensure_requirements():
    # 32-bit Windows can't build lancedb/pyarrow (no wheels, native code
    # doesn't target i686-pc-windows-msvc). Use the reduced requirements
    # there; the agent's vector memory degrades gracefully.
    is_x86 = (os.name == "nt"
              and sys.maxsize <= 2**32)
    req = ROOT / ("requirements-x86.txt" if is_x86 else "requirements.txt")
    if not req.exists():
        req = ROOT / "requirements.txt"
    if req.exists():
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-r", str(req)])


def have_compiler():
    if os.name == "nt":
        return shutil.which("cl.exe") is not None or shutil.which("gcc.exe") is not None
    return shutil.which("gcc") is not None or shutil.which("clang") is not None


def clean():
    for p in (ROOT / "dist", ROOT / "omni.build", ROOT / "omni.dist",
              ROOT / "omni.onefile-build"):
        if p.exists():
            print("removing", p)
            shutil.rmtree(p, ignore_errors=True)


def build(onefile=False, with_browser=False):
    entry = ROOT / "omni_entry.py"
    if not entry.exists():
        sys.exit("omni_entry.py not found at project root")

    cmd = [
        sys.executable, "-m", "nuitka",
        "--standalone",                       # ALWAYS standalone (self-contained)
        "--assume-yes-for-downloads",
        "--include-package=agent",
        # --- static data
        "--include-data-files=agent/web/index.html=agent/web/index.html",
        "--include-data-files=agent/web/icon-192.png=agent/web/icon-192.png",
        "--include-data-files=agent/web/icon-512.png=agent/web/icon-512.png",
        "--include-data-files=agent/web/favicon.svg=agent/web/favicon.svg",
        "--include-data-files=agent/web/favicon-32.png=agent/web/favicon-32.png",
        "--include-data-files=agent/web/app.css=agent/web/app.css",
        "--include-data-files=agent/web/app.js=agent/web/app.js",
        "--include-data-files=agent/web/temml.min.js=agent/web/temml.min.js",
        "--include-data-files=agent/web/schibsted.woff2=agent/web/schibsted.woff2",
        "--include-data-files=agent/web/plexmono.woff2=agent/web/plexmono.woff2",
        "--include-data-dir=licenses=licenses",
        "--include-data-dir=config=config",
        "--include-data-dir=workflows=workflows",
        "--output-filename=omni",
        "--output-dir=dist",
        "--nofollow-import-to=tests",
        "--nofollow-import-to=scripts",
        "--remove-output",
        "--company-name=Omni",
        "--product-name=Omni Agent",
    ]
    # Optional packages: only ask Nuitka for what is actually installed here
    # (tzdata, for example, is a Windows-only requirement; asking for it elsewhere is a fatal error).
    import importlib.util
    for pkg in ("docx", "openpyxl", "pptx", "lxml", "tzdata", "PIL", "pypdf", "pypdfium2", "pypdfium2_raw",
                *(() if sys.platform == "darwin" else ("pyautogui", "pyperclip"))):
        if importlib.util.find_spec(pkg) is not None:
            cmd.append(f"--include-package={pkg}")
            if pkg in ("docx", "pptx"):
                # Their blank-document templates; without them new files cannot be created.
                cmd.append(f"--include-package-data={pkg}")
        else:
            print(f"note: {pkg} is not installed here - not bundled")
    if sys.platform == "darwin":
        # pyobjc only works in an .app bundle, and Nuitka stops the build if it is
        # pulled in. Omni does not use it (agent/macgui.py); skip leftovers from an
        # older environment.
        cmd += [f"--nofollow-import-to={m}" for m in ("pyautogui", "pyperclip", "mouseinfo", "pymsgbox", "pyscreeze",
                                                      "Foundation", "AppKit", "Quartz", "objc", "rubicon")]
    if os.name == "nt":
        v4 = (VERSION.split(".") + ["0"] * 4)[:4]
        cmd += [f"--file-version={'.'.join(v4)}", f"--product-version={'.'.join(v4)}"]
    # The GUI launcher needs tkinter; headless Linux runners and Termux lack it,
    # and the CLI/web modes work without it.
    if _have_tk():
        cmd += ["--enable-plugin=tk-inter", "--include-module=tkinter", "--include-module=tkinter.ttk",
                "--include-module=tkinter.font", "--include-module=tkinter.messagebox",
                "--include-module=tkinter.filedialog", "--include-module=_tkinter"]
    else:
        print("note: tkinter not available - building without the GUI launcher (CLI and web UI are unaffected)")

    if os.name == "nt":
        icon = ROOT / "assets" / "omni.ico"
        if icon.exists():
            cmd.append(f"--windows-icon-from-ico={icon}")
        else:
            print(f"WARNING: {icon} not found — the exe will use the default icon.")
    if with_browser:
        # Opt-in: bundle Selenium so the shipped exe can render JS pages.
        # Grows the build by ~30 MB. See README §9.3.
        cmd += [
            "--include-package=selenium",
            "--include-package=webdriver_manager",
        ]
    if onefile:
        cmd.append("--onefile")               # optional: also pack into one file
    if os.name == "nt":
        # Console mode: keep a console window attached to the process. On Windows
        # a console-less build would still work (the GUI has its own window), but
        # the terminal-chat mode spawns its own console anyway and the CLI modes
        # (run/check/provider) print to stdout, so we keep the console for those.
        cmd.append("--windows-console-mode=force")
    cmd.append(str(entry))

    print("\nNuitka command:\n  " + " ".join(cmd) + "\n")
    print("Building (this takes a few minutes)…\n")
    subprocess.check_call(cmd, cwd=ROOT)

    # Debug: list dist folder
    if (ROOT / "dist").exists():
        print(f"\nContents of {ROOT / 'dist'}:")
        for p in (ROOT / "dist").iterdir():
            print(f"  {p.name} ({'dir' if p.is_dir() else 'file'})")

    # Nuitka names the .dist folder after the entry script (omni_entry.py)
    # unless --output-filename is used.
    if not onefile:
        # Try to find the dist folder regardless of its name
        old_dir = ROOT / "dist" / "omni_entry.dist"
        new_dir = ROOT / "dist" / "omni.dist"

        if not new_dir.exists() and old_dir.exists():
            print(f"Renaming {old_dir.name} to {new_dir.name}")
            old_dir.rename(new_dir)
        elif not new_dir.exists():
            # Look for ANY .dist folder in dist/
            for p in (ROOT / "dist").iterdir():
                if p.is_dir() and p.name.endswith(".dist"):
                    print(f"Found alternative dist folder: {p.name}. Renaming to {new_dir.name}")
                    p.rename(new_dir)
                    break
        dst = new_dir / ("omni.exe" if os.name == "nt" else "omni")
        if not dst.exists():
            for old_exe in ("omni_entry.exe", "omni.exe", "omni.bin", "omni_entry.bin", "omni_entry"):
                src = new_dir / old_exe
                if src.exists() and src != dst:
                    src.rename(dst)
                    break
        if not dst.exists():
            sys.exit(f"build finished but {dst} is missing; files: {[p.name for p in new_dir.iterdir()][:20]}")
        if os.name != "nt":
            dst.chmod(0o755)

    if onefile:
        exe = ROOT / "dist" / ("omni.exe" if os.name == "nt" else "omni")
        print(f"\nDone.  Single-file build:\n  {exe}\n")
        print(f"  {exe}           launcher GUI (Terminal chat / Web UI / Single prompt)")
        print(f"  {exe} chat      terminal chat (no GUI)")
        print(f"  {exe} ui        web UI")
    else:
        d = ROOT / "dist" / "omni.dist"
        exe = d / ("omni.exe" if os.name == "nt" else "omni")
        print(f"\nDone.  Folder build (fast startup):\n  {d}\n")
        print(f"  {exe}           launcher GUI (Terminal chat / Web UI / Single prompt)")
        print(f"  {exe} chat      terminal chat (no GUI)")
        print(f"  {exe} ui        web UI")
        print("\nShip the whole 'omni.dist' folder (zip it). The user runs omni.exe inside it.")
    if with_browser:
        print("\nThis build includes Selenium — AGENT_BROWSER=selenium will work at runtime.")


if __name__ == "__main__":
    if "--clean" in sys.argv:
        clean()
    onefile = "--onefile" in sys.argv
    with_browser = "--with-browser" in sys.argv
    if not have_compiler():
        print("WARNING: no C compiler detected.")
        if os.name == "nt":
            print("  Install 'Visual Studio Build Tools' with the 'Desktop development with C++'")
            print("  workload, or install MinGW-w64. Nuitka needs one of them.")
        else:
            print("  Install gcc/clang (build-essential / xcode-select --install).")
        if input("Continue anyway? [y/N] ").strip().lower() != "y":
            sys.exit(1)
    ensure_nuitka()
    ensure_requirements()
    build(onefile=onefile, with_browser=with_browser)