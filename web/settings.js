// settings.js: the Settings page, built from its mockup (docs/screenshots). Repos, the limits under Work,
// Modules, Display and All settings. Kinds and Access are drawn by others, this page has the tabs above them. What a form
// means in settings.json is in settings-data.js, what a setting is about in settings-names.js.
//
// Every form has a draft (S.ds), so nothing is saved before Save, and a reload of the data keeps what is typed. A field
// knows its form and its name (data-fk): the draft, the mistakes and the links from All settings find it by that.
import {esc, clone, andList, plural, wide, st, btn, lnk, seg, drop, check, ask as post, frame} from './frame.js';
import {GROUPS, about} from './settings-names.js';
import {FIELDS, KIND, envOf, settingsOf, placeOf, read, write, drop as without, globs, show, same, base, words, number, windowOf} from './settings-data.js';

const TABS = [['repos', 'Repos'], ['work', 'Work'], ['modules', 'Modules'], ['display', 'Display'], ['access', 'Access'], ['all', 'All settings']];
const MERGE = [['person', 'A person merges', 'The worker opens the merge request and stops there.'], ['review', 'After a passed review', 'Merges by itself when the review and the GitLab pipeline pass. Big changes and sensitive files still wait for a person.'],
  ['tests', 'When the GitLab pipeline passes', 'Doesn’t wait for the review. Without a pipeline nothing merges.']];
const TESTS = [['pytest', 'pytest', 'Python'], ['venv', 'pytest in .venv', 'Python, with the repo’s own .venv'], ['npm', 'npm test', 'JavaScript'], ['go', 'go test', 'Go'], ['repo-test', './run-tests.sh', 'The repo’s own script'], ['bash-n', 'Shell syntax check', 'bash -n on every script'],
  ['bash-n+unittest', 'Shell check and unittest', 'Scripts, plus Python unittest'], ['ansible-syntax', 'Ansible syntax check', 'Every playbook'], ['none', 'Nothing', 'Workers can’t check their work']];
const ISSUES = [['from_gitlab', 'Issues from these GitLab projects', /^[^\s/]+(\/[^\s/]+)+$/, 'is not a project. It looks like group/name.'], ['from_github', 'Issues from these GitHub repos', /^[^\s/]+\/[^\s/]+$/, 'is not a repo. It looks like owner/name.']];
const RESTART_COMMAND = 'sudo systemctl restart eph-broker';
const WHY = {secret: 'A secret', path: 'A file or folder on the host', run: 'A program the broker starts', net: 'How the broker itself is started', guard: 'Limits what a worker or a caller can do', sign: 'Who may sign in and do what', auto: 'Not a setting of the broker itself'};
const PLACE = {repos: 'Repos', any: 'Repos', limits: 'Work, limits', kinds: 'Work, kinds', modules: 'Modules', display: 'Display'};
const LABEL = {all: 'most runs at the same time', order: 'reviews first', time: 'minutes per run', turns: 'turns per run', ctime: 'minutes per code run', cturns: 'turns per code run', first: 'collecting changes', warm: 'keeping a worker ready', hold: 'labels that hold a ticket', tries: 'failed runs', r1: 'first new try', r2: 'second new try', r3: 'third new try',
  save: 'saving commits', again: 'continuing a run', kinds: 'who may work here', from_gitlab: 'issues from GitLab', from_github: 'issues from GitHub', aka: 'other names', test: 'how work is checked', merge: 'merging', pin: 'model for the work', rpin: 'model for reviews', find: 'finding the repo', home: 'repo for general work', deny: 'never touch',
  named: 'only when named', name: 'name', replies: 'quick replies', think: 'thinking', on: 'on', streams: 'open connections'};
const SLOW = {limits: ['hold'], modules: ['on', 'name', 'streams'], display: ['replies'], any: ['home']};      // counts after a restart
const RANGE = {all: [1, 1000], time: [0.01, 100000], turns: [1, 100000], ctime: [0.01, 100000], cturns: [1, 100000], first: [0, 3600], warm: [0, 3600], tries: [0, 1000], r1: [0, 1440], r2: [0, 1440], r3: [0, 1440], streams: [1, 100000]};
const FILTERS = [['here', 'Change here'], ['changed', 'Not the default'], ['tab', 'On another tab'], ['host', 'Only on the host'], ['all', 'All of them']];
const OFFER = {CD_MR_AUTHOR: ['account'], REPO_CATALOG_NS: ['groups', 1], BROKER_PUSH_HOSTS: ['hosts', 1]};     // what the broker can look up, and whether it is a list
const sub1 = (list, v) => (list.find((x) => x[0] === v) || [])[2] || '', words1 = (list, v) => (list.find((x) => x[0] === v) || [v, v])[1];
const SEEDS = 'CODE_REPO_RUNNER_SEEDS';        // it only counts for the repos that are in it
const parts = (v) => (v || '').split(/,\s*/).filter(Boolean), clock = '<span class="rst" role="img" tabindex="0" data-tip="Counts after a restart" aria-label="Counts after a restart"></span>';
const tag = (t) => '<span class="tg">' + esc(t) + '</span>', dim = (t) => '<span class="s2">' + t + '</span>', okWord = (k, t) => '<span class="stw">' + st(k) + t + '</span>';
const cmd = (t) => '<span class="cmd"><code>' + esc(t) + '</code>' + btn('copy', 'Copy', '', t, 'aria-label="Copy ' + esc(t) + '"') + '</span>';
const loading = '<div class="card"><p class="empty">Loading the settings…</p></div>';

/* hooks: may(permission), access() whether the Access tab is there, modules() [{name, label, child, state}], models(),
   kinds() whether Work > Kinds can be drawn, reload(name) a module, theme(value) and mark(value) read or set */
export function mount(host, hooks){
  const S = {tab: 'repos', part: 'kinds', full: null, fault: '', all: new Map(), file: {}, revision: '', undo: [], lists: {}, noList: {}, pick: {}, ds: {}, bases: {}, errs: [], open: '', add: false, seen: {}, q: '', rq: '', at: 'here', sec: 'Repos', openVar: '', evv: undefined, evErr: '', hit: '', busy: '', old: null, first: false};
  let C = read(S.all, [], []), started = false;
  const $ = (id) => document.getElementById(id), seen = () => !!host.offsetParent;       // nothing is drawn while another view is open

  /* ---- state: what is saved, and one draft per form */
  const listOf = {repos: 'repos', modules: 'modules'}, NEW = {id: '', forge: '', name: '', fact: {}, other: [], aka: '', kinds: ['code'], from_gitlab: '', from_github: '', test: '', merge: 'person', pin: '', rpin: ''};
  const stored = (k) => k === 'add' ? NEW : listOf[k] ? C[k].find((x) => x.id === S.pick[k]) || C[k][0] : C[k], typeOf = (k) => k === 'add' ? 'repos' : k;
  const mine = (k) => !!S.ds[k] && !same(S.ds[k], S.bases[k]), dirty = () => Object.keys(S.ds).filter(mine), val = (k) => S.ds[k] || stored(k);
  const put = (k, fn) => { if(!S.ds[k]){ S.bases[k] = clone(stored(k)); S.ds[k] = clone(stored(k)); } fn(S.ds[k]); };
  const forget = (k) => { delete S.ds[k]; delete S.bases[k]; S.errs = S.errs.filter((e) => e[0] !== k); };
  const formName = (k) => k === 'add' ? 'the new repo' : {limits: 'the limits', any: 'the rules for all repos', display: 'the display'}[k] || stored(k).name;
  const keysOf = (k, f) => settingsOf(typeOf(k), f, val(k)?.id), held = (k, f) => keysOf(k, f).filter((n) => S.all.get(n)?.service && (n !== SEEDS || val(k).seed)), slow = (k, f) => (SLOW[typeOf(k)] || []).includes(f);
  const items = (n) => S.lists[n] || [], usable = () => S.full && S.file.writable && S.file.state !== 'broken';
  // The forms from what is saved now. A draft keeps the fields that were changed in it and takes the others along.
  function take(){
    const was = {}; for(const k of Object.keys(S.ds)) was[k] = S.bases[k];
    C = read(S.all, items('repos'), hooks.modules());
    for(const k of Object.keys(was)){
      const now = k === 'add' ? NEW : listOf[k] ? C[k].find((x) => x.id === was[k].id) : C[k]; if(!now){ forget(k); continue; }
      for(const f of Object.keys(now)) if(same(S.ds[k][f], was[k][f])) S.ds[k][f] = clone(now[f]);
      S.bases[k] = clone(now); if(!mine(k)) forget(k);
    }
    for(const k of Object.keys(listOf)) if(!C[k].some((x) => x.id === S.pick[k])) S.pick[k] = C[k][0]?.id;
  }
  async function load(){
    const {code, data} = await post('/actions/setup');
    if(code === 200){
      Object.assign(S, {full: true, fault: '', file: data.file, revision: data.revision, undo: data.undo, all: new Map(data.settings.map((e) => [e.name, e]))});
      if(data.file.state === 'missing'){ const p = await post('/actions/setup-import'); S.old = p.code === 200 && (p.data.items.length ? p.data : null); if(p.code === 409) S.fault = p.data.error + '.'; } else S.old = null;
      take(); if(!started){ started = true; S.first = !C.repos.length; }
    } else if([401, 403, 404].includes(code)){ S.full = false; take(); } else S.fault = data.error;
    render();
  }
  async function lists(names, more = ''){
    const {code, data} = await post('/actions/setup-lists?lists=' + names + more);
    for(const n of names.split(',')){ const l = code === 200 ? data.lists[n] : {error: data.error}; S.lists[n] = l.items; S.noList[n] = l.error || ''; }
    take(); render();
  }
  async function start(){ await load(); if(S.full) for(const l of ['repos', 'groups,account']) lists(l); }

  /* ---- saving. Checking takes some seconds, so the button says so. */
  async function send(path, body, busy, then){
    if(S.busy) return; S.busy = busy; S.fault = ''; render();
    const {code, data} = await post(path, {revision: S.revision, ...body}); S.busy = '';
    if(code === 200){ await load(); then(data); render(); return; }
    if(code === 400 && data.errors) return refused(data.errors, busy);
    if(code === 409 && 'revision' in data){ await load(); F.toast((data.last ? data.last.who + ' saved' : 'Somebody changed the file') + ' in the meantime. Your changes are still here, look at them and save again.'); return; }
    S.fault = data.error.replace(/^./, (c) => c.toUpperCase()).replace(/\.?$/, '.'); render(); $('set-fault')?.scrollIntoView({block: 'center'});
  }
  const sentence = (why) => (/^(must|has|is|can|needs|decides)/.test(why) ? 'This ' + why : why.replace(/^./, (c) => c.toUpperCase())).replace(/\.?$/, '.');
  // The broker names settings, the page shows the mistake at the field that changes it.
  function refused(errors, k){
    const left = []; for(const [n, why] of Object.entries(errors)){
      const f = FIELDS[typeOf(k)] && Object.keys(FIELDS[typeOf(k)]).find((x) => keysOf(k, x).includes(n));
      if(f && fieldEl(k, f)) S.errs = S.errs.filter((e) => e[0] !== k || e[1] !== f).concat([[k, f, sentence(why)]]); else if(n === S.openVar) S.evErr = sentence(why); else left.push((n === 'settings' ? '' : n + ' ') + why); }
    if(left.length) S.fault = 'Nothing was saved: ' + left.join('; ') + '.';
    render(); if(left.length) $('set-fault')?.scrollIntoView({block: 'center'}); else toErr();
  }
  const waits = (names) => names.length ? '. It counts after a restart.' : '.';
  const saveAll = (l, then) => l.length ? saveForm(l[0], () => saveAll(l.slice(1), then)) : then();
  function saveForm(k, then = () => {}){
    const v = val(k), bad = problems(k, v); S.errs = S.errs.filter((e) => e[0] !== k).concat(bad); if(bad.length){ render(); toErr(); return; }
    const {set, reset} = write(typeOf(k), v, k === 'add' ? null : S.bases[k], S.all), what = formName(k);
    if(!Object.keys(set).length && !reset.length){ forget(k); render(); return then(); }
    send('/actions/setup', {set, reset}, k, (d) => { forget(k); if(k === 'add'){ S.pick.repos = v.id; S.add = false; S.open = ''; F.close(); scrollTo(0, 0); lists('repos'); } F.toast('Saved: ' + (k === 'add' ? 'added the repo ' + v.name : 'changed ' + what) + waits(d.restart || []), true); hooks.saved(); then(); });
  }

  /* ---- the page's own question */
  const dlg = document.createElement('dialog'); dlg.className = 'askd fr'; dlg.setAttribute('aria-labelledby', 'set-ask'); document.body.append(dlg);
  let answers = [];
  function question(title, body, buttons, html){
    answers = buttons.map((b) => b[2]); dlg.classList.toggle('text', !!html);
    dlg.innerHTML = '<h2 id="set-ask" tabindex="-1">' + esc(title) + '</h2>' + (html || '<p>' + esc(body) + '</p>') + '<div class="acts">' + buttons.map(([t, cls], i) => btn('answer', t, cls, i)).join('') + '</div>'; if(!dlg.open) dlg.showModal(); dlg.querySelector('h2').focus();
  }
  dlg.addEventListener('click', (e) => { const b = e.target.closest('[data-a=answer]'); if(e.target === dlg) dlg.close(); if(b){ const fn = answers[b.dataset.v]; dlg.close(); if(fn) fn(); } });
  // Leaving a form with changes asks once.
  function leave(then, keys){
    const l = dirty().filter((k) => !keys || keys.includes(k)), drop1 = () => { for(const k of keys || Object.keys(S.ds)) forget(k); then(); };
    if(!l.length) return drop1();
    if(l[0] === 'add') return question('Drop what you typed?', 'Nothing is saved yet.', [['Drop it', 'bad', drop1], ['Keep typing', 'pri']]);
    question('Save your changes first?', 'You changed ' + andList(l.map(formName)) + '.', [['Drop them', '', drop1], ['Keep editing', ''], ['Save', 'pri', () => saveAll(l, drop1)]]);
  }

  /* ---- parts of a form */
  const fid = (k, f) => 'f-' + k + '-' + f, fk = (k, f) => ' data-fk="' + k + '|' + f + '"', off = (k, f) => usable() && !held(k, f).length ? '' : ' disabled';
  const serviceNote = (k, f) => { const h = held(k, f); if(h.length === 1 && h[0] === SEEDS) return 'The service on the host has an entry for this repo. Take it out of <code>' + SEEDS + '</code> there to change it here.'; return h.length ? 'The service on the host sets this, and it wins. Take ' + andList(h.map((n) => '<code>' + n + '</code>')) + ' out there to change it here.' : ''; };
  const field = (label, inner, o = {}) => { const no = o.fk && serviceNote(...o.fk); return '<div class="f"' + (o.fk ? fk(...o.fk) : '') + '>' + (o.id ? '<label class="control-label" for="' + o.id + '">' : '<span class="control-label">') + label + (o.id ? '</label>' : '</span>') + (o.fk && slow(...o.fk) ? clock : '') + inner + (no || o.hint ? '<p class="sub hint">' + (no || o.hint) + '</p>' : '') + '</div>'; };
  const box = (k, f, o = {}) => '<input class="inp" id="' + fid(k, f) + '" data-k="' + k + '" data-f="' + f + '" value="' + esc(val(k)[f]) + '" placeholder="' + esc(o.ph || '') + '"' + (o.label ? ' aria-label="' + esc(o.label) + '"' : '') + ' autocomplete="off" spellcheck="false"' + (o.num ? ' inputmode="decimal"' : '') + off(k, f) + '>';
  const text = (k, f, label, o = {}) => field(label, '<span class="unit">' + box(k, f, o) + '</span>', {hint: o.hint, id: fid(k, f), fk: [k, f]});
  const lock = (html, k, f) => off(k, f) ? html.replace('<button', '<button disabled') : html;
  const pickOne = (k, f, label, o = {}) => field(label, lock(drop('setpick', words1(optionsOf(k, f), val(k)[f]), k + '|' + f, label), k, f), {hint: o.hint, fk: [k, f]});
  const flip = (k, f, label) => '<label class="ckl"' + fk(k, f) + '>' + check('setflip', k + '|' + f, val(k)[f], label, !!off(k, f)) + '<span>' + label + (slow(k, f) ? clock : '') + (serviceNote(k, f) ? ' <span class="sub">' + serviceNote(k, f) + '</span>' : '') + '</span></label>';
  const line = (label, sub, ctl, key, cls = '') => { sub = key && serviceNote(...key) || sub; return '<div class="ln ' + cls + '"' + (key ? fk(...key) : '') + '><div><b>' + label + (key && slow(...key) ? clock : '') + '</b>' + (sub ? '<span class="sub">' + sub + '</span>' : '') + '</div>' + ctl + '</div>'; };
  const num = (k, f, label, unit, ph = '') => '<span class="unit">' + box(k, f, {label, num: 1, ph}) + '<span>' + unit + '</span></span>';
  const onoff = (k, f, label) => '<button type="button" class="sw go" role="switch" aria-label="' + esc(label) + '" aria-checked="' + !!val(k)[f] + '" data-a="setflip" data-v="' + k + '|' + f + '"' + off(k, f) + '></button>';
  const group = (body) => body ? '<div class="rule">' + body + '</div>' : '';
  const side = (kind, name, sub, body) => '<div class="side ac"><span class="ref">' + kind + '</span><h3>' + esc(name) + '</h3>' + (sub ? '<p class="sub">' + sub + '</p>' : '') + body + '</div>';
  const formCard = (secs, foot) => '<div class="card fc">' + secs.map(([h, about1, ls]) => '<section><div class="sh"><h3>' + h + '</h3>' + (about1 ? '<p class="sub">' + about1 + '</p>' : '') + '</div><div class="sl">' + ls.join('') + '</div></section>').join('') + (foot ? '<div class="side">' + foot + '</div>' : '') + '</div>';
  const actsX = {}, late = (k) => k !== 'add' && mine(k) && (k === 'repos' && !!val(k).seed && !val(k).test || Object.keys(val(k)).some((f) => slow(k, f) && !same(val(k)[f], S.bases[k][f])));
  const acts = (k, x = '') => { actsX[k] = x; return '<div class="acts" data-acts="' + k + '">' + actsIn(k) + '</div>'; };
  const saver = (k, label, on) => btn('setsave', S.busy === k ? '<span class="spin"></span>Checking…' : label, 'pri', k, on && !S.busy && usable() ? '' : 'disabled');
  const actsIn = (k) => (late(k) ? '<p class="sub lt">' + clock + 'This counts after a restart.</p>' : '') + saver(k, 'Save', mine(k)) + actsX[k] + (mine(k) && S.busy !== k ? btn('setback', 'Undo changes', '', k) : '');
  const note = (k, head, body, x = '') => '<div class="note ' + {fail: 'bad', ask: 'wait', wait: 'wait', off: 'calm'}[k] + '">' + (k === 'wait' ? '<span class="rst"></span>' : st(k)) + '<div><b>' + head + '</b><span>' + body + '</span>' + x + '</div></div>';
  const badNote = () => S.fault ? '<div id="set-fault" role="alert">' + note('fail', S.full === null ? 'The settings did not load' : 'That did not work', esc(S.fault), S.full === null ? btn('again', 'Try again') : '') + '</div>' : '';

  /* ---- what the dropdowns offer. A list that isn't there leaves what can be typed. */
  const models = (first) => { const l = hooks.models(), have = [...new Set([...l, ...C.repos.flatMap((r) => [r.pin, r.rpin]).filter(Boolean)])]; return [first, ...have.map((m) => [m, m, l.includes(m) ? '' : 'Not in the list of models'])]; };
  const usual = () => { const d = String(S.all.get('CODE_TEST_RUNNER')?.value || 'pytest'); return ['', 'The usual one', 'npm test with a package.json, else ' + words1(TESTS, d)]; };
  const optionsOf = (k, f) => ({merge: MERGE, test: [usual(), ...TESTS], home: [['', 'No repo', ''], ...C.repos.filter((r) => r.kinds.includes('general') || r.id === val('any').home).map((r) => [r.id, r.name, r.forge]), ...(val('any').home && !C.repos.some((r) => r.id === val('any').home) ? [[val('any').home, base(val('any').home), val('any').home]] : [])],
    pin: models(['', 'Same as the kind of work', '']), rpin: models(['', 'Depends on the change', 'Small, normal and big changes have their own'])}[f]);
  const allRepos = () => items('repos').filter((r) => r.path);
  const LIST = {aka: {none: 'None', add: 'Add a name', src: () => []}, hold: {none: 'None', add: 'Add a label', src: () => []}, deny: {none: 'None', add: 'Add repos', src: () => groupsOf()}, named: {none: 'None', add: 'Add repos', src: () => groupsOf()},
    from_gitlab: {none: 'None', add: 'Add a project', src: () => allRepos().map((r) => [r.path])}, from_github: {none: 'None', add: 'Add a repo', src: () => []}};
  const groupsOf = () => [...[...new Set(allRepos().map((r) => r.path.split('/')[0]))].map((g) => [g + '/*', g + '/*', plural(allRepos().filter((r) => globs(g + '/*', r.path)).length, 'repo')]), ...allRepos().map((r) => [r.path, r.path, r.about || ''])];

  /* ---- one box for a list: every entry a chip */
  const chips = (k, f, label) => { const id = k + '|' + f, c = LIST[f], have = parts(val(k)[f]), no = off(k, f);
    return '<div class="tks" data-tk="' + id + '">' + have.map((x) => '<span class="tk"><span>' + esc(x) + '</span><button type="button" data-a="tkx" data-v="' + esc(id + '|' + x) + '" aria-label="Remove ' + esc(x) + '"' + no + '></button></span>').join('')
      + '<input id="' + fid(k, f) + '" role="combobox" aria-expanded="false" aria-autocomplete="list" aria-controls="sug" aria-label="' + esc(label) + '" placeholder="' + (have.length ? c.add : c.none + '. ' + c.add) + '" autocomplete="off" autocapitalize="off" spellcheck="false"' + no + '></div>'; };
  const tokens = (k, f, label, o = {}) => field(label, chips(k, f, label), {hint: o.hint, id: fid(k, f), fk: [k, f]});
  const sug = document.createElement('div'); sug.id = 'sug'; sug.className = 'pop fr'; sug.hidden = true; sug.setAttribute('role', 'listbox'); sug.setAttribute('aria-label', 'Suggestions'); document.body.append(sug);
  let tkBusy = false; const tkBox = (id) => document.querySelector('[data-tk="' + id + '"]'), tkHave = (id) => { const [k, f] = id.split('|'); return parts(val(k)[f]); };
  function tkSet(id, l){ const [k, f] = id.split('|'); tkBusy = true; const typed = tkBox(id)?.querySelector('input'); if(typed) typed.value = ''; put(k, (d) => { d[f] = l.join(', '); }); recheck(k); render(); tkBusy = false; const i = tkBox(id)?.querySelector('input'); if(i){ i.focus(); tkOpen(i); } }
  const tkAdd = (id, x) => { const have = tkHave(id), v = x.replace(/,/g, ' ').trim(); tkSet(id, v && !have.includes(v) ? [...have, v] : have); };
  function tkOpen(i){
    const b = i.closest('.tks'), id = b.dataset.tk, have = tkHave(id), src = LIST[id.split('|')[1]].src(), q = i.value.trim(), low = q.toLowerCase();
    const all = src.filter((o) => !have.includes(o[0])), hit = all.filter((o) => (o[1] || o[0]).toLowerCase().includes(low)).slice(0, 50), list = [...hit.map((o) => [o[0], esc(o[1] || o[0]), o[2]]), ...(q && !have.includes(q) && !all.some((o) => o[0] === q) ? [[q, 'Add “' + esc(q) + '”']] : [])];
    sug.innerHTML = list.map((o, n) => '<button type="button" tabindex="-1" role="option" id="sug-' + n + '" aria-selected="false" data-add1="' + esc(o[0]) + '"><span><b>' + o[1] + '</b>' + (o[2] ? '<small>' + esc(o[2]) + '</small>' : '') + '</span></button>').join('')
      || (q && have.includes(q) ? '<p>' + esc(q) + ' is in the list already.</p>' : src.length ? '<p>All of them are in the list.</p>' : '<p>Type a name and press Enter.</p>');
    (b.closest('dialog') || document.body).append(sug); sug.hidden = false; i.setAttribute('aria-expanded', 'true');
    const r = b.getBoundingClientRect(); sug.style.minWidth = sug.style.maxWidth = r.width + 'px'; const h = sug.offsetHeight;
    sug.style.left = r.left + 'px'; sug.style.top = (r.bottom + 4 + h > innerHeight - 8 && r.top - h - 4 > 8 ? r.top - h - 4 : r.bottom + 4) + 'px'; if(q && list.length) tkMark(i, 0); else i.removeAttribute('aria-activedescendant');
  }
  function tkMark(i, n){ const o = [...sug.querySelectorAll('[role=option]')]; if(!o.length) return; n = (n + o.length) % o.length; o.forEach((b, x) => { b.classList.toggle('at', x === n); b.setAttribute('aria-selected', x === n); }); i.setAttribute('aria-activedescendant', o[n].id); o[n].scrollIntoView({block: 'nearest'}); }
  const tkShut = () => { sug.hidden = true; document.querySelectorAll('.tks input[aria-expanded=true]').forEach((i) => i.setAttribute('aria-expanded', 'false')); }, isTk = (e) => e.target.matches?.('.tks input');
  document.addEventListener('focusin', (e) => { if(isTk(e)) tkOpen(e.target); else if(!sug.contains(e.target)) tkShut(); });
  document.addEventListener('focusout', (e) => { if(tkBusy || !isTk(e) || !e.target.isConnected) return; tkShut(); const i = e.target, id = i.closest('.tks').dataset.tk, v = i.value.trim(); if(v && !tkHave(id).includes(v)){ const [k, f] = id.split('|'); i.value = ''; put(k, (d) => { d[f] = [...tkHave(id), v].join(', '); }); recheck(k); setTimeout(render, e.relatedTarget ? 250 : 0); } });
  document.addEventListener('click', (e) => { const b = e.target.closest('.tks'); if(b && !e.target.closest('button')){ const i = b.querySelector('input'); if(document.activeElement !== i) i.focus(); else if(sug.hidden) tkOpen(i); } });
  sug.addEventListener('mousedown', (e) => e.preventDefault());
  sug.addEventListener('click', (e) => { const b = e.target.closest('[data-add1]'), i = document.activeElement; if(b && i.matches('.tks input')) tkAdd(i.closest('.tks').dataset.tk, b.dataset.add1); });
  document.addEventListener('keydown', (e) => { if(!isTk(e) || e.isComposing) return; const i = e.target, id = i.closest('.tks').dataset.tk, at1 = sug.hidden ? null : sug.querySelector('.at'), o = [...sug.querySelectorAll('[role=option]')];
    if(e.key === 'ArrowDown' || e.key === 'ArrowUp'){ e.preventDefault(); if(sug.hidden) return tkOpen(i); tkMark(i, at1 ? o.indexOf(at1) + (e.key === 'ArrowDown' ? 1 : -1) : e.key === 'ArrowDown' ? 0 : -1); }
    else if(e.key === 'Enter' || (e.key === ',' && i.value.trim())){ e.preventDefault(); e.stopPropagation(); if(at1) tkAdd(id, at1.dataset.add1); else if(i.value.trim()) tkAdd(id, i.value); }
    else if(e.key === 'Backspace' && !i.value && tkHave(id).length){ e.preventDefault(); tkSet(id, tkHave(id).slice(0, -1)); }
    else if(e.key === 'Escape' && !sug.hidden){ e.preventDefault(); e.stopPropagation(); tkShut(); } }, true);

  /* ---- tables */
  const table = (cls, heads, rows, foot, empty) => '<div class="card"><table class="tbl whot ' + cls + '"><thead><tr>' + heads.map((h) => '<th>' + h + '</th>').join('') + '</tr></thead><tbody>' + rows.join('') + '</tbody></table>' + (rows.length ? '' : '<div class="none"><b>' + empty[0] + '</b><p class="sub">' + empty[1] + '</p></div>') + (foot && rows.length ? '<div class="tfoot">' + foot + '</div>' : '') + '</div>';
  const row = (id, cells, last) => { const on = stored(S.tab)?.id === id && (wide.matches || S.open);     // the last column has no heading on a phone, so it brings its own word
    return '<tr class="pick' + (on ? ' sel' : '') + '" data-a="setsel" data-v="' + esc(id) + '"><td><button type="button" class="nm" data-a="setsel" data-v="' + esc(id) + '"' + (on ? ' aria-current="true"' : '') + '>' + cells[0] + '</button><span class="s2">' + cells[1] + '</span></td>' + cells.slice(2).map((c, i, all) => '<td class="' + (i === 0 ? 'm-end' : 'm-sub') + '"' + (last && i === all.length - 1 ? ' data-l="' + last + ' "' : '') + '>' + c + '</td>').join('') + '</tr>'; };

  /* ---- Repos */
  const ago = (ts) => { const s = Date.now() / 1000 - ts; return s < 90 ? 'Just now' : s < 3570 ? Math.round(s / 60) + ' min ago' : s < 129600 ? plural(Math.round(s / 3600), 'hour') + ' ago' : plural(Math.round(s / 86400), 'day') + ' ago'; };
  const used = (r) => r.fact.used ? ago(r.fact.used) : r.fact.unsure ? 'Not known' : !S.lists.repos ? '' : S.all.get('BROKER_STREAM_ENABLED')?.value ? 'Not yet' : 'Not kept';
  const forgeOf = (r) => esc(r.forge || (S.lists.repos ? r.id : '…')), hosted = (r) => { const h = (/^(?:https?:\/\/|[^/@]+@)([^/:]+)/.exec(r.fact.url || '') || [])[1], g = String(S.all.get('GITLAB_WEB_URL')?.value || ''); return !h ? '' : g.includes('//' + h) || h.includes('gitlab') ? ' on GitLab' : ' on ' + esc(h); };
  const mergeOn = () => { const a = S.all.get('CD_MR_AUTHOR'); return !!a?.value; };
  const reposTable = () => '<div class="stack">' + table('t-repos', ['Repo', 'Merging', 'Used for', 'Last used'], C.repos.map((r) => row(r.id, [esc(r.name), forgeOf(r), words1(MERGE, r.merge), esc(r.kinds.length ? andList(r.kinds.map((x) => KIND[x])) : 'Nothing yet'), dim(used(r))], 'Last used')), '<span>' + (C.any.find ? 'Workers can also touch every other repo that they find from a ticket, unless you keep it out below.' : 'Workers can only touch the repos in this list.') + '</span>',
    ['No repos yet', 'Workers can’t change any code until you add one.']) + (C.repos.length ? anyForm() : '') + '</div>';
  function anyForm(){
    const k = 'any', v = val(k), l = (f, a, b, c) => line(a, b, c, [k, f]), home = 'General work without a repo goes to';
    return formCard([['Finding the repo', 'How a ticket says where to work', [l('find', 'Find the repo from the words in a ticket', v.find ? 'Its name, or one of the other names you gave it' : 'Off: a ticket has to name it, like <code>repo:' + esc(C.repos[0].name) + '</code>', onoff(k, 'find', 'Find the repo from the words in a ticket')),
      l('home', home, 'When a ticket names none', lock(drop('setpick', words1(optionsOf(k, 'home'), v.home), k + '|home', home, v.home ? '' : 'un'), k, 'home'))]],
      ['Keep out', 'Counts for every worker', [l('deny', 'Never touch', 'Not even when a ticket names it. A * stands for anything.', chips(k, 'deny', 'Never touch')), l('named', 'Only when a ticket names it', 'Never found from the words in a ticket', chips(k, 'named', 'Only when a ticket names it'))]]], acts(k));
  }
  const kindName = {code: 'CODE_REPO_ALLOWLIST', general: 'GENERAL_REPO_ALLOWLIST', issues: 'ISSUE_REPO_MAP'};
  const whoWorks = (k) => { const r = val(k); return field('Who may work here', '<div class="ticks"><div class="tkg">' + Object.entries(KIND).map(([x, t]) => '<label class="ckl">' + check('repokind', k + '|' + x, r.kinds.includes(x), t, !usable() || !!S.all.get(kindName[x])?.service) + '<span>' + t + '</span></label>').join('') + '</div></div>',
    {fk: [k, 'kinds'], hint: r.kinds.length ? 'Reviews also read it, whenever a worker opens a merge request.' : '<span class="warn">Nothing is ticked, so no worker will touch it.</span>'}); };
  const merging = (k) => { const r = val(k), auto = r.merge !== 'person'; return !r.forge && S.lists.repos ? field('Merging', '<p class="ro">A person merges</p>', {fk: [k, 'merge'], hint: 'The broker can’t tell which project this is on GitLab. The folder needs a remote called origin.'})
    : pickOne(k, 'merge', 'Merging', {hint: sub1(MERGE, r.merge) + (auto && r.fact.here && !r.fact.pipeline ? ' <span class="warn">This repo has no pipeline yet, so everything waits.</span>' : '') + (auto && !mergeOn() ? ' <span class="warn">Nothing merges by itself until you pick the account that opens merge requests. ' + lnk('var1', 'Pick it', 'CD_MR_AUTHOR') + '</span>' : '')}); };
  const issues = (k) => ISSUES.map(([f, label], i) => tokens(k, f, label, {hint: i ? 'Only issues of the people in ' + lnk('var1', 'this list', 'ISSUE_AUTHOR_ALLOWLIST') + ' start work.' : ''})).join('');
  function reposPanel(){
    const k = 'repos', r = val(k); if(!r) return ''; const branch = r.fact.branch;
    return side('Repo', r.name, forgeOf(r) + hosted(r) + (branch ? ', merges into ' + esc(branch) : ''), (S.lists.repos && !r.fact.here ? note('fail', 'There is no copy of it on the host', 'Workers start from a copy in ' + esc(r.id) + '. Until it is there, no run in this repo can start.') : '')
      + group(whoWorks(k) + tokens(k, 'aka', 'Also called in tickets', {hint: C.any.find ? 'Other words people use for it, like “the plant site”.' : 'Workers don’t guess the repo, so a ticket needs the line <code>repo:' + esc(r.name) + '</code>. ' + lnk('jump', 'Let them find it', 'any||find')}) + (r.kinds.includes('issues') ? issues(k) : ''))
      + group(pickOne(k, 'test', 'Workers check their work with', {hint: r.test === 'none' ? '<span class="warn">Workers can’t check their own work here.</span>' : 'Something else? Put it in a run-tests.sh in the repo.'}) + merging(k))
      + group(pickOne(k, 'pin', 'Model for the work') + pickOne(k, 'rpin', 'Model for reviews') + (r.pin || r.rpin ? '<p class="sub hint">A model picked here is always used, also when a ticket asks for another one. It never switches to a fallback.</p>' : '')
        + (r.other.length ? '<p class="sub hint"><span class="warn">The pattern ' + andList(r.other.map(tag)) + ' in repo_model_pins also picks a model for this repo. With two different models no run starts.</span></p>' : ''))
      + '<div class="rm">' + lnk('repodrop', 'Remove this repo', r.id, 'bad', usable() ? '' : 'disabled') + '</div>' + acts(k));
  }

  /* ---- Work: the limits for all kinds. Kinds are today's tables, below this page's part. */
  function limitsForm(){
    const k = 'limits', v = val(k), d = (n, by = 1) => { const x = S.all.get(n)?.default; return x === undefined || x === null ? '' : +(x / by).toFixed(2); };
    const DEF = {all: d('CONCURRENCY'), time: d('constraints.wall_clock_s', 60), turns: d('constraints.max_turns'), first: windowOf(S.all, 'INITIAL_WINDOWS', d('INITIAL_DEFAULT')), warm: windowOf(S.all, 'RECEIVE_WINDOWS', d('RECEIVE_DEFAULT')), tries: d('WORKER_TRY_LIMIT')};
    const n = (f, a, b, u) => line(a, (b ? b + ' ' : '') + (f in DEF ? 'Normally ' + DEF[f] + '.' : ''), num(k, f, a, u, f in DEF ? DEF[f] : v[f.slice(1)] || DEF[f.slice(1)]), [k, f]), s = (f, a, b) => line(a, b, onoff(k, f, a), [k, f]), hold = 'Labels that hold a ticket back';
    return formCard([['All kinds together', 'What counts across every kind of work', [n('all', 'Most runs at the same time', 'More of them wait in the queue. Lowering it never stops a running one.', 'runs'), s('order', 'Reviews and fixes go first', 'A review, or a fix to an open merge request, starts before new tickets in the same repo.')]],
      ['One run', 'Unless its kind of work has a limit of its own', [n('time', 'Stop a run after', '', 'minutes'), n('turns', 'Or after this many turns', 'In one turn the model thinks once, then runs commands or answers.', 'turns'), n('ctime', 'Stop a run that changes code after', 'Empty: the same as other runs.', 'minutes'), n('cturns', 'Or after this many turns', 'Empty: the same as other runs.', 'turns')]],
      ['Tickets', 'When a worker starts, and when it doesn’t', [n('first', 'Collect changes before starting', 'A ticket saved three times in this time starts one run, not three.', 'seconds'), n('warm', 'Keep a finished worker ready', 'A new comment in this time goes to the same worker, which still knows the ticket.', 'seconds'), line(hold, 'No worker starts while a ticket has one of these.', chips(k, 'hold', hold), [k, 'hold'])]],
      ['When something goes wrong', 'What the broker does before it asks you', [n('tries', 'Give up on a ticket after', 'Failed in a row: crashed, out of time or no result. Then it waits under Needs you until you press Run again. 0 never gives up.', 'failed runs'), line('Try again when the model is overloaded', 'Minutes to wait before each new try. 0 means no more tries. This doesn’t count as a failed run. Normally 2, 5 and 10.', '<div class="trio">' + ['First', 'Second', 'Third'].map((t, i) => num(k, 'r' + (i + 1), t + ' new try, minutes', '')).join('') + '<span class="sub">minutes</span></div>', [k, 'r1']),
        s('save', 'Save the commits of a failed run', 'Pushed to a branch of their own, with a link on the ticket.'), s('again', 'Continue a run that ran out of time', 'Only when it changes code. Once, as a new run that starts from the saved files.')]]], acts(k));
  }

  /* ---- Modules */
  const stateOf = (m) => { const s = hooks.modules().find((x) => x.name === m.id)?.state; return s === 'up' ? ['ok', 'Running'] : s === 'starting' ? ['ask', 'Starting'] : s === 'down' ? ['fail', 'Not answering'] : ['off', s === 'disabled' ? 'Turned off on the host' : m.on ? 'Starts after a restart' : 'Off']; };
  const modulesTable = () => table('t-links', ['Module', 'State', 'Where it runs'], C.modules.map((m) => row(m.id, [esc(m.name), esc(m.id), okWord(...stateOf(m)), m.child ? 'Started by the broker' : 'On its own'])), '<span>A module is a program, so adding one happens on the host.</span>', ['No modules', 'A module adds a page to the dashboard. It is a program, so you add it on the host.']);
  function modulesPanel(){
    const k = 'modules', m = val(k); if(!m) return ''; const s = stateOf(m), env = envOf(m.id) + (m.child ? '_CMD' : '_UPSTREAM'), again = m.child && s[1] !== 'Off' && hooks.may('broker.modules') ? btn('reload', 'Restart ' + esc(stored(k).name), '', m.id) : '';
    return side('Module', stored(k).name, '', (s[0] === 'fail' ? note('fail', 'It does not answer', (m.child ? 'The broker keeps trying to start it. Its own log says why it stops.' : 'Start it on the host. The broker keeps trying by itself.')) : '')
      + (S.full ? group(flip(k, 'on', 'On') + text(k, 'name', 'Name in the menu') + text(k, 'streams', 'Most open connections', {num: 1, ph: '8', hint: 'A browser tab that updates live keeps one open. Past this number a new tab doesn’t load.'})) : '')
      + group(field(m.child ? 'Started with' : 'Runs at', '<p class="ro"><code>' + env + '</code></p>', {hint: 'It decides what runs on the host, so you change it there, and this page never shows it.'}) + field('Who sees it', '<div class="via"><div><span>Everybody whose role allows it</span><span></span>' + (hooks.access() ? '<a class="lnk" href="#settings/access">Open Access</a>' : '') + '</div></div>'))
      + (S.full ? acts(k, again) : again && '<div class="acts">' + again + '</div>'));
  }

  /* ---- Display */
  const browserCard = () => { const mark = hooks.mark(), mk = (name, t) => '<div class="mk1 ' + mark + '"><b>' + name + '</b><span>' + t + '</span></div>';
    return formCard([['Only in this browser', 'Counts right away, nobody else sees it', [line('Messages from a chat', 'How a transcript marks them', '<div>' + seg('mark', [['rail', 'Line'], ['icon', 'Icon'], ['none', 'Name only']], mark, 'Messages from a chat') + '<div class="mks" aria-hidden="true">' + mk('kim', 'How far are you?') + mk('atlas', 'Two of three steps are done.') + '</div></div>', null, 'tall'),
      line('Theme', 'The button at the top does the same', seg('theme', [['auto', 'Auto'], ['light', 'Light'], ['dark', 'Dark']], hooks.theme(), 'Theme'))]]]); };
  function displayForm(){
    const k = 'display', v = val(k), nm = 'Name next to the logo', W = {b: 'Button', t: 'What it sends'}, no = off(k, 'replies');
    const rep = (r, i) => '<div class="rp"' + fk(k, 'replies.' + i) + '>' + ['b', 't'].map((f) => '<input class="inp" id="' + fid(k, 'replies.' + i + '.' + f) + '" data-k="' + k + '" data-f="replies.' + i + '.' + f + '" value="' + esc(r[f]) + '" aria-label="' + W[f] + ', reply ' + (i + 1) + '" placeholder="' + W[f] + '" autocomplete="off"' + no + '>').join('') + '<button type="button" class="rpx" data-a="rpx" data-v="' + i + '" aria-label="Remove reply ' + (i + 1) + '"' + no + '></button></div>';
    return formCard([['For everybody', 'Whoever opens this dashboard', [line(nm, 'Helps when you have more than one broker. Empty: no name.', '<span class="unit wide">' + box(k, 'name', {label: nm, ph: 'No name'}) + '</span>', [k, 'name']),
      '<div class="ln reps"' + fk(k, 'replies') + '><div><b>Quick replies' + clock + '</b><span class="sub">' + (serviceNote(k, 'replies') || 'Buttons under the message box of an agent. 8 at most.') + '</span></div><div>' + (v.replies.length ? '<div class="rp rph"><span>Button</span><span>What it sends</span></div>' : '<p class="sub">None. Agents get no buttons.</p>') + v.replies.map(rep).join('') + (v.replies.length < 8 && !no ? lnk('rpadd', 'Add a reply') : '') + '</div></div>',
      line('Show what workers think', 'Short summaries in the transcript', onoff(k, 'think', 'Show what workers think'), [k, 'think'])]]], acts(k));
  }

  /* ---- All settings: the value that counts now, also for what lives on another tab */
  const isHost = (e) => !!e.host || !!e.service, tabOf = (e) => placeOf(e.name), group3 = (e) => isHost(e) ? 'host' : tabOf(e) ? 'tab' : 'here', isChanged = (e) => !!e.source && e.source !== 'default';
  const valueOf = (e) => e.secrets ? Object.entries(e.secrets).map(([n, on]) => n + (on ? ' is set' : ' is not set')).join(', ') || (e.set ? 'Set' : 'Not set') : 'set' in e ? (e.set ? 'Set, not shown here' : 'Not set') : e.name.includes('<') ? show(e, null) : show(e, e.value, about(e.name).unit), short = (t) => t.length > 160 ? t.slice(0, 150) + '…' : t;
  const labelOf = (e) => { const [k, , f] = tabOf(e).split('|'); return (k && LABEL[f]) || ''; }, hitText = (e) => { const a = about(e.name); return (e.name + ' ' + a.says + ' ' + a.group + ' ' + a.section + ' ' + labelOf(e) + ' ' + valueOf(e)).toLowerCase(); };
  function allList(){
    const q = S.q.trim().toLowerCase(), hit = [...S.all.values()].filter((e) => q ? q.split(/\s+/).every((w) => hitText(e).includes(w)) : S.at === 'all' || (S.at === 'changed' ? isChanged(e) : group3(e) === S.at)), flat = q || S.at === 'changed';
    if(!hit.length) return '<div class="card"><p class="empty">' + (q ? 'No setting has “' + esc(S.q) + '” in its name, meaning or value.' : 'Everything has its default.') + '</p></div>';
    return (q ? '<p class="sub cnt1" role="status">' + hit.length + ' found, in every setting there is</p>' : '') + '<div class="card evs">' + GROUPS.map((g) => { const l = hit.filter((e) => about(e.name).group === g); if(!l.length) return ''; const open = flat || S.sec === g, secs = [...new Set(l.map((e) => about(e.name).section))];
      return '<section><button type="button" class="evh" aria-expanded="' + !!open + '" data-a="sec" data-v="' + esc(g) + '"><span>' + esc(g) + '</span><span class="sub">' + l.length + '</span></button>' + (open ? (g === 'Standing agents' ? '<p class="sub evn1">For agents that always run, next to the workers. When they have a program of their own, these count after a restart of that program, not of the broker.</p>' : '')
        + secs.map((s) => '<h4 class="evs1">' + esc(s) + '</h4>' + l.filter((e) => about(e.name).section === s).map(everyRow).join('')).join('') : '') + '</section>'; }).join('') + '</div>';
  }
  const asText = (e) => e.value === undefined || e.value === null ? '' : e.type === 'names' || e.type === 'labels' ? e.value.join(', ') : typeof e.value === 'object' ? JSON.stringify(e.value, null, 1) : String(e.value);
  function editor(e){
    const u = about(e.name).unit, no = usable() && !S.busy ? '' : ' disabled', v = S.evv ?? (e.type === 'flag' ? !!e.value : asText(e)), ph = e.type === 'object' ? '{"name": "value"}' : e.type === 'list' ? '["value"]' : show({note: e.note}, e.default, '') === 'empty' ? 'Empty' : show({note: e.note}, e.default, '');
    if(e.type === 'flag') return '<button type="button" class="sw go" role="switch" id="evi" aria-label="' + esc(about(e.name).says || e.name) + '" aria-checked="' + !!v + '" data-a="varflip" data-v="' + esc(e.name) + '"' + no + '></button><span class="sub">' + (v ? 'On' : 'Off') + '</span>';
    if(e.type === 'choice') return '<div class="evp">' + drop('varpick', v || 'nothing', e.name, e.name) + '</div>';
    const id = '<label class="vh" for="evi">New value of ' + esc(e.name) + '</label>', key = e.name.includes('<ROW>') ? '<label class="vh" for="evk">Kind of work</label><span class="unit"><input class="inp" id="evk" placeholder="The kind of work, like docs" autocomplete="off" spellcheck="false"></span>' : '';
    if(e.type === 'object' || e.type === 'list') return id + '<span class="unit big"><textarea class="inp" id="evi" rows="4" placeholder="' + esc(ph) + '" spellcheck="false"' + no + '>' + esc(v) + '</textarea></span>';
    return key + id + '<span class="unit"><input class="inp' + (e.type === 'int' || e.type === 'num' ? ' nr' : '') + '" id="evi" value="' + esc(v) + '" placeholder="' + esc(ph) + '"' + (e.type === 'int' || e.type === 'num' ? ' inputmode="decimal"' : '') + ' autocomplete="off" spellcheck="false"' + no + '>' + (u ? '<span>' + u + '</span>' : '') + '</span>';
  }
  function offers(e){
    const [n, many] = OFFER[e.name] || []; if(!n) return ''; const v = S.evv ?? asText(e), l = items(n).map((x) => x.name).filter((x) => !words(v).includes(x)).slice(0, 8);
    return l.length ? '<span class="sub ofr">' + (many ? 'Add ' : 'Use ') + l.map((x) => lnk('varuse', esc(x), x)).join(', ') + '</span>' : S.noList[n] ? '<span class="sub ofr">No suggestions: ' + esc(S.noList[n]) + '. You can still type it.</span>' : '';
  }
  function everyRow(e){
    const a = about(e.name), open = S.openVar === e.name, now = valueOf(e), to = tabOf(e), many = e.name.includes('<'), d = show({note: e.note}, e.default, a.unit);
    const doit = isHost(e) ? '<span class="sub">' + (e.where === 'auto' ? 'Not needed' : 'On the host') + '</span>' : to ? lnk('jump', PLACE[to.split('|')[0]], to) : many && !e.name.includes('<ROW>') ? '' : lnk('var', open ? 'Close' : 'Change', e.name, '', 'aria-expanded="' + open + '"');
    const why = isHost(e) && e.where !== 'secret' ? e.host ? WHY[e.where] : 'The service on the host sets it, and that wins' : '';
    return '<div class="evr' + (open ? ' on' : '') + '" data-ev="' + esc(e.name) + '"><div class="evn"><b>' + esc(a.says || e.name) + '</b><code>' + esc(e.name).replace(/_/g, '_<wbr>') + '</code></div><div class="evv">' + (isChanged(e) && !('set' in e) ? '<b>' + esc(short(now)) + '</b><span class="sub">Default: ' + esc(short(d)) + '</span>' : '<span>' + esc(short(now)) + '</span>') + (e.invalid ? '<span class="sub"><span class="warn">The broker can’t use this value</span></span>' : '') + '</div><div class="evd">' + doit + (why ? '<span class="sub why">' + why + '</span>' : '') + '</div>'
      + (open ? '<div class="eve">' + editor(e) + btn('varsave', S.busy === 'var' ? '<span class="spin"></span>Checking…' : 'Save', 'pri', e.name, usable() && !S.busy ? '' : 'disabled') + (e.source === 'settings.json' ? btn('varback', 'Back to the default', '', e.name, S.busy ? 'disabled' : '') : '') + '<span class="sub">' + (e.live ? 'Counts right away.' : 'Counts after a restart.') + '</span>' + offers(e) + (S.evErr ? '<p class="err" role="alert">' + esc(S.evErr) + '</p>' : '') + '</div>' : '') + '</div>';
  }
  const allView = () => '<div class="bar at"><p class="sub">Rarely needed. Most settings are on the other tabs.</p><div class="atr"><input class="search" type="search" id="evq" placeholder="Name, meaning or value" aria-label="Find a setting" value="' + esc(S.q) + '">' + drop('allat', words1(FILTERS, S.at), '', 'Show') + '</div></div><div id="evl">' + allList() + '</div>';
  const paintAll = () => { const l = $('evl'); if(l) l.innerHTML = allList(); };
  const saveVar = (e, body, says) => send('/actions/setup', body, 'var', (d) => { S.openVar = ''; S.evv = undefined; F.toast(says + waits(d.restart || []), true); hooks.saved(); });

  /* ---- the bars above everything */
  const waiting = () => { const out = []; for(const e of S.all.values()) if(e.restart){ const [k, id, f] = tabOf(e).split('|'); out.push(!k || k === 'kinds' ? e.name : ({limits: 'Limits', any: 'Repos', display: 'Display'}[k] || C.modules.find((m) => m.id === id)?.name || PLACE[k]) + ': ' + LABEL[f]); } return [...new Set(out)]; };
  function restartBar(){
    const l = waiting(); if(!l.length) return '';
    return '<div class="note wait slim"><span class="rst"></span><div><b>' + (l.length === 1 ? '1 change waits' : l.length + ' changes wait') + ' for a restart</b><span>' + esc(l.join('; ')) + '. A restart stops the runs that are working, so look at Now first. Then run this on the host:</span></div><div class="na rcmd">' + cmd(RESTART_COMMAND) + '</div></div>';
  }
  function fileBar(){
    const f = S.file; if(f.state === 'broken') return note('fail', 'settings.json has a mistake', esc(f.problem) + '. The settings from before still count, and nothing can be saved until it is repaired.', btn('undo', 'Back to the last good one', 'pri'));
    if(f.state === 'refused') return note('fail', 'The broker can’t use a part of settings.json', esc(Object.entries(f.refused).map(([n, why]) => n + ' ' + why).join('; ')) + '.');
    return S.full && !f.writable ? note('fail', 'The broker can’t write its settings', 'It needs to write in the folder of settings.json. Until then this page only shows them.') : '';
  }
  // Somebody who has the older files
  function oldFiles(){
    const o = S.old, code = (n) => '<code>' + esc(n) + '</code>', files = [...new Set([...o.items.flatMap((i) => i.choices.map((c) => c.source)), ...o.skipped.map((s) => s.source)])], service = [...S.all.values()].filter((e) => e.source === 'service').map((e) => e.name), few = (l) => l.length > 3 ? plural(l.length, 'setting') : andList(l.map(code));
    const rows = files.map((f) => { const move = o.items.filter((i) => i.choices.some((c) => c.source === f)).map((i) => i.name), stay = o.skipped.filter((s) => s.source === f).map((s) => s.name); return [code(f), few([...move, ...stay]), !stay.length ? move.length > 1 ? 'All of it moves' : 'It moves' : !move.length ? 'Stays on the host' : move.length + (move.length > 1 ? ' move, ' : ' moves, ') + stay.length + (stay.length > 1 ? ' stay' : ' stays') + ' on the host']; });
    if(service.length) rows.push(['The service itself', few(service), 'Stay there, and win over this page']);
    const free = [...(hooks.may('broker.settings') ? [['Kinds of work', '#settings/work/kinds']] : []), ...(hooks.access() ? [['Access', '#settings/access']] : []), ['Display', '#settings/display']], both = o.items.filter((i) => i.conflict).map((i) => '<li>' + st('ask') + '<span>' + code(i.name) + ' is ' + andList(i.choices.map((c) => esc(short(show({}, c.value))) + ' in ' + esc(c.source))) + '. The one in ' + esc(i.pick) + ' counts today, and that one moves.</span></li>');
    return '<div class="card fst"><div class="side"><h3>Your settings are in ' + plural(rows.length, 'place') + ' today</h3><p class="sub">This page needs one file it can write. Running work goes on, and the old files stay where they are. After this, changes to the moved settings in them no longer count.</p></div><table class="tbl"><thead><tr><th>Where</th><th>What is in it</th><th>What happens</th></tr></thead><tbody>'
      + rows.map(([a, b, c]) => '<tr><td>' + a + '</td><td class="m-sub">' + b + '</td><td class="m-sub"><b>' + c + '</b></td></tr>').join('') + '</tbody></table><div class="side"><ul class="words">' + both.join('') + '<li>' + st('ok') + '<span>' + (both.length ? 'Everything else' : 'Everything') + ' is in one place only</span></li><li>' + (S.file.writable ? st('ok') + '<span>The broker may write <code>settings.json</code></span>' : st('fail') + '<span>The broker can’t write in the folder of <code>settings.json</code> yet</span>') + '</li></ul>'
      + '<div class="acts">' + btn('move', S.busy === 'move' ? '<span class="spin"></span>Checking…' : 'Move them into settings.json', 'pri', '', S.file.writable && !S.busy ? '' : 'disabled') + (o.skipped.length ? btn('stays', 'See what stays on the host') : '') + '</div><p class="sub hint">' + andList(free.map(([t, to]) => '<a class="lnk" href="' + to + '">' + t + '</a>')) + (free.length > 1 ? ' work' : ' works') + ' without this step.</p></div></div>';
  }
  // The card stands alone, without the tabs. What works without settings.json keeps its own pages.
  const onCard = () => !!S.old && S.tab !== 'access' && S.tab !== 'display' && !(S.tab === 'work' && S.part === 'kinds');
  // Somebody who has nothing yet: four steps, until they are done
  function firstBar(){
    if(!S.first || S.old) return ''; const v = (n) => S.all.get(n), l = [['Connect your code', 'Where your repos are', items('account').length > 0, 'var1|GITLAB_WEB_URL'], ['Connect your tickets', 'What starts the work', !!v('VIKUNJA_URL')?.value && !!v('VIKUNJA_TOKEN')?.set, 'var1|VIKUNJA_URL'],
      ['Pick a model', 'What the workers run on', isChanged(v('NATIVE_FALLBACK_MODEL')), 'var1|NATIVE_FALLBACK_MODEL'], ['Add a repo', 'Where workers may work', C.repos.length > 0, 'goadd|']], n = l.filter((x) => x[2]).length;
    return '<div class="card fs"><div class="fsh"><h3>' + (n === 4 ? 'All set' : 'Four steps to the first run') + '</h3><p class="sub">' + (n === 4 ? 'Give a ticket the label ' + tag(v('CODE_ROW_LABEL')?.value || 'eph:code-change') + ' and a worker starts.' : n + ' of 4 done') + '</p></div><ol>' + l.map(([a, b, ok, to], i) => '<li><button type="button" data-a="' + to.split('|')[0] + '" data-v="' + to.split('|')[1] + '">' + (ok ? st('ok') + '<span class="vh">Done:</span>' : '<span class="stn">' + (i + 1) + '</span>') + '<span><b>' + a + '</b><span class="sub">' + b + '</span></span></button></li>').join('') + '</ol></div>';
  }

  /* ---- the page around it */
  const VIEW = {repos: [reposTable, reposPanel], modules: [modulesTable, modulesPanel]}, tabs = () => TABS.filter(([t]) => t === 'access' ? hooks.access() : S.full !== false || ['work', 'modules', 'display'].includes(t));
  const topRow = () => S.tab === 'repos' ? '<div class="bar at one"><p class="sub">Where workers may work, and what happens with what they make.</p><div class="atr">' + btn('add', 'Add a repo', 'pri', '', usable() ? '' : 'disabled') + '</div></div>' : S.tab === 'modules' ? '<div class="bar at one"><p class="sub">Programs that add a page to this dashboard.</p></div>'
    : S.tab === 'work' && S.full ? '<div class="bar at">' + seg('worktab', [['kinds', 'Kinds'], ['limits', 'Limits for all']], S.part, 'Work sections') + '</div>' : '';
  function body(){
    if(S.tab === 'access') return ''; if(S.full === null) return S.fault ? '' : loading;
    if(S.full === false) return S.tab === 'work' ? hooks.kinds() ? '' : '<div class="card"><p class="empty">Your role does not include changing the settings of workers.</p></div>' : S.tab === 'display' ? browserCard() : split(VIEW.modules);
    const kinds = S.tab === 'work' && S.part === 'kinds'; if(kinds) return hooks.kinds() ? '' : '<div class="card"><p class="empty">The kinds of work could not be loaded.</p></div>';
    if(S.old) return S.tab === 'display' ? browserCard() : oldFiles();
    return S.tab === 'work' ? limitsForm() : S.tab === 'display' ? '<div class="stack">' + displayForm() + browserCard() + '</div>' : S.tab === 'all' ? allView() : split(VIEW[S.tab]);
  }
  const split = (v) => { const p = wide.matches ? v[1]() : ''; return '<div class="cols' + (p || !wide.matches ? '' : ' one') + '">' + v[0]() + (p ? '<div class="card grow" id="set-side">' + p + '</div>' : '') + '</div>'; };
  function draw(){
    const less = S.full === false ? '<p class="sub less">Repos, limits and every other setting are for people with the permission <code>broker.setup</code>. Without access rules those are the names in <code>BROKER_ACCESS_ADMIN</code> on the host.</p>' : '';
    const card = onCard(), nav = card ? '' : '<nav class="subtabs d-only" role="tablist" aria-label="Settings sections">' + tabs().map(([v, t]) => '<a id="tab-settings-' + v + '" role="tab" href="#settings/' + v + '" aria-controls="' + (v === 'access' ? 'settings-access' : 'settings-panel') + '" aria-selected="' + (v === S.tab) + '" tabindex="' + (v === S.tab ? 0 : -1) + '">' + t + '</a>').join('') + '</nav><div class="m-only setm">' + drop('settabs', words1(TABS, S.tab), '', 'Section') + '</div>';
    return nav + '<div class="sec acc" id="settings-panel"' + (S.tab === 'access' || card ? '' : ' role="tabpanel" aria-labelledby="tab-settings-' + S.tab + '"') + '>' + badNote() + (S.full ? (S.tab === 'access' ? '' : fileBar() + firstBar()) + restartBar() : '') + (card || S.old && S.tab !== 'work' ? '' : topRow()) + body() + (S.tab === 'access' ? '' : less) + '</div>';
  }

  /* ---- adding a repo: the same fields as in the panel, and only what can't be found out */
  function addBody(){
    const k = 'add', a = val(k), q = S.rq.trim(), all = items('repos').filter((r) => !r.named), hits = all.filter((r) => (r.path + ' ' + r.folder).toLowerCase().includes(q.toLowerCase())).slice(0, 60), r = a.forge || a.id ? a.fact : null, here = r && r.here, name = r ? base(a.forge || a.id) : '', wait = !S.lists.repos && !S.noList.repos;
    const dir = q.startsWith('/') && !C.repos.some((x) => x.id === q.replace(/\/+$/, ''));
    return '<div class="side ac">' + field('Repos the broker can see', '<input class="inp" type="search" id="rq" placeholder="Find a repo, or type a folder" aria-label="Find a repo, or type its folder on the host" autocomplete="off" spellcheck="false" value="' + esc(S.rq) + '"><div class="via pickl" role="radiogroup" aria-label="Repo">'
        + (dir ? '<button type="button" role="radio" aria-checked="' + (a.id === q) + '" data-a="addfolder" data-v="' + esc(q) + '"><b>' + esc(q) + '</b><span class="sub">Look in this folder on the host</span></button>' : '')
        + (hits.map((x) => '<button type="button" role="radio" aria-checked="' + (!!x.path && x.path === a.forge) + '" data-a="addrepo" data-v="' + esc(x.path) + '"><b>' + esc(x.path) + '</b><span class="sub">' + esc(x.about || (x.here ? 'There is a copy on the host' : 'No copy on the host yet')) + '</span></button>').join('') || (dir ? '' : '<p class="sub">' + (wait ? 'Asking GitLab…' : S.noList.repos && !all.length ? 'The list could not be loaded: ' + esc(S.noList.repos) + '. Type the folder of the repo on the host instead.' : all.length ? 'No repo is called that.' : 'There are no others. You can also type a folder on the host.') + '</p>')) + '</div>',
        {id: 'rq', hint: 'Another group? Add it under ' + lnk('var1', 'All settings', 'REPO_CATALOG_NS') + '.'})
      + (r ? group('<ul class="words">' + (here ? '<li>' + st('ok') + '<span>The host has a copy in <code>' + esc(a.id) + '</code></span></li>' : '') + (r.push === false ? '<li>' + st('ask') + '<span>The broker has no login that can push it yet</span></li>' : here && r.push ? '<li>' + st('ok') + '<span>The broker can push it</span></li>' : '')
          + (here ? '<li>' + st(r.found ? 'ok' : 'ask') + '<span>' + (r.found ? 'Tests found: ' + esc(r.found) : 'No tests found. Workers can’t check their own work here.') + '</span></li>' : '') + (r.branch ? '<li>' + st('ok') + '<span>Merges into ' + esc(r.branch) + ', its default branch</span></li>' : '') + '</ul>'
          + (here ? '' : '<div class="miss">' + st('ask') + '<div><b>' + (a.forge ? 'The host has no copy of it yet' : 'There is no repo in that folder') + '</b><p class="sub hint">Workers start from a copy on the host. ' + (a.forge ? 'Make one there. The folder is only a suggestion:' : 'Make one there, then look again.') + '</p>' + (a.forge ? cmd('git clone ' + (r.url || a.forge) + ' ' + a.id) : '') + btn('cloned', 'Look again') + '</div></div>'))
        + (here ? group(whoWorks(k) + (a.kinds.includes('issues') ? issues(k) : '') + merging(k)) : '') : '')
      + '<div class="acts">' + saver('add', r ? 'Add ' + esc(name) : 'Add a repo', !!here) + '</div></div>';
  }
  const guess = (r) => r.folder || (C.repos[0] ? C.repos[0].id.replace(/[^/]+$/, '') : '/srv/git/') + base(r.path);
  const choose = (r) => { put('add', (d) => { Object.assign(d, {id: guess(r), forge: r.path || '', name: base(r.folder || r.path), fact: r, test: r.tests || (r.here ? 'none' : ''), from_gitlab: d.kinds.includes('issues') ? r.path : ''}); }); render(); };
  async function look(folder){
    await lists('folder', '&folder=' + encodeURIComponent(folder)); const f = items('folder')[0]; if(!f) return F.toast('That did not work: ' + (S.noList.folder || 'the broker does not answer') + '.');
    const known = items('repos').find((r) => r.path && r.path === (f.path || val('add').forge)); choose({...known, ...f, path: f.path || (known ? known.path : ''), folder});
  }

  /* ---- the checks before the broker's own. Every problem names its field, and shows there. */
  function problems(k, v){
    const out = [], L = (f) => String(v[f] ?? '').trim(), no = (f, s) => { if(!out.some((x) => x[1] === f)) out.push([k, f, s]); }, part = ['time', 'ctime', 'r1', 'r2', 'r3'];
    for(const f of Object.keys(RANGE)) if(f in v && L(f)){ const [lo, hi] = RANGE[f], w = number(L(f)); if(w === null || !part.includes(f) && !Number.isInteger(w)) no(f[0] === 'r' ? 'r1' : f, 'This has to be a ' + (part.includes(f) ? '' : 'whole ') + 'number.'); else if(w < lo || w > hi) no(f[0] === 'r' ? 'r1' : f, w < lo && lo < 1 ? 'This has to be more than 0.' : 'This has to be ' + lo + ' to ' + hi.toLocaleString('en-US') + '.'); }
    if(typeOf(k) === 'repos'){
      const o = C.repos.find((r) => r.id !== v.id && parts(L('aka')).some((n) => parts(r.aka).includes(n) || r.name === n)); if(o) no('aka', o.name + ' already has that name.');
      if(v.kinds.includes('issues')){ for(const [f, , like, bad] of ISSUES){ const g = parts(L(f)).find((x) => !like.test(x)); if(g) no(f, '“' + g + '” ' + bad); } if(!L('from_gitlab') && !L('from_github')) no('from_gitlab', 'Pick whose issues come here, or untick Issue fixes.'); }
    }
    if(k === 'modules' && !L('name')) no('name', 'It needs a name.');
    if(k === 'display') v.replies.forEach((r, i) => { const s = !r.b.trim() || !r.t.trim() ? 'A reply needs both, the button and what it sends.' : r.b.trim().length > 40 ? 'A button has room for 40 characters, this one has ' + r.b.trim().length + '.' : ''; if(s) no('replies.' + i, s); });
    return out;
  }
  const fieldEl = (k, f) => [...document.querySelectorAll('[data-fk="' + k + '|' + f + '"]')].pop();
  function paintErrs(){
    for(const e of document.querySelectorAll('.err1')) e.remove(); for(const e of document.querySelectorAll('.bad1')){ e.classList.remove('bad1'); e.querySelector('[aria-invalid]')?.removeAttribute('aria-invalid'); }
    for(const [k, f, t] of S.errs){ const e = fieldEl(k, f); if(!e) continue; e.classList.add('bad1'); e.querySelector('input,textarea,.dd,.ck,.sw')?.setAttribute('aria-invalid', 'true');
      const p = document.createElement('p'); p.className = 'err err1'; p.setAttribute('role', 'alert'); p.textContent = t; (e.matches('.ckl') ? e.children[1] : e).append(p); }
  }
  function toErr(){ const e = document.querySelector('.bad1'); if(!e) return; e.scrollIntoView({block: 'center'}); e.querySelector('input,textarea,.dd,.ck,.sw')?.focus({preventScroll: true}); }
  // A mistake shows when you leave the field, and goes away as soon as it is right.
  function recheck(k, leaving){ const had = S.errs.filter((e) => e[0] === k).map((e) => e[1]), more = leaving && String(val(k)[leaving] ?? '') !== '' ? [leaving[0] === 'r' && /^r\d$/.test(leaving) ? 'r1' : leaving] : []; S.errs = S.errs.filter((e) => e[0] !== k).concat(problems(k, val(k)).filter((e) => had.includes(e[1]) || more.includes(e[1]))); }
  function toHit(){ const e = S.hit && fieldEl(...S.hit.split('|')); if(!e) return; e.classList.add('hit'); e.scrollIntoView({block: 'center'}); e.querySelector('input,textarea,.dd,.ck,.sw,.lnk')?.focus({preventScroll: true}); tkShut(); }

  /* ---- what the buttons do */
  const setIn = (d, path, v) => { const p = path.split('.'), l = p.pop(); p.reduce((o, x) => o[x], d)[l] = v; }, where = (t, p) => '#settings/' + t + (p ? '/' + p : ''), to = (hash) => { if(location.hash === hash) show1(); else location.hash = hash; };
  const openVar = (n) => { Object.assign(S, {openVar: n, evv: undefined, evErr: ''}); const o = n && OFFER[n]; if(o && !S.lists[o[0]]) lists(o[0]); };
  const jump = (v) => { const [k, id, f] = v.split('|'), tab = {limits: 'work', kinds: 'work', any: 'repos'}[k] || k; leave(() => { F.hush(); S.add = false; if(id) S.pick[k] = id; S.hit = f ? k + '|' + f : ''; S.open = listOf[k] && (id || f) && C[k].length && !wide.matches ? 'set' : ''; if(!S.open) F.close(); to(where(tab, tab === 'work' ? k : '')); }); };
  const actions = {
    copy(t){ navigator.clipboard?.writeText(t).catch(() => {}); F.toast('Copied.'); }, again(){ start(); },
    settabs(v, b){ F.menu(b, tabs().map(([k, t]) => ({v: k, t})), S.tab, (k) => { location.hash = where(k); }); }, worktab(v){ location.hash = where('work', v); },
    setsel(v){ const k = S.tab; if(stored(k).id === v && (S.open || wide.matches)) return; leave(() => { F.hush(); S.pick[k] = v; S.open = 'set'; S.hit = ''; render(); if(!wide.matches) F.dialog.scrollTop = 0; }, [k]); },
    jump, setsave(k){ saveForm(k); }, setback(k){ forget(k); render(); }, setflip(v){ const [k, f] = v.split('|'); put(k, (d) => { d[f] = !d[f]; }); recheck(k); render(); },
    setpick(v, b){ const [k, f] = v.split('|'), l = optionsOf(k, f).map((o) => ({v: o[0], t: o[1], s: o[2] || ''})); F.menu(b, f === 'pin' || f === 'rpin' ? [l[0], {head: 'Always this one, a ticket can’t change it'}, ...l.slice(1)] : l, val(k)[f], (x) => { put(k, (d) => { d[f] = x; }); recheck(k); render(); }, l.length > 9); },
    repokind(v){ const [k, id] = v.split('|'); put(k, (d) => { d.kinds = Object.keys(KIND).filter((x) => x === id ? !d.kinds.includes(x) : d.kinds.includes(x)); if(id === 'issues' && d.kinds.includes(id) && !d.from_gitlab && !d.from_github) d.from_gitlab = d.forge; }); recheck(k); render(); },
    repodrop(v){ const r = C.repos.find((x) => x.id === v); question('Remove ' + r.name + '?', 'Runs that work in it now finish. Tickets that wait for it don’t start any more. The repo itself stays as it is.', [['Keep it', ''], ['Remove ' + esc(r.name), 'bad', () => { S.open = ''; F.close(); forget('repos'); send('/actions/setup', {...without(r, S.all), reset: []}, 'repos', (d) => { F.toast('Saved: removed the repo ' + r.name + waits(d.restart || []), true); hooks.saved(); }); }]]); },
    add(){ leave(() => { F.hush(); S.rq = ''; S.hit = ''; S.add = true; S.open = 'add'; put('add', () => {}); render(); }); }, goadd(){ if(S.tab !== 'repos') location.hash = where('repos'); setTimeout(actions.add, 0); },
    addrepo(v){ choose(items('repos').find((r) => r.path === v)); }, addfolder(v){ look(v); }, cloned(){ look(val('add').id); },
    tkx(v){ const i = v.indexOf('|', v.indexOf('|') + 1), id = v.slice(0, i); tkSet(id, tkHave(id).filter((x) => x !== v.slice(i + 1))); tkShut(); },
    async reload(v){ await hooks.reload(v); render(); }, rpadd(){ put('display', (d) => { d.replies.push({b: '', t: ''}); }); render(); $(fid('display', 'replies.' + (val('display').replies.length - 1) + '.b')).focus(); }, rpx(i){ put('display', (d) => { d.replies.splice(i, 1); }); recheck('display'); render(); },
    mark(v){ hooks.mark(v); render(); }, theme(v){ hooks.theme(v); render(); },
    allat(v, b){ F.menu(b, FILTERS.map(([k, t]) => ({v: k, t, s: plural([...S.all.values()].filter((e) => k === 'all' || (k === 'changed' ? isChanged(e) : group3(e) === k)).length, 'setting')})), S.at, (k) => { Object.assign(S, {at: k, q: ''}); openVar(''); render(); }); },
    sec(v){ S.sec = S.sec === v ? '' : v; openVar(''); paintAll(); again1('sec', v); }, var(v){ openVar(S.openVar === v ? '' : v); paintAll(); (S.openVar && ($('evk') || $('evi')) || find1(S.openVar ? 'varpick' : 'var', v))?.focus({preventScroll: true}); },
    // A link from another tab opens the setting in the full list
    var1(v){ leave(() => { F.hush(); Object.assign(S, {add: false, open: '', q: '', at: isHost(S.all.get(v)) ? 'host' : 'here', sec: about(v).group, hit: 'var:' + v}); F.close(); if(!isHost(S.all.get(v))) openVar(v); to(where('all')); }); },
    varflip(v){ S.evv = !(S.evv ?? S.all.get(v).value); paintAll(); $('evi').focus({preventScroll: true}); }, varuse(x){ const e = S.all.get(S.openVar), v = $('evi').value.trim(); S.evv = OFFER[e.name][1] && v ? v + ',' + x : x; paintAll(); $('evi').focus({preventScroll: true}); },
    varpick(v, b){ const e = S.all.get(v); F.menu(b, e.choices.map((x) => ({v: x, t: x || 'nothing'})), S.evv ?? e.value ?? '', (x) => { S.evv = x; paintAll(); again1('varpick', v); }); },
    varsave(n){
      const e = S.all.get(n); let v = e.type === 'flag' ? S.evv ?? !!e.value : e.type === 'choice' ? S.evv ?? e.value ?? '' : $('evi').value.trim(), bad = '', name = n;
      if(e.type === 'int' || e.type === 'num'){ if(v === '') return actions.varback(n); const read1 = number(v); if(read1 === null) bad = 'This has to be a number' + (about(n).unit ? ' of ' + (about(n).unit === '%' ? 'percent' : about(n).unit) : '') + '.'; else v = read1; }
      if(e.type === 'object' || e.type === 'list'){ S.evv = v; if(v === '') return actions.varback(n); try { v = JSON.parse(v); } catch(x){ bad = 'This isn’t valid JSON yet.'; } }
      if(e.type === 'names' || e.type === 'labels'){ S.evv = v; v = parts(v); }
      if(n.includes('<ROW>')){ const row1 = $('evk').value.trim().toUpperCase().replace(/[^A-Z0-9]+/g, '_'); if(!/^[A-Z]/.test(row1)) bad = 'Say which kind of work it is for.'; name = n.replace('<ROW>', row1); }
      if(bad){ S.evErr = bad; S.evv = $('evi').value; paintAll(); return $('evi').focus(); }
      if(typeof v !== 'object' && !S.evv) S.evv = v; S.evErr = ''; saveVar(e, {set: {[name]: v}, reset: []}, 'Saved: changed ' + name);
    },
    varback(n){ const e = S.all.get(n); if(e.source !== 'settings.json'){ if(e.source === 'default'){ openVar(''); return paintAll(); } return saveVar(e, {set: {[n]: e.default ?? ''}, reset: []}, 'Saved: put ' + n + ' back to its default'); } saveVar(e, {set: {}, reset: [n]}, 'Saved: put ' + n + ' back to its default'); },
    move(){ send('/actions/setup-import', {hash: S.old.hash, choices: {}}, 'move', () => { S.old = null; F.toast('Done. From now on this page and settings.json are the same thing.'); hooks.saved(); lists('repos'); }); },
    stays(){ const by = new Map(); for(const s of S.old.skipped){ const e = S.all.get(s.name), w = e ? e.service ? 'The service on the host sets them' : WHY[e.where] || s.why : s.why; by.set(w, [...(by.get(w) || []), s.name]); }
      question(plural(S.old.skipped.length, 'setting') + (S.old.skipped.length > 1 ? ' stay' : ' stays') + ' on the host', '', [['Close', 'pri']], '<ul class="words">' + [...by].map(([w, l]) => '<li>' + st('off') + '<span><b>' + esc(w) + '.</b> ' + l.map((n) => '<code>' + esc(n) + '</code>').join(', ') + '</span></li>').join('') + '</ul><p class="sub">They keep working from there. All of them are listed under All settings, Only on the host.</p>'); },
    undo(){ send('/actions/setup-undo', {}, 'undo', () => { F.toast('Undone.'); hooks.saved(); lists('repos'); }); },
    close(){ const shut = () => { S.open = ''; S.add = false; S.hit = ''; F.close(); render(); }; leave(shut, [S.add ? 'add' : S.tab]); }
  };
  const find1 = (a, v) => [...host.querySelectorAll('[data-a="' + a + '"]')].find((e) => e.dataset.v === v), again1 = (a, v) => find1(a, v)?.focus({preventScroll: true});

  /* ---- drawing. The panel is beside the list on a wide screen, and a sheet on every other one. */
  function drawn(){
    const add = S.open === 'add', set = S.open === 'set' && !wide.matches && VIEW[S.tab] && stored(S.tab);
    if(add) F.sheet(F.head('Add a repo') + addBody()); else if(set) F.sheet(F.head(stored(S.tab).name) + VIEW[S.tab][1]()); else { S.open = ''; F.close(); }
    paintErrs();
  }
  const F = frame(host, {draw, acts: actions, drawn}), paint = F.render;
  // frame.js keeps the focus on a button. What is typed in keeps it too, with the cursor where it was.
  function render(){
    if(!seen()) return; const f = document.activeElement, id = f?.id && (host.contains(f) || F.dialog.contains(f)) ? f.id : '', at = id && 'selectionStart' in f ? [f.selectionStart, f.selectionEnd] : null, typed = id === 'evi' || id === 'evk' || f?.matches?.('.tks input') ? f.value : null, scroll = F.dialog.scrollTop, was = F.dialog.open;
    tkBusy = true; paint(); tkBusy = false; if(was) F.dialog.scrollTop = scroll; const e = id && $(id); if(!e) return; if(typed !== null && 'value' in e) e.value = typed; e.focus({preventScroll: true}); if(at && at[0] !== null) try { e.setSelectionRange(...at); } catch(x){ /* not a text box */ }
  }
  F.render = render;

  const typing = (e) => { const t = e.target;
    if(t.id === 'evq'){ S.q = t.value; paintAll(); return; } if(t.id === 'evi'){ if(S.evErr){ S.evErr = ''; t.closest('.eve').querySelector('.err')?.remove(); } S.evv = t.value; return; } if(t.id === 'rq'){ S.rq = t.value; render(); return; } if(isTk(e)) return tkOpen(t);
    if(!t.dataset.k) return; const {k, f} = t.dataset; put(k, (d) => setIn(d, f, t.value)); if(S.errs.some((x) => x[0] === k)){ recheck(k); paintErrs(); } const b = t.closest('dialog') || host, a = b.querySelector('[data-acts="' + k + '"]'); if(a) a.innerHTML = actsIn(k); };
  const left = (e) => { const t = e.target; if(!t.dataset?.k || !t.isConnected || !val(t.dataset.k)) return; const f = t.dataset.f; if(f.startsWith('replies')) return; recheck(t.dataset.k, f); paintErrs(); };
  const enter = (e) => { if(e.key !== 'Enter' || e.isComposing || !e.target.matches('input.inp')) return; if(['evi', 'evk'].includes(e.target.id)) return actions.varsave(S.openVar); const k = e.target.dataset.k; if(k && mine(k)) saveForm(k); };
  for(const p of [host, F.dialog]){ p.addEventListener('input', typing); p.addEventListener('focusout', left); p.addEventListener('keydown', enter); }

  /* ---- the address says which tab. Old addresses still work. */
  const OLD = {workers: 'work', groups: 'work', kinds: 'work', limits: 'work'};
  const wanted = () => { const [, a = '', b = ''] = location.hash.split('/'); const t = OLD[a] || a; return [tabs().some(([x]) => x === t) ? t : S.full === false ? 'work' : 'repos', a === 'limits' || b === 'limits' ? 'limits' : 'kinds']; };
  function show1(){
    if(!seen()) return; const [t, p] = wanted(), move = () => { const other = t !== S.tab || p !== S.part; if(other && !S.hit) S.open = S.add ? S.open : ''; S.tab = t; S.part = S.full === false ? 'kinds' : p; hooks.shown(S.tab, S.tab === 'work' && S.part === 'kinds' && S.full !== null); const link = host.querySelector('.fst')?.contains(document.activeElement); render(); hit(); if(link) [...host.querySelectorAll('[role=tab][aria-selected=true],.setm .dd')].find((e) => e.offsetParent)?.focus(); };
    if((t !== S.tab || p !== S.part) && dirty().length && !S.hit){ const goal = location.hash; history.replaceState(history.state, '', where(S.tab, S.tab === 'work' ? S.part : '')); return leave(() => { location.hash = goal; }); }
    move();
  }
  function hit(){ if(!S.hit || S.full === null) return; if(S.hit.startsWith('var:')){ const e = host.querySelector('[data-ev="' + CSS.escape(S.hit.slice(4)) + '"]'); e?.scrollIntoView({block: 'center'}); $('evi')?.focus({preventScroll: true}); S.hit = ''; } else { toHit(); S.hit = ''; } }
  // changed(): what the dashboard knows may be new, it asks every few seconds. refresh(): somebody saved in another part.
  let on = false, last = ''; const known = () => JSON.stringify([hooks.modules(), hooks.access(), hooks.kinds(), hooks.models(), hooks.theme(), hooks.mark()]);
  addEventListener('hashchange', () => { if(!/^#settings(\/|$)/.test(location.hash)){ F.close(); dlg.close(); } });
  return {show(){ if(!on){ on = true; last = known(); start().then(show1); } show1(); }, changed(){ const now = known(); if(!on || now === last) return; last = now; take(); show1(); }, refresh(){ if(S.full) load(); }};
}
