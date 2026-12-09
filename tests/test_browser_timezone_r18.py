"""Real Chromium: a local date-time is sent with the browser zone's own offset.

Browser journeys enter reference times in UTC, so their contexts pin
timezone_id="UTC". This witness keeps the local conversion itself covered in
other zones, so the pin cannot hide a regression. Before the pin, the host
zone leaked into those journeys: under Europe/Paris six reports were
undetermined because 00:00 local was sent as 23:00Z of the previous day.
"""
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import threading
import unittest

from playwright.async_api import async_playwright


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


# Local wall time -> (offset text sent to the API, absolute instant).
CASES = {
    "UTC": ("2026-12-01T00:00:00+00:00", "2026-12-01T00:00:00.000Z"),
    "Europe/Paris": ("2026-12-01T00:00:00+01:00", "2026-11-30T23:00:00.000Z"),
    "Asia/Aden": ("2026-12-01T00:00:00+03:00", "2026-11-30T21:00:00.000Z"),
}
CONVERT = """async ({local, gap}) => {
    const module = await import('/serialization.mjs');
    const input = document.createElement('input');
    input.type = 'datetime-local';
    input.value = local;
    const sent = module.localDateTimeToOffset(input.value);
    let gapRejected = null;
    if (gap) {
        try { module.localDateTimeToOffset(gap); gapRejected = false; }
        catch (error) { gapRejected = error.name === 'InputError' || error instanceof module.InputError; }
    }
    return {sent, instant: new Date(sent).toISOString(),
            zone: Intl.DateTimeFormat().resolvedOptions().timeZone, gapRejected};
}"""


class BrowserTimezoneTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        static = Path(__file__).resolve().parents[1] / "services/web/static"
        self.assertTrue((static / "serialization.mjs").is_file())
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(QuietHandler, directory=static))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        engine = await async_playwright().start()
        self.addAsyncCleanup(engine.stop)
        self.browser = await engine.chromium.launch(executable_path=os.environ.get("CHROMIUM_BIN", "/usr/bin/chromium"),
                                                    headless=True, args=["--no-sandbox"])
        self.addAsyncCleanup(self.browser.close)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/"

    async def test_local_wall_time_is_sent_with_each_zones_offset(self):
        for zone, (sent, instant) in CASES.items():
            with self.subTest(zone=zone):
                context = await self.browser.new_context(timezone_id=zone)
                try:
                    page = await context.new_page()
                    await page.goto(self.base)
                    result = await page.evaluate(CONVERT, {"local": "2026-12-01T00:00",
                                                           "gap": "2026-03-29T02:30" if zone == "Europe/Paris" else None})
                finally:
                    await context.close()
                self.assertEqual(result["zone"], zone)
                self.assertEqual((result["sent"], result["instant"]), (sent, instant))
                if zone == "Europe/Paris":
                    # 02:30 does not exist on the spring-forward day; it must not be guessed.
                    self.assertTrue(result["gapRejected"])

    async def test_journey_contexts_pin_utc_reference_time(self):
        # The pin is what makes UTC reference data deterministic on any host zone.
        context = await self.browser.new_context(timezone_id="UTC")
        try:
            page = await context.new_page()
            await page.goto(self.base)
            result = await page.evaluate(CONVERT, {"local": "2026-12-01T00:00", "gap": None})
        finally:
            await context.close()
        self.assertEqual(result["instant"], "2026-12-01T00:00:00.000Z")


if __name__ == "__main__":
    unittest.main()
