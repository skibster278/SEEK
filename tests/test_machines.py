"""Real browser and desktop control: Playwright Chromium against a local site, xdotool on Xvfb,
and (opt-in) SSH to a real host."""
import asyncio
import functools
import http.server
import os
import shutil
import socketserver
import subprocess
import threading
import time

import pytest

from seek.machines.desktop import DesktopSession
from seek.machines.manager import machines
from seek.machines.transport import LocalTransport, SSHTransport
from seek.tools import ToolContext, registry
from seek.vault import vault

# Playwright objects are bound to the event loop that created them: share one loop for this module.
pytestmark = pytest.mark.asyncio(loop_scope="module")

SITE = """<html><head><title>SEEK Test Portal</title></head><body>
<h1>Test Portal</h1><input id="user" placeholder="Username"><input id="pw" type="password" placeholder="Password">
<button onclick="document.getElementById('out').innerText='Signed in as '+user.value+' len '+pw.value.length">Sign in</button>
<p id="out"></p><a href="/page2.html">Second page</a></body></html>"""


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    d = tmp_path_factory.mktemp("site")
    (d / "index.html").write_text(SITE)
    (d / "page2.html").write_text("<html><title>Page Two</title><body>second page content</body></html>")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(d))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


async def call(name, **args):
    return await registry.get(name).handler(ToolContext(task_id="test"), **args)


async def test_browser_drive_and_secrets(site):
    machines.seed_defaults()
    await machines.update("browser", permissions={"allowed_domains": []})
    r = await call("browser_open", url=site)
    assert not r.is_error and r.as_blocks()[0]["type"] == "image"
    page = await call("browser_read")
    text = page.as_blocks()[0]["text"]
    assert "Test Portal" in text and "Sign in" in text
    lines = text.splitlines()
    user_el = next(l for l in lines if "Username" in l).split("]")[0].strip("[")
    pw_el = next(l for l in lines if "Password" in l).split("]")[0].strip("[")
    btn_el = next(l for l in lines if "<button" in l).split("]")[0].strip("[")
    await call("browser_type", text="seek-user", element=int(user_el))
    vault.set("portal_pw", "s3cret-value-xyz", "portal password", ["browser"])
    res = await call("type_secret", machine="browser", secret="portal_pw", element=int(pw_el))
    assert not res.is_error
    await call("browser_click", element=int(btn_el))
    out = (await call("browser_read")).as_blocks()[0]["text"]
    assert "Signed in as seek-user len 16" in out
    assert "s3cret" not in out
    # a secret not authorized for this machine is refused
    vault.set("other_pw", "zzz-other-secret", "", ["some-other-machine"])
    assert (await call("type_secret", machine="browser", secret="other_pw", element=int(pw_el))).is_error
    await call("browser_click", element=next(int(l.split("]")[0].strip("[")) for l in out.splitlines() if "Second page" in l and "<a" in l))
    assert "Page Two" in (await call("browser_read")).as_blocks()[0]["text"]


async def test_browser_domain_allowlist(site):
    await machines.update("browser", permissions={"allowed_domains": ["example.org"]})
    with pytest.raises(PermissionError):
        await call("browser_open", url=site)
    await machines.update("browser", permissions={"allowed_domains": []})


async def test_disabled_machine_refused():
    await machines.update("browser", permissions={"enabled": False})
    with pytest.raises(PermissionError):
        await call("browser_screenshot")
    await machines.update("browser", permissions={"enabled": True})
    await machines.close_all()


@pytest.mark.skipif(not (shutil.which("Xvfb") and shutil.which("xdotool") and shutil.which("import")),
                    reason="needs Xvfb, xdotool and ImageMagick")
async def test_desktop_on_xvfb():
    proc = subprocess.Popen(["Xvfb", ":77", "-screen", "0", "1600x1000x24"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(1.0)
        s = DesktopSession(LocalTransport(), ":77")
        await s.check()
        jpg, w, h = await s.screenshot()
        assert (w, h) == (1280, 800) and jpg[:2] == b"\xff\xd8" and abs(s.scale - 1.25) < 1e-6
        await s.click(640, 400)  # screenshot coords -> real coords (800, 500)
        loc = (await LocalTransport({"DISPLAY": ":77"}).run("xdotool getmouselocation")).text
        assert "x:800 y:500" in loc
        await s.key("ctrl+a Return")
        await s.scroll(100, 100, 3)
    finally:
        proc.terminate()


@pytest.mark.skipif(not os.environ.get("SEEK_TEST_SSH_HOST"), reason="set SEEK_TEST_SSH_HOST/_PORT/_USER/_KEY to test SSH")
async def test_ssh_desktop():
    t = SSHTransport(os.environ["SEEK_TEST_SSH_HOST"], int(os.environ.get("SEEK_TEST_SSH_PORT", 22)),
                     os.environ.get("SEEK_TEST_SSH_USER"), os.environ.get("SEEK_TEST_SSH_KEY"),
                     known_hosts=os.environ.get("SEEK_TEST_SSH_KNOWN_HOSTS", "default"))
    r = await t.run("echo hello-from-ssh")
    assert r.code == 0 and "hello-from-ssh" in r.text
    display = os.environ.get("SEEK_TEST_SSH_DISPLAY")
    if display:
        s = DesktopSession(t, display)
        await s.check()
        jpg, w, h = await s.screenshot()
        assert jpg[:2] == b"\xff\xd8" and w <= 1280
        await s.click(10, 10)
    await t.close()
