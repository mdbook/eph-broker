// The Pane side of an agent's view: the agent's real terminal, and typing into it. ui.js loads this file
// only when somebody opens a pane. The server is viewer/panes.py: output arrives as server-sent events, keys leave as
// POSTs. The pane keeps its own size; this page only picks the font size.
//
// Focus is the switch: click in the pane and you type, click anywhere else and you do not. Which controls show follows
// the input device, never the window size: a mouse or trackpad as the main pointer means a keyboard is there; a touch
// device gets a text box and keys, until a real key arrives.

export const KEYS = {Esc: '\x1b', Tab: '\t', STab: '\x1b[Z', Enter: '\r', Up: '\x1b[A', Down: '\x1b[B', Right: '\x1b[C', Left: '\x1b[D'};
// The bytes for a key button: a name above, or C-a to C-z.
export const keyData = (k) => KEYS[k] || (/^C-[a-z]$/.test(k) ? String.fromCharCode(k.charCodeAt(2) & 31) : '');

const TOUCH_KEYS = [['Esc', 'Esc'], ['Tab', 'Tab'], ['STab', '⇧ Tab', 'Shift Tab'], ['CTRL', 'Ctrl'], ['C-c', 'Ctrl C'],
  ['Left', '←', 'Left'], ['Up', '↑', 'Up'], ['Down', '↓', 'Down'], ['Right', '→', 'Right'], ['Enter', 'Enter']];
const DESK_KEYS = [['C-c', 'Ctrl C'], ['Esc', 'Esc'], ['STab', '⇧ Tab', 'Shift Tab'], ['C-w', 'Ctrl W'], ['C-t', 'Ctrl T'],
  ['C-n', 'Ctrl N'], ['C-l', 'Ctrl L'], ['C-r', 'Ctrl R'], ['C-d', 'Ctrl D']];
const CHUNK = 10000;        // characters per POST: fits the server's 64 KB body whatever they are
const KEY_MS = 15000;       // for one key POST; the server itself gives up sooner
const DRAIN_MS = 2000;      // after leaving the pane, for keys still on their way
const SILENT_MS = 25000;    // the server pings every 10 s
const PASS_MS = 30000;      // a pass lasts a minute, and the pane server closes the pane when the last one runs out
const PASS_RETRY_MS = 5000; // when the broker or the pane server did not answer
const HIDDEN_MS = 60000;    // in a background tab: then the pane is closed, so it does not use up max_panes
const FONT = '"JetBrains Mono","SF Mono",Menlo,"Cascadia Mono","DejaVu Sans Mono",Consolas,monospace';
// Mouse reporting and focus reporting. Never turned on: a drag or a scroll here would put a shared tmux pane into copy
// mode, where it stops taking everybody's keys. Selecting text stays in the browser instead.
const REPORTS = new Set([9, 1000, 1001, 1002, 1003, 1004, 1005, 1006, 1015, 1016]);
const REPORTS_OFF = '\x1b[?9;1000;1001;1002;1003;1004l';
// Questions a program can ask the terminal. xterm would answer as if the person had typed it, so none is answered:
// device attributes, status and cursor reports, mode and setting requests, colours.
const ASKS = [{final: 'c'}, {prefix: '>', final: 'c'}, {final: 'n'}, {prefix: '?', final: 'n'}, {final: 't'},
  {intermediates: '$', final: 'p'}, {prefix: '?', intermediates: '$', final: 'p'}];
const ANSI = ['black', 'red', 'green', 'yellow', 'blue', 'magenta', 'cyan', 'white', 'brightBlack', 'brightRed', 'brightGreen',
  'brightYellow', 'brightBlue', 'brightMagenta', 'brightCyan', 'brightWhite'];
// Six hex digits each, in the order of ANSI.
const LIGHT = '24292f cf222e 116329 7a4a00 0969da 8250df 1b7c83 6e7781 57606a a40e26 1a7f37 633c01 0550ae 6639ba 116f77 59636e';
const DARK = '484f58 ff7b72 3fb950 d29922 58a6ff bc8cff 39c5cf b1bac4 6e7681 ffa198 56d364 e3b341 79c0ff d2a8ff 56d4dd ffffff';

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
function button(cls, text, run) {
  const b = el('button', cls, text);
  b.type = 'button';
  if (run) b.onclick = run;
  return b;
}

const typed = (s) => !/[\x00-\x1f\x7f]/.test(s);
// One key held down, however many times it is in there: Backspace or an arrow, in either of the arrows' two spellings.
const HELD = /^(\x7f|\x1b[[O][ABCD])\1*$/;
// The next POST from the queue. Typed text is joined, and so is a Backspace or arrow held down, but any other key goes alone:
// a harness that reads "text + Enter" in one piece takes it for a paste and does not submit it.
export function nextBatch(queue) {
  let data = queue.shift();
  const key = HELD.exec(data), same = typed(data) ? typed : (s) => key && HELD.exec(s)?.[1] === key[1];
  while (queue.length && same(queue[0]) && data.length + queue[0].length <= CHUNK) data += queue.shift();
  return data;
}

// Long pastes in pieces, never through the middle of a surrogate pair or of the mark that ends the paste: half a mark is
// not one, and everything after it would count as pasted.
export function pieces(data) {
  const out = [];
  for (let i = 0; i < data.length;) {
    let end = Math.min(data.length, i + CHUNK);
    if (end < data.length && /[\uD800-\uDBFF]/.test(data[end - 1])) end--;
    const mark = data.lastIndexOf('\x1b', end - 1);
    if (end < data.length && mark > i && end - mark < 6) end = mark;
    out.push(data.slice(i, end));
    i = end;
  }
  return out;
}

// Pasted text without control characters, tab and line ends apart: an ESC in it could end the paste early, and the
// rest would count as typed.
export const cleanPaste = (text) => text.replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]/g, '');

// One request at a time keeps the keys in order. A failed one is never sent again: it may have arrived.
// hold() keeps what is typed from now on in the queue and resolves once nothing is on its way; release() sends it.
export function sender(post, failed) {
  let queue = [], busy = false, held = false, quiet = null;
  async function run() {
    if (busy || held) return;
    busy = true;
    const mine = queue;
    try {
      while (mine === queue && queue.length && !held) await post(nextBatch(queue));
    } catch (err) {
      if (mine === queue) { queue = []; failed(err); }
    }
    busy = false;
    if (quiet) { quiet(); quiet = null; }
    if (queue.length) run();
  }
  return {push(data) { queue.push(...pieces(data)); run(); }, clear() { queue = []; held = false; },
    hold() { held = true; return new Promise((done) => { if (busy) quiet = done; else done(); }); },
    release() { held = false; run(); },
    pending: () => busy || queue.length > 0};
}

// Splits a server-sent event stream into [event, data] pairs; give it text as it arrives.
export function eventParser(emit) {
  let rest = '';
  return (text) => {
    const blocks = (rest + text).split('\n\n');
    rest = blocks.pop();
    for (const block of blocks) {
      let name = 'message', data = '';
      for (const line of block.split('\n')) {
        if (line.startsWith('event: ')) name = line.slice(7);
        else if (line.startsWith('data: ')) data += line.slice(6);
      }
      emit(name, data);
    }
  };
}

const bytes = (b64) => Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));

const PANE_CSS = `
.ov-pane{flex:1;min-height:0;display:flex;flex-direction:column;background:var(--well)}
.ov-scr{flex:1;min-height:0;overflow:auto;overscroll-behavior:contain;position:relative;cursor:default;box-sizing:border-box;border:2px solid transparent;
  scrollbar-width:thin;scrollbar-color:color-mix(in srgb,var(--w-dim) 45%,transparent) transparent}
.ov-scr:focus-visible{outline:0;border-color:var(--iris)}
.ov-pane:focus{outline:0}
.ov-scr.on{cursor:text;border-color:var(--w-hunk)}
.ov-scr.lost{opacity:.45}
.ov-grid{padding:10px 18px;width:max-content;min-width:100%;box-sizing:border-box}
.ov-grid .xterm{cursor:inherit}
.ov-notice{flex:none;display:flex;align-items:center;gap:8px;padding:8px 20px;background:color-mix(in srgb,var(--amber) 13%,var(--ground));
  color:var(--amber);font-size:13px;font-weight:600;border-bottom:1px solid var(--rule)}
.ov-notice::before{content:'';width:8px;height:8px;border-radius:50%;background:currentColor;animation:ov-pulse 1.4s ease-in-out infinite;flex:none}
.ov-pfoot{flex:none;container:ov-foot/inline-size;background:var(--ground);border-top:1px solid var(--rule);
  padding:10px 20px calc(10px + env(safe-area-inset-bottom))}
.ov-pline{display:grid;gap:8px}
.ov-prow{display:flex;align-items:center;gap:8px;min-width:0;margin:0}
.ov-ptxt{flex:1;min-width:0;font-size:14px;color:var(--dim)}
.ov-ptxt b{color:var(--ink);font-weight:600}.ov-ptxt.on b{color:var(--agent)}
.ov-sec{background:var(--ground);color:var(--ink);border-color:var(--rule2)}
.ov-sec:hover:not(:disabled),.ov-sec[aria-expanded=true]{background:var(--panel)}
.ov-keys{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:6px}
@container ov-foot (min-width:600px){.ov-pline .ov-keys{grid-template-columns:repeat(10,minmax(0,1fr))}}
.ov-pline:not(.on) .ov-keys{display:none}
.ov-key{height:var(--ctl);min-width:0;padding:0;border:1px solid var(--rule2);border-radius:8px;background:var(--panel);color:var(--ink);
  font:600 14px var(--sans);cursor:pointer;touch-action:manipulation;user-select:none;-webkit-user-select:none}
.ov-key:hover:not(:disabled),.ov-key:active:not(:disabled){background:color-mix(in srgb,var(--ink) 10%,var(--panel))}
.ov-key[aria-pressed=true]{background:color-mix(in srgb,var(--iris) 14%,var(--ground));border-color:var(--iris);color:var(--iris)}
.ov-key:disabled,.ov-pbox:disabled{opacity:.5;cursor:default}
.ov-key.stop{color:var(--bad)}
.ov-sendkey{position:relative;flex:none}
.ov-keypop{position:absolute;right:0;bottom:calc(100% + 8px);z-index:9;width:300px;box-sizing:border-box;padding:12px;background:var(--ground);
  border:1px solid var(--rule2);border-radius:10px;box-shadow:var(--pop)}
.ov-keypop .ov-keys{grid-template-columns:repeat(3,minmax(0,1fr))}
.ov-keypop p{margin:0 0 8px;font-size:13px;color:var(--dim)}
.ov-pbox{flex:1;min-width:0;height:var(--ctl);box-sizing:border-box;border:1px solid var(--rule2);border-radius:8px;background:var(--ground);
  color:var(--ink);padding:0 12px;font:16px var(--sans);outline:0;-webkit-appearance:none;appearance:none}
.ov-pbox::placeholder{color:var(--faint);opacity:1}
.ov-pbox:focus{border-color:var(--iris);box-shadow:0 0 0 1px var(--iris)}
.ov .ov-pbox:focus-visible{outline:0}
.ov-blank{flex:1;min-height:0;overflow:auto;display:flex;background:var(--ground)}
.ov-blank > div{flex:1;display:grid;place-content:center;justify-items:start;gap:12px;padding:24px;max-width:33rem;margin:0 auto}
.ov-blank h3{margin:0;font:600 1.3rem/1.3 var(--serif)}
.ov-blank p{margin:0;color:var(--dim);font-size:15px;line-height:1.55}
@container ov (max-width:760px){.ov-grid{padding:6px 10px}}
@container ov (max-width:600px){.ov-pfoot{padding:8px 12px calc(8px + env(safe-area-inset-bottom))}.ov-notice{padding:8px 16px}}
/* On-screen keyboard up, or a phone on its side: the page around the view steps aside so the pane keeps its room. */
.ov.ov-kb{position:fixed;z-index:60;left:0;right:0;top:var(--vtop,0);height:var(--vh,100dvh)}
.ov.ov-kb > .ov-bar{display:none}
@media (max-height:520px) and (max-width:940px){.ov.v-pane:not(.ov-kb){position:fixed;z-index:60;inset:0}}
@media (max-height:520px){.ov-pfoot{padding-top:6px;padding-bottom:calc(6px + env(safe-area-inset-bottom))}.ov-pline{gap:6px}}`;

const BLANK = {
  none: (name) => ['There is no pane for ' + name + ' right now', 'It may be stopped, or just starting. This page keeps looking. ' +
    'The transcript still has what it did.', 'Open the transcript'],
  denied: (name, why) => ['You cannot open this pane', why ? 'The broker says: ' + why + '.' : 'Live panes are limited to some people, and the server did not let this page in.',
    'Open the transcript'],
  signin: () => ['Your sign-in ran out', 'Reload the page to sign in again.', 'Reload'],
  broken: () => ['The terminal did not load', 'Reload the page to try again.', 'Reload'],
};

// o: {name, url (this agent's pane, ending in /), canType (or only watch), open(signal) (asks for the stream, gives [response,
// the pass it went with or '']), pass(signal) (a new pass, '' when there is none), assets (where the vendor files are), onTranscript(), onChange(),
// onUnsent() (the pane was left, and its last keys may not have arrived)}.
export function paneView(o) {
  const root = el('div', 'ov-pane'), stopAll = new AbortController(), {signal} = stopAll;
  const css = el('link');
  css.rel = 'stylesheet'; css.href = o.assets + 'vendor/xterm-6.0.0.css';
  const notice = el('div', 'ov-notice'), scr = el('div', 'ov-scr'), grid = el('div', 'ov-grid');
  const foot = el('div', 'ov-pfoot'), blank = el('div', 'ov-blank');
  notice.setAttribute('role', 'status'); blank.hidden = true;
  scr.setAttribute('role', 'group'); scr.tabIndex = 0; root.tabIndex = -1;
  scr.setAttribute('aria-label', o.name + ' live pane. ' + (o.canType ? 'Click or press Enter to type, press Shift Escape to stop.' : 'You can watch it, not type.'));
  scr.append(grid);
  root.append(el('style', null, PANE_CSS), css, notice, scr, foot, blank);

  let term = null, state = 'connecting', why = '', id = null, typing = false, ctrl = false, whole = false, roomy = true;
  let realKeys = false, box = null, hint = null, line = null, pop = null, missed = false, stream = null, fresh = false;
  let posting = null, entered = false;
  let sent = '';   // from the text box, on its way
  let pass = '';   // the broker's, when the pane server wants one

  // ---- keyboard or touch
  const mouse = matchMedia('(hover:hover) and (pointer:fine)');
  const keyboard = () => mouse.matches || realKeys;
  function setReal(on) {
    if (realKeys === on) return;
    const before = keyboard(), was = typing;
    realKeys = on;
    if (before === keyboard()) return;
    typing = false; buildFoot();
    if (was && keyboard() && term) term.focus();
  }
  // Keys an on-screen keyboard does not send, or any key while no text field has focus.
  function noteKey(e) {
    if (!e.isTrusted || keyboard() || (box && box.value) || e.key === 'Unidentified' || e.keyCode === 229) return;
    const at = document.activeElement, field = at && at.matches('input,textarea') && !at.readOnly;
    if (e.ctrlKey || e.metaKey || e.altKey || /^(Escape|Arrow|F\d)/.test(e.key) || !field) setReal(true);
  }

  // ---- sending
  const headers = (own) => ({'Content-Type': 'application/json', 'X-Broker-Action': '1', ...(own && {'X-Pane-Pass': own})});
  const keys = sender(async (data) => {
    const mine = posting = new AbortController(), late = setTimeout(() => mine.abort(), KEY_MS);
    try {
      const r = await fetch(o.url + 'input', {method: 'POST', credentials: 'same-origin', redirect: 'manual', signal: mine.signal,
        headers: headers(pass), body: JSON.stringify({id, data})});
      if (!r.ok) throw new Error('HTTP ' + r.status);
      if (sent.startsWith(data)) sent = sent.slice(data.length);
    } finally { clearTimeout(late); }
  }, () => { missed = true; if (!signal.aborted) { halt(); giveBack(); paint(); } });
  function dropKeys() { keys.clear(); if (posting) posting.abort(); }
  // Keys were lost, so whatever is typed next would make a line with a hole in it. Nothing more goes out until the
  // person clicks the pane again. The focus stays in this view, so keys still being typed do not reach the dashboard.
  function halt() {
    const here = typing || foot.contains(document.activeElement);   // a button about to be disabled drops the focus
    typing = false;
    if (here) root.focus({preventScroll: true});
  }
  // Text that may not have arrived goes back into the box: the person looks at the pane and decides.
  function giveBack() {
    if (box && sent) box.value = sent + (box.value && ' ') + box.value;
    sent = '';
  }
  function send(data) { if (state === 'live' && typing && data) keys.push(data); }
  // stay: pressed from the keyboard, so the focus stays on the button.
  function press(k, stay) {
    if (state !== 'live' || missed) return;
    keys.push(keyData(k));
    if (keyboard() && term && !stay) term.focus();
  }

  // ---- the strip under the pane
  function keyGrid(list) {
    const g = el('div', 'ov-keys');
    for (const [k, label, aria] of list) {
      const b = button('ov-key' + (k === 'C-c' ? ' stop' : ''), label);
      if (aria) b.setAttribute('aria-label', aria);
      if (k === 'CTRL') {
        b.setAttribute('aria-pressed', 'false');
        b.onclick = () => { ctrl = !ctrl; b.setAttribute('aria-pressed', String(ctrl)); box.focus(); };
      } else b.onclick = (e) => press(k, e.detail === 0);
      g.append(b);
    }
    return g;
  }
  function closePop() {
    if (!pop || pop.hidden) return;
    if (pop.contains(document.activeElement)) pop.previousSibling.focus();
    pop.hidden = true; pop.previousSibling.setAttribute('aria-expanded', 'false');
  }
  function buildFoot() {
    box = hint = line = pop = null; ctrl = false;
    if (!o.canType) {
      const row = el('div', 'ov-prow');
      hint = el('span', 'ov-ptxt'); hint.setAttribute('role', 'status');
      row.append(hint); foot.replaceChildren(row);
    } else if (keyboard()) {
      const row = el('div', 'ov-prow'), wrap = el('div', 'ov-sendkey');
      hint = el('span', 'ov-ptxt'); hint.setAttribute('role', 'status');
      const open = button('ov-cb ov-sec', 'Send a key', () => {
        const show = pop.hidden;
        pop.hidden = !show; open.setAttribute('aria-expanded', String(show));
      });
      open.setAttribute('aria-haspopup', 'dialog'); open.setAttribute('aria-expanded', 'false');
      pop = el('div', 'ov-keypop'); pop.hidden = true;
      pop.setAttribute('role', 'dialog'); pop.setAttribute('aria-label', 'Send a key');
      pop.append(el('p', null, 'Keys your browser keeps for itself, plus the common ones.'), keyGrid(DESK_KEYS));
      wrap.append(open, pop); row.append(hint, wrap); foot.replaceChildren(row);
    } else {
      const form = el('form', 'ov-prow');
      line = el('div', 'ov-pline');
      box = el('input', 'ov-pbox');
      Object.assign(box, {type: 'text', autocomplete: 'off', spellcheck: false, enterKeyHint: 'send', placeholder: 'Type to ' + o.name});
      box.setAttribute('autocapitalize', 'off'); box.setAttribute('autocorrect', 'off'); box.setAttribute('aria-label', 'Type to ' + o.name);
      box.onfocus = () => setTyping(true);
      // Ctrl is held: the next character is a key, not text. A phone keyboard reports the whole word it is composing, also
      // when a letter is deleted, so the box goes back to what it was, and only a text that grew has a new character.
      let was = '', from = 0, to = 0;
      box.addEventListener('beforeinput', (e) => {   // the selection is the word while composing, else what gets replaced
        was = box.value; to = box.selectionEnd; from = e.inputType === 'insertCompositionText' ? to : box.selectionStart;
      });
      box.oninput = (e) => {
        if (!ctrl || !e.data || box.value.length <= was.length - (to - from)) return;
        const at = box.selectionStart;
        press('C-' + box.value.slice(at - 1, at).toLowerCase());
        box.value = was; box.setSelectionRange(from, to);
        ctrl = false; line.querySelector('[aria-pressed]').setAttribute('aria-pressed', 'false');
      };
      const put = () => {
        if (state !== 'live') return;
        const text = cleanPaste(box.value);
        setTyping(true); sent += text; box.value = ''; send(text);
      };
      const type = button('ov-cb ov-sec', 'Type', put), go = el('button', 'ov-cb ov-pri', 'Send');
      type.title = 'Puts the text in the pane without pressing Enter'; go.title = 'Types the text and presses Enter';
      go.type = 'submit';
      form.onsubmit = (e) => { e.preventDefault(); if (state === 'live') { put(); press('Enter'); } };
      form.append(box, type, go); line.append(form, keyGrid(TOUCH_KEYS)); foot.replaceChildren(line);
    }
    paint();
  }

  // ---- drawing
  function setTyping(on) {
    if (typing === on || (on && (state !== 'live' || !o.canType))) return;
    typing = on;
    if (on) missed = false;
    paint();
    if (on) follow();
  }
  function paint() {
    const live = state === 'live', shown = !BLANK[state];
    scr.hidden = foot.hidden = !shown; blank.hidden = shown;
    const unsure = live && missed && box;   // with a keyboard the hint says it
    notice.hidden = !shown || (live && !unsure);
    notice.textContent = unsure ? 'The last keys may not have arrived. Check the pane, then tap it to type again.' : state === 'connecting' ? 'Opening the pane…' : why + ' Trying again. Keys are off until it is back.';
    scr.classList.toggle('lost', !live); scr.classList.toggle('on', typing && live);
    if (term) term.options.disableStdin = !(typing && live && keyboard());
    if (line) line.classList.toggle('on', typing);
    // After lost keys the buttons wait for that click too. The text box stays: a tap in it is the click.
    for (const n of foot.querySelectorAll('button,input')) n.disabled = !live || (missed && n !== box);
    if (hint) {
      hint.classList.toggle('on', typing && live);
      const [b, rest] = !o.canType ? ['Watching.', ' You may not type into this pane.'] : !live ? ['Keys are off', ' until the connection is back.']
        : missed ? ['The last keys may not have arrived.', ' Check the pane, then click it to type again.']
          : typing ? ['Typing to ' + o.name + '.', ' Click outside the pane or press Shift+Esc to stop.'] : ['Watching.', ' Click the pane to type.'];
      hint.replaceChildren(el('b', null, b), rest);
    }
    if (!shown) {
      const [title, text, label] = BLANK[state](o.name, why), card = el('div');
      card.append(el('h3', null, title), el('p', null, text),
        button('ov-cb ov-sec', label, () => label === 'Reload' ? location.reload() : o.onTranscript()));
      blank.replaceChildren(card);
    }
    o.onChange();
  }
  function setState(next, reason) {
    const same = state === next && why === (reason || '');
    state = next; why = reason || '';
    if (next !== 'live') {
      missed = next !== 'none' && (missed || keys.pending());
      id = null; dropKeys(); halt(); giveBack();
    }
    if (!same) paint();
  }

  function theme() {
    const s = getComputedStyle(root), v = (n) => s.getPropertyValue(n).trim(), well = v('--well');
    const light = parseInt(well.slice(1, 3), 16) > 127, colors = (light ? LIGHT : DARK).split(' ').map((c) => '#' + c);
    return {background: well, foreground: v('--w-term'), cursor: v('--w-ink'), cursorAccent: well,
      selectionBackground: light ? '#b6d7ff' : '#264f78', ...Object.fromEntries(ANSI.map((n, i) => [n, colors[i]]))};
  }
  const retheme = () => { if (term) term.options.theme = theme(); };

  function fit() {
    if (!term || !scr.clientWidth) return;
    const box0 = getComputedStyle(grid), pad = 2 * parseFloat(box0.paddingLeft), vpad = 2 * parseFloat(box0.paddingTop);
    const probe = el('span', null, '0'.repeat(100));
    probe.style.cssText = 'position:absolute;visibility:hidden;white-space:pre;line-height:normal;font:100px ' + FONT;
    grid.append(probe);
    const r = probe.getBoundingClientRect(), cw = r.width / 10000, ch = r.height / 100;
    probe.remove();
    const byW = (scr.clientWidth - pad) / (term.cols * cw), byH = (scr.clientHeight - vpad) / (term.rows * ch);
    // Room for every column at a readable size: fill it. Otherwise stay readable and drag, or show it whole on request.
    const was = roomy;
    roomy = byW >= 11;
    const size = Math.max(4, Math.floor(2 * (roomy ? Math.max(11, Math.min(16, byW, byH)) : whole ? byW : 13)) / 2);
    if (term.options.fontSize !== size) term.options.fontSize = size;
    if (was !== roomy) o.onChange();
    follow();
  }
  // Keep the cursor in view, the way a terminal does. Only while typing, or when the pane has just opened.
  function follow() {
    const screen = term && grid.querySelector('.xterm-screen');
    if (!screen || (!typing && !fresh)) return;
    const w = screen.clientWidth / term.cols, h = screen.clientHeight / term.rows, at = term.buffer.active;
    const x = at.cursorX * w + 40, y = (at.cursorY + 2) * h + 24;
    if (y > scr.scrollTop + scr.clientHeight || y - 4 * h < scr.scrollTop) scr.scrollTop = Math.max(0, y - scr.clientHeight);
    if (x > scr.scrollLeft + scr.clientWidth) scr.scrollLeft = x - scr.clientWidth + 40;
    else if (x - 60 < scr.scrollLeft) scr.scrollLeft = x > scr.clientWidth ? x - scr.clientWidth + 40 : 0;
  }

  // ---- the stream
  const wait = (ms) => new Promise((done) => {   // null: until somebody looks at this page
    const end = () => { clearTimeout(t); document.removeEventListener('visibilitychange', seen); signal.removeEventListener('abort', end); done(); };
    const seen = () => { if (!document.hidden) end(); };   // back on this page: do not sit out the rest of the delay
    const t = ms == null ? 0 : setTimeout(end, ms);
    document.addEventListener('visibilitychange', seen); signal.addEventListener('abort', end);
  });
  // Until this connection ends: a new pass now and then. One that is refused changes nothing here, the pane server closes
  // the pane when the last good one runs out.
  function keepPass(pane, ends) {
    let timer = 0;
    const next = (ms) => { timer = setTimeout(renew, ms); };
    async function renew() {
      let wait = PASS_MS;
      try {
        const got = await o.pass(ends);
        if (got) {
          const r = await fetch(o.url + 'renew', {method: 'POST', credentials: 'same-origin', redirect: 'manual', signal: ends,
            headers: headers(got), body: JSON.stringify({id: pane})});
          if (r.ok) pass = got;
          else if (r.status >= 500) wait = PASS_RETRY_MS;
        }
      } catch (err) { wait = PASS_RETRY_MS; }
      if (!ends.aborted) next(wait);
    }
    ends.addEventListener('abort', () => clearTimeout(timer));
    next(PASS_MS);
  }
  // One connection, start to finish. Resolves to [state, reason] for what to show until the next one.
  async function connect() {
    const lost = ['lost', 'Connection dropped.'];
    let last = Date.now(), ended = null;
    stream = new AbortController();
    const mine = stream, watch = setInterval(() => { if (Date.now() - last > SILENT_MS) mine.abort(); }, 5000);
    let hiding = 0;
    const hide = () => {
      clearTimeout(hiding);
      if (document.hidden) hiding = setTimeout(() => { ended = 'away'; mine.abort(); }, HIDDEN_MS);
    };
    document.addEventListener('visibilitychange', hide, {signal: mine.signal});
    hide();
    try {
      const [r, first] = await o.open(mine.signal);
      if (r.type === 'opaqueredirect' || r.status === 401) return ['signin'];
      if (r.status === 403) return ['denied'];
      if (r.status === 404) return ['none'];
      if (r.status === 503) return ['lost', 'Too many panes are open.'];
      if (!r.ok || !(r.headers.get('Content-Type') || '').startsWith('text/event-stream')) return ['lost', 'The pane server did not answer.'];
      const reader = r.body.getReader(), text = new TextDecoder();
      const parse = eventParser((name, data) => {
        if (signal.aborted) return;   // the view is gone, the stream only stays for the last keys
        if (name === 'out') term.write(bytes(data), () => { follow(); });
        else if (name === 'open' || name === 'size') {
          const at = JSON.parse(data);
          if (name === 'open') { term.reset(); id = at.id; pass = first; if (at.pass) keepPass(at.id, mine.signal); fresh = true; setTimeout(() => { fresh = false; }, 1000); setState('live'); keys.release(); }
          term.resize(at.cols, at.rows); fit();
        } else if (name === 'end') ended = JSON.parse(data).reason;
      });
      while (true) {
        const {done, value} = await reader.read();
        if (done) break;
        last = Date.now();
        parse(text.decode(value, {stream: true}));
        // The server keeps this pane until we hang up, so a key on its way still arrives. The rest waits for the next one.
        if (ended === 'renew') { await keys.hold(); break; }
      }
      return ended === 'ended' ? ['none'] : ended === 'renew' ? ['renew'] : lost;
    } catch (err) {
      if (err.signin) return ['signin'];
      if (err.denied) return ['denied', err.message];
      return ended === 'away' ? ['away', 'The pane was closed while this page was in the background.'] : lost;
    } finally {
      clearInterval(watch); clearTimeout(hiding); mine.abort();
    }
  }
  async function run() {
    try {
      const {Terminal} = await import(o.assets + 'vendor/xterm-6.0.0.mjs');
      if (signal.aborted) return;
      term = new Terminal({cols: 80, rows: 24, scrollback: 0, fontFamily: FONT, fontSize: 13, theme: theme(), disableStdin: true,
        minimumContrastRatio: 4.5});   // a harness set to a dark theme prints pale text; keep it readable on white
    } catch (err) { setState('broken'); return; }
    term.parser.registerCsiHandler({prefix: '?', final: 'h'}, (params) => {
      if (params.every((p) => REPORTS.has(p))) return true;
      if (params.some((p) => REPORTS.has(p))) term.write(REPORTS_OFF);   // set together with other modes: undo ours
      return false;
    });
    for (const ask of ASKS) term.parser.registerCsiHandler(ask, () => true);
    term.parser.registerDcsHandler({intermediates: '$', final: 'q'}, () => true);
    for (const colour of [4, 10, 11, 12]) term.parser.registerOscHandler(colour, (data) => data.includes('?'));
    term.attachCustomWheelEventHandler(() => false);   // xterm would turn the wheel into arrow keys
    term.attachCustomKeyEventHandler((e) => {
      if (e.metaKey || (e.ctrlKey && e.shiftKey)) return false;
      if (e.key === 'Escape' && e.shiftKey) { e.preventDefault(); if (e.type === 'keydown') scr.focus({preventScroll: true}); return false; }
      const plain = e.ctrlKey && !e.altKey && e.key.toLowerCase();
      if (plain === 'v') return false;                                   // the browser pastes
      if (plain === 'c' && term.hasSelection()) return false;            // selected text: copy, do not interrupt
      return true;
    });
    term.onData(send);
    term.open(grid);
    term.textarea.tabIndex = -1;   // Tab stops at the frame, where Enter starts typing. Inside, Tab belongs to the agent
    term.textarea.setAttribute('aria-label', 'Type to ' + o.name);
    term.textarea.addEventListener('focus', () => { if (keyboard()) setTyping(true); });
    term.textarea.addEventListener('blur', () => { if (keyboard()) setTyping(false); });
    fit();
    for (let tries = 0; !signal.aborted;) {
      const began = Date.now(), [next, reason] = await connect();
      if (signal.aborted) return;
      if (next === 'renew') continue;                                    // the server checks the sign-in once an hour
      setState(next, reason);
      if (next === 'denied' || next === 'signin') return;
      if (next === 'away') { tries = 0; if (document.hidden) await wait(null); continue; }
      tries = Date.now() - began > 30000 ? 0 : tries + 1;
      await wait(next === 'none' ? 5000 : Math.min(15000, 1000 * 2 ** tries));
    }
  }

  // ---- listeners
  const on = (target, type, fn, opts) => target.addEventListener(type, fn, {signal, ...opts});
  // The strip is part of the pane: its buttons take no focus, so the pane keeps it and an on-screen keyboard stays up.
  on(foot, 'mousedown', (e) => {
    if (e.target === box) return;
    e.preventDefault();
    if (o.canType && keyboard() && term && state === 'live' && !missed) term.focus();
  });
  on(document, 'keydown', noteKey, {capture: true});
  on(root, 'keydown', (e) => {
    if (e.key !== 'Escape' || !pop || pop.hidden) return;
    e.preventDefault(); e.stopPropagation(); closePop();
  }, {capture: true});
  on(root, 'keydown', (e) => e.stopPropagation());   // keys for the agent are not the dashboard's: its Escape leaves the page
  on(document, 'pointerdown', (e) => {
    if (pop && !pop.parentNode.contains(e.target)) closePop();
    if (!keyboard() && !root.contains(e.target)) { setTyping(false); if (box) box.blur(); }
  });
  on(scr, 'click', () => {
    if (o.canType && keyboard() && term) term.focus();
    setTyping(true);   // on touch the keys come up; the text box opens the keyboard
  });
  // On release, so an Enter held a little long does not go on into the pane.
  on(scr, 'keydown', (e) => { if (e.target === scr) entered = e.key === 'Enter' && !e.repeat; });
  on(scr, 'keyup', (e) => {
    if (e.target !== scr || e.key !== 'Enter' || !entered) return;
    entered = false;
    if (o.canType && keyboard() && term) term.focus();
    setTyping(true);
  });
  on(grid, 'paste', (e) => {
    e.preventDefault(); e.stopPropagation();
    if (typing && term) term.paste(cleanPaste(e.clipboardData.getData('text/plain')));
  }, {capture: true});
  on(mouse, 'change', () => { typing = false; buildFoot(); });
  on(matchMedia('(prefers-color-scheme:dark)'), 'change', retheme);
  const themes = new MutationObserver(retheme), sizes = new ResizeObserver(fit);
  themes.observe(document.documentElement, {attributes: true, attributeFilter: ['data-theme']});
  sizes.observe(scr);
  // On-screen keyboard: the page does not get smaller, only what you can see of it does. Fill exactly that.
  const vv = window.visualViewport;
  function onKeyboard() {
    const ov = root.closest('.ov');
    if (!ov) return;
    const up = !mouse.matches && vv.scale < 1.05 && window.innerHeight - vv.height > 120 && root.contains(document.activeElement);
    if (up) setReal(false);
    ov.classList.toggle('ov-kb', up);
    ov.style.setProperty('--vh', vv.height + 'px'); ov.style.setProperty('--vtop', vv.offsetTop + 'px');
  }
  if (vv) { on(vv, 'resize', onKeyboard); on(vv, 'scroll', onKeyboard); }

  buildFoot();
  run();
  return {root,
    live: () => state === 'live',
    // null when every column fits anyway
    zoom: () => roomy || !term ? null : whole ? 'Readable size' : 'Show the whole pane',
    toggleZoom() { whole = !whole; fit(); scr.scrollLeft = 0; o.onChange(); },
    text() {
      const b = term.buffer.active, out = [];
      for (let i = 0; i < term.rows; i++) { const l = b.getLine(b.viewportY + i); out.push(l ? l.translateToString(true) : ''); }
      return out.join('\n').trimEnd();
    },
    // Resolves once no key is on its way any more.
    destroy() {
      const ov = root.closest('.ov');
      if (ov) ov.classList.remove('ov-kb');
      stopAll.abort(); themes.disconnect(); sizes.disconnect();
      if (term) term.dispose();
      root.remove();
      // The keys typed last may still be on their way, and they need the stream. Give them a moment, then say so.
      const end = Date.now() + DRAIN_MS;
      missed = false;
      return new Promise((done) => {
        (function drain() {
          if (keys.pending() && Date.now() < end) { setTimeout(drain, 50); return; }
          if (keys.pending() || missed) o.onUnsent();
          dropKeys();
          if (stream) stream.abort();
          done();
        })();
      });
    }};
}
