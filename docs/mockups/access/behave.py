"""The logic behind the mockup: two groups, last admin, tick list, undo, keyboard."""
from pathlib import Path
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page(viewport={'width': 1440, 'height': 900}); pg.set_default_timeout(3000)
    errs = []; pg.on('pageerror', lambda e: errs.append(str(e))); pg.on('dialog', lambda d: d.accept('Night helper'))
    pg.goto(Path('access.html').resolve().as_uri()); E = pg.evaluate
    J = "AGENTS.find(a=>a.name==='juniper')"
    assert E(f"can('p:robin','agents.see',{J})") and not E(f"can('p:alex','agents.see',{J})")
    assert E(f"can('p:kim','agents.see',{J})")
    assert not E("can('p:sam','agents.type',AGENTS[0])") and E("can('p:sam','agents.type',AGENTS[1])")   # Pilot on box attic only
    assert not E("can('p:jo','agents.message',AGENTS.find(a=>a.name==='maple'))")                       # ended yesterday
    assert E("can('p:kim','broker.pause',null)") and not E("['g:staff','g:friends','p:alex','g:night-shift'].some(w=>can(w,'broker.pause',null))")   # only a role that says so
    assert not pg.locator('[data-a=brk]').count() and 'broker"' not in E('fileText()') and pg.locator('[data-a=as],[data-a=asmenu]').count() == 1
    run = lambda i: E("([w,i])=>can(w,'work.see',RUNS.find(r=>r.id===i))", ['g:friends', i]); wt = lambda v: pg.locator('[data-a=tick][data-v="0|work|%s"]' % v).click()
    assert 'robin still sees it through staff' in pg.locator('#r-side').inner_text() and E("still(S.rules['g:friends'][0],AGENTS.find(a=>a.name==='willow'))") == ''
    pg.locator('[data-a=mode][data-v="0|work|some"]').click(); wt('kind:email'); pg.locator('[data-a=save]').click(); assert run(9106) and not any(run(i) for i in (9101, 9102, 9103, 9104, 9105))
    wt('repo:house-docs'); pg.locator('[data-a=save]').click(); assert run(9103) and run(9104) and not run(9101)   # its kind is general, but it has a repo
    wt('new'); wt('kind:email'); pg.locator('[data-a=save]').click(); assert not run(9106) and run(9103) and E("S.rules['g:friends'][0].work.mode") == 'all' and '"except"' in E('fileText()')
    pg.locator('[data-a=undo]').click(); E("reset(); render()")
    pg.locator('[data-a=sel][data-v="g:broker-admins"]').first.click(); pg.locator('[data-a=drop]').click(); pg.locator('[data-a=save]').click()
    assert 'you would lose Admin' in pg.locator('#toast').inner_text() and E("can('p:kim','broker.roles',null)"); pg.locator('[data-a=revert]').click()
    see = lambda w: E("w=>AGENTS.concat(LATER).filter(a=>can(w,'agents.see',a)).map(a=>a.name)", w)
    tick = lambda v: pg.locator('[data-a=tick][data-v="0|agents|%s"]' % v).click()
    mode = lambda m: pg.locator('[data-a=mode][data-v="0|agents|%s"]' % m).click()
    save = lambda: pg.locator('[data-a=save]').click()
    pg.locator('[data-a=tab][data-v=agents]').click(); pg.locator('tr:has-text("willow") [data-a=goto][data-v="g:staff"]').click()
    was = see('g:staff'); assert 'willow' not in was and 'New agents' in was, was
    tick('willow'); save(); assert set(see('g:staff')) == set(was) | {'willow'}, 'ticked is visible'
    assert pg.locator('[data-a=tick]').count() > 6, 'the list stays open when everything is ticked'
    tick('new'); save(); assert 'New agents' not in see('g:staff') and 'willow' in see('g:staff')
    tick('box:den'); save(); den = E("AGENTS.filter(a=>a.box==='den').map(a=>a.name)"); assert E("S.rules['g:staff'][0].agents.pick").count('box:den') == 1 and set(den) <= set(see('g:staff'))
    tick('willow'); save(); assert 'willow' not in see('g:staff') and set(den) - {'willow'} <= set(see('g:staff')), 'one of a whole box'
    mode('all'); save(); assert 'willow' in see('g:staff') and 'New agents' in see('g:staff'); mode('none'); save(); assert see('g:staff') == []
    mode('some'); assert pg.locator('[data-a=tick][aria-checked=true]').count() == 0, 'from None, nothing is ticked'; pg.locator('[data-a=revert]').click()
    pg.locator('[data-a=undo]').click(); assert 'willow' in see('g:staff')
    assert 'rivate' not in E("fileText()") and not pg.locator('[data-a=cell],[data-a=priv],.tk').count()
    pg.locator('[data-a=tab][data-v=roles]').click(); pg.locator('[data-a=perm][data-v="pilot|agents.see"]').click(); assert not E("roleOf('pilot').perms.some(p=>p.startsWith('agents.'))")
    pg.locator('[data-a=perm][data-v="pilot|agents.type"]').click(); assert E("['agents.see','agents.pane','agents.type'].every(p=>roleOf('pilot').perms.includes(p))")
    pg.locator('[data-a=newrole]').click(); pg.locator('[data-pick=read-only]').click(); assert E("roleOf('night-helper').name") == 'Night helper'
    pg.locator('[data-a=asmenu]').click(); pg.locator('[data-pick="g:friends"]').click(); t = pg.locator('#app main').inner_text() + pg.locator('nav.nav').inner_text()
    assert 'juniper' not in t and 'Runs' not in t, t
    assert E("JSON.parse(fileText()).rules.length") > 5 and not errs, errs
    pg.locator('[data-a=asstop]').click(); T = "ED.text()"; P = "ED.now().filter(p=>p.severity==='error').map(p=>p.message)"
    E("setOpt('file','ok');S.tab='who';render()"); pg.locator('[data-a=file]').click(); before = E('JSON.stringify(fromFile(JSON.parse(fileText())))')
    assert E(P) == [] and E('changes(draftOf(ED.text())).length') == 0, 'the file says the same as the page'
    cases = {'"role": "admin"': ('"role": "admn"', 'There is no role'), '"rules": [': ('"rules": [,', 'comma too many'), '"group": "staff",': ('"group": "staff"', 'comma or a closing'), '"agents.see", ': ('"agents.sea", ', 'no permission'), '"version"': ('"versoin"', 'no setting'), '"group": "staff"': ('"group": ""', 'name is missing')}
    for old, (new, say) in cases.items():
        assert old in E(T), old
        E("([a,b])=>ED.set(fileText().replace(a,b))", [old, new]); assert any(say in m for m in E(P)), (new, E(P))
        pg.locator('[data-a=edsave]').click(); assert 'Not saved' in pg.locator('#toast').inner_text() and E('JSON.stringify(fromFile(JSON.parse(fileText())))') == before
    E("ED.set(fileText().replace('\"group\": \"broker-admins\"','\"group\": \"staff\"'))"); assert E(P) == []; pg.locator('[data-a=edsave]').click(); assert 'you would lose Admin' in pg.locator('#toast').inner_text() and E('S.open') == 'file'
    E("ED.set(fileText().replace('\"willow\"]','\"willow\", \"atlas\"]'))"); pg.keyboard.press('Control+s'); assert 'Saved' in pg.locator('#toast').inner_text() and not E('fileDirty()')
    pg.locator('[data-a=undo]').click(); assert E('JSON.stringify(fromFile(JSON.parse(fileText())))') == before and not E('fileDirty()')
    pg.locator('[data-a=edadd]').click(); pg.locator('[data-pick=person]').click(); pg.wait_for_timeout(300); pg.keyboard.type('sa'); pg.wait_for_timeout(300); pg.keyboard.press('Escape'); assert pg.locator('#sheet').is_visible(); pg.keyboard.type('m'); assert '"person": "sam"' in E(T)
    pg.wait_for_timeout(300); pg.keyboard.press('Escape'); pg.wait_for_timeout(100); assert pg.locator('#sheet').is_visible()   # the first one only closes the list
    pg.keyboard.press('Escape'); pg.wait_for_timeout(200); assert not pg.locator('#sheet').is_visible() and E('ED') is None and not errs, errs
    print('all ok'); b.close()
