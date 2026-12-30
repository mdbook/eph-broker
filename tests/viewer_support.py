"""Shared stdlib fixtures for the viewer protocol suites."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from viewer import auth

KEY = b'x' * 32


def shot(page, name):
    """Keep a picture only when asked, so a plain test run leaves the checkout clean."""
    if os.environ.get('VIEWER_SHOTS'):
        page.screenshot(path=os.path.join(os.environ['VIEWER_SHOTS'], name))


# Rounded elements whose border is not the same on all four sides: a bar on one side that follows the corners.
ONE_SIDED = """() => [...document.querySelectorAll('body *')].filter((e) => {
  const c = getComputedStyle(e), sides = ['Top', 'Right', 'Bottom', 'Left'];
  if (!e.offsetParent || !['TopLeft', 'TopRight', 'BottomLeft', 'BottomRight'].some((k) => parseFloat(c['border' + k + 'Radius']) > 0)) return false;
  const seen = sides.map((k) => /, 0\\)$|^transparent$/.test(c['border' + k + 'Color']) ? '0' : c['border' + k + 'Width'] + (parseFloat(c['border' + k + 'Width']) ? c['border' + k + 'Color'] : ''));
  return new Set(seen).size > 1 || /inset/.test(c.boxShadow);
}).map((e) => e.tagName + '.' + e.className + ' ' + e.textContent.slice(0, 30))"""


class ViewerTest(unittest.TestCase):
    def setUp(self):
        # Broker socket self-tests change the process-wide mask (including directory
        # search bits). Isolate our credentials and restore the caller's mask.
        mask = os.umask(0o077)
        self.addCleanup(os.umask, mask)
        temporary = tempfile.TemporaryDirectory(prefix='viewer-')
        self.addCleanup(temporary.cleanup)
        self.tmp_path = Path(temporary.name).resolve()


class BrowserTest(ViewerTest):
    """Page checks in a real browser: optional developer checks, not a dependency."""
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest('Playwright unavailable; page checks not run')
        cls.playwright = staticmethod(sync_playwright)
        running = sync_playwright().start()
        cls.addClassCleanup(running.stop)
        try:
            cls.browser = running.chromium.launch(headless=True)   # one for the class: a start costs more than a test
        except Exception as exc:
            raise unittest.SkipTest('Chromium unavailable: ' + str(exc))
        cls.addClassCleanup(cls.browser.close)

    def shot_mockup(self, file, name, prepare='0'):
        if not os.environ.get('VIEWER_SHOTS'):
            return
        for width, height in ((1440, 900), (390, 844)):
            page = self.browser.new_page(viewport={'width': width, 'height': height})
            page.goto((Path(__file__).parent.parent / 'docs' / 'mockups' / file).as_uri())
            page.wait_for_selector('#view-slot .ov')
            page.evaluate(prepare)
            shot(page, '%s-%dx%d.png' % (name, width, height))
            page.close()


def enrolled(directory, name='demo'):
    token = auth.mint(KEY, name, clock=directory.clock)
    return directory.request('/v1/enroll', json.dumps(dict(name=name, token=token)).encode(), {})


def signed(credentials, path, data, ts='100'):
    body = json.dumps(data).encode()
    headers = {'X-Agentdir-Kid': credentials['kid'], 'X-Agentdir-Ts': ts,
               'X-Agentdir-Sig': auth.signature(auth.decode(credentials['key']), 'POST', path, ts, body)}
    return body, headers
