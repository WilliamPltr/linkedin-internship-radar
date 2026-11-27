import _env  # noqa: F401
import asyncio
import base64
import socket
import threading
import unittest
import urllib.request

from radar.proxy import Relay

AUTH = b"Proxy-Authorization: Basic " + base64.b64encode(b"user:pass")


class FakeUpstream:
    """A minimal upstream proxy that records requests and answers 200 (or 407 without credentials)."""

    def __init__(self):
        self.seen = []
        ready = threading.Event()

        def run():
            self.loop = asyncio.new_event_loop()
            srv = self.loop.run_until_complete(asyncio.start_server(self.handle, "127.0.0.1", 0))
            self.port = srv.sockets[0].getsockname()[1]
            ready.set()
            self.loop.run_forever()
        threading.Thread(target=run, daemon=True).start()
        ready.wait(5)

    async def handle(self, r, w):
        head = await r.readuntil(b"\r\n\r\n")
        self.seen.append(head)
        if AUTH not in head:
            w.write(b"HTTP/1.1 407 Proxy Authentication Required\r\nContent-Length: 0\r\n\r\n")
        elif head.startswith(b"CONNECT"):
            w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await w.drain()
            w.write(await r.read(100))  # echo the first tunnelled bytes
        else:
            w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await w.drain()
        w.close()


class RelayTest(unittest.TestCase):
    def test_http_request_gets_credentials(self):
        up = FakeUpstream()
        relay = Relay("127.0.0.1", up.port, "user", "pass").start()
        try:
            o = urllib.request.build_opener(urllib.request.ProxyHandler({"http": relay.url}))
            self.assertEqual(o.open("http://example.test/", timeout=5).read(), b"ok")
            self.assertIn(AUTH, up.seen[0])
        finally:
            relay.stop()

    def test_connect_tunnel(self):
        up = FakeUpstream()
        relay = Relay("127.0.0.1", up.port, "user", "pass").start()
        try:
            s = socket.create_connection(("127.0.0.1", relay.port), timeout=5)
            s.sendall(b"CONNECT www.linkedin.com:443 HTTP/1.1\r\nHost: www.linkedin.com:443\r\n\r\n")
            self.assertIn(b"200", s.recv(100))
            s.sendall(b"hello")
            self.assertEqual(s.recv(100), b"hello")
            self.assertTrue(up.seen[0].startswith(b"CONNECT www.linkedin.com:443") and AUTH in up.seen[0])
            s.close()
        finally:
            relay.stop()

    def test_upstream_down_means_no_traffic(self):
        free = socket.socket()
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
        free.close()  # nothing listens there any more
        relay = Relay("127.0.0.1", port, "user", "pass").start()
        try:
            o = urllib.request.build_opener(urllib.request.ProxyHandler({"http": relay.url}))
            with self.assertRaises(urllib.error.HTTPError) as cm:
                o.open("http://example.test/", timeout=5)
            self.assertEqual(cm.exception.code, 502)
            cm.exception.close()
            self.assertEqual(relay.errors, 1)
        finally:
            relay.stop()


if __name__ == "__main__":
    unittest.main()
