// access-rules.js: the rules file as the Access page works with it, and what somebody may do by it. No page, no requests.
//
// can() asks the same question as access.py, only to show the answer. The broker checks everything itself, and
// tests/access-vectors.json runs against both. `who` is a letter and a name: g: group, p: person, t: token, x:anyone, x:local.
// A rule is {role, agents, work, until}, with a reach of {mode: all|some|none, hide: [], pick: []} and until in ms or null.
export const PERMS = [
  ['Agents', 'agents', [
    ['agents.see', 'See it', 'Name, status, model and what it is working on'],
    ['agents.read', 'Read its transcript', 'Also its details panel and pictures'],
    ['agents.message', 'Message it', 'Text and pictures'],
    ['agents.stop', 'Stop it', 'Ends the current turn, also to send a message now'],
    ['agents.compact', 'Compact or clear it', ''],
    ['agents.answer', 'Answer its questions', 'Can approve a command the agent asks about', 'A yes here can let the agent run a command that changes or deletes things.'],
    ['agents.pane', 'Watch the live pane', 'The terminal as it is, nothing left out', 'The transcript hides passwords it finds. The live terminal hides nothing.'],
    ['agents.type', 'Type into the pane', 'As good as a shell on that agent’s account, and on every session of the same tmux socket',
      'Whoever may type can run any command as that agent, without being asked again. From one pane they reach every session on the same tmux socket, also of agents that are hidden here. Separate sockets or accounts keep agents apart.']]],
  ['Tickets and runs', 'work', [
    ['work.see', 'See them', 'Title, status, model and queue place'],
    ['work.read', 'Read logs and transcripts', 'Text is shown as it is and can mention anything'],
    ['work.message', 'Message a running worker', ''],
    ['work.cancel', 'Cancel', ''],
    ['work.rerun', 'Rerun', 'Also settle a run that a restart cut off'],
    ['work.front', 'Move to front', ''],
    ['work.model', 'Choose the model for a rerun', '']]],
  ['The broker itself', 'broker', [
    ['broker.usage', 'See usage and cost', ''],
    ['broker.pause', 'Pause new work', ''],
    ['broker.settings', 'Change worker settings', 'Models and limits for every new run'],
    ['broker.modules', 'Reload modules', ''],
    ['broker.log', 'Read the log', 'Shows names of hidden agents', 'The log names every agent and person, also the ones hidden from whoever reads it.'],
    ['broker.setup', 'Change the setup', 'Repos, kinds of work, models and connections', 'A setting can start other programs with the broker’s rights. Only Admin has this from the start.'],
    ['broker.roles', 'Manage access', 'As good as Admin', 'Whoever may change access can give themself everything else.']]]];
export const ALLP = PERMS.flatMap((g) => g[2].map((p) => p[0]));
export const labelOf = (id) => (PERMS.flatMap((g) => g[2]).find((p) => p[0] === id) || [])[1] || id;
export const NEEDS = {'agents.read': 'agents.see', 'agents.message': 'agents.see', 'agents.stop': 'agents.see', 'agents.compact': 'agents.see', 'agents.answer': 'agents.see',
  'agents.pane': 'agents.see', 'agents.type': 'agents.pane', 'work.read': 'work.see', 'work.message': 'work.see', 'work.cancel': 'work.see', 'work.rerun': 'work.see',
  'work.front': 'work.see', 'work.model': 'work.rerun'};
export const READING = ['agents.see', 'agents.read', 'work.see', 'work.read', 'broker.usage'];     // all that a script can get
const OPER = ALLP.filter((p) => !['agents.answer', 'agents.pane', 'agents.type'].includes(p) && (!p.startsWith('broker.') || p === 'broker.usage'));
export const BUILT = [
  {id: 'admin', name: 'Admin', built: 1, about: 'Everything, on everything', perms: ALLP.slice()},
  {id: 'operator', name: 'Operator', built: 1, about: 'Runs the day: message, stop, cancel, rerun', perms: OPER},
  {id: 'read-only', name: 'Read-only', built: 1, about: 'Sees and reads, changes nothing', perms: ALLP.filter((p) => READING.includes(p))}];

export const all = (...except) => ({mode: 'all', hide: except, pick: []}), some = (...pick) => ({mode: 'some', hide: [], pick}), none = () => ({mode: 'none', hide: [], pick: []});
export const rule = (role, agents = all(), work = all(), until = null) => ({role, agents, work, until});
export const withNeeds = (list) => { const l = new Set(list); for(const p of [...l]) for(let q = p; q; q = NEEDS[q]) l.add(q); return ALLP.filter((p) => l.has(p)); };
export function withoutPerm(list, perm){
  const l = new Set(list); l.delete(perm);
  for(let i = 0; i < 3; i++) for(const q of [...l]) if(NEEDS[q] && !l.has(NEEDS[q])) l.delete(q);
  return ALLP.filter((p) => l.has(p));
}

/* ---- the file and the page: two views of the same rules */
const KEY = {g: 'group', p: 'person', t: 'token'};
export const whoOf = (r) => r.anyone ? 'x:anyone' : r.local ? 'x:local' : r.group ? 'g:' + r.group : r.person ? 'p:' + r.person : 't:' + r.token;
const partsOf = (r) => JSON.stringify([r.role, r.agents, r.work, r.until]);
export function fromDoc(doc){
  const lower = (v) => v.startsWith('kind:') ? v.toLowerCase() : v;
  const sc = (v) => v === 'all' ? all() : Array.isArray(v) ? some(...v.map(lower)) : v && v.all ? all(...(v.except || []).map(lower)) : none(), rules = {};
  (doc.rules || []).forEach((raw, at) => {
    const x = raw.where, admin = raw.role === 'admin', r = rule(raw.role, admin || !x ? all() : sc(x.agents), admin || !x ? all() : sc(x.work), raw.until ? Date.parse(raw.until) : null);
    (rules[whoOf(raw)] = rules[whoOf(raw)] || []).push({...r, raw, at, was: partsOf(r)});
  });
  const roles = BUILT.concat((doc.roles || []).map((raw) => ({id: raw.id, name: raw.name || raw.id, about: raw.about || '', perms: withNeeds(raw.may || []), raw})));
  return {rules, roles};
}
// The document for these rules. What was not touched stays as it was written, with its place, its comments ("_...") and the
// spelling of its date. A new rule goes behind the last one for the same group or person.
export function toDoc({rules, roles}, doc = {version: 1}){
  const notes = (o) => Object.fromEntries(Object.entries(o || {}).filter(([k]) => k[0] === '_'));
  const sc = (w) => w.mode === 'none' ? undefined : w.mode === 'all' ? (w.hide.length ? {all: true, except: w.hide} : 'all') : w.pick;
  const write = (w, r) => {
    if(r.raw && r.was === partsOf(r)) return r.raw;
    const full = r.role === 'admin' || ['agents', 'work'].every((k) => r[k].mode === 'all' && !r[k].hide.length), reach = {agents: sc(r.agents), work: sc(r.work)};
    for(const k of Object.keys(reach)) if(reach[k] === undefined) delete reach[k];
    const until = r.raw && r.raw.until && Date.parse(r.raw.until) === r.until ? r.raw.until : r.until && new Date(r.until).toISOString().slice(0, 16) + 'Z';
    return {...(w === 'x:anyone' ? {anyone: true} : w === 'x:local' ? {local: true} : {[KEY[w[0]]]: w.slice(2)}), role: r.role, ...(full ? {} : {where: {...notes(r.raw && r.raw.where), ...reach}}), ...(until ? {until} : {}), ...notes(r.raw)};
  };
  const lines = Object.entries(rules).flatMap(([w, l]) => { const last = Math.max(-1, ...l.map((r) => r.at ?? -1)); return l.map((r) => ({at: r.at ?? (last < 0 ? Infinity : last + .5), out: write(w, r)})); });
  const own = roles.filter((r) => !r.built).map((r) => r.raw && r.name === (r.raw.name || r.id) && String(r.perms) === String(withNeeds(r.raw.may || [])) ? r.raw
    : {id: r.id, name: r.name, about: r.about, ...notes(r.raw), may: r.perms});
  return {...notes(doc), version: 1, roles: own, rules: lines.sort((a, b) => a.at === b.at ? 0 : a.at - b.at).map((l) => l.out)};
}
/* short things on one line, long ones broken up */
export function fmt(v, pad = '', used = 0){
  if(v === null || typeof v !== 'object') return JSON.stringify(v);
  const arr = Array.isArray(v), [a, z] = arr ? '[]' : '{}', kids = arr ? v.map((x) => ['', x]) : Object.entries(v).filter((e) => e[1] !== undefined).map(([k, x]) => [JSON.stringify(k) + ': ', x]);
  const flat = (x) => x === null || typeof x !== 'object' ? JSON.stringify(x) : Array.isArray(x) ? '[' + x.map(flat).join(', ') + ']' : '{' + Object.entries(x).filter((e) => e[1] !== undefined).map(([k, y]) => JSON.stringify(k) + ': ' + flat(y)).join(', ') + '}';
  const one = flat(v), inner = pad + '  '; if(!kids.length || (pad && pad.length + used + one.length <= 100 && !(arr && pad.length < 3 && typeof v[0] === 'object'))) return one;
  if(arr && v.every((x) => typeof x !== 'object')){ const rows = ['']; for(const x of v.map((y) => JSON.stringify(y))){ if(rows.at(-1) && (inner + rows.at(-1) + x).length > 98) rows.push(''); rows[rows.length - 1] += (rows.at(-1) ? ', ' : '') + x; } return a + '\n' + inner + rows.join(',\n' + inner) + '\n' + pad + z; }
  return a + '\n' + kids.map(([k, x]) => inner + k + fmt(x, inner, k.length)).join(',\n') + '\n' + pad + z;
}

/* ---- the check: who + permission + thing. Everything the page shows asks this and nothing else. */
export const ended = (r, now = Date.now()) => !!r.until && r.until <= now;
// t: {name, box} for an agent, {repo, kind} for work, {later: 1} for whatever comes later, null for the broker or for "all of them"
export function covers(r, area, t){
  if(area === 'broker' || r.role === 'admin') return true;
  const w = r[area];
  if(w.mode === 'none') return false;
  if(w.mode === 'all' && (!w.hide.length || (t && t.later))) return true;
  if(!t || t.later) return false;
  if(area === 'agents'){
    const names = w.mode === 'all' ? w.hide : w.pick, box = t.box || null, there = box !== null && names.includes('box:' + box);
    if(!t.name) return false;
    if(w.mode === 'some') return names.includes(t.name) && !t.name.startsWith('box:') || there;
    return !(box === null && names.some((n) => n.startsWith('box:'))) && !names.includes(t.name) && !there;     // it could be on the box that is left out
  }
  if(t.repo == null || !(t.repo || t.kind)) return false;             // a place that nobody knows
  const place = t.repo ? 'repo:' + t.repo : 'kind:' + t.kind.toLowerCase();    // a run is in one place only
  return w.mode === 'some' ? w.pick.includes(place) : !w.hide.includes(place);
}
// `mine`: the rules that count for somebody. `perms(role)`: what a role has.
export const allows = (mine, perms, perm, t, now) => mine.some((r) => !ended(r, now) && perms(r.role).includes(perm) && covers(r, perm.split('.')[0], t));
