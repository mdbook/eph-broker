// settings.js: the Settings page, built from its mockup (docs/screenshots). Repos, the kinds of work and their limits,
// Models, Connections, Modules, Display and All settings. Access is drawn by others, this page has the tabs above it. What a form
// means in settings.json is in settings-data.js, settings-work.js and settings-models.js, what a setting is about in settings-names.js.
//
// Every form has a draft (S.ds), so nothing is saved before Save, and a reload of the data keeps what is typed. A field
// knows its form and its name (data-fk): the draft, the mistakes and the links from All settings find it by that.
import {esc, clone, andList, plural, wide, st, btn, lnk, seg, drop, check, ask as post, frame} from './frame.js';
import {GROUPS, about} from './settings-names.js';
import {FIELDS, ISSUE, REVIEW, NEWWORK, tickOf, freeId, freeText, OWN, NEWTEXT, slug, dropWork, JOBS, PROVIDERS, WAYS, TAKEN, provOf, jobOf, infoOf, fieldsOf, fieldOf, newLink, mapped, dropLink, envOf, settingsOf, placeOf, read, write, drop as without, globs, show, same, base, words, number, windowOf} from './settings-data.js';
import {NOTHING, FRESH, slug as inLabel, called, find as modelOf, without as withoutModel, usedBy as usersOf} from './settings-models.js';

const TABS = [['repos', 'Repos'], ['work', 'Work'], ['models', 'Models'], ['links', 'Connections'], ['modules', 'Modules'], ['display', 'Display'], ['access', 'Access'], ['all', 'All settings']];
const MERGE = [['person', 'A person merges', 'The worker opens the merge request and stops there.'], ['review', 'After a passed review', 'Merges by itself when the review and the GitLab pipeline pass. Big changes and sensitive files still wait for a person.'],
  ['tests', 'When the GitLab pipeline passes', 'Doesn’t wait for the review. Without a pipeline nothing merges.']];
const TESTS = [['pytest', 'pytest', 'Python'], ['venv', 'pytest in .venv', 'Python, with the repo’s own .venv'], ['npm', 'npm test', 'JavaScript'], ['go', 'go test', 'Go'], ['repo-test', './run-tests.sh', 'The repo’s own script'], ['bash-n', 'Shell syntax check', 'bash -n on every script'],
  ['bash-n+unittest', 'Shell check and unittest', 'Scripts, plus Python unittest'], ['ansible-syntax', 'Ansible syntax check', 'Every playbook'], ['none', 'Nothing', 'Workers can’t check their work']];
const MAY = [['read', 'Read only', 'Answers in a comment and changes nothing'], ['code', 'Change code', 'Commits to a branch and opens a merge request'], ['general', 'General work', 'Commands, web and files, behind the command check']];
const TEXTS = {'code/change-proposer': 'Code changes', 'general/agent': 'General', 'mr-review/agent': 'Reviews', 'mr-review/quick': 'Small reviews'};      // names of the instructions the broker comes with
const UNSURE = 'It may have been saved, reload to check.', silent = (code) => !code || [502, 503, 504].includes(code);      // no answer, or a proxy says it like that
const GONE_MS = 60000;                  // a restart takes seconds, so after this long without an answer the page shows the command
const RESTART_COMMAND = 'sudo systemctl restart eph-broker', SECRETS_COMMAND = 'sudoedit /etc/eph-broker/eph-broker.env';     // the usual names, docs/configuration.md
const WHY = {secret: 'A secret', path: 'A file or folder on the host', run: 'A program the broker starts', net: 'How the broker itself is started', guard: 'Limits what a worker or a caller can do', sign: 'Who may sign in and do what', auto: 'Not a setting of the broker itself'};
// Two names of one list. Only one is changed here: the second, which wins, once it is there or when the service sets the first.
const TRUSTED = ['MODEL_LABEL_TRUSTED_CREATORS', 'trusted_creators'];
// Models. `host`: a model from the file SPAWN_MODELS_JSON; this page only shows how it is reached.
const TOOLS = [['cc', 'Claude Code', 'For servers that speak the Anthropic Messages API'], ['hermes', 'Hermes', 'For servers that speak the OpenAI chat API, like most local ones']], TOOLNAME = {cc: 'Claude Code', codex: 'Codex', hermes: 'Hermes'};
const VIA = [['claude', 'Claude login', 'Signed in on the host, uses your plan'], ['codex', 'Codex login', 'Signed in on the host, uses your plan'], ['own', 'Own server or API key', 'Any address that speaks a known API'], ['host', 'Set up on the host', 'In the file with the list of models']];
const EFFORT = [['', 'Default'], ['low', 'Low'], ['medium', 'Medium'], ['high', 'High'], ['xhigh', 'Extra high'], ['max', 'Max']], BY = [['all', 'Anybody'], ['some', 'Only these people'], ['none', 'Nobody']];
const LOGINS = [['claude', 'Claude'], ['codex', 'Codex']];
const PLACE = {repos: 'Repos', any: 'Repos', limits: 'Work, limits', kinds: 'Work, kinds', work: 'Work, kinds', models: 'Models', pick: 'Models', links: 'Connections', modules: 'Modules', display: 'Display'};
const LABEL = {all: 'most runs at the same time', order: 'reviews first', time: 'minutes per run', turns: 'turns per run', ctime: 'minutes per code run', cturns: 'turns per code run', first: 'collecting changes', warm: 'keeping a worker ready', hold: 'labels that hold a ticket', tries: 'failed runs', r1: 'first new try', r2: 'second new try', r3: 'third new try',
  save: 'saving commits', again: 'continuing a run', kinds: 'who may work here', aka: 'other names', test: 'how work is checked', merge: 'merging', pin: 'model for the work', rpin: 'model for reviews', find: 'finding the repo', home: 'repo for general work', deny: 'never touch',
  named: 'only when named', name: 'name', replies: 'quick replies', think: 'thinking', on: 'on', streams: 'open connections',
  about: 'what it does', go: 'start new runs', label: 'label it starts on', who: 'user it starts on', both: 'both at once', may: 'what it may do', prompt: 'instructions', text: 'what the worker should do', model: 'model', ask: 'tickets may ask for a model', cap: 'runs at once', git: 'name on its commits', mail: 'email on its commits', fixers: 'who may ask for changes', fixes: 'changes per merge request',
  small: 'model for small changes', normal: 'model for everything else', big: 'model for big changes', smallMax: 'small changes', bigMin: 'big changes', care: 'files that count as big', skip: 'files without review',
  by: 'whose tickets may ask', code: 'may change code', dflt: 'default model', full: 'use a fallback', chain: 'fallback models', claude5: 'Claude 5-hour limit', claude7: 'Claude weekly limit', codex5: 'Codex 5-hour limit', codex7: 'Codex weekly limit'};
const SLOW = {limits: ['hold'], modules: ['on', 'name', 'streams'], display: ['replies'], any: ['home']};      // counts after a restart
const RANGE = {all: [1, 1000], time: [0.01, 100000], turns: [1, 100000], ctime: [0.01, 100000], cturns: [1, 100000], first: [0, 3600], warm: [0, 3600], tries: [0, 1000], r1: [0, 1440], r2: [0, 1440], r3: [0, 1440], streams: [1, 100000], cap: [1, 1000], fixes: [0, 1000], smallMax: [1, 1000000], bigMin: [1, 1000000], port: [1, 65535],
  ctx: [1000, 10000000], claude5: [0, 100], claude7: [0, 100], codex5: [0, 100], codex7: [0, 100]};
const FILTERS = [['here', 'Change here'], ['changed', 'Not the default'], ['tab', 'On another tab'], ['host', 'Only on the host'], ['all', 'All of them']];
const sub1 = (list, v) => (list.find((x) => x[0] === v) || [])[2] || '', words1 = (list, v) => (list.find((x) => x[0] === v) || [v, v])[1];
const SEEDS = 'CODE_REPO_RUNNER_SEEDS';        // it only counts for the repos that are in it
const orList = (a) => andList(a).replace(/ and (?=[^ ]+$)/, ' or '), parts = (v) => (v || '').split(/,\s*/).filter(Boolean), clock = '<span class="rst" role="img" tabindex="0" data-tip="Counts after a restart" aria-label="Counts after a restart"></span>';
const tag = (t) => '<span class="tg">' + esc(t) + '</span>', dim = (t) => '<span class="s2">' + t + '</span>', okWord = (k, t) => '<span class="stw">' + st(k) + t + '</span>';
const cmd = (t) => '<span class="cmd"><code>' + esc(t) + '</code>' + btn('copy', 'Copy', '', t, 'aria-label="Copy ' + esc(t) + '"') + '</span>';
const loading = '<div class="card"><p class="empty">Loading the settings…</p></div>';

/* hooks: may(permission), access() whether the Access tab is there, modules() [{name, label, child, state}], models(),
   kinds() whether Work > Kinds can be drawn, reload(name) a module, theme(value) and mark(value) read or set */
export function mount(host, hooks){
  const S ={tab: 'repos', part: 'kinds', full: null, fault: '', all: new Map(), file: {}, revision: '', undo: [], texts: {}, lists: {}, noList: {}, pick: {}, ds: {}, bases: {}, errs: [], open: '', add: null, seen: {}, q: '', rq: '', at: 'here', sec: 'Repos', openVar: '', evv: undefined, evk: '', evErr: '', hit: '', busy: '', old: null, first: false, below: false, links: null, view: NOTHING, found: {}, res: null, restart: null, chk: '', chkd: null, chkl: null};
  let C = read(S.all, [], []), started = false;
  const $ = (id) => document.getElementById(id), seen = () => !!host.offsetParent;       // nothing is drawn while another view is open

  /* ---- state: what is saved, and one draft per form */
  const listOf = {repos: 'repos', work: 'work', models: 'models', links: 'links', modules: 'modules'}, adding = (t) => S.add?.t === t, maps = () => mapped(S.all).map(([id, name, p]) => ({f: 'from_' + id, id, name, p}));
  const NEW = () => adding('kind') ? {...NEWWORK, prompt: textFor(NEWWORK.may)} : adding('conn') ? {id: '', p: '', job: S.add.job, name: ''} : adding('models') ? {...FRESH, tool: S.view.signed_in.claude ? 'cc' : 'hermes'} : {id: '', forge: '', name: '', fact: {}, other: [], aka: '', kinds: ['code'], ...Object.fromEntries(maps().map((m) => [m.f, ''])), test: '', merge: 'person', pin: '', rpin: ''};
  const stored = (k) => k === 'add' ? NEW() : listOf[k] ? C[k].find((x) => x.id === S.pick[k]) || C[k][0] : C[k], typeOf = (k) => k !== 'add' ? k : {kind: 'work', conn: 'links', models: 'models'}[S.add?.t] || 'repos';
  // The general instructions for what a kind may do. Reading has none, so those are always picked by hand.
  const textFor = (may) => items('prompts').find((p) => p.own && p.may === may && TEXTS[p.name])?.name || '';
  const mine = (k) => !!S.ds[k] && !same(S.ds[k], S.bases[k]), dirty = () => Object.keys(S.ds).filter(mine), val = (k) => S.ds[k] || stored(k);
  const put = (k, fn) => { if(!S.ds[k]){ S.bases[k] = clone(stored(k)); S.ds[k] = clone(stored(k)); } fn(S.ds[k]); S.res = null; };
  const forget = (k) => { delete S.ds[k]; delete S.bases[k]; S.errs = S.errs.filter((e) => e[0] !== k); };
  const nameOf = (x) => x.name || x.id, formName = (k) => k === 'add' ? 'the new ' + {work: 'kind of work', models: 'model', links: 'connection', repos: 'repo'}[typeOf(k)] : {limits: 'the limits', any: 'the rules for all repos', pick: 'the rules for all models', display: 'the display'}[k] || nameOf(stored(k));
  const keysOf = (k, f) => settingsOf(typeOf(k), f, val(k)), held = (k, f) => keysOf(k, f).filter((n) => S.all.get(n)?.service && (n !== SEEDS || val(k).seed)), slow = (k, f) => typeOf(k) === 'work' ? k === 'add' ? ['label', 'who', 'may', 'prompt', 'text'].includes(f) : f !== 'repos' && keysOf(k, f).some((n) => !(S.all.get(n) || S.all.get(n.replace(/^.*(?=_GIT_)/, '<ROW>')) || {live: true}).live)
    : typeOf(k) === 'links' ? keysOf(k, f).some((n) => S.all.get(n)?.live === false) : (SLOW[typeOf(k)] || []).includes(f);
  const items = (n) => S.lists[n] || [], usable = () => S.full && S.file.writable && S.file.state !== 'broken';
  // The forms from what is saved now. A draft keeps the fields that were changed in it and takes the others along.
  function take(){
    const was = {}; for(const k of Object.keys(S.ds)) was[k] = S.bases[k];
    C = read(S.all, items('repos'), hooks.modules(), S.links, items('kinds'), S.view);
    for(const k of Object.keys(was)){
      const now = k === 'add' ? adding('kind') ? stored(k) : was[k] : listOf[k] ? C[k].find((x) => x.id === was[k].id) : C[k]; if(!now){ forget(k); continue; }
      for(const f of Object.keys(now)) if(same(S.ds[k][f], was[k][f])) S.ds[k][f] = clone(now[f]);
      S.bases[k] = clone(now); if(!mine(k)) forget(k);
    }
    for(const k of Object.keys(listOf)) if(!C[k].some((x) => x.id === S.pick[k])) S.pick[k] = C[k][0]?.id;
  }
  async function load(){
    const {code, data} = await post('/actions/setup');
    if(code === 200){
      Object.assign(S, {full: true, fault: '', file: data.file, revision: data.revision, undo: data.undo, texts: data.instructions || {}, links: data.connections, view: {...NOTHING, ...data.models}, all: new Map(data.settings.map((e) => [e.name, e]))});
      if(data.file.state === 'missing'){ const p = await post('/actions/setup-import'); S.old = p.code === 200 && (p.data.items.length ? p.data : null); if(p.code === 409) S.fault = p.data.error + '.'; } else S.old = null;
      take(); if(!started){ started = true; S.first = !C.repos.length; } await askRestart();
    } else if([401, 403, 404].includes(code)){ S.full = false; take(); } else S.fault = data.error;
    render();
  }
  // How a restart would go, or goes. Asked again while the bar is there: quickly while one waits, for its end is the point.
  let next = 0;
  async function askRestart(){
    const {code, data} = await post('/actions/setup-restart'), was = S.restart; S.restart = code === 200 ? data : was?.going ? {...was, leaving: true, quiet: was.quiet || Date.now()} : null;
    if(S.restart?.quiet) S.restart.gone = Date.now() - S.restart.quiet > GONE_MS;
    clearTimeout(next); if(S.restart && (S.restart.going || waiting().length)) next = setTimeout(async () => { const before = JSON.stringify(S.restart); await askRestart(); if(JSON.stringify(S.restart) !== before) render(); }, S.restart.going ? 2000 : 10000);
    if(code === 200 && was && was.boot !== data.boot){ await start(); if(was.going) F.toast('Restarted. All changes count now.'); }
  }
  // A list that can't be read, alone or with all others, stays as it was before: a kind of work can be in no other place, and
  // its draft would go with it. Not with `more`, which asks about one thing: the answer about another one would be wrong there.
  async function lists(names, more = ''){
    const {code, data} = await post('/actions/setup-lists?lists=' + names + more);
    for(const n of names.split(',')){ const l = code === 200 ? data.lists[n] : {error: data.error.replace(/\.$/, '')}; S.lists[n] = l.items || (more ? undefined : S.lists[n]); S.noList[n] = l.error || ''; }
    take(); render();
  }
  async function start(){ await load(); if(S.full) for(const l of ['kinds,prompts', 'repos', 'groups,account', 'hosts', 'labels,people']) lists(l); }

  /* ---- saving. Checking takes some seconds, so the button says so. */
  async function send(path, body, busy, then){
    if(S.busy) return; S.busy = busy; S.fault = ''; render();
    const {code, data} = await post(path, {revision: S.revision, ...body}); S.busy = '';
    if(code === 200){ await load(); then(data); render(); return; }
    if(code === 400 && data.errors) return refused(data.errors, busy);
    if(code === 409 && 'revision' in data){ await load(); F.toast((data.last ? data.last.who + ' saved' : 'Somebody changed the file') + ' in the meantime. Your changes are still here, look at them and save again.'); return; }
    S.fault = silent(code) ? UNSURE : data.error.replace(/^./, (c) => c.toUpperCase()).replace(/\.?$/, '.'); render(); $('set-fault')?.scrollIntoView({block: 'center'});
  }
  const sentence = (why) => (/^(must|has|is|can|needs|decides)/.test(why) ? 'This ' + why : why.replace(/^./, (c) => c.toUpperCase())).replace(/\.?$/, '.');
  // The broker names settings, the page shows the mistake at the field that changes it.
  function refused(errors, k){
    const t = typeOf(k), names1 = t === 'links' ? ['p', ...fieldsOf(val(k)).map((d) => d.f)] : FIELDS[t] && [...Object.keys(FIELDS[t]), ...(t === 'repos' ? maps().map((m) => m.f) : [])];
    const left = []; for(const [n, said] of Object.entries(errors)){ const why = n === 'models' ? said.replace(/^models: [^:]+: /, '') : said;
      const f = n === 'models' && /still in use/.test(why) ? 'on' : n !== 'trackers' && names1 && (t === 'work' && workField(n, String(why)) || names1.find((x) => keysOf(k, x).includes(n)));
      if(f && fieldEl(k, f)) S.errs = S.errs.filter((e) => e[0] !== k || e[1] !== f).concat([[k, f, sentence(why)]]); else if(n === S.openVar) S.evErr = sentence(why); else left.push((n === 'settings' ? '' : n + ' ') + why); }
    if(left.length) S.fault = 'Nothing was saved: ' + left.join('; ') + '.';
    render(); if(left.length) $('set-fault')?.scrollIntoView({block: 'center'}); else toErr();
  }
  // `routes` and `rows` hold many fields each, so the words of the reason tell which one it is about.
  const workField = (n, why) => n === 'text' ? n : (n === 'routes' ? [['label', /match|label|assignee/], ['prompt', /prompt/], ['repos', /repo|ALLOWLIST/], ['may', /capability/], ['model', /model/], ['name', /\bid\b/]] : n === 'rows' ? [['name', /name/], ['about', /about/], ['turns', /max_turns/], ['time', /wall_clock/], ['model', /model|backend|harness/]] : []).find((x) => x[1].test(why))?.[0];
  // The broker can leave right after a start, even before its answer is out. So the page keeps what it knows before it asks again.
  // `was` is what the button showed. Its boot stays, so askRestart sees that the broker came back.
  async function setRestart(what, was){
    const {code, data} = await post('/actions/setup-restart', {do: what});
    if(what === 'start' && (code === 200 || silent(code))){ was = S.restart || was; S.restart = silent(code) ? {...was, going: true, leaving: true, quiet: Date.now()} : {...data, boot: was.boot}; }
    else if(code !== 200) F.toast('That did not work: ' + String(data.error || 'the broker does not answer') + '.');
    await askRestart(); render(); find1(S.restart?.going ? 'nogo' : 'restart', '')?.focus({preventScroll: true});
  }
  const waits = (names) => names.length ? '. It counts after a restart.' : '.';
  const saveAll = (l, then) => l.length ? saveForm(l[0], () => saveAll(l.slice(1), then)) : then();
  function saveForm(k, then = () => {}){
    const t = typeOf(k); let v = k === 'add' && t === 'work' ? {...val(k), id: freeId(val(k).name, C.work, items('kinds'))} : k === 'add' && t === 'models' ? {...val(k), nick: val(k).nick.trim() || val(k).real.trim()} : val(k); const bad = problems(k, v); S.errs = S.errs.filter((e) => e[0] !== k).concat(bad); if(bad.length){ render(); toErr(); return; }
    const texts = {}; if(t === 'work' && v.prompt === NEWTEXT){ v = {...v, prompt: freeText(v.id, items('prompts'))}; texts[v.prompt] = {text: v.text, may: v.base}; }
    if(k === 'add' && t === 'links') v.id = idFor(v);
    const {set, reset} = write(t, v, k === 'add' ? null : S.bases[k], S.all, C, S.view), what = formName(k), name = ((t === 'models' ? v.nick : v.name) || '').trim();
    if(!Object.keys(set).length && !reset.length && k !== 'add'){ forget(k); render(); return then(); }
    send('/actions/setup', {set, reset, ...(Object.keys(texts).length && {texts})}, k, (d) => { forget(k); S.res = null; if(S.lists.prompts) S.lists.prompts = [...S.lists.prompts, ...Object.entries(texts).map(([name1, x]) => ({name: name1, may: x.may, state: 'new', own: true, text: x.text}))]; if(t === 'models') S.pick.models = name; if(k === 'add'){ if(t !== 'models') S.pick[t] = v.id; S.add = null; S.open = ''; F.close(); scrollTo(0, 0); if(t === 'links' && !wide.matches) S.open = 'set'; }
      for(const l of t === 'work' ? ['kinds,prompts'] : ['models', 'pick'].includes(t) ? ['kinds'] : t === 'repos' && k === 'add' ? ['repos'] : t === 'links' && jobOf(v).id === 'code' ? ['repos', 'groups,account', 'hosts'] : []) lists(l);
      F.toast('Saved: ' + (k !== 'add' ? 'changed ' + what : {work: 'made the kind of work ', models: 'added the model ', links: 'added the connection ', repos: 'added the repo '}[t] + name) + (t === 'work' && (Object.keys(texts).length || unsigned(v)) ? '. It waits for your signature.' : waits(d.restart || [])), true); hooks.saved(); then(); });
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
  const text = (k, f, label, o = {}) => field(label, o.area ? '<textarea class="inp" placeholder="' + esc(o.ph || '') + '" rows="' + o.area + '" id="' + fid(k, f) + '" data-k="' + k + '" data-f="' + f + '" spellcheck="false"' + off(k, f) + '>' + esc(val(k)[f]) + '</textarea>' : '<span class="unit">' + box(k, f, o) + (o.unit ? '<span>' + o.unit + '</span>' : '') + '</span>', {hint: o.hint, id: fid(k, f), fk: [k, f]});
  const lock = (html, k, f) => off(k, f) ? html.replace('<button', '<button disabled') : html;
  const pickOne = (k, f, label, o = {}) => field(label, lock(drop('setpick', o.shown || words1(optionsOf(k, f), val(k)[f]), k + '|' + f, label), k, f), {hint: o.hint, fk: [k, f]});
  const flip = (k, f, label, sub = '') => { sub = serviceNote(k, f) || sub; return '<label class="ckl"' + fk(k, f) + '>' + check('setflip', k + '|' + f, val(k)[f], label, !!off(k, f)) + '<span>' + label + (slow(k, f) ? clock : '') + (sub ? ' <span class="sub">' + sub + '</span>' : '') + '</span></label>'; };
  const line = (label, sub, ctl, key, cls = '') => { sub = key && serviceNote(...key) || sub; return '<div class="ln ' + cls + '"' + (key ? fk(...key) : '') + '><div><b>' + label + (key && slow(...key) ? clock : '') + '</b>' + (sub ? '<span class="sub">' + sub + '</span>' : '') + '</div>' + ctl + '</div>'; };
  const num = (k, f, label, unit, ph = '') => '<span class="unit">' + box(k, f, {label, num: 1, ph}) + '<span>' + unit + '</span></span>';
  const onoff = (k, f, label) => '<button type="button" class="sw go" role="switch" aria-label="' + esc(label) + '" aria-checked="' + !!val(k)[f] + '" data-a="setflip" data-v="' + k + '|' + f + '"' + off(k, f) + '></button>';
  const group = (body, head) => body ? '<div class="rule">' + (head ? '<h5>' + head + '</h5>' : '') + body + '</div>' : '';
  const side = (kind, name, sub, body) => '<div class="side ac"><span class="ref">' + kind + '</span><h3>' + esc(name) + '</h3>' + (sub ? '<p class="sub">' + sub + '</p>' : '') + body + '</div>';
  const formCard = (secs, foot) => '<div class="card fc">' + secs.map(([h, about1, ls]) => '<section><div class="sh"><h3>' + h + '</h3>' + (about1 ? '<p class="sub">' + about1 + '</p>' : '') + '</div><div class="sl">' + ls.join('') + '</div></section>').join('') + (foot ? '<div class="side">' + foot + '</div>' : '') + '</div>';
  const actsX = {}, late = (k) => k !== 'add' && mine(k) && (k === 'repos' && (!!val(k).seed && !val(k).test || C.work.some((w) => !w.built && val(k).kinds.includes(w.id) !== S.bases[k].kinds.includes(w.id))) || Object.keys(val(k)).some((f) => slow(k, f) && !same(val(k)[f], S.bases[k][f])));
  const acts = (k, x = '') => { actsX[k] = x; return '<div class="acts" data-acts="' + k + '">' + actsIn(k) + '</div>'; };
  const saver = (k, label, on) => btn('setsave', S.busy === k ? '<span class="spin"></span>Checking…' : label, 'pri', k, on && !S.busy && usable() ? '' : 'disabled');
  const actsIn = (k) => (willWait(k) ? '<p class="sub lt">' + st('ask') + 'From this save on it waits, and starts again once you signed the text. New tickets stay in the queue.</p>' : late(k) ? '<p class="sub lt">' + clock + 'This counts after a restart.</p>' : '') + saver(k, 'Save', mine(k)) + actsX[k] + (mine(k) && S.busy !== k ? btn('setback', 'Undo changes', '', k) : '');
  const note = (k, head, body, x = '') => '<div class="note ' + {fail: 'bad', ask: 'wait', wait: 'wait', off: 'calm'}[k] + '">' + (k === 'wait' ? '<span class="rst"></span>' : st(k)) + '<div><b>' + head + '</b><span>' + body + '</span>' + x + '</div></div>';
  const inSheet = () => S.open === 'add' || S.open === 'check' || S.open === 'set' && !wide.matches, sheetNote = () => S.fault ? '<div class="side">' + badNote() + '</div>' : '';
  const badNote = () => S.fault ? '<div id="set-fault" role="alert">' + note('fail', S.full === null ? 'The settings did not load' : S.fault === UNSURE ? 'No answer came back' : 'That did not work', esc(S.fault), S.full === null ? btn('again', 'Try again') : '') + '</div>' : '';

  /* ---- what the dropdowns offer. A list that isn't there leaves what can be typed. */
  const models = (first) => { const l = S.view.saved ? C.models.filter((m) => m.on).map((m) => m.id) : hooks.models(), have = [...new Set([...l, ...C.repos.flatMap((r) => [r.pin, r.rpin]), ...C.work.flatMap((w) => [w.model, w.small, w.normal, w.big])].filter(Boolean))]; return [first, ...have.map((m) => [m, m, l.includes(m) ? '' : 'Not in the list of models'])]; };
  const usual = () => { const d = String(S.all.get('CODE_TEST_RUNNER')?.value || 'pytest'); return ['', 'The usual one', 'npm test with a package.json, else ' + words1(TESTS, d)]; };
  const mayOf = (w) => MAY.some((m) => m[0] === w.may) ? MAY : [...MAY, [w.may, w.may, 'From this site']];
  // Instructions, under what they were written for. Of the built-in ones only what a kind of your own may use. Those from this page are called like the kind that has them.
  const promptOf = (w) => items('prompts').find((p) => p.name === w.prompt), unsigned = (w) => { const p = promptOf(w); return !!p && p.state !== 'ok'; };
  const promptName = (id) => TEXTS[id] || id.startsWith(OWN) && C.work.find((w) => w.prompt === id)?.name || id, promptsFor = () => { const l = items('prompts').filter((p) => p.own), head = (t, some) => some.length ? [{head: t}, ...some.map((p) => [p.name, promptName(p.name), [promptName(p.name) !== p.name && p.name, p.state !== 'ok' && 'not signed yet'].filter(Boolean).join(', ').replace(/^n/, 'N')])] : []; return [...MAY.flatMap(([m, t]) => head('Written for ' + t, l.filter((p) => p.may === m))), ...head('Others', l.filter((p) => !MAY.some((m) => m[0] === p.may))), ...(S.texts.write ? [{head: 'None of these'}, [NEWTEXT, 'Write new ones', 'They need your signature']] : [])]; };
  const dflt = (now) => ['', 'The default model', now ? now + ' today' : ''];
  const optionsOf = (k, f) => ({may: mayOf(val(k)), prompt: promptsFor(), model: val(k)?.id === REVIEW ? models(['', 'Depends on the change', 'Small, normal and big changes have their own']) : models(dflt(val(k)?.usual)), small: models(dflt()), normal: models(dflt()), big: models(dflt()), merge: MERGE, test: [usual(), ...TESTS], home: [['', 'No repo', ''], ...C.repos.filter((r) => r.kinds.includes('general') || r.id === val('any').home).map((r) => [r.id, r.name, r.forge]), ...(val('any').home && !C.repos.some((r) => r.id === val('any').home) ? [[val('any').home, base(val('any').home), val('any').home]] : [])],
    pin: models(['', 'Same as the kind of work', '']), rpin: models(['', 'Depends on the change', 'Small, normal and big changes have their own']),
    via: S.full ? viaList() : [], tool: TOOLS, effort: EFFORT, by: BY, dflt: [...(val(k)?.dflt ? [] : [['', 'Pick a model']]), ...C.models.filter((m) => m.on || m.id === val(k)?.dflt).map((m) => [m.id, m.id, words1(VIA, m.via)])],
    p: typeOf(k) === 'links' ? PROVIDERS().filter((p) => p.job === jobOf(val(k)).id).map((p) => [p.id, p.name, p.about || '', p.off]) : []}[f]);
  const allRepos = () => items('repos').filter((r) => r.path);
  const names = (n) => items(n).map((x) => [x.name, x.name, x.about || '']), gitName = (k, f) => { const w = val(k), n = f === 'git' ? 'NAME' : 'EMAIL', from = w.id === ISSUE && S.all.get('CODE_GIT_' + n); return from?.value || 'eph-' + (w.id === ISSUE ? 'code' : w.id.replace(/[^a-z0-9]+/g, '-')) + (f === 'git' ? '' : '@noreply.invalid'); };
  const PICK = {label: {none: () => 'No label', make: 'New label', list: 'labels'}, who: {none: () => 'Nobody', make: 'Use', list: 'people'}, git: {none: gitName, make: 'Use'}, mail: {none: gitName, make: 'Use'}};
  // One name out of a list, or typed. A provider says for its own fields what is offered (settings_links.py).
  const pickOf = (k, f) => { const d = typeOf(k) === 'links' && fieldOf(val(k), f); return d ? {none: () => d.none || 'Pick one', make: 'Use', list: d.offer, own: 1} : PICK[f]; };
  const combo = (k, f, label, o = {}) => { const v = val(k), guessed = adding('kind') && k === 'add' && f === 'label' && !v.own; return field(label, lock(drop('combo', v[f] || pickOf(k, f).none(k, f), k + '|' + f, label, v[f] && !guessed ? '' : 'un'), k, f), {hint: o.hint, fk: [k, f]}); };
  const patterns = {none: 'None of your own', add: 'Add files', src: () => []};
  const LIST = {repos: {none: 'No repo', add: 'Add a repo', src: () => C.repos.map((r) => [r.id, r.name, r.forge])}, fixers: {none: 'Nobody, so it is off', add: 'Add a person', src: () => []}, care: patterns, skip: patterns, aka: {none: 'None', add: 'Add a name', src: () => []}, hold: {none: 'None', add: 'Add a label', src: () => names('labels')}, deny: {none: 'None', add: 'Add repos', src: () => groupsOf()}, named: {none: 'None', add: 'Add repos', src: () => groupsOf()},
    who: {none: 'Nobody yet', add: 'Add a person', src: () => people()}, chain: {none: 'None', add: 'Add a model', order: 1, only: 1, src: () => C.models.filter((m) => m.on).map((m) => [m.id, m.id, words1(VIA, m.via)])}};
  // What a list offers. `only`: nothing else can be in it. A provider says it for its own fields.
  const listFor = (k, f) => { const m = f.startsWith('from_') && maps().find((x) => x.f === f)?.p.maps, d = m || typeOf(k) === 'links' && fieldOf(val(k), f); return !d ? LIST[f] : {none: d.none || 'None', add: d.add, order: d.order, only: !!d.opts, src: () => d.opts || (d.offer === 'repos' ? allRepos().map((r) => [r.path]) : d.offer ? items(d.offer).map((x) => [x.name]) : [])}; };
  const nameIn = (k, f, x) => (listFor(k, f).src().find((o) => o[0] === x) || [])[1] || x;
  const groupsOf = () => [...[...new Set(allRepos().map((r) => r.path.split('/')[0]))].map((g) => [g + '/*', g + '/*', plural(allRepos().filter((r) => globs(g + '/*', r.path)).length, 'repo')]), ...allRepos().map((r) => [r.path, r.path, r.about || ''])];

  /* ---- one box for a list: every entry a chip */
  const chips = (k, f, label) => { const id = k + '|' + f, c = listFor(k, f), have = parts(val(k)[f]), no = off(k, f);
    const at = (i) => c.order && have.length > 1 ? ', number ' + (i + 1) + ' of ' + have.length + '. Alt and an arrow key move it' : '';
    return '<div class="tks" data-tk="' + id + '">' + have.map((x, i) => { const t = nameIn(k, f, x); return '<span class="tk"' + (c.order && !no ? ' draggable="true" data-n="' + i + '"' : '') + '>' + (at(i) ? '<i>' + (i + 1) + '</i>' : '') + '<span>' + esc(t) + '</span><button type="button" data-a="tkx" data-v="' + esc(id + '|' + x) + '" aria-label="Remove ' + esc(t) + at(i) + '"' + no + '></button></span>'; }).join('')
      + '<input id="' + fid(k, f) + '" role="combobox" aria-expanded="false" aria-autocomplete="list" aria-controls="sug" aria-label="' + esc(label) + '" placeholder="' + (have.length ? c.add : c.none + '. ' + c.add) + '" autocomplete="off" autocapitalize="off" spellcheck="false"' + no + '></div>'; };
  const tokens = (k, f, label, o = {}) => field(label, chips(k, f, label), {hint: o.hint, id: fid(k, f), fk: [k, f]});
  const sug = document.createElement('div'); sug.id = 'sug'; sug.className = 'pop fr'; sug.hidden = true; sug.setAttribute('role', 'listbox'); sug.setAttribute('aria-label', 'Suggestions'); document.body.append(sug);
  let tkBusy = false; const tkBox = (id) => document.querySelector('[data-tk="' + id + '"]'), tkHave = (id) => { const [k, f] = id.split('|'); return parts(val(k)[f]); };
  function tkSet(id, l){ const [k, f] = id.split('|'); tkBusy = true; const typed = tkBox(id)?.querySelector('input'); if(typed) typed.value = ''; put(k, (d) => { d[f] = l.join(', '); }); recheck(k); render(); tkBusy = false; const i = tkBox(id)?.querySelector('input'); if(i){ i.focus(); tkOpen(i); } }
  const tkAdd = (id, x) => { const have = tkHave(id), v = x.replace(/,/g, ' ').trim(); tkSet(id, v && !have.includes(v) ? [...have, v] : have); };
  function tkOpen(i){
    const b = i.closest('.tks'), id = b.dataset.tk, have = tkHave(id), c = listFor(...id.split('|')), src = c.src(), q = i.value.trim(), low = q.toLowerCase();
    const all = src.filter((o) => !have.includes(o[0])), hit = all.filter((o) => (o[1] || o[0]).toLowerCase().includes(low)).slice(0, 50), list = [...hit.map((o) => [o[0], esc(o[1] || o[0]), o[2]]), ...(q && !c.only && !have.includes(q) && !all.some((o) => o[0] === q) ? [[q, 'Add “' + esc(q) + '”']] : [])];
    sug.innerHTML = list.map((o, n) => '<button type="button" tabindex="-1" role="option" id="sug-' + n + '" aria-selected="false" data-add1="' + esc(o[0]) + '"><span><b>' + o[1] + '</b>' + (o[2] ? '<small>' + esc(o[2]) + '</small>' : '') + '</span></button>').join('')
      || (q && have.includes(q) ? '<p>' + esc(q) + ' is in the list already.</p>' : q && c.only ? '<p>Nothing is called that.</p>' : src.length ? '<p>All of them are in the list.</p>' : '<p>Type a name and press Enter.</p>');
    (b.closest('dialog') || document.body).append(sug); sug.hidden = false; i.setAttribute('aria-expanded', 'true');
    const r = b.getBoundingClientRect(); sug.style.minWidth = sug.style.maxWidth = r.width + 'px'; const h = sug.offsetHeight;
    sug.style.left = r.left + 'px'; sug.style.top = (r.bottom + 4 + h > innerHeight - 8 && r.top - h - 4 > 8 ? r.top - h - 4 : r.bottom + 4) + 'px'; if(q && list.length) tkMark(i, 0); else i.removeAttribute('aria-activedescendant');
  }
  function tkMark(i, n){ const o = [...sug.querySelectorAll('[role=option]')]; if(!o.length) return; n = (n + o.length) % o.length; o.forEach((b, x) => { b.classList.toggle('at', x === n); b.setAttribute('aria-selected', x === n); }); i.setAttribute('aria-activedescendant', o[n].id); o[n].scrollIntoView({block: 'nearest'}); }
  const tkShut = () => { sug.hidden = true; document.querySelectorAll('.tks input[aria-expanded=true]').forEach((i) => i.setAttribute('aria-expanded', 'false')); }, isTk = (e) => e.target.matches?.('.tks input');
  document.addEventListener('focusin', (e) => { if(isTk(e)) tkOpen(e.target); else if(!sug.contains(e.target)) tkShut(); });
  document.addEventListener('focusout', (e) => { if(tkBusy || !isTk(e) || !e.target.isConnected) return; tkShut(); const i = e.target, id = i.closest('.tks').dataset.tk, v = i.value.trim(); if(v && !tkHave(id).includes(v)){ const [k, f] = id.split('|'); i.value = ''; if(listFor(k, f).only) return; put(k, (d) => { d[f] = [...tkHave(id), v].join(', '); }); recheck(k); setTimeout(render, e.relatedTarget ? 250 : 0); } });
  document.addEventListener('click', (e) => { const b = e.target.closest('.tks'); if(b && !e.target.closest('button')){ const i = b.querySelector('input'); if(document.activeElement !== i) i.focus(); else if(sug.hidden) tkOpen(i); } });
  sug.addEventListener('mousedown', (e) => e.preventDefault());
  sug.addEventListener('click', (e) => { const b = e.target.closest('[data-add1]'), i = document.activeElement; if(b && i.matches('.tks input')) tkAdd(i.closest('.tks').dataset.tk, b.dataset.add1); });
  document.addEventListener('keydown', (e) => { if(!isTk(e) || e.isComposing) return; const i = e.target, id = i.closest('.tks').dataset.tk, at1 = sug.hidden ? null : sug.querySelector('.at'), o = [...sug.querySelectorAll('[role=option]')];
    if(e.key === 'ArrowDown' || e.key === 'ArrowUp'){ e.preventDefault(); if(sug.hidden) return tkOpen(i); tkMark(i, at1 ? o.indexOf(at1) + (e.key === 'ArrowDown' ? 1 : -1) : e.key === 'ArrowDown' ? 0 : -1); }
    else if(e.key === 'Enter' || (e.key === ',' && i.value.trim())){ e.preventDefault(); e.stopPropagation(); if(at1) tkAdd(id, at1.dataset.add1); else if(i.value.trim() && !listFor(...id.split('|')).only) tkAdd(id, i.value); }
    else if(e.key === 'Backspace' && !i.value && tkHave(id).length){ e.preventDefault(); tkSet(id, tkHave(id).slice(0, -1)); }
    else if(e.key === 'Escape' && !sug.hidden){ e.preventDefault(); e.stopPropagation(); tkShut(); } }, true);
  /* where the order counts: drag a chip onto another one, or Alt and an arrow key on its button */
  let tkFrom = null; const tkOver = (e) => tkFrom && e.target.closest?.('[data-tk="' + tkFrom.id + '"]'), tkMove = (id, from, at) => { const l = tkHave(id), [x] = l.splice(from, 1); l.splice(at, 0, x); return l; };
  document.addEventListener('dragstart', (e) => { const t = e.target.closest?.('.tk[draggable]'); if(t){ tkFrom = {id: t.closest('.tks').dataset.tk, n: +t.dataset.n}; e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', t.textContent); } });
  document.addEventListener('dragover', (e) => { if(tkOver(e)) e.preventDefault(); });
  document.addEventListener('drop', (e) => { if(!tkOver(e)) return; e.preventDefault(); const t = e.target.closest('.tk'); tkSet(tkFrom.id, tkMove(tkFrom.id, tkFrom.n, t ? +t.dataset.n : tkHave(tkFrom.id).length)); tkFrom = null; });
  document.addEventListener('dragend', () => { tkFrom = null; });
  document.addEventListener('keydown', (e) => { const t = e.altKey && /^Arrow(Left|Up|Right|Down)$/.test(e.key) && e.target.closest?.('.tk[draggable] button')?.closest('.tk'); if(!t) return; e.preventDefault();
    const id = t.closest('.tks').dataset.tk, [k, f] = id.split('|'), n = +t.dataset.n, at = n + (/Left|Up/.test(e.key) ? -1 : 1); if(at < 0 || at >= tkHave(id).length) return; put(k, (d) => { d[f] = tkMove(id, n, at).join(', '); }); render(); });

  /* ---- tables */
  const table = (cls, heads, rows, foot, empty) => '<div class="card"><table class="tbl whot ' + cls + '"><thead><tr>' + heads.map((h) => '<th>' + h + '</th>').join('') + '</tr></thead><tbody>' + rows.join('') + '</tbody></table>' + (rows.length ? '' : '<div class="none"><b>' + empty[0] + '</b><p class="sub">' + empty[1] + '</p></div>') + (foot && rows.length ? '<div class="tfoot">' + foot + '</div>' : '') + '</div>';
  const row = (id, cells, last) => { const on = stored(S.tab)?.id === id && (wide.matches || S.open);     // the last column has no heading on a phone, so it brings its own word
    return '<tr class="pick' + (on ? ' sel' : '') + '" data-a="setsel" data-v="' + esc(id) + '"><td><button type="button" class="nm" data-a="setsel" data-v="' + esc(id) + '"' + (on ? ' aria-current="true"' : '') + '>' + cells[0] + '</button><span class="s2">' + cells[1] + '</span></td>' + cells.slice(2).map((c, i, all) => '<td class="' + (i === 0 ? 'm-end' : 'm-sub') + '"' + (last && i === all.length - 1 ? ' data-l="' + last + ' "' : '') + '>' + c + '</td>').join('') + '</tr>'; };

  /* ---- Repos */
  const ago = (ts) => { const s = Date.now() / 1000 - ts; return s < 90 ? 'Just now' : s < 3570 ? Math.round(s / 60) + ' min ago' : s < 129600 ? plural(Math.round(s / 3600), 'hour') + ' ago' : plural(Math.round(s / 86400), 'day') + ' ago'; };
  const used = (r) => r.fact.used ? ago(r.fact.used) : r.fact.unsure ? 'Not known' : !S.lists.repos ? '' : S.all.get('BROKER_STREAM_ENABLED')?.value ? 'Not yet' : 'Not kept';
  const forgeOf = (r) => esc(r.forge || (S.lists.repos ? r.id : '…')), hosted = (r) => { const h = (/^(?:https?:\/\/|[^/@]+@)([^/:]+)/.exec(r.fact.url || '') || [])[1], g = String(S.all.get('GITLAB_WEB_URL')?.value || ''); return !h ? '' : g.includes('//' + h) || h.includes('gitlab') ? ' on GitLab' : ' on ' + esc(h); };
  const mergeOn = () => { const a = S.all.get('CD_MR_AUTHOR'); return !!a?.value; };
  const reposTable = () => '<div class="stack">' + table('t-repos', ['Repo', 'Merging', 'Used for', 'Last used'], C.repos.map((r) => row(r.id, [esc(r.name), forgeOf(r), words1(MERGE, r.merge), esc(r.kinds.length ? andList(r.kinds.map((x) => kindName(x))) : 'Nothing yet'), dim(used(r))], 'Last used')), '<span>' + (C.any.find ? 'Workers can also touch every other repo that they find from a ticket, unless you keep it out below.' : 'Workers can only touch the repos in this list.') + (C.work.some((w) => w.narrowed || !w.built) ? ' A kind that isn’t ticked on every repo works only where it is ticked.' : '') + '</span>',
    ['No repos yet', 'Workers can’t change any code until you add one.']) + (C.repos.length ? anyForm() : '') + '</div>';
  function anyForm(){
    const k = 'any', v = val(k), l = (f, a, b, c) => line(a, b, c, [k, f]), home = 'General work without a repo goes to';
    return formCard([['Finding the repo', 'How a ticket says where to work', [l('find', 'Find the repo from the words in a ticket', v.find ? 'Its name, or one of the other names you gave it' : 'Off: a ticket has to name it, like <code>repo:' + esc(C.repos[0].name) + '</code>', onoff(k, 'find', 'Find the repo from the words in a ticket')),
      l('home', home, 'When a ticket names none', lock(drop('setpick', words1(optionsOf(k, 'home'), v.home), k + '|home', home, v.home ? '' : 'un'), k, 'home'))]],
      ['Keep out', 'Counts for every worker', [l('deny', 'Never touch', 'Not even when a ticket names it. A * stands for anything.', chips(k, 'deny', 'Never touch')), l('named', 'Only when a ticket names it', 'Never found from the words in a ticket', chips(k, 'named', 'Only when a ticket names it'))]]], acts(k));
  }
  // Whoever can be ticked on a repo. Reviews go wherever a merge request is, and a kind with a folder of its own stays there.
  const able = () => C.work.filter((w) => w.id !== REVIEW && !w.folder && !w.site), kindName = (tick) => C.work.find((w) => tickOf(w.id) === tick)?.name || tick, placeSetting = (w) => w.id === ISSUE ? 'ISSUE_REPO_MAP' : !w.built ? 'routes' : w.base === 'code' ? 'CODE_REPO_ALLOWLIST' : 'GENERAL_REPO_ALLOWLIST';
  const tick = (d, x) => { d.kinds = able().map((w) => tickOf(w.id)).filter((y) => y === x ? !d.kinds.includes(y) : d.kinds.includes(y)); const f = homeMap(); if(x === 'issues' && f && d.kinds.includes(x) && !maps().some((m) => d[m.f])) d[f] = d.forge; };
  // Comments on merge requests all run as Code changes (routing.py), so a repo that only another kind may use refuses them.
  const opensMr = (w) => w.id !== 'code' && w.id !== REVIEW && ['code', 'general'].includes(w.base), codeName = () => esc(kindName('code'));
  const noComments = (r) => able().some((w) => opensMr(w) && r.kinds.includes(tickOf(w.id))) && !r.kinds.includes('code') ? ' <span class="warn">Comments on a merge request always go to ' + codeName() + ', also when another kind opened it. It is not ticked, so such a comment starts no run here.</span>' : '';
  const whoWorks = (k) => { const r = val(k); return field('Who may work here', '<div class="ticks"><div class="tkg">' + able().map((w) => '<label class="ckl' + (w.name.length > 18 ? ' wd' : '') + '">' + check('repokind', k + '|' + tickOf(w.id), r.kinds.includes(tickOf(w.id)), w.name, !usable() || !!S.all.get(placeSetting(w))?.service) + '<span>' + esc(w.name) + '</span></label>').join('') + '</div></div>',
    {fk: [k, 'kinds'], hint: r.kinds.length ? 'Reviews also read it, whenever a worker opens a merge request.' + noComments(r) : '<span class="warn">Nothing is ticked, so no worker will touch it.</span>'}); };
  const merging = (k) => { const r = val(k), auto = r.merge !== 'person'; return !r.forge && S.lists.repos ? field('Merging', '<p class="ro">A person merges</p>', {fk: [k, 'merge'], hint: 'The broker can’t tell which project this is on GitLab. The folder needs a remote called origin.'})
    : pickOne(k, 'merge', 'Merging', {hint: sub1(MERGE, r.merge) + (auto && r.fact.here && !r.fact.pipeline ? ' <span class="warn">This repo has no pipeline yet, so everything waits.</span>' : '') + (auto && !mergeOn() ? ' <span class="warn">Nothing merges by itself until you pick the account that opens merge requests. ' + lnk('jump', 'Pick it', placeOf('CD_MR_AUTHOR')) + '</span>' : '')}); };
  const issues = (k) => maps().map((m, i, all) => { const l = linkBy(m.id), more = i === all.length - 1 ? ' ' + lnk('add', 'Connect another one', 'conn tickets') : '';
    return tokens(k, m.f, mapLabel(m), {hint: (!l ? esc(m.name) + (i < all.length - 1 ? ' is not connected yet. ' + lnk('add', 'Connect it', 'conn tickets') : ' is not connected yet.') : missing(l).length || nobody(l) ? esc(l.name) + ' is not finished yet. ' + lnk('jump', 'Finish it', 'links|' + l.id + '|') : asksWho(l) ? 'Only the ones of the people in ' + lnk('jump', 'this list', 'links|' + l.id + '|authors') + ' start work.' : '') + more}); }).join('');
  function reposPanel(){
    const k = 'repos', r = val(k); if(!r) return ''; const branch = r.fact.branch;
    return side('Repo', r.name, forgeOf(r) + hosted(r) + (branch ? ', merges into ' + esc(branch) : ''), (S.lists.repos && !r.fact.here ? note('fail', 'There is no copy of it on the host', 'Workers start from a copy in ' + esc(r.id) + '. Until it is there, no run in this repo can start.') : '')
      + group(whoWorks(k) + tokens(k, 'aka', 'Also called in tickets', {hint: C.any.find ? 'Other words people use for it, like “the plant site”.' : 'Workers don’t guess the repo, so a ticket needs the line <code>repo:' + esc(r.name) + '</code>. ' + lnk('jump', 'Let them find it', 'any||find')}) + (r.kinds.includes('issues') ? issues(k) : ''))
      + group(pickOne(k, 'test', 'Workers check their work with', {hint: r.test === 'none' ? '<span class="warn">Workers can’t check their own work here.</span>' : 'Something else? Put it in a run-tests.sh in the repo.'}) + merging(k))
      + group(pickOne(k, 'pin', 'Model for the work') + pickOne(k, 'rpin', 'Model for reviews') + (r.pin || r.rpin ? '<p class="sub hint">A model picked here is always used, also when a ticket asks for another one. It never switches to a fallback.</p>' : '')
        + (r.other.length ? '<p class="sub hint"><span class="warn">The pattern ' + andList(r.other.map(tag)) + ' in repo_model_pins also picks a model for this repo. With two different models no run starts.</span></p>' : ''))
      + '<div class="rm">' + lnk('repodrop', 'Remove this repo', r.id, 'bad', usable() ? '' : 'disabled') + '</div>' + acts(k));
  }

  /* ---- Work: the kinds, and the limits for all of them */
  const reposOf = (id) => C.repos.filter((r) => r.kinds.includes(tickOf(id))), valueIn = (n) => { const e = S.all.get(n); return e ? e.value || e.set || '' : ''; };
  // Where new tickets start Issue fixes, and whose. A kind of your own may name one connection for its label and person (`at`).
  const issueLinks = () => linksFor('tickets').filter((l) => provOf(l).starts.includes('new') && asksWho(l)), askers = () => [...new Set(issueLinks().flatMap((l) => parts(l.authors)))], atName = (w) => linkBy(w.at)?.name || w.at;
  const startsOn = (w) => w.event ? esc(w.event) + (w.id === ISSUE && askers().length ? ' by ' + esc(orList(askers())) : '') : [w.label && 'Label ' + tag(w.label), w.who && (w.label ? w.both ? 'and a' : 'or a' : 'A') + 'ssigned to ' + tag(w.who), w.at && 'in ' + esc(atName(w))].filter(Boolean).join(' ');
  // One model for every review wins over the three by size
  const allReviews = () => ['MR_REVIEWER_MODEL', 'MR_REVIEWER_BACKEND'].find((n) => valueIn(n));
  const modelText = (w) => w.model ? esc(w.model) : w.id === REVIEW ? allReviews() ? esc(valueIn(allReviews())) : 'Depends on the change' : (w.usual ? esc(w.usual) : '') + dim(S.lists.kinds || w.usual ? 'The default' : '…');
  // Why a kind can't start right now, in one line
  function stopped(w){
    if(unsigned(w)) return ['ask', promptOf(w).state === 'new' ? 'Waits for your signature' : 'Its instructions changed, sign them again'];
    if(!w.go) return ['wait', 'Paused'];
    if(!w.event && !w.label && !w.who) return ['off', 'Nothing starts it, so it is off'];
    if(w.id === 'code/ui' && !valueIn('CODE_BROWSER_MCP_CONFIG')) return ['ask', 'No browser is set up on the host'];
    if(w.id === ISSUE && !askers().length) return ['off', 'Nobody may start it, so it is off'];
    if(S.lists.prompts && w.prompt && !promptOf(w)) return ['ask', 'Its instructions are not on the host'];
    if(['code', 'general'].includes(w.base) && !w.site && !reposOf(w.id).length && (!w.built || w.narrowed || w.id === ISSUE || !C.any.find && !(w.base === 'general' && C.any.home))) return ['ask', 'No repo yet, so it can’t start'];
  }
  const within = (w) => (w.id === 'code/ui' || w.id === ISSUE) && C.work.find((x) => x.id === 'code').cap;       // these two count in the limit of Code changes as well
  function workTable(){
    const rows = (l) => l.map((w) => { const no = stopped(w); return row(w.id, [esc(w.name), esc(w.about), modelText(w), no ? okWord(no[0], esc(no[1])) + (no[0] === 'wait' ? '<span class="s2 cond">' + startsOn(w) + '</span>' : '') : '<span class="cond">' + startsOn(w) + '</span>', w.cap || dim(within(w) ? 'With Code changes' : 'No limit')], 'At once:'); });
    const head = (t) => '<tr class="grp-h"><td colspan="4">' + t + '</td></tr>', own = C.work.filter((w) => !w.built);
    return table('t-work', ['Kind of work', 'Model', 'Starts on', 'Runs at once'], [head('Built in'), ...rows(C.work.filter((w) => w.built)), ...(own.length ? [head('Yours'), ...rows(own)] : [])]);
  }
  function limitOf(w, f){       // the grey number: what counts while the field is empty
    const e = S.all.get('constraints.' + (f === 'time' ? 'wall_clock' : 'max_turns') + '_by_capability'), by = {...e?.default, ...e?.value}, own = by[w.id === REVIEW ? REVIEW : w.base], code = w.id === ISSUE && C.work.find((x) => x.id === 'code')[f];
    return code || (own ? f === 'time' ? String(+(own / 60).toFixed(3)) : String(own) : C.limits[f]);
  }
  function startFields(k){
    const w = val(k), no = ['labels', 'people'].map((n) => !items(n).length && S.noList[n]).find(Boolean);
    return '<div class="two even start">' + combo(k, 'label', 'Label') + combo(k, 'who', w.both ? 'And assigned to' : 'Or assigned to') + '</div>' + (w.both ? flip(k, 'both', 'Only when a ticket has both') : '') + (w.at ? '<p class="sub hint">Only tickets in ' + esc(atName(w)) + ' count. Change that in <code>routes</code> in settings.json.</p>' : no ? '<p class="sub hint">No names to pick from: ' + esc(no) + '. You can still type them.</p>' : '');
  }
  const builtList = (f) => { const l = val('work').always[f] || []; return l.length ? '<div class="blt">' + lnk('blt', S.seen[f] ? 'Hide the built-in ones' : 'Always in the list: ' + l.length + ' more', f, '', 'aria-expanded="' + !!S.seen[f] + '"') + (S.seen[f] ? '<ul>' + l.map((x) => '<li>' + esc(x) + '</li>').join('') + '</ul>' : '') + '</div>' : ''; };
  function promptField(k){
    const w = val(k), p = promptOf(w), fresh = w.prompt === NEWTEXT, wrong = p && !w.built && p.may !== w.base && MAY.some((m) => m[0] === p.may);
    const hint = p ? '<span class="pst">' + signWord(p.state) + lnk('read', 'Read them', p.name) + '</span>' + (wrong ? '<span class="warn">These were written for ' + words1(MAY, p.may) + '.</span>' : '') : w.prompt && !fresh && S.lists.prompts ? '<span class="pst">' + okWord('ask', 'Not on the host') + '</span>' : S.noList.prompts ? 'The list could not be loaded: ' + esc(S.noList.prompts) + '.' : '';
    return w.built ? w.prompt ? field('Instructions', '<p class="ro">' + esc(promptName(w.prompt)) + '</p>', {hint}) : '' : pickOne(k, 'prompt', 'Instructions', {hint, shown: fresh ? 'Write new ones' : w.prompt ? promptName(w.prompt) : 'Pick one'})
      + (fresh ? text(k, 'text', 'What the worker should do', {area: 6, ph: 'Write a short report of what changed this week.', hint: 'New text needs your signature on the host before a worker follows it. The page shows the command.'}) : '');
  }
  const signWord = (s) => okWord(s === 'ok' ? 'ok' : 'ask', {ok: 'Signed', new: 'Not signed yet', changed: 'Changed after you signed them'}[s]);
  const signNote = (w) => note('ask', promptOf(w).state === 'new' ? 'Not in use yet, its instructions need your signature' : 'Its instructions changed after you signed them', 'Workers only follow text you signed, and a web page can’t sign for you. Run this on the host, it shows the text and asks:', cmd((S.texts.sign || 'eph-broker sign') + ' ' + w.prompt) + btn('signed', 'I signed it, look again', '', w.prompt));
  // Another text than the saved one that nobody signed: this kind stops with the save, and the page says so first.
  const willWait = (k) => typeOf(k) === 'work' && k !== 'add' && !same(val(k).prompt, S.bases[k]?.prompt ?? val(k).prompt) && (val(k).prompt === NEWTEXT || unsigned(val(k)));
  const CODEX = 'Codex doesn’t count turns, only minutes stop it there.';
  function workPanel(){
    const k = 'work', w = val(k); if(!w) return ''; const rev = w.id === REVIEW, issue = w.id === ISSUE, repos = reposOf(w.id), pf = rev ? 'rpin' : 'pin', up = (rev ? C.repos : repos).filter((r) => r[pf]), rest = C.repos.filter((r) => !r.kinds.includes(tickOf(w.id))), no = stopped(w), sum = within(w);
    const start = w.event ? field('Starts on', '<p class="ro">' + (rev ? 'A merge request that a worker opened, and again after a worker changes it' : esc(w.event)) + '</p>', {hint: rev ? 'Not after your own pushes.' : ''})
        + (issue ? field('Issues from', '<div class="via">' + (issueLinks().map((l) => '<div><span>' + esc(l.name) + dim(l.authors ? 'Only by ' + esc(orList(parts(l.authors))) : 'Nobody may start work yet') + '</span><span></span>' + lnk('jump', 'Open', 'links|' + l.id + '|authors', '', 'aria-label="Open ' + esc(l.name) + '"') + '</div>').join('') || '<div><span class="sub">Nothing connected yet</span></div>') + '</div>',
          {hint: 'Whose issues count is set on each connection, because a name can be somebody else on another site. ' + (usable() ? lnk('goadd', 'Add a connection', 'conn tickets') : '')}) : '')
      : w.site ? field('Starts on', '<p class="ro">' + (startsOn(w) || 'Nothing') + '</p>', {hint: 'This site adds this kind itself, so its start is set on the host.'}) : startFields(k);
    const always = up.length ? '<p class="sub hint">' + esc(andList(up.map((r) => r.name + ' always uses ' + r[pf]))) + '. ' + lnk('jump', 'Change', 'repos|' + up[0].id + '|' + pf) + '</p>' : '', one = rev && (w.model || allReviews());
    const model = rev ? (one ? w.model ? pickOne(k, 'model', 'Model', {hint: 'One model for every review. The other choice gives small, normal and big changes their own.'}) : field('Model', '<p class="ro">' + esc(valueIn(allReviews())) + '</p>', {hint: '<code>' + allReviews() + '</code> sets one model for every review. Without it, small, normal and big changes have their own.'})
        : '<div class="two even">' + pickOne(k, 'small', 'Small text changes') + text(k, 'smallMax', 'Up to', {num: 1, unit: 'changed lines'}) + '</div><p class="sub hint">Only README, changelog, license and docs files. Code never counts as small.</p>'
          + '<div class="two even gap">' + pickOne(k, 'big', 'Big changes') + text(k, 'bigMin', 'More than', {num: 1, unit: 'changed lines'}) + '</div><p class="sub hint">Lines added and lines removed, together.</p>' + pickOne(k, 'normal', 'Everything else')) + always
      : pickOne(k, 'model', 'Model') + always + (w.event ? '' : flip(k, 'ask', 'A ticket may ask for another model', 'With a label like <code>model:name</code>'));
    const files = rev ? group(tokens(k, 'care', 'These files also count as big', {hint: 'A * stands for anything, like deploy/*.'}) + builtList('care') + tokens(k, 'skip', 'Also no review when only these change', {hint: 'A person merges those, unless the repo merges when its pipeline passes.'}) + builtList('skip'), 'Files') : '';
    const where = rev || w.site ? '' : w.folder ? field('Works in', '<p class="ro"><code>' + esc(w.folder) + '</code></p>', {hint: 'A folder of its own instead of a repo. Change it in <code>routes</code> in settings.json.'}) : field('Works in', '<div class="via">' + (repos.map((r) => '<div><span>' + esc(r.name) + '</span><span></span>' + lnk('jump', 'Open', 'repos|' + r.id + '|kinds', '', 'aria-label="Open ' + esc(r.name) + '"') + '</div>').join('') || '<div><span class="sub">' + (w.base === 'read' ? 'No repo, it only sees the ticket' : no?.[1].startsWith('No repo') ? 'No repo yet, so it can’t start' : 'No repo is ticked. A ticket can still name one.') + '</span></div>') + '</div>',
      {fk: [k, 'repos'], hint: 'Set on each repo, under Who may work here. ' + (!usable() ? '' : rest.length ? lnk('kindrepo', 'Add a repo', w.id, '', 'aria-haspopup="listbox"') : C.repos.length ? '' : lnk('goadd', 'Add a repo'))});
    const may = !w.built ? pickOne(k, 'may', 'May do', {hint: (sub1(MAY, w.may) || 'A permission of this site') + '.'}) : MAY.some((m) => m[0] === w.may) ? field('May do', '<p class="ro">' + words1(MAY, w.may) + '</p>', {hint: sub1(MAY, w.may) + '. Part of the broker, so it stays as it is.'}) : '';
    return side(w.built ? 'Built in' : 'Yours', stored(k).name, '', (unsigned(stored(k)) ? signNote(stored(k)) : w.id === 'code/ui' && no?.[0] === 'ask' ? note('ask', 'No browser is set up on the host', 'Tickets for it can’t start. Give the broker the file that starts one, <code>CODE_BROWSER_MCP_CONFIG</code>, then restart.') : '')
      + group(text(k, 'name', 'Name') + text(k, 'about', 'What it does', {area: 1, ph: 'One line for the table'}) + (w.queued ? flip(k, 'go', 'Start new runs', w.go ? '' : 'Paused. New ones wait in the queue.') : '')) + group(start) + group(model) + files
      + (w.queued ? group('<div class="three">' + text(k, 'cap', 'Runs at once', {num: 1, ph: 'No limit'}) + text(k, 'time', 'Minutes per run', {num: 1, ph: limitOf(w, 'time')}) + text(k, 'turns', 'Turns per run', {num: 1, ph: limitOf(w, 'turns')}) + '</div><p class="sub hint">Empty: the grey number counts, from ' + lnk('jump', 'Limits for all', 'limits||time') + '. Without a limit of its own, only the most runs for all kinds counts. ' + CODEX
        + (w.id === 'code' ? ' Issue fixes and Code changes with a browser count in these runs too.' : sum ? ' Together with Code changes it is ' + esc(sum) + ' at most.' : '') + '</p>') : '')
      + (w.fixes !== undefined ? group(tokens(k, 'fixers', 'Who may ask for changes in a comment', {hint: 'Their names on GitLab. A worker then changes the merge request, also one that another kind opened, if this kind may work in its repo.'}) + text(k, 'fixes', 'At most', {num: 1, unit: 'times per merge request', ph: '3'}), 'Comments on its merge requests') : '')
      + group(where + may + promptField(k)) + (w.git !== undefined ? group(combo(k, 'git', 'Name on its commits') + combo(k, 'mail', 'Email on its commits', {hint: 'It doesn’t have to be a real mailbox.'})) : '')
      + (w.built ? '' : '<div class="rm">' + lnk('kinddrop', 'Delete this kind of work', w.id, 'bad', usable() ? '' : 'disabled') + '</div>') + acts(k));
  }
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

  /* ---- Models: the table, the rules for all of them, and one form for every model, whoever makes it */
  const get1 = (n) => S.all.get(n)?.value, usedBy = (id) => usersOf(id, C, S.view, get1), signedIn = (via) => !!S.view.signed_in[via];
  const viaList = () => VIA.filter(([v]) => v !== 'host').map(([v, t, s]) => [v, t, v === 'own' || signedIn(v) ? s : 'The host is not signed in to it yet']);
  const people = () => [...new Set([...(get1('trusted_creators') || []), ...parts(get1('MODEL_LABEL_TRUSTED_CREATORS')), ...parts(get1('ISSUE_AUTHOR_ALLOWLIST')), ...C.models.flatMap((m) => parts(m.who))])].map((x) => [x]);
  const labelFor = (m) => 'model:' + inLabel(parts(m.aka)[0] || m.nick || m.real || ''), loginOf = (m) => m.via === 'host' ? S.view.host[m.id]?.runs === 'codex' ? 'codex' : '' : m.via;
  const noCode = (id) => { const m = C.models.find((x) => x.id === id); return m && !m.code ? ' <span class="warn">' + esc(id) + ' may not change code, so code changes without a model of their own don’t start.</span>' : ''; };
  function modelsTable(){
    const k = 'pick', v = val(k), logins = LOGINS.filter(([id]) => C.models.some((m) => m.on && loginOf(m) === id)), u = S.view.usage, tries = C.limits.tries || S.all.get('WORKER_TRY_LIMIT')?.default;
    const lim = ([id, name], part, when) => { const f = id + (part === 'week' ? 7 : 5), now = Math.max(0, Math.min(100, Math.round(u[id][part]))), at = Math.min(100, number(v[f]) ?? 100); return line(name + ' login, ' + when, '<span class="meter"><span class="track"><i class="fill" style="width:' + now + '%"></i><i class="tick" style="left:' + (v[f] === '' ? 100 : at) + '%"></i></span><span class="mval">Now at ' + now + '%</span></span>', num(k, f, 'Switch when the ' + when + ' of the ' + name + ' login is at', '%', '100'), [k, f]); };
    return '<div class="stack">' + table('t-models', ['Model', 'Allowed', 'Used by', 'Ticket label'], C.models.map((m) => row(m.id, [esc(m.id), words1(VIA, m.via), m.on ? okWord('ok', 'Yes') : okWord('off', 'No'), esc(andList(usedBy(m.id))) || dim('Nothing'), m.by === 'none' ? dim('Not in tickets') : tag(labelFor(m))])), '', ['No models yet', 'Workers need at least one: a login on the host, your own server, or an API key.'])
      + (C.models.length ? formCard([['Choosing', '', [line('Default model', 'For every kind of work without a model of its own' + noCode(v.dflt), lock(drop('setpick', words1(optionsOf(k, 'dflt'), v.dflt), k + '|dflt', 'Default model', v.dflt ? '' : 'un'), k, 'dflt'), [k, 'dflt'])]],
        ['When a model is used up', '', [line('Use a fallback model', v.full ? 'New runs go on with another model' : S.all.get('USAGE_CAP_RETRY_DELAYS_S')?.value !== '' ? 'Off: new runs wait for the reset' : 'Off: runs fail until the limit resets' + (+tries ? ', and a ticket stops after ' + esc(tries) + ' failed runs. ' + lnk('jump', 'Change that', 'limits||tries') : ''), onoff(k, 'full', 'Use a fallback model'), [k, 'full'])].concat(v.full ? [line('Fallback models', 'The first one that isn’t used up. Models on the same login run out together. A repo with its own model never switches.', chips(k, 'chain', 'Fallback models'), [k, 'chain'])] : [])],
        ...(v.full && logins.length ? [['Switch before a login runs out', 'A model on your own server or an API key has no such limit. It switches when the other side says no.', logins.flatMap((l) => { const now = u[l[0]] || {}, two = [['five_hour', '5-hour limit'], ['week', 'weekly limit']].filter(([p]) => typeof now[p] === 'number');
          return two.length ? two.map(([p, when]) => lim(l, p, when)) : [line(l[1] + ' login', 'The broker can’t read its limits right now. It switches when a run is refused.', '', null, 'nolim')]; })]] : [])], acts(k)) : '') + '</div>';
  }
  // What a model can pick, or have typed
  Object.assign(PICK, {url: {none: () => 'Pick or type an address', make: 'Use', src: () => [...[...new Set(C.models.map((m) => m.url).filter(Boolean))].map((x) => [x, x, 'Another model is there']), ['http://127.0.0.1:11434', 'http://127.0.0.1:11434', 'A server on this machine'], ['https://openrouter.ai/api', 'https://openrouter.ai/api', 'Needs an API key']]},
    secret: {none: () => 'None, it asks for no key', make: 'Use the name', src: () => Object.entries(S.view.secrets).map(([n, on]) => [n, n, on ? 'Set on the host' : 'Not set on the host yet'])},
    real: {none: () => 'Pick a model', make: 'Use', src: (k) => { const m = val(k), have = m.via === 'own' ? S.found[m.url] || [] : S.view.known[m.via] || []; return [...new Set([...have, ...C.models.filter((x) => x.via === m.via && x.url === m.url).map((x) => x.real)])].map((x) => [x]); }}});
  const resKey = (k) => k + '|' + (val(k)?.id || ''), modelResult = (k) => '<div class="res" role="status">' + (S.res?.id === resKey(k) && S.res.st ? st(S.res.st) + '<span>' + esc(S.res.text) + '</span>' : '') + '</div>';
  function modelForm(k){
    const m = val(k), own = m.via === 'own', testing = S.res?.id === resKey(k) && !S.res.st, set1 = own && m.secret ? S.view.secrets[m.secret] : true;
    if(m.via === 'host'){ const h = S.view.host[m.id] || {}; return group(field('Connects with', '<p class="ro">' + (h.found ? esc([h.model || m.real, h.url && 'at ' + h.url].filter(Boolean).join(' ')) : 'Nothing: the host has no model called ' + esc(m.real) + ' any more') + '</p>', {hint: 'It is <code>' + esc(m.real) + '</code> in the file of <code>SPAWN_MODELS_JSON</code> on the host, so you change its address and its secret there.' + (h.found ? ' Runs in ' + (TOOLNAME[h.runs] || esc(h.runs)) + (h.runs === 'hermes' ? ' as the default model and for a ticket that asks for it. A kind of work with this model of its own keeps its program.' : '.') : '')})); }
    const need = set1 === undefined ? 'Open the file with the secrets on the host, add <code>' + esc(m.secret) + '=</code> with the value, and add the name to <code>MODEL_SECRETS</code>, the list of what models may use. Then restart the broker.' : 'Open the file with the secrets on the host, add <code>' + esc(m.secret) + '=</code> with the value, then restart the broker.';
    return group(pickOne(k, 'via', 'Connects with', {hint: own || signedIn(m.via) ? sub1(VIA, m.via) + '.' : '<span class="warn">The host is not signed in to it yet. Sign in there first.</span>'})
        + (own ? combo(k, 'url', 'Address', {hint: 'Without /v1 at the end.'}) + pickOne(k, 'tool', 'Runs in', {hint: sub1(TOOLS, m.tool) + '. Test it finds out which one fits.'}) + combo(k, 'secret', 'Secret', {hint: set1 ? 'The name of the API key on the host. Local servers often ask for none.' : ''}) + (set1 ? '' : '<div class="miss">' + st('ask') + '<div><b>' + esc(m.secret) + ' is not set yet</b><p class="sub hint">' + need + ' This page never sees the value.</p>' + cmd(SECRETS_COMMAND) + '</div></div>') : '')
        + '<div class="tst">' + btn('mtest', testing ? '<span class="spin"></span>Testing…' : 'Test it', '', k) + modelResult(k) + '</div>')
      + group(combo(k, 'real', own ? 'Model on that server' : 'Exact model', {hint: own ? '' : 'Runs in ' + TOOLNAME[m.via === 'codex' ? 'codex' : 'cc'] + '.'}) + pickOne(k, 'effort', 'Effort', {hint: 'More effort thinks longer and uses more. For another effort in one kind of work, add the model a second time.'}));
  }
  const modelExtra = (k) => { const m = val(k), own = m.via === 'own', by = +(S.all.get('LOCAL_WALL_CLOCK_MULT')?.value ?? 4); return group(flip(k, 'code', 'It may change code', !m.code ? 'Only reading, reviews and general work' : k === 'add' ? 'Anybody’s ticket can pick this model for code changes until you limit it. You can do that once it is added.' : '') + (own ? flip(k, 'slow', 'It is slow', 'Its runs get ' + by + ' times the minutes') + field('Context size', '<span class="unit">' + box(k, 'ctx', {num: 1, ph: 'The model’s own'}) + '<span>tokens</span></span>', {id: fid(k, 'ctx'), fk: [k, 'ctx']}) : '')); };
  function modelsPanel(){
    const k = 'models', m = val(k); if(!m) return ''; const now = stored(k), who = usedBy(now.id), first = parts(m.aka)[0];
    return side('Model', now.id, words1(VIA, now.via),
      group(text(k, 'nick', 'Name') + flip(k, 'on', 'Workers may use it', who.length ? 'Used by ' + esc(andList(who)) : '')) + modelForm(k) + modelExtra(k)
      + group(tokens(k, 'aka', 'Names in tickets', {hint: 'The label ' + tag(labelFor(m)) + ' picks it' + (first && (get1('MODEL_BARE_LABELS') ?? null) === null ? ', and so does just ' + tag(first) : '') + '.'}) + pickOne(k, 'by', 'Whose tickets may ask for it', {hint: m.by === 'none' ? 'Labels on a ticket never pick it.' : 'Counts for who made the ticket, not for who added the label.'}) + (m.by === 'some' ? tokens(k, 'who', 'These people') : ''))
      + '<div class="rm">' + lnk('modeldrop', 'Remove this model', now.id, 'bad', usable() ? '' : 'disabled') + '</div>' + acts(k));
  }
  const addModel = () => { const k = 'add'; return '<div class="side ac">' + modelForm(k) + modelExtra(k) + group(text(k, 'nick', 'Name', {ph: val(k).real || 'attic-local', hint: 'What this page calls it. Empty: the name of the model.'})) + '<div class="acts">' + saver(k, 'Add model', true) + '</div></div>'; };
  function modelProblems(k, v, L, no){
    const o = C.models.filter((m) => m.id !== v.id), name = L('nick'), taken = (n) => o.find((m) => called(m.id, {names: parts(m.aka)}).includes(n.toLowerCase()));
    if(!name){ if(k !== 'add' || L('real')) no('nick', 'It needs a name.'); } else if(/,/.test(name) || name.length > 80) no('nick', 'A name has no comma and at most 80 characters.'); else if(name.toLowerCase() === 'claude') no('nick', 'That word stands for the login itself. Pick another one.'); else if(taken(name) || taken(inLabel(name))) no('nick', 'There is already a model with that name.');
    if(v.via === 'own'){ if(!/^https?:\/\/[^\s/.][^\s]*$/.test(L('url'))) no('url', 'The address has to start with http:// or https://.'); else if(/\/v1\/*$/.test(L('url'))) no('url', 'Leave out /v1, the broker adds it.');
      if(L('secret') && !(L('secret') in S.view.secrets)) no('secret', 'The host has to allow this name first.'); }
    if(!L('real')) no('real', 'Pick the model.'); else if(/\s/.test(L('real'))) no('real', 'The exact name of a model has no spaces.'); if(v.by === 'some' && !L('who')) no('who', 'Pick who may ask for it, or choose Nobody.');
    const twice = parts(L('aka')).map(taken).find(Boolean); if(twice) no('aka', twice.id + ' already has that name.');
    const old = k === 'add' ? null : C.models.find((m) => m.id === v.id); if(!old) return; const u = usedBy(v.id), same1 = (n) => !!n && modelOf(S.view.table, n) === v.id, pins = [...C.work.filter((w) => w.may === 'code' && same1(w.model)).map((w) => w.name), ...C.repos.filter((r) => same1(r.pin)).map((r) => 'Repo ' + r.name)];
    if(old.on && !v.on && u.length) no('on', 'Still in use: ' + andList(u) + '. Pick another model there first.');
    if(old.code && !v.code && pins.length) no('code', 'Changes code for ' + andList(pins) + '. Pick another model there first.');
  }

  /* ---- Connections. Rows, forms, checks and steps come from what each provider says about itself, none is named here. */
  const linkBy = (id) => C.links.find((l) => l.id === id), linksFor = (job) => C.links.filter((l) => jobOf(l).id === job), asksWho = (l) => fieldsOf(l).some((d) => d.f === 'authors'), nobody = (l) => asksWho(l) && !l.authors;
  // What a repo calls the list of its projects over there. A second connection to the same provider needs its name too.
  const mapLabel = (m) => esc(m.p.maps.label + (maps().filter((x) => x.p === m.p).length > 1 ? ', ' + m.name : ''));
  const startWords = (p) => p.starts.map((x) => ({label: 'a label', person: 'an assigned person', new: 'a new ' + p.noun})[x]).join(' or '), aboutOf = (l) => { const p = provOf(l); return p.starts ? 'Starts on ' + startWords(p) : jobOf(l).by ? p.name : p.job === 'code' ? p.about : jobOf(l).about; };
  const addrOf = (l) => { const p = provOf(l), seen1 = (p.fields || []).find((d) => d.as === 'seen'); return seen1 ? plural(parts(l[seen1.f]).length, seen1.count, 'mailboxes') : p.uses ? C.links.find((x) => x.p === p.uses)?.url : l[p.site || 'url'] ?? p.site; };
  // What each secret is for. Only one that is needed and not there is a problem.
  const secretsOf = (l) => (jobOf(l).pick ? WAYS()[l.p] || [] : infoOf(l).secrets).filter((s) => !s.when || l[s.when]).map((s) => s.set ? ['ok', s.use, '<code>' + esc(s.env) + '</code> is set'] : s.or ? ['off', s.use, esc(s.or)] : ['ask', s.use, '<code>' + esc(s.env) + '</code> is missing', s.env]);
  const missing = (l) => secretsOf(l).filter((x) => x[3]).map((x) => x[3]), secretList = (l) => '<ul class="words sec1">' + secretsOf(l).map(([k, use, t]) => '<li>' + st(k) + '<span><b>' + esc(use) + '</b><span>' + t + '</span></span></li>').join('') + '</ul>';
  const needSecret = (l) => '<p class="sub hint">Open the file with the secrets on the host, add ' + andList(l.map((n) => '<code>' + esc(n) + '=</code>')) + ' with the value, then restart the broker. This page never sees the value.</p>' + cmd(SECRETS_COMMAND);
  const secrets = (l) => secretsOf(l).length ? field('Secrets', secretList(l), {hint: missing(l).length ? '' : 'They live on the host. This page never sees a value.'}) + (missing(l).length ? needSecret(missing(l)) : '') : '';
  const ownRepos = (l) => C.repos.filter((r) => r['from_' + l.id]), unfinished = (l) => missing(l).length > 0 || jobOf(l).id === 'tickets' && (nobody(l) || !!provOf(l).maps && !ownRepos(l).length || (provOf(l).fields || []).some((d) => d.need && !l[d.f]));
  function stateOfLink(l){
    const p = provOf(l), i = infoOf(l), last = (w) => ['ok', 'Last ' + w + ' ' + ago(i.last).replace('Just', 'just')];
    if(p.job === 'code') return S.lists.account?.length && !S.noList.account ? ['ok', 'Connected'] : unfinished(l) || !l.url ? ['off', 'Not finished'] : S.noList.account ? ['fail', 'Not answering'] : ['off', 'Asking it…'];
    if(p.host) return i.last ? last('mail') : ['off', 'No mail yet'];
    if(p.silent) return ['off', p.silent]; if(p.sends && !l[p.sends]) return ['off', 'Off'];
    if(unfinished(l)) return ['off', 'Not finished']; if(i.waits) return ['off', 'Counts after a restart']; if(i.failed) return ['fail', p.sends ? 'Not delivered' : 'Test failed'];
    return i.last ? last(p.sends ? 'sent' : p.noun) : i.tested ? ['ok', 'Connected'] : ['off', p.sends ? 'Nothing sent yet' : 'No ' + esc(p.noun) + ' yet'];
  }
  function linksTable(){
    const heads = [...JOBS().filter((j) => j.many).map((j) => [j.name, linksFor(j.id)]), ['Other', JOBS().filter((j) => !j.many).flatMap((j) => linksFor(j.id))]];
    return table('t-links', ['Connection', 'State', 'Address'], heads.flatMap(([head, l]) => l.length ? ['<tr class="grp-h"><td colspan="3">' + head + '</td></tr>', ...l.map((x) => row(x.id, [esc(x.name), esc(aboutOf(x)), okWord(...stateOfLink(x)), esc(addrOf(x) || '') || dim('None')]))] : []),
      '<span>Something else? Each one is a small adapter in the broker, <code>docs/trackers.md</code> shows how to write one.</span>', ['No connections', 'The broker talks to nothing yet.']);
  }
  // One input for each field of the provider
  function connField(k, d){
    const l = val(k), none = !l[d.f], hint = [d.as === 'link' && (/\{\}/.test(l[d.f]) ? 'Ticket 42 becomes ' + esc(l[d.f].replace('{}', '42')) + '.' : 'Put {} where the number goes.'), none && esc(d.empty1), !(none && d.empty) && esc(d.hint), none && d.empty && '<span class="warn">' + esc(d.empty) + '</span>'].filter(Boolean).join(' '), label = esc(d.label);
    return d.as === 'list' ? tokens(k, d.f, label, {hint}) : d.as === 'who' ? combo(k, d.f, label, {hint, none: d.none}) : d.as === 'flip' ? flip(k, d.f, label, l[d.f] ? '' : esc(d.on))
      : d.as === 'seen' ? field(label, '<ul class="words">' + parts(l[d.f]).map((a) => '<li>' + st('ok') + '<span>' + esc(a) + '</span></li>').join('') + '</ul>', {hint}) + (infoOf(l).cmd ? cmd(infoOf(l).cmd) : '') : text(k, d.f, label, {hint, ph: d.ph, num: d.as === 'num'});
  }
  const connFields = (k) => { const l = provOf(val(k)).fields || []; return l.map((d, i) => d.pair && !l[i - 1]?.pair ? '<div class="two">' + connField(k, d) + connField(k, l[i + 1]) + '</div>' : d.pair ? '' : connField(k, d)).join(''); };
  // What the provider can and can't do, in words
  function abilities(l){
    const p = provOf(l); if(!p.can) return ''; const li = (v, t) => '<li>' + st(v === true ? 'ok' : 'off') + '<span><b>' + esc(t) + '</b>' + (v === true ? '' : '<span>' + esc(v) + '</span>') + '</span></li>';
    return group('<ul class="words sec1">' + li(true, 'Starts work on ' + startWords(p)) + li(p.can.comment, 'Writes the result on the ' + p.noun) + li(p.can.label, 'Sets labels') + li(p.can.assign, 'Assigns people') + '</ul>' + (p.note ? '<p class="sub hint">' + esc(p.note) + '</p>' : ''), 'What the broker can do there');
  }
  const hookOf = (l) => location.origin + infoOf(l).hook;
  // A tracker needs things in several places, so an unfinished one shows how far you are
  function stepsOf(l){
    const p = provOf(l), miss = missing(l), f = 'from_' + l.id, rs = ownRepos(l), first = C.repos.find((r) => r.kinds.includes('issues')) || C.repos[0], m = maps().find((x) => x.id === l.id), n = esc(p.noun);
    return [secretsOf(l).length && [!miss.length, miss.length ? 'Set ' + (miss.length > 1 ? 'the secrets' : 'the secret') + ' on the host' : 'The secrets are set', secretList(l), miss.length ? needSecret(miss) : ''],
      [!!infoOf(l).last, 'Add this address there', esc(p.where), cmd(hookOf(l))],
      p.maps && [rs.length, 'Say which repo the ' + n + 's belong to', rs.length ? esc(andList(rs.map((r) => r[f] + ' goes to ' + r.name))) + '.' : 'On each repo here, tick Issue fixes and fill in “' + (m ? mapLabel(m) : esc(p.maps.label)) + '”.', first ? lnk('jump', 'Open ' + esc(first.name), 'repos|' + first.id + '|' + (first.kinds.includes('issues') ? f : 'kinds')) : lnk('goadd', 'Add a repo first', 'repo')],
      asksWho(l) && [l.authors, 'Say whose ' + n + 's start work', l.authors ? esc(andList(parts(l.authors))) + '.' : 'Nobody yet.', l.authors ? '' : lnk('focus', 'Add somebody', fid('links', 'authors'))],
      [infoOf(l).tested, 'Test it', infoOf(l).waits ? 'With the button below, after a restart of the broker.' : 'With the button below. From then on it is in use.', '']].filter(Boolean);
  }
  const steps = (l) => '<ol class="steps">' + l.map(([done, head, about1, x], i) => '<li>' + (done ? st('ok') + '<span class="vh">Done:</span>' : '<span class="stn">' + (i + 1) + '</span>') + '<div><b>' + head + '</b>' + (about1[0] === '<' ? about1 : '<p class="sub">' + about1 + '</p>') + x + '</div></li>').join('') + '</ol>';
  const result = (id) => '<div class="res" role="status">' + (S.res?.id === id ? (S.res.st ? st(S.res.st) : '<span class="spin"></span>') + '<span>' + esc(S.res.text) + '</span>' : '') + '</div>';
  function linksPanel(){
    const k = 'links', l = val(k); if(!l) return ''; const p = provOf(l), j = jobOf(l), i = infoOf(l), now = stored(k), open = j.id === 'tickets' && (unfinished(now) || i.waits || !i.first && !i.last), code = C.links.find((x) => x.p === p.uses), test1 = !p.host && !p.silent && !(p.sends && !l[p.sends]);
    return side(j.name, now.name, j.many ? esc(p.name === now.name ? '' : p.name) : esc(j.about),
      (i.failed && !p.silent && !unfinished(now) ? note('fail', p.sends ? 'The last one did not arrive' : 'The last test failed', 'Press ' + (p.job === 'messages' ? 'Send a test' : 'Test it') + ' to see what the other side says.') : '')
      + group((p.starts ? text(k, 'name', 'Name') : j.by ? pickOne(k, 'p', j.by, {hint: p.about ? esc(p.about) + '.' : ''}) : '') + (p.uses ? field('Address', '<p class="ro">' + esc(addrOf(l) || 'Not connected yet') + '</p>', {hint: 'The same as for the code. ' + lnk('jump', 'Open ' + esc(code?.name || 'it'), 'links|' + p.uses + '|url')}) : '') + connFields(k)) + (p.silent ? '' : group((j.fields || []).map((d) => connField(k, d)).join('')))
      + (open ? group(steps(stepsOf(l)), 'To finish') : group(secrets(l)) + (p.where ? group(field(p.starts ? 'It sends changes to' : 'It sends events to', cmd(hookOf(l)), {hint: esc(p.where)})) : '')) + abilities(l)
      + (test1 ? result(l.id) : '') + (p.starts ? '<div class="rm">' + lnk('linkdrop', 'Remove this connection', l.id, 'bad', usable() ? '' : 'disabled') + '</div>' : '') + (p.host ? '' : acts(k, test1 ? btn('test', p.job === 'messages' ? 'Send a test' : 'Test it', '', l.id, S.res && !S.res.st ? 'disabled' : '') : '')));
  }
  // A new connection: what it is for, then the fields its provider asks for
  function connAdd(){
    const k = 'add', a = val(k), p = provOf(a), taken = (x) => x.off || x.only && C.links.some((l) => l.p === x.id) && x.only;
    return '<div class="side ac">' + (p ? field(jobOf(a).name, '<div class="via"><div><span>' + esc(p.name) + dim(esc(aboutOf(a))) + '</span><span></span>' + lnk('addprov', 'Pick another one') + '</div></div>')
        : JOBS().filter((j) => j.many && (!a.job || j.id === a.job)).map((j) => field(j.name, '<div class="via pickl" role="radiogroup" aria-label="' + j.name + '">' + PROVIDERS().filter((x) => x.job === j.id).map((x) => '<button type="button" role="radio" aria-checked="false" data-a="addprov" data-v="' + esc(x.id) + '"' + (taken(x) ? ' disabled' : '') + '><b>' + esc(x.name) + '</b><span class="sub">' + esc(taken(x) || aboutOf({p: x.id})) + '</span></button>').join('') + '</div>', {hint: j.about + '.'})).join(''))
      + (p ? group((p.starts ? text(k, 'name', 'Name', {hint: 'What this page calls it.'}) : '') + connFields(k)) + abilities(a) : '')
      + '<div class="acts"><p class="sub lt">Next it shows what to set up on the other side.</p>' + saver(k, 'Add ' + esc(p ? p.name : 'a connection'), !!p) + '</div></div>';
  }
  const freeName = (n) => { let x = n, i = 2; while(C.links.some((l) => l.name.toLowerCase() === x.toLowerCase())) x = n + ' ' + i++; return x; };
  // The name in settings.json, in its address and in the names of its secrets. It stays when somebody changes the title.
  function idFor(l){
    const p = provOf(l); if(p.job !== 'tickets') return p.id; const used1 = [...C.links.map((x) => x.id), ...TAKEN(), ...PROVIDERS().filter((x) => x.first).map((x) => x.id)];
    if(!C.links.some((x) => x.id === p.id) && (p.first || !TAKEN().includes(p.id))) return p.id;
    const base1 = (l.name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^[^a-z]+|-+$/g, '') || p.id).slice(0, 36); let x = base1, i = 2; while(used1.includes(x)) x = base1 + '-' + i++; return x;
  }
  const isWeb = (s) => /^https?:\/\/[^\s/.@][^\s@]*$/.test(s);
  function connProblems(v, L, no){
    const p = provOf(v); if(!p) return; if(p.starts){ if(!L('name')) no('name', 'It needs a name.'); else if(L('name').length > 60) no('name', 'A name has room for 60 characters.'); else if(C.links.some((x) => x.id !== v.id && x.name.toLowerCase() === L('name').toLowerCase())) no('name', 'There is already a connection with that name.'); }
    for(const d of fieldsOf(v)){ const x = L(d.f); if(!x){ if(d.need) no(d.f, {web: 'It needs an address, starting with https://' + (d.safe ? '.' : ' or http://.'), mail: 'It needs an email address.', host: 'It needs the name of the server, like smtp.example.com.'}[d.as] || 'This is needed.'); continue; }
      if(d.as === 'web' && !(d.safe ? /^(https:\/\/[^\s/@]+|http:\/\/(localhost|127\.0\.0\.1)(?=[:/]|$))\S*$/.test(x) : isWeb(x))) no(d.f, 'The address has to start with https://' + (d.safe ? '.' : ' or http://.')); if(d.as === 'link' && !(isWeb(x) && x.includes('{}'))) no(d.f, 'It has to be a web address with {} where the number goes.');
      if(d.as === 'mail' && !/^[^@\s]+@[^@\s]+$/.test(x)) no(d.f, 'This has to be an email address.'); if(d.as === 'host' && /[/:\s]/.test(x)) no(d.f, 'Only the name of the server, like smtp.example.com.'); }
  }
  // A link to a ticket starts with the address, so it follows when that changes, until somebody writes their own
  function follow(k, was){
    const l = val(k), x = fieldsOf(l).find((d) => d.as === 'link'), cut = (s) => s.trim().replace(/\/+$/, ''); if(!x) return; const path = x.ph.replace(/^https?:\/\/[^/]+/, ''), now = cut(l.url);
    if(l[x.f] && l[x.f] !== cut(was) + path) return; put(k, (d) => { d[x.f] = now ? now + path : ''; }); const i = $(fid(k, x.f)); if(i) i.value = val(k)[x.f];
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
    const u = about(e.name).unit, no = usable() && !S.busy ? '' : ' disabled', v = S.evv ?? (e.type === 'flag' ? !!(e.value ?? e.default) : asText(e)), ph = e.type === 'object' ? '{"name": "value"}' : e.type === 'list' ? '["value"]' : show({note: e.note}, e.default, '') === 'empty' ? 'Empty' : show({note: e.note}, e.default, '');
    const key = e.name.includes('<ROW>') ? '<label class="vh" for="evk">Kind of work</label><span class="unit"><input class="inp" id="evk" value="' + esc(S.evk) + '" placeholder="The kind of work, like docs" autocomplete="off" spellcheck="false"></span>' : '';
    if(e.type === 'flag') return key + '<button type="button" class="sw go" role="switch" id="evi" aria-label="' + esc(about(e.name).says || e.name) + '" aria-checked="' + !!v + '" data-a="varflip" data-v="' + esc(e.name) + '"' + no + '></button><span class="sub">' + (v ? 'On' : 'Off') + '</span>';
    if(e.type === 'choice') return '<div class="evp">' + drop('varpick', v || 'nothing', e.name, e.name) + '</div>';
    const id = '<label class="vh" for="evi">New value of ' + esc(e.name) + '</label>';
    if(e.type === 'object' || e.type === 'list') return id + '<span class="unit big"><textarea class="inp" id="evi" rows="4" placeholder="' + esc(ph) + '" spellcheck="false"' + no + '>' + esc(v) + '</textarea></span>';
    return key + id + '<span class="unit"><input class="inp' + (e.type === 'int' || e.type === 'num' ? ' nr' : '') + '" id="evi" value="' + esc(v) + '" placeholder="' + esc(ph) + '"' + (e.type === 'int' || e.type === 'num' ? ' inputmode="decimal"' : '') + ' autocomplete="off" spellcheck="false"' + no + '>' + (u ? '<span>' + u + '</span>' : '') + '</span>';
  }
  function everyRow(e){
    const a = about(e.name), open = S.openVar === e.name, now = valueOf(e), to = tabOf(e), many = e.name.includes('<'), d = show({note: e.note}, e.default, a.unit);
    const counts = TRUSTED.includes(e.name) ? TRUSTED[+(isChanged(S.all.get(TRUSTED[1]) || {}) || isHost(S.all.get(TRUSTED[0]) || {}))] : e.name;
    const doit = counts !== e.name ? lnk('vargo', 'Change', counts, '', 'aria-label="Change it in ' + counts + '"') + '<span class="sub why">' + 'In <code>' + counts.replace(/_/g, '_<wbr>') + '</code></span>' : isHost(e) ? '<span class="sub">' + (e.where === 'auto' ? 'Not needed' : 'On the host') + '</span>' : to ? lnk('jump', PLACE[to.split('|')[0]], to) : many && !e.name.includes('<ROW>') ? '' : lnk('var', open ? 'Close' : 'Change', e.name, '', 'aria-expanded="' + open + '"');
    const why = isHost(e) && e.where !== 'secret' ? e.host ? WHY[e.where] : 'The service on the host sets it, and that wins' : '';
    return '<div class="evr' + (open ? ' on' : '') + '" data-ev="' + esc(e.name) + '"><div class="evn"><b>' + esc(a.says || e.name) + '</b><code>' + esc(e.name).replace(/_/g, '_<wbr>') + '</code></div><div class="evv">' + (isChanged(e) && !('set' in e) ? '<b>' + esc(short(now)) + '</b><span class="sub">Default: ' + esc(short(d)) + '</span>' : '<span>' + esc(short(now)) + '</span>') + (e.invalid ? '<span class="sub"><span class="warn">The broker can’t use this value</span></span>' : '') + '</div><div class="evd">' + doit + (why ? '<span class="sub why">' + why + '</span>' : '') + '</div>'
      + (open ? '<div class="eve">' + editor(e) + btn('varsave', S.busy === 'var' ? '<span class="spin"></span>Checking…' : 'Save', 'pri', e.name, usable() && !S.busy ? '' : 'disabled') + (e.source === 'settings.json' ? btn('varback', 'Back to the default', '', e.name, S.busy ? 'disabled' : '') : '') + '<span class="sub">' + (e.live ? 'Counts right away.' : 'Counts after a restart.') + '</span>' + (S.evErr ? '<p class="err" role="alert">' + esc(S.evErr) + '</p>' : '') + '</div>' : '') + '</div>';
  }
  const allView = () => '<div class="bar at"><p class="sub">Rarely needed. Most settings are on the other tabs.</p><div class="atr"><input class="search" type="search" id="evq" placeholder="Name, meaning or value" aria-label="Find a setting" value="' + esc(S.q) + '">' + drop('allat', words1(FILTERS, S.at), '', 'Show') + '</div></div><div id="evl">' + allList() + '</div>';
  const paintAll = () => { const l = $('evl'); if(l) l.innerHTML = allList(); };
  const saveVar = (e, body, says) => send('/actions/setup', body, 'var', (d) => { openVar(''); F.toast(says + waits(d.restart || []), true); hooks.saved(); });

  /* ---- the bars above everything */
  const waiting = () => { const out = []; for(const e of S.all.values()) if(e.restart){ const [k, id, f] = tabOf(e).split('|');
    if(k === 'links'){ const l = linkBy(id), wait1 = C.links.filter((x) => infoOf(x).waits).map((x) => x.name); if(!f) out.push(...(wait1.length ? wait1 : ['Connections'])); else { const d = l && fieldOf(l, f); out.push((l?.name || 'Connections') + ': ' + (d ? d.label.toLowerCase() : about(e.name).says.replace(/\.$/, ''))); } continue; }
    out.push(e.name === 'routes' ? 'Kinds of work: what starts them' : !k || k === 'kinds' ? e.name : ({limits: 'Limits', any: 'Repos', display: 'Display'}[k] || C[k === 'work' ? k : 'modules'].find((m) => m.id === id)?.name || PLACE[k]) + ': ' + LABEL[f]); } return [...new Set(out)]; };
  // Without something on the host that starts the broker again there is only the command.
  const longest = (r) => r.minutes ? ', the longest can take ' + plural(r.minutes, 'more minute') : '', lost = (r) => r.saved ? '' : ' The queue is not saved on this broker, so ' + (r.waiting ? (r.waiting === 1 ? 'the waiting ticket is' : 'the ' + r.waiting + ' waiting tickets are') : 'tickets that wait then are') + ' lost in a restart.';
  function restartBar(){
    const l = waiting(), r = S.restart;
    if(r?.gone) return '<div class="note wait slim"><span class="rst"></span><div><b>The broker is not back yet</b><span>It has not answered for a minute. Start it again on the host:</span></div><div class="na rcmd">' + cmd(RESTART_COMMAND) + '</div></div>';
    if(r?.going) return '<div class="note wait slim"><span class="spin"></span><div><b>' + (r.leaving ? 'The broker restarts now' : 'Restarts when the running work is done') + '</b><span>' + (r.leaving ? 'It is back in a moment.' : (r.runs ? plural(r.runs, 'run') + (r.runs === 1 ? ' is' : ' are') + ' left' + longest(r) : 'No run is left') + '. ' + (r.saved ? 'New tickets wait in the queue.' : lost(r).trim())) + '</span></div>' + (r.leaving ? '' : '<div class="na">' + btn('nogo', 'Cancel the restart') + '</div>') + '</div>';
    if(!l.length) return ''; const head = '<div class="note wait slim"><span class="rst"></span><div><b>' + (l.length === 1 ? '1 change waits' : l.length + ' changes wait') + ' for a restart</b><span>' + esc(l.join('; ')) + '. ';
    if(r?.possible) return head + (r.runs ? plural(r.runs, 'run') + (r.runs === 1 ? ' is' : ' are') + ' working' + longest(r) + '.' : 'No run is working.') + lost(r) + '</span></div><div class="na">' + btn('restart', r.runs ? 'Restart when they are done' : 'Restart now', 'pri') + '</div></div>';
    return head + 'A restart stops the runs that are working, so look at Now first. Then run this on the host:</span></div><div class="na rcmd">' + cmd(RESTART_COMMAND) + '</div></div>';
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
    if(!S.first || S.old) return ''; const v = (n) => S.all.get(n), to1 = (job) => { const x = linksFor(job)[0]; return x ? 'jump|links|' + x.id + '|' + (provOf(x).fields?.[0]?.f || '') : 'goadd|conn ' + job; }, l = [['Connect your code', 'Where your repos are', items('account').length > 0, to1('code')], ['Connect your tickets', 'What starts the work', linksFor('tickets').some((x) => !unfinished(x)), to1('tickets')],
      ['Add a model', 'A login, your own server or an API key', C.models.some((m) => m.on), 'jump|models||'], ['Add a repo', 'Where workers may work', C.repos.length > 0, 'goadd|repo']], n = l.filter((x) => x[2]).length;
    return '<div class="card fs"><div class="fsh"><h3>' + (n === 4 ? 'All set' : 'Four steps to the first run') + '</h3><p class="sub">' + (n === 4 ? 'Give a ticket the label ' + tag(v('CODE_ROW_LABEL')?.value || 'eph:code-change') + ' and a worker starts.' : n + ' of 4 done') + '</p></div><ol>' + l.map(([a, b, ok, to], i) => '<li><button type="button" data-a="' + to.slice(0, to.indexOf('|')) + '" data-v="' + esc(to.slice(to.indexOf('|') + 1)) + '">' + (ok ? st('ok') + '<span class="vh">Done:</span>' : '<span class="stn">' + (i + 1) + '</span>') + '<span><b>' + a + '</b><span class="sub">' + b + '</span></span></button></li>').join('') + '</ol></div>';
  }

  /* ---- the page around it */
  const VIEW = {repos: [reposTable, reposPanel], work: [workTable, workPanel], models: [modelsTable, modelsPanel], links: [linksTable, linksPanel], modules: [modulesTable, modulesPanel]}, tabs = () => TABS.filter(([t]) => t === 'access' ? hooks.access() : S.full !== false || ['work', 'modules', 'display'].includes(t));
  const topRow = () => S.tab === 'repos' ? '<div class="bar at one"><p class="sub">Where workers may work, and what happens with what they make.</p><div class="atr">' + btn('add', 'Add a repo', 'pri', 'repo', usable() ? '' : 'disabled') + '</div></div>' : S.tab === 'links' ? '<div class="bar at one"><p class="sub">What the broker talks to.</p><div class="atr">' + btn('add', 'Add a connection', 'pri', 'conn', usable() ? '' : 'disabled') + '</div></div>' : S.tab === 'modules' ? '<div class="bar at one"><p class="sub">Programs that add a page to this dashboard.</p></div>'
    : S.tab === 'models' ? '<div class="bar at one"><p class="sub">What workers may run on.</p><div class="atr">' + btn('add', 'Add a model', 'pri', 'models', usable() ? '' : 'disabled') + '</div></div>'
    : S.tab === 'work' && S.full ? '<div class="bar at">' + seg('worktab', [['kinds', 'Kinds' + (S.old ? '' : ' <b>' + C.work.length + '</b>')], ['limits', 'Limits for all']], S.part, 'Work sections') + (S.part === 'kinds' && !S.old ? '<div class="atr">' + btn('check', 'Check a ticket') + btn('add', 'New kind of work', 'pri', 'kind', usable() ? '' : 'disabled') + '</div>' : '') + '</div>' : '';
  // Without the right for this page, or without a settings.json, the kinds are the tables below this page's part.
  const below = () => S.tab === 'work' && S.part === 'kinds' && (S.full === false || !!S.old);
  function body(){
    if(S.tab === 'access') return ''; if(S.full === null) return S.fault ? '' : loading;
    if(S.full === false) return S.tab === 'work' ? hooks.kinds() ? '' : '<div class="card"><p class="empty">Your role does not include changing the settings of workers.</p></div>' : S.tab === 'display' ? browserCard() : split(VIEW.modules);
    if(below()) return hooks.kinds() ? '' : '<div class="card"><p class="empty">The kinds of work could not be loaded.</p></div>';
    if(S.old) return S.tab === 'display' ? browserCard() : oldFiles();
    return S.tab === 'work' && S.part === 'limits' ? limitsForm() : S.tab === 'display' ? '<div class="stack">' + displayForm() + browserCard() + '</div>' : S.tab === 'all' ? allView() : split(VIEW[S.tab]);
  }
  const split = (v) => { const p = wide.matches ? v[1]() : ''; return '<div class="cols' + (p || !wide.matches ? '' : ' one') + '">' + v[0]() + (p ? '<div class="card grow" id="set-side">' + p + '</div>' : '') + '</div>'; };
  function draw(){
    const less = S.full === false ? '<p class="sub less">Repos, limits and every other setting are for people with the permission <code>broker.setup</code>. Without access rules those are the names in <code>BROKER_ACCESS_ADMIN</code> on the host.</p>' : '';
    const card = onCard(), nav = card ? '' : '<nav class="subtabs d-only" role="tablist" aria-label="Settings sections">' + tabs().map(([v, t]) => '<a id="tab-settings-' + v + '" role="tab" href="#settings/' + v + '" aria-controls="' + (v === 'access' ? 'settings-access' : 'settings-panel') + '" aria-selected="' + (v === S.tab) + '" tabindex="' + (v === S.tab ? 0 : -1) + '">' + t + '</a>').join('') + '</nav><div class="m-only setm">' + drop('settabs', words1(TABS, S.tab), '', 'Section') + '</div>';
    return nav + '<div class="sec acc" id="settings-panel"' + (S.tab === 'access' || card ? '' : ' role="tabpanel" aria-labelledby="tab-settings-' + S.tab + '"') + '>' + (inSheet() ? '' : badNote()) + (S.full ? (S.tab === 'access' ? '' : fileBar() + firstBar()) + restartBar() : '') + (card || S.old && S.tab !== 'work' ? '' : topRow()) + body() + (S.tab === 'access' ? '' : less) + '</div>';
  }

  /* ---- adding a repo: the same fields as in the panel, and only what can't be found out */
  function addKind(){
    const k = 'add', a = val(k), out = a.may === 'read' ? [] : parts(a.repos).map((id) => C.repos.find((r) => r.id === id)).filter((r) => r && !r.kinds.includes('code'));
    const lost = out.length ? ' <span class="warn">Comments on a merge request always go to ' + codeName() + ', also when another kind opened it. That kind may not work in ' + esc(andList(out.map((r) => r.name))) + ', so such a comment starts no run there.</span>' : '';
    return '<div class="side ac">' + group(text(k, 'name', 'Name', {ph: 'Weekly report'}) + text(k, 'about', 'What it does', {area: 1, ph: 'Writes down what changed this week'})) + group(startFields(k)) + group(pickOne(k, 'may', 'May do', {hint: sub1(MAY, a.may) + '.'}) + promptField(k))
      + group(pickOne(k, 'model', 'Model') + tokens(k, 'repos', 'Works in', {hint: a.may === 'read' ? 'Without a repo it only sees the ticket.' : 'To change code it needs at least one repo.' + lost}))
      + '<div class="acts"><p class="sub lt">' + clock + 'It starts counting after a restart' + (a.prompt === NEWTEXT || unsigned(a) ? ', once you signed its instructions' : '') + '.</p>' + saver(k, 'Make this kind', true) + '</div></div>';
  }
  function addBody(){
    if(adding('conn')) return connAdd(); if(adding('models')) return addModel(); const k = 'add', a = val(k), q = S.rq.trim(), all = items('repos').filter((r) => !r.named), hits = all.filter((r) => (r.path + ' ' + r.folder).toLowerCase().includes(q.toLowerCase())).slice(0, 60), r = a.forge || a.id ? a.fact : null, here = r && r.here, name = r ? base(a.forge || a.id) : '', wait = !S.lists.repos && !S.noList.repos;
    const dir = q.startsWith('/') && !C.repos.some((x) => x.id === q.replace(/\/+$/, ''));
    return '<div class="side ac">' + field('Repos the broker can see', '<input class="inp" type="search" id="rq" placeholder="Find a repo, or type a folder" aria-label="Find a repo, or type its folder on the host" autocomplete="off" spellcheck="false" value="' + esc(S.rq) + '"><div class="via pickl" role="radiogroup" aria-label="Repo">'
        + (dir ? '<button type="button" role="radio" aria-checked="' + (a.id === q) + '" data-a="addfolder" data-v="' + esc(q) + '"><b>' + esc(q) + '</b><span class="sub">Look in this folder on the host</span></button>' : '')
        + (hits.map((x) => '<button type="button" role="radio" aria-checked="' + (!!x.path && x.path === a.forge) + '" data-a="addrepo" data-v="' + esc(x.path) + '"><b>' + esc(x.path) + '</b><span class="sub">' + esc(x.about || (x.here ? 'There is a copy on the host' : 'No copy on the host yet')) + '</span></button>').join('') || (dir ? '' : '<p class="sub">' + (wait ? 'Asking GitLab…' : S.noList.repos && !all.length ? 'The list could not be loaded: ' + esc(S.noList.repos) + '. Type the folder of the repo on the host instead.' : all.length ? 'No repo is called that.' : 'There are no others. You can also type a folder on the host.') + '</p>')) + '</div>',
        {id: 'rq', hint: 'Another group? Add it under ' + lnk('jump', 'Connections', placeOf('REPO_CATALOG_NS')) + '.'})
      + (r ? group('<ul class="words">' + (here ? '<li>' + st('ok') + '<span>The host has a copy in <code>' + esc(a.id) + '</code></span></li>' : '') + (r.push === false ? '<li>' + st('ask') + '<span>The broker has no login that can push it yet</span></li>' : here && r.push ? '<li>' + st('ok') + '<span>The broker can push it</span></li>' : '')
          + (here ? '<li>' + st(r.found ? 'ok' : 'ask') + '<span>' + (r.found ? 'Tests found: ' + esc(r.found) : 'No tests found. Workers can’t check their own work here.') + '</span></li>' : '') + (r.branch ? '<li>' + st('ok') + '<span>Merges into ' + esc(r.branch) + ', its default branch</span></li>' : '') + '</ul>'
          + (here ? '' : '<div class="miss">' + st('ask') + '<div><b>' + (a.forge ? 'The host has no copy of it yet' : 'There is no repo in that folder') + '</b><p class="sub hint">Workers start from a copy on the host. ' + (a.forge ? 'Make one there. The folder is only a suggestion:' : 'Make one there, then look again.') + '</p>' + (a.forge ? cmd('git clone ' + (r.url || a.forge) + ' ' + a.id) : '') + btn('cloned', 'Look again') + '</div></div>'))
        + (here ? group(whoWorks(k) + (a.kinds.includes('issues') ? issues(k) : '') + merging(k)) : '') : '')
      + '<div class="acts">' + saver('add', r ? 'Add ' + esc(name) : 'Add a repo', !!here) + '</div></div>';
  }
  const guess = (r) => r.folder || (C.repos[0] ? C.repos[0].id.replace(/[^/]+$/, '') : '/srv/git/') + base(r.path);
  const choose = (r) => { put('add', (d) => { Object.assign(d, {id: guess(r), forge: r.path || '', name: base(r.folder || r.path), fact: r, test: r.tests || (r.here ? 'none' : '')}); const f = homeMap(); if(f) d[f] = d.kinds.includes('issues') ? r.path || '' : ''; }); render(); };
  const homeMap = () => maps().find((m) => m.p.maps.offer === 'repos')?.f;       // the connection where a repo's own issues are
  async function look(folder){
    await lists('folder', '&folder=' + encodeURIComponent(folder)); const f = items('folder')[0]; if(!f) return F.toast('That did not work: ' + (S.noList.folder || 'the broker does not answer') + '.');
    const known = items('repos').find((r) => r.path && r.path === (f.path || val('add').forge)); choose({...known, ...f, path: f.path || (known ? known.path : ''), folder});
  }

  /* ---- the checks before the broker's own. Every problem names its field, and shows there. */
  function problems(k, v){
    const out = [], L = (f) => String(v[f] ?? '').trim(), no = (f, s) => { if(!out.some((x) => x[1] === f)) out.push([k, f, s]); }, part = ['time', 'ctime', 'r1', 'r2', 'r3'];
    for(const f of Object.keys(RANGE)) if(f in v && L(f) && (typeOf(k) === 'links' ? fieldOf(v, f)?.as === 'num' : typeOf(k) !== 'work' || !same(v[f], stored(k)[f]))){ const [lo, hi] = RANGE[f], w = number(L(f)); if(w === null || !part.includes(f) && !Number.isInteger(w)) no(f[0] === 'r' ? 'r1' : f, 'This has to be a ' + (part.includes(f) ? '' : 'whole ') + 'number.'); else if(w < lo || w > hi) no(f[0] === 'r' ? 'r1' : f, w < lo && lo < 1 ? 'This has to be more than 0.' : 'This has to be ' + lo + ' to ' + hi.toLocaleString('en-US') + '.'); }
    if(typeOf(k) === 'repos'){
      const o = C.repos.find((r) => r.id !== v.id && parts(L('aka')).some((n) => parts(r.aka).includes(n) || r.name === n)); if(o) no('aka', o.name + ' already has that name.');
      if(v.kinds.includes('issues')){ for(const m of maps()){ const like = new RegExp(m.p.maps.like), g = parts(L(m.f)).find((x) => !like.test(x)); if(g) no(m.f, '“' + g + '” ' + m.p.maps.bad); } if(!maps().some((m) => L(m.f))) no(maps()[0]?.f || 'kinds', 'Pick whose issues come here, or untick Issue fixes.'); }
    }
    if(typeOf(k) === 'work'){
      const ch = (...fs) => k === 'add' || fs.some((f) => !same(v[f], stored(k)[f])), n = L('name').toLowerCase(), others = C.work.filter((x) => k === 'add' || x.id !== v.id);
      if(!n) no('name', 'It needs a name.'); else if(!/[a-z0-9]/i.test(n)) no('name', 'The name needs a letter or a number.'); else if(ch('name') && L('name').length > 60) no('name', 'A name has room for 60 characters.'); else if(ch('name') && others.some((x) => x.name.toLowerCase() === n)) no('name', 'There is already a kind with that name.');
      if(ch('about') && L('about').length > 200) no('about', 'This line has room for 200 characters.');
      if(!v.event && !v.site && ch('label', 'who', 'both')){
        for(const f of ['label', 'who']){ const o = L(f) && !v.both && others.find((x) => x[f] === L(f) && !x.both && (x.at || 'vikunja') === (v.at || 'vikunja')); if(o) no(f, o.name + ' already starts on that.'); }
        if(!L('label') && !L('who')) no('label', 'Pick a label or a person.' + (k === 'add' ? '' : ' To stop it for a while, turn off Start new runs.')); if(L('label') && parts(C.limits.hold).includes(L('label'))) no('label', L('label') + ' holds tickets back, so this would never start.');
      }
      if(v.id === REVIEW && ch('smallMax', 'bigMin') && (number(L('smallMax')) || 20) >= (number(L('bigMin')) || 400)) no('smallMax', 'Small has to stay under big.');
      if(ch('mail') && L('mail') && !/^[^@\s]+@[^@\s]+$/.test(L('mail'))) no('mail', 'An email address has an @.'); if(!v.built && !v.prompt) no('prompt', 'Pick the instructions.'); if(v.prompt === NEWTEXT && !L('text')) no('text', 'Write what the worker should do.');
      if(k === 'add'){ const x = parts(v.repos).find((r) => !C.repos.some((y) => y.id === r)); if(x) no('repos', '“' + x + '” is not under Repos yet. Add it there first.'); else if(v.may !== 'read' && !L('repos')) no('repos', 'To change code it needs a repo.'); }
    }
    if(typeOf(k) === 'links') connProblems(v, L, no);
    if(k === 'limits' && !same(v.hold, stored(k).hold)){ const o = C.work.find((x) => x.label && parts(v.hold).includes(x.label)); if(o) no('hold', o.label + ' starts ' + o.name + ', so it can’t hold tickets back.'); }
    if(k === 'modules' && !L('name')) no('name', 'It needs a name.');
    if(typeOf(k) === 'models') modelProblems(k, v, L, no);
    if(k === 'pick'){ if(!v.dflt) no('dflt', 'Pick the model.'); const gone = parts(v.chain).find((n) => !C.models.some((m) => m.id === n)); if(v.full && !v.chain) no('chain', 'Pick a fallback model, or turn the fallback off.'); else if(gone) no('chain', gone + ' is not in the table of models. Take it out.'); }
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

  /* ---- Work: why does this ticket not start? The broker answers, by the rules of a real start (ticket_check.py). The words are here. */
  let chkSoon = 0, chkAsk = 0;
  const stamp = (s) => { const t = new Date(s * 1000); return (t.toDateString() === new Date().toDateString() ? '' : t.toLocaleDateString('en-US', {month: 'short', day: 'numeric'}) + ', ') + t.toLocaleTimeString('en-US', {hour: 'numeric', minute: '2-digit'}); };
  async function checkNow(){
    clearTimeout(chkSoon); const ask = ++chkAsk, q = S.chk.trim(); S.chkd = null; if(q) render();
    const {code, data} = await post('/actions/setup-check', {ticket: q}); if(ask !== chkAsk || S.open !== 'check') return;
    S.chkd = code === 200 ? data : {why: data.error}; if(code === 200 && !data.ticket && data.list.length + !q) S.chkl = data.list; render();
  }
  function answer(a){
    const no = (text1, label, to) => ({st: 'fail', text: text1, label, to}), w = C.work.find((x) => x.id === a.kind), kind = esc(w?.name || a.kind), r = C.repos.find((x) => x.id === a.repo || a.repo && x.forge === a.repo), named = r ? esc(r.name) : tag(a.repo || a.detail), open = w ? ['Open ' + kind, 'work|' + a.kind + '|'] : ['', ''];
    const cant = (why) => no(kind + ' would take it, but can’t start: ' + why + '.', ...open), all = C.limits.all || S.all.get('CONCURRENCY')?.default || 1;
    switch(a.stop){
      case 'held': return no('It has the label ' + tag(a.detail) + ', which holds tickets back.', 'Labels that hold a ticket', 'limits||hold');
      case 'done': return no('It is closed, and a closed ticket starts nothing.');
      case 'unread': return no('The broker can’t trust what it reads about its labels and people: ' + esc(a.detail) + '.');
      case 'nokind': return no('It has no label that starts a kind of work, and it is assigned to nobody who does.', 'Kinds of work', 'work|general|label');
      case 'live': return {st: 'ok', text: 'A worker is on it now.'};
      case 'finished': return no('A worker finished it already. It starts again when a person changes the ticket, or with Run again on its page.');
      case 'tries': return no('It failed ' + esc(a.detail) + ' times in a row, so the broker gave up. Press Run again on the ticket’s page to start over.', 'When it gives up', 'limits||tries');
      case 'unsigned': return cant(w && unsigned(w) ? (promptOf(w).state === 'new' ? 'it waits for your signature' : 'its instructions changed, sign them again') : 'its instructions are not signed');
      case 'login': { const name = 'the ' + esc(words1(LOGINS, a.detail)) + ' login is used up', t = stamp(a.until);
        return {st: 'ask', text: kind + ' takes it, but it waits: ' + name + (a.known ? ' until ' + t + '.' : '. The broker tries again at ' + t + '.'), label: 'Fallback models', to: 'pick||chain'}; }
      case 'paused': return cant('paused');
      case 'draining': return no('New runs are paused. Turn off Pause new runs, on Now.');
      case 'recovery': return no('The broker waits for you to decide about another run first, under Needs you on Now.');
      case 'journal': return no('The broker can’t write its journal on the host, so nothing starts. Its log says why.');
      case 'norepo': return no('It doesn’t say which repo. Add a line like <code>repo:' + esc((reposOf(a.kind)[0] || C.repos[0] || {name: 'name'}).name) + '</code> to the ticket' + (C.any.find ? ', or a name you gave a repo.' : '.'), 'How a repo is found', 'any||find');
      case 'deny': return no(named + ' is under Never touch, as ' + tag(a.detail) + '.', 'Never touch', 'any||deny');
      case 'repo': { const have = C.repos.find((x) => [x.id, x.forge, x.name].includes(a.detail)); return have ? no(kind + ' may not work in ' + esc(have.name) + '.', 'Open ' + esc(have.name), 'repos|' + have.id + '|kinds') : no('The repo ' + tag(a.detail) + ' is not in the list.', 'Repos', 'repos||'); }
      case 'kind': { const have = C.repos.find((x) => [x.id, x.forge, x.name].includes(a.detail)); return have ? no(kind + ' may not work in ' + esc(have.name) + '.', 'Open ' + esc(have.name), 'repos|' + have.id + '|kinds') : no(kind + ' may not work in ' + tag(a.detail) + '.', ...open); }
      case '': if(!a.model && w?.queued) return no('There is no model yet.', 'Models', 'models||');
        return {st: 'ok', text: 'It starts ' + kind + (a.repo ? ' in ' + (r ? named : tag(a.repo)) : '') + (a.model ? ' with ' + esc(a.model) : '') + (w && !w.queued ? '.' : +all === 1 ? ', as soon as no other run is at work.' : ', as soon as one of the ' + esc(all) + ' runs is free.')};
    }
    return cant(esc(a.detail.replace(/\.$/, '') || 'its log on the host says why'));
  }
  function checkBody(){
    const d = S.chkd, one = d?.ticket, a = one && answer(d), l = S.chkl || [], q = S.chk.trim(), hits = !one ? (d?.list && q ? d.list : l) : l.some((t) => t.id === one.id) ? l : [one, ...l];
    const none = d?.why ? esc(d.why.replace(/^./, (c) => c.toUpperCase()).replace(/\.?$/, '.')) + (d.ticket === null ? ' A number or a link still works.' : '') : !d ? 'Looking…' : d.limited && !q ? 'Type the number of a ticket or its link.' : d.limited ? 'The tracker has no ticket like that, or your role doesn’t show it.' : 'The tracker has no ticket like that.';
    return '<div class="side ac">' + field('Ticket', '<input class="inp" id="chk" value="' + esc(S.chk) + '" placeholder="Number, link or words from the title" autocomplete="off" spellcheck="false">', {id: 'chk'})
      + '<div role="status">' + (a ? '<div class="ans"><b>#' + esc(one.id) + ' ' + esc(one.title) + '</b><p>' + st(a.st) + '<span>' + a.text + (a.to ? ' ' + lnk('jump', a.label, a.to) : '') + (waiting().length ? ' <span class="s2">Changes that wait for a restart don’t count yet.</span>' : '') + '</span></p></div>' : '') + '</div>'
      + '<div class="via pickl" role="group" aria-label="Tickets">' + (q && d && !one && !d.list?.length ? '' : hits.map((t) => '<button type="button" data-a="chk" data-v="' + esc(t.id) + '"' + (t.id === one?.id ? ' aria-current="true"' : '') + '><b>#' + esc(t.id) + ' ' + esc(t.title) + '</b><span class="sub">' + esc(t.labels.join(', ')) + '</span></button>').join('')).replace(/^$/, '<p class="sub">' + none + '</p>') + '</div></div>';
  }

  /* ---- what the buttons do */
  const setIn = (d, path, v) => { const p = path.split('.'), l = p.pop(); p.reduce((o, x) => o[x], d)[l] = v; }, where = (t, p) => '#settings/' + t + (p ? '/' + p : ''), to = (hash) => { if(location.hash === hash) show1(); else location.hash = hash; };
  const openVar = (n) => { Object.assign(S, {openVar: n, evv: undefined, evk: '', evErr: ''}); };
  const jump = (v, then) => { const [k, id, f] = v.split('|'), tab = {limits: 'work', kinds: 'work', any: 'repos', pick: 'models'}[k] || k; if(k === 'links' && id && !linkBy(id)) return actions.goadd('conn ' + (PROVIDERS().find((p) => p.id === id)?.job || ''), null, id);
    leave(() => { F.hush(); S.add = null; S.res = null; if(id || k === 'work') S.pick[k] = id || 'code'; S.hit = f ? k + '|' + (k === 'pick' && f !== 'dflt' && !C.pick.full ? 'full' : f) : '';
      // Messages have one way to be sent. A link to a field of another way picks that one, and nothing is saved by it.
      if(k === 'links' && f && f !== 'p' && !fieldOf(stored(k), f)){ const l = stored(k), p = jobOf(l).pick && PROVIDERS().find((x) => x.job === provOf(l).job && (x.fields || []).some((d) => d.f === f)); if(p) put(k, (d) => { d.p = p.id; }); } S.open = listOf[k] && (id || f) && C[k].length && !wide.matches ? 'set' : ''; if(!S.open) F.close(); if(typeof then === 'function') then(); to(where(tab, tab !== 'work' ? '' : k === 'limits' ? k : 'kinds')); }); };
  const actions = {
    copy(t){ navigator.clipboard?.writeText(t).catch(() => {}); F.toast('Copied.'); }, again(){ start(); },
    settabs(v, b){ F.menu(b, tabs().map(([k, t]) => ({v: k, t})), S.tab, (k) => { location.hash = where(k); }); }, worktab(v){ location.hash = where('work', v); },
    setsel(v){ const k = S.tab; if(stored(k).id === v && (S.open || wide.matches)) return; leave(() => { F.hush(); S.res = null; S.pick[k] = v; S.open = 'set'; S.hit = ''; render(); if(!wide.matches) F.dialog.scrollTop = 0; }, [k]); },
    jump, setsave(k){ saveForm(k); }, setback(k){ forget(k); render(); }, setflip(v){ const [k, f] = v.split('|'); put(k, (d) => { d[f] = !d[f]; }); recheck(k); render(); },
    // Asks the address which API it speaks and which models it has. Only what is empty or wrong is filled in from the answer.
    async mtest(k){
      if(S.res?.id === resKey(k) && !S.res.st) return; const m = val(k), mark = S.res = {id: resKey(k), st: '', text: ''}, own = m.via === 'own'; render();
      const {code, data} = await post('/actions/setup-model-test', own ? {via: m.via, url: m.url.trim(), secret: m.secret} : {via: m.via}); if(S.res !== mark) return;
      if(code === 200 && data.speaks?.length){ S.found[m.url] = data.models; if(!data.speaks.includes(m.tool) || !m.real && data.models.length) put(k, (d) => { if(!data.speaks.includes(d.tool)) d.tool = data.speaks[0]; if(!d.real) d.real = data.models[0] || ''; }); }
      S.res = {id: mark.id, ...(code === 200 ? {st: data.st, text: data.text} : {st: 'fail', text: String(data.error).replace(/^./, (c) => c.toUpperCase()).replace(/\.?$/, '.')})}; recheck(k); render();
    },
    modeldrop(v){ const u = usedBy(v); if(u.length) return question(v + ' is still in use', 'Used by ' + andList(u) + '. Pick another model there first.', [['Close', 'pri']]);
      question('Remove ' + v + '?', C.models.find((m) => m.id === v)?.secret ? 'Its secret stays on the host.' : 'Runs that work with it now finish.', [['Keep it', ''], ['Remove ' + esc(v), 'bad', () => { S.open = ''; F.close(); forget('models'); send('/actions/setup', withoutModel(v, S.view), 'models', () => { F.toast('Saved: removed the model ' + v + '.', true); hooks.saved(); }); }]]); },
    setpick(v, b){ const [k, f] = v.split('|'), l = optionsOf(k, f).map((o) => o.head ? o : {v: o[0], t: o[1], s: o[2] || '', off: !!o[3]}); F.menu(b, f === 'pin' || f === 'rpin' ? [l[0], {head: 'Always this one, a ticket can’t change it'}, ...l.slice(1)] : l, val(k)[f], (x) => { put(k, (d) => { if(f === 'via' && d.via !== x) d.real = ''; if(f === 'prompt') d.text = x === NEWTEXT ? promptOf(d)?.text || d.text : ''; d[f] = x; if(f === 'may' && !d.built){ d.base = MAY.some((m) => m[0] === x) ? x : d.base; const p = items('prompts').find((y) => y.name === d.prompt); if(p?.may !== x && d.prompt !== NEWTEXT) d.prompt = textFor(x); } }); recheck(k); render(); }, l.length > 9); },
    // A pick from what the broker already knows, that also takes a new value typed into the search
    combo(v, b){
      const [k, f] = v.split('|'), c = pickOf(k, f), cur = val(k)[f], none = c.none(k, f), src = c.src ? c.src(k) : !c.list || val(k).at ? [] : c.own ? items(c.list).map((x) => [x.name, x.name]) : names(c.list), own = cur && !src.some((o) => o[0] === cur) ? [[cur, cur]] : [];
      const first = c.src && /^Pick/.test(none) ? [] : [{v: '', t: none, s: c.list || c.own || c.src ? '' : 'The default'}];         // a model needs an address and a name
      F.menu(b, [...first, ...[...src, ...own].map((o) => ({v: o[0], t: o[1] || o[0], s: o[2] || ''}))], cur, (x) => { put(k, (d) => { d[f] = x; if(f === 'label' && !c.own) d.own = true; }); recheck(k, f); render(); }, true, c.make);
    },
    blt(f){ S.seen[f] = !S.seen[f]; render(); },
    kindrepo(v, b){ const x = tickOf(v); F.menu(b, C.repos.filter((r) => !r.kinds.includes(x)).map((r) => ({v: r.id, t: r.name, s: r.forge})), null, (id) => jump('repos|' + id + '|kinds', () => { put('repos', (d) => tick(d, x)); })); },
    kinddrop(v){ const w = C.work.find((x) => x.id === v); question('Delete ' + w.name + '?', 'Its running work finishes. Tickets that wait for it don’t start any more. Old runs stay in the list.', [['Keep it', ''], ['Delete it', 'bad', () => { S.open = ''; F.close(); forget('work'); send('/actions/setup', dropWork(w, C, S.all), 'work', (d) => { S.pick.work = 'code'; F.toast('Saved: deleted the kind of work ' + w.name + waits(d.restart || []), true); hooks.saved(); lists('kinds'); render(); }); }]]); },
    async read(v){ await lists('prompt', '&prompt=' + encodeURIComponent(v)); const p = items('prompt')[0]; if(!p) return F.toast('That did not work: ' + (S.noList.prompt || 'the broker does not answer') + '.');
      question(promptName(v), '', [['Close', 'pri']], '<p class="sub">' + signWord(p.state) + ' <code>' + (p.at || 'prompts/') + esc(v) + '.md</code></p><pre tabindex="0">' + esc(p.text) + '</pre>'); },
    async signed(v){ await lists('kinds,prompts'); const l = C.work.filter((w) => w.prompt === v), w = items('prompts').find((p) => p.name === v); if(w?.state !== 'ok') return F.toast(S.noList.prompts ? 'That did not work: ' + S.noList.prompts + '.' : 'Not signed yet. Run the command on the host first.');
      const now = l.every((x) => items('kinds').some((y) => y.id === x.id && y.prompt === v)), many = l.length > 1; F.toast('Signed. ' + andList(l.map((x) => x.name)) + (now ? ' can start.' : (many ? ' count' : ' counts') + ' after a restart.')); },
    repokind(v){ const [k, id] = v.split('|'); put(k, (d) => tick(d, id)); recheck(k); render(); },
    repodrop(v){ const r = C.repos.find((x) => x.id === v); question('Remove ' + r.name + '?', 'Runs that work in it now finish. Tickets that wait for it don’t start any more. The repo itself stays as it is.', [['Keep it', ''], ['Remove ' + esc(r.name), 'bad', () => { S.open = ''; F.close(); forget('repos'); send('/actions/setup', without(r, S.all, C), 'repos', (d) => { F.toast('Saved: removed the repo ' + r.name + waits(d.restart || []), true); hooks.saved(); }); }]]); },
    // v: repo, kind, models or conn, and for a connection what it is for. `pick`: the provider that is picked already.
    check(){ leave(() => { F.hush(); Object.assign(S, {chk: '', chkd: null, chkl: null, add: null, res: null, hit: '', open: 'check'}); render(); checkNow(); }); }, chk(v){ S.chk = v; F.dialog.scrollTop = 0; checkNow(); },
    add(v, b, pick){ const [t, job = ''] = (v || 'repo').split(' '); leave(() => { F.hush(); S.rq = ''; S.hit = ''; S.fault = ''; S.res = null; S.add = {t, job}; S.open = 'add'; put('add', () => {}); render(); if(pick) actions.addprov(pick); }); },
    goadd(v, b, pick){ const tab = v?.startsWith('conn') ? 'links' : 'repos', go = () => actions.add(v, b, pick); if(S.tab === tab) return go(); leave(() => { F.hush(); S.open = ''; F.close(); location.hash = where(tab); setTimeout(go, 0); }); },
    addprov(v){ const p = PROVIDERS().find((x) => x.id === v), {job} = val('add'); S.errs = []; put('add', (d) => { for(const f of Object.keys(d)) delete d[f]; Object.assign(d, p ? {...newLink(p, p.starts ? freeName(p.name) : p.name, S.all), job} : {id: '', p: '', job, name: ''}); }); render(); F.dialog.scrollTop = 0; F.dialog.querySelector(p ? '.inp' : '.pickl button:not(:disabled)')?.focus(); },
    focus(id){ const e = $(id); e?.scrollIntoView({block: 'center'}); e?.focus({preventScroll: true}); },
    async test(id){
      const l = val('links'), say = (st1, t) => { S.res = {id, st: st1, text: t}; render(); }, miss = missing(l); if(mine('links')) return say('ask', 'Save your changes first, then test.'); if(miss.length) return say('fail', 'Not yet: ' + andList(miss) + (miss.length > 1 ? ' are' : ' is') + ' missing on the host.');
      say('', 'Asking the other side…'); const {code, data} = await post('/actions/setup-test', {name: id}); if(S.res?.id !== id) return; const p = provOf(l), n = p.noun;
      S.res = code === 200 ? {id, st: 'ok', text: data.says + (n && p.maps && !ownRepos(l).length ? ' Now say which repo its ' + n + 's belong to.' : n && nobody(l) ? ' Now say whose ' + n + 's start work.' : '')} : {id, st: code === 409 ? 'ask' : 'fail', text: String(data.error || 'It did not work').replace(/^./, (c) => c.toUpperCase()).replace(/[^.]$/, '$&.')}; await load();
    },
    linkdrop(id){ const l = linkBy(id); question('Remove ' + l.name + '?', 'Nothing from there starts work any more. Running work finishes. The secrets stay on the host.', [['Keep it', ''], ['Remove it', 'bad', () => { S.open = ''; F.close(); forget('links'); send('/actions/setup', dropLink(l, S.all), 'links', (d) => { F.toast('Saved: removed the connection ' + l.name + waits(d.restart || []), true); hooks.saved(); }); }]]); },
    addrepo(v){ choose(items('repos').find((r) => r.path === v)); }, addfolder(v){ look(v); }, cloned(){ look(val('add').id); },
    tkx(v){ const i = v.indexOf('|', v.indexOf('|') + 1), id = v.slice(0, i); tkSet(id, tkHave(id).filter((x) => x !== v.slice(i + 1))); tkShut(); },
    restart(){ const r = S.restart, go = () => setRestart('start', r); if(r.saved || !r.waiting) return go();
      question('Restart and lose the queue?', 'This broker doesn’t save its queue, so ' + (r.waiting === 1 ? '1 waiting ticket is' : r.waiting + ' waiting tickets are') + ' lost. Running work finishes first.', [['Don’t restart', ''], ['Restart and lose ' + (r.waiting === 1 ? 'it' : 'them'), 'bad', go]]); },
    nogo(){ setRestart('cancel'); },
    async reload(v){ await hooks.reload(v); render(); }, rpadd(){ put('display', (d) => { d.replies.push({b: '', t: ''}); }); render(); $(fid('display', 'replies.' + (val('display').replies.length - 1) + '.b')).focus(); }, rpx(i){ put('display', (d) => { d.replies.splice(i, 1); }); recheck('display'); render(); },
    mark(v){ hooks.mark(v); render(); }, theme(v){ hooks.theme(v); render(); },
    allat(v, b){ F.menu(b, FILTERS.map(([k, t]) => ({v: k, t, s: plural([...S.all.values()].filter((e) => k === 'all' || (k === 'changed' ? isChanged(e) : group3(e) === k)).length, 'setting')})), S.at, (k) => { Object.assign(S, {at: k, q: ''}); openVar(''); render(); }); },
    sec(v){ S.sec = S.sec === v ? '' : v; openVar(''); paintAll(); again1('sec', v); }, var(v){ openVar(S.openVar === v ? '' : v); paintAll(); (S.openVar && ($('evk') || $('evi')) || find1(S.openVar ? 'varpick' : 'var', v))?.focus({preventScroll: true}); },
    // A link from another tab opens the setting in the full list
    vargo(n){ S.q = n; openVar(n); render(); $('evi')?.focus({preventScroll: true}); },
    var1(v){ leave(() => { F.hush(); Object.assign(S, {add: null, open: '', q: '', at: isHost(S.all.get(v)) ? 'host' : 'here', sec: about(v).group, hit: 'var:' + v}); F.close(); if(!isHost(S.all.get(v))) openVar(v); to(where('all')); }); },
    varflip(v){ const e = S.all.get(v); S.evv = !(S.evv ?? e.value ?? e.default); paintAll(); $('evi').focus({preventScroll: true}); },
    varpick(v, b){ const e = S.all.get(v); F.menu(b, e.choices.map((x) => ({v: x, t: x || 'nothing'})), S.evv ?? e.value ?? '', (x) => { S.evv = x; paintAll(); again1('varpick', v); }); },
    varsave(n){
      const e = S.all.get(n); let v = e.type === 'flag' ? S.evv ?? !!(e.value ?? e.default) : e.type === 'choice' ? S.evv ?? e.value ?? '' : $('evi').value.trim(), bad = '', name = n;
      if(e.type === 'int' || e.type === 'num'){ if(v === '') return actions.varback(n); const read1 = number(v); if(read1 === null) bad = 'This has to be a number' + (about(n).unit ? ' of ' + (about(n).unit === '%' ? 'percent' : about(n).unit) : '') + '.'; else v = read1; }
      if(e.type === 'object' || e.type === 'list'){ S.evv = v; if(v === '') return actions.varback(n); try { v = JSON.parse(v); } catch(x){ bad = 'This isn’t valid JSON yet.'; } }
      if(e.type === 'names' || e.type === 'labels'){ S.evv = v; v = parts(v); }
      if(n.includes('<ROW>')){ const row1 = S.evk.trim().toUpperCase().replace(/[^A-Z0-9]+/g, '_'); if(!/^[A-Z]/.test(row1)) bad = 'Say which kind of work it is for.'; name = n.replace('<ROW>', row1); }
      if(bad){ S.evErr = bad; if(e.type !== 'flag') S.evv = $('evi').value; paintAll(); return $('evi').focus(); }
      if(typeof v !== 'object' && !S.evv) S.evv = v; S.evErr = ''; saveVar(e, {set: {[name]: v}, reset: []}, 'Saved: changed ' + name);
    },
    varback(n){ const e = S.all.get(n); if(e.source !== 'settings.json'){ if(e.source === 'default'){ openVar(''); return paintAll(); } return saveVar(e, {set: {[n]: e.default ?? ''}, reset: []}, 'Saved: put ' + n + ' back to its default'); } saveVar(e, {set: {}, reset: [n]}, 'Saved: put ' + n + ' back to its default'); },
    move(){ send('/actions/setup-import', {hash: S.old.hash, choices: {}}, 'move', () => { S.old = null; F.toast('Done. From now on this page and settings.json are the same thing.'); hooks.saved(); lists('repos'); }); },
    stays(){ const by = new Map(); for(const s of S.old.skipped){ const e = S.all.get(s.name), w = e ? e.service ? 'The service on the host sets them' : WHY[e.where] || s.why : s.why; by.set(w, [...(by.get(w) || []), s.name]); }
      question(plural(S.old.skipped.length, 'setting') + (S.old.skipped.length > 1 ? ' stay' : ' stays') + ' on the host', '', [['Close', 'pri']], '<ul class="words">' + [...by].map(([w, l]) => '<li>' + st('off') + '<span><b>' + esc(w) + '.</b> ' + l.map((n) => '<code>' + esc(n) + '</code>').join(', ') + '</span></li>').join('') + '</ul><p class="sub">They keep working from there. All of them are listed under All settings, Only on the host.</p>'); },
    undo(){ send('/actions/setup-undo', {}, 'undo', () => { F.toast('Undone.'); hooks.saved(); lists('repos'); lists('kinds,prompts'); }); },
    close(){ const shut = () => { S.open = ''; S.hit = ''; F.close(); S.add = null; render(); }; leave(shut, [S.add ? 'add' : S.tab]); }
  };
  const find1 = (a, v) => [...host.querySelectorAll('[data-a="' + a + '"]')].find((e) => e.dataset.v === v), again1 = (a, v) => find1(a, v)?.focus({preventScroll: true});

  /* ---- drawing. The panel is beside the list on a wide screen, and a sheet on every other one. */
  function drawn(){
    const add = S.open === 'add', set = S.open === 'set' && !wide.matches && VIEW[S.tab] && stored(S.tab);
    if(add) F.sheet(F.head(adding('kind') ? 'New kind of work' : adding('conn') ? 'Add a connection' : adding('models') ? 'Add a model' : 'Add a repo') + sheetNote() + (adding('kind') ? addKind() : addBody())); else if(S.open === 'check') F.sheet(F.head('Check a ticket') + checkBody()); else if(set) F.sheet(F.head(nameOf(stored(S.tab))) + sheetNote() + VIEW[S.tab][1]()); else { S.open = ''; F.close(); }
    paintErrs();
  }
  const F = frame(host, {draw, acts: actions, drawn}), paint = F.render;
  // frame.js keeps the focus on a button. What is typed in keeps it too, with the cursor where it was.
  function render(){
    if(!seen()) return; const f = document.activeElement, id = f?.id && (host.contains(f) || F.dialog.contains(f)) ? f.id : '', at = id && 'selectionStart' in f ? [f.selectionStart, f.selectionEnd] : null, typed = id === 'evi' || f?.matches?.('.tks input') ? f.value : null, scroll = F.dialog.scrollTop, was = F.dialog.open;
    if(started && below() !== S.below) hooks.shown(S.tab, S.below = below());
    tkBusy = true; paint(); tkBusy = false; if(was) F.dialog.scrollTop = scroll; const e = id && $(id); if(!e) return; if(typed !== null && 'value' in e) e.value = typed; e.focus({preventScroll: true}); if(at && at[0] !== null) try { e.setSelectionRange(...at); } catch(x){ /* not a text box */ }
  }
  F.render = render;

  const typing = (e) => { const t = e.target;
    if(t.id === 'evq'){ S.q = t.value; paintAll(); return; } if(t.id === 'evi' || t.id === 'evk'){ if(S.evErr){ S.evErr = ''; t.closest('.eve').querySelector('.err')?.remove(); } S[t.id === 'evi' ? 'evv' : 'evk'] = t.value; return; } if(t.id === 'rq'){ S.rq = t.value; render(); return; } if(t.id === 'chk'){ S.chk = t.value; clearTimeout(chkSoon); chkSoon = setTimeout(checkNow, 400); return; } if(isTk(e)) return tkOpen(t);
    if(!t.dataset.k) return; const {k, f} = t.dataset, was = val(k)[f]; if(t.matches('[rows="1"]') && /\n/.test(t.value)) t.value = t.value.replace(/\s*\n\s*/g, ' '); put(k, (d) => setIn(d, f, t.value)); if(f === 'url' && typeOf(k) === 'links') follow(k, was);
    // The label follows the name until somebody picks one.
    if(k === 'add' && adding('kind') && f === 'name' && !val(k).own){ put(k, (d) => { d.label = slug(d.name) ? 'eph:' + slug(d.name) : ''; }); recheck(k); return render(); } if(S.errs.some((x) => x[0] === k)){ recheck(k); paintErrs(); } const b = t.closest('dialog') || host, a = b.querySelector('[data-acts="' + k + '"]'); if(a) a.innerHTML = actsIn(k); };
  const left = (e) => { const t = e.target; if(!t.dataset?.k || !t.isConnected || !val(t.dataset.k)) return; const f = t.dataset.f; if(f.startsWith('replies')) return; recheck(t.dataset.k, f); paintErrs(); };
  const enter = (e) => { if(e.key !== 'Enter' || e.isComposing || !e.target.matches('input.inp,textarea[rows="1"]')) return; if(e.target.matches('textarea')) e.preventDefault(); if(['evi', 'evk'].includes(e.target.id)) return actions.varsave(S.openVar); const k = e.target.dataset.k; if(k && (mine(k) || k === 'add')) saveForm(k); };
  for(const p of [host, F.dialog]){ p.addEventListener('input', typing); p.addEventListener('focusout', left); p.addEventListener('keydown', enter); }

  /* ---- the address says which tab. Old addresses still work. */
  const OLD = {workers: 'work', groups: 'work', kinds: 'work', limits: 'work'};
  const wanted = () => { const [, a = '', b = ''] = location.hash.split('/'); const t = OLD[a] || a; return [tabs().some(([x]) => x === t) ? t : S.full === false ? 'work' : 'repos', a === 'limits' || b === 'limits' ? 'limits' : 'kinds']; };
  function show1(){
    if(!seen()) return; const [t, p] = wanted(), move = () => { const other = t !== S.tab || p !== S.part; if(other && !S.hit) S.open = S.add ? S.open : ''; S.tab = t; S.part = S.full === false ? 'kinds' : p; hooks.shown(S.tab, S.below = below()); const link = host.querySelector('.fst')?.contains(document.activeElement); render(); hit(); if(link) [...host.querySelectorAll('[role=tab][aria-selected=true],.setm .dd')].find((e) => e.offsetParent)?.focus(); };
    if((t !== S.tab || p !== S.part) && dirty().length && !S.hit){ const goal = location.hash; history.replaceState(history.state, '', where(S.tab, S.tab === 'work' ? S.part : '')); return leave(() => { location.hash = goal; }); }
    move();
  }
  function hit(){ if(!S.hit || S.full === null) return; if(S.hit.startsWith('var:')){ const e = host.querySelector('[data-ev="' + CSS.escape(S.hit.slice(4)) + '"]'); e?.scrollIntoView({block: 'center'}); $('evi')?.focus({preventScroll: true}); S.hit = ''; } else { toHit(); S.hit = ''; } }
  // changed(): what the dashboard knows may be new, it asks every few seconds. refresh(): somebody saved in another part.
  let on = false, last = ''; const known = () => JSON.stringify([hooks.modules(), hooks.access(), hooks.kinds(), hooks.models(), hooks.theme(), hooks.mark()]);
  addEventListener('hashchange', () => { if(!/^#settings(\/|$)/.test(location.hash)){ F.close(); dlg.close(); } });
  return {show(){ if(!on){ on = true; last = known(); start().then(show1); } show1(); }, changed(){ const now = known(); if(!on || now === last) return; last = now; take(); show1(); }, refresh(){ if(S.full) load(); }};
}
