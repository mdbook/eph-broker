// The editor for access.json: CodeMirror 6 + what this file may say. The page passes the names it knows (vocab).
import {EditorState, Prec} from '@codemirror/state';
import {EditorView, keymap, lineNumbers, highlightActiveLine, highlightActiveLineGutter, drawSelection, hoverTooltip} from '@codemirror/view';
import {defaultKeymap, history, historyKeymap, undo, redo} from '@codemirror/commands';
import {syntaxTree, ensureSyntaxTree, HighlightStyle, syntaxHighlighting, bracketMatching, foldGutter, foldKeymap, indentOnInput} from '@codemirror/language';
import {json} from '@codemirror/lang-json';
import {linter, lintGutter, lintKeymap, forceLinting} from '@codemirror/lint';
import {autocompletion, completionKeymap, closeBrackets, closeBracketsKeymap, acceptCompletion, startCompletion} from '@codemirror/autocomplete';
import {search, searchKeymap, openSearchPanel, highlightSelectionMatches} from '@codemirror/search';
import {tags as t} from '@lezer/highlight';

const WHO = {group: 'group', person: 'person', token: 'token'};
const FIELDS = {
  '': {version: 'Always 1', roles: 'Your own roles', rules: 'Who gets which role, and where'},
  rules: {group: 'A group from the login', person: 'One person', token: 'A script with a read token', anyone: 'Everybody who is signed in', local: 'Scripts on this machine', role: 'What they may do', where: 'Leave it out for everywhere', until: 'When it ends'},
  where: {agents: 'Which agents', work: 'Which tickets and runs'},
  scope: {all: 'Everything', except: 'but not these'},
  roles: {id: 'The name rules use', name: 'What the page shows', about: 'One line about it', may: 'What it allows'}};

/* ---- the file as a tree with positions */
function read(state, n){
  const out = {from: n.from, to: n.to, kind: n.name};
  if(n.name === 'Object') out.props = n.getChildren('Property').map((p) => { const k = p.getChild('PropertyName'), v = p.lastChild; return {key: text(state, k), from: k.from, to: k.to, val: v && v.from >= k.to ? read(state, v) : null}; });
  else if(n.name === 'Array'){ out.items = []; for(let c = n.firstChild; c; c = c.nextSibling) if(!'[],'.includes(c.name) && !c.type.isError) out.items.push(read(state, c)); }
  else out.v = text(state, n);
  return out;
}
function text(state, n){ const s = state.sliceDoc(n.from, n.to); try { return JSON.parse(s); } catch { return s.replace(/^"|"$/g, ''); } }
const get = (o, k) => o && o.props ? (o.props.find((p) => p.key === k) || {}).val : undefined;
const tree = (state) => { const top = (ensureSyntaxTree(state, state.doc.length, 200) || syntaxTree(state)).topNode.firstChild; return top ? read(state, top) : null; };

/* ---- mistakes */
function far(a, b){ let row = [...Array(b.length + 1).keys()]; for(let i = 1; i <= a.length; i++){ const next = [i]; for(let j = 1; j <= b.length; j++) next[j] = Math.min(next[j - 1] + 1, row[j] + 1, row[j - 1] + (a[i - 1] !== b[j - 1])); row = next; } return row[b.length]; }
const near = (word, list) => list.map((x) => [far(String(word).toLowerCase(), x.toLowerCase()), x]).filter(([d, x]) => d <= Math.max(2, x.length / 4)).sort((a, b) => a[0] - b[0]).map((x) => x[1])[0];
function syntax(doc){
  try { JSON.parse(doc); return null; } catch(e){
    const m = /position (\d+)/.exec(e.message) || [], line = /line (\d+) column (\d+)/.exec(e.message);
    let pos = m[1] !== undefined ? +m[1] : line ? doc.split('\n').slice(0, line[1] - 1).join('\n').length + +line[2] : doc.length, say = 'This is not valid JSON.';
    if(/Expected ',' or/.test(e.message)) say = 'A comma or a closing bracket is missing here.';
    else if(/property name|token '?[\]},]/i.test(e.message)) say = 'There is a comma too many here, or a name without quotes.';
    else if(/end of|Unterminated/i.test(e.message)) say = 'The file stops too early: a quote or a bracket is still open.';
    if(!/not valid/.test(say)) while(pos > 1 && /\s/.test(doc[pos - 1] || ' ')) pos--;          // point at the line that lacks it, not the one after
    if(!/too many/.test(say) || doc[pos] !== ',') pos = Math.max(0, Math.min(pos, doc.length) - 1);
    return {from: pos, to: Math.min(doc.length, pos + 1), severity: 'error', message: say};
  }
}
export function check(state, V){
  const doc = state.doc.toString(), bad = syntax(doc); if(bad) return [bad];
  const out = [], top = tree(state);
  const add = (at, severity, message, fix) => out.push({from: at.from, to: at.to, severity, message, actions: fix ? [{name: 'Change to \u201c' + fix + '\u201d', apply: (view, from, to) => view.dispatch({changes: {from, to, insert: JSON.stringify(fix)}})}] : []});
  const list = (v, what) => { if(!v) return []; if(v.kind !== 'Array'){ add(v, 'error', what + ' has to be a list: [ \u2026 ]'); return []; } return v.items; };
  const known = (at, list, severity, say) => { if(!list.includes(at.v)) add(at, severity, say(at.v), near(at.v, list)); };
  const fields = (o, set) => { const had = new Set(); for(const p of o.props){ if(had.has(p.key)) add(p, 'error', '\u201c' + p.key + '\u201d is here twice.'); had.add(p.key); if(p.key[0] !== '_' && !FIELDS[set][p.key]) add(p, 'error', 'There is no setting \u201c' + p.key + '\u201d here.', near(p.key, Object.keys(FIELDS[set]))); } };
  if(!top || top.kind !== 'Object'){ add(top || {from: 0, to: 0}, 'error', 'The file has to start with {'); return out; }
  fields(top, '');
  const agents = V.agents.map((a) => a.name), places = agents.concat(V.boxes.map((b) => 'box:' + b)), work = V.kinds.map((k) => 'kind:' + k).concat(V.repos.map((r) => 'repo:' + r));
  const ids = V.builtin.map((r) => r.id);
  for(const r of list(get(top, 'roles'), 'roles')){
    if(r.kind !== 'Object'){ add(r, 'error', 'A role has to be { \u2026 }'); continue; }
    fields(r, 'roles'); const id = get(r, 'id');
    if(!id) add({from: r.from, to: r.from + 1}, 'error', 'This role has no id.'); else { if(ids.includes(id.v)) add(id, 'error', 'There is already a role \u201c' + id.v + '\u201d.'); ids.push(id.v); }
    if(!get(r, 'may')) add({from: r.from, to: r.from + 1}, 'warning', 'This role allows nothing: \u201cmay\u201d is missing.');
    for(const p of list(get(r, 'may'), 'may')) known(p, V.perms.map((x) => x.id), 'error', (v) => 'There is no permission \u201c' + v + '\u201d.');
  }
  const rules = list(get(top, 'rules'), 'rules'); let admin = false;
  for(const r of rules){
    if(r.kind !== 'Object'){ add(r, 'error', 'A rule has to be { \u2026 }'); continue; }
    fields(r, 'rules'); const head = {from: r.from, to: r.from + 1};
    const who = r.props.filter((p) => ['group', 'person', 'token', 'anyone', 'local'].includes(p.key));
    if(!who.length) add(head, 'error', 'For whom? Add a group, person or token.'); else if(who.length > 1) add(who[1], 'error', 'One rule is for one group, person or token.');
    else if(who[0].val && (WHO[who[0].key] ? !who[0].val.v || who[0].val.kind !== 'String' : who[0].val.v !== true)) add(who[0].val, 'error', WHO[who[0].key] ? 'The name is missing.' : 'This has to be true.');
    const role = get(r, 'role'), until = get(r, 'until'), where = get(r, 'where');
    if(!role) add(head, 'error', 'This rule has no role.'); else known(role, ids, 'error', (v) => 'There is no role \u201c' + v + '\u201d.');
    if(until){ const at = Date.parse(until.v); if(until.kind !== 'String' || !at) add(until, 'error', 'Not a date. Write it like 2027-01-31T23:59Z.'); else if(at < Date.now()) add(until, 'info', 'This rule has ended, so it does nothing.'); }
    if(role && role.v === 'admin' && !until) admin = true;
    if(!where) continue;
    if(where.kind !== 'Object'){ add(where, 'error', '\u201cwhere\u201d has to be { \u2026 }'); continue; }
    fields(where, 'where');
    if(role && role.v === 'admin') add(where, 'info', 'Admin always covers everything, so \u201cwhere\u201d does nothing here.');
    for(const [area, names] of [['agents', places], ['work', work]]){
      let v = get(where, area); if(!v) continue;
      if(v.kind === 'String'){ if(v.v !== 'all') add(v, 'error', 'Write \u201call\u201d or a list.', 'all'); continue; }
      if(v.kind === 'Object'){ fields(v, 'scope'); v = get(v, 'except'); if(!v) continue; }
      for(const x of list(v, area)) known(x, names, 'warning', (n) => 'Nothing is called \u201c' + n + '\u201d right now.');
    }
  }
  if(!admin) add({from: 0, to: 1}, 'error', 'Nobody would be Admin. Keep one rule with the role admin and no end date.');
  return out.sort((a, b) => a.from - b.from);
}

/* ---- where the cursor is: the names of the settings around it */
function around(state, pos){
  let n = syntaxTree(state).resolveInner(pos, -1); const leaf = n, path = [];
  for(; n; n = n.parent) if(n.name === 'Property' && n.getChild('PropertyName') && !(n.getChild('PropertyName').from === leaf.from)) path.unshift(text(state, n.getChild('PropertyName')));
  return {leaf, path};
}
function names(path, V){
  const key = path[path.length - 1], area = path.includes('work') ? 'work' : 'agents';
  const agents = V.agents.map((a) => ({label: a.name, detail: a.role + ', ' + a.box}));
  if(key === 'role') return V.roles().map((r) => ({label: r.id, detail: r.about}));
  if(WHO[key]) return V.who(key).map((x) => ({label: x, detail: WHO[key]}));
  if(key === 'may') return V.perms.map((p) => ({label: p.id, detail: p.label, info: p.about || undefined}));
  if(key === 'until') return V.dates.map(([label, v]) => ({label: v, detail: label}));
  if(key === 'except' || key === 'agents' || key === 'work'){
    const list = area === 'work' ? V.kinds.map((k) => ({label: 'kind:' + k, detail: 'work without a repo'})).concat(V.repos.map((r) => ({label: 'repo:' + r, detail: 'repo'}))) : agents.concat(V.boxes.map((b) => ({label: 'box:' + b, detail: 'every agent there'})));
    return key === 'except' ? list : [{label: 'all', detail: 'everything'}, ...list];
  }
  return [];
}
const setOf = (path) => { const k = path[path.length - 1]; return !path.length ? '' : k === 'agents' || k === 'work' ? 'scope' : FIELDS[k] ? k : null; };
const START = {anyone: 'true', local: 'true', all: 'true', where: '{}', may: '[]', except: '[]', agents: '[]', work: '[]', roles: '[]', rules: '[]', version: '1'};
const complete = (V) => (ctx) => {
  const {leaf, path} = around(ctx.state, ctx.pos), quoted = leaf.name === 'String' || leaf.name === 'PropertyName';
  if(!quoted && !ctx.explicit) return null;
  let obj = leaf; while(obj && !['Object', 'Array'].includes(obj.name)) obj = obj.parent;
  const isKey = leaf.name === 'PropertyName' || (!quoted && obj && obj.name === 'Object');
  const from = quoted ? leaf.from + 1 : ctx.pos, closed = quoted && leaf.to - leaf.from > 1 && ctx.state.sliceDoc(leaf.to - 1, leaf.to) === '"', to = quoted ? Math.max(ctx.pos, closed ? leaf.to - 1 : leaf.to) : ctx.pos;
  if(isKey){
    const set = setOf(path); if(set === null || !FIELDS[set]) return null;
    const had = obj ? obj.getChildren('Property').map((p) => p.getChild('PropertyName')).filter((k) => k && k.from !== leaf.from).map((k) => text(ctx.state, k)) : [];
    const taken = (k) => had.includes(k) || (set === 'rules' && ['group', 'person', 'token', 'anyone', 'local'].includes(k) && had.some((h) => ['group', 'person', 'token', 'anyone', 'local'].includes(h)));
    return {from, to, validFor: /^\w*$/, options: Object.entries(FIELDS[set]).filter(([k]) => !taken(k)).map(([k, detail]) => ({label: k, detail, type: 'property', apply(view, c, a, b){
      const s = quoted ? a - 1 : a, e = quoted && view.state.sliceDoc(b, b + 1) === '"' ? b + 1 : b;
      if(/^\s*:/.test(view.state.sliceDoc(e, e + 20))) return view.dispatch({changes: {from: s, to: e, insert: '"' + k + '"'}, selection: {anchor: s + k.length + 2}});
      const v = START[k] || '""', ins = '"' + k + '": ' + v; view.dispatch({changes: {from: s, to: e, insert: ins}, selection: {anchor: s + ins.length - (/["\]}]$/.test(v) ? 1 : 0)}});
      if(v === '""') setTimeout(() => startCompletion(view), 30);
    }}))};
  }
  const inList = obj && obj.name === 'Array', had = inList ? obj.getChildren('String').filter((n) => n.from !== leaf.from).map((n) => text(ctx.state, n)) : [];
  const opts = names(path, V).filter((o) => !(inList && (o.label === 'all' || had.includes(o.label))));
  if(!opts.length) return null;
  return {from, to, validFor: /^[\w:.-]*$/, options: opts.map((o) => ({...o, type: 'constant', apply: quoted ? undefined : JSON.stringify(o.label)}))};
};
const hover = (V) => hoverTooltip((view, pos) => {
  const {leaf, path} = around(view.state, pos), key = leaf.name === 'PropertyName'; if(!key && leaf.name !== 'String') return null;
  const v = text(view.state, leaf), role = V.roles().find((r) => r.id === v), perm = V.perms.find((p) => p.id === v), a = V.agents.find((x) => x.name === v);
  let own = path; if(key && own[own.length - 1] === v) own = own.slice(0, -1);
  const say = key ? (FIELDS[setOf(own) ?? 'none'] || {})[v] : path[path.length - 1] === 'role' ? role && role.name + ': ' + role.about : perm ? perm.label + (perm.about ? '. ' + perm.about : '') + (perm.care ? '. ' + perm.care : '') : a ? a.role + ' on ' + a.box : '';
  if(!say) return null;
  return {pos: leaf.from, end: leaf.to, above: true, create(){ const dom = document.createElement('div'); dom.className = 'ed-hover'; dom.textContent = say; return {dom}; }};
}, {hoverTime: 250});

const colors = HighlightStyle.define([{tag: t.propertyName, class: 'ed-key'}, {tag: t.string, class: 'ed-str'}, {tag: [t.number, t.bool, t.null], class: 'ed-lit'}, {tag: [t.punctuation, t.separator, t.squareBracket, t.brace], class: 'ed-pun'}]);

export function open({parent, doc, vocab: V, tell, save}){
  let timer;
  const say = (view) => { const s = view.state, pos = s.selection.main.head, line = s.doc.lineAt(pos), top = tree(s), rules = get(top, 'rules');
    tell({text: s.doc.toString(), problems: check(s, V).map((d) => ({...d, line: s.doc.lineAt(d.from).number})), rule: rules && rules.items ? rules.items.findIndex((r) => r.from <= line.to && r.to >= pos) : -1, line: line.number, col: pos - line.from + 1}); };
  const view = new EditorView({parent, state: EditorState.create({doc, extensions: [
    lintGutter(), lineNumbers(), foldGutter(), history(), drawSelection(), indentOnInput(), bracketMatching(), closeBrackets(), highlightActiveLine(), highlightActiveLineGutter(), highlightSelectionMatches(),
    json(), syntaxHighlighting(colors), search({top: true}), linter((v) => check(v.state, V), {delay: 150}), autocompletion({override: [complete(V)], icons: false}), hover(V), EditorView.lineWrapping,
    EditorView.contentAttributes.of({'aria-label': 'access.json', spellcheck: 'false', autocapitalize: 'off'}),
    Prec.highest(keymap.of([{key: 'Mod-s', preventDefault: true, run: () => { save(); return true; }}, {key: 'Tab', run: acceptCompletion}])),   // Tab leaves the editor when no list is open
    keymap.of([...closeBracketsKeymap, ...defaultKeymap, ...searchKeymap, ...historyKeymap, ...foldKeymap, ...completionKeymap, ...lintKeymap]),
    EditorView.updateListener.of((u) => { if(u.docChanged || u.selectionSet){ clearTimeout(timer); timer = setTimeout(() => say(u.view), 80); } })]})});
  say(view);
  return {view, now: () => check(view.state, V), text: () => view.state.doc.toString(),
    set(next){ const line = view.state.doc.lineAt(view.state.selection.main.head).number; view.dispatch({changes: {from: 0, to: view.state.doc.length, insert: next}}); const d = view.state.doc; view.dispatch({selection: {anchor: d.line(Math.min(line, d.lines)).from}, scrollIntoView: true}); forceLinting(view); },
    go(from, to = from){ view.dispatch({selection: {anchor: from, head: to}, effects: EditorView.scrollIntoView(from, {y: 'center'})}); view.focus(); forceLinting(view); },
    addRule(kind){ const r = get(tree(view.state), 'rules'); if(!r || !r.items) return false; const last = r.items[r.items.length - 1], at = last ? last.to : r.from + 1, head = (last ? ',' : '') + '\n    {"' + kind + '": "';
      view.dispatch({changes: {from: at, insert: head + '", "role": "read-only"}' + (last ? '' : '\n  ')}, selection: {anchor: at + head.length}, effects: EditorView.scrollIntoView(at, {y: 'center'})}); view.focus(); setTimeout(() => startCompletion(view), 30); return true; },
    undo: () => { undo(view); view.focus(); }, redo: () => { redo(view); view.focus(); }, find: () => openSearchPanel(view), stop(){ clearTimeout(timer); view.destroy(); }};
}
