// access-file.js: the rules file itself in an editor: colors, mistakes at the line, names to pick from, and what saving
// changes in plain words. Loaded when somebody opens it, and only then the editor under vendor/ too (vendor/README.md).
//
// The checks in the editor are a help while typing. What counts is the broker's own check when it is saved, and a mistake
// that only the broker finds moves the cursor to its line.
import {esc, andList, plural, st, btn, lnk, ask} from './frame.js';
import {PERMS, BUILT, fromDoc, fmt, ended} from './access-rules.js';

const EDITOR = '/web/vendor/access-editor-1.js';
let loading = null;
function editorCode(){
  return loading = loading || new Promise((done, fail) => {
    const s = document.createElement('script'); s.src = EDITOR; s.onload = () => done(window.AccessEditor);
    s.onerror = () => { loading = null; s.remove(); fail(new Error('try again')); };
    document.head.append(s);
  });
}

export function editor({S, f, put, load, nameOf, ruleWords, wordList, ago, dayEnd, everybody, render, inState}){
  let ED = null, base = '', revision = '', now = null, said = [];      // said: what the broker found in the text as it is now
  const $ = (id) => f.dialog.querySelector('#' + id);
  const dirty = () => !!ED && ED.text() !== base;
  const draftOf = (text) => { try { return fromDoc(JSON.parse(text)); } catch(e){ return null; } };

  function changes(next){
    const out = [], old = {rules: S.rules, roles: S.roles}, same = (a, b) => JSON.stringify(a) === JSON.stringify(b), bare = (l) => l.map((r) => [r.role, r.agents, r.work, r.until]), look = (r) => r && [r.name, r.about, r.perms];
    for(const w of new Set([...Object.keys(old.rules), ...Object.keys(next.rules)])){ const a = old.rules[w] || [], b = next.rules[w] || []; if(!same(bare(a), bare(b))) out.push([nameOf(w), ruleWords(a), inState(next, () => ruleWords(b))]); }
    for(const id of new Set([...old.roles, ...next.roles].map((r) => r.id))){ const a = old.roles.find((r) => r.id === id), b = next.roles.find((r) => r.id === id); if(!same(look(a), look(b))) out.push(['Role ' + (b || a).name, a ? plural(a.perms.length, 'permission') : 'Not there', b ? plural(b.perms.length, 'permission') : 'Deleted']); }
    return out;
  }
  const vocab = () => ({agents: S.agents.map((a) => ({name: a.name, role: a.role || 'Agent', box: a.boxes.join(', ') || 'no known box'})), boxes: S.boxes, kinds: S.kinds, repos: S.repos,
    perms: PERMS.flatMap((g) => g[2].map((p) => ({id: p[0], label: p[1], about: p[2], care: p[3]}))), builtin: BUILT,
    roles: () => (draftOf(ED ? ED.text() : '') || S).roles, who: (k) => { const l = everybody().filter((w) => w[0] === k[0]).map((w) => w.slice(2)); return k === 'group' ? [...new Set([...l, ...S.people.flatMap((p) => p.groups)])] : l; },
    dates: [['Tomorrow', 1], ['In a week', 7], ['In a month', 30], ['In three months', 90]].map(([t, n]) => [t, new Date(dayEnd(n)).toISOString().slice(0, 16) + 'Z'])});

  async function open(){
    const [Code, r] = await Promise.all([editorCode(), ask('/access/file')]);
    if(r.code !== 200) throw new Error(r.data.error);
    if(r.data.revision !== S.revision) await load();
    base = r.data.text; revision = r.data.revision; S.open = 'file'; said = [];
    f.sheet('<div class="detail-head"><div class="edt"><h2 id="fr-sheet-title">' + esc(S.file) + '</h2><span class="sub" id="edstate"></span></div>' + (S.writable ? btn('edsave', 'Save', 'pri') : '') + btn('close', 'Close') + '</div>'
      + '<div class="edbar">' + btn('edadd', 'Add a rule', '', '', 'aria-haspopup="listbox"') + btn('edfmt', 'Tidy up') + btn('edfind', 'Find') + btn('edundo', 'Undo') + btn('edredo', 'Redo') + '<span class="sub edpos" id="edpos"></span></div>'
      + '<div class="edmain"><div class="edhost" id="edhost"></div><aside class="edside" id="edside" aria-label="About this file"></aside></div>', {full: true, closed: gone});
    ED = Code.open({parent: $('edhost'), doc: base, vocab: vocab(), tell: side, save});
    if(S.state === 'broken' && S.line){ said = [found(S.line, S.problem)]; side(); }
    const first = all().find((x) => x.severity === 'error'); if(first) go(first); else ED.view.focus();
  }
  function gone(){ if(ED) ED.stop(); ED = null; now = null; if(S.open === 'file'){ S.open = null; render(); } }
  function close(){ if(!ED) return false; ED.stop(); ED = null; now = null; S.open = null; f.close(); return true; }

  const go = (p) => p && ED.go(p.to - p.from > 1 ? p.to - 1 : p.to);
  // A mistake that the broker found, as the editor has its own: at the end of the line it is in
  function found(line, message){
    const d = ED.view.state.doc, l = d.line(Math.max(1, Math.min(line || 1, d.lines)));
    return {from: l.from, to: l.to, line: l.number, severity: 'error', message: String(message).replace(/^(nothing was saved: )?(line \d+: )?/, '').replace(/^./, (c) => c.toUpperCase()) + '.', broker: 1};
  }
  const all = () => { const own = ED.now(); return own.some((p) => p.severity === 'error') ? own : [...said, ...own]; };

  function side(n = now){
    if(!n || !$('edside')) return;
    if(now && n.text !== now.text) said = [];
    now = n;
    const own = n.problems.some((p) => p.severity === 'error') ? n.problems : [...said, ...n.problems], bad = own.filter((p) => p.severity === 'error').length, next = bad ? null : draftOf(n.text), diff = next ? changes(next) : [], unsaved = n.text !== base;
    $('edpos').textContent = 'Line ' + n.line + ', column ' + n.col;
    $('edstate').textContent = unsaved ? 'Not saved yet' : S.state === 'broken' ? 'Not in use, it has a mistake' : 'In use. Saved ' + ago(S.saved);
    const b = f.dialog.querySelector('[data-a=edsave]'); if(b) b.disabled = !unsaved || S.busy;
    let here = '<p class="sub">Put the cursor on a rule to read it in plain words.</p>';
    if(next && n.rule >= 0){ const r = JSON.parse(n.text).rules[n.rule], one = fromDoc({rules: [r]}).rules, w = Object.keys(one)[0]; here = '<p class="edwho"><b>' + esc(nameOf(w)) + '</b>, only through this rule</p>' + (ended(one[w][0]) ? '<p class="sub">It has ended and does nothing.</p>' : inState({...next, fixed: {}}, () => wordList(w, {[w]: one[w]}))); }
    $('edside').innerHTML = '<section><h3>' + (own.length ? plural(own.length, 'thing') + ' to look at' : 'No mistakes') + '</h3>' + (own.length ? '<ul class="edp">' + own.map((p, i) => '<li>' + st({error: 'block', warning: 'ask', info: 'off'}[p.severity]) + '<div><button type="button" data-a="edgo" data-v="' + i + '"><span class="sub">Line ' + p.line + '</span> ' + esc(p.message) + '</button>' + (p.actions && p.actions.length ? lnk('edfix', esc(p.actions[0].name), i) : '') + '</div></li>').join('') + '</ul>' : '<p class="sub">Every name and role in here exists.</p>') + '</section>'
      + '<section class="edhere"><h3>This rule</h3>' + here + '</section>'
      + '<section class="eddiff"><h3>What saving changes</h3>' + (bad ? '<p class="sub">First fix the ' + (bad === 1 ? 'mistake' : 'mistakes') + ' above.</p>' : diff.length ? '<dl>' + diff.map(([k, a, b]) => '<dt>' + esc(k) + '</dt><dd><s>' + esc(a) + '</s> ' + esc(b) + '</dd>').join('') + '</dl>' : '<p class="sub">' + (unsaved ? 'Only the layout and the comments of the file.' : 'Nothing yet.') + '</p>') + '</section>'
      + '<p class="sub edkeys">Ctrl Space: names to pick from<br>Ctrl S: save · Ctrl F: find<br>On a Mac: ⌘ for save and find</p>';
  }

  async function save(){
    if(!S.writable || S.busy || !dirty()) return;
    const wrong = all().find((p) => p.severity === 'error'), text = ED.text(); if(wrong){ go(wrong); return f.toast('Not saved. ' + wrong.message); }
    const next = draftOf(text), diff = changes(next), was = S.state;
    S.revision = revision;
    const ok = await put({text}, diff.length || was === 'broken' ? 'Saved: ' + (andList(diff.map((d) => d[0])) || 'the mistake is fixed') : 'Saved. Only the layout changed.', (r) => { said = [found(r.data.line, r.data.error)]; if(r.data.line) go(said[0]); });
    if(!ED) return;
    // Saved, or somebody else was faster: the text here stays, and "What saving changes" compares it with the file of now.
    revision = S.revision; base = ok ? text : S.text ?? base; side();
  }
  const again = () => { if(!ED) return; base = S.text; revision = S.revision; ED.set(base); side({...now, text: base}); };
  f.dialog.addEventListener('keydown', (e) => { if(ED && (e.ctrlKey || e.metaKey) && e.key === 's' && !e.defaultPrevented){ e.preventDefault(); save(); } });

  const acts = {
    edundo(){ ED.undo(); }, edredo(){ ED.redo(); }, edfind(){ ED.find(); }, edsave(){ save(); },
    edfmt(){ let d; try { d = JSON.parse(ED.text()); } catch(e){ go(ED.now()[0]); return f.toast('Fix this first, then the file can be tidied up.'); } ED.set(fmt(d) + '\n'); },
    edgo(v){ go(all()[v]); }, edfix(v){ const d = all()[v]; d.actions[0].apply(ED.view, d.from, d.to); ED.view.focus(); },
    edadd(v, b){ f.menu(b, [{v: 'group', t: 'For a group', s: 'Exactly as your login names it'}, {v: 'person', t: 'For a person', s: 'Also before they first sign in'}, {v: 'token', t: 'For a script', s: 'With a read token'}], null, (k) => { if(!ED.addRule(k)) f.toast('The file has no list of rules yet: “rules”: [ ]'); }); },
  };
  return {open, close, dirty, again, acts};
}
