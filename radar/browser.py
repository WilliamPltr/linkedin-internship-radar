"""Virtual screen (Xvfb), VNC/noVNC access for the manual login, and Chromium with a persistent profile."""
import logging
import os
import secrets as pysecrets
import shutil
import signal
import subprocess
import time
from pathlib import Path

from .common import BROWSER_PROFILE, DATA, DISPLAY

log = logging.getLogger("radar.browser")
SCREEN = (1920, 1080)
VNC_PORT = 5900
NOVNC_PORT = 6080
NOVNC_WEB = "/usr/share/novnc"


def chromium_path() -> str:
    """The same binary is used for the manual login and the runs: one browser fingerprint."""
    base = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or Path.home() / ".cache" / "ms-playwright")
    found = sorted(base.glob("chromium-*/chrome-linux*/chrome"))
    if not found:
        raise SystemExit("Chromium not found: run `.venv/bin/patchright install chromium`")
    return str(found[-1])


def chrome_flags(cfg: dict) -> list[str]:
    b = cfg["browser"]
    return [
        f"--lang={b['locale']}",
        f"--accept-lang={b['accept_language'].split(';')[0]}",
        # nothing may bypass the proxy: WebRTC (UDP) and QUIC are cut
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--disable-quic",
        "--password-store=basic",  # same cookie encryption for the login and the runs
        "--window-position=0,0",
        f"--window-size={SCREEN[0]},{SCREEN[1]}",
        "--no-first-run",
        "--no-default-browser-check",
    ]


def browser_env(cfg: dict) -> dict:
    e = dict(os.environ)
    lang = cfg["browser"]["locale"].replace("-", "_")
    e.update(DISPLAY=DISPLAY, TZ=cfg["browser"]["timezone"], LANG=f"{lang}.UTF-8", LANGUAGE=lang)
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY", "no_proxy"):
        e.pop(k, None)
    return e


class Xvfb:
    """A real (headed) Chromium on a virtual screen: headless browsers are much easier to tell apart."""

    def __init__(self):
        self.proc = None

    def __enter__(self):
        lock = Path(f"/tmp/.X{DISPLAY[1:]}-lock")
        if lock.exists():
            try:
                os.kill(int(lock.read_text().strip()), 0)
                return self  # already running
            except (ValueError, ProcessLookupError, PermissionError):
                lock.unlink(missing_ok=True)
        self.proc = subprocess.Popen(
            ["Xvfb", DISPLAY, "-screen", "0", f"{SCREEN[0]}x{SCREEN[1]}x24", "-nolisten", "tcp", "-ac"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            if lock.exists():
                break
            time.sleep(0.1)
        time.sleep(0.3)
        return self

    def __exit__(self, *a):
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class VncAccess:
    """x11vnc + noVNC, listening on 127.0.0.1 ONLY (reach it through an SSH tunnel)."""

    def __init__(self):
        self.procs = []
        self.password = pysecrets.token_urlsafe(6)[:8]

    def __enter__(self):
        pwfile = DATA / "vnc.pass"
        subprocess.run(["x11vnc", "-storepasswd", self.password, str(pwfile)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.chmod(pwfile, 0o600)
        self.procs.append(subprocess.Popen(
            ["x11vnc", "-display", DISPLAY, "-localhost", "-rfbport", str(VNC_PORT), "-rfbauth", str(pwfile),
             "-forever", "-shared", "-noxdamage", "-quiet"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(1)
        self.procs.append(subprocess.Popen(
            ["websockify", "--web", NOVNC_WEB, f"127.0.0.1:{NOVNC_PORT}", f"127.0.0.1:{VNC_PORT}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(1)
        return self

    def __exit__(self, *a):
        for p in reversed(self.procs):
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()


def launch_plain_chromium(cfg: dict, proxy_url: str | None, url: str) -> subprocess.Popen:
    """Chromium with NO automation protocol attached, for the manual login."""
    cmd = [chromium_path(), f"--user-data-dir={BROWSER_PROFILE}", *chrome_flags(cfg), url]
    if proxy_url:
        cmd.insert(2, f"--proxy-server={proxy_url}")
    return subprocess.Popen(cmd, env=browser_env(cfg), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)


def stop_chromium(proc: subprocess.Popen):
    """SIGTERM so that Chromium flushes its cookies to disk."""
    if proc.poll() is not None:
        return
    os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(15)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)


def launch_context(pw, cfg: dict, proxy_url: str | None):
    """Chromium driven by Patchright (a Playwright fork that does not expose automation flags), headed under Xvfb."""
    kw = dict(user_data_dir=str(BROWSER_PROFILE), executable_path=chromium_path(), headless=False,
              chromium_sandbox=cfg["browser"].get("sandbox", True), no_viewport=True,
              args=chrome_flags(cfg), env=browser_env(cfg))
    if proxy_url:
        kw["proxy"] = {"server": proxy_url}
    return pw.chromium.launch_persistent_context(**kw)


def missing_tools() -> list[str]:
    return [t for t in ("Xvfb", "x11vnc", "websockify") if not shutil.which(t)]
