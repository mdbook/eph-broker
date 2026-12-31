// settings-data.js: between the forms of the Settings page and the names in settings.json. read() makes the forms out of what
// GET /actions/setup and /actions/setup-lists answer, write() says which settings a changed form sets or resets. No page here.
import {LIMIT, NOTHING, find, readModels, writeModel, writePick} from './settings-models.js';
import {readWork, writeWork, writePlaces, placesNow, reposOfRoute, routesOf, workKeys, workPlace} from './settings-work.js';

export const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
export const base = (folder) => folder.split('/').filter(Boolean).pop() || folder;
export const words = (v) => String(v ?? '').split(/[,\s]+/).filter(Boolean);
export const uniq = (l) => [...new Set(l)], trim = (p) => p.replace(/\/+$/, '');
const pairs = (v) => String(v ?? '').split(',').map((x) => x.trim()).filter(Boolean).map((x) => { const i = x.indexOf('='); return [x.slice(0, i).trim(), trim(x.slice(i + 1).trim())]; }).filter(([a]) => a);
export const paths = (v) => String(v ?? '').split(':').map((x) => x.trim()).filter(Boolean);
const names = (v) => String(v ?? '').split(/[,:\s]+/).filter(Boolean);
export const obj = (v) => v && typeof v === 'object' && !Array.isArray(v) ? v : {};
const minutes = (s) => s === undefined || s === null || s === '' ? '' : String(+(s / 60).toFixed(3));
const text = (v) => v === undefined || v === null ? '' : String(v);
const TICKET = 'vikunja:task', SEEDS = 'CODE_REPO_RUNNER_SEEDS';
// What somebody typed in a number field: '' for nothing, null when it is no number. 1,000 and 1 000 are a thousand. The check
// of a form and its save both ask here, so they can't read the same text in two ways.
export function number(typed){
  const t = String(typed ?? '').trim(); if(!t) return '';
  return /^(\d+(\.\d+)?|\.\d+)$/.test(t) ? +t : /^[1-9]\d{0,2}([,\s])\d{3}(\1\d{3})*(\.\d+)?$/.test(t) ? +t.replace(/[,\s]/g, '') : null;
}
// The seconds that count for tickets while the field for them is empty
export const windowOf = (all, name, normal) => obj(all.get(name)?.value)[TICKET] ?? normal;
// What the Agents page offers while nobody chose anything: QUICK_REPLIES in viewer/server.py.
export const REPLIES = [{b: 'Ask for status', t: 'Reply with a short status: what you are doing now and what you are waiting on.'},
  {b: 'Wrap up', t: 'Wrap up at the next clean point and report what is done and what is left.'}, {b: 'Pause after this step', t: 'Pause after the current step and wait for my next message.'}];

/* ---- which setting a field changes: for the mistakes of the broker, for All settings, and for what waits for a restart */
export const FIELDS = {
  limits: {all: ['CONCURRENCY'], order: ['DISPATCH_PRIORITY'], time: ['constraints.wall_clock_s'], turns: ['constraints.max_turns'], ctime: ['constraints.wall_clock_by_capability'], cturns: ['constraints.max_turns_by_capability'],
    first: ['windows'], warm: ['windows'], hold: ['hold_labels'], tries: ['WORKER_TRY_LIMIT'], r1: ['API_OVERLOAD_RETRY_DELAYS_S'], r2: ['API_OVERLOAD_RETRY_DELAYS_S'], r3: ['API_OVERLOAD_RETRY_DELAYS_S'],
    save: ['WORKER_SAVE_COMMITS_ON_FAILURE'], again: ['WORKER_AUTO_CONTINUE_ON_WALL_CLOCK', 'WORKER_AUTO_SALVAGE_ON_WALL_CLOCK']},
  any: {find: ['REPO_INFER_ENABLED'], home: ['GENERAL_REPO', 'GENERAL_REPO_PATH'], deny: ['REPO_DENY'], named: ['REPO_TIER_B']},
  repos: {kinds: ['CODE_REPO_ALLOWLIST', 'GENERAL_REPO_ALLOWLIST', 'ISSUE_REPO_MAP', 'rows', 'routes'], aka: ['repo-aliases'], test: ['CODE_REPO_RUNNERS', SEEDS],
    merge: ['CD_ENABLED', 'CD_REPO_ALLOWLIST', 'AUTO_MERGE_REPOS'], pin: ['repo_model_pins'], rpin: ['repo_model_pins']},
  work: Object.fromEntries(['name', 'about', 'go', 'label', 'who', 'both', 'may', 'prompt', 'repos', 'model', 'ask', 'small', 'normal', 'big', 'smallMax', 'bigMin', 'care', 'skip', 'cap', 'time', 'turns', 'fixers', 'fixes', 'git', 'mail'].map((f) => [f, []])),      // workKeys() knows them, by kind
  display: {name: ['DASH_INSTANCE_NAME'], replies: ['AGENTDIR_QUICK_REPLIES'], think: ['CC_SHOW_THINKING_SUMMARIES']},
  modules: {on: ['BROKER_MODULES'], name: ['_LABEL'], streams: ['_MAX_STREAMS']},
  models: Object.fromEntries(['nick', 'on', 'via', 'url', 'tool', 'secret', 'real', 'effort', 'code', 'slow', 'ctx', 'aka', 'by', 'who'].map((f) => [f, ['models']])),
  pick: {dflt: ['NATIVE_FALLBACK_MODEL'], full: ['USAGE_CAP_FALLBACK_ENABLED'], chain: ['USAGE_CAP_FALLBACK_CHAIN'], ...Object.fromEntries(Object.entries(LIMIT).map(([f, n]) => [f, [n]]))}};
// What said the same for all models before each model had it. A table of models has taken these over.
const IN_THE_TABLE = {MODEL_LABEL_ALIASES: 'aka', CODE_NONCLAUDE_OK: 'code'};
export {ISSUE, REVIEW, NEW as NEWWORK, tickOf, freeId, freeText, OWN, NEWTEXT, slug, dropWork} from './settings-work.js';
const MODULE = /^BROKER_MODULE_([A-Z][A-Z0-9_]*?)_(CMD|UPSTREAM|LABEL|MAX_STREAMS)$/;
export const envOf = (id) => 'BROKER_MODULE_' + id.toUpperCase();
export const settingsOf = (k, f, v) => k === 'work' ? workKeys(f, v?.id) : k === 'links' ? linkSettings(v, f) : f.startsWith('from_') ? ['ISSUE_REPO_MAP'] : (FIELDS[k]?.[f.replace(/\..*/, '')] || []).map((n) => n[0] === '_' ? envOf(v?.id) + n : n);
// The form and the field a setting is changed in, as 'form|which one|field'; '' when that is All settings itself.
export function placeOf(name){
  if(name === 'models') return 'models||'; if(IN_THE_TABLE[name]) return 'models||' + IN_THE_TABLE[name];
  if(name === LIST) return 'links||';
  const at = workPlace(name) || linkPlace(name); if(at) return at;
  const m = MODULE.exec(name); if(m) return m[2] === 'LABEL' ? 'modules|' + m[1].toLowerCase() + '|name' : m[2] === 'MAX_STREAMS' ? 'modules|' + m[1].toLowerCase() + '|streams' : '';
  if(/^BROKER_MODULE_<NAME>_(LABEL|MAX_STREAMS)$/.test(name)) return 'modules||' + (name.endsWith('LABEL') ? 'name' : 'streams');
  for(const [k, fs] of Object.entries(FIELDS)) for(const [f, l] of Object.entries(fs)) if(l.includes(name)) return k + '||' + f;
  return '';
}

/* ---- connections. What a provider says about itself comes from the broker (settings_links.py), and nothing here knows one by
   name. A field with a `setting` changes that setting. Every other one is a key of the connection's entry in the list `trackers`. */
const LIST = 'trackers', PEOPLE = 'ISSUE_AUTHOR_ALLOWLIST', OPENED = 'MR_ROUTINE_OPS_DM', NOBODY = {jobs: [], providers: [], links: [], ways: {}, taken: []};
let conn = NOBODY;
export const JOBS = () => conn.jobs, PROVIDERS = () => conn.providers, WAYS = () => conn.ways, TAKEN = () => conn.taken;
export const provOf = (l) => conn.providers.find((p) => p.id === l?.p), jobOf = (l) => conn.jobs.find((j) => j.id === (provOf(l)?.job || l?.job)) || {};
export const infoOf = (l) => conn.links.find((x) => x.id === l.id) || {secrets: [], first: provOf(l)?.first ?? true};
export const fieldsOf = (l) => { const p = provOf(l); return !p ? [] : [...(p.fields || []), ...(p.silent ? [] : jobOf(l).fields || [])]; }, fieldOf = (l, f) => fieldsOf(l).find((d) => d.f === f);
// The first connection to a provider has the settings from before the list. A second one keeps everything in its entry.
const isFirst = (l) => provOf(l)?.job !== 'tickets' || (conn.links.find((x) => x.id === l.id)?.first ?? (!!provOf(l).first && (l.id ? l.id === l.p : !conn.links.some((x) => x.id === l.p)))), settingFor = (l, d) => d?.setting && isFirst(l) ? d.setting : '';
function linkSettings(l, f){ if(!l || f === 'id' || f === 'name') return []; if(f === 'p') return jobOf(l).pick ? [jobOf(l).pick] : []; const d = fieldOf(l, f); return !d || d.as === 'seen' ? [] : [settingFor(l, d) || LIST]; }
function linkPlace(name){
  const at = (p) => p.job === 'tickets' ? p.id : conn.links.find((l) => provOf(l)?.job === p.job)?.id || p.id;
  for(const j of conn.jobs){ const l = conn.links.find((x) => provOf(x)?.job === j.id); if(l && j.pick === name) return 'links|' + l.id + '|p'; const d = l && (j.fields || []).find((x) => x.setting === name || name === OPENED && x.f === 'what'); if(d) return 'links|' + l.id + '|' + d.f; }
  // A setting that two ways to send share is shown at the one that is in use
  const inUse = (p) => conn.links.some((l) => l.p === p.id), all = [...conn.providers.filter(inUse), ...conn.providers.filter((p) => !inUse(p))];
  for(const p of all){ const d = (p.fields || []).find((x) => x.setting ? x.setting === name : name === PEOPLE && p.first && x.f === 'authors'); if(d) return 'links|' + at(p) + '|' + d.f; }
  return '';
}
// The form of one connection. `entry`: what the list says about it. A job with one connection has the fields of every way it could work.
function formOf(p, id, name, entry, all, more = {}){
  const job = conn.jobs.find((j) => j.id === p.job) || {}, out = {id, p: p.id, name}, first = isFirst({id, p: p.id});
  for(const d of [...(job.many ? [p] : conn.providers.filter((x) => x.job === p.job)).flatMap((x) => x.fields || []), ...(job.fields || [])]){
    const own = !d.setting || !first, v = d.f in more ? more[d.f] : own ? entry?.[d.f] ?? (first && d.f === 'authors' ? all.get(PEOPLE)?.value : undefined) : all.get(d.setting)?.value;
    out[d.f] = d.as === 'flip' ? !!(v ?? !own) : d.as === 'list' ? (Array.isArray(v) ? v : words(v)).join(', ') : text(v);
  }
  return out;
}
const entriesOf = (all) => { const l = all.get(LIST)?.value; return Array.isArray(l) ? l : []; };
export const newLink = (p, name, all) => formOf(p, '', name, null, all);
// Which connections name another repo with their tickets, so that each repo here says which one: [id, name, what the provider says]
export const mapped = (all) => [...conn.providers.filter((p) => p.first && p.maps && !entriesOf(all).some((e) => e.name === p.id && e.off)).map((p) => [p.id, conn.links.find((l) => l.id === p.id)?.name || p.name, p]),
  ...conn.links.filter((l) => !l.first && provOf(l)?.maps).map((l) => [l.id, l.name, provOf(l)])];
// What the tickets of a connection are called in the list of repos. Two of them had a setting for that before the list.
const sourceOf = (id, get) => text(get({gitlab: 'GITLAB_ISSUE_SOURCE', github: 'GITHUB_ISSUE_SOURCE'}[id])) || id;

/* ---- the forms */
export function read(all, facts, modules, connections, kinds = [], view = NOTHING){
  conn = connections || NOBODY;
  const get = (n) => all.get(n)?.value, from1 = mapped(all).map(([id]) => id);
  const code = paths(get('CODE_REPO_ALLOWLIST')).map(trim), general = paths(get('GENERAL_REPO_ALLOWLIST')).map(trim), issues = pairs(get('ISSUE_REPO_MAP')), runnersIn = (n) => pairs(get(n)).map(([a, b]) => [trim(a), b]), seeds = new Map(runnersIn(SEEDS)), runners = new Map([...seeds, ...runnersIn('CODE_REPO_RUNNERS')]);
  const reviewed = names(get('CD_REPO_ALLOWLIST')).map((x) => x.toLowerCase()), tested = names(get('AUTO_MERGE_REPOS')).map((x) => x.toLowerCase()), pins = obj(get('repo_model_pins')), aliases = obj(get('repo-aliases'));
  const rows = obj(get('rows')), mine = routesOf(get).filter((r) => !r.workdir).map((r) => [r.id, reposOfRoute(r)]), built = [['code', code], ['code/ui', code], ['general', general]].map(([id, l]) => [id, Array.isArray(obj(rows[id]).repos) ? l.filter((x) => rows[id].repos.map(trim).includes(x)) : l]);
  const folders = uniq([...code, ...general, ...issues.map((x) => x[1]), ...mine.flatMap((x) => x[1])]), twice = (f) => folders.filter((x) => base(x) === base(f)).length > 1;
  const repos = folders.map((id) => {
    const fact = facts.find((x) => x.folder === id) || {}, forge = fact.path || '', low = forge.toLowerCase(), pin = pins[id] ?? pins[forge] ?? '', from = (s) => { const mine = sourceOf(s, get) + ':'; return issues.filter(([k, f]) => f === id && k.startsWith(mine)).map(([k]) => k.slice(mine.length)).join(', '); };
    const other = Object.keys(pins).filter((p) => p !== id && p !== forge && p[0] !== '_' && (globs(p, id) || forge && globs(p, forge)));
    return {id, name: twice(id) ? id : base(id), forge, fact, other, aka: (aliasOf(aliases, id, forge)[1].aliases || []).join(', '),
      kinds: [...built.filter((x) => x[1].includes(id)).map((x) => x[0]), issues.some((x) => x[1] === id) && 'issues', ...mine.filter((x) => x[1].includes(id)).map((x) => x[0])].filter(Boolean), ...Object.fromEntries(from1.map((x) => ['from_' + x, from(x)])),
      test: runners.get(id) || '', seed: seeds.get(id) || '', merge: forge && tested.includes(low) ? 'tests' : forge && get('CD_ENABLED') && reviewed.includes(low) ? 'review' : 'person', pin: typeof pin === 'string' ? pin : pin.work || '', rpin: typeof pin === 'string' ? pin : pin.review || ''};
  }).sort((a, b) => a.name.localeCompare(b.name));
  const cap = (n) => obj(get(n)).code, win = obj(get('windows')), later = String(get('API_OVERLOAD_RETRY_DELAYS_S') ?? '').split(',').filter((x) => x.trim());
  const limits = {all: text(get('CONCURRENCY')), order: get('DISPATCH_PRIORITY') !== 'fifo', time: minutes(get('constraints.wall_clock_s')), turns: text(get('constraints.max_turns')), ctime: minutes(cap('constraints.wall_clock_by_capability')), cturns: text(cap('constraints.max_turns_by_capability')),
    first: text(obj(win.initial)[TICKET]), warm: text(obj(win.receive)[TICKET]), hold: (get('hold_labels') || []).join(', '), tries: text(get('WORKER_TRY_LIMIT')), r1: minutes(later[0] ?? 0), r2: minutes(later[1] ?? 0), r3: minutes(later[2] ?? 0),
    save: !!get('WORKER_SAVE_COMMITS_ON_FAILURE'), again: !!get('WORKER_AUTO_CONTINUE_ON_WALL_CLOCK')};
  const on = words(get('BROKER_MODULES')), found = [...all.keys()].map((n) => MODULE.exec(n)).filter((m) => m && (m[2] === 'CMD' || m[2] === 'UPSTREAM') && all.get(m[0]).set).map((m) => m[1].toLowerCase());
  const replies = get('AGENTDIR_QUICK_REPLIES');
  const links = conn.links.filter((l) => provOf(l)).map((l) => formOf(provOf(l), l.id, l.name, entriesOf(all).find((e) => e.name === l.id), all, l.values));
  // With a table of models, a review size that names none of them runs on the default model (routing.py).
  const work = readWork(get, kinds), size = (n) => !n || n.startsWith('claude-') || !view.saved ? n : find(view.table, n); for(const w of work) if('small' in w) for(const f of ['small', 'normal', 'big']) w[f] = size(w[f]);
  return {repos, work, limits, links, ...readModels(view, get), any: {find: !!get('REPO_INFER_ENABLED'), home: trim(text(get('GENERAL_REPO'))), deny: words(get('REPO_DENY')).join(', '), named: words(get('REPO_TIER_B')).join(', ')},
    modules: uniq([...on, ...modules.map((m) => m.name), ...found]).map((id) => ({id, on: on.includes(id), name: text(get(envOf(id) + '_LABEL')) || modules.find((m) => m.name === id)?.label || id, streams: text(get(envOf(id) + '_MAX_STREAMS')) || '8', child: !!all.get(envOf(id) + '_CMD')?.set || !!modules.find((m) => m.name === id)?.child})),
    display: {name: text(get('DASH_INSTANCE_NAME')), think: !!get('CC_SHOW_THINKING_SUMMARIES'), replies: Array.isArray(replies) ? replies.map((r) => typeof r === 'string' ? {b: r, t: r} : {b: text(r.label), t: text(r.text)}) : REPLIES.map((r) => ({...r}))}};
}
const aliasOf = (aliases, folder, forge) => { const key = [forge, base(forge || folder)].find((x) => x && aliases[x]); return [key || forge || base(folder), obj(aliases[key])]; };
export function globs(pattern, name){
  return new RegExp('^' + pattern.replace(/[.+^${}()|\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.') + '$').test(name);
}

/* ---- what a changed form sets. `was` is the form as it is saved, null for a repo that is new. */
export function write(k, v, was, all, C, view = NOTHING){
  const set = {}, reset = [], get = (n) => n in set ? set[n] : all.get(n)?.value, on = (f) => !was || !same(v[f], was[f]);
  // An empty field puts the setting back to its default. A default that an older file overrules has to be written down.
  const plain = (n, x) => { if(x !== '' && x !== undefined) set[n] = x; else if(all.get(n)?.source === 'settings.json') reset.push(n); else if(all.get(n)?.source !== 'default') set[n] = all.get(n)?.default ?? ''; };
  const num = number, sec = (x) => num(x) === '' ? '' : Math.round(num(x) * 60 * 1000) / 1000;
  if(k === 'limits'){
    const cap = (n, x) => { const {code: _, ...rest} = obj(get(n)); set[n] = x === '' ? rest : {...rest, code: x}; }, win = (part, x) => { const all1 = {...obj(get('windows'))}, {[TICKET]: _, ...rest} = obj(all1[part]); set.windows = {...all1, [part]: x === '' ? rest : {...rest, [TICKET]: x}}; };
    if(on('all')) plain('CONCURRENCY', num(v.all)); if(on('order')) set.DISPATCH_PRIORITY = v.order ? 'reviews-first' : 'fifo';
    if(on('time')) plain('constraints.wall_clock_s', sec(v.time)); if(on('turns')) plain('constraints.max_turns', num(v.turns));
    if(on('ctime')) cap('constraints.wall_clock_by_capability', sec(v.ctime)); if(on('cturns')) cap('constraints.max_turns_by_capability', num(v.cturns));
    if(on('first')) win('initial', num(v.first)); if(on('warm')) win('receive', num(v.warm));
    if(on('hold')) set.hold_labels = v.hold.split(/,\s*/).filter(Boolean).map((x) => /^\d+$/.test(x) ? +x : x);
    if(on('tries')) plain('WORKER_TRY_LIMIT', num(v.tries));
    if(on('r1') || on('r2') || on('r3')){ const l = [v.r1, v.r2, v.r3].map((x) => sec(x) || 0), end = l.indexOf(0), more = String(get('API_OVERLOAD_RETRY_DELAYS_S') ?? '').split(',').slice(3); set.API_OVERLOAD_RETRY_DELAYS_S = (end < 0 ? [...l, ...more] : l.slice(0, end)).join(','); }
    if(on('save')) set.WORKER_SAVE_COMMITS_ON_FAILURE = v.save; if(on('again')) set.WORKER_AUTO_CONTINUE_ON_WALL_CLOCK = set.WORKER_AUTO_SALVAGE_ON_WALL_CLOCK = v.again;
  }
  if(k === 'any'){
    if(on('find')) set.REPO_INFER_ENABLED = v.find;
    // The broker finds nothing while one of the two lists is not there at all, and an empty one is an answer too.
    for(const [f, n] of [['deny', 'REPO_DENY'], ['named', 'REPO_TIER_B']]) if(on(f) || v.find && (all.get(n)?.value ?? null) === null) set[n] = words(v[f]).join(',');
    if(on('home')) set.GENERAL_REPO = set.GENERAL_REPO_PATH = v.home;
  }
  if(k === 'display'){
    if(on('name')) plain('DASH_INSTANCE_NAME', v.name.trim()); if(on('think')) set.CC_SHOW_THINKING_SUMMARIES = v.think;
    if(on('replies')) set.AGENTDIR_QUICK_REPLIES = v.replies.map((r) => ({label: r.b.trim(), text: r.t.trim()}));
  }
  if(k === 'modules'){
    const list = words(get('BROKER_MODULES'));
    if(on('on')) set.BROKER_MODULES = (v.on ? [...list, v.id] : list.filter((x) => x !== v.id)).join(',');
    if(on('name')) plain(envOf(v.id) + '_LABEL', v.name.trim()); if(on('streams')) plain(envOf(v.id) + '_MAX_STREAMS', num(v.streams));
  }
  if(k === 'models') Object.assign(set, writeModel(v, was, all, view, num)); if(k === 'pick') writePick(v, on, plain, set, view, num);
  if(k === 'links'){
    const entry = {}, gone = [], first = isFirst(v), p = provOf(v);
    if(jobOf(v).pick && on('p')) set[jobOf(v).pick] = v.p;
    for(const d of fieldsOf(v)){
      if(d.as === 'seen' || !on(d.f)) continue; const x = v[d.f], n = settingFor(v, d), l = d.as === 'list' && x.split(/,\s*/).filter(Boolean);
      if(!n){ if(l) entry[d.f] = l; else if(x === '') gone.push(d.f); else entry[d.f] = d.as === 'web' ? trim(x.trim()) : x.trim(); }
      else if(d.as === 'flip') set[n] = x; else if(l) l.length ? set[n] = l.join(',') : d.nothing ? set[n] = d.nothing : plain(n, ''); else plain(n, d.as === 'num' ? num(x) : d.as === 'web' ? trim(x.trim()) : x.trim());
    }
    if(p.job === 'tickets' && (!was || on('name') || gone.length || Object.keys(entry).length)){
      const l = entriesOf(all), old = l.find((e) => e.name === v.id) || {name: v.id, kind: v.p}, {off: _, title: _2, ...kept} = old, name = v.name.trim(), now = {...kept, ...(!first || name !== p.name ? {title: name} : {}), ...entry};
      for(const f of gone) delete now[f];
      set[LIST] = l.includes(old) ? l.map((e) => e === old ? now : e) : [...l, now];
    }
  }
  if(k === 'repos') repo(v, was, get, set, !!all.get(SEEDS)?.service, C);
  if(k === 'work') writeWork(v, was, C, all, set, reset);
  // What says the same as today is not written down, except the two lists above.
  for(const n of Object.keys(set)) if(all.has(n) && (same(set[n], all.get(n).value) || set[n] === '' && (all.get(n).value ?? null) === null && !/^REPO_(DENY|TIER_B)$/.test(n))) delete set[n];
  return {set, reset};
}
function repo(v, was, get, set, seedsHeld, C){
  const id = v.id, forge = v.forge, on = (f) => !was || !same(v[f], was[f]), had = (x) => !!was && was.kinds.includes(x), has = (x) => v.kinds.includes(x);
  const now = placesNow(C), next = new Map([...now].map(([kind, x]) => [kind, had(kind) === has(kind) ? x : {...x, repos: has(kind) ? [...x.repos, id] : x.repos.filter((r) => r !== id)}])); if(!was || !same(was.kinds, v.kinds)) writePlaces(now, next, get, set);
  const from = Object.keys(v).filter((f) => f.startsWith('from_'));
  if(had('issues') !== has('issues') || has('issues') && from.some(on)){
    const source = (f) => sourceOf(f.slice(5), get) + ':', mine = (x) => from.some((f) => x.startsWith(source(f)));
    const rest = pairs(get('ISSUE_REPO_MAP')).filter(([a, f]) => f !== id || has('issues') && !mine(a)), now = has('issues') ? from.flatMap((f) => words(v[f]).map((x) => source(f) + x)) : [];
    set.ISSUE_REPO_MAP = [...rest.filter(([a]) => !now.includes(a)), ...now.map((a) => [a, id])].map((x) => x.join('=')).join(',');
  }
  if(was ? on('aka') : v.aka){ const all = {...obj(get('repo-aliases'))}, [key, found] = aliasOf(all, id, forge), l = v.aka.split(/,\s*/).filter(Boolean); delete all[key]; if(l.length || Object.keys(found).some((x) => x !== 'aliases')) all[key] = {...found, aliases: l}; set['repo-aliases'] = all; }
  if(was ? on('test') : v.test){
    const others = (n) => pairs(get(n)).filter(([p]) => trim(p) !== id), joined = (l) => l.map((x) => x.join('=')).join(',');
    set.CODE_REPO_RUNNERS = joined([...others('CODE_REPO_RUNNERS'), ...(v.test ? [[id, v.test]] : [])]);
    // An entry in the seeds would count again as soon as the one above is gone.
    if(!v.test && !seedsHeld && others(SEEDS).length < pairs(get(SEEDS)).length) set[SEEDS] = joined(others(SEEDS));
  }
  if((was ? on('merge') : v.merge !== 'person') && forge){
    const low = forge.toLowerCase(), without = (n) => names(get(n)).filter((x) => x.toLowerCase() !== low), was1 = get('CD_ENABLED');
    set.AUTO_MERGE_REPOS = [...without('AUTO_MERGE_REPOS'), ...(v.merge === 'tests' ? [forge] : [])].join(',');
    // While merging after a review is off, the repos in its list don't merge. Turning it on for one must not start the others.
    if(v.merge === 'review'){ set.CD_REPO_ALLOWLIST = [...(was1 ? without('CD_REPO_ALLOWLIST') : []), forge].join(','); if(!was1) set.CD_ENABLED = true; } else set.CD_REPO_ALLOWLIST = without('CD_REPO_ALLOWLIST').join(',');
  }
  if(was ? on('pin') || on('rpin') : v.pin || v.rpin){ const {[id]: _, [forge || ' ']: _2, ...rest} = obj(get('repo_model_pins')); set.repo_model_pins = v.pin || v.rpin ? {...rest, [id]: v.pin === v.rpin ? v.pin : {...(v.pin && {work: v.pin}), ...(v.rpin && {review: v.rpin})}} : rest; }
}
// Everything that names a repo, taken out.
export function drop(r, all, C){
  const out = write('repos', {...r, kinds: [], aka: '', test: '', merge: 'person', pin: '', rpin: ''}, r, all, C);
  // Also from a list that no kind uses it from any more
  for(const n of ['CODE_REPO_ALLOWLIST', 'GENERAL_REPO_ALLOWLIST']){ const l = paths(n in out.set ? out.set[n] : all.get(n)?.value), rest = l.filter((p) => trim(p) !== r.id); if(rest.length < l.length) out.set[n] = rest.join(':'); }
  if(trim(text(all.get('GENERAL_REPO')?.value)) === r.id) out.set.GENERAL_REPO = out.set.GENERAL_REPO_PATH = '';
  return out;
}

// A connection to tickets, taken out. One from before the list is always there, so it is turned off instead.
export function dropLink(l, all){
  const entries = entriesOf(all), rest = entries.filter((e) => e.name !== l.id), old = entries.find((e) => e.name === l.id) || {name: l.id, kind: l.p}, get = (n) => all.get(n)?.value, mine = sourceOf(l.id, get) + ':';
  const map = pairs(get('ISSUE_REPO_MAP')), left = map.filter(([a]) => !a.startsWith(mine));
  return {set: {[LIST]: isFirst(l) ? [...rest, {...old, off: true}] : rest, ...(left.length < map.length && {ISSUE_REPO_MAP: left.map((x) => x.join('=')).join(',')})}, reset: []};
}

/* ---- a value in words, for All settings and for the message after a save */
export function show(e, v = e.value, unit = ''){
  if(v === undefined || v === null || v === '') return e.note && v !== '' ? e.note : 'empty';
  if(typeof v === 'boolean') return v ? 'on' : 'off';
  if(Array.isArray(v)) return v.every((x) => typeof x !== 'object') ? v.join(', ') || 'empty' : JSON.stringify(v);
  if(typeof v === 'object') return Object.keys(v).length ? JSON.stringify(v) : 'empty';
  if(unit === 'seconds' && /^\d+(,\d+)+$/.test(v)) return v.split(',').join(', ') + ' seconds';
  const t = String(v); return typeof v === 'number' && unit ? t + (unit === '%' ? '%' : ' ' + unit) : t;
}
