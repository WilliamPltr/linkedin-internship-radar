"""Local proxy relay: Chromium -> 127.0.0.1:<random port> -> upstream proxy (with authentication).

Why a relay: Chromium cannot take proxy credentials on the command line, and the relay is the ONLY route
it knows. It can only talk to the upstream proxy, so if the proxy is down nothing goes out: there is no
silent fallback to the machine's own IP. Without PROXY_HOST in secrets.env the browser goes direct
(allowed only when [network] require_proxy = false).
"""
import asyncio
import base64
import json
import logging
import threading
import urllib.request

from .common import secrets

log = logging.getLogger("radar.proxy")
IP_ECHO = "https://api.ipify.org?format=json"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"


class ProxyDown(Exception):
    pass


def configured() -> bool:
    return bool(secrets().get("PROXY_HOST"))


class Relay:
    def __init__(self, host: str, port: int, user: str = "", password: str = ""):
        self.up = (host, int(port))
        self.auth = b"Basic " + base64.b64encode(f"{user}:{password}".encode()) if user else None
        self.port = None
        self.errors = 0
        self._loop = None
        self._ready = threading.Event()

    @classmethod
    def from_secrets(cls) -> "Relay":
        s = secrets()
        return cls(s["PROXY_HOST"], int(s.get("PROXY_PORT") or 8080), s.get("PROXY_USER", ""), s.get("PROXY_PASS", ""))

    # ---- lifecycle
    def start(self) -> "Relay":
        threading.Thread(target=self._run, daemon=True, name="relay").start()
        if not self._ready.wait(10):
            raise RuntimeError("local proxy relay did not start")
        return self

    def _run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        srv = self._loop.run_until_complete(asyncio.start_server(self._handle, "127.0.0.1", 0))
        self.port = srv.sockets[0].getsockname()[1]
        self._ready.set()
        try:
            self._loop.run_forever()
        finally:  # the daemon starts one relay per run: release the socket and the loop
            srv.close()
            for t in asyncio.all_tasks(self._loop):
                t.cancel()
            self._loop.run_until_complete(asyncio.sleep(0))
            self._loop.close()

    def stop(self):
        if self._loop:
            self._loop.call_soon_threadsafe(self._loop.stop)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _auth_header(self) -> bytes:
        return b"Proxy-Authorization: " + self.auth + b"\r\n" if self.auth else b""

    # ---- relaying
    async def _handle(self, cr, cw):
        uw = None
        try:
            head = await asyncio.wait_for(cr.readuntil(b"\r\n\r\n"), 30)
            lines = head.split(b"\r\n")
            method, target, _ = lines[0].split(b" ", 2)
            try:
                ur, uw = await asyncio.wait_for(asyncio.open_connection(*self.up), 20)
            except Exception as e:
                self.errors += 1
                log.warning("upstream proxy unreachable (%s)", type(e).__name__)
                cw.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                await cw.drain()
                return
            if method.upper() == b"CONNECT":
                uw.write(b"CONNECT " + target + b" HTTP/1.1\r\nHost: " + target + b"\r\n" + self._auth_header() + b"\r\n")
                await uw.drain()
                resp = await asyncio.wait_for(ur.readuntil(b"\r\n\r\n"), 30)
                status = resp.split(b" ", 2)[1]
                if status != b"200":
                    self.errors += 1
                    log.warning("upstream proxy refused CONNECT (HTTP %s)", status.decode(errors="replace"))
                    cw.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                    await cw.drain()
                    return
                cw.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await cw.drain()
            else:  # plain HTTP: forward the request with our credentials, drop the client's proxy headers
                keep = [h for h in lines[1:] if h and not h.lower().startswith(
                    (b"proxy-authorization:", b"proxy-connection:", b"connection:"))]
                uw.write(b"\r\n".join([lines[0], *keep]) + b"\r\n" + self._auth_header() + b"Connection: close\r\n\r\n")
                await uw.drain()
            await asyncio.gather(self._pipe(cr, uw), self._pipe(ur, cw))
        except Exception as e:  # client aborted, timeout...
            log.debug("relay: %s", type(e).__name__)
        finally:
            for w in (cw, uw):
                if w:
                    try:
                        w.close()
                    except Exception:
                        pass

    @staticmethod
    async def _pipe(r, w):
        try:
            while d := await r.read(65536):
                w.write(d)
                await w.drain()
        except Exception:
            pass
        finally:
            try:
                w.close()
            except Exception:
                pass


class Network:
    """Every HTTP request of a run (browser, link resolution, media) goes through this object."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.relay = Relay.from_secrets() if configured() else None
        if not self.relay and cfg["network"].get("require_proxy", True):
            raise ProxyDown("no PROXY_HOST in secrets.env and [network] require_proxy = true")

    def __enter__(self):
        if self.relay:
            self.relay.start()
        return self

    def __exit__(self, *a):
        if self.relay:
            self.relay.stop()

    @property
    def browser_proxy(self) -> str | None:
        return self.relay.url if self.relay else None

    @property
    def errors(self) -> int:
        return self.relay.errors if self.relay else 0

    def opener(self, *handlers):
        if self.relay:
            handlers = (urllib.request.ProxyHandler({"http": self.relay.url, "https": self.relay.url}), *handlers)
        else:
            handlers = (urllib.request.ProxyHandler({}), *handlers)
        o = urllib.request.build_opener(*handlers)
        o.addheaders = [("User-Agent", UA), ("Accept-Language", self.cfg["browser"]["accept_language"])]
        return o

    def check(self) -> str:
        """Returns the exit IP. With a proxy, refuses to go on if it equals the machine's own IP."""
        try:
            with self.opener().open(IP_ECHO, timeout=25) as r:
                ip = json.loads(r.read())["ip"]
        except Exception as e:
            raise ProxyDown(f"exit IP check failed ({type(e).__name__})") from None
        if self.relay:
            try:  # the machine's own IP, asked directly (to ipify only, never to LinkedIn)
                direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with direct.open(IP_ECHO, timeout=15) as r:
                    own = json.loads(r.read())["ip"]
            except Exception:
                own = None
            if ip == own:
                raise ProxyDown("traffic would leave with this machine's own IP")
        return ip
