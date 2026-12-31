"""What a page itself makes Chrome send: never to a private address. Real Chrome, headless; 127.0.0.2 stands for the
owner's own network, 127.0.0.1 for the web. Each way is shown to work with the permitted address first."""

import asyncio
import contextlib
import http.server
import socket
import socketserver
import threading

import pytest
import pytest_asyncio

from clark.browser.answers import Refused
from clark.browser.engine import Engine
from clark.browser.proxy import Proxy

pytestmark = pytest.mark.asyncio(loop_scope="module")

WAYS = {  # TO: the target's host and port
    "image": "new Image().src = 'http://TO/image'",
    "script": "document.head.append(Object.assign(document.createElement('script'), {src: 'http://TO/script'}))",
    "fetch": "fetch('http://TO/fetch', {mode: 'no-cors'}).catch(() => 0)",
    "https": "fetch('https://TO/https', {mode: 'no-cors'}).catch(() => 0)",
    "redirect": "fetch('/to?http://TO/redirect', {mode: 'no-cors'}).catch(() => 0)",
    "iframe": "document.body.append(Object.assign(document.createElement('iframe'), {src: 'http://TO/iframe'}))",
    "iframe redirect": "document.body.append(Object.assign(document.createElement('iframe'), {src: '/to?http://TO/frame'}))",
    "form": """document.body.insertAdjacentHTML('beforeend',
      '<iframe name=f></iframe><form method=post target=f action=http://TO/form><input name=a value=b></form>'); document.forms[document.forms.length - 1].submit()""",
    "websocket": "new WebSocket('ws://TO/websocket')",
    "beacon": "navigator.sendBeacon('http://TO/beacon', 'x')",
    "worker": "new Worker(URL.createObjectURL(new Blob([\"fetch('http://TO/worker', {mode: 'no-cors'})\"])))",
    "popup": "window.open('http://TO/popup')",
    "preconnect": "document.head.append(Object.assign(document.createElement('link'), {rel: 'preconnect', href: 'http://TO'}))",
    "turn over tcp": "RTC('turn:TO?transport=tcp')",
}
RTC = """window.RTC = async (urls) => { const c = new RTCPeerConnection({iceServers: [{urls, username: 'u', credential: 'p'}]});
  c.createDataChannel('x'); await c.setLocalDescription(await c.createOffer()) }; 0"""


class Site(http.server.ThreadingHTTPServer):
    """Counts every connection made to it, whatever is said on it."""

    def __init__(self, host):
        super().__init__((host, 0), Pages)
        self.connections = 0
        self.at = f"{host}:{self.server_port}"
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def server_bind(self):  # not HTTPServer's: it looks the address's name up, for seconds
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "site", self.server_address[1]

    def get_request(self):
        got = super().get_request()
        self.connections += 1
        return got

    def handle_error(self, request, client_address):  # TLS or TURN sent to a plain server
        pass


class Pages(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path, _, to = self.path.partition("?")
        self.send_response(302 if path == "/to" else 200)
        if path == "/to":
            self.send_header("Location", to)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<title>A page</title><body>text")

    do_POST = do_GET

    def log_message(self, *a):
        pass


@pytest.fixture
def web():
    with Site("127.0.0.1") as site:
        yield site
        site.shutdown()


@pytest.fixture
def private():
    with Site("127.0.0.2") as site:
        yield site
        site.shutdown()


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def engine(tmp_path_factory):
    engine = Engine(tmp_path_factory.mktemp("profile"), headless=True, public=lambda ip: ip == "127.0.0.1")
    yield engine
    await engine.close()


async def until(ok):
    async with asyncio.timeout(10):
        while not ok():
            await asyncio.sleep(0.05)


@pytest.mark.parametrize("way", WAYS)
async def test_a_page_reaches_the_web_and_nothing_private(engine, web, private, way):
    await engine.run("a", "open", {"url": f"http://{web.at}/"})
    page = engine.tabs["a"].current
    await page.evaluate(RTC)
    with Site("127.0.0.1") as other:
        await page.evaluate(f"{{ {WAYS[way].replace('TO', private.at)} }}")
        await page.evaluate(f"{{ {WAYS[way].replace('TO', other.at)} }}")
        await until(lambda: other.connections)
        other.shutdown()
    await asyncio.sleep(0.5)
    assert private.connections == 0


async def test_a_page_sends_no_datagram_past_the_check(engine, web):
    """WebRTC and WebTransport speak UDP, which the proxy does not carry."""
    await engine.run("a", "open", {"url": f"http://{web.at}/"})
    page = engine.tabs["a"].current
    await page.evaluate(RTC)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as private:
        private.bind(("127.0.0.2", 0))
        private.settimeout(2)
        at = f"127.0.0.2:{private.getsockname()[1]}"
        await page.evaluate(
            f"RTC('stun:{at}'); RTC('turn:{at}'); try {{ new WebTransport('https://{at}').ready.catch(() => 0) }} catch {{}}"
        )
        with pytest.raises(TimeoutError):
            await asyncio.to_thread(private.recv, 2000)


async def test_a_page_that_moved_to_a_private_address_is_not_shown(engine, web, private):
    with pytest.raises(Refused, match="could not do that"):  # Chrome's "address unreachable"
        await engine.run("a", "open", {"url": f"http://{web.at}/to?http://{private.at}/"})
    assert private.connections == 0


async def test_no_address_goes_around_the_proxy(engine, web, monkeypatch):
    """Chrome leaves loopback and link-local addresses out of a proxy unless it is told not to."""
    asked, resolver = [], engine.chrome.proxy._resolver

    async def resolve(host, port):
        asked.append(host)
        return await resolver(host, port)

    await engine.run("a", "open", {"url": f"http://{web.at}/"})
    monkeypatch.setattr(engine.chrome.proxy, "_resolver", resolve)
    hosts = {
        "localhost": "localhost",
        "a.localhost": "a.localhost",
        "[::1]": "::1",
        "169.254.169.254": "169.254.169.254",
        "[fe80::1]": "fe80::1",
        "2130706434": "127.0.0.2",
        "10.0.0.1": "10.0.0.1",
    }
    answers = await engine.tabs["a"].current.evaluate(
        "hosts => Promise.all(hosts.map(h => fetch(`http://${h}/`, {mode: 'no-cors'}).then(() => 'reached', () => 'refused')))",
        list(hosts),
    )
    assert set(answers) == {"refused"} and set(hosts.values()) <= set(asked)


async def test_the_address_checked_is_the_one_connected_to():
    """A name that turns private after the check (DNS rebinding); a host with a public and a private address; one whose
    first address does not answer; what is no SOCKS5 at all."""
    names = {
        "again": [["127.0.0.1"], ["127.0.0.2"]],
        "both": [["127.0.0.1", "127.0.0.2"]],
        "dead": [["127.0.0.3", "127.0.0.1"]],
    }

    async def resolve(host, port):
        return names[host].pop(0)

    proxy = Proxy(lambda ip: ip != "127.0.0.2", resolve)
    at = int(proxy.start()[0].rpartition(":")[2])

    async def ask(host, port):
        reader, writer = await asyncio.open_connection("127.0.0.1", at)
        writer.write(b"\5\1\0" + b"\5\1\0\3" + bytes([len(host)]) + host.encode() + port.to_bytes(2))
        code = (await reader.readexactly(12))[3]
        said = b""
        if code == 0:
            writer.write(b"GET / HTTP/1.0\r\n\r\n")
            said = await reader.read()
        writer.close()
        return code, b"A page" in said

    try:
        with Site("127.0.0.1") as site:
            assert await ask("again", site.server_port) == (0, True)
            assert names["again"] == [["127.0.0.2"]]  # asked once, for the check and the connection
            assert await ask("again", site.server_port) == (4, False)
            assert await ask("both", site.server_port) == (4, False)
            assert await ask("dead", site.server_port) == (0, True)
            reader, writer = await asyncio.open_connection("127.0.0.1", at)
            writer.write(f"GET http://{site.at}/ HTTP/1.1\r\n\r\n".encode())
            with contextlib.suppress(ConnectionError):
                assert await reader.read() == b""
            writer.close()
            site.shutdown()
    finally:
        await proxy.close()
