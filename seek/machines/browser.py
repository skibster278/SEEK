"""Browser control via Playwright: a local Chromium SEEK owns, or a remote/cloud browser over CDP.

Local browsers use a persistent profile per machine (``data/browsers/<id>``) so accounts you
sign into stay signed in, and only that profile is exposed to SEEK, never your everyday
browser profile. Cloud browsers (Browserbase, Steel, a Chrome you started with
``--remote-debugging-port``) connect with ``connect_over_cdp``.
"""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse

from ..config import DATA_DIR

VIEWPORT = {"width": 1280, "height": 800}

# Collects visible interactive elements with stable indices so the model can act by number.
READ_JS = r"""
() => {
  const sel = 'a[href], button, input, textarea, select, [role=button], [role=link], [role=tab], [role=menuitem], [role=checkbox], [contenteditable=true], summary';
  const out = [];
  let i = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || r.bottom < 0 || r.top > innerHeight || r.right < 0 || r.left > innerWidth) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || +st.opacity === 0) continue;
    el.setAttribute('data-seek-id', String(i));
    const label = (el.getAttribute('aria-label') || el.innerText || el.value || el.placeholder || el.title || el.name || '').trim().replace(/\s+/g, ' ').slice(0, 80);
    out.push({i, tag: el.tagName.toLowerCase(), type: el.type || '', label, x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)});
    if (++i >= 150) break;
  }
  const text = (document.body ? document.body.innerText : '').replace(/\n{3,}/g, '\n\n').slice(0, 15000);
  return {title: document.title, url: location.href, text, elements: out, scrollY: Math.round(scrollY), height: document.documentElement.scrollHeight};
}
"""


def domain_allowed(url: str, allowed: list[str]) -> bool:
    if not allowed:
        return True
    host = (urlparse(url).hostname or "").lower()
    if url.startswith(("about:", "data:", "chrome-error:")):
        return True
    return any(host == d.lower() or host.endswith("." + d.lower()) for d in allowed)


def _proxy_from_env(config: dict) -> dict | None:
    """Honor an explicit proxy in the machine config, else HTTPS_PROXY / NO_PROXY from the environment."""
    if config.get("proxy"):
        return {"server": config["proxy"]}
    server = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if not server:
        return None
    no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    bypass = [h.strip().lstrip("*") for h in no_proxy.split(",") if h.strip() and "/" not in h and h.strip() != "::"]
    return {"server": server, "bypass": ",".join(bypass)} if bypass else {"server": server}


class BrowserSession:
    def __init__(self, machine_id: str, config: dict, allowed_domains: list[str]):
        self.machine_id = machine_id
        self.config = config
        self.allowed = allowed_domains
        self._pw = None
        self._browser = None
        self.context = None
        self.page = None
        self.closed = True

    def alive(self) -> bool:
        return self.context is not None and not self.closed

    async def start(self) -> None:
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        mode = self.config.get("mode", "local")
        if mode == "cdp":
            url = self.config.get("cdp_url")
            if not url:
                raise RuntimeError("cdp_url is required for a cloud/remote browser")
            self._browser = await self._pw.chromium.connect_over_cdp(url)
            self.context = self._browser.contexts[0] if self._browser.contexts else await self._browser.new_context(viewport=VIEWPORT)
        else:
            profile = DATA_DIR / "browsers" / self.machine_id
            profile.mkdir(parents=True, exist_ok=True)
            exe = self.config.get("executable_path") or os.environ.get("SEEK_CHROMIUM_PATH") or None
            if exe and not Path(exe).exists():
                exe = None
            self.context = await self._pw.chromium.launch_persistent_context(
                str(profile), headless=self.config.get("headless", True), viewport=VIEWPORT,
                executable_path=exe, args=["--no-sandbox", "--disable-dev-shm-usage"],
                proxy=_proxy_from_env(self.config),
            )
        self.closed = False
        self.context.on("close", lambda *_: setattr(self, "closed", True))
        await self.context.route("**/*", self._guard)
        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()

    async def _guard(self, route, request) -> None:
        """Enforce the machine's domain allowlist on every top-level navigation."""
        if request.is_navigation_request() and request.frame == request.frame.page.main_frame \
                and not domain_allowed(request.url, self.allowed):
            await route.abort("blockedbyclient")
        else:
            await route.continue_()

    async def ensure_page(self):
        if self.page is None or self.page.is_closed():
            pages = [p for p in self.context.pages if not p.is_closed()]
            self.page = pages[-1] if pages else await self.context.new_page()
        return self.page

    async def goto(self, url: str) -> None:
        if not url.startswith(("http://", "https://", "about:", "data:")):
            url = "https://" + url
        if not domain_allowed(url, self.allowed):
            raise PermissionError(f"{urlparse(url).hostname} is not in this machine's allowed domains: {self.allowed}")
        page = await self.ensure_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await self._settle()

    async def _settle(self) -> None:
        page = await self.ensure_page()
        try:
            await page.wait_for_load_state("networkidle", timeout=3000)
        except Exception:
            pass

    async def screenshot(self) -> tuple[bytes, int, int]:
        page = await self.ensure_page()
        data = await page.screenshot(type="jpeg", quality=65)
        vp = page.viewport_size or VIEWPORT
        return data, vp["width"], vp["height"]

    async def read(self) -> dict:
        page = await self.ensure_page()
        return await page.evaluate(READ_JS)

    async def click(self, x: float | None = None, y: float | None = None, element: int | None = None,
                    button: str = "left", double: bool = False) -> None:
        page = await self.ensure_page()
        if element is not None:
            loc = page.locator(f'[data-seek-id="{element}"]')
            if await loc.count() == 0:
                raise RuntimeError(f"Element {element} not found; call browser_read again to refresh element numbers.")
            await loc.first.click(button=button, click_count=2 if double else 1, timeout=10000)
        else:
            await page.mouse.click(x, y, button=button, click_count=2 if double else 1)
        await self._settle()

    async def type(self, text: str, element: int | None = None, clear: bool = False, submit: bool = False) -> None:
        page = await self.ensure_page()
        if element is not None:
            loc = page.locator(f'[data-seek-id="{element}"]').first
            await loc.click(timeout=10000)
            if clear:
                await loc.fill("")
        await page.keyboard.type(text, delay=10)
        if submit:
            await page.keyboard.press("Enter")
            await self._settle()

    async def key(self, keys: str) -> None:
        page = await self.ensure_page()
        for combo in keys.split():
            await page.keyboard.press(combo)
        await self._settle()

    async def scroll(self, dy: int, x: float = 640, y: float = 400) -> None:
        page = await self.ensure_page()
        await page.mouse.move(x, y)
        await page.mouse.wheel(0, dy)
        await page.wait_for_timeout(300)

    async def back(self) -> None:
        page = await self.ensure_page()
        await page.go_back()
        await self._settle()

    async def tabs(self) -> list[dict]:
        return [{"index": i, "url": p.url} for i, p in enumerate(self.context.pages) if not p.is_closed()]

    async def switch_tab(self, index: int) -> None:
        pages = [p for p in self.context.pages if not p.is_closed()]
        self.page = pages[index]
        await self.page.bring_to_front()

    async def close(self) -> None:
        try:
            if self._browser:
                await self._browser.close()
            elif self.context:
                await self.context.close()
        finally:
            if self._pw:
                await self._pw.stop()
            self._pw = self._browser = self.context = self.page = None
