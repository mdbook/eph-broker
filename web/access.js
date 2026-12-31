// access.js: Settings > Access: who sees and does what. Drawn as the approved mockup has it (docs/mockups/access/).
//
// GET /access brings the rules file and the names that exist. Every change makes a whole new file text and sends it to
// POST /access/save with the version it was made for; the broker checks it and says no to what would go wrong.
import {frame, esc, clone, andList, plural, wide, phone, st, btn, lnk, seg, drop, check, ask} from './frame.js';
import {PERMS, READING, BUILT, labelOf, all, some, none, rule, withNeeds, withoutPerm, fromDoc, toDoc, fmt, ended, covers, allows} from './access-rules.js';

const LATER = {name: 'New agents', boxes: [], role: 'Whatever you add later', later: 1};
const EMPTY = {rules: [], roles: []};
const LOGF = [['all', 'Everything'], ['access', 'Access changes'], ['action', 'Actions'], ['refused', 'Refused']];

export function mount(host, {rights}){
  const S = {state: 'loading', rules: {}, roles: BUILT, pickOpen: {}, tab: 'who', sel: '', draft: null, open: null, logf: 'all', log: null, roleSel: '',
    undo: null, busy: false, me: {name: '', groups: []}, people: [], tokens: [], agents: [], boxes: [], repos: [], kinds: [], fixed: {}, terminal: ''};
  let file = null;                // the file editor, once it has been opened

  /* ---- names and words */
  const kindOf = (w) => ({g: 'Group from the login', p: 'Person', t: 'Read token', x: 'Everyone else'}[w[0]]);
  const nameOf = (w) => w === 'x:anyone' ? 'Anyone signed in' : w === 'x:local' ? 'Scripts on this machine' : w.slice(2);
  const roleOf = (id) => S.roles.find((r) => r.id === id) || {id, name: id, about: '', perms: []};
  const permsOf = (id) => roleOf(id).perms;
  const thing = (v) => v.startsWith('box:') ? 'box ' + v.slice(4) : v.startsWith('repo:') ? 'repo ' + v.slice(5) : v.startsWith('kind:') ? v.slice(5) : v;
  const some8 = (a) => andList(a.length > 8 ? [...a.slice(0, 7), a.length - 7 + ' more'] : a);
  const date = (t) => new Date(t), today = (t) => date(t).toDateString() === new Date().toDateString();
  const day = (t) => date(t).toLocaleDateString('en-US', {month: 'short', day: 'numeric', ...(date(t).getFullYear() !== new Date().getFullYear() && {year: 'numeric'})});
  const clock = (s) => (today(s * 1000) ? '' : day(s * 1000) + ', ') + date(s * 1000).toLocaleTimeString('en-US', {hour: 'numeric', minute: '2-digit'});
  const ago = (s) => { if(!s) return 'never'; const m = (Date.now() / 1000 - s) / 60;
    return m < 1 ? 'just now' : m < 60 ? Math.floor(m) + ' min ago' : m < 1440 ? plural(Math.floor(m / 60), 'hour') + ' ago' : m < 2880 ? 'yesterday' : m < 43200 ? Math.floor(m / 1440) + ' days ago' : 'on ' + day(s * 1000); };
  const dayEnd = (n) => { const d = new Date(Date.now() + n * 864e5); d.setHours(23, 59, 0, 0); return d.getTime(); };
  const isMe = (w) => w === 'p:' + S.me.name || (w[0] === 'g' && S.me.groups.includes(w.slice(2)));
  const info = (w) => w[0] === 'g' ? {people: S.people.filter((p) => p.groups.includes(w.slice(2))).map((p) => p.name)} : (w[0] === 'p' ? S.people : w[0] === 't' ? S.tokens : []).find((x) => x.name === w.slice(2)) || {};
  const rulesOf = (w) => S.rules[w] || [];

  /* ---- the check */
  const sources = (w) => (w[0] === 'p' ? [w, ...(info(w).groups || []).map((g) => 'g:' + g), 'x:anyone'] : w[0] === 'g' ? [w, 'x:anyone'] : [w]);
  const rulesFor = (w, rules = S.rules) => sources(w).flatMap((s) => [...(rules[s] || []), ...(S.fixed[s] || [])].filter((r) => !ended(r)).map((r) => ({...r, from: s})));
  // An agent that could be on several boxes counts only when it is covered on all of them, as at the broker.
  const spots = (a) => a.later ? [a] : a.boxes && a.boxes.length ? a.boxes.map((box) => ({name: a.name, box})) : a.boxes ? [{name: a.name, box: null}] : [a];
  const can = (w, perm, t, rules) => { const mine = rulesFor(w, rules); return (t ? spots(t) : [t]).every((x) => allows(mine, permsOf, perm, x)); };
  const reaches = (r, a) => spots(a).every((x) => covers(r, 'agents', x));

  /* ---- what a rule says, in words */
  function whereText(r){
    if(r.role === 'admin') return ['Everything'];
    const out = [], a = r.agents, w = r.work;
    out.push(a.mode === 'all' ? 'All agents' + (a.hide.length ? ' except ' + some8(a.hide.map(thing)) : '') : a.mode === 'some' ? (a.pick.length ? 'Only ' + some8(a.pick.map(thing)) : 'No agents yet') : 'No agents');
    out.push(w.mode === 'all' ? 'All tickets' + (w.hide.length ? ' except ' + some8(w.hide.map(thing)) : '') : w.mode === 'some' ? (w.pick.length ? 'Tickets: ' + some8(w.pick.map(thing)) : 'No tickets yet') : 'No tickets');
    return out;
  }
  const ruleWords = (l) => l.map((r) => roleOf(r.role).name + ' on ' + whereText(r).join(', ').replace(/^[A-Z]/, (c) => c.toLowerCase()).replace(/, (All|No)/g, (m) => m.toLowerCase())).join('; ') || 'No role';
  const VERB = {'agents.message': 'message', 'agents.stop': 'stop', 'agents.compact': 'compact or clear', 'agents.answer': 'answer the questions of', 'agents.pane': 'watch the pane of', 'agents.type': 'type into the pane of',
    'work.message': 'message', 'work.cancel': 'cancel', 'work.rerun': 'rerun', 'work.front': 'move up', 'work.model': 'choose the model for'};
  const places = () => S.repos.map((repo) => ({repo, kind: ''})).concat(S.kinds.map((kind) => ({repo: '', kind})));
  function words(w, rules){
    const out = [], C = (p, t) => can(w, p, t, rules);
    if(rulesFor(w, rules).some((r) => r.role === 'admin')) return [['ok', 'Sees and does everything']];
    const acts = (area, things, name) => {
      const sets = new Map();
      for(const p of Object.keys(VERB).filter((k) => k.startsWith(area + '.'))){
        const on = things.filter((t) => C(p, t)); if(!on.length) continue;
        const key = on.length === things.length ? '' : some8(on.map(name)); sets.set(key, (sets.get(key) || []).concat(VERB[p]));
      }
      for(const [key, verbs] of sets) out.push(['ok', 'Can ' + andList(verbs) + ' ' + (key || 'them')]);
      if(!sets.size) out.push(['off', 'Can’t send, stop or change anything there']);
    };
    const later = C('agents.see', LATER), every = S.agents.concat(LATER), A = every.filter((t) => C('agents.see', t)), named = A.filter((t) => !t.later), agent = (t) => t.later ? 'new ones' : t.name;
    if(!A.length) out.push(['off', 'Sees no agents']);
    else {
      const hid = S.agents.filter((t) => !A.includes(t)).map((t) => t.name), rd = A.filter((t) => C('agents.read', t));
      out.push(['ok', 'Sees ' + (hid.length ? named.length + ' of ' + S.agents.length + ' agents' + (later && hid.length < 9 ? ', not ' + andList(hid) : named.length ? ': ' + some8(named.map((t) => t.name)) : '') : 'every agent' + (later ? '' : ', no new ones'))]);
      out.push(rd.length ? ['ok', 'Reads ' + (rd.length === A.length ? 'their transcripts' : 'the transcripts of ' + some8(rd.map(agent)))] : ['off', 'Can’t read transcripts']);
      acts('agents', A, agent);
    }
    const P = places().concat({later: 1}), T = P.filter((t) => C('work.see', t)), place = (t) => t.later ? 'new ones' : t.repo || t.kind;
    if(!T.length) out.push(['off', 'Sees no tickets or runs']);
    else {
      const hid = P.filter((t) => !T.includes(t)), rd = T.filter((t) => C('work.read', t));
      out.push(['ok', !hid.length ? 'Sees all tickets and runs' : T.some((t) => t.later) ? 'Sees all tickets and runs, not of ' + some8(hid.map(place)) : 'Sees tickets and runs of ' + some8(T.map(place))]);
      out.push(rd.length ? ['ok', 'Reads ' + (rd.length === T.length ? 'their logs' : 'the logs of ' + some8(rd.map(place)))] : ['off', 'Can’t read logs']);
      acts('work', T, place);
    }
    const B = PERMS[2][2].filter((p) => C(p[0], null)).map((p) => p[1].toLowerCase());
    if(B.length) out.push(['ok', 'Broker: ' + andList(B)]);
    return out;
  }
  const wordList = (w, rules) => '<ul class="words">' + words(w, rules).map(([k, t]) => '<li>' + st(k) + '<span>' + esc(t) + '</span></li>').join('') + '</ul>';

  /* ---- Who */
  const GROUPS = [['g', 'Groups from the login'], ['p', 'People'], ['tx', 'Everyone else and scripts']];
  function everybody(){
    const set = new Set([...Object.keys(S.rules).filter((w) => w[0] !== 'x'), ...S.people.map((p) => 'p:' + p.name), ...S.tokens.map((t) => 't:' + t.name), ...(S.draft && S.sel ? [S.sel] : [])]);
    const list = [...set], by = (k) => list.filter((w) => w[0] === k);
    return [...by('g'), ...by('p').sort((a, b) => a.localeCompare(b)), ...by('t').sort(), 'x:anyone', 'x:local'];
  }
  function subLine(w){
    const i = info(w);
    if(w[0] === 'g') return (i.people.length ? plural(i.people.length, 'person', 'people') : 'Nobody seen yet') + (isMe(w) ? ', you too' : '');
    if(w[0] === 'p') return (i.at ? (i.groups.length ? 'In ' + some8(i.groups) : 'In no group') : 'Not signed in yet') + (isMe(w) ? ', you' : '');
    return w === 'x:anyone' ? 'On top of their own rules' : w === 'x:local' ? 'No sign-in and no token' : 'A script, used ' + ago(i.at);
  }
  function whoTable(){
    const rows = (w) => {
      const list = rulesOf(w), live = list.filter((r) => !ended(r)), show = live.length ? live : list;
      const until = show.map((r) => r.until).filter(Boolean).sort((a, b) => a - b)[0];
      const lines = show.map((r) => '<span class="rl"><b>' + esc(roleOf(r.role).name) + '</b></span>').join('');
      const where = show.map((r) => '<span class="rl' + (ended(r) ? ' dim' : '') + '">' + esc(whereText(r).join(' · ')) + '</span>').join('');
      const given = w[0] === 'p' ? rulesFor(w) : [];
      const nothing = w === 'x:local' ? 'Only “is it up?”' : given.length ? 'Through ' + esc(andList([...new Set(given.map((r) => S.fixed[r.from] ? 'a setting on the host' : nameOf(r.from)))])) : 'Sees nothing';
      return '<tr class="pick' + (S.sel === w && (wide.matches || S.open) ? ' sel' : '') + '" data-a="sel" data-v="' + esc(w) + '"><td><button type="button" class="nm" data-a="sel" data-v="' + esc(w) + '">' + esc(nameOf(w)) + '</button><span class="s2">' + esc(subLine(w)) + '</span></td>'
        + '<td class="m-end">' + (lines || '<span class="s2">' + (given.length ? esc(andList([...new Set(given.map((r) => roleOf(r.role).name))])) : 'No role') + '</span>') + '</td><td class="m-sub">' + (where || '<span class="s2">' + nothing + '</span>') + '</td>'
        + '<td class="m-hide num">' + (until ? (ended({until}) ? '<span class="s2">Ended ' + day(until) + '</span>' : day(until)) : '<span class="s2">' + (live.length ? 'Never' : '–') + '</span>') + '</td></tr>';
    };
    const list = everybody();
    return '<div class="card"><table class="tbl whot"><thead><tr><th>Who</th><th>Role</th><th>Where</th><th>Ends</th></tr></thead><tbody>'
      + GROUPS.map(([k, t]) => { const l = list.filter((w) => k.includes(w[0])); return l.length ? '<tr class="grp-h"><td colspan="4">' + t + '</td></tr>' + l.map(rows).join('') : ''; }).join('')
      + '</tbody></table><div class="tfoot"><span>One file on the host, <code>' + esc(S.file) + '</code>. ' + (S.saved ? 'Saved ' + ago(S.saved) + '.' : 'It is gone.') + '</span>' + lnk('file', S.writable ? 'Edit the file' : 'Look at the file') + '</div></div>';
  }
  const locked = () => S.state !== 'ok' || !S.writable;
  const plain = (l) => JSON.stringify(l.map((r) => [r.role, r.agents, r.work, r.until]));
  const cur = () => S.draft || rulesOf(S.sel);
  const dirty = () => !!S.draft && plain(S.draft) !== plain(rulesOf(S.sel));
  function edit(fn){ S.draft = clone(cur()); fn(S.draft); render(); }
  function scope(r, i, area){
    const w = r[area], label = area === 'agents' ? 'Agents' : 'Tickets and runs', key = i + '|' + area;
    const mode = w.mode === 'all' && (w.hide.length || S.pickOpen[S.sel + '|' + key]) ? 'some' : w.mode;
    return '<div class="f"><span class="control-label">' + label + '</span>' + seg('mode', [['all', 'All'], ['some', 'Only some'], ['none', 'None']].map(([v, t]) => [key + '|' + v, t]), key + '|' + mode, label) + (mode === 'some' ? ticks(w, key, area, cur()[i]) : '') + '</div>';
  }
  /* an unticked agent that somebody here still sees another way: rules add up, so say through what */
  function still(r0, a){
    const w = S.sel, sees = (r) => !ended(r) && reaches(r, a) && permsOf(r.role).includes('agents.see'), from = (s) => S.fixed[s] ? 'a setting on the host' : nameOf(s);
    const given = (s) => [...rulesOf(s), ...(S.fixed[s] || [])].some(sees);
    const twin = cur().find((r) => r !== r0 && sees(r)); if(twin) return 'still visible through ' + roleOf(twin.role).name + ' here';
    if(w[0] !== 'g'){ const s = sources(w).slice(1).find(given); return s ? 'still visible through ' + from(s) : ''; }
    const one = info(w).people.map((p) => [p, sources('p:' + p).find((x) => x !== w && given(x))]).filter((x) => x[1]);
    return one.length ? some8(one.map((x) => x[0])) + ' still ' + (one.length > 1 ? 'see' : 'sees') + ' it through ' + andList([...new Set(one.map((x) => x[1][0] === 'p' && !S.fixed[x[1]] ? 'a rule of their own' : from(x[1])))]) : '';
  }
  /* the one place where somebody gets or loses an agent: ticked is visible, unticked is hidden */
  const onBox = (x) => S.agents.filter((a) => a.boxes.includes(x));
  function ticks(w, key, area, r0){
    const off = locked(), row = (v, on, name, sub, cls = '') => '<label class="ckl ' + cls + '">' + check('tick', key + '|' + v, on, name, off) + '<span>' + esc(name) + (sub ? ' <span class="sub">' + esc(sub) + '</span>' : '') + '</span></label>';
    if(area === 'work'){
      const set = (head, k, l) => !l.length ? '' : '<div class="tkh">' + head + '</div><div class="tkg">' + l.map((x) => row(k + ':' + x, w.mode === 'all' ? !w.hide.includes(k + ':' + x) : w.pick.includes(k + ':' + x), x)).join('') + '</div>';
      return '<div class="ticks">' + set('Work in a repo', 'repo', S.repos) + set('Work without a repo', 'kind', S.kinds) + row('new', w.mode === 'all', 'New ones too', 'repos and kinds you add later', 'tkb last') + '</div>';
    }
    const on = (a) => reaches({agents: w}, a), list = (l) => '<div class="tkg in">' + l.map((a) => row(a.name, on(a), a.name, on(a) ? '' : still(r0, a) || (a.unknown ? 'nobody by that name now' : ''))).join('') + '</div>', homeless = S.agents.filter((a) => !a.boxes.length);
    return '<div class="ticks">' + S.boxes.map((x) => { const l = onBox(x);
      return row('box:' + x, w.mode === 'all' ? (l.length ? l.every(on) : !w.hide.includes('box:' + x)) : w.pick.includes('box:' + x), x, w.mode === 'all' ? 'the whole box' : 'the whole box, new agents too', 'tkb') + list(l.filter((a) => a.boxes[0] === x)); }).join('')
      + (homeless.length ? '<div class="tkh">On no known box</div>' + list(homeless) : '') + row('new', w.mode === 'all', 'New agents too', 'on any box', 'tkb last') + '</div>';
  }
  function panel(){
    const w = S.sel, list = cur(), i = info(w), off = locked();
    const via = w[0] === 'p' ? sources(w).slice(1).filter((s) => rulesOf(s).some((r) => !ended(r))) : [], fixed = sources(w).filter((s) => S.fixed[s]);
    const members = w[0] === 'g' ? (i.people.length ? 'Seen signing in: ' + some8(i.people) : 'Nobody from this group came by yet.') : w[0] === 'p' ? 'Last here: ' + ago(i.at) : w === 'x:local' ? 'A caller without a name can never do more than read.' : w === 'x:anyone' ? 'Counts for everybody who can sign in, on top of their own rules.' : 'A script that shows this token. It can never do more than read.';
    const rules = {...S.rules, [w]: list};
    return '<div class="side ac"><span class="ref">' + kindOf(w) + '</span><h3>' + esc(nameOf(w)) + '</h3><p class="sub">' + esc(members) + '</p>'
      + (via.length || fixed.length ? '<div class="via">' + fixed.map(() => '<div><span class="sub">From BROKER_ACCESS_ADMIN</span><span>Admin</span><span></span></div>').join('') + via.map((s) => '<div><span class="sub">From ' + esc(nameOf(s)) + '</span><span>' + esc(rulesOf(s).filter((r) => !ended(r)).map((r) => roleOf(r.role).name).join(', ')) + '</span>' + lnk('sel', 'Open', s) + '</div>').join('') + '</div>' : '')
      + list.map((r, n) => '<fieldset class="rule"' + (off ? ' disabled' : '') + '><legend class="vh">Role ' + (n + 1) + '</legend><div class="two"><div class="f"><span class="control-label">Role</span>' + drop('role', roleOf(r.role).name, n, 'Role') + '</div><div class="f"><span class="control-label">Ends</span>'
        + drop('until', r.until ? (ended(r) ? 'Ended ' : '') + day(r.until) : 'Never', n, 'Ends', ended(r) ? 'late' : '') + '</div></div>'
        + (r.role === 'admin' ? '<p class="sub">Admin always covers everything.</p>' : scope(r, n, 'agents') + scope(r, n, 'work'))
        + '<div class="rm">' + lnk('drop', 'Take this role away', n, 'bad') + '</div></fieldset>').join('')
      + (off ? '' : '<div class="addr">' + lnk('addrole', list.length ? 'Add another role' : 'Give a role', '', '', 'aria-haspopup="listbox"') + '</div>')
      + '<h4>What ' + (w === 'x:anyone' ? 'they' : w[0] === 'g' || w[0] === 'p' ? esc(nameOf(w)) : 'this script') + ' can do' + (via.length || fixed.length ? ' in all' : '') + '</h4>' + (rulesFor(w, rules).length ? wordList(w, rules) : '<ul class="words"><li>' + st('off') + '<span>' + (w === 'x:local' ? 'Gets “up” or “down” from /health and nothing else' : 'Sees nothing, not even that there is something') + '</span></li></ul>')
      + '<div class="acts">' + btn('save', 'Save', 'pri', '', dirty() && !off && !S.busy ? '' : 'disabled') + (dirty() ? btn('revert', 'Undo changes') : '') + '</div></div>';
  }

  /* ---- Agents */
  const cellRole = (w, a) => rulesOf(w).filter((r) => !ended(r) && reaches(r, a) && permsOf(r.role).includes('agents.see')).sort((x, y) => permsOf(y.role).length - permsOf(x.role).length)[0];
  const cols = () => Object.keys(S.rules).filter((w) => w[0] === 'g' && !S.rules[w].some((r) => r.role === 'admin' && !ended(r)));
  function cell(w, a){
    const r = cellRole(w, a);
    return '<button type="button" class="cell' + (r ? '' : ' hid') + '" aria-label="' + esc(a.name + ' for ' + nameOf(w) + ': ' + (r ? roleOf(r.role).name : 'Hidden') + '. Open ' + nameOf(w)) + '" data-a="goto" data-v="' + esc(w) + '">' + st(r ? 'ok' : 'off') + '<span>' + (r ? esc(roleOf(r.role).name) : 'Hidden') + '</span></button>';
  }
  function agentsTab(){
    const extra = (a) => Object.keys(S.rules).filter((w) => 'ptx'.includes(w[0]) && cellRole(w, a)).map(nameOf), list = S.agents.filter((a) => !a.unknown).concat(LATER);
    const lead = '<p class="sub lead">Who sees which agent. Click a cell to change it: that opens the group under Who. Admins always see everything.</p>';
    if(phone.matches) return lead + list.map((a) => '<div class="card am"><div class="amh"><b>' + esc(a.name) + '</b><span class="sub">' + esc(a.boxes.join(', ') || a.role) + '</span>' + (a.new ? '<span class="tag">New</span>' : '') + '</div>'
      + cols().map((w) => '<div class="amr"><span>' + esc(nameOf(w)) + '</span>' + cell(w, a) + '</div>').join('') + (extra(a).length ? '<div class="amr"><span class="sub">Also ' + esc(some8(extra(a))) + '</span></div>' : '') + '</div>').join('');
    return lead + '<div class="card scx" data-keep="agents"><table class="tbl grid"><thead><tr><th>Agent</th>' + cols().map((w) => '<th>' + lnk('goto', esc(nameOf(w)), w) + '</th>').join('') + '<th>Others who see it</th></tr></thead><tbody>'
      + list.map((a) => '<tr><td><b>' + esc(a.name) + '</b>' + (a.new ? ' <span class="tag">New</span>' : '') + '<span class="s2">' + esc([a.role, a.boxes.join(', ')].filter(Boolean).join(' · ')) + '</span></td>' + cols().map((w) => '<td>' + cell(w, a) + '</td>').join('')
        + '<td><span class="s2">' + (esc(some8(extra(a))) || 'Nobody') + '</span></td></tr>').join('') + '</tbody></table></div>';
  }

  /* ---- Roles */
  const uses = (id) => Object.values(S.rules).flat().filter((r) => r.role === id).length;
  function rolesTab(){
    const lead = '<div class="lead"><p class="sub">The three built-in roles stay as they are. Copy one to change it.</p></div>';
    const perm = (p) => '<span class="pn">' + esc(p[1]) + (p[3] ? ' <button type="button" class="care" data-tip="' + esc(p[3]) + '" aria-label="Careful: ' + esc(p[3]) + '">' + st('block') + '</button>' : '') + '</span>' + (p[2] ? '<span class="s2">' + esc(p[2]) + '</span>' : '');
    const tick = (r, p) => r.built ? (r.perms.includes(p[0]) ? '<span class="yes" role="img" aria-label="Yes">✓</span>' : '<span class="no" role="img" aria-label="No">–</span>') : check('perm', p[0] + '|' + r.id, r.perms.includes(p[0]), r.name + ': ' + p[1], locked());
    const more = (r) => r.built || locked() ? '' : phone.matches ? btn('rolemenu', '⋯', 'sq', r.id, 'aria-label="More for ' + esc(r.name) + '" aria-haspopup="listbox"') : '<button type="button" class="dots" aria-haspopup="listbox" aria-label="More for ' + esc(r.name) + '" data-a="rolemenu" data-v="' + esc(r.id) + '">⋯</button>';
    if(phone.matches){
      const r = roleOf(S.roleSel);
      return lead + '<div class="card rcard"><div class="rhead">' + drop('roleSel', r.name, '', 'Role') + more(r) + '<p class="sub">' + esc(r.about) + (r.about ? '. ' : '') + (r.built ? 'Built in. ' : '') + 'Used ' + plural(uses(r.id), 'time') + '.</p></div>'
        + PERMS.map((g) => '<h4>' + g[0] + '</h4>' + g[2].map((p) => '<div class="rline"><div>' + perm(p) + '</div>' + tick(r, p) + '</div>').join('')).join('') + '</div>';
    }
    return lead + '<div class="card scx" data-keep="roles"><table class="tbl roles"><thead><tr><th>May</th>' + S.roles.map((r) => '<th><span class="rh"><b>' + esc(r.name) + '</b>' + more(r) + '</span><span class="s2">' + (r.built ? 'Built in' : 'Yours') + ' · used ' + uses(r.id) + '×</span></th>').join('') + '</tr></thead><tbody>'
      + PERMS.map((g) => '<tr class="grp-h"><td colspan="' + (S.roles.length + 1) + '">' + g[0] + '</td></tr>' + g[2].map((p) => '<tr><td>' + perm(p) + '</td>' + S.roles.map((r) => '<td>' + tick(r, p) + '</td>').join('') + '</tr>').join('')).join('') + '</tbody></table></div>';
  }

  /* ---- Log */
  const DID = {cancel: 'cancelled', rerun: 'reran', message: 'messaged', drain: 'paused or resumed new work', 'move-to-front': 'moved to the front:', reconcile: 'settled', settings: 'changed the worker settings:', module_reload: 'reloaded the module', module_post: 'used the module'};
  const DONE = {ok: '', saved: ''};
  const target = (t) => { const m = /^vikunja:task:(\d+)$/.exec(t); return m ? 'ticket ' + m[1] : t === '-' ? '' : t; };
  function entry(l){
    const by = l.who === 'file' ? 'rules file' : String(l.who).replace(/^\w+:/, '') || 'nobody', said = (what, was = '', is = '') => ({kind: 'access', by, what, was, is});
    if(l.what === 'action') return {kind: 'action', by, what: (DID[l.verb] || 'did ' + l.verb + ':') + ' ' + target(String(l.target)), was: '', is: DONE[l.result] ?? 'Result: ' + l.result};
    if(l.what === 'refused') return {kind: 'refused', by: by === 'nobody' ? 'somebody without a name' : by, what: 'was refused “' + labelOf(l.permission) + '”' + (l.on ? ' on ' + target(String(l.on)) : ''), was: '', is: l.route};
    if(l.what === 'rule ended'){ const one = l.before ? fromDoc({rules: [l.before]}).rules : {}, w = Object.keys(one)[0]; return {...said('ended a rule' + (w ? ' for ' + nameOf(w) : ''), w ? ruleWords(one[w]) : '', 'The end date had passed'), by: 'broker'}; }
    if(l.what === 'rules broken') return said('has a mistake, so the last good rules stay', '', l.problem);
    if(l.what === 'view as') return said('looked at the site as ' + String(l.target).replace(':', ' '));
    if(l.what === 'rules changed'){
      const a = fromDoc(l.before || EMPTY), b = fromDoc(l.after || EMPTY), who = [...new Set([...Object.keys(a.rules), ...Object.keys(b.rules)])], own = (x) => x.roles.filter((r) => !r.built);
      const roles = [...new Set([...own(a), ...own(b)].map((r) => r.name))], things = [...who.map(nameOf), ...roles.map((r) => 'the role ' + r)], text = (x) => { const l = [...who.map((w) => (who.length > 1 ? nameOf(w) + ': ' : '') + ruleWords(x.rules[w] || [])), ...own(x).map((r) => r.name + ': ' + plural(r.perms.length, 'permission'))]; return l.slice(0, l.length > 4 ? 3 : 4).join('; ') + (l.length > 4 ? '; and ' + (l.length - 3) + ' more' : ''); };
      const what = l.how === 'first rules' ? 'made the first rules' : l.how ? 'went ' + l.how : l.who === 'file' ? (Object.keys(a.rules).length || own(a).length || !who.length ? 'was edited by hand on the host' : 'got its rules by hand on the host') : who.length ? 'changed the access of ' + some8(things) : 'changed ' + (some8(roles.map((r) => 'the role ' + r)) || 'the layout');
      return said(what, l.how === 'first rules' || !things.length || !Object.keys(a.rules).length && !own(a).length ? '' : text(a), text(b));
    }
    return said(l.what + (l.changes ? ': ' + some8(Object.keys(l.changes)) : ''));
  }
  function logTab(){
    const icon = {access: ['ok', 'Access changed'], action: ['run', 'Somebody used their access'], refused: ['fail', 'Refused']};
    if(!S.log) return '<div class="card"><p class="empty">Loading…</p></div>';
    if(S.log.error) return '<div class="card"><p class="empty">' + esc(S.log.error) + '</p></div>';
    return '<div class="card rows logs">' + (S.log.rows.length ? '' : '<p class="empty">Nothing here yet.</p>')
      + S.log.rows.map((x) => { const l = entry(x); return '<div><span class="ticon" data-tip="' + icon[l.kind][1] + '">' + st(icon[l.kind][0]) + '<span class="vh">' + icon[l.kind][1] + ': </span></span><div class="h"><b>' + esc(l.by) + '</b> ' + esc(l.what) + '<div class="s">' + (l.was ? '<s>' + esc(l.was) + '</s> ' : '') + esc(l.is) + '</div></div><span class="when lw" title="' + esc(clock(x.ts)) + '">' + esc(ago(x.ts)) + '</span></div>'; }).join('')
      + (S.log.more ? '<div class="qmore">' + lnk('older', 'Show older ones') + '</div>' : '') + '</div>';
  }
  async function loadLog(before){
    const show = S.logf, r = await ask('/access/log?show=' + show + (before ? '&before=' + before : ''));
    if(show !== S.logf) return;
    S.log = r.code !== 200 ? {error: r.data.error} : {rows: (before && S.log ? S.log.rows : []).concat(r.data.rows), more: r.data.more};
    if(S.tab === 'log') render();
  }

  /* ---- the whole tab */
  function view(){
    if(S.state === 'loading') return '<p class="sub">Loading…</p>';
    if(S.state === 'error') return '<div class="card"><p class="empty">' + esc(S.error) + '</p></div>';
    if(S.state === 'none') return first();
    if(S.state === 'log') return '<div class="bar at"><div class="atr">' + drop('logf', LOGF.find((x) => x[0] === S.logf)[1], '', 'Show') + '</div></div>' + logTab();
    const n = {who: Object.values(S.rules).filter((l) => l.length).length, agents: S.agents.filter((a) => !a.unknown).length, roles: S.roles.length}, may = (p) => rights().includes(p);
    const pops = 'aria-haspopup="listbox"' + (locked() ? ' disabled' : ''), tabs = [['who', 'Who <b>' + n.who + '</b>'], ['agents', 'Agents <b>' + n.agents + '</b>'], ['roles', 'Roles <b>' + n.roles + '</b>'], ...(may('broker.log') ? [['log', 'Log']] : [])];
    const bar = '<div class="bar at">' + seg('tab', tabs, S.tab, 'Access sections') + '<div class="atr">' + btn('asmenu', 'View as…', '', '', 'aria-haspopup="listbox"') + (S.tab === 'log' ? drop('logf', LOGF.find((x) => x[0] === S.logf)[1], '', 'Show') : S.tab === 'roles' ? btn('newrole', 'New role', 'pri', '', pops) : btn('give', 'Give access', 'pri', '', pops)) + '</div></div>';
    const why = String(S.problem || '').replace(/^line \d+: /, '');
    const bad = S.state !== 'broken' ? (S.writable ? '' : '<div class="note bad" role="alert">' + st('block') + '<div><b>The broker can’t write ' + esc(S.file) + '.</b><span>You can look at everything here. Change the file on the host.</span></div></div>')
      : '<div class="note bad" role="alert">' + st('block') + '<div><b>' + esc(S.file + (S.line ? ' has a mistake on line ' + S.line + ': ' : ' can’t be used: ') + why) + (/[.!?]$/.test(why) ? '' : '.') + '</b><span>'
        + (S.goodAt ? 'The rules from ' + clock(S.goodAt) + ' stay in force until the file is right again.' : 'There are no good rules from before, so only BROKER_ACCESS_ADMIN gets in.') + ' Changes here wait until then.</span></div><div class="na">' + (S.saved ? btn('file', 'Fix the file') : '') + (S.goodAt ? btn('lastgood', 'Go back to ' + clock(S.goodAt), 'pri', '', S.busy ? 'disabled' : '') : '') + '</div></div>';
    return bad + bar + (S.tab === 'who' ? '<div class="cols">' + whoTable() + (wide.matches ? '<div class="card" id="acc-side" data-keep="side">' + panel() + '</div>' : '') + '</div>' : S.tab === 'agents' ? agentsTab() : S.tab === 'roles' ? rolesTab() : logTab());
  }
  const WAS = {all: 'Whoever gets past the login sees every agent, ticket and run', agents: 'Opens the Agents tab, every agent in it', stream: 'Reads the transcripts of runs', actions: 'Every action', answer: 'Answers the agents’ questions'};
  function first(){
    const row = (a, b, c) => '<tr><td>' + a + '</td><td class="m-sub">' + b + '</td><td class="m-sub"><b>' + c + '</b></td></tr>', s = S.start, li = (k, t) => '<li>' + st(k) + '<span>' + t + '</span></li>';
    const given = (r) => r.becomes.map(([k, n, role]) => esc((k === 'anyone' ? 'Anyone signed in' : n) + ': ' + role) + (role === 'Operator plus' ? ', that is Operator who may also pause and change worker settings' : '')).join('<br>');
    return '<div class="card fst"><div class="side"><h3>A few group settings decide today</h3><p class="sub">Nothing changes until you press Start. These become your first rules, so everybody keeps what they have.</p></div>'
      + '<table class="tbl"><thead><tr><th>Setting</th><th>What it does now</th><th>Becomes</th></tr></thead><tbody>' + s.rows.map((r) => row('<code>' + esc(r.setting || 'No setting') + '</code>', WAS[r.was], given(r))).join('')
      + row('<label for="acc-term">Group of the pane server</label>', 'Opens the live terminal of agents. The broker doesn’t know this group, so type it here if you have one', '<input class="search" id="acc-term" autocomplete="off" spellcheck="false" placeholder="No group" value="' + esc(S.terminal) + '">') + '</tbody></table>'
      + '<div class="side"><ul class="words">' + (s.why ? li('block', esc(s.why[0].toUpperCase() + s.why.slice(1)) + '.') : li('ok', 'The broker knows who you are: ' + esc(S.me.name)) + li('ok', 'It can tell people apart from scripts on this machine') + li('ok', 'You become the first admin'))
      + s.nameless.map((x) => li('ask', 'A script reads ' + esc(x.path) + ' without a name and would stop working: ' + esc(x.agent) + '. Give it a token first')).join('')
      + (S.writable ? '' : li('block', 'The broker can’t write in the folder of ' + esc(S.file))) + '</ul><div class="acts">' + btn('start', 'Start with these rules', 'pri', '', s.why || S.busy || !S.writable ? 'disabled' : '') + '</div></div></div>';
  }
  function drawn(){
    if(S.open === 'who' && !wide.matches && S.tab === 'who' && S.sel) f.sheet(f.head(nameOf(S.sel)) + panel(), {closed: () => { if(S.open === 'who'){ S.open = null; S.draft = null; render(); } }});
    else if(S.open === 'who'){ S.open = null; f.close(); }
    const t = document.getElementById('acc-term'); if(t) t.oninput = () => { S.terminal = t.value; };
  }

  /* ---- loading and saving */
  const uniq = (l) => [...new Set(l)].sort((a, b) => a.localeCompare(b));
  function take(d){
    Object.assign(S, {state: d.state, file: d.file, writable: d.writable, me: d.me, start: d.start});
    if(d.state === 'none') return;
    Object.assign(S, {revision: d.revision, text: d.text, saved: d.saved, problem: d.problem, line: d.line, goodAt: d.good_at, people: d.people, tokens: d.tokens});
    S.doc = d.state === 'ok' ? JSON.parse(d.text) : d.good || {version: 1, rules: []};
    Object.assign(S, fromDoc(S.doc));
    S.fixed = {}; for(const e of d.emergency) S.fixed[(e.startsWith('group:') ? 'g:' : 'p:') + e.slice(e.indexOf(':') + 1)] = [rule('admin')];
    // Names that only a rule has stay in the lists, so that they can be unticked.
    const named = Object.values(S.rules).flat(), of = (area) => named.flatMap((r) => [...r[area].hide, ...r[area].pick]), rest = (area, p) => of(area).filter((n) => n.startsWith(p)).map((n) => n.slice(p.length));
    S.agents = d.agents.concat(uniq(of('agents').filter((n) => !n.startsWith('box:') && !d.agents.some((a) => a.name === n))).map((name) => ({name, boxes: [], role: '', unknown: 1})));
    S.boxes = uniq([...d.boxes, ...d.agents.flatMap((a) => a.boxes), ...rest('agents', 'box:')]); S.repos = uniq([...d.repos, ...rest('work', 'repo:')]); S.kinds = uniq([...d.kinds, ...rest('work', 'kind:')]);
    if(!everybody().includes(S.sel)) S.sel = cols()[0] || everybody()[0];
    if(!S.roles.some((r) => r.id === S.roleSel)) S.roleSel = (S.roles.find((r) => !r.built) || S.roles[0]).id;
  }
  async function load(){
    const r = await ask('/access');
    if(r.code === 200) take(r.data);
    else if(r.code === 403 && rights().includes('broker.log')){ S.state = 'log'; S.tab = 'log'; }
    else Object.assign(S, {state: 'error', error: r.code === 404 ? 'Access rules are turned off on the host (BROKER_ACCESS_FILE or BROKER_ACTIONS_ENABLED).' : r.data.error});
    if(S.tab === 'log') loadLog();
    render(); return r.code === 200;
  }
  // Send a new file and take over what the broker has then. Undo is the text from before, for the version from after.
  async function put(body, said, refused){
    if(S.busy) return false;
    S.busy = true; render();
    const before = S.state === 'ok' ? S.text : null, r = await ask('/access/save', {revision: S.revision, ...body});
    S.busy = false;
    if(r.code === 200){ S.undo = before; S.draft = null; await load(); f.toast(said, before !== null); return true; }
    if(r.code === 409 && /in the meantime/.test(r.data.error)){ await load(); f.toast('Not saved: the file was changed in the meantime. This is how it is now' + (S.draft ? ', with your changes still open. Look at them, then save again.' : '. Please try again.')); }
    else { render(); if(refused) refused(r); f.toast('Not saved: ' + String(r.data.error).replace(/^nothing was saved: /, '').replace(body.text && !refused ? /^line \d+: / : '', '')); }
    return false;
  }
  function commit(what, change){
    const next = {rules: clone(S.rules), roles: clone(S.roles)}; change(next);
    return put({text: fmt(toDoc(next, S.doc)) + '\n'}, 'Saved: ' + what);
  }

  /* ---- what the buttons do */
  const fits = (w) => (r) => w === 'x:local' || w[0] === 't' ? r.perms.every((p) => READING.includes(p)) : w !== 'x:anyone' || !r.perms.includes('broker.roles');
  const roleMenu = (button, curId, done, list = S.roles) => f.menu(button, list.map((r) => ({v: r.id, t: r.name, s: r.about})), curId, done);
  const leave = (then) => { if(file && file.dirty() && !confirm('Close the file without saving your changes?')) return; if(dirty() && !confirm('Drop the unsaved changes for ' + nameOf(S.sel) + '?')) return; S.draft = null; then(); };
  const flip = (l, y, on) => { const n = l.filter((z) => z !== y); if(on) n.push(y); return n; };
  const tab = (v) => { S.tab = v; if(v === 'log'){ S.log = null; loadLog(); } render(); };
  const ACT = {
    tab: (v) => leave(() => tab(v)), older: () => loadLog(S.log.rows.at(-1).ts),
    logf: (v, b) => f.menu(b, LOGF.map(([k, t]) => ({v: k, t})), S.logf, (k) => { S.logf = k; S.log = null; loadLog(); render(); }),
    sel(v){ if(v === S.sel && (S.open || wide.matches)) return; leave(() => { S.sel = v; S.open = 'who'; render(); if(!wide.matches) f.dialog.scrollTop = 0; }); },
    goto(v){ S.tab = 'who'; S.sel = v; S.open = 'who'; render(); },
    close(){ leave(() => { if(!file || !file.close()){ S.open = null; f.close(); } render(); }); },
    role(v, b){ roleMenu(b, cur()[v].role, (r) => edit((d) => { d[v].role = r; }), S.roles.filter(fits(S.sel))); },
    until(v, b){ f.menu(b, [['', 'Never'], ['1', 'Tomorrow'], ['7', 'In a week'], ['30', 'In a month'], ['90', 'In three months']].map(([n, t]) => ({v: n, t, s: n ? 'At the end of ' + day(dayEnd(+n)) : ''})), null, (n) => edit((d) => { d[v].until = n ? dayEnd(+n) : null; })); },
    mode(v){ const [i, area, m] = v.split('|'), k = S.sel + '|' + i + '|' + area; S.pickOpen[k] = m === 'some'; edit((d) => { const w = d[i][area]; if(m === 'some' && w.mode === 'all') return; if(m !== 'some'){ w.hide = []; w.pick = []; } w.mode = m; }); },
    tick(v){ const [i, area] = v.split('|'), x = v.slice(i.length + area.length + 2);
      S.pickOpen[S.sel + '|' + i + '|' + area] = true;
      edit((d) => { const w = d[i][area], on = (a) => reaches({agents: w}, a), names = (l) => l.map((a) => a.name);
        if(area === 'work'){ const every = S.repos.map((r) => 'repo:' + r).concat(S.kinds.map((k) => 'kind:' + k));
          if(x === 'new'){ if(w.mode === 'all') Object.assign(w, {mode: 'some', pick: every.filter((y) => !w.hide.includes(y)), hide: []}); else Object.assign(w, {mode: 'all', hide: every.filter((y) => !w.pick.includes(y)), pick: []}); return; }
          if(w.mode === 'all') w.hide = flip(w.hide, x, !w.hide.includes(x)); else w.pick = flip(w.pick, x, !w.pick.includes(x)); return; }
        if(x === 'new'){ const seen = names(S.agents.filter(on)); if(w.mode === 'all') Object.assign(w, {mode: 'some', pick: seen, hide: []}); else Object.assign(w, {mode: 'all', hide: names(S.agents).filter((n) => !seen.includes(n)), pick: []}); return; }
        const key = w.mode === 'all' ? 'hide' : 'pick';
        if(x.startsWith('box:')){ const box = names(onBox(x.slice(4))), had = w.mode === 'some' ? w.pick.includes(x) : box.length ? !onBox(x.slice(4)).every(on) : w.hide.includes(x);
          w[key] = w[key].filter((n) => n !== x && !box.includes(n)); if(!had) w[key].push(...(w.mode === 'all' && box.length ? box : [x])); return; }
        const a = S.agents.find((y) => y.name === x), want = !on(a), listed = w.mode === 'all' ? !want : want;
        // One agent out of a whole box: the others on it stay as they are, by name.
        if(!listed) for(const b of a.boxes) if(w[key].includes('box:' + b)) w[key] = [...new Set(w[key].filter((n) => n !== 'box:' + b).concat(names(onBox(b)).filter((n) => n !== x)))];
        w[key] = flip(w[key], x, listed); }); },
    drop(v){ edit((d) => { d.splice(v, 1); }); },
    addrole(v, b){ roleMenu(b, null, (r) => edit((d) => { d.push(rule(r, d.length ? some() : all(), d.length ? none() : all())); }), S.roles.filter(fits(S.sel))); },
    revert(){ S.draft = null; render(); },
    save(){ const w = S.sel, d = S.draft; commit('changed the access of ' + nameOf(w), (n) => { n.rules[w] = d; }); },
    async undo(){ const text = S.undo; if(text === null) return; f.hush(); if(await put({text}, 'Undone.')){ S.undo = null; f.toast('Undone.'); if(file) file.again(); } },
    perm(v){ const cut = v.indexOf('|'), p = v.slice(0, cut), id = v.slice(cut + 1), r = roleOf(id), on = r.perms.includes(p);
      commit((on ? 'took “' : 'added “') + labelOf(p) + (on ? '” from ' : '” to ') + r.name, (n) => { const x = n.roles.find((y) => y.id === id); x.perms = on ? withoutPerm(x.perms, p) : withNeeds([...x.perms, p]); }); },
    roleSel(v, b){ roleMenu(b, S.roleSel, (r) => { S.roleSel = r; render(); }); },
    newrole(v, b){ f.menu(b, [{head: 'Start from'}, ...S.roles.map((r) => ({v: r.id, t: 'A copy of ' + r.name, s: r.about}))], null, async (from) => { const name = (prompt('Name of the new role', roleOf(from).name + ' 2') || '').trim(); if(!name) return;
      let id = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'role-' + (S.roles.length + 1); if(S.roles.some((r) => r.id === id || r.name === name)) return f.toast('There is already a role with that name.');
      if(await commit('made the role ' + name, (n) => { n.roles.push({id, name, about: 'A copy of ' + roleOf(from).name, perms: roleOf(from).perms.slice()}); })){ S.roleSel = id; render(); } }); },
    rolemenu(v, b){ const r = roleOf(v); f.menu(b, [{v: 'name', t: 'Rename'}, {v: 'del', t: 'Delete', s: uses(v) ? 'Used ' + uses(v) + '×: take it away there first' : '', off: uses(v) > 0}], null, (x) => { if(x === 'del') return commit('deleted the role ' + r.name, (n) => { n.roles = n.roles.filter((y) => y.id !== v); });
      const name = (prompt('New name', r.name) || '').trim(); if(name) commit('renamed ' + r.name + ' to ' + name, (n) => { n.roles.find((y) => y.id === v).name = name; }); }); },
    give(v, b){ f.menu(b, [{v: 'g', t: 'A group', s: 'Exactly as your login names it'}, {v: 'p', t: 'A person', s: 'Also before they first sign in'}, {v: 't', t: 'A script', s: 'With a read token'}], null, (k) => { const name = (prompt({g: 'Name of the group', p: 'User name', t: 'Name of the token'}[k]) || '').trim(); if(!name) return;
      leave(() => { const w = k + ':' + name; S.tab = 'who'; S.sel = w; S.open = 'who'; S.draft = rulesOf(w).length ? null : [rule(k === 't' && S.roles.some((r) => r.id === 'status-only') ? 'status-only' : 'read-only')]; render(); }); }); },
    asmenu(v, b){ f.menu(b, asList({groups: Object.keys(S.rules).filter((w) => w[0] === 'g').map((w) => [w.slice(2), subLine(w)]), people: S.people.filter((p) => p.name !== S.me.name).map((p) => [p.name, subLine('p:' + p.name)]), tokens: S.tokens.map((t) => [t.name, subLine('t:' + t.name)])}), null, (as) => leave(() => lookAs(as))); },
    async file(v, b){ b.disabled = true;
      try { file = file || (await import('./access-file.js')).editor({S, f, put, load, nameOf, ruleWords, wordList, ago, dayEnd, everybody, render, inState}); await file.open(); }
      catch(e){ file = null; f.toast('The editor did not load: ' + e.message); }
      b.disabled = false; },
    async start(){ if(S.busy) return; S.busy = true; render(); const r = await ask('/access/start', {terminal: S.terminal.trim()}); S.busy = false;
      if(r.code === 200){ await rights(true); await load(); f.toast('Rules are on. You are the first admin.'); } else { render(); f.toast(r.data.error); } },
    async lastgood(){ if(await put({restore: true}, 'Back to the rules from ' + clock(S.goodAt) + (S.saved ? '. The broken file is kept as ' + S.file + '.broken.' : '.'))) S.undo = null; },
  };
  for(const a of ['edundo', 'edredo', 'edfind', 'edsave', 'edfmt', 'edgo', 'edfix', 'edadd']) ACT[a] = (v, b) => file && file.acts[a](v, b);
  const f = frame(host, {draw: view, drawn, acts: ACT}), render = f.render;
  // Work something out for other rules than the ones in force
  function inState(next, fn){ const keep = Object.fromEntries(Object.keys(next).map((k) => [k, S[k]])); Object.assign(S, next); try { return fn(); } finally { Object.assign(S, keep); } }
  addEventListener('beforeunload', (e) => { if(dirty() || (file && file.dirty())) e.preventDefault(); });
  render();
  return {show(){ if(!dirty() && !S.open) load(); }};
}

/* ---- View as: also used by the bar on the page of somebody else (view-as.js) */
export const asList = ({groups, people, tokens}) => {
  const set = (head, kind, l) => l.length ? [{head}, ...l.map(([n, s]) => ({v: kind + ':' + n, t: n, s}))] : [];
  return [...set('Groups', 'group', groups), ...set('People', 'person', people), ...set('Scripts', 'token', tokens), {head: 'Nobody in particular'}, {v: 'anyone', t: 'Anyone signed in', s: 'Somebody without a rule of their own'}];
};
export const lookAs = (as) => location.assign('/dash.html' + (as ? '?as=' + encodeURIComponent(as) + '#now' : '#settings/access'));
