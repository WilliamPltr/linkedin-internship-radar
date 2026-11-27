"""Manual login: a Chromium with no automation attached, shown in your own browser through noVNC."""
import logging
import os
import signal
import time

from .browser import NOVNC_PORT, VncAccess, Xvfb, launch_plain_chromium, stop_chromium
from .common import DATA, Lock, config, update_state
from .proxy import Network

log = logging.getLogger("radar.login")
PIDFILE = DATA / "login.pid"


def login(url: str = "https://www.linkedin.com/login"):
    cfg = config()
    with Lock(), Network(cfg) as net:
        log.info("network OK, exit IP %s", net.check())
        stop = {"flag": False}
        signal.signal(signal.SIGTERM, lambda *a: stop.update(flag=True))
        signal.signal(signal.SIGINT, lambda *a: stop.update(flag=True))
        PIDFILE.write_text(str(os.getpid()))
        try:
            with Xvfb(), VncAccess() as vnc:
                proc = launch_plain_chromium(cfg, net.browser_proxy, url)
                print(f"""
=== Server browser ready ===
1. From your computer:  ssh -N -L {NOVNC_PORT}:localhost:{NOVNC_PORT} <user>@<server>
   (or VS Code > Ports > Forward a Port > {NOVNC_PORT})
2. Open http://localhost:{NOVNC_PORT}/vnc.html?autoconnect=1&resize=scale
3. VNC password: {vnc.password}
4. Log in to LinkedIn yourself, then close the Chromium window (or run `radar login-stop`).
""", flush=True)
                while proc.poll() is None and not stop["flag"]:
                    time.sleep(1)
                stop_chromium(proc)
        finally:
            PIDFILE.unlink(missing_ok=True)
    update_state(blocked=None, last_login=time.time(), last_linkedin=time.time())
    log.info("login session closed; browser profile saved")


def login_stop():
    try:
        os.kill(int(PIDFILE.read_text()), signal.SIGTERM)
        print("Stopping; the browser closes cleanly.")
    except (FileNotFoundError, ProcessLookupError, ValueError):
        print("No login session in progress.")
