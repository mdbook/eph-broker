#!/usr/bin/env python3
"""Clicks through the mockup and shoots it: shoot.py [size ...]. Prints page errors, sideways scroll, clipped text, near misses."""
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from playwright.sync_api import sync_playwright
here = Path(__file__).parent; out = here / 'shots'; out.mkdir(exist_ok=True)
SIZES = {'desktop': (1440, 900, False, 'light'), 'dark': (1440, 900, False, 'dark'), 'laptop': (1100, 760, False, 'light'), 'phone': (390, 844, True, 'light'), 'phonedark': (390, 844, True, 'dark'), 'small': (320, 568, True, 'light')}
CHECK = """() => { const out = [], de = document.documentElement;
  if (de.scrollWidth > innerWidth) out.push('page scrolls sideways ' + de.scrollWidth);
  for (const e of document.querySelectorAll('#app button,#sheet button,#pop button,.asb span')) if (e.offsetParent && e.scrollWidth > e.clientWidth + 1 && !e.matches('.care,.ck,.sw')) out.push('clipped ' + e.textContent.slice(0, 30));
  if (matchMedia('(pointer:coarse)').matches) for (const e of document.querySelectorAll('#app .btn,#app .dd,#sheet .btn,#sheet .dd,#pop [data-pick],.ticks .ckl')) { const h = e.getBoundingClientRect().height; if (e.offsetParent && h < 43) out.push('low ' + Math.round(h) + ' ' + e.textContent.slice(0, 20)); }
  return out; }"""


def run(name):
    w, h, touch, scheme = SIZES[name]
    said = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_context(viewport={'width': w, 'height': h}, has_touch=touch, is_mobile=touch, color_scheme=scheme).new_page()
        pg.set_default_timeout(4000)
        pg.on('pageerror', lambda e: said.append('ERROR ' + str(e)))
        pg.goto((here / 'access.html').as_uri())
        A = lambda a, v=None: pg.locator('[data-a="%s"]%s:visible' % (a, '' if v is None else '[data-v="%s"]' % v)).first
        pick = lambda v: pg.locator('#pop [data-pick="%s"]' % v).click()

        def step(label, *acts):
            try:
                for act in acts: act()
            except Exception as e: said.append(f'{label} FAILED {str(e)[:260]}')
            pg.wait_for_timeout(120)
            pg.screenshot(path=str(out / f'{name}-{label}.png'), full_page='full' in label)
            said.extend(f'{label}: {x}' for x in pg.evaluate(CHECK))
        step('01-who-full')
        if w <= 1100: step('02-panel', lambda: A('sel', 'g:friends').click())
        step('03-role-menu', lambda: A('role', '0').click())
        step('04-ticks', lambda: pg.keyboard.press('Escape'), lambda: A('tick', '0|agents|kestrel').scroll_into_view_if_needed())
        step('05-edited', lambda: A('tick', '0|agents|maple').click(), lambda: A('mode', '0|work|some').click())
        step('06-saved', lambda: A('save').click())
        if w <= 1100: A('close').click()
        step('07-person', lambda: A('sel', 'p:robin').click())
        if w <= 1100: A('close').click()
        step('08-agents-full', lambda: A('tab', 'agents').click())
        step('09-from-cell', lambda: A('goto', 'g:night-shift').click())
        if w <= 1100: A('close').click()
        step('11-roles-full', lambda: A('tab', 'roles').click())
        step('11b-careful', lambda: pg.evaluate('scrollTo(0,0)'), lambda: pg.locator('.care').nth(2).tap() if touch else pg.locator('.care').nth(2).hover())
        step('11c-newrole', lambda: A('newrole').click())
        pg.keyboard.press('Escape')
        step('12-log', lambda: A('tab', 'log').click())
        step('13-as-menu', lambda: A('asmenu').click())
        step('14-as-now', lambda: pick('g:friends'))
        step('15-as-agents', lambda: A('nav', 'agents').click())
        step('16-as-runs', lambda: A('asmenu').click(), lambda: pick('g:staff'), lambda: A('nav', 'runs').click())
        step('17-as-nobody', lambda: A('asmenu').click(), lambda: pick('x:anyone'))
        step('18-first', lambda: A('asstop').click(), lambda: pg.evaluate("setOpt('file','none')"))
        step('19-broken', lambda: pg.evaluate("setOpt('file','bad');S.tab='who';render()"))
        step('20-file', lambda: A('file').click(), lambda: pg.wait_for_timeout(500))
        step('21-fixed', lambda: A('edfix').click(), lambda: pg.wait_for_timeout(400))
        step('22-names', lambda: A('edadd').click(), lambda: pick('group'), lambda: pg.wait_for_timeout(400))
        step('23-edited', lambda: pg.keyboard.type('st'), lambda: pg.wait_for_timeout(300), lambda: pg.keyboard.press('Enter'), lambda: pg.wait_for_timeout(400))
        step('24-find', lambda: A('edfind').click(), lambda: pg.keyboard.type('willow'), lambda: pg.wait_for_timeout(300))
        step('25-saved', lambda: pg.keyboard.press('Escape'), lambda: A('edsave').click(), lambda: pg.wait_for_timeout(300))
        b.close()
    return name, said


if __name__ == '__main__':
    with ProcessPoolExecutor(3) as ex:
        for name, said in ex.map(run, sys.argv[1:] or SIZES):
            print('==', name, 'ok' if not said else ''); [print('  ', s[:230]) for s in dict.fromkeys(said)]
