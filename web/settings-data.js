// settings-data.js: between the forms of the Settings page and the names in settings.json. read() makes the forms out of what
// GET /actions/setup and /actions/setup-lists answer, write() says which settings a changed form sets or resets. No page here.

export const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
export const base = (folder) => folder.split('/').filter(Boolean).pop() || folder;
export const words = (v) => String(v ?? '').split(/[,\s]+/).filter(Boolean);
const uniq = (l) => [...new Set(l)], trim = (p) => p.replace(/\/+$/, '');
const pairs = (v) => String(v ?? '').split(',').map((x) => x.trim()).filter(Boolean).map((x) => { const i = x.indexOf('='); return [x.slice(0, i).trim(), trim(x.slice(i + 1).trim())]; }).filter(([a]) => a);
const paths = (v) => String(v ?? '').split(':').map((x) => x.trim()).filter(Boolean);
const names = (v) => String(v ?? '').split(/[,:\s]+/).filter(Boolean);
const obj = (v) => v && typeof v === 'object' && !Array.isArray(v) ? v : {};
const minutes = (s) => s === undefined || s === null || s === '' ? '' : String(+(s / 60).toFixed(3));
const text = (v) => v === undefined || v === null ? '' : String(v);
const TICKET = 'vikunja:task', SEEDS = 'CODE_REPO_RUNNER_SEEDS';
// What somebody typed in a number field: '' for nothing, null when it is no number. 1,000 and 1 000 are a thousand. The check
// of a form and its save both ask here, so they can't read the same text in two ways.
export function number(typed){
  const t = String(typed ?? '').trim(); if(!t) return '';
  return /^\d+(\.\d+)?$/.test(t) ? +t : /^[1-9]\d{0,2}([,\s])\d{3}(\1\d{3})*(\.\d+)?$/.test(t) ? +t.replace(/[,\s]/g, '') : null;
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
  repos: {kinds: ['CODE_REPO_ALLOWLIST', 'GENERAL_REPO_ALLOWLIST', 'ISSUE_REPO_MAP'], from_gitlab: ['ISSUE_REPO_MAP'], from_github: ['ISSUE_REPO_MAP'], aka: ['repo-aliases'], test: ['CODE_REPO_RUNNERS', SEEDS],
    merge: ['CD_ENABLED', 'CD_REPO_ALLOWLIST', 'AUTO_MERGE_REPOS'], pin: ['repo_model_pins'], rpin: ['repo_model_pins']},
  display: {name: ['DASH_INSTANCE_NAME'], replies: ['AGENTDIR_QUICK_REPLIES'], think: ['CC_SHOW_THINKING_SUMMARIES']},
  modules: {on: ['BROKER_MODULES'], name: ['_LABEL'], streams: ['_MAX_STREAMS']}};
export const KIND = {code: 'Code changes', general: 'General', issues: 'Issue fixes'};
const MODULE = /^BROKER_MODULE_([A-Z][A-Z0-9_]*?)_(CMD|UPSTREAM|LABEL|MAX_STREAMS)$/;
export const envOf = (id) => 'BROKER_MODULE_' + id.toUpperCase();
export const settingsOf = (k, f, id) => (FIELDS[k]?.[f.replace(/\..*/, '')] || []).map((n) => n[0] === '_' ? envOf(id) + n : n);
// The form and the field a setting is changed in, as 'form|which one|field'; '' when that is All settings itself.
export function placeOf(name){
  if(['rows', 'row_concurrency'].includes(name)) return 'kinds||';
  const m = MODULE.exec(name); if(m) return m[2] === 'LABEL' ? 'modules|' + m[1].toLowerCase() + '|name' : m[2] === 'MAX_STREAMS' ? 'modules|' + m[1].toLowerCase() + '|streams' : '';
  if(/^BROKER_MODULE_<NAME>_(LABEL|MAX_STREAMS)$/.test(name)) return 'modules||' + (name.endsWith('LABEL') ? 'name' : 'streams');
  for(const [k, fs] of Object.entries(FIELDS)) for(const [f, l] of Object.entries(fs)) if(l.includes(name)) return k + '||' + f;
  return '';
}

/* ---- the forms */
export function read(all, facts, modules){
  const get = (n) => all.get(n)?.value, sources = {gitlab: text(get('GITLAB_ISSUE_SOURCE')) || 'gitlab', github: text(get('GITHUB_ISSUE_SOURCE')) || 'github'};
  const code = paths(get('CODE_REPO_ALLOWLIST')).map(trim), general = paths(get('GENERAL_REPO_ALLOWLIST')).map(trim), issues = pairs(get('ISSUE_REPO_MAP')), runnersIn = (n) => pairs(get(n)).map(([a, b]) => [trim(a), b]), seeds = new Map(runnersIn(SEEDS)), runners = new Map([...seeds, ...runnersIn('CODE_REPO_RUNNERS')]);
  const reviewed = names(get('CD_REPO_ALLOWLIST')).map((x) => x.toLowerCase()), tested = names(get('AUTO_MERGE_REPOS')).map((x) => x.toLowerCase()), pins = obj(get('repo_model_pins')), aliases = obj(get('repo-aliases'));
  const folders = uniq([...code, ...general, ...issues.map((x) => x[1])]), twice = (f) => folders.filter((x) => base(x) === base(f)).length > 1;
  const repos = folders.map((id) => {
    const fact = facts.find((x) => x.folder === id) || {}, forge = fact.path || '', low = forge.toLowerCase(), pin = pins[id] ?? pins[forge] ?? '', from = (s) => issues.filter(([k, f]) => f === id && k.startsWith(sources[s] + ':')).map(([k]) => k.slice(sources[s].length + 1)).join(', ');
    const other = Object.keys(pins).filter((p) => p !== id && p !== forge && p[0] !== '_' && (globs(p, id) || forge && globs(p, forge)));
    return {id, name: twice(id) ? id : base(id), forge, fact, other, aka: (aliasOf(aliases, id, forge)[1].aliases || []).join(', '),
      kinds: [code.includes(id) && 'code', general.includes(id) && 'general', issues.some((x) => x[1] === id) && 'issues'].filter(Boolean), from_gitlab: from('gitlab'), from_github: from('github'),
      test: runners.get(id) || '', seed: seeds.get(id) || '', merge: forge && tested.includes(low) ? 'tests' : forge && get('CD_ENABLED') && reviewed.includes(low) ? 'review' : 'person', pin: typeof pin === 'string' ? pin : pin.work || '', rpin: typeof pin === 'string' ? pin : pin.review || ''};
  }).sort((a, b) => a.name.localeCompare(b.name));
  const cap = (n) => obj(get(n)).code, win = obj(get('windows')), later = String(get('API_OVERLOAD_RETRY_DELAYS_S') ?? '').split(',').filter((x) => x.trim());
  const limits = {all: text(get('CONCURRENCY')), order: get('DISPATCH_PRIORITY') !== 'fifo', time: minutes(get('constraints.wall_clock_s')), turns: text(get('constraints.max_turns')), ctime: minutes(cap('constraints.wall_clock_by_capability')), cturns: text(cap('constraints.max_turns_by_capability')),
    first: text(obj(win.initial)[TICKET]), warm: text(obj(win.receive)[TICKET]), hold: (get('hold_labels') || []).join(', '), tries: text(get('WORKER_TRY_LIMIT')), r1: minutes(later[0] ?? 0), r2: minutes(later[1] ?? 0), r3: minutes(later[2] ?? 0),
    save: !!get('WORKER_SAVE_COMMITS_ON_FAILURE'), again: !!get('WORKER_AUTO_CONTINUE_ON_WALL_CLOCK')};
  const on = words(get('BROKER_MODULES')), found = [...all.keys()].map((n) => MODULE.exec(n)).filter((m) => m && (m[2] === 'CMD' || m[2] === 'UPSTREAM') && all.get(m[0]).set).map((m) => m[1].toLowerCase());
  const replies = get('AGENTDIR_QUICK_REPLIES');
  return {repos, limits, any: {find: !!get('REPO_INFER_ENABLED'), home: trim(text(get('GENERAL_REPO'))), deny: words(get('REPO_DENY')).join(', '), named: words(get('REPO_TIER_B')).join(', ')},
    modules: uniq([...on, ...modules.map((m) => m.name), ...found]).map((id) => ({id, on: on.includes(id), name: text(get(envOf(id) + '_LABEL')) || modules.find((m) => m.name === id)?.label || id, streams: text(get(envOf(id) + '_MAX_STREAMS')) || '8', child: !!all.get(envOf(id) + '_CMD')?.set || !!modules.find((m) => m.name === id)?.child})),
    display: {name: text(get('DASH_INSTANCE_NAME')), think: !!get('CC_SHOW_THINKING_SUMMARIES'), replies: Array.isArray(replies) ? replies.map((r) => typeof r === 'string' ? {b: r, t: r} : {b: text(r.label), t: text(r.text)}) : REPLIES.map((r) => ({...r}))}};
}
const aliasOf = (aliases, folder, forge) => { const key = [forge, base(forge || folder)].find((x) => x && aliases[x]); return [key || forge || base(folder), obj(aliases[key])]; };
export function globs(pattern, name){
  return new RegExp('^' + pattern.replace(/[.+^${}()|\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.') + '$').test(name);
}

/* ---- what a changed form sets. `was` is the form as it is saved, null for a repo that is new. */
export function write(k, v, was, all){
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
  if(k === 'repos') repo(v, was, get, set, !!all.get(SEEDS)?.service);
  // What says the same as today is not written down, except the two lists above.
  for(const n of Object.keys(set)) if(all.has(n) && (same(set[n], all.get(n).value) || set[n] === '' && (all.get(n).value ?? null) === null && !/^REPO_(DENY|TIER_B)$/.test(n))) delete set[n];
  return {set, reset};
}
function repo(v, was, get, set, seedsHeld){
  const id = v.id, forge = v.forge, on = (f) => !was || !same(v[f], was[f]), had = (x) => !!was && was.kinds.includes(x), has = (x) => v.kinds.includes(x);
  for(const [kind, n] of [['code', 'CODE_REPO_ALLOWLIST'], ['general', 'GENERAL_REPO_ALLOWLIST']]) if(had(kind) !== has(kind)){ const l = paths(get(n)).filter((p) => trim(p) !== id); set[n] = (has(kind) ? [...l, id] : l).join(':'); }
  if(had('issues') !== has('issues') || has('issues') && (on('from_gitlab') || on('from_github'))){
    const s = {gitlab: text(get('GITLAB_ISSUE_SOURCE')) || 'gitlab', github: text(get('GITHUB_ISSUE_SOURCE')) || 'github'}, mine = (x) => x.startsWith(s.gitlab + ':') || x.startsWith(s.github + ':');
    const rest = pairs(get('ISSUE_REPO_MAP')).filter(([a, f]) => f !== id || has('issues') && !mine(a)), now = has('issues') ? [...words(v.from_gitlab).map((x) => s.gitlab + ':' + x), ...words(v.from_github).map((x) => s.github + ':' + x)] : [];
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
export function drop(r, all){
  const out = write('repos', {...r, kinds: [], aka: '', test: '', merge: 'person', pin: '', rpin: ''}, r, all);
  if(trim(text(all.get('GENERAL_REPO')?.value)) === r.id) out.set.GENERAL_REPO = out.set.GENERAL_REPO_PATH = '';
  return out;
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
