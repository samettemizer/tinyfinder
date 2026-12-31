"""Run: python -m unittest discover -s tests -t ."""
import asyncio
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from app import remote_fetch
from app.remote_fetch import RemoteFetchError, RemoteFileTooLarge, fetch_public_url, is_public_address


def fetch(url, max_bytes=1000):
    return asyncio.run(fetch_public_url(url, max_bytes))


class PublicAddressTests(unittest.TestCase):
    def test_internal_addresses_are_refused(self):
        for address in (
            "127.0.0.1", "0.0.0.0", "10.0.0.5", "172.17.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1",
            "224.0.0.1", "255.255.255.255", "::1", "::", "fe80::1", "fd00::1", "ff02::1",
            "::ffff:127.0.0.1", "::ffff:169.254.169.254", "2002:7f00:1::", "64:ff9b::7f00:1", "localhost",
        ):
            with self.subTest(address):
                self.assertFalse(is_public_address(address))

    def test_public_addresses_are_accepted(self):
        for address in ("1.1.1.1", "2606:4700:4700::1111", "::ffff:1.1.1.1"):
            with self.subTest(address):
                self.assertTrue(is_public_address(address))


class RefusedUrlTests(unittest.TestCase):
    def test_no_request_leaves_for_a_refused_url(self):
        with mock.patch("httpx.AsyncClient.send") as send:
            for url in (
                "http://127.0.0.1/a.png", "http://localhost/a.png", "http://169.254.169.254/latest/a.png",
                "http://[::1]/a.png", "http://[::ffff:127.0.0.1]/a.png", "http://2130706433/a.png",
                "http://0x7f.1/a.png", "http://user@127.0.0.1/a.png", "http://1.1.1.1:6379/a.png",
                "https://1.1.1.1:80/a.png", "file:///etc/passwd", "ftp://1.1.1.1/a.png", "//1.1.1.1/a.png",
                "a.png", "", "http://", "http://[bad/a.png",
            ):
                with self.subTest(url), self.assertRaises(RemoteFetchError):
                    fetch(url)
            send.assert_not_called()

    def test_one_internal_address_among_public_ones_is_enough_to_refuse(self):
        async def answer(*args, **kwargs):
            return [(2, 1, 6, "", ("1.1.1.1", 80)), (2, 1, 6, "", ("10.0.0.5", 80))]

        async def run():
            with mock.patch.object(asyncio.get_running_loop(), "getaddrinfo", answer):
                await remote_fetch.resolve_public_address("mixed.example", 80)

        with self.assertRaises(RemoteFetchError):
            asyncio.run(run())


class Site(BaseHTTPRequestHandler):
    hosts = []

    def do_GET(self):
        self.hosts.append(self.headers["Host"])
        location = {
            "/internal": "http://169.254.169.254/a.png", "/other": "/ok.png", "/loop": "/loop", "/file": "file:///etc/passwd",
        }.get(self.path)
        if location:
            self.send_response(302)
            self.send_header("Location", location)
            self.end_headers()
        elif self.path == "/missing":
            self.send_error(404)
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"x" * (1001 if self.path == "/big" else 1000))

    def log_message(self, *args):
        pass


class FetchTests(unittest.TestCase):
    """A local server stands in for the public one: only the name site.example is allowed to reach it."""

    def setUp(self):
        Site.hosts = []
        self.server = HTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        port = self.server.server_port
        self.base = f"http://site.example:{port}"
        real, self.lookups = remote_fetch.resolve_public_address, []

        async def resolve(host, port):
            self.lookups.append(host)
            return "127.0.0.1" if host == "site.example" else await real(host, port)

        for patch in (
            mock.patch.object(remote_fetch, "resolve_public_address", resolve),
            mock.patch.dict(remote_fetch.ALLOWED_PORTS, {"http": port}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_body_up_to_the_limit_is_returned_from_the_checked_address(self):
        self.assertEqual(fetch(self.base + "/ok.png?v=1"), b"x" * 1000)
        self.assertEqual(self.lookups, ["site.example"])
        self.assertEqual(Site.hosts, [self.base.removeprefix("http://")])

    def test_larger_body_is_refused(self):
        with self.assertRaises(RemoteFileTooLarge):
            fetch(self.base + "/big")

    def test_allowed_redirect_is_followed_and_checked_again(self):
        self.assertEqual(len(fetch(self.base + "/other")), 1000)
        self.assertEqual(self.lookups, ["site.example", "site.example"])

    def test_bad_redirects_and_errors_are_refused(self):
        for path in ("/internal", "/file", "/loop", "/missing"):
            with self.subTest(path), self.assertRaises(RemoteFetchError):
                fetch(self.base + path)

    def test_proxy_from_the_environment_is_not_used(self):
        with mock.patch.dict("os.environ", {"HTTP_PROXY": "http://127.0.0.1:9", "ALL_PROXY": "http://127.0.0.1:9"}):
            self.assertEqual(len(fetch(self.base + "/ok.png")), 1000)


if __name__ == "__main__":
    unittest.main()
