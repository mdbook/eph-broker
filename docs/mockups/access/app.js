const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const clone = (v) => JSON.parse(JSON.stringify(v));
const wide = matchMedia('(min-width:1101px)'), phone = matchMedia('(max-width:720px)');
const opt = {file: 'ok'};
let S;
function reset(){
  S = {rules: freshRules(), roles: freshRoles(), log: freshLog(), pickOpen: {}, view: 'settings', tab: 'who', sel: 'g:friends', draft: null,
       open: null, as: null, agent: 'atlas', logf: 'all', roleSel: 'pilot', paused: false, undo: null, saved: '12 min ago'};
}

/* ---- names and words */
const kindOf = (w) => ({g: 'Group from the login', p: 'Person', t: 'Read token', x: 'Everyone else'}[w[0]]);
const nameOf = (w) => w === 'x:anyone' ? 'Anyone signed in' : w === 'x:local' ? 'Scripts on this machine' : w.slice(2);
const roleOf = (id) => S.roles.find((r) => r.id === id) || {id, name: id, perms: []};
const permsOf = (id) => roleOf(id).perms;
const thing = (v) => v.startsWith('box:') ? 'box ' + v.slice(4) : v.startsWith('repo:') ? 'repo ' + v.slice(5) : v.startsWith('kind:') ? KIND[v.slice(5)] || v.slice(5) : v;
const KIND = {email: 'Email triage', general: 'General', research: 'Research'};
const andList = (a) => a.length < 2 ? a.join('') : a.slice(0, -1).join(', ') + ' and ' + a[a.length - 1];
const plural = (n, w) => n + ' ' + w + (n === 1 ? '' : 's');
const day = (t) => new Date(t).toLocaleDateString('en-US', {month: 'short', day: 'numeric'});
const ended = (r) => r.until && r.until < NOW;
const isMe = (w) => w === 'p:kim' || w === 'g:broker-admins';

/* ---- the check: person + permission + thing. Every page below asks this and nothing else. */
const sources = (w) => (w[0] === 'p' ? [w, ...((WHO[w] || {}).groups || []).map((g) => 'g:' + g), 'x:anyone'] : w[0] === 'g' ? [w, 'x:anyone'] : [w]);
const rulesFor = (w, rules = S.rules) => sources(w).flatMap((s) => (rules[s] || []).filter((r) => !ended(r)).map((r) => ({...r, from: s})));
function covers(r, area, t){
  if(r.role === 'admin') return true;
  if(area === 'broker') return true;   // the role alone decides
  const w = r[area];
  if(area === 'agents'){
    if(w.mode === 'some') return w.pick.includes(t.name) || w.pick.includes('box:' + t.box);
    return w.mode === 'all' && !w.hide.includes(t.name);
  }
  const has = (list) => list.includes(t.repo ? 'repo:' + t.repo : 'kind:' + t.kind);   // a run is in one place only
  return w.mode === 'some' ? has(w.pick) : w.mode === 'all' && !has(w.hide);
}
function can(w, perm, t, rules){
  const area = perm.split('.')[0];
  return rulesFor(w, rules).some((r) => permsOf(r.role).includes(perm) && covers(r, area, t));
}
const me = () => S.as || 'p:kim';
const ok = (perm, t) => can(me(), perm, t);

/* ---- small parts */
const st = (k) => '<span class="st ' + k + '" aria-hidden="true"></span>';
const btn = (a, label, cls = '', v = '', more = '') => '<button type="button" class="btn ' + cls + '" data-a="' + a + '" data-v="' + esc(v) + '" ' + more + '>' + label + '</button>';
const lnk = (a, label, v = '', cls = '', more = '') => '<button type="button" class="lnk ' + cls + '" data-a="' + a + '" data-v="' + esc(v) + '" ' + more + '>' + label + '</button>';
const seg = (a, list, cur, label) => '<div class="seg" role="group" aria-label="' + label + '">' + list.map(([v, t]) =>
  '<button type="button" data-a="' + a + '" data-v="' + v + '" aria-pressed="' + (v === cur) + '">' + t + '</button>').join('') + '</div>';
const drop = (a, label, v, name, cls = '') => '<button type="button" class="dd ' + cls + '" aria-haspopup="listbox" aria-label="' + esc(name + ': ' + label) + '" data-a="' + a + '" data-v="' + esc(v) + '"><span>' + esc(label) + '</span></button>';
const check = (a, v, on, label, off) => '<button type="button" class="ck" role="checkbox" aria-checked="' + !!on + '" aria-label="' + esc(label) + '" data-a="' + a + '" data-v="' + esc(v) + '"' + (off ? ' disabled' : '') + '></button>';

/* ---- open lists: one themed popover for every menu */
let popDone = null, popFrom = null;
function menu(from, options, cur, done, search){
  const p = $('pop'), host = from.closest('dialog') || document.body;
  const again = {a: from.dataset.a, v: from.dataset.v};
  host.append(p); popDone = done; popFrom = again;
  p.innerHTML = (search ? '<input class="search" type="search" placeholder="Find" aria-label="Find">' : '') + '<div role="listbox" tabindex="-1">' + options.map((o) => o.head ? '<div class="ph2">' + esc(o.head) + '</div>'
    : '<button type="button" role="option" aria-selected="' + (o.v === cur) + '" data-pick="' + esc(o.v) + '"' + (o.off ? ' disabled' : '') + '><span><b>' + esc(o.t) + '</b>' + (o.s ? '<small>' + esc(o.s) + '</small>' : '') + '</span></button>').join('') + '</div>';
  p.hidden = false; p.style.minWidth = Math.max(from.offsetWidth, 200) + 'px';
  const r = from.getBoundingClientRect(), h = p.offsetHeight, w = p.offsetWidth;
  p.style.left = Math.max(8, Math.min(r.left, innerWidth - w - 8)) + 'px';
  p.style.top = (r.bottom + 4 + h > innerHeight - 8 && r.top - h - 4 > 8 ? r.top - h - 4 : Math.max(8, Math.min(r.bottom + 4, innerHeight - h - 8))) + 'px';
  (p.querySelector('input') || p.querySelector('[aria-selected=true]') || p.querySelector('[data-pick]:not(:disabled)')).focus();
}
const refind = (k) => k && [...document.querySelectorAll('[data-a="' + k.a + '"]')].find((e) => e.dataset.v === k.v);
function shut(back){ if($('pop').hidden) return; $('pop').hidden = true; document.body.append($('pop')); if(back) refind(popFrom)?.focus(); }
$('pop').addEventListener('click', (e) => { const b = e.target.closest('[data-pick]'); if(!b) return; const done = popDone; shut(true); done(b.dataset.pick); });
$('pop').addEventListener('input', (e) => { const q = e.target.value.toLowerCase(); for(const b of $('pop').querySelectorAll('[data-pick]')) b.hidden = !b.textContent.toLowerCase().includes(q); });
$('pop').addEventListener('keydown', (e) => {
  const all = [...$('pop').querySelectorAll('[data-pick]:not(:disabled):not([hidden])')], i = all.indexOf(document.activeElement);
  const go = {ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: all.length - 1}[e.key];
  if(go !== undefined){ e.preventDefault(); all[(go + all.length) % all.length]?.focus(); }
  if(e.key === 'Escape' || e.key === 'Tab'){ e.preventDefault(); e.stopPropagation(); shut(true); }
  if(e.key === 'Enter' && e.target.matches('input')){ e.preventDefault(); all[0]?.click(); }
});
document.addEventListener('pointerdown', (e) => { if(!e.target.closest('#pop')) shut(); });
let toastT;
function toast(text, undo){
  const t = $('toast'); clearTimeout(toastT); t.innerHTML = '<span>' + esc(text) + '</span>' + (undo ? '<button type="button" data-a="undo">Undo</button>' : ''); t.hidden = false;
  ($('sheet').open ? $('sheet') : document.body).append(t); toastT = setTimeout(() => { t.hidden = true; }, 6000);
}
function log(kind, who, what, was, is){ S.log.unshift([kind, 'just now', who, what, was, is]); }
function commit(what, was, is, change){
  const before = {rules: clone(S.rules), roles: clone(S.roles), log: S.log.slice(), draft: S.draft};
  change();
  if(!keepsAdmin()){ Object.assign(S, before); render(); toast('Not saved: you would lose Admin. Give it to somebody else first, and let them do this.'); return false; }
  S.undo = before; S.saved = 'just now'; log('access', 'kim', what, was, is); render(); toast('Saved: ' + what, true); return true;
}
const keepsAdmin = () => can('p:kim', 'broker.roles', null) && Object.values(S.rules).flat().some((r) => r.role === 'admin' && !r.until);

/* ---- what a rule says, in words */
function whereText(r){
  if(r.role === 'admin') return ['Everything'];
  const out = [], a = r.agents, w = r.work;
  out.push(a.mode === 'all' ? 'All agents' + (a.hide.length ? ' except ' + andList(a.hide) : '') : a.mode === 'some' ? (a.pick.length ? 'Only ' + andList(a.pick.map(thing)) : 'No agents yet') : 'No agents');
  out.push(w.mode === 'all' ? 'All tickets' + (w.hide.length ? ' except ' + andList(w.hide.map(thing)) : '') : w.mode === 'some' ? (w.pick.length ? 'Tickets: ' + andList(w.pick.map(thing)) : 'No tickets yet') : 'No tickets');
  return out;
}
const VERB = {'agents.message': 'message', 'agents.stop': 'stop', 'agents.compact': 'compact or clear', 'agents.answer': 'answer the questions of', 'agents.pane': 'watch the pane of', 'agents.type': 'type into the pane of',
  'work.message': 'message', 'work.cancel': 'cancel', 'work.rerun': 'rerun', 'work.front': 'move up', 'work.model': 'choose the model for'};
function words(w, rules){
  const out = [], C = (p, t) => can(w, p, t, rules);
  if(rulesFor(w, rules).some((r) => r.role === 'admin')) return [['ok', 'Sees and does everything']];
  const acts = (area, things, name) => {
    const sets = new Map();
    for(const p of Object.keys(VERB).filter((k) => k.startsWith(area + '.'))){
      const on = things.filter((t) => C(p, t)); if(!on.length) continue;
      const key = on.length === things.length ? '' : andList(on.map(name)); sets.set(key, (sets.get(key) || []).concat(VERB[p]));
    }
    for(const [key, verbs] of sets) out.push(['ok', 'Can ' + andList(verbs) + ' ' + (key || 'them')]);
    if(!sets.size) out.push(['off', 'Can’t send, stop or change anything there']);
  };
  const A = AGENTS.filter((t) => C('agents.see', t)), T = RUNS.filter((t) => C('work.see', t));
  if(!A.length) out.push(['off', 'Sees no agents']);
  else {
    const hid = AGENTS.filter((t) => !A.includes(t)).map((t) => t.name), rd = A.filter((t) => C('agents.read', t));
    out.push(['ok', 'Sees ' + (hid.length ? A.length + ' of ' + AGENTS.length + ' agents' + (hid.length < 4 ? ', not ' + andList(hid) : ': ' + andList(A.map((t) => t.name))) : 'every agent')]);
    out.push(rd.length ? ['ok', 'Reads ' + (rd.length === A.length ? 'their transcripts' : 'the transcripts of ' + andList(rd.map((t) => t.name)))] : ['off', 'Can’t read transcripts']);
    acts('agents', A, (t) => t.name);
  }
  if(!T.length) out.push(['off', 'Sees no tickets or runs']);
  else {
    const repos = REPOS.filter((r) => T.some((t) => t.repo === r)).concat(KINDS.filter((k) => T.some((t) => !t.repo && t.kind === k)).map((k) => KIND[k].toLowerCase()));
    out.push(['ok', T.length === RUNS.length ? 'Sees all tickets and runs' : 'Sees ' + T.length + ' of ' + RUNS.length + ' runs: ' + andList(repos)]);
    acts('work', T, (t) => '#' + t.id);
  }
  const B = PERMS[2][2].filter((p) => C(p[0], null)).map((p) => p[1].toLowerCase());
  if(B.length) out.push(['ok', 'Broker: ' + andList(B)]);
  return out;
}
const wordList = (w, rules) => '<ul class="words">' + words(w, rules).map(([k, t]) => '<li>' + st(k) + '<span>' + esc(t) + '</span></li>').join('') + '</ul>';

/* ---- Settings > Access > Who */
const GROUPS = [['g', 'Groups from the login'], ['p', 'People'], ['tx', 'Everyone else and scripts']];
function subLine(w){
  const i = WHO[w] || {};
  if(w[0] === 'g') return plural((i.people || []).length, 'person').replace('persons', 'people') + (isMe(w) ? ', you too' : '');
  if(w[0] === 'p') return (i.groups ? 'In ' + andList(i.groups) : 'Not signed in yet') + (w === 'p:kim' ? ', you' : '');
  return w === 'x:anyone' ? 'Whoever has no rule above' : w === 'x:local' ? 'No sign-in and no token' : 'A script, used ' + (i.seen || 'never');
}
function whoTable(){
  const rows = (w) => {
    const list = S.rules[w], live = list.filter((r) => !ended(r)), show = live.length ? live : list;
    const until = show.map((r) => r.until).filter(Boolean)[0];
    const lines = show.map((r) => '<span class="rl"><b>' + esc(roleOf(r.role).name) + '</b></span>').join('');
    const where = show.map((r) => '<span class="rl' + (ended(r) ? ' dim' : '') + '">' + esc(whereText(r).join(' \u00b7 ')) + '</span>').join('');
    const given = w[0] === 'p' ? rulesFor(w) : [];
    const nothing = w === 'x:local' ? 'Only \u201cis it up?\u201d' : given.length ? 'Through ' + esc(andList([...new Set(given.map((r) => nameOf(r.from)))])) : 'Sees nothing';
    return '<tr class="pick' + (S.sel === w && (wide.matches || S.open) ? ' sel' : '') + '" data-a="sel" data-v="' + w + '"><td><button type="button" class="nm" data-a="sel" data-v="' + w + '">' + esc(nameOf(w)) + '</button><span class="s2">' + esc(subLine(w)) + '</span></td>'
      + '<td class="m-end">' + (lines || '<span class="s2">' + (given.length ? esc(andList([...new Set(given.map((r) => roleOf(r.role).name))])) : 'No role') + '</span>') + '</td><td class="m-sub">' + (where || '<span class="s2">' + nothing + '</span>') + '</td>'
      + '<td class="m-hide num">' + (until ? (until < NOW ? '<span class="s2">Ended ' + day(until) + '</span>' : day(until)) : '<span class="s2">' + (live.length ? 'Never' : '\u2013') + '</span>') + '</td></tr>';
  };
  return '<div class="card"><table class="tbl whot"><thead><tr><th>Who</th><th>Role</th><th>Where</th><th>Ends</th></tr></thead><tbody>'
    + GROUPS.map(([k, t]) => { const l = Object.keys(S.rules).filter((w) => k.includes(w[0])); return l.length ? '<tr class="grp-h"><td colspan="4">' + t + '</td></tr>' + l.map(rows).join('') : ''; }).join('')
    + '</tbody></table><div class="tfoot"><span>One file on the host, <code>access.json</code>. Saved ' + S.saved + '.</span>' + lnk('file', 'Edit the file') + '</div></div>';
}
const dirty = () => S.draft && JSON.stringify(S.draft) !== JSON.stringify(S.rules[S.sel]);
const cur = () => S.draft || S.rules[S.sel];
function edit(fn){ S.draft = clone(cur()); fn(S.draft); render(); }
function scope(r, i, area){
  const w = r[area], label = area === 'agents' ? 'Agents' : 'Tickets and runs', key = i + '|' + area;
  const mode = w.mode === 'all' && (w.hide.length || S.pickOpen[S.sel + '|' + key]) ? 'some' : w.mode, r0 = cur()[i];
  return '<div class="f"><span class="control-label">' + label + '</span>' + seg('mode', [['all', 'All'], ['some', 'Only some'], ['none', 'None']].map(([v, t]) => [key + '|' + v, t]), key + '|' + mode, label) + (mode === 'some' ? ticks(w, key, area, r0) : '') + '</div>';
}
/* an unticked agent that somebody here still sees another way: rules add up, so say through what */
function still(r0, a){
  const w = S.sel, sees = (r) => !ended(r) && covers(r, 'agents', a) && permsOf(r.role).includes('agents.see');
  const twin = cur().find((r) => r !== r0 && sees(r)); if(twin) return 'still visible through ' + roleOf(twin.role).name + ' here';
  if(w[0] === 'p'){ const s = sources(w).slice(1).find((x) => (S.rules[x] || []).some(sees)); return s ? 'still visible through ' + nameOf(s) : ''; }
  const one = (WHO[w].people || []).map((p) => [p, sources('p:' + p).find((x) => x !== w && (S.rules[x] || []).some(sees))]).filter((x) => x[1]);
  return one.length ? andList(one.map((x) => x[0])) + ' still ' + (one.length > 1 ? 'see' : 'sees') + ' it through ' + andList([...new Set(one.map((x) => x[1][0] === 'p' ? 'a rule of their own' : nameOf(x[1])))]) : '';
}
/* the one place where somebody gets or loses an agent: ticked is visible, unticked is hidden */
function ticks(w, key, area, r0){
  const row = (v, on, name, sub, cls = '') => '<label class="ckl ' + cls + '">' + check('tick', key + '|' + v, on, name) + '<span>' + esc(name) + (sub ? ' <span class="sub">' + esc(sub) + '</span>' : '') + '</span></label>';
  if(area === 'work'){
    const set = (head, k, l) => '<div class="tkh">' + head + '</div><div class="tkg">' + l.map((x) => row(k + ':' + x, w.mode === 'all' ? !w.hide.includes(k + ':' + x) : w.pick.includes(k + ':' + x), k === 'kind' ? KIND[x] : x)).join('') + '</div>';
    return '<div class="ticks">' + set('Work in a repo', 'repo', REPOS) + set('Work without a repo', 'kind', KINDS) + row('new', w.mode === 'all', 'New ones too', 'repos and kinds you add later', 'tkb last') + '</div>';
  }
  const on = (a) => covers({agents: w}, 'agents', a);
  return '<div class="ticks">' + BOXES.map((x) => { const l = AGENTS.filter((a) => a.box === x);
    return row('box:' + x, w.mode === 'all' ? l.every(on) : w.pick.includes('box:' + x), x, w.mode === 'all' ? 'the whole box' : 'the whole box, new agents too', 'tkb') + '<div class="tkg in">' + l.map((a) => row(a.name, on(a), a.name, on(a) ? '' : still(r0, a))).join('') + '</div>'; }).join('')
    + row('new', w.mode === 'all', 'New agents too', 'on any box', 'tkb last') + '</div>';
}
function panel(){
  const w = S.sel, list = cur(), i = WHO[w] || {}, locked = opt.file === 'bad';
  const via = w[0] === 'p' ? sources(w).slice(1).filter((s) => (S.rules[s] || []).some((r) => !ended(r))) : [];
  const members = w[0] === 'g' && (i.people || []).length ? 'Seen signing in: ' + andList(i.people) : w[0] === 'p' ? 'Last here: ' + (i.seen || 'never') : w === 'x:local' ? 'Status only is the most a caller without a name can get.' : w === 'x:anyone' ? 'Counts for everybody who can sign in, on top of their own rules.' : 'A script that shows this token. It can never do more than read.';
  const rules = {...S.rules, [w]: list};
  return '<div class="side ac"><span class="ref">' + kindOf(w) + '</span><h3>' + esc(nameOf(w)) + '</h3><p class="sub">' + esc(members) + '</p>'
    + (via.length ? '<div class="via">' + via.map((s) => '<div><span class="sub">From ' + esc(nameOf(s)) + '</span><span>' + esc(S.rules[s].filter((r) => !ended(r)).map((r) => roleOf(r.role).name).join(', ')) + '</span>' + lnk('sel', 'Open', s) + '</div>').join('') + '</div>' : '')
    + list.map((r, n) => '<fieldset class="rule"' + (locked ? ' disabled' : '') + '><legend class="vh">Role ' + (n + 1) + '</legend><div class="two"><div class="f"><span class="control-label">Role</span>' + drop('role', roleOf(r.role).name, n, 'Role') + '</div><div class="f"><span class="control-label">Ends</span>'
      + drop('until', r.until ? (ended(r) ? 'Ended ' : '') + day(r.until) : 'Never', n, 'Ends', ended(r) ? 'late' : '') + '</div></div>'
      + (r.role === 'admin' ? '<p class="sub">Admin always covers everything.</p>' : scope(r, n, 'agents') + scope(r, n, 'work'))
      + '<div class="rm">' + lnk('drop', 'Take this role away', n, 'bad') + '</div></fieldset>').join('')
    + (locked ? '' : '<div class="addr">' + lnk('addrole', list.length ? 'Add another role' : 'Give a role', '', '', 'aria-haspopup="listbox"') + '</div>')
    + '<h4>' + 'What ' + (w === 'x:anyone' ? 'they' : w[0] === 'g' || w[0] === 'p' ? esc(nameOf(w)) : 'this script') + ' can do' + (via.length ? ' in all' : '') + '</h4>' + (rulesFor(w, rules).length ? wordList(w, rules) : '<ul class="words"><li>' + st('off') + '<span>' + (w === 'x:local' ? 'Gets \u201cup\u201d or \u201cdown\u201d from /health and nothing else' : 'Sees nothing, not even that there is something') + '</span></li></ul>')
    + '<div class="acts">' + btn('save', 'Save', 'pri', '', dirty() && !locked ? '' : 'disabled') + (dirty() ? btn('revert', 'Undo changes') : '') + '</div></div>';
}

/* ---- Settings > Access > Agents */
const cellRole = (w, a) => { const list = (S.rules[w] || []).filter((r) => !ended(r) && covers(r, 'agents', a) && permsOf(r.role).includes('agents.see')); return list.sort((x, y) => permsOf(y.role).length - permsOf(x.role).length)[0]; };
const cols = () => Object.keys(S.rules).filter((w) => w[0] === 'g' && !S.rules[w].some((r) => r.role === 'admin'));
function cell(w, a){
  const r = cellRole(w, a);
  return '<button type="button" class="cell' + (r ? '' : ' hid') + '" aria-label="' + esc(a.name + ' for ' + nameOf(w) + ': ' + (r ? roleOf(r.role).name : 'Hidden') + '. Open ' + nameOf(w)) + '" data-a="goto" data-v="' + w + '">' + st(r ? 'ok' : 'off') + '<span>' + (r ? esc(roleOf(r.role).name) : 'Hidden') + '</span></button>';
}
const LATER = {name: 'New agents', box: '', role: 'Whatever you add later', later: 1};
function agentsTab(){
  const extra = (a) => Object.keys(S.rules).filter((w) => 'ptx'.includes(w[0]) && cellRole(w, a)).map(nameOf), list = AGENTS.concat(LATER);
  const head = '<p class="sub lead">Who sees which agent. Click a cell to change it: that opens the group under Who. Admins always see everything.</p>';
  if(phone.matches) return head + list.map((a) => '<div class="card am"><div class="amh"><b>' + a.name + '</b><span class="sub">' + (a.box || a.role) + '</span>' + (a.fresh ? '<span class="tag">New</span>' : '') + '</div>'
    + cols().map((w) => '<div class="amr"><span>' + esc(nameOf(w)) + '</span>' + cell(w, a) + '</div>').join('') + (extra(a).length ? '<div class="amr"><span class="sub">Also ' + esc(andList(extra(a))) + '</span></div>' : '') + '</div>').join('');
  return head + '<div class="card scx"><table class="tbl grid"><thead><tr><th>Agent</th>' + cols().map((w) => '<th>' + lnk('goto', esc(nameOf(w)), w) + '</th>').join('') + '<th>Others who see it</th></tr></thead><tbody>'
    + list.map((a) => '<tr><td><b>' + a.name + '</b>' + (a.fresh ? ' <span class="tag">New</span>' : '') + '<span class="s2">' + a.role + (a.box ? ' \u00b7 ' + a.box : '') + '</span></td>' + cols().map((w) => '<td>' + cell(w, a) + '</td>').join('')
      + '<td><span class="s2">' + (esc(andList(extra(a))) || 'Nobody') + '</span></td></tr>').join('') + '</tbody></table></div>';
}

/* ---- Settings > Access > Roles */
const uses = (id) => Object.values(S.rules).flat().filter((r) => r.role === id && !ended(r)).length;
function rolesTab(){
  const top = '<div class="lead"><p class="sub">The three built-in roles stay as they are. Copy one to change it.</p>' + '</div>';
  const perm = (p) => '<span class="pn">' + esc(p[1]) + (p[3] ? ' <button type="button" class="care" data-tip="' + esc(p[3]) + '" aria-label="Careful: ' + esc(p[3]) + '">' + st('block') + '</button>' : '') + '</span>' + (p[2] ? '<span class="s2">' + esc(p[2]) + '</span>' : '');
  const tick = (r, p) => r.built ? (permsOf(r.id).includes(p[0]) ? '<span class="yes" role="img" aria-label="Yes">\u2713</span>' : '<span class="no" role="img" aria-label="No">\u2013</span>') : check('perm', r.id + '|' + p[0], r.perms.includes(p[0]), r.name + ': ' + p[1], opt.file === 'bad');
  if(phone.matches){
    const r = roleOf(S.roleSel);
    return top + '<div class="card rcard"><div class="rhead">' + drop('roleSel', r.name, '', 'Role') + (r.built ? '' : btn('rolemenu', '\u22ef', 'sq', r.id, 'aria-label="More for ' + esc(r.name) + '" aria-haspopup="listbox"')) + '<p class="sub">' + esc(r.about) + '. ' + (r.built ? 'Built in. ' : '') + 'Used ' + plural(uses(r.id), 'time') + '.</p></div>'
      + PERMS.map((g) => '<h4>' + g[0] + '</h4>' + g[2].map((p) => '<div class="rline"><div>' + perm(p) + '</div>' + tick(r, p) + '</div>').join('')).join('') + '</div>';
  }
  return top + '<div class="card scx"><table class="tbl roles"><thead><tr><th>May</th>' + S.roles.map((r) => '<th><span class="rh"><b>' + esc(r.name) + '</b>' + (r.built ? '' : '<button type="button" class="dots" aria-haspopup="listbox" aria-label="More for ' + esc(r.name) + '" data-a="rolemenu" data-v="' + r.id + '">\u22ef</button>') + '</span><span class="s2">' + (r.built ? 'Built in' : 'Yours') + ' \u00b7 used ' + uses(r.id) + '\u00d7</span></th>').join('') + '</tr></thead><tbody>'
    + PERMS.map((g) => '<tr class="grp-h"><td colspan="' + (S.roles.length + 1) + '">' + g[0] + '</td></tr>' + g[2].map((p) => '<tr><td>' + perm(p) + '</td>' + S.roles.map((r) => '<td>' + tick(r, p) + '</td>').join('') + '</tr>').join('')).join('') + '</tbody></table></div>';
}

/* ---- Settings > Access > Log */
const LOGF = [['all', 'Everything'], ['access', 'Access changes'], ['action', 'Actions'], ['refused', 'Refused']];
function logTab(){
  const icon = {access: ['ok', 'Access changed'], action: ['run', 'Somebody used their access'], refused: ['fail', 'Refused']}, rows = S.log.filter((l) => S.logf === 'all' || l[0] === S.logf);
  return '<div class="card rows logs">'
    + rows.map((l) => '<div><span class="ticon" data-tip="' + icon[l[0]][1] + '">' + st(icon[l[0]][0]) + '<span class="vh">' + icon[l[0]][1] + ': </span></span><div class="h"><b>' + esc(l[2]) + '</b> ' + esc(l[3]) + '<div class="s">' + (l[4] ? '<s>' + esc(l[4]) + '</s> ' : '') + esc(l[5]) + '</div></div><span class="when lw">' + esc(l[1]) + '</span></div>').join('') + '</div>';
}

/* ---- the rules file, as it would be written: short things on one line, long ones broken up */
function fmt(v, pad = '', used = 0){
  if(v === null || typeof v !== 'object') return JSON.stringify(v);
  const arr = Array.isArray(v), [a, z] = arr ? '[]' : '{}', kids = arr ? v.map((x) => ['', x]) : Object.entries(v).filter((e) => e[1] !== undefined).map(([k, x]) => [JSON.stringify(k) + ': ', x]);
  const flat = (x) => x === null || typeof x !== 'object' ? JSON.stringify(x) : Array.isArray(x) ? '[' + x.map(flat).join(', ') + ']' : '{' + Object.entries(x).filter((e) => e[1] !== undefined).map(([k, y]) => JSON.stringify(k) + ': ' + flat(y)).join(', ') + '}';
  const one = flat(v), inner = pad + '  '; if(!kids.length || (pad && pad.length + used + one.length <= 100 && !(arr && pad.length < 3 && typeof v[0] === 'object'))) return one;
  if(arr && v.every((x) => typeof x !== 'object')){ const rows = ['']; for(const x of v.map((y) => JSON.stringify(y))){ if(rows.at(-1) && (inner + rows.at(-1) + x).length > 98) rows.push(''); rows[rows.length - 1] += (rows.at(-1) ? ', ' : '') + x; } return a + '\n' + inner + rows.join(',\n' + inner) + '\n' + pad + z; }
  return a + '\n' + kids.map(([k, x]) => inner + k + fmt(x, inner, k.length)).join(',\n') + '\n' + pad + z;
}
function fileText(){
  const sc = (w) => w.mode === 'none' ? undefined : w.mode === 'all' ? (w.hide.length ? {all: true, except: w.hide} : 'all') : w.pick;
  const who = (w) => w === 'x:anyone' ? {anyone: true} : w === 'x:local' ? {local: true} : {[{g: 'group', p: 'person', t: 'token'}[w[0]]]: w.slice(2)};
  const line = (w, r) => { const full = r.role === 'admin' || ['agents', 'work'].every((k) => r[k].mode === 'all' && !r[k].hide.length);
    return {...who(w), role: r.role, ...(full ? {} : {where: {agents: sc(r.agents), work: sc(r.work)}}), ...(r.until ? {until: new Date(r.until).toISOString().slice(0, 16) + 'Z'} : {})}; };
  const doc = {version: 1, roles: S.roles.filter((r) => !r.built).map((r) => ({id: r.id, name: r.name, about: r.about, may: r.perms})),
    rules: Object.entries(S.rules).flatMap(([w, l]) => l.map((r) => line(w, r)))};
  return fmt(doc) + '\n';
}

/* ---- Settings page */
function accessView(){
  if(opt.file === 'none') return first();
  const n = {who: Object.values(S.rules).filter((l) => l.length).length, agents: AGENTS.length, roles: S.roles.length};
  const pops = 'aria-haspopup="listbox"' + (opt.file === 'bad' ? ' disabled' : '');
  const top = '<div class="bar at">' + seg('tab', [['who', 'Who <b>' + n.who + '</b>'], ['agents', 'Agents <b>' + n.agents + '</b>'], ['roles', 'Roles <b>' + n.roles + '</b>'], ['log', 'Log']], S.tab, 'Access sections') + '<div class="atr">' + btn('asmenu', 'View as\u2026', '', '', 'aria-haspopup="listbox"') + (S.tab === 'log' ? drop('logf', LOGF.find((x) => x[0] === S.logf)[1], '', 'Show') : S.tab === 'roles' ? btn('newrole', 'New role', 'pri', '', pops) : btn('give', 'Give access', 'pri', '', pops)) + '</div></div>';
  const bad = opt.file !== 'bad' ? '' : '<div class="note bad" role="alert">' + st('block') + '<div><b>access.json has a mistake on line ' + (fileOnDisk().split('"opertor"')[0].split('\n').length) + ': there is no role \u201copertor\u201d.</b><span>The rules from 10:02 AM stay in force until the file is right again. Changes here wait until then.</span></div><div class="na">' + btn('file', 'Fix the file') + btn('lastgood', 'Go back to 10:02 AM', 'pri') + '</div></div>';
  return bad + top + (S.tab === 'who' ? '<div class="cols">' + whoTable() + (wide.matches ? '<div class="card" id="r-side">' + panel() + '</div>' : '') + '</div>' : S.tab === 'agents' ? agentsTab() : S.tab === 'roles' ? rolesTab() : logTab());
}
function first(){
  const row = (a, b, c) => '<tr><td><code>' + a + '</code></td><td class="m-sub">' + b + '</td><td class="m-sub"><b>' + c + '</b></td></tr>';
  return '<div class="card fst"><div class="side"><h3>A few group settings decide today</h3><p class="sub">Nothing changes until you press Start. These become your first rules, so everybody keeps what they have.</p></div>'
    + '<table class="tbl"><thead><tr><th>Setting</th><th>What it does now</th><th>Becomes</th></tr></thead><tbody>'
    + row('No setting', 'Whoever gets past the login sees every agent, ticket and run', 'Anyone signed in: Status only') + row('BROKER_MODULE_AGENTS_GROUP=staff', 'Opens the Agents tab, every agent in it', 'staff: Read-only') + row('BROKER_STREAM_GROUP=staff', 'Reads the transcripts of runs', 'staff: Read-only') + row('BROKER_ACTIONS_GROUP=staff', 'Every action', 'staff: Operator, plus pausing and the worker settings') + row('AGENTDIR_ANSWER_USERS=kim', 'Answers the agents’ questions', 'kim: Admin') + '</tbody></table>'
    + '<div class="side"><ul class="words"><li>' + st('ok') + '<span>The broker knows who you are: kim</span></li><li>' + st('ok') + '<span>It can tell people apart from scripts on this machine</span></li><li>' + st('ok') + '<span>You become the first admin</span></li></ul><div class="acts">' + btn('start', 'Start with these rules', 'pri') + '</div></div></div>';
}
function settings(){
  const tabs = ['Workers', 'Groups', 'Modules', 'Display', 'Access'];
  return '<div class="ph"><h1>Settings</h1></div><nav class="subtabs" aria-label="Settings sections">' + tabs.map((t) => '<a href="#" role="tab" data-a="' + (t === 'Access' ? 'noop' : 'same') + '" data-v="' + t + '" aria-selected="' + (t === 'Access') + '">' + t + '</a>').join('') + '</nav><div class="sec acc">' + accessView() + '</div>';
}

/* ---- the site, for whoever is looking. A thing they may not see is not in the list at all. */
const seen = () => AGENTS.filter((a) => ok('agents.see', a)), runs = () => RUNS.filter((r) => ok('work.see', r));
const title = (r) => r.names && !seen().some((a) => a.name === r.names) ? '' : r.title;
const upd = '<span class="upd">Updated just now</span>';
function runRows(list){ return '<div class="card"><table class="tbl"><thead><tr><th>Run</th><th>Status</th><th>Model</th><th>Time</th><th class="r">Tokens</th></tr></thead><tbody>' + list.map((r) => '<tr><td><span class="ref">#' + r.id + '</span><b>' + esc(title(r)) + '</b></td><td class="m-end"><span class="stw">' + st(r.st) + r.word + '</span></td><td class="m-sub">' + r.model + '</td><td class="m-hide">' + r.time + '</td><td class="m-hide r">' + r.tok + '</td></tr>').join('') + '</tbody></table>' + (list.length ? '' : '<div class="empty">No runs.</div>') + '</div>'; }
const PAGES = {
  now: () => { const a = seen(), r = runs(), ask = a.filter((x) => x.st === 'ask');
    const k = [['Running', r.filter((x) => x.st === 'run').length, 'runs'], ['Waiting', r.filter((x) => x.st === 'wait').length, 'runs'], ['Agents working', a.filter((x) => x.st === 'run').length, 'of ' + a.length], ['Need an answer', ask.length, 'agents']].filter((x, i) => i < 2 ? r.length : a.length);
    return '<div class="ph"><h1>Now</h1>' + upd + '</div><div class="card strip" style="--n:' + k.length + '">' + k.map((x) => '<div><div class="k">' + x[0] + '</div><div class="v"><b>' + x[1] + '</b><span>' + x[2] + '</span></div></div>').join('') + '</div>'
      + (r.length ? '<div class="sec"><h2>Runs <span class="cnt">' + r.length + '</span></h2>' + runRows(r) + '</div>' : '') + (a.length && !r.length ? '<div class="sec">' + fleetTable(a) + '</div>' : ''); },
  runs: () => '<div class="ph"><h1>Runs</h1>' + upd + '</div><div class="cols one">' + runRows(runs()) + '</div>',
  queue: () => '<div class="ph"><h1>Queue</h1>' + upd + '</div>' + (ok('broker.pause') ? '<div class="card"><div class="qrow"><span></span><span>Pause new work<span class="sub qs">Running workers finish.</span></span><button type="button" class="sw" role="switch" aria-label="Pause new work" aria-checked="' + S.paused + '" data-a="pause"></button></div></div><div class="sec"></div>' : '') + runRows(runs().filter((r) => r.st === 'wait')),
  fleet: () => '<div class="ph"><h1>Fleet</h1>' + upd + '</div>' + fleetTable(seen()),
  agents: () => { const list = seen(), a = list.find((x) => x.name === S.agent) || list[0]; const may = (p) => ok('agents.' + p, a);
    const tools = [['stop', 'Stop'], ['compact', 'Compact'], ['pane', may('type') ? 'Pane' : 'Watch pane']].filter(([p]) => may(p)).map(([, t]) => btn('demo', t)).join('');
    return '<div class="ph"><h1>Agents</h1>' + upd + '</div><div class="agv"><div class="card rows al">' + list.map((x) => '<button type="button" data-a="agent" data-v="' + x.name + '" class="' + (x === a ? 'on' : '') + '">' + st(x.st) + '<span class="h"><b>' + x.name + '</b><span class="s">' + x.word + '</span></span></button>').join('') + '</div>'
      + '<div class="card conv"><div class="conv-h"><b>' + a.name + '</b><span class="sub">' + a.model + '</span><span class="sp"></span>' + tools + '</div>' + (may('read') ? '<div class="tx"><p><b>pane, typed</b>How far are you?</p><p class="re"><b>' + a.name + '</b>' + esc(a.now) + '. Two of three steps are done, the last one runs now.</p>' + (a.st === 'ask' ? '<div class="q"><b>' + a.name + ' asks: may I run the migration on the test database?</b>' + (may('answer') ? '<div class="acts">' + btn('demo', 'Yes', 'pri') + btn('demo', 'No') + '</div>' : '<span class="sub">Somebody who may answer has to look at this.</span>') + '</div>' : '') + '</div>'
        : '<div class="empty">' + esc(a.now) + '. You can see its status, not its transcript.</div>') + (may('message') ? '<div class="msg"><label class="vh" for="m">Message ' + a.name + '</label><textarea id="m" rows="1" placeholder="Message ' + a.name + '"></textarea>' + btn('demo', 'Send', 'pri') + '</div>' : '') + '</div></div>'; }};
const fleetTable = (list) => '<div class="card"><table class="tbl"><thead><tr><th>Agent</th><th>Status</th><th>Model</th><th>Working on</th></tr></thead><tbody>' + list.map((a) => '<tr class="pick" data-a="agent" data-v="' + a.name + '"><td><b>' + a.name + '</b><span class="s2 g">' + a.role + ' \u00b7 ' + a.box + '</span></td><td class="m-end"><span class="stw">' + st(a.st) + a.word + '</span></td><td class="m-hide">' + a.model + '</td><td class="m-sub">' + esc(a.now) + '</td></tr>').join('') + '</tbody></table></div>';
const ICON = {now: '<path d="M3 12h4l3-7 4 14 3-7h4"/>', runs: '<path d="M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01"/>', queue: '<path d="M12 3 3 8l9 5 9-5-9-5ZM3 13l9 5 9-5"/>',
  fleet: '<circle cx="7" cy="7" r="3"/><circle cx="17" cy="7" r="3"/><circle cx="7" cy="17" r="3"/><circle cx="17" cy="17" r="3"/>', agents: '<path d="M5 5h14v10H10l-5 4z"/>'};
const navs = () => { const a = seen().length, r = runs().length; return [['now', 'Now', a || r], ['runs', 'Runs', r], ['queue', 'Queue', r], ['fleet', 'Fleet', a], ['agents', 'Agents', a]].filter((x) => x[2]); };

function render(){
  hideTip();
  const f = document.activeElement, keep = f && f.dataset && f.dataset.a ? {a: f.dataset.a, v: f.dataset.v} : null;
  const nav = navs(), gear = ok('broker.roles') || ok('broker.settings') || ok('broker.modules');
  if(S.as && S.view !== 'settings' && !nav.some((n) => n[0] === S.view)) S.view = nav.length ? nav[0][0] : 'nothing';
  if(S.view === 'nothing' && nav.length) S.view = nav[0][0];
  const link = ([v, t], svg) => '<a href="#" data-a="nav" data-v="' + v + '"' + (S.view === v ? ' aria-current="page"' : '') + '>' + (svg ? '<svg viewBox="0 0 24 24" aria-hidden="true">' + ICON[v] + '</svg><span>' + t + '</span>' : t) + '</a>';
  const theme = {auto: '\u25d0 Theme: auto', light: '\u2600 Theme: light', dark: '\u263e Theme: dark'}[document.documentElement.dataset.theme || 'auto'];
  const body = S.view === 'settings' && !S.as ? settings() : S.view === 'nothing' ? '<div class="nothing"><h1>Nothing here for you yet</h1><p class="sub">You are signed in' + (S.as && S.as[0] === 'p' ? ' as ' + esc(nameOf(S.as)) : '') + '. Ask whoever runs this broker for access.</p></div>' : PAGES[S.view]();
  $('app').innerHTML = '<header class="top"><div class="top-in"><div class="brand"><img class="logo" src="__LOGO__" width="24" height="24" alt=""><span class="d-only">eph-broker</span><span class="m-only vt">' + ({settings: 'Settings', nothing: 'eph-broker'}[S.view] || S.view[0].toUpperCase() + S.view.slice(1)) + '</span><span class="inst">Prototype</span><span class="dot d-only"></span></div>'
    + '<nav class="nav" aria-label="Views">' + nav.map((n) => link(n)).join('') + '</nav><div class="top-r"><button class="btn" id="theme" data-a="theme">' + theme + '</button>' + (gear && !S.as ? '<a class="btn sq ghost" id="settings-gear" href="#" data-a="nav" data-v="settings" aria-label="Settings" title="Settings">\u2699</a>' : '') + '</div></div>'
    + (S.as ? '<div class="asb"><div>' + st('ask') + '<span class="ast"><b>Viewing as ' + esc(S.as === 'x:anyone' ? 'somebody without a role' : (S.as[0] === 'g' ? 'the group ' : '') + nameOf(S.as)) + '.</b> <span class="d-only">These are the pages they get. Buttons do nothing here.</span></span>' + drop('asmenu', nameOf(S.as), '', 'View as') + btn('asstop', 'Stop') + '</div></div>' : '')
    + '</header><main class="page">' + body + '</main><nav class="tabbar" id="tabbar" aria-label="Views">' + nav.map((n) => link(n, 1)).join('') + '</nav>';
  if(S.open === 'who' && !wide.matches && S.tab === 'who' && S.view === 'settings' && !S.as) sheet(nameOf(S.sel), panel());
  else if(S.open === 'who') { S.open = null; $('sheet').close(); }
  if(keep) refind(keep)?.focus({preventScroll: true});
}
function sheet(head, body){
  const d = $('sheet'), top = d.scrollTop;
  document.body.append($('pop'), $('toast'));
  d.innerHTML = '<div class="detail-head"><h2>' + esc(head) + '</h2>' + btn('close', 'Close') + '</div>' + body;
  if(!d.open) d.showModal(); else d.scrollTop = top;
}
$('sheet').addEventListener('cancel', (e) => { e.preventDefault(); ACT.close(); });
$('sheet').addEventListener('close', () => { closeFile(); document.body.append($('pop'), $('toast'), $('tip')); if(S.open){ S.open = null; S.draft = null; render(); } });

/* ---- access.json in an editor: colors, mistakes at the line, names to pick from. The file and the page are two views of the same rules. */
let ED = null, edBase = '', edNow = null;
const fileDirty = () => !!ED && ED.text() !== edBase;
const fileOnDisk = () => opt.file === 'bad' ? fileText().replace('"role": "operator"', '"role": "opertor"') : fileText();
function fromFile(d){
  const sc = (v) => v === 'all' ? all() : Array.isArray(v) ? some(...v) : v && v.all ? all(...(v.except || [])) : none(), rules = Object.fromEntries(Object.keys(S.rules).map((w) => [w, []]));
  for(const r of d.rules || []){ const w = r.anyone ? 'x:anyone' : r.local ? 'x:local' : r.group ? 'g:' + r.group : r.person ? 'p:' + r.person : 't:' + r.token, x = r.where;
    WHO[w] = WHO[w] || {}; (rules[w] = rules[w] || []).push(r.role === 'admin' || !x ? rule(r.role, all(), all(), r.until ? Date.parse(r.until) : null) : rule(r.role, sc(x.agents), sc(x.work), r.until ? Date.parse(r.until) : null)); }
  const roles = S.roles.filter((r) => r.built).concat((d.roles || []).map((r) => { const l = new Set(r.may || []); for(const p of [...l]) for(let q = p; q; q = NEEDS[q]) l.add(q); return {id: r.id, name: r.name || r.id, about: r.about || '', perms: ALLP.filter((p) => l.has(p))}; }));
  return {rules, roles};
}
function inState(next, fn){ const keep = {rules: S.rules, roles: S.roles}; Object.assign(S, next); try { return fn(); } finally { Object.assign(S, keep); } }
function changes(next){
  const out = [], old = fromFile(JSON.parse(fileText())), same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  for(const w of new Set([...Object.keys(old.rules), ...Object.keys(next.rules)])){ const a = old.rules[w] || [], b = next.rules[w] || []; if(!same(a, b)) out.push([nameOf(w), inState(old, () => ruleWords(a)), inState(next, () => ruleWords(b))]); }
  for(const id of new Set([...old.roles, ...next.roles].map((r) => r.id))){ const a = old.roles.find((r) => r.id === id), b = next.roles.find((r) => r.id === id); if(!same(a, b)) out.push(['Role ' + (b || a).name, a ? plural(a.perms.length, 'permission') : 'Not there', b ? plural(b.perms.length, 'permission') : 'Deleted']); }
  return out;
}
const draftOf = (text) => { try { return fromFile(JSON.parse(text)); } catch(e){ return null; } };
const vocab = () => ({agents: AGENTS, boxes: BOXES, kinds: KINDS, repos: REPOS, perms: PERMS.flatMap((g) => g[2].map((p) => ({id: p[0], label: p[1], about: p[2], care: p[3]}))), builtin: S.roles.filter((r) => r.built),
  roles: () => (draftOf(ED ? ED.text() : '') || S).roles, who: (k) => Object.keys(WHO).filter((w) => w[0] === k[0]).map((w) => w.slice(2)),
  dates: [['Tomorrow', 1], ['In a week', 7], ['In a month', 30], ['In three months', 90]].map(([t, n]) => [t, new Date(at(n)).toISOString().slice(0, 16) + 'Z'])});
function openFile(){
  S.open = 'file'; edBase = fileOnDisk();
  const d = $('sheet'); document.body.append($('pop'), $('toast')); d.classList.add('filed');
  d.innerHTML = '<div class="detail-head"><div class="edt"><h2>access.json</h2><span class="sub" id="edstate"></span></div>' + btn('edsave', 'Save', 'pri') + btn('close', 'Close') + '</div>'
    + '<div class="edbar">' + btn('edadd', 'Add a rule', '', '', 'aria-haspopup="listbox"') + btn('edfmt', 'Tidy up') + btn('edfind', 'Find') + btn('edundo', 'Undo') + btn('edredo', 'Redo') + '<span class="sub edpos" id="edpos"></span></div>'
    + '<div class="edmain"><div class="edhost" id="edhost"></div><aside class="edside" id="edside" aria-label="About this file"></aside></div>';
  if(!d.open) d.showModal();
  ED = AccessEditor.open({parent: $('edhost'), doc: edBase, vocab: vocab(), tell: fileSide, save: saveFile});
  const first = ED.now().find((x) => x.severity === 'error'); if(first) goProblem(first); else ED.view.focus();
}
function closeFile(){ if(!ED) return; ED.stop(); ED = null; edNow = null; $('sheet').classList.remove('filed'); }
const goProblem = (p) => p && ED.go(p.to - p.from > 1 ? p.to - 1 : p.to);
$('sheet').addEventListener('keydown', (e) => { if(ED && (e.ctrlKey || e.metaKey) && e.key === 's' && !e.defaultPrevented){ e.preventDefault(); saveFile(); } });
function fileSide(n = edNow){
  if(!n || !$('edside')) return; edNow = n;
  const bad = n.problems.filter((p) => p.severity === 'error').length, next = bad ? null : draftOf(n.text), diff = next ? changes(next) : [], unsaved = n.text !== edBase;
  $('edpos').textContent = 'Line ' + n.line + ', column ' + n.col;
  $('edstate').textContent = unsaved ? 'Not saved yet' : opt.file === 'bad' ? 'Not in use, it has a mistake' : 'In use. Saved ' + S.saved;
  $('sheet').querySelector('[data-a=edsave]').disabled = !unsaved;
  let here = '<p class="sub">Put the cursor on a rule to read it in plain words.</p>';
  if(next && n.rule >= 0){ const r = JSON.parse(n.text).rules[n.rule], one = fromFile({rules: [r]}).rules, w = Object.keys(one).find((k) => one[k].length); here = '<p class="edwho"><b>' + esc(nameOf(w)) + '</b>, only through this rule</p>' + (ended(one[w][0]) ? '<p class="sub">It has ended and does nothing.</p>' : inState(next, () => wordList(w, {[w]: one[w]}))); }
  $('edside').innerHTML = '<section><h3>' + (n.problems.length ? plural(n.problems.length, 'thing') + ' to look at' : 'No mistakes') + '</h3>' + (n.problems.length ? '<ul class="edp">' + n.problems.map((p, i) => '<li>' + st({error: 'block', warning: 'ask', info: 'off'}[p.severity]) + '<div><button type="button" data-a="edgo" data-v="' + i + '"><span class="sub">Line ' + p.line + '</span> ' + esc(p.message) + '</button>' + (p.actions && p.actions.length ? lnk('edfix', esc(p.actions[0].name), i) : '') + '</div></li>').join('') + '</ul>' : '<p class="sub">Every name and role in here exists.</p>') + '</section>'
    + '<section class="edhere"><h3>This rule</h3>' + here + '</section>'
    + '<section class="eddiff"><h3>What saving changes</h3>' + (bad ? '<p class="sub">First fix the ' + (bad === 1 ? 'mistake' : 'mistakes') + ' above.</p>' : diff.length ? '<dl>' + diff.map(([k, a, b]) => '<dt>' + esc(k) + '</dt><dd><s>' + esc(a) + '</s> ' + esc(b) + '</dd>').join('') + '</dl>' : '<p class="sub">' + (unsaved ? 'Only the layout of the file.' : 'Nothing yet.') + '</p>') + '</section>'
    + '<p class="sub edkeys">Ctrl Space: names to pick from<br>Ctrl S: save \u00b7 Ctrl F: find<br>On a Mac: \u2318 for save and find</p>';
}
function saveFile(){
  const wrong = ED.now().find((p) => p.severity === 'error'), text = ED.text(); if(wrong){ goProblem(wrong); return toast('Not saved. ' + wrong.message); }
  if(!fileDirty()) return;
  const next = draftOf(text), diff = changes(next);
  if(!diff.length && opt.file !== 'bad'){ edBase = text; S.saved = 'just now'; fileSide({...edNow, text}); return toast('Saved. Only the layout changed.'); }
  const done = commit('edited the file: ' + (andList(diff.map((d) => d[0])) || 'fixed the mistake'), diff.map((d) => d[1]).join('; '), diff.map((d) => d[2]).join('; '), () => { S.rules = next.rules; S.roles = next.roles; if(!S.roles.some((r) => r.id === S.roleSel)) S.roleSel = 'admin'; if(!S.rules[S.sel]) S.sel = 'g:friends'; });
  if(!done) return;
  edBase = text; if(opt.file === 'bad') setOpt('file', 'ok'); fileSide({...edNow, text});
}

/* ---- what a small sign means: on hover, on focus, on a tap */
const tip = $('tip'); let tipFor = null, tipT;
function showTip(e){ clearTimeout(tipT); if(tipFor === e) return; tipFor = e; tip.textContent = e.dataset.tip; (e.closest('dialog') || document.body).append(tip); tip.hidden = false;
  const r = e.getBoundingClientRect(), w = tip.offsetWidth, h = tip.offsetHeight; tip.style.left = Math.max(8, Math.min(r.left + r.width / 2 - w / 2, innerWidth - w - 8)) + 'px'; tip.style.top = (r.top - h - 6 > 8 ? r.top - h - 6 : r.bottom + 6) + 'px'; }
function hideTip(){ clearTimeout(tipT); tipFor = null; tip.hidden = true; }
document.addEventListener('pointerover', (e) => { if(e.pointerType === 'touch') return; const t = e.target.closest('[data-tip]'); if(t) showTip(t); else if(tipFor && e.target.closest('#tip')) clearTimeout(tipT); else if(tipFor){ clearTimeout(tipT); tipT = setTimeout(hideTip, 150); } });
document.addEventListener('focusin', (e) => { const t = e.target.closest('[data-tip]'); if(t && t.matches(':focus-visible')) showTip(t); });
document.addEventListener('focusout', hideTip);
document.addEventListener('scroll', hideTip, true);
document.addEventListener('keydown', (e) => { if(e.key === 'Escape' && tipFor){ hideTip(); e.preventDefault(); } });
document.addEventListener('click', (e) => { const t = e.target.closest('[data-tip]'); if(t) showTip(t); else hideTip(); });

/* ---- what the buttons do */
const roleMenu = (from, curId, done, extra = []) => menu(from, extra.concat(S.roles.map((r) => ({v: r.id, t: r.name, s: r.about}))), curId, done);
const ruleWords = (l) => l.map((r) => roleOf(r.role).name + ' on ' + whereText(r).join(', ').replace(/^A/, 'a').replace(/, (All|No)/g, (m) => m.toLowerCase())).join('; ') || 'No role';
const leave = (then) => { if(fileDirty() && !confirm('Close the file without saving your changes?')) return; if(dirty() && !confirm('Drop the unsaved changes for ' + nameOf(S.sel) + '?')) return; S.draft = null; then(); };
const asMenu = (from) => menu(from, [{head: 'Groups'}, ...Object.keys(S.rules).filter((w) => w[0] === 'g').map((w) => ({v: w, t: nameOf(w), s: subLine(w)})), {head: 'People'}, ...Object.keys(WHO).filter((w) => w[0] === 'p' && w !== 'p:kim').map((w) => ({v: w, t: nameOf(w), s: subLine(w)})), {head: 'Nobody in particular'}, {v: 'x:anyone', t: 'Anyone signed in', s: 'Somebody without a rule'}], S.as, (v) => { S.as = v; $('toast').hidden = true; if(S.view === 'settings') S.view = 'now'; S.open = null; if($('sheet').open) $('sheet').close(); scrollTo(0, 0); render(); });
const ACT = {
  noop(){}, same(){ toast('This part of the page stays as it is today.'); },
  demo(){ toast(S.as ? 'Buttons do nothing while you view as somebody else.' : 'Only the Access page works in this prototype.'); },
  nav(v){ leave(() => { S.view = v; scrollTo(0, 0); render(); }); },
  tab(v){ leave(() => { S.tab = v; render(); }); }, logf(v, b){ menu(b, LOGF.map(([k, t]) => ({v: k, t})), S.logf, (k) => { S.logf = k; render(); }); },
  sel(v){ if(v === S.sel && (S.open || wide.matches)) return; leave(() => { S.sel = v; S.open = 'who'; render(); if(!wide.matches) $('sheet').scrollTop = 0; }); },
  goto(v){ S.tab = 'who'; S.sel = v; S.open = 'who'; render(); },
  close(){ leave(() => { S.open = null; closeFile(); $('sheet').close(); render(); }); },
  role(v, b){ roleMenu(b, cur()[v].role, (r) => edit((d) => { d[v].role = r; })); },
  until(v, b){ menu(b, [['', 'Never'], ['1', 'Tomorrow'], ['7', 'In a week'], ['30', 'In a month'], ['90', 'In three months']].map(([n, t]) => ({v: n, t, s: n ? 'At the end of ' + day(at(+n)) : ''})), null, (n) => edit((d) => { d[v].until = n ? at(+n) : null; })); },
  mode(v){ const [i, area, m] = v.split('|'), k = S.sel + '|' + i + '|' + area; S.pickOpen[k] = m === 'some'; edit((d) => { const w = d[i][area]; if(m === 'some' && w.mode === 'all') return; if(m !== 'some') { w.hide = []; w.pick = []; } w.mode = m; }); },
  tick(v){ const [i, area, x] = v.split('|'), flip = (l, y, on) => { const n = l.filter((z) => z !== y); if(on) n.push(y); return n; };
    S.pickOpen[S.sel + '|' + i + '|' + area] = true;
    edit((d) => { const w = d[i][area], box = AGENTS.filter((a) => 'box:' + a.box === x).map((a) => a.name), on = (n) => covers({agents: w}, 'agents', AGENTS.find((a) => a.name === n));
      if(area === 'work'){ const every = REPOS.map((r) => 'repo:' + r).concat(KINDS.map((k) => 'kind:' + k));
        if(x === 'new'){ if(w.mode === 'all') Object.assign(w, {mode: 'some', pick: every.filter((y) => !w.hide.includes(y)), hide: []}); else Object.assign(w, {mode: 'all', hide: every.filter((y) => !w.pick.includes(y)), pick: []}); return; }
        if(w.mode === 'all') w.hide = flip(w.hide, x, !w.hide.includes(x)); else w.pick = flip(w.pick, x, !w.pick.includes(x)); return; }
      if(x === 'new'){ const seen = AGENTS.filter((a) => on(a.name)).map((a) => a.name); if(w.mode === 'all') Object.assign(w, {mode: 'some', pick: seen, hide: []}); else Object.assign(w, {mode: 'all', hide: AGENTS.map((a) => a.name).filter((n) => !seen.includes(n)), pick: []}); return; }
      if(w.mode === 'all'){ if(box.length){ const all = box.every(on); w.hide = w.hide.filter((n) => !box.includes(n)).concat(all ? box : []); } else w.hide = flip(w.hide, x, on(x)); return; }
      if(box.length){ const had = w.pick.includes(x); w.pick = w.pick.filter((n) => n !== x && !box.includes(n)); if(!had) w.pick.push(x); return; }
      const a = AGENTS.find((y) => y.name === x), was = on(x), whole = 'box:' + a.box;
      if(was && w.pick.includes(whole)) w.pick = w.pick.filter((n) => n !== whole).concat(AGENTS.filter((o) => o.box === a.box && !w.pick.includes(o.name)).map((o) => o.name));
      w.pick = flip(w.pick, x, !was); }); },
  drop(v){ edit((d) => { d.splice(v, 1); }); },
  addrole(v, b){ const opts = S.sel === 'x:local' || S.sel[0] === 't' ? S.roles.filter((r) => r.perms.every((p) => p.endsWith('.see') || p.endsWith('.read') || p === 'broker.usage')) : S.roles; menu(b, opts.map((r) => ({v: r.id, t: r.name, s: r.about})), null, (r) => edit((d) => { d.push(rule(r, d.length ? some() : all(), d.length ? none() : all())); })); },
  revert(){ S.draft = null; render(); },
  save(){ const w = S.sel, d = S.draft, was = ruleWords(S.rules[w]), is = ruleWords(d);
    commit('changed the access of ' + nameOf(w), was, is, () => { S.rules[w] = d; S.draft = null; }); },
  undo(){ Object.assign(S, S.undo); S.draft = null; $('toast').hidden = true; render(); if(ED){ edBase = fileOnDisk(); ED.set(edBase); fileSide({...edNow, text: edBase}); } },
  perm(v){ const [id, p] = v.split('|'), r = roleOf(id), on = r.perms.includes(p), name = PERMS.flatMap((g) => g[2]).find((x) => x[0] === p)[1];
    commit((on ? 'took \u201c' : 'added \u201c') + name + (on ? '\u201d from ' : '\u201d to ') + r.name, '', '', () => { let l = new Set(r.perms); if(on){ l.delete(p); for(let i = 0; i < 3; i++) for(const q of [...l]) if(NEEDS[q] && !l.has(NEEDS[q])) l.delete(q); } else for(let q = p; q; q = NEEDS[q]) l.add(q); r.perms = ALLP.filter((q) => l.has(q)); }); },
  roleSel(v, b){ roleMenu(b, S.roleSel, (r) => { S.roleSel = r; render(); }); },
  newrole(v, b){ menu(b, [{head: 'Start from'}, ...S.roles.map((r) => ({v: r.id, t: 'A copy of ' + r.name, s: r.about}))], null, (from) => { const name = (prompt('Name of the new role', roleOf(from).name + ' 2') || '').trim(); if(!name) return; const id = name.toLowerCase().replace(/[^a-z0-9]+/g, '-'); if(S.roles.some((r) => r.id === id)) return toast('There is already a role with that name.');
    commit('made the role ' + name, '', 'A copy of ' + roleOf(from).name, () => { S.roles.push({id, name, about: 'A copy of ' + roleOf(from).name, perms: permsOf(from).slice()}); S.roleSel = id; }); }); },
  rolemenu(v, b){ const r = roleOf(v); menu(b, [{v: 'name', t: 'Rename'}, {v: 'del', t: 'Delete', s: uses(v) ? 'Used ' + uses(v) + '\u00d7: take it away there first' : '', off: uses(v) > 0}], null, (x) => { if(x === 'del') return commit('deleted the role ' + r.name, '', '', () => { S.roles = S.roles.filter((y) => y !== r); S.roleSel = 'admin'; });
    const name = (prompt('New name', r.name) || '').trim(); if(name) commit('renamed ' + r.name + ' to ' + name, '', '', () => { r.name = name; }); }); },
  give(v, b){ menu(b, [{v: 'g', t: 'A group', s: 'Exactly as your login names it'}, {v: 'p', t: 'A person', s: 'Also before they first sign in'}, {v: 't', t: 'A script', s: 'With a read token'}], null, (k) => { const name = (prompt({g: 'Name of the group', p: 'User name', t: 'Name of the token'}[k]) || '').trim(); if(!name) return; const w = k + ':' + name; WHO[w] = WHO[w] || {}; S.rules[w] = S.rules[w] || []; S.tab = 'who'; S.sel = w; S.open = 'who'; S.draft = S.rules[w].length ? null : [rule(k === 't' ? 'status-only' : 'read-only', all(), all(), false)]; render(); }); },
  asmenu(v, b){ asMenu(b); }, as(v){ S.as = v; $('toast').hidden = true; S.view = 'now'; S.open = null; if($('sheet').open) $('sheet').close(); scrollTo(0, 0); render(); },
  asstop(){ S.as = null; S.view = 'settings'; render(); },
  agent(v){ S.agent = v; S.view = 'agents'; render(); },
  pause(){ if(S.as) return ACT.demo(); S.paused = !S.paused; render(); },
  file(){ openFile(); }, edundo(){ ED.undo(); }, edredo(){ ED.redo(); }, edfind(){ ED.find(); }, edsave(){ saveFile(); },
  edfmt(){ let d; try { d = JSON.parse(ED.text()); } catch(e){ goProblem(ED.now()[0]); return toast('Fix this first, then the file can be tidied up.'); } ED.set(fmt(d) + '\n'); },
  edgo(v){ goProblem(ED.now()[v]); }, edfix(v){ const d = ED.now()[v]; d.actions[0].apply(ED.view, d.from, d.to); ED.view.focus(); },
  edadd(v, b){ menu(b, [{v: 'group', t: 'For a group', s: 'Exactly as your login names it'}, {v: 'person', t: 'For a person', s: 'Also before they first sign in'}, {v: 'token', t: 'For a script', s: 'With a read token'}], null, (k) => { if(!ED.addRule(k)) toast('The file has no list of rules yet: \u201crules\u201d: [ ]'); }); },
  start(){ setOpt('file', 'ok'); toast('Rules are on. You are the first admin.'); },
  lastgood(){ setOpt('file', 'ok'); toast('Back to the rules from 10:02 AM. The broken file is kept as access.json.broken.'); },
  theme(){ const r = document.documentElement, next = {auto: 'light', light: 'dark', dark: 'auto'}[r.dataset.theme || 'auto']; if(next === 'auto') delete r.dataset.theme; else r.dataset.theme = next; render(); }};
document.addEventListener('click', (e) => { const b = e.target.closest('[data-a]'); if(!b) return; if(b.tagName === 'A') e.preventDefault(); if(ACT[b.dataset.a]) ACT[b.dataset.a](b.dataset.v, b); });
function setOpt(k, v){ opt[k] = v; for(const b of document.querySelectorAll('[data-o="' + k + '"] button')) b.setAttribute('aria-pressed', b.dataset.v === v); render(); }
document.querySelector('.proto').addEventListener('click', (e) => { const b = e.target.closest('[data-o] button'); if(b){ if(b.parentNode.dataset.o === 'file'){ S.as = null; S.view = 'settings'; S.tab = 'who'; S.draft = null; } setOpt(b.parentNode.dataset.o, b.dataset.v); } });
$('more').onclick = () => { const on = document.querySelector('.proto').classList.toggle('open'); $('more').setAttribute('aria-expanded', on); };
$('again').onclick = () => { reset(); setOpt('file', 'ok'); scrollTo(0, 0); };
wide.addEventListener('change', render); phone.addEventListener('change', render);
reset(); render();
