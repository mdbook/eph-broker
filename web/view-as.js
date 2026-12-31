// view-as.js: the bar on a page that an admin looks at as somebody else: pick another one, or stop. The bar itself comes
// with the page (dash.py). GET /access is the one request that goes without `as` (LOOK_JS there), for the names in the list.
import {frame, ask, esc, plural} from './frame.js';
import {fromDoc} from './access-rules.js';
import {asList, lookAs} from './access.js';

const bar = document.getElementById('asb');
const drawn = bar.innerHTML;
const f = frame(bar, {draw: () => drawn, acts: {
  asstop(){ lookAs(''); },
  async asmenu(now, b){
    const r = await ask('/access');
    if(r.code !== 200 || r.data.state === 'none') return f.toast(r.data.error || 'There are no rules any more.');
    const d = r.data, groups = Object.keys(fromDoc(d.state === 'ok' ? JSON.parse(d.text) : d.good || {rules: []}).rules).filter((w) => w[0] === 'g').map((w) => w.slice(2));
    f.menu(b, asList({groups: groups.map((g) => { const n = d.people.filter((p) => p.groups.includes(g)).length; return [g, n ? plural(n, 'person', 'people') : 'Nobody seen yet']; }),
      people: d.people.filter((p) => p.name !== d.me.name).map((p) => [p.name, p.groups.length ? 'In ' + p.groups.join(', ') : 'In no group']), tokens: d.tokens.map((t) => [t.name, 'A script'])}), now, lookAs);
  },
}});
f.render();
