// settings-models.js: the forms of the Models tab. One form for each model of the table (setting `models`, see models.py) and
// one for the rules for all of them, both ways: from what GET /actions/setup answers, and into what a save sets. No page here.
const parts = (v) => (v || '').split(/,\s*/).filter(Boolean), text = (v) => v === undefined || v === null ? '' : String(v);
const obj = (v) => v && typeof v === 'object' && !Array.isArray(v) ? v : {};
export const slug = (s) => s.trim().toLowerCase().replace(/[^a-z0-9.]+/g, '-').replace(/^-+|-+$/g, '');
export const NOTHING = {table: {}, saved: false, host: {}, signed_in: {}, usage: {}, secrets: {}, known: {}};     // before the broker answered
export const FRESH = {id: '', nick: '', on: true, via: 'own', tool: 'cc', url: '', real: '', secret: '', effort: '', slow: false, ctx: '', code: true, aka: '', by: 'all', who: ''};
// The settings that name one model. The fallback models, the repos and the kinds of work do too, see renamed().
const DEFAULT = 'NATIVE_FALLBACK_MODEL', CHAIN = 'USAGE_CAP_FALLBACK_CHAIN', REVIEWS = ['MR_REVIEWER_MODEL', 'MR_REVIEW_QUICK_MODEL', 'MR_REVIEW_STANDARD_MODEL', 'MR_REVIEW_FULL_MODEL'];
export const LIMIT = {claude5: 'USAGE_CAP_FIVE_HOUR_THRESHOLD', claude7: 'USAGE_CAP_SEVEN_DAY_THRESHOLD', codex5: 'CODEX_USAGE_CAP_FIVE_HOUR_THRESHOLD', codex7: 'CODEX_USAGE_CAP_SEVEN_DAY_THRESHOLD'};

// The model a setting means, the way models.find() reads it: its name, then every other name, then the exact version.
export const called = (name, e) => [name.toLowerCase(), slug(name), ...(e.names || []).map((x) => x.trim().toLowerCase())];
export function find(table, name){
  if(typeof name !== 'string' || !name.trim()) return '';
  const low = name.trim().toLowerCase(), all = Object.entries(table);
  return (table[name.trim()] ? name.trim() : '') || (all.find(([n, e]) => called(n, e).includes(low)) || all.find(([, e]) => e.via === 'claude' && e.model.toLowerCase() === low) || [''])[0];
}
const isOn = (e) => e.on ?? true;

export function readModels(view, get){
  const t = view.table, form = ([id, e]) => ({...FRESH, id, nick: id, on: isOn(e), via: e.via, tool: e.via === 'own' ? e.runs : e.via === 'host' ? view.host[id]?.runs || 'cc' : e.via === 'codex' ? 'codex' : 'cc', url: e.url || '', real: e.model, secret: e.secret || '', effort: e.effort || '',
    slow: !!e.slow, ctx: text(e.context), code: e.code ?? true, aka: (e.names || []).join(', '), by: Array.isArray(e.who) ? 'some' : e.who || 'all', who: Array.isArray(e.who) ? e.who.join(', ') : ''});
  // Without a default of its own the broker takes the first model that workers may use (models.default).
  const first = view.saved ? (Object.entries(t).find(([, e]) => isOn(e)) || [''])[0] : '';
  return {models: Object.entries(t).map(form).sort((a, b) => a.nick.localeCompare(b.nick)),
    pick: {dflt: find(t, get(DEFAULT)) || first, full: !!get('USAGE_CAP_FALLBACK_ENABLED'), chain: parts(text(get(CHAIN)).replace(/,/g, ', ')).map((n) => n.trim()).filter(Boolean).map((n) => find(t, n) || n).join(', '), ...Object.fromEntries(Object.entries(LIMIT).map(([f, n]) => [f, text(get(n))]))}};
}
function entry(v, num){
  const own = v.via === 'own', ctx = own ? num(v.ctx) : '';
  return {via: v.via, model: v.real.trim(), ...(own && {runs: v.tool, url: v.url.trim().replace(/\/+$/, '')}), ...(own && v.secret && {secret: v.secret}), ...(v.effort && v.via !== 'host' && {effort: v.effort}), ...(own && v.slow && {slow: true}), ...(ctx && {context: ctx}),
    ...(!v.code && {code: false}), ...(!v.on && {on: false}), ...(parts(v.aka).length && {names: parts(v.aka)}), ...(v.by !== 'all' && {who: v.by === 'none' ? 'none' : parts(v.who)})};
}
// What a save sets. `was`: the form as it is saved, null for a new model. The table is always written as a whole.
export function writeModel(v, was, all, view, num){
  const set = {}, get = (n) => all.get(n)?.value, name = v.nick.trim(), old = view.table, table = {};
  for(const [n, e] of Object.entries(old)) if(was && n === was.id) table[name] = entry(v, num); else table[n] = e;
  if(!was) table[name] = entry(v, num);
  set.models = table;
  const free = (n) => !all.get(n)?.service;
  if(was) renamed((n) => find(old, n) === was.id && find(table, n) !== name ? name : n, get, (n, x) => { if(free(n)) set[n] = x; });
  else if(!find(table, get(DEFAULT)) && !Object.keys(old).length && free(DEFAULT)) set[DEFAULT] = name;       // the first model is the default
  return set;
}
// Everything that names a model gets its new name.
function renamed(to, get, set){
  for(const n of [DEFAULT, ...REVIEWS]){ const x = get(n); if(typeof x === 'string' && x && to(x) !== x) set(n, to(x)); }
  const chain = text(get(CHAIN)), now = chain.split(',').map((x) => to(x.trim())).join(','); if(chain.split(',').map((x) => x.trim()).join(',') !== now) set(CHAIN, now);
  const pins = obj(get('repo_model_pins')), rows = obj(get('rows')), deep = (o, fields) => Object.fromEntries(Object.entries(o).map(([k, x]) => [k, typeof x === 'string' && (!fields || fields.includes(k)) ? to(x) : x]));
  const pins1 = Object.fromEntries(Object.entries(pins).map(([k, x]) => [k, k[0] === '_' ? x : typeof x === 'string' ? to(x) : deep(obj(x))])), rows1 = Object.fromEntries(Object.entries(rows).map(([k, x]) => [k, deep(obj(x), ['backend', 'model_pin', 'model'])]));
  const routes = get('routes'), routes1 = Array.isArray(routes) && routes.map((r) => typeof r?.model === 'string' ? {...r, model: to(r.model)} : r); if(routes1 && JSON.stringify(routes1) !== JSON.stringify(routes)) set('routes', routes1);
  if(JSON.stringify(pins1) !== JSON.stringify(pins)) set('repo_model_pins', pins1); if(JSON.stringify(rows1) !== JSON.stringify(rows)) set('rows', rows1);
}
export const writePick = (v, on, plain, set, view, num) => {
  if(on('dflt')) set[DEFAULT] = v.dflt; if(on('full')) set.USAGE_CAP_FALLBACK_ENABLED = v.full; if(on('chain')) set[CHAIN] = parts(v.chain).join(',');
  for(const [f, n] of Object.entries(LIMIT)) if(on(f)) plain(n, num(v[f]));
  if(!view.saved) set.models = view.table;                // these rules are about the models of the table, so it is taken over
};
export const without = (id, view) => ({set: {models: Object.fromEntries(Object.entries(view.table).filter(([n]) => n !== id))}, reset: []});

// Who uses a model, in words. A kind of work counts with a model of its own, reviews also with one for a size.
const NTH =['First', 'Second', 'Third', 'Fourth', 'Fifth'];
export function usedBy(id, C, view, get){
  const is = (n) => !!n && find(view.table, n) === id, chain = C.pick.full ? parts(C.pick.chain) : [];
  return [...C.work.filter((w) => is(w.model) || 'small' in w && REVIEWS.some((n) => is(get(n)))).map((w) => w.name),
    ...C.repos.filter((r) => is(r.pin) || is(r.rpin)).map((r) => 'Repo ' + r.name), ...chain.flatMap((x, i) => x === id ? [chain.length > 1 ? (NTH[i] || 'Another') + ' fallback' : 'Fallback'] : []), ...(C.pick.dflt === id ? ['Default model'] : [])];
}
