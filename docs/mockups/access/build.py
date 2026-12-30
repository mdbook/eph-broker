#!/usr/bin/env python3
"""access.html = the dashboard's real stylesheet + this mockup's page, made-up data."""
import re, sys
from pathlib import Path
here = Path(__file__).parent
sys.path.insert(0, str(here / '../../..'))
import dash
html = (here / 'page.html').read_text()
logo = re.search(r'<img class="logo" src="([^"]+)"', dash.PAGE).group(1)
for key, value in (('/*DASH*/', re.search(r'<style>(.*?)</style>', dash.PAGE, re.S).group(1)), ('/*CSS*/', (here / 'access.css').read_text()),
                   ('/*EDITOR*/', (here / 'editor/editor.min.js').read_text()), ('/*DATA*/', (here / 'data.js').read_text()), ('/*APP*/', (here / 'app.js').read_text().replace('__LOGO__', logo))):
    assert html.count(key) == 1, key
    html = html.replace(key, value)
(here / 'access.html').write_text(html)
print('built', len(html))
