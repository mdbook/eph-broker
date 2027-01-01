// frame.js: what the pages under Settings are made of: buttons, tick boxes, pick lists, one open menu, a sheet, messages
// and tips. It knows nothing about access rules. A page gives it `draw` (the HTML of the page) and `acts` (what the buttons
// do) and calls render() after every change. Styles are in frame.css, the look comes from the dashboard's own.
export const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
export const clone = (v) => JSON.parse(JSON.stringify(v));
export const andList = (a) => a.length < 2 ? a.join('') : a.slice(0, -1).join(', ') + ' and ' + a[a.length - 1];
export const plural = (n, w, many = w + 's') => n + ' ' + (n === 1 ? w : many);
export const wide = matchMedia('(min-width:1101px)'), phone = matchMedia('(max-width:720px)');

/* ---- small parts. data-a says which of `acts` a click runs, data-v is what it gets. */
export const st = (k) => '<span class="st ' + k + '" aria-hidden="true"></span>';
export const btn = (a, label, cls = '', v = '', more = '') => '<button type="button" class="btn ' + cls + '" data-a="' + a + '" data-v="' + esc(v) + '" ' + more + '>' + label + '</button>';
export const lnk = (a, label, v = '', cls = '', more = '') => '<button type="button" class="lnk ' + cls + '" data-a="' + a + '" data-v="' + esc(v) + '" ' + more + '>' + label + '</button>';
export const seg = (a, list, cur, label) => '<div class="seg" role="group" aria-label="' + label + '">' + list.map(([v, t]) =>
  '<button type="button" data-a="' + a + '" data-v="' + esc(v) + '" aria-pressed="' + (v === cur) + '">' + t + '</button>').join('') + '</div>';
export const drop = (a, label, v, name, cls = '') => '<button type="button" class="dd ' + cls + '" aria-haspopup="listbox" aria-label="' + esc(name + ': ' + label) + '" data-a="' + a + '" data-v="' + esc(v) + '"><span>' + esc(label) + '</span></button>';
export const check = (a, v, on, label, off) => '<button type="button" class="ck" role="checkbox" aria-checked="' + !!on + '" aria-label="' + esc(label) + '" data-a="' + a + '" data-v="' + esc(v) + '"' + (off ? ' disabled' : '') + '></button>';

// One request to the broker, as {code, data}. A POST has the marks of the dashboard's own page. An answer that stops halfway,
// because the broker or the page leaves, still has its 200 but nothing to read. That counts as no answer, never as a good one.
export async function ask(path, body){
  try {
    const r = await fetch(path, {cache: 'no-store', redirect: 'manual', ...(body && {method: 'POST', body: JSON.stringify(body),
      headers: {'Content-Type': 'application/json', 'X-Broker-Action': '1'}})});
    if(r.type === 'opaqueredirect') return {code: 401, data: {error: 'You are signed out, reload the page.'}};
    const data = await r.json().catch(() => null);
    if(r.ok && !data) return {code: 0, data: {error: 'The answer of the broker was cut off.'}};
    return {code: r.status, data: r.ok || data?.error ? data : {error: 'The broker answered with HTTP ' + r.status + '.'}};
  } catch(e){ return {code: 0, data: {error: 'The broker does not answer.'}}; }
}

export function frame(host, {draw, acts, drawn = () => {}}){
  const part = (tag, cls, attrs = {}) => { const e = document.createElement(tag); e.className = cls + ' fr'; for(const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); return e; };
  const pop = part('div', 'pop'), tip = part('div', 'tip', {role: 'tooltip'}), note = part('div', 'toast', {role: 'status', 'aria-live': 'polite'});
  const dialog = part('dialog', 'detail-sheet', {'aria-labelledby': 'fr-sheet-title'});
  pop.hidden = tip.hidden = note.hidden = true;
  host.classList.add('fr'); document.body.append(dialog, pop, tip, note);
  const top = () => dialog.open ? dialog : document.body;         // what lies over a modal dialog has to be inside it

  /* ---- one themed list for every menu */
  let done = null, from = null, toastT, onClose = null;
  const places = [host, dialog, note];
  const find = (k) => k && places.flatMap((p) => [...p.querySelectorAll('[data-a="' + k.a + '"]')]).find((e) => e.dataset.v === k.v);
  const options = (more = '') => [...pop.querySelectorAll('[data-opt]' + more)];
  // `make`: what is typed in the search can be taken too, as `make “typed”`.
  function menu(button, list, cur, then, search, make = ''){
    const find1 = make ? 'Find, or type a new one' : 'Find';
    top().append(pop); done = then; from = {a: button.dataset.a, v: button.dataset.v};
    pop.innerHTML = (make || search || list.length > 12 ? '<input class="search" type="search" data-make="' + esc(make) + '" placeholder="' + find1 + '" aria-label="' + find1 + '" autocomplete="off" autocapitalize="off" spellcheck="false">' : '') + '<div role="listbox" tabindex="-1">' + list.map((o) => o.head ? '<div class="ph2">' + esc(o.head) + '</div>'
      : '<button type="button" role="option" aria-selected="' + (o.v === cur) + '" data-opt="' + esc(o.v) + '"' + (o.off ? ' disabled' : '') + '><span><b>' + esc(o.t) + '</b>' + (o.s ? '<small>' + esc(o.s) + '</small>' : '') + '</span></button>').join('') + '</div>';
    pop.hidden = false; pop.style.minWidth = Math.max(button.offsetWidth, 200) + 'px';
    const r = button.getBoundingClientRect(), h = pop.offsetHeight, w = pop.offsetWidth;
    pop.style.left = Math.max(8, Math.min(r.left, innerWidth - w - 8)) + 'px';
    pop.style.top = (r.bottom + 4 + h > innerHeight - 8 && r.top - h - 4 > 8 ? r.top - h - 4 : Math.max(8, Math.min(r.bottom + 4, innerHeight - h - 8))) + 'px';
    (pop.querySelector('input') || pop.querySelector('[aria-selected=true]') || options(':not(:disabled)')[0])?.focus();
  }
  function shut(back){ if(pop.hidden) return; pop.hidden = true; if(back) find(from)?.focus(); }
  pop.addEventListener('click', (e) => { const b = e.target.closest('[data-opt]'); if(!b) return; const then = done; shut(true); then(b.dataset.opt); });
  pop.addEventListener('input', (e) => {
    const typed = e.target.value.trim(), q = typed.toLowerCase(), how = e.target.dataset.make; pop.querySelector('.mk')?.remove();
    for(const b of options()) b.hidden = !b.textContent.toLowerCase().includes(q);
    if(how && typed && !options().some((b) => b.dataset.opt === typed)) pop.querySelector('[role=listbox]').insertAdjacentHTML('beforeend', '<button type="button" role="option" class="mk" aria-selected="false" data-opt="' + esc(typed) + '"><span><b>' + esc(how + ' “' + typed + '”') + '</b></span></button>');
  });
  pop.addEventListener('keydown', (e) => {
    const all = options(':not(:disabled):not([hidden])'), i = all.indexOf(document.activeElement);
    const go = {ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: all.length - 1}[e.key];
    if(go !== undefined && all.length){ e.preventDefault(); all[(go + all.length) % all.length].focus(); }
    if(e.key === 'Escape' || e.key === 'Tab'){ e.preventDefault(); e.stopPropagation(); shut(true); }
    if(e.key === 'Enter' && e.target.matches('input')){ e.preventDefault(); all[0]?.click(); }
  });
  document.addEventListener('pointerdown', (e) => { if(!pop.contains(e.target)) shut(); });
  addEventListener('hashchange', () => shut());

  /* ---- messages. `undo`: with that button. */
  function toast(text, undo){
    clearTimeout(toastT); note.innerHTML = '<span>' + esc(text) + '</span>' + (undo ? '<button type="button" data-a="undo" data-v="">Undo</button>' : ''); note.hidden = false;
    top().append(note); toastT = setTimeout(() => { note.hidden = true; }, 6000);
  }
  const hush = () => { note.hidden = true; };

  /* ---- the sheet, for the panel on a small screen and for whatever needs the whole one */
  let opener = null, kept = null;       // kept: the button that had the focus before the page was drawn again
  function sheet(html, o = {}){
    const at = dialog.scrollTop, was = dialog.open;
    if(!was) opener = document.activeElement?.dataset?.a ? {a: document.activeElement.dataset.a, v: document.activeElement.dataset.v} : kept;
    document.body.append(pop, note); dialog.classList.toggle('filed', !!o.full); dialog.innerHTML = html; onClose = o.closed || null;
    if(!was){ dialog.showModal(); dialog.scrollTop = 0; document.body.classList.add('detail-open'); } else dialog.scrollTop = at;
  }
  const head = (title, more = '') => '<div class="detail-head"><h2 id="fr-sheet-title">' + esc(title) + '</h2>' + more + btn('close', 'Close') + '</div>';
  dialog.addEventListener('cancel', (e) => { e.preventDefault(); acts.close(); });
  dialog.addEventListener('close', () => {
    document.body.append(pop, note, tip); document.body.classList.remove('detail-open'); dialog.classList.remove('filed');
    const then = onClose; onClose = null; dialog.innerHTML = ''; if(then) then(); find(opener)?.focus({preventScroll: true});
  });

  /* ---- what a small sign means: on hover, on focus, on a tap */
  let tipFor = null, tipT;
  function showTip(e){
    clearTimeout(tipT); if(tipFor === e) return; tipFor = e; tip.textContent = e.dataset.tip; top().append(tip); tip.hidden = false;
    const r = e.getBoundingClientRect(), w = tip.offsetWidth, h = tip.offsetHeight; tip.style.left = Math.max(8, Math.min(r.left + r.width / 2 - w / 2, innerWidth - w - 8)) + 'px'; tip.style.top = (r.top - h - 6 > 8 ? r.top - h - 6 : r.bottom + 6) + 'px';
  }
  function hideTip(){ clearTimeout(tipT); tipFor = null; tip.hidden = true; }
  const tipOf = (e) => { const t = e.target.closest?.('[data-tip]'); return t && places.some((p) => p.contains(t)) ? t : null; };
  document.addEventListener('pointerover', (e) => { if(e.pointerType === 'touch') return; const t = tipOf(e); if(t) showTip(t); else if(tipFor && tip.contains(e.target)) clearTimeout(tipT); else if(tipFor){ clearTimeout(tipT); tipT = setTimeout(hideTip, 150); } });
  document.addEventListener('focusin', (e) => { const t = tipOf(e); if(t && t.matches(':focus-visible')) showTip(t); });
  document.addEventListener('focusout', hideTip);
  document.addEventListener('scroll', hideTip, true);
  document.addEventListener('keydown', (e) => { if(e.key === 'Escape' && tipFor){ hideTip(); e.preventDefault(); } });
  document.addEventListener('click', (e) => { const t = tipOf(e); if(t) showTip(t); else hideTip(); });

  for(const p of places) p.addEventListener('click', (e) => { const b = e.target.closest('[data-a]'); if(b && !b.disabled && acts[b.dataset.a]) acts[b.dataset.a](b.dataset.v, b); });

  // Draw the page again. The focus stays on the same button, what scrolls by itself (data-keep) stays where it was, and an open menu stays open.
  function render(){
    hideTip();
    const f = document.activeElement, keep = f && f.dataset && f.dataset.a && places.some((p) => p.contains(f)) ? {a: f.dataset.a, v: f.dataset.v} : null, inMenu = !pop.hidden && pop.contains(f) ? f : null;
    const at = [...host.querySelectorAll('[data-keep]')].map((e) => [e.dataset.keep, e.scrollTop, e.scrollLeft]);
    kept = keep; host.innerHTML = draw();
    for(const [k, y, x] of at){ const e = host.querySelector('[data-keep="' + CSS.escape(k) + '"]'); if(e){ e.scrollTop = y; e.scrollLeft = x; } }
    drawn();
    if(inMenu && find(from)){ top().append(pop); inMenu.focus({preventScroll: true}); } else if(inMenu) shut(); else if(keep) find(keep)?.focus({preventScroll: true});
  }
  // A page may put its own render() in place of this one, to keep what is typed. Another width draws with that one too.
  const made = {render, menu, shut, toast, hush, sheet, head, dialog, close: () => { if(dialog.open) dialog.close(); }};
  for(const m of [wide, phone]) m.addEventListener('change', () => made.render());
  return made;
}
