// settings-work.js: the kinds of work, between their form on the Settings page and settings.json. readWork() makes one form for
// each kind out of the settings and the list `kinds` of the broker, writeWork() says what a changed one sets. No page here.
import {same, obj, paths, trim, number, uniq} from './settings-data.js';

export const ISSUE = 'code/issue', REVIEW = 'mr-review';
export const tickOf = (id) => id === ISSUE ? 'issues' : id;          // a repo has it as `issues`: that tick is about whose issues
// What the broker comes with. `label` and `who`: the setting for each, `git`: the default name on the commits.
const BUILT = {
  code: {name: 'Code changes', about: 'Writes code, runs the tests, opens a merge request', may: 'code', label: 'CODE_ROW_LABEL', who: 'DEV_ASSIGNEE'},
  'code/ui': {name: 'Code changes with a browser', about: 'The same, and it can look at the pages it changes', may: 'code', label: 'CODE_UI_ROW_LABEL'},
  general: {name: 'General', about: 'Everything that is not a code change', may: 'general', label: 'GENERAL_ROW_LABEL', who: 'FLEET_ASSIGNEE'},
  [REVIEW]: {name: 'Reviews', about: 'Reads every merge request a worker opens', may: 'read', event: 'A merge request'},
  [ISSUE]: {name: 'Issue fixes', about: 'Turns a new issue into a merge request', may: 'code', event: 'A new issue'}};
const MODEL = ['backend', 'model_pin', 'pin', 'model'];
// The settings of a review, by field
export const REV = {small: 'MR_REVIEW_QUICK_MODEL', normal: 'MR_REVIEW_STANDARD_MODEL', big: 'MR_REVIEW_FULL_MODEL', smallMax: 'MR_REVIEW_QUICK_MAX_DIFF_LINES', bigMin: 'MR_REVIEW_FULL_DIFF_LINES',
  care: 'MR_REVIEW_FULL_PATHS', skip: 'MR_REVIEW_SKIP_PATHS'};
export const FIX = {fixers: 'MR_NOTE_AUTHOR_ALLOWLIST', fixes: 'MR_ITERATION_MAX'};
const ENV = {...REV, ...FIX};
const gitEnv = (id, what) => id.toUpperCase().replace(/[^A-Z0-9]+/g, '_') + '_GIT_' + what;
const omit = (o, l) => Object.fromEntries(Object.entries(o).filter(([k]) => !l.includes(k)));
const text = (v) => v === undefined || v === null ? '' : String(v), minutes = (s) => s === undefined || s === null ? '' : String(+(s / 60).toFixed(3));
const list = (v) => String(v ?? '').split(',').map((x) => x.trim()).filter(Boolean).join(', ');

/* ---- which setting a field changes */
export function workKeys(f, id = ''){
  const b = BUILT[id];
  if(f === 'label' || f === 'who') return b ? [b[f]].filter(Boolean) : ['routes'];
  if(['may', 'prompt', 'text', 'repos', 'both'].includes(f)) return ['routes'];
  if(f === 'git' || f === 'mail') return [id ? gitEnv(id, f === 'git' ? 'NAME' : 'EMAIL') : '<ROW>_GIT_' + (f === 'git' ? 'NAME' : 'EMAIL')];
  return ENV[f] ? [ENV[f]] : f === 'cap' ? ['row_concurrency'] : ['rows'];
}
export function workPlace(name){
  if(['rows', 'row_concurrency', 'routes'].includes(name)) return 'kinds||';
  for(const [id, b] of Object.entries(BUILT)) for(const f of ['label', 'who']) if(b[f] === name) return 'work|' + id + '|' + f;
  for(const [f, n] of Object.entries(REV)) if(n === name) return 'work|' + REVIEW + '|' + f;
  for(const [f, n] of Object.entries(FIX)) if(n === name) return 'work|code|' + f;
  const m = /^(<ROW>|[A-Z][A-Z0-9_]*)_GIT_(NAME|EMAIL)$/.exec(name); if(!m) return '';
  const f = m[2] === 'NAME' ? 'git' : 'mail', id = m[1] === '<ROW>' ? '' : Object.keys(BUILT).find((x) => gitEnv(x, m[2]) === name) || m[1].toLowerCase().replace(/_/g, '-'); if(id === REVIEW) return '';
  return 'work|' + id + '|' + f;
}

/* ---- the forms */
const capsOf = (get) => ({...Object.fromEntries(String(get('ROW_CONCURRENCY') ?? '').split(',').map((x) => x.split('=').map((y) => y.trim())).filter(([a, n]) => a && /^\d+$/.test(n || '')).map(([a, n]) => [a.toLowerCase(), +n])), ...obj(get('row_concurrency'))});
export const routesOf = (get) => Array.isArray(get('routes')) ? get('routes').filter((r) => r && typeof r === 'object' && typeof r.id === 'string') : [];
export const reposOfRoute = (r) => (Array.isArray(r.repos) ? r.repos : r.repo ? [r.repo] : []).map(trim);
// What counts while a kind has no model of its own: an issue then takes the one of Code changes (routing_overrides.py). `open`:
// whether a ticket may ask for another, `fixed`: a pick of Code changes that only a model of its own gets around.
function usual(id, rows, fact, given){
  const m = id === ISSUE ? obj(rows.code) : {}, model = m.model || m.model_pin || m.backend || fact.model || '';
  return {usual: model, fixed: m.model_pin || '', open: m.model ? true : m.model_pin ? false : 'pin' in m ? !m.pin : given || !fact.pinned};
}
export function readWork(get, facts){
  const rows = obj(get('rows')), caps = capsOf(get), routes = routesOf(get), fact = (id) => facts.find((x) => x.id === id && !x.off) || {}, site = facts.filter((x) => !x.off && !x.own && !BUILT[x.id]).map((x) => x.id);
  const one = (id, b, route) => {
    const r = obj(rows[id]), x = fact(id), given = route?.model || '', u = usual(id, rows, x, !!given), may = route ? route.capability : b.may || {'mr-review': 'read'}[x.may] || x.may || '', match = obj(route?.match);
    const own = (id === REVIEW ? '' : r.model) || r.model_pin || r.backend || given, start = (f) => (x.starts || []).filter((s) => s[f]).map((s) => s[f]);
    return {id, built: !route, site: !route && !BUILT[id], name: r.name || b.name || id, about: r.about ?? b.about ?? '', event: b.event || (route || BUILT[id] ? '' : start('event').join(', ')),
      label: route ? text(match.label) : b.label ? text(get(b.label)) : start('label')[0] || '', who: route ? text(match.assignee) : b.who ? text(get(b.who)) : start('who')[0] || '', both: route ? !!match.label && !!match.assignee && match.any !== true : (x.starts || []).some((s) => s.label && s.who && !s.any),
      at: text(match.tracker), go: !r.paused, may, base: route && !['read', 'code', 'general'].includes(may) ? x.may || '' : may, model: own, ask: r.model ? true : r.model_pin || !own && u.fixed ? false : 'pin' in r ? !r.pin : given ? false : u.open, ...u,
      cap: text(caps[id.toLowerCase()]), time: minutes(r.wall_clock_s ?? route?.wall_clock_s), turns: text(r.max_turns),
      prompt: route ? text(route.prompt) : x.prompt || '', text: '', folder: route?.workdir || '', queued: x.queued !== false, narrowed: Array.isArray(r.repos), always: x.always || {},
      ...(['code', 'general'].includes(route ? may : b.may || x.may) || id === ISSUE ? {git: text(get(gitEnv(id, 'NAME'))), mail: text(get(gitEnv(id, 'EMAIL')))} : {}),
      ...(id === REVIEW ? Object.fromEntries(Object.entries(REV).map(([f, n]) => [f, f === 'care' || f === 'skip' ? list(get(n)) : text(get(n))])) : {}), ...(id === 'code' ? {fixers: list(get(FIX.fixers)), fixes: text(get(FIX.fixes))} : {})};
  };
  return [...Object.entries(BUILT).map(([id, b]) => one(id, b)), ...site.map((id) => one(id, {})), ...routes.map((r) => one(r.id, {}, r))];
}
// An empty form for a new one
export const NEW = {id: '', built: false, name: '', about: '', event: '', label: '', who: '', both: false, at: '', go: true, may: 'read', base: 'read', model: '', ask: true, usual: '', fixed: '', open: true, cap: '1', time: '', turns: '', prompt: '', text: '', folder: '', queued: true, repos: ''};
export const slug = (s) => s.trim().toLowerCase().replace(/[^a-z0-9]+/g, '-').slice(0, 40).replace(/^-+|-+$/g, '');
// A new id is never one that is taken, also not by a row that is off or that only goes with the next restart.
export function freeId(name, work, facts){
  const taken = new Set([...work, ...facts].map((x) => x.id.toLowerCase().replace(/[^a-z0-9]+/g, '-'))), first = slug(name); let id = first;
  for(let i = 2; taken.has(id); i++) id = first.slice(0, 37) + '-' + i;
  return id;
}

// Instructions that are written with this save get a name of their own, never one that is there: what is signed stays as it is.
export const OWN = 'yours/', NEWTEXT = 'new';
export function freeText(id, prompts){
  const taken = new Set(prompts.map((p) => p.name)), first = OWN + (slug(id) || 'text'); let name = first;
  for(let i = 2; taken.has(name); i++) name = first + '-' + i;
  return name;
}

/* ---- where they work. Each tick of a repo stands by itself: the two shared lists are what the kinds need together, and a kind
   that comes with the broker gets a list of its own (rows) as soon as it differs from the shared one. */
export const placesNow = (C) => new Map(C.work.filter((w) => w.id !== ISSUE && w.id !== REVIEW && !w.site && !w.folder).map((w) => [w.id, {base: w.base, built: w.built, repos: C.repos.filter((r) => r.kinds.includes(w.id)).map((r) => r.id)}]));
export function writePlaces(was, now, get, set){
  const all = (m, want) => uniq([...m.values()].filter((x) => x.base === want).flatMap((x) => x.repos)), lists = {code: 'CODE_REPO_ALLOWLIST', general: 'GENERAL_REPO_ALLOWLIST'}, next = {};
  for(const [kind, n] of Object.entries(lists)){
    // A kind that only reads is fine with a repo from either list, so it only needs a place in one when no other kind has it.
    const need = (m) => kind === 'code' ? uniq([...all(m, 'code'), ...all(m, 'read').filter((x) => !all(m, 'general').includes(x))]) : all(m, kind), had = need(was), has = need(now), old = paths(get(n));
    const kept = old.filter((p) => has.includes(trim(p)) || !had.includes(trim(p))), fresh = has.filter((x) => !old.some((p) => trim(p) === x));
    if(fresh.length || kept.length < old.length) set[n] = [...kept, ...fresh].join(':');
    next[kind] = [...kept.map(trim), ...fresh];
  }
  const rows = {...obj(get('rows'))};
  for(const id of ['code', 'code/ui', 'general']){
    const x = now.get(id), whole = x && next[x.base]; if(!x) continue; const r = omit(obj(rows[id]), ['repos']), mine = whole.filter((p) => x.repos.includes(p));
    if(mine.length < whole.length) r.repos = mine;
    if(Object.keys(r).length) rows[id] = r; else delete rows[id];
  }
  if(!same(rows, obj(get('rows')))) set.rows = rows;
  const routes = routesOf(get).map((r) => { const x = now.get(r.id); return !x || x.built || r.workdir || same([...x.repos].sort(), reposOfRoute(r).sort()) ? r : {...omit(r, ['repo', 'repos']), repos: x.repos}; });
  if(!same(routes, routesOf(get))) set.routes = routes;
}

/* ---- what a changed form sets. `was`: null for a new one. */
export function writeWork(v, was, C, all, set, reset){
  const get = (n) => n in set ? set[n] : all.get(n)?.value, on = (...fs) => fs.some((f) => !was || !same(v[f], was[f])), id = v.id, b = BUILT[id] || {};
  const plain = (n, x) => { const e = all.get(n); if(x !== '' && x !== e?.default) set[n] = x; else if(e?.source === 'settings.json') reset.push(n); else if(e && e.source !== 'default') set[n] = x === '' ? e.default ?? '' : x; };
  const rows = {...obj(get('rows'))}; let r = {...obj(rows[id])}; const put = (k, x) => { if(x === '' || x === undefined) delete r[k]; else r[k] = x; };
  if(on('name')) put('name', v.name.trim() === (b.name || id) ? '' : v.name.trim());
  if(on('about')) put('about', v.about.trim() === (b.about || '') ? '' : v.about.trim());
  if(on('go')) put('paused', v.go ? '' : true);
  if(on('time')) put('wall_clock_s', number(v.time) === '' ? '' : Math.round(number(v.time) * 60 * 1000) / 1000);
  if(on('turns')) put('max_turns', number(v.turns));
  if(was ? on('model', 'ask') : v.model){
    r = omit(r, MODEL);
    // One model for reviews of every size has to win over the three
    if(id === REVIEW){ if(v.model) r.model_pin = v.model; }
    else if(v.model || v.ask && v.fixed) r[v.ask ? 'model' : 'model_pin'] = v.model || v.fixed; else if(v.ask !== v.open) r.pin = !v.ask;
  }
  if(!v.built){
    const old = routesOf(get), at = old.findIndex((x) => x.id === id), label = v.label.trim(), who = v.who.trim(), match = {...(label && {label}), ...(who && {assignee: who}), ...(label && who && !v.both && {any: true}), ...(v.at && {tracker: v.at})};       // v.at: the connection they count in
    let route = at < 0 ? {id, match, prompt: v.prompt, capability: v.may, repos: v.repos.split(/,\s*/).filter(Boolean)} : old[at];
    if(at >= 0){
      if(on('label', 'who', 'both')) route = {...route, match}; if(on('prompt')) route = {...route, prompt: v.prompt}; if(on('may')) route = {...route, capability: v.may};
      // What was in the route itself counts there no more once it is changed here.
      if(on('model', 'ask')) route = omit(route, ['model']); if(on('time')) route = omit(route, ['wall_clock_s']);
    }
    if(at < 0 || !same(route, old[at])) set.routes = at < 0 ? [...old, route] : old.map((x, i) => i === at ? route : x);
  } else for(const f of ['label', 'who']) if(b[f] && on(f)){ const x = v[f].trim(); if(x) plain(b[f], x); else set[b[f]] = ''; }
  if(Object.keys(r).length) rows[id] = r; else delete rows[id];
  if(!same(rows, obj(get('rows')))) set.rows = rows;
  if(on('cap')){
    const key = id.toLowerCase(), caps = omit(obj(get('row_concurrency')), [key]), n = number(v.cap); if(n !== '') caps[key] = n; set.row_concurrency = caps;
    const older = String(get('ROW_CONCURRENCY') ?? '').split(',').filter((x) => x.trim()), rest = older.filter((x) => x.split('=')[0].trim().toLowerCase() !== key); if(n === '' && rest.length < older.length) plain('ROW_CONCURRENCY', rest.join(','));
  }
  if(v.git !== undefined) for(const [f, what] of [['git', 'NAME'], ['mail', 'EMAIL']]) if(on(f)){ const n = gitEnv(id, what); if(v[f].trim()) set[n] = v[f].trim(); else if(all.get(n)?.source === 'settings.json') reset.push(n); else if(all.has(n)) set[n] = all.get(n).default ?? ''; }
  for(const [f, n] of Object.entries(ENV)) if(f in v && on(f)){ const x = f === 'care' || f === 'skip' || f === 'fixers' ? v[f].split(/,\s*/).filter(Boolean).join(',') : ['small', 'normal', 'big'].includes(f) ? v[f] : number(v[f]); if(x === '' && ['small', 'big'].includes(f)) set[n] = ''; else plain(n, x); }
  const before = placesNow(C), after = new Map(before), mine = !was ? v.repos.split(/,\s*/).filter(Boolean) : before.get(id)?.repos;
  if(!was || !v.built && on('may') && mine){ after.set(id, {base: ['read', 'code', 'general'].includes(v.may) ? v.may : v.base, built: false, repos: mine}); writePlaces(before, after, get, set); }
}
// Everything that names an own kind, taken out
export function dropWork(w, C, all){
  const set = {}, reset = [], get = (n) => n in set ? set[n] : all.get(n)?.value, before = placesNow(C), after = new Map(before); after.delete(w.id); writePlaces(before, after, get, set);
  set.routes = routesOf(get).filter((r) => r.id !== w.id);
  if(w.id in obj(get('rows'))) set.rows = omit(obj(get('rows')), [w.id]);
  if(w.id in obj(get('row_concurrency'))) set.row_concurrency = omit(obj(get('row_concurrency')), [w.id]);
  for(const n of ['NAME', 'EMAIL', 'IDENTITY_ENABLED'].map((x) => gitEnv(w.id, x))) if(all.get(n)?.source === 'settings.json') reset.push(n);
  return {set, reset};
}
