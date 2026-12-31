// Module host contract (docs/modules.md): mount and quickView may return cleanup;
// ctx.baseUrl prefixes UI routes and ctx.signal aborts on unmount.
// The Agents tab: the directory on the left, the picked agent on the right, drawn in the broker's own DOM as the
// approved mockup draws it (docs/mockups/agent-view.html): a transcript, not a chat. Every
// turn is a full-width row with a left gutter (sender, source, time) and a thin rule in the sender's colour; replies
// are set in the mockup's reading serif; a turn's tool steps fold behind one tally line. One header row for every
// agent kind. A hermes agent with a view streams its sidecar's rows through this module's re-typed JSON/SSE proxy
// (api/a/NAME/...); no sidecar page, script or stylesheet is loaded. A claude-code, codex or generic agent
// with the tail cap streams its transcript records (api/agents/NAME/transcript) into the same rows (tailView), with steer-pull a
// composer under it. Inbound channel events (<channel ...> prompts, held batches) read as messages with their sender,
// kind, channel and topic, never as raw markup.
// The optional host hook ctx.agentSummary(name) adds what the host knows (what it is doing, model, context).
const DIR_STATE = {busy: ['run', 'Working'], idle: ['idle', 'Idle'], live: ['run', 'Online'], grey: ['off', 'Offline']};
// The directory's pane reading (from the supervisor): a harness dialog or unsent prompt text. A person has to act at
// the pane, so it wins over a busy beat, a live view's run state and a host summary that only says working/idle.
const PANE_NEEDS = ['wait', 'Needs you at the pane'];
export function paneNeeds(agent) {
  return !!agent && !agent.ask && agent.status !== 'grey' && (agent.pane === 'dialog' || agent.pane === 'unsent');
}
// What it asks can be shown right here (viewer/ask.py), which says more than "go to the pane".
const needsYou = (agent) => paneNeeds(agent) || !!(agent && agent.ask);
const STATES = new Set(['run', 'wait', 'idle', 'block', 'off']);
const KIND = {'claude-code': 'Claude Code', codex: 'Codex', hermes: 'Hermes', generic: 'Agent'};

// Shared by the Agents tab and the Fleet quick view, so both read the same. Every control that can sit in a row
// takes its height from --ctl (36px, the 44px tap target on phones), so a text box and the buttons beside it line up
// by construction. The dash defines --ctl too; these are scoped to the views.
const BASE_CSS = `
.adir,.aqv{--ctl:36px;--pop:0 8px 24px rgba(20,25,32,.12);color:var(--t1,inherit)}
:root[data-theme=dark] :is(.adir,.aqv){--pop:0 8px 24px rgba(0,0,0,.45)}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]) :is(.adir,.aqv){--pop:0 8px 24px rgba(0,0,0,.45)}}
:is(.adir,.aqv) [hidden]{display:none!important}
:is(.adir,.aqv) :focus-visible{outline:2px solid var(--brand);outline-offset:2px}
.ad-st{flex:none;display:inline-flex;align-items:center;gap:8px;height:24px;font:600 13px/20px -apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",system-ui,sans-serif;
  padding:0 10px;border-radius:999px;white-space:nowrap;color:var(--t2);background:color-mix(in srgb,currentColor 13%,var(--s1));box-sizing:border-box}
.ad-st::before{content:'';flex:none;box-sizing:border-box;width:8px;height:8px;border-radius:50%;border:1.5px solid var(--t3)}
.ad-st.run{color:var(--run)}.ad-st.run::before{border:0;background:currentColor}
.ad-st.wait{color:var(--wait)}.ad-st.wait::before{border:2px solid currentColor}
.ad-st.block{color:var(--block)}.ad-st.block::before{border:0;border-radius:2px;background:currentColor}
.ad-st.off{color:var(--t3)}.ad-st.off::before{border:0;height:2px;border-radius:1px;background:currentColor}

/* Menus (actions, session, context, send options): a popover anchored to its button, inside the card. */
.ad-menu-w{position:relative;flex:none;display:flex;min-width:0}
.ad-menu{position:absolute;right:0;top:calc(100% + 4px);z-index:10;min-width:220px;max-width:min(24rem,calc(100vw - 32px));padding:4px;margin:0;
  box-sizing:border-box;background:var(--s1);border:1px solid var(--line);border-radius:10px;box-shadow:var(--pop);
  max-height:60vh;overflow:auto;font:14px/20px -apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",system-ui,sans-serif}
.ad-menu-w.left .ad-menu{left:0;right:auto}
.ad-menu button{display:flex;width:100%;align-items:center;justify-content:space-between;gap:12px;min-height:var(--ctl);padding:0 12px;
  border:0;background:none;border-radius:6px;font:inherit;color:var(--t1);text-align:left;cursor:pointer;white-space:nowrap}
.ad-menu button:hover,.ad-menu button:focus-visible{background:var(--s2)}
.ad-menu button:focus-visible{outline-offset:-2px}
.ad-menu button:disabled{opacity:.5;cursor:default;background:none}
.ad-menu button.bad{color:var(--block)}
.ad-menu button span{font-size:13px;color:var(--t2)}
.ad-menu hr{border:0;border-top:1px solid var(--line);margin:4px}
.ad-menu .ad-lbl{font-size:12px;line-height:16px;font-weight:500;color:var(--t2);padding:8px 12px 4px}
.ad-menu .ad-note{margin:4px 12px 8px;font-size:13px;color:var(--t2);white-space:normal}

/* ======================================================================================================
   The agent view, ported from docs/mockups/agent-view.html. The mockup's tokens are re-pointed at the dash tokens
   here, so its rules read as they do there and the dash theme button recolors an open view without remounting it.
   Class names carry an ov- prefix so nothing collides with the dash's own .bar, .msg, .acts or .search.
   ====================================================================================================== */
.ov{
  --ground:var(--s1);--panel:var(--s2);--rule:var(--line);--rule2:color-mix(in srgb,var(--t1) 16%,var(--line));
  --ink:var(--t1);--dim:var(--t2);--faint:var(--t3);--iris:var(--brand);--amber:var(--wait);--bad:var(--block);
  --you:var(--brand);--agent:var(--run);
  /* code and tool wells follow the theme: GitHub Light colors in light mode, a near-black well in dark mode */
  --well:#f6f8fa;--w-edge:#d1d9e0;
  --w-ink:#1f2328;--w-term:#424a53;--w-dim:#59636e;--w-amber:#953800;--w-bad:#cf222e;--w-add:#116329;--w-del:#82071e;--w-hunk:#0550ae;
  --serif:"Iowan Old Style","Charter","Bitstream Charter","Source Serif 4","Sitka Text",Cambria,Georgia,serif;
  --sans:"Avenir Next","Seravek","Segoe UI Variable Text","Segoe UI",system-ui,-apple-system,sans-serif;
  --mono:ui-monospace,"SF Mono","Cascadia Mono","JetBrains Mono",Menlo,Consolas,monospace;
  --gut:6.25rem;--w:76rem;--edge:12px;--ease:cubic-bezier(.2,0,0,1);--q:120ms;
  container:ov/inline-size;
  position:relative;flex:1;min-width:0;min-height:0;display:flex;flex-direction:column;
  background:var(--ground);color:var(--ink);font:15px/1.5 var(--sans);-webkit-text-size-adjust:100%;
}
:root[data-theme=dark] .ov{--well:#0a0c10;--w-edge:transparent;--w-ink:#eef1f5;--w-term:#c6ccd5;--w-dim:#9aa3af;--w-amber:#e3a63d;--w-bad:#f27c71;--w-add:#5fd19a;--w-del:#f58f85;--w-hunk:#9db6ff}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]) .ov{--well:#0a0c10;--w-edge:transparent;--w-ink:#eef1f5;--w-term:#c6ccd5;--w-dim:#9aa3af;--w-amber:#e3a63d;--w-bad:#f27c71;--w-add:#5fd19a;--w-del:#f58f85;--w-hunk:#9db6ff}}
.ov ::selection{background:color-mix(in srgb,var(--iris) 22%,transparent)}
.ov svg.ov-i{width:1rem;height:1rem;fill:none;stroke:currentColor;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round;flex:none}

/* ---- the one header row: name, status, harness and host, session, live state, model and tokens, tools, ··· */
.ov-bar{flex:none;position:relative;z-index:3;display:flex;align-items:center;gap:8px 14px;min-width:0;
  padding:10px var(--edge);border-bottom:1px solid var(--rule);background:var(--ground)}
.ov-back{display:none;align-items:center;min-height:var(--ctl);margin-left:-8px;padding:0 8px;border-radius:8px;
  color:var(--iris);font:600 14px var(--sans);text-decoration:none;white-space:nowrap}
.ov-back:hover{background:var(--panel)}
.ov-idn{display:flex;align-items:center;gap:10px;min-width:0;flex:0 1 auto}
.ov-nm{margin:0;font:600 1.3rem/1.2 var(--serif);letter-spacing:.01em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.ov-sub{display:contents}
.ov-hz{color:var(--dim);font-size:.84rem;white-space:nowrap}
.ov-sess{position:relative;display:block;max-width:16rem;height:var(--ctl);background:transparent;color:var(--ink);border:1px solid transparent;
  border-radius:8px;padding:0 1.5rem 0 .5rem;font:500 .9rem var(--sans);cursor:pointer;text-align:left;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis;transition:background-color var(--q) var(--ease)}
.ov-sess::after{content:"";position:absolute;right:.6rem;top:50%;width:5px;height:5px;margin-top:-4px;border:solid var(--dim);
  border-width:0 1.5px 1.5px 0;transform:rotate(45deg)}
.ov-sess:hover,.ov-sess[aria-expanded=true]{background:var(--panel)}
.ov-sessname{display:none;font:500 .9rem var(--sans);white-space:nowrap}.ov-sessname.ov-solo{display:inline}
.ov-grow{flex:1 1 0}
.ov-tools{display:flex;align-items:center;gap:4px;flex:none}
/* header buttons: quiet until hovered, one control tall */
.ov-hb{display:inline-flex;align-items:center;justify-content:center;gap:8px;height:var(--ctl);min-width:var(--ctl);padding:0 10px;flex:none;
  background:none;border:1px solid transparent;border-radius:8px;color:var(--dim);font:.8rem var(--sans);cursor:pointer;white-space:nowrap;
  transition:color var(--q) var(--ease),background var(--q) var(--ease),border-color var(--q) var(--ease)}
.ov-hb:hover,.ov-hb[aria-expanded=true]{color:var(--ink);background:var(--panel)}
.ov-hb.ov-ic{padding:0}
.ov-stats{color:var(--faint);font-variant-numeric:tabular-nums}.ov-stats b{font-weight:500;color:var(--dim)}
.ov-steps[aria-pressed=true]{color:var(--ink);border-color:var(--rule2)}
.ov .ad-menu :is(.ov-c,.ov-m){display:none}

/* search row, under the header; lines up with the transcript column */
.ov-search{flex:none;display:flex;align-items:center;gap:8px;border-bottom:1px solid var(--rule);
  padding:8px max(var(--edge),calc((100% - var(--w)) / 2 + var(--edge))) 10px max(calc(var(--edge) + var(--gut) + .75rem),calc((100% - var(--w)) / 2 + var(--edge) + var(--gut) + .75rem))}
.ov-search input{flex:1;min-width:0;height:var(--ctl);background:var(--panel);color:var(--ink);border:1px solid var(--rule2);border-radius:8px;padding:0 10px;font:.92rem var(--sans)}
.ov-search input:focus{outline:none;border-color:var(--iris)}
.ov-qn{color:var(--dim);font-size:.8rem;font-variant-numeric:tabular-nums;white-space:nowrap}

/* the broker's "what it is doing" line (quick view), and connection notes */
.ov-qnow,.ov-note{flex:none;margin:0;padding:8px var(--edge);border-bottom:1px solid var(--rule);font-size:.86rem;color:var(--dim);overflow-wrap:anywhere}
.ov-qnow b{color:var(--ink);font-weight:600;margin-right:6px}.ov-qnow .w{color:var(--amber);font-weight:600}

/* ---- the transcript: rows with a right-aligned gutter (who, source, time) and a 2px rule in the sender's colour */
.ov .log{flex:1;min-height:0;overflow:auto;overscroll-behavior:contain;padding:4px 0 24px}
.ov .log:focus-visible{outline-offset:-2px}
.ov-lw{max-width:var(--w);margin:0 auto;padding:0 var(--edge)}
.ov-earlier{display:grid;grid-template-columns:var(--gut) minmax(0,1fr);column-gap:.75rem;margin:4px 0 0}
.ov-tgl{background:none;border:0;padding:0;color:var(--dim);font:.76rem var(--sans);cursor:pointer;text-decoration:underline dotted;text-underline-offset:3px;
  min-height:28px;white-space:nowrap}
.ov-tgl:hover{color:var(--ink)}
.ov-earlier .ov-tgl{grid-column:2;justify-self:start;color:var(--faint);font-size:.8rem}
.ov-row{display:grid;grid-template-columns:var(--gut) minmax(0,1fr);column-gap:.75rem}
.ov-gut{padding:.6rem .8rem .5rem 0;border-right:2px solid var(--rail,var(--rule2));text-align:right;
  font-size:.72rem;line-height:1.35;color:var(--faint);font-variant-numeric:tabular-nums;min-width:0;overflow-wrap:anywhere}
.ov-who{display:block;font-size:.8rem;font-weight:600;color:var(--dim);margin-bottom:.05rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ov-ch{display:block;font-size:.68rem;font-weight:500;letter-spacing:.02em;color:var(--faint);margin-bottom:.1rem}
.ov-bd{padding:.5rem 0;min-width:0;position:relative}
/* the gutter is often taller than one line of text: center the text on the bar */
:is(.ov-in,.ov-ag,.ov-sys)>.ov-bd{align-content:center}
.ov-ag{--rail:color-mix(in srgb,var(--agent) 45%,var(--rule))}
.ov-ag .ov-who{color:var(--agent)}
.ov-in{margin-top:1.4rem;--rail:var(--you)}
.ov-in .ov-who{color:var(--you)}
.ov-in .ov-bd{font-size:1rem;line-height:1.55;max-width:72ch;overflow-wrap:anywhere;white-space:pre-wrap}
.ov-day{margin-top:2.2rem}
.ov-day .ov-gut{border-right-color:transparent}
.ov-day .ov-bd{display:flex;align-items:center;gap:.8rem;padding:.1rem 0;color:var(--dim);font:600 .82rem var(--sans)}
.ov-day .ov-bd::after{content:"";flex:1;border-top:1px solid var(--rule)}
.ov-empty{margin:24px 0;color:var(--dim);font-size:.9rem}

/* the agent's prose */
.ov-reply{font:1.06rem/1.62 var(--serif);max-width:68ch;overflow-wrap:anywhere;margin:.1rem 0;color:var(--ink)}
.ov-md>:first-child{margin-top:0}.ov-md>:last-child{margin-bottom:0}
.ov-md p{margin:.5em 0}.ov-md ul,.ov-md ol{margin:.45em 0;padding-left:1.4em}.ov-md li{margin:.2em 0}
.ov-md strong{font-weight:650}
.ov-md a{color:var(--iris)}
.ov-md code{font:.8em var(--mono);background:var(--panel);border:1px solid var(--rule);padding:.05em .32em;border-radius:3px}
.ov-md pre{position:relative;font:12.5px/1.55 var(--mono);background:var(--well);color:var(--w-term);border:1px solid var(--w-edge);padding:.6rem .8rem;border-radius:4px;
  white-space:pre-wrap;overflow-wrap:anywhere;margin:.6em 0}
.ov-md pre code{font:inherit;background:none;border:0;padding:0;color:inherit}

/* tool cards: one line per call, opened in place. Name, then the argument and what came of it, time, arrow. Argument and
   result share one flex row: they keep their gap at every width and get cut with "…", the state (running, +3 -1) never. */
.ov-tl{border:1px solid var(--rule);border-radius:10px;background:var(--ground);overflow:hidden;margin:.15rem 0 .35rem;white-space:normal}
.ov-tc + .ov-tc{border-top:1px solid var(--rule)}
.ov-th{display:flex;align-items:center;gap:10px;width:100%;min-height:36px;padding:0 10px 0 12px;border:0;background:none;color:var(--ink);font:13.5px/1.35 var(--sans);text-align:left;cursor:pointer;transition:background-color var(--q) var(--ease)}
.ov-th:hover,.ov-tc.open > .ov-th{background:color-mix(in srgb,var(--panel) 70%,var(--ground))}
.ov-th:focus-visible{outline-offset:-2px;border-radius:9px}
.ov-th > svg{flex:none;color:var(--dim)}.ov-tc.think > .ov-th > svg:first-child{color:var(--amber)}.ov-tc.bad > .ov-th > svg:first-child{color:var(--bad)}
.ov-th b{flex:0 1 auto;min-width:0;max-width:60%;overflow:hidden;text-overflow:ellipsis;font-weight:600;white-space:nowrap}
.ov-th .srv{color:var(--dim);font-weight:500}
.ov-ln{flex:1 1 0;min-width:0;display:flex;align-items:baseline;gap:10px;white-space:nowrap;color:var(--dim);font-size:13px}
.ov-ln > *{flex:none}.ov-ln > .arg + *,.ov-ln > :first-child:not(.arg){margin-left:auto}
.ov-ln .arg{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;font:12.5px/1.35 var(--mono)}
.ov-ln .arg.soft{font:13px/1.35 var(--sans)}
/* The result gets 46% of the row when it needs that (why a call failed: 70%), and what the argument leaves free. */
.ov-ln .fact{flex:1 0 46%;min-width:0;max-width:max-content;overflow:hidden;text-overflow:ellipsis}
.ov-ln .fact.ok{color:var(--agent)}.ov-tc.bad > .ov-th .fact{color:var(--bad);font-weight:600;flex-basis:70%}
.ov-ln .going{color:var(--amber);font-weight:600;animation:ov-pulse 1.6s ease-in-out infinite}
.ov-th time{flex:none;min-width:80px;margin-left:auto;text-align:right;color:var(--faint);font-size:12px;font-variant-numeric:tabular-nums;white-space:nowrap}
.ov-th svg.chev{width:14px;height:14px;color:var(--faint);transition:transform var(--q) var(--ease)}.ov-th[aria-expanded=true] > .chev{transform:rotate(180deg)}
.ov-tb{padding:6px 14px 14px 38px;font:13.5px/1.5 var(--sans)}.ov-tb[hidden]{display:none}
.ov-tb:has(> .ov-tc){padding:0}
.ov-tc.deep > .ov-th{padding-left:38px;min-height:32px}.ov-tc.deep > .ov-tb{padding-top:4px}.ov-tc.deep b{font-weight:500}
.ov-tc.open > .ov-tb > .ov-tc.deep:first-child{border-top:1px solid var(--rule)}
.ov-tb > * + *{margin-top:10px}.ov-tb > .ov-tc{margin-top:0}
.ov-full{display:none;margin:0;color:var(--dim)}
.ov-lab{display:flex;align-items:center;gap:10px;min-height:26px;font-weight:600;color:var(--ink);overflow-wrap:anywhere}.ov-lab small{font-size:12px;font-weight:400;color:var(--dim);flex:1}
.ov-tb > .ov-lab{margin-top:12px}.ov-tb > .ov-lab + *{margin-top:2px}.ov-tb > .ov-lab:first-child{margin-top:0}
.ov-lab .ov-cp{margin-right:-8px;margin-left:auto;color:var(--dim)}.ov-lab .ov-cp:hover{color:var(--ink);background:var(--panel)}
.ov-fl{display:grid;grid-template-columns:fit-content(38%) minmax(0,1fr);gap:6px 20px;margin:0;align-items:baseline}
.ov-fl dt{color:var(--dim);overflow-wrap:anywhere}.ov-fl dd{margin:0;min-width:0;color:var(--ink);overflow-wrap:anywhere}
.ov-fl dd.all,.ov-fl dd.wide:has(> pre){grid-column:1/-1}.ov-fl a{color:var(--iris)}
.ov-num{font-variant-numeric:tabular-nums}
.ov-fold > summary{cursor:pointer;color:var(--dim);list-style:none;display:inline-flex;align-items:center;gap:6px}.ov-fold > summary::-webkit-details-marker{display:none}
.ov-fold > summary::before{content:"";width:5px;height:5px;border:solid var(--faint);border-width:0 1.5px 1.5px 0;transform:rotate(-45deg);transition:transform var(--q) var(--ease)}.ov-fold[open] > summary::before{transform:rotate(45deg)}
.ov-fold.ent > summary{color:var(--ink)}.ov-fold > :not(summary){margin:6px 0 6px 12px}
.ov-ents{display:flex;flex-wrap:wrap;gap:2px 18px}
.ov-tbx{margin:0;box-sizing:border-box;max-height:340px;overflow:auto;overscroll-behavior:contain;padding:10px 12px;border:1px solid var(--w-edge);border-radius:8px;background:var(--well);color:var(--w-term);font:12.5px/1.6 var(--mono);white-space:pre-wrap;overflow-wrap:anywhere}
.ov-tbx a{color:var(--w-hunk)}.ov-tbx.bad{color:var(--w-bad);border-color:color-mix(in srgb,var(--w-bad) 45%,var(--w-edge))}
.ov-tbx.diff{padding:8px 0}.ov-tbx.diff > span{display:block;padding:0 12px}.ov-tbx.diff .ov-add{background:color-mix(in srgb,var(--w-add) 9%,transparent)}.ov-tbx.diff .ov-del{background:color-mix(in srgb,var(--w-del) 9%,transparent)}
.ov-tbx.ov-prose{font:14px/1.55 var(--sans);white-space:normal;color:var(--w-ink)}
.ov-prose{max-width:76ch}
.ov-tc.think .ov-prose{color:var(--dim)}
.ov-say,.ov-none{margin:0;color:var(--dim)}
.ov-tb .ov-meta{margin-top:8px;color:var(--dim)}.ov-tb .ov-meta .bad{color:var(--bad)}
.ov-tb .ov-todos{margin:2px 0}
/* a message that is a result */
.ov-card{border:1px solid var(--rule);border-radius:10px;padding:12px 14px;font:14px/1.5 var(--sans);max-width:76ch;margin:.15rem 0;white-space:normal}.ov-card .ov-prose{font:1rem/1.6 var(--serif)}
.ov-card .ov-fl dd.wide:has(> .ov-prose){grid-column:1/-1}
@media (pointer:coarse){.ov-th,.ov-tc.deep > .ov-th{min-height:44px}}
/* narrow: the name and the time on the first line, the argument and what came of it on the second */
@container ovcol (max-width:620px){
  .ov-th .srv{display:none}.ov-full{display:block}
  .ov-th{display:grid;grid-template-columns:auto minmax(0,1fr) auto auto;gap:0 10px;padding:7px 10px 7px 12px}
  .ov-th:not(.one){min-height:52px}
  .ov-th > svg:first-child{grid-row:1/3}.ov-th b{grid-column:2;grid-row:1;max-width:none}.ov-th time{grid-column:3;grid-row:1;min-width:0}
  .ov-ln{grid-column:2/4;grid-row:2}.ov-th .chev{grid-column:4;grid-row:1/3;align-self:center}
  .ov-ln .fact{flex-basis:58%}
  .ov-th.one > svg.ov-i{grid-row:1}.ov-th.one .ov-ln{grid-column:2;grid-row:1}
  .ov-tb{padding:6px 12px 12px}
  .ov-fl{gap:4px 14px;grid-template-columns:fit-content(48%) minmax(0,1fr)}
}
@container ovcol (max-width:340px){.ov-fl{grid-template-columns:minmax(0,1fr);gap:0}.ov-fl dd{margin-bottom:6px}}

/* tool wells: terminal blocks with the command, its output, exit code and duration */
.ov-term{position:relative;background:var(--well);border-radius:4px;padding:.55rem .8rem;margin:.35rem 0 .5rem;
  font:12.5px/1.55 var(--mono);color:var(--w-term);overflow-wrap:anywhere;border:1px solid var(--w-edge)}
.ov-term pre{margin:0;font:inherit;white-space:pre-wrap;overflow-wrap:anywhere}
.ov-cmd{color:var(--w-ink)}
.ov-ps{color:var(--w-amber);user-select:none}
.ov-add{color:var(--w-add)}.ov-del{color:var(--w-del)}.ov-hunk{color:var(--w-hunk)}
.ov-meta{display:flex;flex-wrap:wrap;gap:.2rem 1.2rem;margin-top:.45rem;color:var(--w-dim);font:11.5px var(--sans);font-variant-numeric:tabular-nums}
.ov-meta .bad{color:var(--w-bad);font-weight:600}
@keyframes ov-pulse{50%{opacity:.3}}

/* turn tally: one tick per tool call, height = how long it ran, red = failed. The quiet "N tool calls" line. */
.ov-tally .ov-gut{padding-top:0;padding-bottom:0}
.ov-tally .ov-bd{display:flex;align-items:center;flex-wrap:wrap;gap:.35rem .9rem;padding:.05rem 0 .35rem}
.ov-tape{display:flex;align-items:flex-end;gap:2px;height:1rem;flex-wrap:wrap;max-width:min(100%,38rem)}
.ov-tick{display:block;width:5px;height:calc(.25rem + var(--d,.3) * .75rem);border-radius:1px;background:color-mix(in srgb,var(--amber) 70%,var(--ground))}
.ov-tick.fail{background:var(--bad)}
.ov-tick.go{background:var(--amber);animation:ov-pulse 1.2s ease-in-out infinite}
.ov-sum{color:var(--faint);font-size:.76rem;font-variant-numeric:tabular-nums}
.ov-sum .bad{color:var(--bad)}
.ov-tsep{color:var(--faint);font-size:.76rem;margin:0 -.45rem}
.ov-row.ov-f{display:none}
.ov-row.hit>.ov-bd{background:color-mix(in srgb,var(--amber) 14%,transparent)}

/* ---- composer: a solid strip pinned to the bottom of the card, under the transcript column */
.ov-compose{flex:none;position:relative;z-index:2;border-top:1px solid var(--rule);background:var(--ground);
  padding:10px 0 calc(10px + env(safe-area-inset-bottom))}
.ov-cin{max-width:var(--w);margin:0 auto;padding:0 var(--edge) 0 calc(var(--edge) + var(--gut) + .75rem);display:grid;grid-template-columns:minmax(0,1fr);gap:8px}
.ov-queue{display:grid;gap:4px;margin:0;padding:0;list-style:none}
.ov-queue li{display:flex;align-items:center;gap:10px;min-width:0;padding:4px 4px 4px 10px;border:1px dashed var(--rule2);border-radius:8px;font-size:.86rem}
.ov-qt{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ov-qs{flex:none;color:var(--amber);font-size:.76rem}.ov-qs.ok{color:var(--agent)}
.ov-qr{display:flex;gap:6px;overflow-x:auto;scrollbar-width:none}
.ov-qr::-webkit-scrollbar{display:none}
.ov-qr button{flex:none;font:.8rem var(--sans);min-height:32px;background:var(--panel);border:1px solid var(--rule2);border-radius:99px;padding:0 12px;
  color:var(--ink);cursor:pointer;white-space:nowrap}
.ov-qr button:disabled{opacity:.5;cursor:not-allowed}
.ov-box{display:flex;align-items:flex-end;gap:6px;min-width:0;background:var(--ground);border:1px solid var(--rule2);border-radius:10px;padding:4px;
  transition:border-color var(--q) var(--ease)}
.ov-box .ov-msg:focus-visible{outline:0}
.ov-box:focus-within{border-color:var(--iris);box-shadow:0 0 0 1px var(--iris)}
.ov-attach{flex:none;width:var(--ctl);height:var(--ctl);display:grid;place-items:center;background:none;border:0;border-radius:6px;color:var(--faint);cursor:pointer}
.ov-attach:hover:not(:disabled){color:var(--ink);background:var(--panel)}
.ov-attach:disabled{cursor:default}
.ov-msg{flex:1;min-width:0;resize:none;display:block;margin:0;height:var(--ctl);min-height:var(--ctl);max-height:40vh;overflow-y:auto;box-sizing:border-box;
  background:transparent;color:var(--ink);border:0;outline:0;padding:calc((var(--ctl) - 1.45rem) / 2) 4px;font:1rem/1.45 var(--sans)}
.ov-msg::placeholder{color:var(--faint);opacity:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ov-msg:disabled{opacity:.6}
.ov-acts{display:flex;gap:6px;flex:none;position:relative}
.ov-cb{height:var(--ctl);min-width:var(--ctl);border-radius:7px;padding:0 .95rem;font:600 .84rem var(--sans);cursor:pointer;border:1px solid transparent;white-space:nowrap}
.ov-cb:active:not(:disabled){transform:scale(.97)}
.ov-cb:disabled{opacity:.5;cursor:default}
:is(.ov-send,.ov-pri){background:var(--iris);color:var(--onbrand)}
:is(.ov-send,.ov-pri):hover:not(:disabled){background:color-mix(in srgb,var(--iris) 85%,var(--ink))}
/* the phone's quick replies; desktop shows them as chips */
.ov-acts > .ad-menu-w{display:none}
.ov-cmore{width:var(--ctl);padding:0;background:transparent;color:var(--dim);border-color:var(--rule2);letter-spacing:.08em}
.ov-acts .ad-menu{top:auto;bottom:calc(100% + 8px)}
.ov-sug{position:absolute;z-index:6;left:0;right:0;bottom:calc(100% + 6px);max-height:16rem;overflow:auto;padding:4px;border:1px solid var(--rule);border-radius:10px;background:var(--ground);box-shadow:var(--pop)}
.ov-sug button{display:flex;align-items:baseline;gap:12px;width:100%;min-height:var(--ctl);padding:8px 10px;border:0;border-radius:6px;background:none;color:var(--ink);font:14px var(--sans);text-align:left;cursor:pointer}
.ov-sug button:hover,.ov-sug [aria-selected=true]{background:var(--panel)}
.ov-sug b{flex:none;font:600 13px var(--mono)}.ov-sug span{color:var(--dim);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ov-boxw{position:relative;min-width:0}
.ov-ups{display:flex;flex-wrap:wrap;gap:8px}
.ov-up{display:flex;align-items:center;gap:8px;padding:4px 4px 4px 6px;border:1px solid var(--rule2);border-radius:8px;font-size:13px;color:var(--dim)}
.ov-up img{width:44px;height:32px;object-fit:cover;border-radius:4px}
.ov-up .ov-hb{min-width:32px;height:32px;padding:0}
.ov-sug p{margin:0;padding:8px 10px;color:var(--dim);font:14px var(--sans)}
@media (pointer:coarse){.ov-up .ov-hb{min-height:44px;min-width:44px}}
.ov-cnotes{margin:0;min-height:1.1em;color:var(--dim);font-size:.78rem}
.ov-cnotes.ov-err{color:var(--bad)}

/* ---- channel messages: a normal row plus where it came from. External rows (anything that did not
   come from this page) get a dashed rule by default, or a small icon, per the viewer's Display setting. */
.ov-cm{display:flex;flex-wrap:wrap;align-items:baseline;gap:0 .45rem;margin:0 0 .2rem;font:500 .78rem/1.4 var(--sans);color:var(--faint)}
.ov-kd{color:var(--dim);font-weight:600}
.ov-cm svg.ov-ut{display:none;width:.9rem;height:.9rem;align-self:center;color:var(--amber)}
.ov.mark-rail .ov-ext .ov-gut{border-right-style:dashed}
.ov.mark-icon .ov-ext .ov-cm .ov-ut{display:inline-block}
.ov-ext{--rail:color-mix(in srgb,var(--you) 70%,var(--rule))}
.ov-ext.ov-bot{--rail:color-mix(in srgb,var(--dim) 45%,var(--rule))}
.ov-ext.ov-bot .ov-who{color:var(--dim)}
.ov-tx{white-space:pre-wrap}
.ov-file{display:inline-flex;align-items:center;gap:6px;max-width:100%;min-height:28px;padding:0 10px;border:1px solid var(--rule);border-radius:6px;
  background:var(--panel);color:var(--dim);font:.78rem var(--sans);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
/* batch: one divider, then a row per held message */
.ov-bh{margin-top:1.4rem}
.ov-bh .ov-gut{border-right-color:transparent}
.ov-bh .ov-bd{display:flex;align-items:center;gap:.7rem;padding:.1rem 0;color:var(--faint);font:500 .76rem var(--sans)}
.ov-bh .ov-bd::after{content:"";flex:1;border-top:1px dashed var(--rule2)}
.ov-bh + .ov-row.ov-in{margin-top:.4rem}
.ov-row.ov-in.ov-bi{margin-top:.2rem}
/* long text folds after 8 lines */
.ov-clamp{max-height:calc(1.55em * 8);overflow:hidden}
.ov-reply.ov-clamp{max-height:calc(1.62em * 8)}
:is(.ov-bd,.ov-sm) > .ov-tgl{display:block;margin-top:.15rem}
/* A message sent from this page. While it is open (waiting, stopping, refused, not delivered) it stands on a light strip
   with its state in words below the text and its one action at the end. Once read it is a plain row again. */
.ov-in .ov-bd.ov-sent{display:flex;align-items:center;gap:.5rem 1rem;white-space:normal;padding:.45rem 0;transition:background-color .25s var(--ease)}
.ov-in .ov-bd.ov-open{background:color-mix(in srgb,var(--you) 6%,var(--ground));border-radius:0 10px 10px 0;margin-left:-.75rem;padding:.55rem .6rem .55rem .75rem}
.ov-sm{flex:1;min-width:0}
.ov-sm .ov-tx{white-space:pre-wrap;display:block}
.ov-sm .ov-qt{display:block}
.ov-queue li:has(.ov-do){padding-block:4px}
.ov-st{display:flex;align-items:flex-start;gap:.35rem;margin-top:.1rem;font:500 .8rem/1.45 var(--sans);color:var(--dim)}
.ov .ov-st svg.ov-i{width:.85rem;height:.85rem;margin-top:.15rem}
.ov-st.warn{color:var(--amber)}.ov-st.bad{color:var(--bad)}
.ov-st.ok{color:var(--faint);font-weight:400}
.ov-st.go svg{animation:ov-turn .9s linear infinite}
@keyframes ov-turn{to{transform:rotate(360deg)}}
/* the action: the shape of the buttons beside Send, solid ground so that it stands out from the strip */
.ov-do{flex:none;height:var(--ctl);padding:0 .9rem;border-radius:7px;cursor:pointer;white-space:nowrap;font:600 .84rem/1 var(--sans);
  background:var(--ground);color:var(--ink);border:1px solid var(--rule2);box-shadow:var(--shadow,none);transition:border-color var(--q) var(--ease),color var(--q) var(--ease),transform var(--q) var(--ease)}
.ov-do:hover{border-color:currentColor}
.ov-do.ov-now:is(:hover,:focus-visible){color:var(--bad);border-color:color-mix(in srgb,var(--bad) 45%,var(--rule2));background:color-mix(in srgb,var(--bad) 8%,var(--ground))}
.ov-do:active{transform:scale(.97)}
/* narrow: the name stands above the text, so the strip covers the whole row and the button goes under the words */
@container ov (max-width:720px){
  .ov-row.ov-in:has(>.ov-open){background:color-mix(in srgb,var(--you) 6%,var(--ground));border-radius:0 10px 10px 0;padding-top:.2rem;padding-right:.6rem}
  .ov-in .ov-bd.ov-open{background:none;margin-left:0;padding:.1rem 0 .6rem}
  .ov-in .ov-bd.ov-sent{flex-direction:column;align-items:stretch}
  .ov-bd > .ov-do{align-self:flex-start}
}
/* system events (hooks, compaction, harness records): only with Everything on; errors always */
.ov-sys .ov-gut{font-size:.68rem}
.ov-sys .ov-who{font-size:.72rem;font-weight:500;color:var(--faint)}
.ov-sys .ov-bd{padding:.3rem 0;font:12px/1.5 var(--mono);color:var(--faint);overflow-wrap:anywhere;white-space:pre-wrap}
.ov-sys .ov-bd b{font-weight:600;color:var(--dim)}
.ov-sys.ov-err .ov-bd,.ov-sys.ov-err .ov-bd b{color:var(--bad)}
.ov-ag.ov-failed .ov-reply{color:var(--bad)}
.ov-every[aria-pressed=true]{color:var(--ink);border-color:var(--rule2)}
.ov-hn{display:inline-grid;place-items:center;min-width:18px;height:18px;padding:0 5px;border-radius:99px;background:var(--panel);
  border:1px solid var(--rule);font-size:.7rem;color:var(--faint);font-variant-numeric:tabular-nums}
/* the Latest button rides the bottom of the transcript while you read older turns */
.ov-latest,.ov-qmo{position:sticky;bottom:10px;display:flex;margin:8px 5px 0 auto;align-items:center;gap:6px;height:32px;padding:0 12px;border-radius:99px;
  border:1px solid var(--rule2);background:var(--ground);color:var(--ink);font:600 .8rem var(--sans);box-shadow:var(--pop);cursor:pointer}
.ov-latest{margin-top:-32px}   /* takes no room, so the text stays put under the pointer when it comes and goes */

/* Transcript | Pane, for agents whose terminal can be opened here (the pane itself is pane.js) */
.ov-seg{display:inline-flex;flex:none;box-sizing:border-box;height:var(--ctl);padding:3px;gap:2px;border-radius:9px;background:var(--s3,var(--panel))}
.ov-seg button{min-width:88px;padding:0 12px;border:0;border-radius:7px;background:none;color:var(--dim);font:600 13px var(--sans);cursor:pointer;white-space:nowrap}
.ov-seg button[aria-pressed=true]{background-color:var(--ground);color:var(--ink);box-shadow:var(--shadow,none)}
.ov.v-pane > :is(.ov-mid,.ov-search,.ov-note),.ov.v-pane :is(.ov-sesswrap,.ov-sessname,.ov-txt){display:none}
.ov:not(.v-pane) .ov-pt{display:none}
.ov-brk{display:none}
.ov-ask{flex:none;display:flex;align-items:center;gap:12px;padding:10px 20px calc(10px + env(safe-area-inset-bottom));border-top:1px solid var(--rule);
  background:color-mix(in srgb,var(--amber) 9%,var(--ground));font-size:14px}
.ov-ask span{flex:1;min-width:0}.ov-ask b{color:var(--amber)}
.ov.asks .ov-compose{display:none}

/* ---- compact view: under 720px of VIEW width (phone, quick view, narrow window). The gutter folds inline, the
   header is one row (back, name, status dot, ···) over one truncated line (harness, host, session). */
@container ov (max-width:720px){
  .ov-bar{flex-wrap:wrap;--edge:16px;padding:4px 16px 6px 16px;row-gap:0;column-gap:8px}
  .ov-idn{flex:1 1 0}
  .ov-nm{font-size:1.15rem}
  .ov-idn .ad-st{font-size:0;gap:0;padding:0 4px;background:none}
  .ov-sub{order:5;flex-basis:100%;display:flex;align-items:baseline;gap:.35rem;min-width:0;overflow:hidden;white-space:nowrap;
    font-size:.8rem;color:var(--dim)}
  .ov-sub > *{flex:none}
  .ov.has-pane .ov-sub{flex:1 1 0}
  .ov.has-pane .ov-brk{display:block;order:4;flex-basis:100%}
  .ov-seg{order:6;height:44px;padding:0;overflow:hidden}
  .ov-seg button{min-width:84px;border:3px solid transparent;border-radius:12px;background-clip:padding-box}
  .ov-seg button[aria-pressed=true]{background-color:var(--ground);box-shadow:none}
  .ov-ask{padding:8px 16px calc(8px + env(safe-area-inset-bottom))}
  .ov-sub > * + *::before{content:'· ';color:var(--faint)}
  .ov-hz{font-size:.8rem}
  .ov-sesswrap{display:none!important}
  .ov-sessname{display:inline;font:inherit;color:var(--ink)}
  .ov-grow,.ov-tools{display:none}
  .ov .ad-menu :is(.ov-c,.ov-m){display:flex}
  .ov .ad-menu .ad-lbl.ov-c,.ov .ad-menu .ad-note.ov-c,.ov .ad-menu hr.ov-c{display:block}
  .ov-search{padding:8px 16px 10px}
  .ov-qnow,.ov-note{padding:8px 16px}
  .ov .log{padding-bottom:16px}
  .ov-lw{padding:0 16px}
  .ov-row{display:block;border-left:2px solid var(--rail,var(--rule2));padding-left:.7rem}
  .ov-gut{border:0;text-align:left;padding:.55rem 0 0;display:flex;gap:.6rem;align-items:baseline}
  .ov-who,.ov-ch{display:inline;margin:0}.ov-ch::before{content:'· '}
  .ov-bd{padding-top:.15rem}
  .ov-day{border-left:0;padding-left:0}.ov-day .ov-gut{display:none}
  .ov-tally{border-left-color:transparent}.ov-tally .ov-gut{display:none}
  .ov-earlier{display:block}
  .ov-term{margin-left:-.35rem;margin-right:-.35rem}
  .ov.mark-rail .ov-ext{border-left-style:dashed}
  .ov-bh{border-left:0;padding-left:0}.ov-bh .ov-gut{display:none}
  .ov-sys{border-left-color:transparent}
  .ov-compose{padding:8px 0 calc(8px + env(safe-area-inset-bottom))}
  .ov-cin{padding:0 16px}
}
@container ov (min-width:350px) and (max-width:720px){
  .ov.asks .ov-idn .ad-st{gap:4px;padding:0 10px;background:color-mix(in srgb,currentColor 13%,var(--s1))}
  .ov.asks .ov-idn .ad-st::after{content:'Needs an answer';font-size:13px}
  .ov.asks.has-pane .ov-idn .ad-st::after{content:'Needs you'}   /* the pane's switch takes the room */
}
/* Touch screens of any size get the 44px tap target too. */
@media (pointer:coarse){.adir,.aqv{--ctl:44px}.ov-seg{padding-top:0;padding-bottom:0}.ov-seg button{border:3px solid transparent;border-radius:12px;background-clip:padding-box}}
/* Phones: 44px tap targets; iOS does not zoom a 16px field. The composer is ONE row: attach, text, one primary button
   (Send, or Queue while the agent works) and any quick replies behind a small secondary control. No hint line. */
@media (max-width:720px){
  .adir,.aqv{--ctl:44px}
  .ov-msg{font-size:16px}
  .ov-reply{font-size:16px}
  .ov-tgl{min-height:var(--ctl)}
  .ov-latest,.ov-qmo{height:var(--ctl)}.ov-latest{margin-top:calc(-1 * var(--ctl))}
  .ov-cnotes:not(.ov-err){display:none}
  .ov-qr{display:none}
  .ov-attach{margin-left:-4px}
  .ov-acts > .ad-menu-w{display:flex}
  .ov-queue li{padding:0 4px 0 10px;font-size:.8rem}
}
/* ---- the question: takes the message box's place, in the same column */
.ov-qa{flex:none;max-height:min(68%,34rem);overflow:auto;background:var(--ground);border-top:0}
.ov-qin{box-sizing:border-box;max-width:var(--w);margin:0 auto;padding:4px var(--edge) calc(16px + env(safe-area-inset-bottom)) calc(var(--edge) + var(--gut) + .75rem);display:grid;grid-template-columns:minmax(0,1fr);gap:12px}
.ov-qin > *{max-width:52rem}
.ov-qin h3{margin:0;font:600 1.2rem/1.35 var(--serif)}
.ov-qin p{margin:4px 0 0;color:var(--dim);font-size:.9rem}
.ov-qin .ov-term{margin:0}   /* whole, in the card's own scroll: a box of its own could hide the rest of a command */
.ov-qin h3,.ov-qin h3 + p,.ov-qo span{white-space:pre-wrap;overflow-wrap:anywhere}
.ov-qmo{margin:0 auto}.ov-qmo[hidden]{display:none}
.ov-qos{display:grid;gap:6px}
.ov-qo{display:flex;align-items:center;gap:12px;min-height:44px;padding:8px 12px 8px 10px;text-align:left;border:1px solid var(--rule2);border-radius:8px;background:var(--ground);color:var(--ink);
  font:14px/1.4 var(--sans);cursor:pointer;transition:background-color var(--q) var(--ease),border-color var(--q) var(--ease)}
.ov-qo:hover:not(:disabled){background:var(--panel)}
.ov-qo b{font-weight:600}.ov-qo .own{display:block}.ov-qo span span{color:var(--dim)}
.ov-qo:first-child{border-color:var(--iris);background:color-mix(in srgb,var(--iris) 7%,var(--ground))}
.ov-qo:first-child:hover:not(:disabled){background:color-mix(in srgb,var(--iris) 12%,var(--ground))}
.ov-qo:disabled{cursor:default;opacity:.55}.ov-qo.on{opacity:1;border-color:var(--agent);background:color-mix(in srgb,var(--agent) 9%,var(--ground))}
.ov kbd{display:inline-grid;place-items:center;flex:none;box-sizing:border-box;min-width:22px;height:22px;padding:0 6px;border:1px solid var(--rule);border-radius:5px;background:var(--panel);color:var(--dim);font:600 12px/1 var(--mono)}
.ov-qf{display:flex;gap:8px}
.ov-qi{flex:1;min-width:0;box-sizing:border-box;height:var(--ctl);border:1px solid var(--rule2);border-radius:8px;background:var(--ground);color:var(--ink);padding:0 12px;font:15px var(--sans);outline:0;appearance:none}
.ov-qi::placeholder{color:var(--faint);opacity:1}.ov-qi:focus{border-color:var(--iris);box-shadow:0 0 0 1px var(--iris)}
.ov-qp{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px}.ov-qin .ov-qp p,.ov-qin .ov-qe{margin:0}.ov-qe:empty{display:none}
.ov-qin .ov-reply{margin:0;font:1.02rem/1.55 var(--serif)}
/* a plan too: no part of it is cut, scrolls sideways or hides behind a link's words */
.ov-qin pre{white-space:pre-wrap;overflow-wrap:anywhere}
.ov-qin .ov-tblw{overflow:visible;width:auto}.ov-qin :is(table,thead,tbody){display:block}.ov-qin tr{display:flex;flex-wrap:wrap}.ov-qin :is(th,td){box-sizing:border-box;flex:1 1 5rem;min-width:0;white-space:normal;overflow-wrap:anywhere}
.ov-qin li li li :is(ul,ol){padding-left:0;list-style-position:inside}
.ov-qin .ov-file{display:inline-block;padding:4px 10px;white-space:normal;overflow:visible;overflow-wrap:anywhere}.ov-qin .ov-file .ov-i{margin-right:6px;vertical-align:-.15em}
.ov-qin [data-to]::after{content:' (' attr(data-to) ')'}
.ov-qin .ov-reply > ol{margin:0;padding-left:29px}.ov-qin .ov-reply li{margin:4px 0}.ov-qin .ov-reply li::marker{font-family:var(--sans);font-size:14px;color:var(--faint)}
@container ov (max-width:720px){.ov-qin{padding:4px 16px calc(14px + env(safe-area-inset-bottom))}.ov-qin .ov-reply > ol{padding-left:27px}}
@media (pointer:coarse){.ov-qo kbd{display:none}.ov-qo{padding-left:14px}}
@media (pointer:coarse),(max-width:720px){.ov-qi{font-size:16px}}

/* ---- the live line: what the agent is doing, right above the message box, and the button that ends it. One control
   tall in every state, so nothing under it ever moves. */
.ov-mid{flex:1;min-height:0;display:flex;position:relative}
.ov-col{container:ovcol/inline-size;flex:1;min-width:0;min-height:0;display:flex;flex-direction:column}
.ov-live{flex:none;position:relative;z-index:2;border-top:1px solid var(--rule);background:var(--ground)}
/* the right edge is Send's: the box's border and padding are 5px */
.ov-lin{box-sizing:border-box;max-width:var(--w);margin:0 auto;padding:6px calc(var(--edge) + 5px) 0 calc(var(--edge) + var(--gut) + .75rem);
  display:flex;align-items:center;gap:10px;min-height:calc(var(--ctl) + 6px);font-size:.9rem;color:var(--dim)}
.ov-live ~ .ov-compose{border-top:0;padding-top:6px}
.ov-live ~ .ov-ask{border-top:0}
.ov.asks .ov-live{border-top:2px solid var(--amber)}
.ov-bars{flex:none;display:flex;align-items:flex-end;gap:2px;width:19px;height:16px}
.ov-bars i{flex:1;height:100%;border-radius:1px;background:var(--rule2);transform:scaleY(.22);transform-origin:bottom}
.ov-live.run .ov-bars i{background:var(--amber);animation:ov-bar 1.1s var(--ease) infinite alternate}
.ov-live.run .ov-bars i:nth-child(1){transform:scaleY(.45)}.ov-live.run .ov-bars i:nth-child(2){transform:scaleY(.95);animation-delay:-.7s}
.ov-live.run .ov-bars i:nth-child(3){transform:scaleY(.6);animation-delay:-.35s}.ov-live.run .ov-bars i:nth-child(4){transform:scaleY(.8);animation-delay:-.95s}
@keyframes ov-bar{from{transform:scaleY(.25)}to{transform:scaleY(1)}}
.ov-live.wait .ov-bars i{background:var(--amber);transform:scaleY(.5)}
.ov-ltx{flex:1;min-width:0;display:flex;align-items:baseline;gap:8px;white-space:nowrap}
.ov-ltx b{flex:none;font-weight:600;color:var(--ink)}
.ov-live.run .ov-ltx b,.ov-live.wait .ov-ltx b{color:var(--amber)}
.ov-live.idle .ov-ltx b{font-weight:500;color:var(--dim)}
.ov-what{min-width:0;overflow:hidden;text-overflow:ellipsis}
.ov-for{flex:none;color:var(--faint);font-size:.84rem;font-variant-numeric:tabular-nums}
.ov-lstop{color:var(--bad);border-color:color-mix(in srgb,var(--bad) 45%,var(--rule2));font-weight:600;font-size:.84rem;padding:0 .9rem;background:var(--ground)}
.ov-lstop:hover{color:var(--bad);background:color-mix(in srgb,var(--bad) 10%,var(--ground))}
.ov-lstop:disabled{opacity:.5;cursor:default}
/* the to-do list: a ring in the live row, the list opens over the transcript */
.ov-ring{flex:none;width:16px;height:16px;border-radius:50%;background:conic-gradient(var(--agent) var(--p),var(--rule2) 0);
  -webkit-mask:radial-gradient(circle,transparent 4.5px,black 5px);mask:radial-gradient(circle,transparent 4.5px,black 5px)}
.ov-tdw{position:relative;flex:none}
.ov-tdw > .ov-hb{font-size:.84rem;font-variant-numeric:tabular-nums}
.ov-tdp{position:absolute;right:0;bottom:calc(100% + 8px);width:min(24rem,calc(100cqw - 32px));max-height:min(22rem,50vh,var(--room,100vh));overflow:auto;box-sizing:border-box;
  padding:12px 16px;border:1px solid var(--rule);border-radius:10px;background:var(--ground);box-shadow:var(--pop)}
.ov-tdp h4{margin:0 0 8px;font:600 14px/20px var(--sans);color:var(--ink)}
.ov-todos{list-style:none;margin:0;padding:0;display:grid;gap:4px}
.ov-todos li{display:flex;align-items:flex-start;gap:10px;padding:2px 0;font-size:14px;line-height:20px;color:var(--ink);overflow-wrap:anywhere}
.ov-todos .done{color:var(--dim)}.ov-todos .now{font-weight:600}
.ov-tk{flex:none;display:grid;place-items:center;box-sizing:border-box;width:16px;height:16px;margin-top:2px;border:1.5px solid var(--rule2);border-radius:50%}
.done .ov-tk{border:0;color:var(--agent)}.now .ov-tk{border:4px solid var(--agent)}
.ov-sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
@container ov (max-width:720px){.ov-lin{padding:4px 21px 0 16px;gap:8px}}
@container ovcol (max-width:560px){
  .ov-live .ov-tdl{display:none}.ov-lin .ov-hb{padding:0 8px}.ov-lin .ov-lstop{padding:0 14px}
  .ov-tdw{position:static}.ov-tdp{left:16px;right:16px;width:auto}
  /* two short lines in the same height: the word and the time, then what runs */
  .ov-ltx{display:grid;grid-template-columns:auto 1fr;gap:0 8px;line-height:1.3}
  .ov-ltx .ov-what{grid-row:2;grid-column:1/-1;font-size:.8rem}.ov-ltx .ov-what:empty{display:none}
}
@container ovcol (max-width:340px){.ov-for{display:none}}
/* ---- Details: one panel, four tabs, beside the transcript, or over it when there is no room */
.ov-meter{display:block;height:6px;border-radius:3px;background:var(--s3,var(--panel));overflow:hidden}
.ov-meter i{display:block;height:100%;border-radius:3px;background:var(--iris)}.ov-meter .warm{background:var(--amber)}.ov-meter .hot{background:var(--bad)}
.ov-stats .ov-meter{width:36px}
.ov-hb[aria-pressed=true]{color:var(--ink);background:var(--panel)}
.ov-det{flex:0 0 400px;min-width:0;display:flex;flex-direction:column;border-left:1px solid var(--rule);background:var(--ground)}
.ov-det[hidden]{display:none}
.ov-dt{flex:none;display:flex;align-items:center;justify-content:space-between;padding:6px 12px;border-bottom:1px solid var(--rule)}
.ov-dt > div{display:flex;gap:2px;min-width:0}
.ov-dt [role=tab]{display:flex;align-items:center;gap:4px;height:32px;padding:0 8px;border:0;border-radius:8px;background:none;position:relative;color:var(--dim);font:13px var(--sans);cursor:pointer;white-space:nowrap}
.ov-dt [role=tab]:hover{color:var(--ink)}.ov-dt [aria-selected=true]{color:var(--ink);font-weight:600;background:var(--panel)}
.ov-dt [role=tab]::after{content:"";position:absolute;inset:-6px 0}.ov-dt [role=tab]:focus-visible{outline-offset:-2px}
.ov-cnt{min-width:18px;box-sizing:border-box;padding:0 5px;border-radius:99px;background:var(--s3,var(--panel));color:var(--dim);font:600 12px/18px var(--sans);text-align:center}
.ov-db{flex:1;min-height:0;overflow:auto;overscroll-behavior:contain;padding:4px 20px calc(24px + env(safe-area-inset-bottom));outline-offset:-2px}
.ov-db section{padding:16px 0}.ov-db section+section{border-top:1px solid var(--rule)}
.ov-db h4{margin:0 0 8px;font:600 14px/20px var(--sans);color:var(--ink)}
.ov-big{margin:0 0 8px;color:var(--dim)}.ov-big b{font-size:20px;font-weight:650;color:var(--ink)}
.ov-big + .ov-meter{height:10px;border-radius:5px}
.ov-kv{display:flex;align-items:center;justify-content:space-between;gap:16px;min-height:32px;font-size:14px}
.ov-kv > :first-child{flex:none;color:var(--dim)}.ov-kv > :last-child{min-width:0;text-align:right;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
.ov-kv a{color:var(--iris)}.ov-db code{font:12.5px var(--mono)}
.ov-lr{display:flex;align-items:center;gap:10px;width:calc(100% + 16px);min-height:var(--ctl);margin:0 -8px;padding:6px 8px;border:0;border-radius:8px;background:none;color:var(--ink);font:14px/1.4 var(--sans);text-align:left;cursor:pointer}
.ov-lr:hover{background:var(--panel)}
.ov-lr > .gr{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.ov-lr .fp{font:13px var(--mono)}
.ov-db small{display:block;color:var(--dim);font-size:13px;font-weight:400}
.ov-pm{flex:none;font:12px var(--mono);white-space:nowrap}.ov-pm i{font-style:normal;color:var(--agent)}.ov-pm s{text-decoration:none;color:var(--bad)}
.ov-lead{margin:0 0 8px;color:var(--dim);font-size:14px}
.ov-dot{flex:none;width:8px;height:8px;border-radius:50%;background:var(--faint)}.ov-dot.run{background:var(--agent)}.ov-dot.bad{background:var(--bad)}
.ov-job{display:flex;align-items:center;gap:10px;min-height:var(--ctl)}.ov-job > .gr{flex:1;min-width:0}
.ov-job code{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:3;overflow:hidden;overflow-wrap:anywhere}
.ov-db .ov-term{margin-left:0;margin-right:0;max-height:24rem;overflow:auto}
.ov-sub2{margin:2px 0 8px 18px;font:1rem/1.55 var(--serif);white-space:pre-line;overflow-wrap:anywhere}
.ov-chips{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px}
.ov-chips button{min-height:32px;padding:0 12px;border:1px solid var(--rule2);border-radius:99px;background:none;color:var(--dim);font:13px var(--sans);cursor:pointer}
.ov-chips button:hover{background:var(--panel)}.ov-chips [aria-pressed=true]{background:color-mix(in srgb,var(--iris) 10%,var(--ground));border-color:var(--iris);color:var(--ink);font-weight:600}
.ov-ent{padding:12px 0;font-size:14px;overflow-wrap:anywhere}.ov-ent+.ov-ent{border-top:1px solid var(--rule)}.ov-ent b{display:block;font-weight:600}.ov-ent span{color:var(--dim)}
.ov-cx{display:none}
/* the tab row and the header, as they lose room */
@container ov (min-width:721px) and (max-width:1000px){.ov-hz,.ov-steps,.ov-every,.ov-tool2{display:none}.ov .ad-menu .ov-m{display:flex}}
@container ov (max-width:980px){.ov-det{position:absolute;z-index:5;top:0;right:0;bottom:0;width:min(400px,100%);box-shadow:var(--pop)}}
@container ov (max-width:720px){
  .ov-det{width:100%;border-left:0;box-shadow:none}
  .ov-dt{padding:0 16px}.ov-dt > div{flex:1}.ov-dt [role=tab]{flex:1;justify-content:center;padding:0 4px}
  .ov-sub > .ov-cx:not([hidden]){display:inline-flex;align-items:center;gap:6px;padding:0;border:0;background:none;color:var(--dim);font:inherit;cursor:pointer;min-height:24px;position:relative}
  .ov-sub:has(.ov-cx:not([hidden])) .ov-hz{display:none}.ov-hz[hidden] + *::before,.ov-sub .ov-cx::before{content:none}
  .ov-cx::after{content:"";position:absolute;inset:-10px -8px}
  .ov-cx .ov-meter{width:32px}
  .ov-db{padding-left:16px;padding-right:16px}
}
@container ov (max-width:360px){.ov-dt .ov-cnt{display:none}.ov-dt [role=tab]{padding:0 2px;font-size:13px}}
@media (pointer:coarse){.ov-chips button{min-height:44px;min-width:44px}}
/* messages: people and agents write markdown; people keep the page's sans, the agent its serif */
.ov-tx.ov-md{white-space:normal}
.ov-tx.ov-md p{margin:.35em 0}
.ov-md :is(h3,h4,h5){margin:1.1em 0 .35em;font:600 1.12em/1.35 var(--sans);color:var(--ink)}
.ov-md h4{font-size:1.02em}.ov-md h5{font-size:.92em;color:var(--dim)}
.ov-md em{font-style:italic}.ov-md del{color:var(--dim)}
.ov-md li > :is(ul,ol){margin:.15em 0}
.ov-md blockquote{margin:.6em 0;padding:.1em 0 .1em .9em;border-left:3px solid var(--rule2);color:var(--dim)}
.ov-md blockquote > :first-child{margin-top:0}.ov-md blockquote > :last-child{margin-bottom:0}
.ov-md hr{border:0;border-top:1px solid var(--rule);margin:1em 0}
.ov-tblw{overflow-x:auto;margin:.7em 0;border:1px solid var(--rule);border-radius:8px;width:fit-content;max-width:100%}
.ov-md table{border-collapse:collapse;font:.88rem/1.45 var(--sans);font-variant-numeric:tabular-nums}
.ov-md :is(th,td){padding:7px 14px;text-align:left;vertical-align:top;border-top:1px solid var(--rule);white-space:normal}
.ov-md th{border-top:0;background:var(--panel);font-weight:600;color:var(--ink);white-space:nowrap}
.ov-md :is(th,td).r{text-align:right}.ov-md :is(th,td).c{text-align:center}
.ov-at{padding:.05em .3em;border-radius:4px;background:color-mix(in srgb,var(--you) 10%,transparent);color:var(--you);font-weight:600}
.ov-tix{font-variant-numeric:tabular-nums;white-space:nowrap}
.ov-code{position:relative}
.ov-codeh{display:flex;align-items:center;justify-content:space-between;margin:-.35rem -.45rem .35rem 0;color:var(--w-dim);font:12px var(--sans);user-select:none}
.ov-codeh span{min-width:0;white-space:pre-wrap;overflow-wrap:anywhere}
.ov-cp{flex:none;height:26px;padding:0 8px;border:0;border-radius:5px;background:none;color:var(--w-dim);font:12px var(--sans);cursor:pointer}
.ov-cp:hover{color:var(--w-ink);background:color-mix(in srgb,var(--w-dim) 16%,transparent)}
.ov-pics{display:flex;flex-wrap:wrap;align-items:flex-start;gap:8px;margin:.55rem 0 .2rem}
.ov-pic{display:block;padding:0;border:1px solid var(--rule);border-radius:8px;overflow:hidden;background:var(--panel);cursor:zoom-in;max-width:min(100%,22rem);transition:border-color var(--q) var(--ease)}
.ov-pic:hover{border-color:var(--faint)}
.ov-pic img{display:block;max-width:100%}
.ov-file svg.ov-i{width:.95rem;height:.95rem}
/* a folded message fades out instead of being cut through a row */
.ov-md.ov-clamp{-webkit-mask:linear-gradient(black calc(100% - 3.2em),transparent);mask:linear-gradient(black calc(100% - 3.2em),transparent)}
.ov-md.ov-rich.ov-clamp{max-height:30em}
/* a picture at full size */
.ov-dlg{box-sizing:border-box;width:min(460px,calc(100vw - 32px));max-height:calc(100dvh - 32px);overflow:auto;padding:24px;border:1px solid var(--rule);border-radius:12px;background:var(--ground);color:var(--ink);box-shadow:var(--pop);font:15px/1.5 var(--sans)}
.ov-dlg::backdrop{background:rgba(15,18,22,.5)}
.ov-btns{display:flex;flex-wrap:wrap;gap:8px}
.ov-sec{background:var(--ground);color:var(--ink);border-color:var(--rule2)}.ov-sec:hover:not(:disabled){background:var(--panel)}
.ov-dlg h3{margin:0 0 8px;font-size:18px;font-weight:650}.ov-dlg p{margin:0 0 16px;color:var(--dim)}
.ov-btns.end{justify-content:flex-end}.ov-db .ov-btns{margin-top:12px}.ov-db .ov-btns+.ov-lead{margin:8px 0 0}
.ov-dlg.big{width:auto;max-width:calc(100vw - 32px);padding:12px}
.ov-dlg.big img{display:block;max-width:100%;max-height:calc(100dvh - 120px);border-radius:6px;margin:0 auto}
.ov-dlg.big .ov-btns{margin-top:10px;align-items:center;justify-content:space-between;color:var(--dim);font-size:13px}
@media (pointer:coarse){.ov-cp{min-height:44px;min-width:44px}}
@media (max-width:720px){.ov-tx.ov-md{font-size:16px}}
@media (prefers-reduced-motion:reduce){:is(.adir,.aqv) *{animation:none!important;transition:none!important}}`;

const CSS = BASE_CSS + `
.adir{display:grid;grid-template-columns:260px 1fr;gap:16px;align-items:start}
.adir-card{background:var(--s1,transparent);border:1px solid var(--line,currentColor);border-radius:12px;box-shadow:var(--shadow,none);min-width:0}
.adir-detail{position:sticky;top:80px;max-height:calc(100dvh - 96px);overflow:auto}
.adir-detail.full{display:flex;flex-direction:column;height:calc(100dvh - 96px);overflow:hidden}
.adir-list{padding:4px 0}
.adir-it{display:flex;align-items:center;gap:12px;padding:16px 20px;
  color:inherit;text-decoration:none}
.adir-it:hover{background:var(--s2,transparent)}
.adir-it:focus-visible{outline-offset:-2px}
.adir-it[aria-current=true]{background:color-mix(in srgb,var(--brand) 7%,var(--s1))}
.adir-it.grey{color:var(--t2,inherit)}.adir-grow{flex:1;min-width:0}.adir-nm{font-weight:600;overflow-wrap:anywhere}
.adir-meta,.adir-sub{font-size:13px;color:var(--t2,inherit)}
.adir-meta b{font-weight:600;color:var(--wait)}
.adir-detail.full > .ov{border-radius:inherit;overflow:hidden}
.adir-note{margin:0;padding:16px 20px;color:var(--t2,inherit)}
.adir-empty{padding:12px 14px;color:var(--t2,inherit)}
.adir-unsent{margin:0;font-size:13px}.adir-unsent:empty{display:none}
/* Hosted (data-fill, the dash's Agents tab): the host gives the directory exactly the space under its header, so the
   page never scrolls. Only the transcript and a long list scroll, and the card header and composer stay on
   screen. Standalone keeps the sticky card above. */
.adir[data-fill]{flex:1;min-height:0;grid-template-rows:minmax(0,1fr);align-items:stretch}
.adir[data-fill] .adir-listcard{align-self:start;max-height:100%;overflow:auto}
.adir[data-fill] .adir-detail{position:static;max-height:100%;min-height:0;height:auto}
.adir[data-fill] .adir-detail:not(.full){align-self:start;overflow:auto}
.adir[data-fill] .adir-detail.full{height:auto}
@media (max-width:820px){
  .adir{grid-template-columns:1fr}.adir.picked .adir-listcard{display:none}.adir:not(.picked) .adir-detail{display:none}
  .adir-detail{position:static;max-height:none;overflow:visible}
  .adir .ov-back{display:inline-flex}
}
/* Phones: the card goes edge to edge (the host drops its page padding), no radius and no side borders. */
@media (max-width:720px){
  .adir-detail.full{height:calc(100dvh - 80px - env(safe-area-inset-bottom))}
  .adir[data-fill]{gap:0}
  .adir[data-fill] .adir-card{border-radius:0;border-left:0;border-right:0;box-shadow:none}
}
/* One worker run: no list beside it, the ticket's title in the header, Run again in the live line. */
.adir.run{grid-template-columns:minmax(0,1fr)}.adir.run .ov-back{display:inline-flex}.adir.run .ov-attach{display:none}.adir.run .ov-box{padding-left:10px}
.adir.run .ov-idn{flex:0 1 auto}.adir.run .ov-nm{flex:none}
.ov-ti{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:.95rem;color:var(--ink)}
.ov-dt h3{margin:0;padding-left:8px;font:600 14px/32px var(--sans)}
.ov-rt{display:none;margin:0 0 8px;font:600 1.05rem/1.4 var(--serif)}.ov-rt.on{display:block}
.ov-again{display:flex;align-items:center;gap:8px;flex:none}.ov-again[hidden]{display:none}
.ov-pick{border-color:var(--rule2);color:var(--ink);font-size:.84rem}
.ov-pick::after{content:"";width:5px;height:5px;margin-top:-4px;border:solid var(--dim);border-width:0 1.5px 1.5px 0;transform:rotate(45deg)}
.ov-again .ad-menu{top:auto;bottom:calc(100% + 8px)}
.adir.run .ov-lin:has(.ov-again:not([hidden])){padding-top:10px;padding-bottom:10px}
.ov-cb.ov-yes{color:var(--bad);border-color:color-mix(in srgb,var(--bad) 45%,var(--rule2));background:color-mix(in srgb,var(--bad) 10%,var(--ground))}
@container ov (max-width:720px){.ov-ti{flex:1;font-size:.9rem;color:var(--dim)}.ov-rt{display:block}.adir.run .ov-idn{flex:1 1 0}}
@container ovcol (max-width:620px){
  .ov-lin:has(.ov-again:not([hidden])){flex-wrap:wrap}.ov-again{width:100%}.ov-again .ad-menu-w{flex:1}
  .ov-pick{width:100%;justify-content:space-between}.ov-again .ad-menu{left:0;right:auto}
}
`;


function ago(seconds) {
  const s = Math.floor(seconds);
  if (s < 60) return s + 's ago';
  if (s < 3600) return Math.floor(s / 60) + 'm ago';
  return Math.floor(s / 3600) + 'h ago';
}

// Durations per the copy rules: 38s, 1m 12s, 2m 05s, 1h 02m.
export function dur(ms) {
  const s = Math.max(0, Math.round(ms / 1000));
  const pad = (n) => String(n).padStart(2, '0');
  if (s < 60) return s + 's';
  if (s < 3600) return Math.floor(s / 60) + 'm ' + pad(s % 60) + 's';
  return Math.floor(s / 3600) + 'h ' + pad(Math.floor(s / 60) % 60) + 'm';
}

// A running clock as the mockup shows it ("thinking for 0:31"); an hour or more reads as dur().
export function mmss(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  return s < 3600 ? Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0') : dur(ms);
}

// A tool call's run time in its well: 0.3s, 27.4s, then dur() from a minute up.
export function secs(ms) {
  return ms < 60000 ? (Math.max(0, ms) / 1000).toFixed(1) + 's' : dur(ms);
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

// Line icons from the mockup, drawn with DOM calls (no markup strings).
const ICONS = {
  tool: [['path', {d: 'M9.8 2.6a3.4 3.4 0 0 0-3.9 4.6L2.7 10.4a1.5 1.5 0 0 0 0 2.1l.8.8a1.5 1.5 0 0 0 2.1 0l3.2-3.2a3.4 3.4 0 0 0 4.6-3.9l-2 2-2-.6-.6-2Z'}]],
  run: [['path', {d: 'm3 4.5 3.5 3.5L3 11.5M8 12h5'}]],
  look: [['circle', {cx: '7', cy: '7', r: '4.2'}], ['path', {d: 'M10.2 10.2 13.5 13.5'}]],
  edit: [['path', {d: 'M3 13h2.4l7.3-7.3-2.4-2.4L3 10.6Z'}]],
  think: [['path', {d: 'M8 2.2 9.3 6.7 13.8 8 9.3 9.3 8 13.8 6.7 9.3 2.2 8 6.7 6.7Z'}]],
  list: [['path', {d: 'm2.6 4.4 1.1 1.1 1.9-2M2.6 10.4l1.1 1.1 1.9-2M8.2 4.8h5.2M8.2 10.8h5.2'}]],
  web: [['circle', {cx: '8', cy: '8', r: '5.4'}], ['path', {d: 'M2.6 8h10.8M8 2.6c3.4 3.4 3.4 7.4 0 10.8M8 2.6c-3.4 3.4-3.4 7.4 0 10.8'}]],
  helper: [['circle', {cx: '8', cy: '5.4', r: '2.6'}], ['path', {d: 'M3 13.2c.5-2.6 2.4-4 5-4s4.5 1.4 5 4'}]],
  down: [['path', {d: 'm4.5 6.5 3.5 3.5 3.5-3.5'}]],
  event: [['circle', {cx: '8', cy: '8', r: '2'}]],
  wait: [['circle', {cx: '8', cy: '8', r: '5.6'}], ['path', {d: 'M8 4.9V8l2.1 1.5'}]],
  spin: [['path', {d: 'M8 2.4a5.6 5.6 0 1 1-5.6 5.6'}]],
  check: [['path', {d: 'M3.4 8.4l3 3 6.2-6.6'}]],
  alert: [['path', {d: 'M8 2.6 14 13.2H2ZM8 6.6v3M8 11.5v.1'}]],
  x: [['path', {d: 'm4 4 8 8M12 4l-8 8'}]],
  changes: [['path', {d: 'M8 2.5v7M4.5 6h7M4.5 13h7'}]],
  folder: [['path', {d: 'M2.5 3.5h4l1.5 1.5h5.5v7.5h-11ZM2.5 7h11'}]],
  search: [['circle', {cx: '7', cy: '7', r: '4.6'}], ['path', {d: 'M10.4 10.4 14 14'}]],
  attach: [['path', {d: 'M10.5 4.5 5.4 9.6a1.4 1.4 0 0 0 2 2l5.3-5.3a2.8 2.8 0 0 0-4-4L3.4 7.6a4.2 4.2 0 0 0 6 6l4.1-4.1'}]],
  // lucide radio-tower (24px grid): marks a message that arrived over a channel
  tower: [['path', {d: 'M4.9 16.1C1 12.2 1 5.8 4.9 1.9'}], ['path', {d: 'M7.8 4.7a6.14 6.14 0 0 0-.8 7.5'}], ['circle', {cx: '12', cy: '9', r: '2'}],
    ['path', {d: 'M16.2 4.8c2 2 2.26 5.11.8 7.47'}], ['path', {d: 'M19.1 1.9a9.96 9.96 0 0 1 0 14.1'}], ['path', {d: 'M9.5 18h5'}],
    ['path', {d: 'm8 22 4-11 4 11'}]],
};
function icon(name, cls = 'ov-i') {
  const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('class', cls); svg.setAttribute('viewBox', name === 'tower' ? '0 0 24 24' : '0 0 16 16'); svg.setAttribute('aria-hidden', 'true');
  for (const [tag, attrs] of ICONS[name]) {
    const n = document.createElementNS(ns, tag);
    for (const k of Object.keys(attrs)) n.setAttribute(k, attrs[k]);
    svg.append(n);
  }
  return svg;
}
function iconButton(cls, name, label) {
  const b = el('button', cls);
  b.type = 'button'; b.setAttribute('aria-label', label); b.title = label;
  b.append(icon(name));
  return b;
}

const kTok = (n) => n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1000 ? Math.round(n / 1000) + 'k' : String(n);
const num = (v) => typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : null;

function poller(ctx, render, error) {
  let stopped = false, timer;
  const controller = new AbortController();
  const base = (ctx.baseUrl || '').replace(/\/$/, '');
  const stop = () => { stopped = true; clearTimeout(timer); controller.abort(); };
  if (ctx.signal) ctx.signal.addEventListener('abort', stop);
  async function poll() {
    try {
      const response = await fetch(base + '/api/agents', {signal: controller.signal});
      if (!response.ok) throw new Error('Directory unavailable (' + response.status + ')');
      const data = await response.json();
      if (stopped) return;
      render(data.agents, Array.isArray(data.quick_replies) ? data.quick_replies : []);
      error.textContent = '';
    } catch (err) { if (!stopped) error.textContent = err.message; }
    finally { if (!stopped) timer = setTimeout(poll, 5000); }
  }
  poll();
  return stop;
}

// "name", "name/session" or "name/session/messageId"; the session part is URI-encoded on its own.
export function parseRoute(route) {
  const [name, session, id] = (route || '').split('/');
  let s = null;
  try { s = session ? decodeURIComponent(session) : null; } catch (e) { s = null; }
  return {name: name || null, session: s, id: /^\d+$/.test(id || '') ? id : null};
}

export function makeRoute(name, session, id) {
  return name + (session ? '/' + encodeURIComponent(session) + (id ? '/' + id : '') : '');
}

// A /cmd that outlasts the proxy's quick window answers 200 with the failure inside the body as {error, status}.
// Give the caller the real status back so its own error handling applies.
export function viewFetch(url, init = {}) {
  const post = (init.method || 'GET') === 'POST';
  const headers = new Headers(init.headers || {});
  if (post) headers.set('X-Broker-Action', '1');
  return fetch(url, {...init, headers, credentials: 'same-origin'}).then(async (r) => {
    if (!r.ok || !(r.headers.get('Content-Type') || '').startsWith('application/json')) return r;
    const text = await r.text();
    let status = r.status;
    try {
      const j = JSON.parse(text);
      if (j && typeof j === 'object' && j.error && j.status >= 400 && j.status <= 599) status = j.status;
    } catch (e) { /* not JSON after all: pass it through */ }
    return new Response(text, {status, headers: r.headers});
  });
}

// The state of a message sent from this page: [icon, tone, words]. m: {state, via, reason, interrupt, note}.
export function sentStatus(m, name) {
  const {state, via, reason} = m;
  if (state === 'not_delivered') {
    return ['alert', 'bad', !reason || /wake channel/.test(reason) ? 'Not delivered. ' + name + " can't be reached right now." : 'Not delivered: ' + reason];
  }
  if (state === 'dm_sent') return reason ? ['alert', 'warn', 'May have been sent'] : ['check', 'ok', 'Sent'];
  if (state === 'delivered') return ['check', 'ok', 'Read'];
  if (state === 'reply') return ['check', 'ok', 'Replied'];
  if (m.interrupt === 'asked') return ['spin', 'go', 'Stopping what ' + name + ' is doing…'];
  if (m.interrupt === 'done') return ['spin', 'go', 'Stopped. ' + name + ' is reading this now…'];
  const next = via === 'tool' ? 'the next tool call' : 'the end of this turn';
  if (m.interrupt === 'failed') return ['alert', 'warn', "Couldn't interrupt: " + (m.note || 'no reason given') + '. Still waiting for ' + next + '.'];
  // A reason on a sent message: the transport timed out, so nobody knows whether it went out.
  if (via === 'wake' || state === 'sent' || state === 'waking') return ['wait', '', reason ? 'May have been sent, not read yet' : 'Sent, not read yet'];
  return ['wait', '', 'Waiting for ' + next];
}

function statusLine(m, name) {
  const [shape, tone, words] = sentStatus(m, name), line = el('span', 'ov-st ' + tone);
  line.append(icon(shape), el('span', null, words));
  if (m.reason) line.title = m.reason;
  return line;
}

// An idle agent runs no hook. If its pane server takes messages, that server sends them, not the directory.
// With access rules every agent says in `may` what this reader can do with it. Without them the host has one answer for all.
const mayDo = (agent, what, canAct) => agent && agent.may ? agent.may.includes('agents.' + what) : !!canAct;
const mayCut = (agent) => !!agent.can_interrupt && mayDo(agent, 'stop', true);
const takesPane = (agent) => !!(agent && agent.pane_url && agent.pane_messages);
const viaPane = (agent) => takesPane(agent) && agent.status === 'idle';
const paneBase = (agent) => agent.pane_url + '/' + encodeURIComponent(agent.name) + '/';

export function steerHint(agent) {
  if (viaPane(agent)) return 'Goes out as a direct message, which wakes this agent.';
  return agent.status === 'idle' ? agent.wake ? 'Wakes this agent through its configured channel.'
    : agent.can_dm ? 'Sends as a DM to this agent\'s bot.'
    : agent.can_interrupt ? 'Starts a new turn that reads this.'
      : 'Not delivered: agent idle, no wake channel' : 'Arrives at the next tool call.';
}

// The composer's one button: Send, or Queue while an agent with an interrupt route works (the message waits here for the
// turn to end). An agent that reads messages at its next tool call (midTurn) keeps Send. Interrupt is on the message
// that waits, never in the box: there it was unclear what it would interrupt or send.
export function sendMode(working, canInterrupt, name, midTurn) {
  const force = !!(working && canInterrupt), split = force && !midTurn;
  return {split, force, label: split ? 'Queue' : 'Send',
    hint: split ? (name || 'The agent') + ' is busy. Queue waits for this turn to end.' : ''};
}

// A one-line "what it is doing" note split into the work and who it waits on, so the wait can stand out.
export function splitNow(text) {
  const s = String(text || '').replace(/\s+/g, ' ').trim();
  const m = /\b(?:waiting (?:on|for)|blocked (?:on|by))\b/i.exec(s);
  if (!m) return {doing: s, waiting: ''};
  const doing = s.slice(0, m.index).replace(/[\s,;:(-]+$/, '');
  const waiting = s.slice(m.index).replace(/[\s.)]+$/, '');
  return {doing: doing && !/[.!?]$/.test(doing) ? doing + '.' : doing, waiting: waiting[0].toUpperCase() + waiting.slice(1)};
}

// A model id as the dashboard shortens it (model_label in dash.py): claude-opus-5-5 -> opus 5.5.
export function shortModel(id) {
  const s = typeof id === 'string' ? id.trim().toLowerCase() : '';
  const m = /^(?:claude-)?(opus|sonnet|haiku|fable)-(\d+)(?:-(\d+))?(?:-\d{8})?$/.exec(s);
  if (m) return m[1] + ' ' + m[2] + (m[3] ? '.' + m[3] : '');
  return s.startsWith('local') || s.includes('vllm') ? 'local' : s.includes('deepseek') ? 'deepseek' : s.slice(0, 24);
}

// Directory presence plus the host's optional summary, in one shape for every view. Model and context come from the
// agent's own transcript when it has them, also when that says "not known right now" (after a clear or a compaction).
export function describe(agent, summary) {
  let s = summary && typeof summary === 'object' ? summary : {};
  const [state, label] = agent && agent.ask ? ['wait', 'Needs an answer'] : paneNeeds(agent) ? PANE_NEEDS
    : agent && agent.compacting != null ? ['run', 'Compacting'] : DIR_STATE[agent && agent.status] || ['off', 'Unknown'];
  if (needsYou(agent) && (s.state === 'run' || s.state === 'idle')) s = {...s, state: '', label: ''};
  const c = agent && agent.context && typeof agent.context === 'object' ? agent.context : null;
  return {state: STATES.has(s.state) ? s.state : state, label: typeof s.label === 'string' && s.label ? s.label : label,
    ...splitNow(typeof s.doing === 'string' ? s.doing : ''), model: shortModel(c && c.model) || (typeof s.model === 'string' ? s.model : ''),
    tokens: num(c ? c.used : s.context_tokens), limit: num(c && c.window) || num(s.context_limit), read: num(c && c.age),
    detail: typeof s.detail === 'string' && s.detail ? s.detail : agent ? KIND[agent.kind] || agent.kind : '',
    age: agent ? agent.age : null};
}

function chip(state, label) {
  return el('span', 'ad-st ' + (STATES.has(state) ? state : 'off'), label);
}

// A menu button and its popover. Items are {label, note, bad, disabled, run} buttons, {heading} labels, {text} notes
// or 'hr' / {hr: cls}; any item may carry a cls. Opening moves focus into the menu; Escape, a pick or a press
// outside closes it and returns focus to the button.
function popMenu(button, items) {
  const wrap = el('div', 'ad-menu-w'), menu = el('div', 'ad-menu');
  menu.setAttribute('role', 'menu'); menu.hidden = true;
  button.type = 'button';
  button.setAttribute('aria-haspopup', 'menu'); button.setAttribute('aria-expanded', 'false');
  // Items a layout hides (compact-only rows on a wide view) have no box and take no focus.
  const live = () => [...menu.querySelectorAll('button')].filter((b) => !b.hidden && !b.disabled && b.getClientRects().length);
  const outside = (e) => { if (!wrap.contains(e.target)) close(false); };
  function close(focus) {
    if (menu.hidden) return;
    menu.hidden = true; button.setAttribute('aria-expanded', 'false');
    document.removeEventListener('pointerdown', outside, true);
    if (focus) button.focus();
  }
  function open() {
    menu.hidden = false; button.setAttribute('aria-expanded', 'true');
    document.addEventListener('pointerdown', outside, true);
    const first = live()[0];
    if (first) first.focus();
  }
  button.addEventListener('click', () => { if (menu.hidden) open(); else close(true); });
  wrap.addEventListener('keydown', (e) => {
    if (menu.hidden) return;
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(true); return; }
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    e.preventDefault();
    const all = live(), i = all.indexOf(document.activeElement);
    if (all.length) all[(i + (e.key === 'ArrowDown' ? 1 : all.length - 1)) % all.length].focus();
  });
  let painted = '', picks = [];
  const set = (list) => {
    picks = list;
    // Menus are set again on every poll. An unchanged one stays, and a changed one keeps the keyboard's place.
    const key = JSON.stringify(list);
    if (key === painted) return;
    painted = key;
    const at = [...menu.children].indexOf(document.activeElement);
    menu.replaceChildren(...list.map((it, i) => {
      if (it === 'hr' || it.hr) return el('hr', typeof it.hr === 'string' ? it.hr : null);
      if (it.heading) return el('div', 'ad-lbl' + (it.cls ? ' ' + it.cls : ''), it.heading);
      if (it.text != null) return el('p', 'ad-note' + (it.cls ? ' ' + it.cls : ''), it.text);
      const b = el('button', [it.bad ? 'bad' : '', it.cls || ''].join(' ').trim() || null, it.label);
      b.type = 'button'; b.setAttribute('role', 'menuitem');
      if (it.note) b.append(el('span', null, it.note));
      b.onclick = () => { close(true); picks[i].run(); };
      if (it.hidden) b.hidden = true;
      if (it.disabled) b.disabled = true;
      return b;
    }));
    wrap.hidden = !list.some((it) => it !== 'hr' && !it.hr && !it.heading && !it.hidden);
    if (wrap.hidden) close(false);
    else if (at >= 0) (live().find((b) => b === menu.children[at]) || live()[0] || button).focus();
  };
  set(items || []);
  wrap.append(button, menu);
  return {wrap, set, close};
}

// What is typed and queued for one agent, kept for this browser tab, so a reload or a look at another agent loses
// nothing. Queued items are written one by one: a composer the reader left may still be finishing a send.
const PICTURES = 4;     // with one message, as many as the directory takes (viewer/pictures.py)
let sugs = 0;
const SENT_KEPT = 32;   // as many as the directory reports on
export function composeStore(name) {
  const key = 'agentdir.compose.' + name;
  const read = () => {
    let v = null;
    try { v = JSON.parse(sessionStorage.getItem(key)); } catch (e) { v = null; }
    const queue = v && Array.isArray(v.queue) ? v.queue : [];
    return {draft: v && typeof v.draft === 'string' ? v.draft : '',
      queue: queue.filter((q) => q && typeof q.id === 'string' && typeof q.text === 'string'),
      sent: (v && Array.isArray(v.sent) ? v.sent : []).filter((m) => m && typeof m.id === 'string' && typeof m.text === 'string')};
  };
  const write = (v) => {
    try {
      if (v.draft || v.queue.length || v.sent.length) sessionStorage.setItem(key, JSON.stringify(v)); else sessionStorage.removeItem(key);
    } catch (e) { /* storage full or blocked: the page still holds it */ }
  };
  return {key, read,
    draft(text) { write({...read(), draft: text}); },
    add(id, text) { const v = read(); write({...v, queue: [...v.queue, {id, text}]}); },
    drop(id) { const v = read(); write({...v, queue: v.queue.filter((q) => q.id !== id)}); },
    // Messages the directory has: it reports their state by id, but never their text.
    sent(list) { write({...read(), sent: list.slice(-SENT_KEPT)}); }};
}
// Sends on their way, by queue item id or (the typed text) store key: a composer opened meanwhile waits for the answer
// instead of offering the same text again.
const onTheWay = new Map();
function track(key, going) {
  onTheWay.set(key, going);
  return going.finally(() => { if (onTheWay.get(key) === going) onTheWay.delete(key); });
}

// One composer for the detail page and the quick view, laid out as the mockup's: attach, the text box, then Send
// or Queue, and the queued messages above. send(text) resolves to a receipt (tracked until delivered), true (sent,
// nothing to track) or throws. interrupt(text) stops the current turn and sends; stop() only stops. Queue holds the
// message here, with Interrupt and Remove, and sends it when the turn ends.
function composer(opts) {
  const form = el('form', 'ov-compose'), cin = el('div', 'ov-cin'), queue = el('ul', 'ov-queue'), qr = el('div', 'ov-qr');
  const box = el('div', 'ov-box'), input = el('textarea', 'ov-msg'), acts = el('div', 'ov-acts');
  const attach = iconButton('ov-attach', 'attach', 'Attach images');
  const send = el('button', 'ov-cb ov-send', 'Send'), hint = el('p', 'ov-cnotes');
  const moreBtn = el('button', 'ov-cb ov-cmore', '···');
  moreBtn.setAttribute('aria-label', 'More send options'); moreBtn.title = 'More send options';
  const more = popMenu(moreBtn, []);
  const boxw = el('div', 'ov-boxw'), sug = el('div', 'ov-sug'), ups = el('div', 'ov-ups'), file = el('input');
  let files = [], hits = [], at = 0, lists = null, asking = false;
  file.type = 'file'; file.accept = 'image/*'; file.multiple = true; file.hidden = true; file.tabIndex = -1;
  attach.title = opts.attach ? 'Attach pictures, or paste them' : 'This agent does not take pictures from here';
  attach.onclick = () => file.click();
  function addFiles(all) {
    const pictures = [...all].filter((f) => /^image\//.test(f.type));
    why = pictures.length < all.length ? 'Only pictures can be attached.'
      : files.length + pictures.length > PICTURES ? 'At most ' + PICTURES + ' pictures go with one message.' : '';
    files = [...files, ...pictures.map((f) => ({name: f.name || 'picture.png', url: URL.createObjectURL(f), file: f}))].slice(0, PICTURES);
    paintFiles(); paint();
  }
  file.onchange = () => { addFiles(file.files); file.value = ''; input.focus(); };
  function paintFiles() {
    ups.hidden = !files.length;
    ups.replaceChildren(...files.map((f) => {
      const one = el('span', 'ov-up'), img = el('img'), off = iconButton('ov-hb', 'x', 'Remove ' + f.name);
      img.src = f.url; img.alt = ''; off.disabled = busy;
      off.onclick = () => { files = files.filter((x) => x !== f); URL.revokeObjectURL(f.url); paintFiles(); input.focus(); };
      one.append(img, el('span', 'ov-upn', f.name), off);
      return one;
    }));
  }
  // "/" at the start completes the agent's skills, "@" the files where it works. Its own client reads them once
  // somebody is here to type, so the first answer can take a few seconds.
  sug.id = 'ov-sug' + ++sugs; sug.hidden = true; sug.setAttribute('role', 'listbox'); sug.setAttribute('aria-label', 'Suggestions');
  async function look(tries = 8) {
    if (!opts.lists || asking || (lists && Date.now() - lists.at < 30000)) return;
    asking = true;
    try {
      while (tries-- && !(opts.signal && opts.signal.aborted)) {
        const got = await opts.lists();
        if (got.ready || !lists) lists = {...got, at: got.ready ? Date.now() : 0};
        if (!sug.hidden) suggest();
        if (got.ready) break;
        await new Promise((done) => setTimeout(done, 1500));
      }
    } catch (err) { /* the box works without them */ }
    asking = false;
    if (!sug.hidden) suggest();
  }
  function suggest() {
    const head = input.value.slice(0, input.selectionStart), m = opts.lists && (/^(\/)([\w:.-]*)$/.exec(head) || /(?:^|\s)(@)([\w./-]*)$/.exec(head));
    const want = m ? m[2].toLowerCase() : '';
    const all = !m || !lists ? [] : m[1] === '/' ? lists.commands.map((c) => ({name: '/' + c.name, note: c.note})) : lists.files.map((f) => ({name: '@' + f, note: ''}));
    const rank = (h) => { const n = h.name.slice(1).toLowerCase(), i = n.indexOf(want); return i < 0 ? -1 : i === 0 || n.slice(n.lastIndexOf('/') + 1).startsWith(want) ? 0 : 1; };
    hits = [0, 1].flatMap((r) => all.filter((h) => rank(h) === r)).slice(0, 8);
    const wait = m && !all.length && asking;
    at = Math.min(at, Math.max(0, hits.length - 1)); sug.hidden = !hits.length && !wait;
    sug.replaceChildren(...(wait ? [el('p', null, m[1] === '/' ? 'Getting its skills…' : 'Getting its files…')] : hits.map((h, i) => {
      const b = el('button'); b.type = 'button'; b.id = sug.id + '-' + i; b.setAttribute('role', 'option'); b.setAttribute('aria-selected', String(i === at)); b.tabIndex = -1;
      b.append(el('b', null, h.name)); if (h.note) b.append(el('span', null, h.note)); b.title = h.note || h.name;
      b.onpointerdown = (e) => e.preventDefault();   // the text box keeps the focus
      b.onclick = () => take(i);
      return b;
    })));
    const on = hits.length && sug.children[at];
    if (on) { input.setAttribute('aria-activedescendant', on.id); on.scrollIntoView({block: 'nearest'}); } else input.removeAttribute('aria-activedescendant');
  }
  function closeSuggest() { sug.hidden = true; hits = []; at = 0; input.removeAttribute('aria-activedescendant'); }
  function take(i) {
    const end = input.selectionStart, head = input.value.slice(0, end).replace(/[/@][\w:./-]*$/, '') + hits[i].name + ' ';
    input.value = head + input.value.slice(end); input.setSelectionRange(head.length, head.length); input.focus();
    store.draft(input.value); closeSuggest(); grow();
  }
  input.rows = 1; input.maxLength = opts.max || 4000;
  const long = 'Message ' + opts.name + (opts.slash ? ', or / for commands' : opts.lists ? ', / for skills, @ for files' : '');
  const phone = typeof matchMedia === 'function' ? matchMedia('(max-width:720px)') : null;
  // Phones get a placeholder short enough for one line beside the buttons.
  const placeholder = () => { input.placeholder = phone && phone.matches ? 'Message ' + opts.name : long; };
  placeholder();
  if (phone && phone.addEventListener) phone.addEventListener('change', placeholder, opts.signal ? {signal: opts.signal} : undefined);
  input.setAttribute('aria-label', 'Message ' + opts.name);
  input.setAttribute('enterkeyhint', 'send');
  send.type = 'submit';
  acts.append(send, more.wrap);
  box.append(attach, input, acts);
  qr.setAttribute('role', 'group'); qr.setAttribute('aria-label', 'Quick replies');
  queue.setAttribute('aria-label', 'Queued messages'); queue.setAttribute('aria-live', 'polite');
  hint.setAttribute('role', 'status');
  if (opts.lists) { input.setAttribute('aria-controls', sug.id); input.setAttribute('aria-autocomplete', 'list'); }
  boxw.append(sug, box); ups.hidden = true;
  cin.append(queue, qr, ups, boxw, hint, file);
  form.append(cin);
  let busy = false, canSend = false, replies = [], why = '', working = false, list = [];
  const mine = new Map();   // id -> {text, state, li}
  const held = [];          // {id, text, li, ...}: queued here until the turn ends
  const store = composeStore(opts.key || opts.name);
  function paint() {
    for (const b of [input, send, ...qr.children]) b.disabled = !canSend || busy;
    attach.disabled = !opts.attach || !canSend || busy;
    for (const b of ups.querySelectorAll('button')) b.disabled = busy;
    const mode = sendMode(working && canSend, !!opts.interrupt, opts.name, opts.midTurn);
    for (const item of held) { item.now.hidden = !mode.force || item.failed || item.remove.disabled; item.now.disabled = busy; }
    send.textContent = mode.label;
    send.title = mode.split ? opts.name + ' is busy: this waits in the queue and goes when the turn ends (Enter)'
      : 'Send (Enter). Shift+Enter for a new line';
    more.set(!list.length ? [] : [{heading: 'Quick replies'},
      ...list.map((r) => ({label: r.label, disabled: !canSend || busy, run: () => submit(r.text)}))]);
    hint.textContent = why || mode.hint || opts.hint || 'Enter sends. Shift+Enter for a new line.';
    hint.classList.toggle('ov-err', !!why);
  }
  // The box starts one control tall (--ctl) and grows with its content up to its max-height.
  function grow() {
    input.style.height = '';
    if (input.scrollHeight > input.clientHeight) input.style.height = (input.scrollHeight + input.offsetHeight - input.clientHeight) + 'px';
  }
  // A message that waits for the next tool call can be pushed through while the agent works.
  const urgent = (rec) => !!(opts.now && canSend && working && rec.state === 'queued' && rec.via !== 'wake' && rec.interrupt !== 'asked' && rec.interrupt !== 'done');
  // A row keeps the id it was first painted with; a message sent again has a new one.
  const byRow = (row) => [...mine].find(([id, rec]) => (rec.row || id) === row) || [];
  async function doNow(row) {
    const [id, rec] = byRow(row);
    if (!rec || !urgent(rec)) return;
    Object.assign(rec, {interrupt: 'asked', note: ''}); receipt(id, rec);
    try { await opts.now(id); }
    catch (err) { if (rec.state === 'queued') { Object.assign(rec, {interrupt: 'failed', note: err.message}); receipt(id, rec); } }
  }
  // Not delivered: the same row goes out again, by whichever way reaches the agent now.
  // After a reload the page no longer has the pictures, so what is left cannot go out again.
  const failed = (rec) => canSend && rec.state === 'not_delivered' && (rec.files || []).every((f) => f.file);
  async function doRetry(row) {
    const [id, rec] = byRow(row);
    if (!rec || !failed(rec) || busy) return;
    await submit(rec.text, async (text, pictures) => {
      const sent = await opts.send(text, pictures);
      mine.delete(id);
      return sent;
    }, {row, li: rec.li}, rec.files);
  }
  function receipt(id, rec) {
    const sink = opts.sink && opts.sink(), row = rec.row || id;
    rec.urgent = urgent(rec); rec.retry = failed(rec);
    if (sink) sink({type: 'broker', subtype: 'web_message', id: row, state: rec.state, via: rec.via || 'tool',
      reason: rec.reason, interrupt: rec.interrupt, note: rec.note, urgent: rec.urgent, retry: rec.retry, text: rec.text, timestamp: rec.at,
      files: rec.files.map((f, i) => ({name: f.name, url: f.url, ref: 'sent/' + id + '-' + (i + 1)}))});
    if (rec.li) {
      const words = el('div', 'ov-sm');
      words.append(el('span', 'ov-qt', rec.text), statusLine({...rec, via: rec.via || 'tool'}, opts.name || 'the agent'));
      rec.li.replaceChildren(words);
      if (rec.urgent) rec.li.append(nowButton(() => doNow(row)));
      if (rec.retry) rec.li.append(retryButton(() => doRetry(row)));
    }
  }
  // The buttons on waiting messages come and go with the agent's turn.
  function offers() { for (const [id, rec] of mine) if (!!rec.urgent !== urgent(rec) || !!rec.retry !== failed(rec)) receipt(id, rec); }
  async function submit(text, via, again, pictures = []) {
    if (!canSend || busy || !(text.trim() || pictures.length)) return false;
    busy = true; why = ''; paint();
    try {
      const result = await (via || opts.send)(text, pictures);
      const id = typeof result === 'string' ? result : result && result.id;
      if (typeof id === 'string') {
        const rec = {text, files: pictures, state: 'queued', li: null, at: new Date().toISOString(), ...(typeof result === 'object' ? result : {}), ...again};
        mine.set(id, rec);
        keepSent();
        const sink = opts.sink && opts.sink();
        if (!sink && !rec.li) {
          rec.li = el('li');
          queue.append(rec.li);
          while (queue.children.length > 3 + held.length) queue.firstChild.remove();
        }
        receipt(id, rec);
      }
      return true;
    } catch (err) { why = 'Could not send: ' + err.message; return false; }
    finally { busy = false; paint(); }
  }
  // The pane server's receipts stay out: nobody reports on them, and the agent's copy is in the transcript.
  function keepSent() {
    store.sent([...mine].filter(([id]) => !id.startsWith('pane-')).map(([id, rec]) => ({id, row: rec.row, text: rec.text, at: rec.at, files: (rec.files || []).map((f) => ({name: f.name}))})));
  }
  // After a reload: what this tab sent before, as far as the directory still knows it. Needs the transcript to paint in.
  function recall(states) {
    const known = new Map((states || []).map((m) => [m.id, m]));
    for (const {id, row, text, at, files: had} of store.read().sent) {
      if (mine.has(id) || !known.has(id)) continue;
      const m = known.get(id), rec = {li: null, ...m, row, text, at, files: Array.isArray(had) ? had : [], state: m.state === 'pending' ? 'queued' : m.state};
      mine.set(id, rec); receipt(id, rec);
    }
  }
  function hold(text, id) {
    const li = el('li'), state = el('span', 'ov-qs', 'Queued'), remove = el('button', 'ov-hb', 'Remove');
    const again = el('button', 'ov-hb', 'Send again'), now = el('button', 'ov-hb', 'Interrupt');
    now.type = again.type = remove.type = 'button'; again.hidden = true; remove.setAttribute('aria-label', 'Remove from the queue');
    now.title = 'End the current turn and send this message now';
    li.append(el('span', 'ov-qt', text), state, now, again, remove);
    const item = {id: id || Date.now().toString(36) + Math.random().toString(36).slice(2), text, li, state, now, again, remove, failed: false};
    remove.onclick = () => { unhold(item); input.focus(); flush(); };
    again.onclick = () => { item.failed = false; again.hidden = true; state.textContent = 'Queued'; input.focus(); paint(); flush(); };
    now.onclick = async () => { if (await deliver(item, opts.interrupt)) input.focus(); };
    held.push(item); queue.append(li); paint();
    if (!id) store.add(item.id, text);
    return item;
  }
  function unhold(item) {
    const i = held.indexOf(item);
    if (i >= 0) held.splice(i, 1);
    item.li.remove(); store.drop(item.id);
  }
  function sending(item) { item.state.textContent = 'Sending'; item.remove.disabled = true; }
  function unsent(item) {
    item.state.textContent = 'Not sent'; item.failed = true;
    item.again.hidden = item.remove.disabled = false; paint();
  }
  async function deliver(item, via) {
    if (busy) return false;
    sending(item);
    if (!(await track(item.id, submit(item.text, via)))) { unsent(item); return false; }
    unhold(item);
    return true;
  }
  // The turn ended: send what was queued, oldest first. A failure stays in the list and holds the rest until somebody
  // decides: a message whose answer got lost may have arrived, so it is never sent again by itself. A composer that
  // left the page stops: the next one for this agent has its queue.
  async function flush() {
    while (held.length && !working && canSend && !held[0].failed && form.isConnected) {
      if (busy) { setTimeout(flush, 500); return; }
      if (!(await deliver(held[0]))) return;
    }
  }
  // Sent: empty the box and the store, unless they hold another text by now.
  function sentDraft(text) {
    if (input.value === text) { input.value = ''; grow(); }
    if (store.read().draft === text) store.draft('');
  }
  async function submitDraft() {
    const text = input.value, pictures = files;
    if (await track(store.key, submit(text, null, null, pictures))) {
      files = files.filter((f) => !pictures.includes(f)); paintFiles();
      sentDraft(text);
    }
    input.focus();   // it was disabled meanwhile, also when the send failed
  }
  // What an earlier page left here comes back unsent: the turn it waited for may be long over, so somebody decides.
  function restore() {
    const saved = store.read(), going = onTheWay.get(store.key);
    input.value = saved.draft;
    if (saved.draft) setTimeout(grow);   // once the form is on the page and has a size
    if (saved.draft && going) going.then((ok) => { if (ok) sentDraft(saved.draft); });
    for (const q of saved.queue) {
      const item = hold(q.text, q.id), sent = onTheWay.get(q.id);
      unsent(item);
      if (!sent) continue;
      item.again.hidden = true; sending(item);
      sent.then((ok) => { if (ok) { unhold(item); flush(); } else unsent(item); });
    }
  }
  function notStopped(reason) { why = 'Could not stop: ' + reason; paint(); }
  async function doStop() {
    if (!opts.stop || busy) return false;
    busy = true; why = ''; paint();
    try { await opts.stop(); return true; } catch (err) { notStopped(err.message); return false; }
    finally { busy = false; paint(); }
  }
  async function sendNow() {
    if (!canSend || busy || !(input.value.trim() || files.length)) return;
    if (sendMode(working && canSend, !!opts.interrupt, opts.name, opts.midTurn).split) { hold(input.value); sentDraft(input.value); input.focus(); return; }
    await submitDraft();
  }
  form.onsubmit = (e) => { e.preventDefault(); sendNow(); };
  input.addEventListener('focus', () => look());
  input.addEventListener('blur', closeSuggest);
  input.addEventListener('paste', (e) => {
    const pasted = e.clipboardData ? e.clipboardData.files : [];
    if (!opts.attach || !canSend || busy || !pasted.length || e.clipboardData.getData('text/plain')) return;   // text from an office program brings a picture of itself
    e.preventDefault(); addFiles(pasted);
  });
  input.addEventListener('input', () => { look(); suggest(); grow(); store.draft(input.value); if (canSend && why) { why = ''; paint(); } });
  input.addEventListener('keydown', (e) => {
    if (!sug.hidden && !e.isComposing) {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeSuggest(); return; }
      if (hits.length && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) { e.preventDefault(); at = (at + (e.key === 'ArrowDown' ? 1 : hits.length - 1)) % hits.length; suggest(); return; }
      if (hits.length && (e.key === 'Tab' || e.key === 'Enter') && !e.shiftKey) { e.preventDefault(); take(at); return; }
    }
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && !matchMedia('(pointer:coarse)').matches) {
      e.preventDefault(); form.requestSubmit();
    }
  });
  // The host leaves the agent on Escape, which would put away what is typed or queued here.
  form.addEventListener('keydown', (e) => { if (e.key === 'Escape' && (input.value || held.length || files.length)) e.stopPropagation(); });
  restore();
  paint();
  return {form,
    // Puts text at the end of what is typed, for somebody who goes on typing.
    insert(text) { input.value = input.value.trim() ? input.value.replace(/\s*$/, ' ') + text : text; store.draft(input.value); grow(); input.focus(); },
    // ok: may send now; reason: shown when it may not; list: quick replies; states: the agent's steer_messages.
    update(ok, reason, quick, states, deliveryHint) {
      why = !ok ? reason || '' : canSend ? why : '';   // allowed again: the old reason goes
      canSend = !!ok;
      if (deliveryHint !== undefined) opts.hint = deliveryHint;
      list = quick || [];
      const labels = list.map((r) => r.label + '\n' + r.text).join('\n\n');
      if (labels !== replies) {
        replies = labels;
        qr.replaceChildren(...list.map((r) => {
          const b = el('button', null, r.label); b.type = 'button'; b.title = r.text;
          b.onclick = () => submit(r.text);
          return b;
        }));
      }
      qr.hidden = !qr.children.length;
      for (const m of states || []) {
        const rec = mine.get(m.id);
        const state = m.state === 'pending' ? 'queued' : m.state;
        // A poll from before an interrupt says nothing about it, nor does the directory about one it refused.
        const cut = m.interrupt ? {interrupt: m.interrupt, note: m.note || ''} : {interrupt: rec && rec.interrupt, note: rec && rec.note};
        if (!rec || rec.state === 'delivered' || (rec.state === state && rec.interrupt === cut.interrupt && rec.note === cut.note)) continue;
        Object.assign(rec, m, cut, {state});
        receipt(m.id, rec);
      }
      offers();
      paint();
      if (!working) flush();
    },
    // The agent is mid-turn: Send may become Queue, and what waits offers Interrupt. When the turn ends the queue goes out.
    working(flag) {
      if (working === !!flag) return;
      working = !!flag; paint(); offers();
      if (!working) flush();
    },
    now: doNow, retry: doRetry, recall, stop: doStop, notStopped,
  };
}

let paneSent = 0;
let paneLeft = null;   // settles when the pane left last has no keys on their way
let paneNote = null;   // shows a line in the tab as it is mounted now: the host mounts it again on every route change
const JSON_POST = {'Content-Type': 'application/json', 'X-Broker-Action': '1'};
// The pane servers that want a pass from the broker. Each says so once, when it is asked without one.
const wantsPass = new Set();
// A pass for one agent, or '' when the broker gives none. Then the pane server refuses, and its answer is what counts.
async function panePass(name, signal) {
  const r = await fetch('/access/pane-pass', {method: 'POST', credentials: 'same-origin', redirect: 'manual', cache: 'no-store', signal,
    headers: JSON_POST, body: JSON.stringify({agent: name})});
  if (r.status >= 500) throw new Error('HTTP ' + r.status);
  const data = await r.json().catch(() => ({}));
  // A 401 is also what somebody gets who is signed in and has no rule any more. The broker says which of the two it is.
  if (r.status === 401 && data.error && data.error !== 'not signed in') throw Object.assign(new Error(data.error), {denied: true});
  if (r.type === 'opaqueredirect' || r.status === 401) throw Object.assign(new Error('your sign-in ran out, reload the page'), {signin: true});
  return r.ok && data.pass || '';
}
// A request to an agent's pane server, as [response, the pass it went with]. A refusal for want of a pass did nothing yet,
// so that request goes out a second time.
async function paneFetch(agent, route, init) {
  for (;;) {
    const asked = wantsPass.has(agent.pane_url), pass = asked ? await panePass(agent.name, init.signal) : '';
    const r = await fetch(paneBase(agent) + route, {...init, credentials: 'same-origin', redirect: 'manual',
      headers: {...init.headers, ...(pass && {'X-Pane-Pass': pass})}});
    if (asked || r.status !== 403 || !(await r.clone().json().catch(() => ({}))).pass) return [r, pass];
    wantsPass.add(agent.pane_url);
  }
}
async function paneMessage(agent, text) {
  const [r] = await paneFetch(agent, 'message', {method: 'POST', headers: JSON_POST, body: JSON.stringify({text})});
  if (r.type === 'opaqueredirect') throw new Error('your sign-in ran out, reload the page');
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || 'HTTP ' + r.status);
  return {id: 'pane-' + Date.now() + '-' + ++paneSent, state: 'dm_sent', via: 'dm'};
}

// current() is the agent as last polled: whether it is idle decides the way the message goes. That can be seconds old, so
// the directory answers "idle" when the turn has ended since, and the message goes the other way. No send or stop is tied to
// the page: leaving halfway through an interrupt would stop the turn and lose the message.
function steerSend(base, name, current) {
  return async (text, pictures = []) => {
    // The pane server sends text only: pictures always go through the directory, which starts a turn for them.
    const agent = current(), or_pane = takesPane(agent) && !pictures.length;
    if (or_pane && viaPane(agent)) return paneMessage(agent, text);
    const ids = [];
    for (const f of pictures) ids.push((await agentPost(base, name, 'picture', {data: await pictureData(f.file)})).id);
    const data = await agentPost(base, name, 'steer', {text, ...(or_pane && {or_pane}), ...(ids.length && {pictures: ids})});
    if (data.state === 'idle') return paneMessage(agent, text);
    return {...data, state: data.state === 'pending' ? 'queued' : data.state};
  };
}

// The composer's options for an agent that reads messages at its next tool call. Its client may also know how to end
// the turn it is in (can_interrupt): then a message that waits can go right away.
function steerOpts(base, name, current) {
  const agent = current(), opts = {send: steerSend(base, name, current), hint: steerHint(agent), midTurn: true, attach: !!agent.can_attach};
  if (agent.can_list) opts.lists = async () => {
    const response = await viewFetch(base + 'api/agents/' + encodeURIComponent(name) + '/lists');
    if (!response.ok) throw new Error('HTTP ' + response.status);
    return response.json();
  };
  if (agent.can_stop) opts.stop = () => agentPost(base, name, 'stop', {});
  if (!mayCut(agent)) return opts;
  return {...opts, now: (id) => agentPost(base, name, 'interrupt', {id})};
}
// What this page asks of an agent besides taking a message.
async function agentPost(base, name, what, body) {
  const response = await viewFetch(base + 'api/agents/' + encodeURIComponent(name) + '/' + what, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || 'HTTP ' + response.status);
  return data;
}

// A picture as base64, small enough for one request through the broker: as it is, else redrawn with its longest side
// at what models look at anyway. Also turns a type the agent cannot open into one it can.
const PICTURE_BYTES = 700 * 1024, PICTURE_SIDES = [2000, 1400, 900];
async function pictureData(file) {
  let blob = file;
  if (file.size > PICTURE_BYTES || !/^image\/(png|jpeg|gif|webp)$/.test(file.type)) {
    const url = URL.createObjectURL(file), img = new Image();
    try {
      img.src = url;
      await img.decode().catch(() => { throw new Error(file.name + ' cannot be opened as a picture'); });
      blob = null;
      for (const side of PICTURE_SIDES) {
        const scale = Math.min(1, side / Math.max(img.naturalWidth, img.naturalHeight)), canvas = el('canvas'), ink = canvas.getContext('2d');
        canvas.width = Math.max(1, Math.round(img.naturalWidth * scale)); canvas.height = Math.max(1, Math.round(img.naturalHeight * scale));
        ink.fillStyle = '#fff'; ink.fillRect(0, 0, canvas.width, canvas.height);   // JPEG has no transparency
        ink.drawImage(img, 0, 0, canvas.width, canvas.height);
        const drawn = await new Promise((done) => canvas.toBlob(done, 'image/jpeg', .88));
        if (drawn && drawn.size <= PICTURE_BYTES) { blob = drawn; break; }
      }
      if (!blob) throw new Error(file.name + ' is too large');
    } finally { URL.revokeObjectURL(url); }
  }
  return new Promise((done, fail) => {
    const reader = new FileReader();
    reader.onload = () => done(String(reader.result).split(',')[1] || ''); reader.onerror = () => fail(new Error(file.name + ' cannot be read'));
    reader.readAsDataURL(blob);
  });
}
// Where the page gets a picture of an agent's transcript, or null while its client cannot bring one.
const pictureFrom = (base, name, current) => (ref) => (current() || {}).can_show
  ? base + 'api/agents/' + encodeURIComponent(name) + '/picture?of=' + encodeURIComponent(ref) : null;
// Whether its last call may still run. An idle or offline agent left it without a result.
const maybeBusy = (agent) => !!agent && !/^(idle|grey)$/.test(agent.status);
const interruptible = (agent) => mayCut(agent) && agent.status === 'busy';

function nowButton(run) {
  const b = el('button', 'ov-do ov-now', 'Interrupt');
  b.type = 'button'; b.title = 'End the current turn and deliver this message now';
  b.onclick = run;
  return b;
}

function retryButton(run) {
  const b = el('button', 'ov-do', 'Retry');
  b.type = 'button'; b.title = 'Send this message again';
  b.onclick = run;
  return b;
}

// The sidecar's say / stop routes for one session. Interrupt is stop, then say.
export function viewActions(api, session) {
  async function post(route, body, to = session()) {
    const r = await viewFetch(api + route, {method: 'POST',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify({session: to, ...body})});
    let j = {}; try { j = await r.json(); } catch (e) { j = {}; }
    if (!r.ok) throw new Error(j.error || 'HTTP ' + r.status);
    return true;
  }
  return {say: (message) => post('say', {message}), stop: () => post('stop', {}),
    interrupt: async (message) => {
      const to = session();   // the page may show another session by the time the turn has stopped
      await post('stop', {}, to);
      return post('say', {message}, to);
    }};
}

const READ_ONLY = (agent) => agent.may ? 'Read-only: you may not send messages to ' + agent.name + '.'
  : 'Read-only: sending needs the broker actions permission.';
const NOT_READ = (name) => 'You can see that ' + name + ' is there, but not read it.';
const NO_MESSAGES = (name) => name + ' does not accept messages from here.';

// ---- transcript items. Everything below turns a sidecar row or a tail record into
// {kind: user|agent|step, key, who, text, verb, code, ts} and groups consecutive steps into one turn tally.

function callInput(c) {
  let v = c.args != null ? c.args : c.arguments != null ? c.arguments : c.input != null ? c.input
    : c.function && c.function.arguments;
  if (typeof v === 'string') { try { v = JSON.parse(v); } catch (e) { v = {}; } }
  return v && typeof v === 'object' ? v : {};
}
const callName = (c) => String((c && (c.name || (c.function && c.function.name))) || 'tool');
const text0 = (v) => typeof v === 'string' && v.trim() ? v.trim() : '';

// One hermes row as items: reasoning and tool calls become steps, content a reply. Tool results give none here
// (attachResults joins them to their calls). source is where a message came from (zulip, web), when the row says.
export function rowItems(row, agentName) {
  if (!row || typeof row !== 'object') return [];
  const ts = Number.isFinite(row.ts) ? row.ts * 1000 : null, key = 'r' + row.id;
  const images = Array.isArray(row.images) ? row.images.length : 0;
  const source = text0(row.source) || text0(row.channel) || text0(row.platform);
  if (row.role === 'user') {
    if (typeof row.content === 'string' && /<channel\s/.test(row.content)) {
      const got = channelItems(row.content, ts, key);
      if (got.length) return got;
    }
    const text = row.content || (images ? '[image]' : '');
    return text ? [{kind: 'user', key, id: row.id, who: String(row.sender || 'you'), text: String(text), ts, source}] : [];
  }
  if (row.role !== 'assistant') return [];
  const out = [];
  if (row.reasoning) out.push({kind: 'step', key: key + 't', verb: 'Thought', text: String(row.reasoning), ts});
  if (row.content) out.push({kind: 'agent', key, id: row.id, who: agentName || 'agent', text: String(row.content), ts, source});
  (Array.isArray(row.tool_calls) ? row.tool_calls : []).forEach((c, i) => {
    if (!c) return;
    const name = callName(c), input = callInput(c);
    const [verb, code] = toolLine(name, input);
    out.push({kind: 'step', key: key + 'c' + i, verb, code, ts, rowId: row.id, callId: c.id != null ? String(c.id) : null,
      tool: name, name, input,
      cmd: typeof input.command === 'string' ? input.command.slice(0, 2000) : '', todo: todoCall(name, input), ...editOf(name, input)});
  });
  return out;
}

// The text an edit or a new file changed, as {diff}.
function editOf(name, i) {
  const s = (v) => typeof v === 'string' ? v : '';
  if (typeof i.old_string === 'string' || typeof i.new_string === 'string') return {diff: {old: s(i.old_string), new: s(i.new_string)}};
  return typeof i.content === 'string' && /^(Write|write_file)$/.test(name) ? {diff: {old: '', new: i.content}} : {};
}

// What a tool result row says: its output (clipped, and `raw` whole), exit code and whether it failed.
function clip(s) {
  let t = String(s).trimEnd();
  const lines = t.split('\n');
  if (lines.length > 20) t = lines.slice(0, 20).join('\n') + '\n…';
  return t.length > 1500 ? t.slice(0, 1500) + '…' : t;
}
const RAW = 200000, ENVELOPE = new Set(['output', 'stdout', 'stderr', 'result', 'content', 'exit_code', 'returncode', 'exitCode', 'error', 'success']);
export function toolResult(row) {
  let v = row && row.content, out = '', exit = null, failed = row && row.is_error === true, whole = null, also = null;
  if (typeof v === 'string' && /^\s*\{/.test(v)) { try { v = JSON.parse(v); } catch (e) { /* plain text */ } }
  if (Array.isArray(v)) out = v.map((x) => x && typeof x === 'object' ? String(x.text || '') : String(x)).join('\n');
  else if (v && typeof v === 'object') {
    const o = v.output != null ? v.output : v.stdout != null ? v.stdout : v.result != null ? v.result : v.content;
    out = o == null ? '' : typeof o === 'string' ? o : JSON.stringify(o);
    const code = v.exit_code != null ? v.exit_code : v.returncode != null ? v.returncode : v.exitCode;
    exit = Number.isInteger(code) ? code : null;
    if (typeof v.error === 'string' && v.error) { out = out ? out + '\n' + v.error : v.error; failed = true; }
    else if (v.error && typeof v.error === 'object') out = (out ? out + '\n' : '') + JSON.stringify(v.error);
    const coded = !!v.error && !/^(string|object)$/.test(typeof v.error);     // "error": 404, "error": true
    if (v.success === false || v.error === true) failed = true;
    if (typeof v.stderr === 'string' && v.stderr.trim()) out = out ? out.trimEnd() + '\n' + v.stderr : v.stderr;
    // Around a command's output it is an envelope. Anything else is the result, and every field of it counts: so does an
    // object without any output, such as {"success": false, "message": "disk is full"}.
    const rest = Object.keys(v).filter((k) => ENVELOPE.has(k) ? k === 'error' && coded : !isBlank(v[k])), more = rest.length > 0;
    if (more && exit == null && (!v.error || coded) || !out.trim() && (more || o == null && exit == null)) whole = typeof row.content === 'string' ? row.content : JSON.stringify(v);
    if (!out.trim() && more) out = whole;    // {"success": true} alone is no output, opened it is still there
    const said = whole ? [] : rest.filter((k) => v[k] !== false);
    if (said.length) also = Object.fromEntries(said.map((k) => [k, v[k]]));     // beside the output: a warning, details
  } else {
    out = v == null ? '' : String(v);
    const code = failed && /^Exit code (\d+)(?:\n|$)/.exec(out);     // how Claude Code reports a command that failed
    if (code) { exit = Number(code[1]); out = out.slice(code[0].length); }
  }
  return {out: clip(out), raw: clipText(whole || out, RAW), exit, failed: failed || !!exit, also};
}

const readRows = new WeakMap();     // a view joins all its rows again at every paint
// Join tool result rows to their calls: by tool_call_id when both carry one, else the next unused result after the
// call's row. Adds out, exit, failed and ms (call to result) to each step.
export function attachResults(items, toolRows) {
  const byCall = new Map(), loose = [];
  for (const r of [...(toolRows || [])].sort((a, b) => a.id - b.id)) {
    if (r.tool_call_id != null) byCall.set(String(r.tool_call_id), r); else loose.push(r);
  }
  let next = 0;
  for (const it of items || []) {
    if (!it || it.kind !== 'step' || it.verb === 'Thought') continue;
    let r = it.callId != null ? byCall.get(it.callId) : null;
    if (!r && loose.length) {
      while (next < loose.length && !(loose[next].id > it.rowId)) next++;
      r = loose[next];
      if (r) next++;
    }
    if (!r) continue;
    if (it.todo) it.todo = todoResult(r.content) || it.todo;
    let got = readRows.get(r);
    if (!got) readRows.set(r, got = toolResult(r));
    Object.assign(it, got, {got, ms: Number.isFinite(r.ts) && Number.isFinite(it.ts) ? Math.max(0, Math.round(r.ts * 1000 - it.ts)) : null});
  }
  return items;
}

// "5 tool calls, 38s, 1 failed": how many tools a run of steps called, how long it took, how many failed. A run of
// thinking alone is "Thinking". start and end, when known, are the messages around the run (the ask and the reply),
// so the time is the turn's, not only the gap between its first and last step. "Show N steps" follows it.
export function stepsParts(steps, start, end) {
  const list = steps || [];
  const times = [start, ...list.map((s) => s.ts), end].filter(Number.isFinite);
  return {calls: list.filter((s) => s.verb !== 'Thought').length, failed: list.filter((s) => s.failed).length, stopped: list.filter((s) => s.stopped).length,
    span: times.length > 1 ? Math.max(...times) - Math.min(...times) : 0};
}
function partsText(p, withFailed) {
  return [p.calls ? p.calls + (p.calls === 1 ? ' tool call' : ' tool calls') : 'Thinking', p.span >= 1000 ? dur(p.span) : '',
    p.stopped ? p.stopped + ' interrupted' : '', withFailed && p.failed ? p.failed + ' failed' : ''].filter(Boolean).join(', ');
}
export function stepsSummary(steps, start, end) {
  return partsText(stepsParts(steps, start, end), true);
}

export function groupTurns(items) {
  const out = [];
  let steps = null;
  for (const it of items || []) {
    if (!it) continue;
    if (it.kind === 'step') {
      if (!steps) out.push(steps = {type: 'steps', key: it.key, steps: []});
      steps.steps.push(it);
      continue;
    }
    steps = null;
    out.push({type: 'msg', ...it});
  }
  out.forEach((g, i) => {
    if (g.type !== 'steps') return;
    g.parts = stepsParts(g.steps, out[i - 1] && out[i - 1].ts, out[i + 1] && out[i + 1].ts);
    g.summary = partsText(g.parts, true);
  });
  return out;
}

// ---- the agent's to-do list. A step that is a to-do call carries what it did to the list as `todo`: {list} is all of
// it, {add} one more entry (its result names the id), {id, status, text} a change to one, {} a call that only reads.
const TODO_TOOL = /^(TodoWrite|Task(Create|Update|List|Get)|todo(_list)?)$/;   // Claude Code (old and new), hermes
const TODO_STATE = {completed: 'done', in_progress: 'now', pending: 'next'}, TODO_OFF = /^(cancelled|deleted)$/;
const todoList = (list) => list.filter((t) => t && text0(t.content) && !TODO_OFF.test(t.status))
  .map((t) => ({text: clipText(text0(t.content), 300), state: TODO_STATE[t.status] || 'next'}));
function todoCall(name, input) {
  if (!TODO_TOOL.test(name)) return undefined;
  if (Array.isArray(input.todos) && !input.merge) return {list: todoList(input.todos)};
  if (name === 'TaskCreate' && text0(input.subject)) return {add: clipText(text0(input.subject), 300)};
  if (name === 'TaskUpdate' && input.taskId != null) return {id: String(input.taskId), status: input.status, text: clipText(text0(input.subject), 300)};
  return {};
}
// hermes answers every to-do call with the whole list, also after a merge.
function todoResult(v) {
  if (typeof v === 'string') { try { v = JSON.parse(v); } catch (e) { return null; } }
  return v && Array.isArray(v.todos) ? {list: todoList(v.todos)} : null;
}
// The list as the steps left it: [{text, state: done | now | next}]. A finished list goes away with the next message.
// Limit: entries made before the oldest record the page has are missing until the agent writes its list again.
export function todoOf(items) {
  let all = new Map();
  for (const it of items) {
    if ((it.kind === 'user' || it.kind === 'channel') && !(it.web && !it.arrived) && [...all.values()].every((t) => t.state === 'done')) all = new Map();
    const d = it.kind === 'step' && !it.failed && !it.stopped && it.todo;
    if (!d) continue;
    if (d.list) all = new Map(d.list.map((t, i) => [i, t]));
    else if (d.add) {
      const made = /^Task #(\S+) created successfully/.exec(it.out || '');
      if (made) all.set(made[1], {text: d.add, state: 'next'});
    } else if (all.has(d.id)) {
      const old = all.get(d.id);
      if (TODO_OFF.test(d.status)) all.delete(d.id);
      else all.set(d.id, {text: d.text || old.text, state: TODO_STATE[d.status] || old.state});
    }
  }
  return [...all.values()];
}

// What the sidecar says is running now, or null when the agent is between turns.
export function workState(frame) {
  if (!frame || typeof frame !== 'object') return null;
  const run = frame.live && !frame.live.ended ? frame.live : null;
  if (run && run.run_id && (run.status === 'running' || run.status === 'starting')) {
    const what = run.stage || (run.tool ? 'running ' + run.tool : '');
    return {what: String(what || ''), since: Number.isFinite(run.since_ts) ? run.since_ts * 1000 : null, run: true};
  }
  if (frame.waiting) {
    return {what: String(frame.phase || 'model'), since: Number.isFinite(frame.since_ts) ? frame.since_ts * 1000 : null,
      run: false};
  }
  return null;
}

// ---- the live line
const WORDS = ['Working', 'Finagling', 'Tinkering', 'Noodling', 'Puzzling', 'Wrangling', 'Conjuring', 'Untangling', 'Pondering', 'Fiddling', 'Rummaging', 'Percolating', 'Scheming', 'Whittling'];
const WORD_MS = 9000;
// What a call that still runs does, in plain words.
export function doingNow(step) {
  const code = String(step.code || '').trim(), t = step.tool || '';
  if (step.cmd) return code && code !== step.cmd ? code : 'Running ' + step.cmd;
  if (step.verb === 'Edited') return 'Editing ' + code;
  if (step.verb === 'Read') return 'Reading ' + code;
  if (/^(Grep|Glob|WebSearch)$/.test(t)) return 'Searching for ' + code;
  if (t === 'WebFetch') return 'Reading ' + code;
  if (/^(Agent|Task)$/.test(t)) return 'Waiting for a helper: ' + code;
  return 'Using ' + (t || 'a tool') + (code ? ': ' + code : '');
}
// From the transcript: the newest call that still runs, when this turn began, the last sign of life and the to-do list.
export function whatRuns(items) {
  const out = {what: 'Thinking', since: null, turn: null, last: null, todo: todoOf(items)};
  let going = null;
  for (const it of items) {
    if (it.web && !it.arrived) continue;   // sent from here: it says nothing about what runs
    if (Number.isFinite(it.ts)) out.last = Math.max(out.last || 0, it.ts + (it.ms || 0));
    if (it.kind === 'user' || it.kind === 'channel') { out.turn = it.ts; going = null; }
    if (it.kind === 'agent') going = null;
    if (it.kind === 'step' && !it.todo && it.verb !== 'Thought' && it.ms == null && it.out == null && !it.stopped) going = it;
  }
  out.since = out.last;
  if (going) { out.what = doingNow(going); out.since = going.ts; }
  return out;
}
// The same from the hermes sidecar's run state.
function hermesRuns(work, since, last) {
  const what = work && work.what && work.what !== 'model' ? work.what : 'thinking';
  return {what: what[0].toUpperCase() + what.slice(1), since, turn: since, last};
}
// set({state: run | wait | idle | off, label, what, since, turn, stop, stopping, todo}); label replaces the changing word.
function liveRow(onStop, stopWord = 'Stop') {
  const row = el('div', 'ov-live idle'), inner = el('div', 'ov-lin'), bars = el('span', 'ov-bars'), text = el('span', 'ov-ltx');
  const word = el('b'), what = el('span', 'ov-what'), time = el('span', 'ov-for'), heard = el('span', 'ov-sr'), stop = el('button', 'ov-hb ov-lstop', stopWord);
  bars.append(el('i'), el('i'), el('i'), el('i')); bars.setAttribute('aria-hidden', 'true');
  // A screen reader hears a change of state, not every word and second.
  text.append(word, what, time); text.setAttribute('aria-hidden', 'true'); heard.setAttribute('role', 'status');
  stop.type = 'button'; stop.hidden = true; stop.onclick = onStop;
  const todoW = el('span', 'ov-tdw'), todoB = el('button', 'ov-hb'), todoP = el('div', 'ov-tdp');
  todoB.type = 'button'; todoB.setAttribute('aria-expanded', 'false'); todoW.hidden = todoP.hidden = true;
  const shut = (e) => { if (!todoW.contains(e.target)) flip(false); };
  function flip(on) {
    todoP.hidden = !on; todoB.setAttribute('aria-expanded', String(on));
    document[on ? 'addEventListener' : 'removeEventListener']('pointerdown', shut, true);
    fit();
    if (!room) return;
    room.disconnect();
    if (on) for (const n of row.parentNode.children) room.observe(n);
  }
  // The list ends below the page's header, also when a question takes most of the height under an open list.
  function fit() { if (!todoP.hidden) todoP.style.setProperty('--room', row.getBoundingClientRect().top - row.parentNode.getBoundingClientRect().top - 8 + 'px'); }
  const room = globalThis.ResizeObserver ? new ResizeObserver(fit) : null;
  todoB.onclick = () => flip(todoP.hidden);
  todoW.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !todoP.hidden) { e.preventDefault(); e.stopPropagation(); flip(false); todoB.focus(); } });
  todoW.append(todoB, todoP);
  inner.append(bars, text, heard, todoW, stop); row.append(inner);
  let s = {}, tick = null, start = 0, listed = '[]';
  function paintTodo(todo) {
    const key = JSON.stringify(todo);
    if (key === listed) return;
    listed = key; todoW.hidden = !todo.length;
    if (!todo.length) { flip(false); return; }
    const done = todo.filter((t) => t.state === 'done').length, ring = el('span', 'ov-ring');
    ring.style.setProperty('--p', done / todo.length * 100 + '%');
    todoB.replaceChildren(ring, done + ' of ' + todo.length, el('span', 'ov-tdl', 'done'));
    todoB.setAttribute('aria-label', 'To-do list, ' + done + ' of ' + todo.length + ' done');
    todoP.replaceChildren(el('h4', null, 'To do'), todoRows(todo));
  }
  const calm = typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion:reduce)');
  function paint() {
    const now = Date.now(), n = calm && calm.matches ? 0 : start + Math.max(0, Math.floor((now - (s.turn || now)) / WORD_MS));
    word.textContent = s.label || WORDS[n % WORDS.length] + '…';
    what.textContent = what.title = s.what || '';
    time.textContent = s.since && (s.state === 'run' || s.state === 'wait') ? mmss(now - s.since) : '';
  }
  return {row, set(next) {
    if (next.state === 'run' && s.state !== 'run') start = Math.floor(Math.random() * WORDS.length);
    s = next; row.className = 'ov-live ' + s.state;
    stop.hidden = !s.stop; stop.disabled = !!s.stopping;
    const say = s.state === 'run' ? s.label || 'Working' : s.label;
    if (heard.textContent !== say) heard.textContent = say;
    paintTodo(s.todo || []);
    clearInterval(tick);
    tick = s.state === 'run' || s.state === 'wait' ? setInterval(() => { if (row.isConnected) paint(); else clearInterval(tick); }, 1000) : null;
    paint();
  }};
}
function todoRows(todo) {
  const list = el('ol', 'ov-todos');
  for (const t of todo) {
    const li = el('li', t.state), mark = el('span', 'ov-tk');
    if (t.state === 'done') mark.append(icon('check'));
    li.append(mark, el('span', null, t.text), el('span', 'ov-sr', t.state === 'done' ? 'done' : t.state === 'now' ? 'in progress' : 'to do'));
    list.append(li);
  }
  return list;
}
const STOPPING_MS = 10000;   // a hermes agent that still works this long after a stop gets its button back
// The live line of one open agent. It uses the busy signal of the buttons under it, so the two never disagree.
// o: {name, canAct(agent): whether it may be stopped from here, comp(): the composer or null, hermes(): whether its sidecar says what runs, working()}.
function liveLine(o) {
  let agent = null, doing = {}, asked = 0, posting = false, failed = null, open = {}, packing = null;
  const line = liveRow(stop);
  async function stop() {
    const comp = o.comp();
    if (!comp || posting) return;
    posting = true; asked = Date.now(); paint();
    const ok = await comp.stop();
    posting = false;
    if (!ok) asked = 0;
    else if (!o.hermes()) agent = {...agent, stop: {state: 'asked'}};   // until the directory says more
    paint();
  }
  function paint() {
    if (!agent) return;
    const hermes = o.hermes(), busy = hermes ? o.working() : agent.status === 'busy', now = agent.stop || {};
    if (now.state === 'failed' && failed === false && o.comp()) o.comp().notStopped(now.note || 'the agent did not say why');
    failed = now.state === 'failed';
    const stopping = posting || now.state === 'asked' || hermes && Date.now() - asked < STOPPING_MS;
    const ask = agent.ask;
    if (ask && ask.id !== open.id) open = {id: ask.id, since: Date.now() - ask.age * 1000};
    packing = agent.compacting == null ? null : packing || Date.now() - agent.compacting * 1000;
    const can = o.canAct(agent) && !!o.comp() && (hermes ? agent.can_steer : agent.can_stop);
    const state = agent.status === 'grey' ? {state: 'off', label: 'Offline', what: agent.age != null ? 'Last seen ' + ago(agent.age) : ''}
      : ask ? {state: 'wait', label: ask.can && ask.options.length ? 'Waiting for your answer' : 'Waiting for an answer', since: open.since}
      : paneNeeds(agent) ? {state: 'wait', label: 'Waiting for you at the pane'}
      : packing ? {state: 'run', label: 'Compacting…', what: 'Summing up earlier turns to free context', since: packing}
      : busy && stopping ? {state: 'run', label: 'Stopping…', stop: can, stopping}
      : busy ? {state: 'run', what: doing.what, since: doing.since || doing.turn, turn: doing.turn, stop: can}
      : {state: 'idle', label: 'Idle' + (doing.last ? ' since ' + clock(doing.last) : '')};
    line.set({...state, todo: doing.todo});
  }
  return {row: line.row, set(next) { agent = next; paint(); }, doing(d) { doing = d; paint(); }};
}

// ---- Details: context, changes, what runs beside the turn, what the agent keeps. viewer/clients/details.py says what is
// in it; a line it has no number for is left out.
const TABS = [['session', 'Session'], ['changes', 'Changes'], ['running', 'Running'], ['memory', 'Memory']];
function meter(p) {
  const m = el('span', 'ov-meter'), i = el('i', p >= 80 ? 'hot' : p >= 60 ? 'warm' : null);
  i.style.width = Math.min(100, p) + '%'; m.append(i);
  return m;
}
function press(cls, label, run) { const b = el('button', cls, label); b.type = 'button'; b.onclick = run; return b; }
function kv(k, v) { const r = el('div', 'ov-kv'), d = el('span'); d.append(v); r.append(el('span', null, k), d); return r; }
function part(title, ...nodes) { const n = el('section'); if (title) n.append(el('h4', null, title)); n.append(...nodes.filter(Boolean)); return n; }
function plusMinus(f) { const n = el('span', 'ov-pm'); n.append(el('i', null, '+' + f.plus), ' ', el('s', null, '−' + f.minus)); return n; }
const howLong = (seconds) => seconds < 60 ? Math.round(seconds) + 's' : seconds < 5400 ? Math.round(seconds / 60) + ' min' : seconds < 172800 ? Math.round(seconds / 3600) + ' h' : Math.round(seconds / 86400) + ' days';
const limitName = (minutes) => minutes === 10080 ? 'This week' : minutes % 1440 ? Math.round(minutes / 60) + ' hours' : minutes / 1440 + ' days';
const ranFor = (r) => r.running ? 'running' + (r.ran != null ? ' for ' + howLong(r.ran) : '') : (r.failed ? 'failed' : 'finished') + (r.ran != null ? ' after ' + howLong(r.ran) : '');
// o: {name, onClose(), insert(text) or null, run(command), confirm(title, text, yes, then)}. set(report), fail(why),
// now({tokens, limit, model, todo, can: [command], command: the last one, free: whether it is idle}).
const COMMANDS = {compact: 'Compact', clear: 'Clear…'}, DOING = {compact: 'Compacting…', clear: 'Clearing…'};
function detailsPanel(o) {
  const root = el('aside', 'ov-det'), tabs = el('div', 'ov-dt'), list = el('div'), body = el('div', 'ov-db');
  root.setAttribute('aria-label', 'Details'); root.hidden = true;
  list.setAttribute('role', 'tablist'); list.setAttribute('aria-label', 'Details');
  body.setAttribute('role', 'tabpanel'); body.tabIndex = 0;
  const shut = iconButton('ov-hb ov-ic', 'x', 'Close details');
  shut.onclick = () => o.onClose();
  tabs.append(list, shut); root.append(tabs, body);
  root.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); o.onClose(); } });
  let tab = null, d = null, live = {todo: [], can: []}, kind = null, painted = '', why = '', sent = null, refused = '';
  // Asked for here: the button waits, and a refusal shows here and not to everybody who opens the panel later.
  async function run(what) {
    sent = what; refused = ''; paint();
    try { await o.run(what); live.command = {what, state: 'asked'}; } catch (err) { sent = null; refused = err.message; }
    paint();
  }
  function commands() {
    if (!live.can.length) return [];
    const now = live.command || {}, busy = now.state === 'asked' ? now.what : null, row = el('div', 'ov-btns');
    for (const what of live.can) {
      const b = press('ov-cb ov-sec', busy === what ? DOING[what] : COMMANDS[what], () => what !== 'clear' ? run(what) :
        o.confirm('Clear ' + o.name + '?', 'It forgets this conversation and starts empty. Files it changed stay as they are.', 'Clear', () => run(what)));
      b.dataset.k = 'do' + what; b.disabled = !live.free || !!busy; row.append(b);
    }
    const text = refused || (sent && now.state === 'failed' ? now.note || 'it did not say why' : '');
    const note = el('p', 'ov-lead', text ? 'Not done: ' + text + '.' : sent && now.state === 'sent' ? 'Sent, but ' + now.note + '.' : live.free || busy ? '' : 'Possible once ' + o.name + ' is idle.');
    note.setAttribute('role', 'status'); note.hidden = !note.textContent;
    return [row, note];
  }
  const open = new Set();
  const flip = (k) => { if (!open.delete(k)) open.add(k); paint(k); };
  // A row that opens. Its key finds it again after a repaint, so that the keyboard stays on it.
  function row(k, ...inside) {
    const b = press('ov-lr', null, () => flip(k));
    b.append(...inside); b.dataset.k = k; b.setAttribute('aria-expanded', String(open.has(k)));
    return b;
  }
  const dot = (r) => el('span', 'ov-dot' + (r.running ? ' run' : r.failed ? ' bad' : ''));
  const VIEW = {
    session() {
      const big = el('p', 'ov-big'), share = live.tokens != null && live.limit ? live.tokens / live.limit * 100 : null;
      if (live.tokens != null) big.append(el('b', null, kTok(live.tokens)), (live.limit ? ' of ' + kTok(live.limit) : ' tokens') + ' used');
      const total = d.files.reduce((n, f) => ({plus: n.plus + f.plus, minus: n.minus + f.minus}), {plus: 0, minus: 0});
      const least = d.partial ? 'at least ' : '';
      return [part('Context', live.tokens != null ? big : null, share != null ? meter(share) : null, ...commands()),
        part('How it works', live.model || d.model ? kv('Model', live.model || shortModel(d.model)) : null, d.effort ? kv('Effort', d.effort) : null, d.mode ? kv('Permissions', d.mode) : null),
        part('This session', d.work_s ? kv('Working time', least + howLong(d.work_s)) : null,
          d.cost ? kv('Cost, estimated', '$' + d.cost.usd.toFixed(2) + (d.cost.age >= 60 ? ', ' + ago(d.cost.age) : '')) : null,
          d.files.length ? kv('Lines changed', plusMinus(total)) : null, d.folder ? kv('Folder', el('code', null, d.folder)) : null,
          d.branch ? kv('Branch', el('code', null, d.branch)) : null, d.request ? kv('Merge request', link(d.request.label, d.request.url)) : null),
        d.limits.length ? part('Plan limits', ...d.limits.flatMap((l) => [kv(limitName(l.minutes), l.used + '% used, resets in ' + howLong(l.resets_in)), meter(l.used)])) : null]
        .filter((n) => n && n.children.length > 1);
    },
    changes() {
      if (!d.files.length) return [el('p', 'ov-lead', 'No files changed in this session.')];
      return [part(null, el('p', 'ov-lead', d.files.length + (d.files.length === 1 ? ' file' : ' files') + (d.branch ? ' on ' + d.branch : '')), ...d.files.flatMap((f) => {
        const k = 'f' + f.path, name = el('span', 'gr fp', f.path), b = row(k, name, plusMinus(f));
        name.title = f.path;
        if (!open.has(k)) return [b];
        const t = el('div', 'ov-term'), pre = el('pre');
        for (const l of f.diff ? f.diff.split('\n') : []) pre.append(el('span', l[0] === '+' ? 'ov-add' : l[0] === '-' ? 'ov-del' : l.startsWith('@@') ? 'ov-hunk' : null, l), '\n');
        if (f.cut) pre.append(el('span', 'ov-hunk', f.diff ? '… older or longer changes are not shown' : 'Too much changed to show it here.'));
        t.append(pre);
        return [b, t, o.insert ? press('ov-tgl', 'Ask about this file', () => o.insert('@' + f.path + ' ')) : null].filter(Boolean);
      }))];
    },
    running() {
      const out = [];
      if (live.todo.length) out.push(part('To do', todoRows(live.todo)));
      if (d.helpers.length) out.push(part('Helpers', ...d.helpers.flatMap((h, i) => {
        const k = 'h' + (d.helpers.length - i), words = el('span', 'gr');
        words.append(h.name, el('small', null, [shortModel(h.model), ranFor(h)].filter(Boolean).join(', ')));
        return [row(k, dot(h), words), open.has(k) ? el('p', 'ov-sub2', h.said || 'It has not said anything yet.') : null].filter(Boolean);
      })));
      if (d.jobs.length) out.push(part('Background commands', ...d.jobs.flatMap((j) => {
        const r = el('div', 'ov-job'), words = el('span', 'gr'), t = el('div', 'ov-term');
        words.append(el('code', null, j.cmd || 'Command'), el('small', null, ranFor(j))); r.append(dot(j), words);
        t.append(el('pre', null, j.out.trimEnd()));
        return j.out.trim() ? [r, t] : [r];
      })));
      return out.length ? out : [el('p', 'ov-lead', 'Nothing runs beside the conversation.')];
    },
    memory() {
      const all = [['Memory', d.memory, o.name + ' does not share its memory here.', 'It keeps no notes.'], ['Skills', d.skills, 'No skills reported.', 'No skills reported.']];
      const on = all.find((a) => a[0] === kind) || all.find((a) => a[1] && a[1].length) || all[0], chips = el('div', 'ov-chips');
      for (const [n] of all) {
        const b = press(null, n, () => { kind = n; paint('c' + n); });
        b.dataset.k = 'c' + n; b.setAttribute('aria-pressed', String(n === on[0])); chips.append(b);
      }
      return [part(null, chips, ...(on[1] || []).map((x) => { const e = el('div', 'ov-ent'); e.append(el('b', null, x.name), el('span', null, x.note)); return e; }),
        on[1] && on[1].length ? null : el('p', 'ov-lead', on[1] ? on[3] : on[2]))];
    }};
  function paint(focus) {
    if (!tab) return;
    const nums = d ? {changes: d.files.length, running: [...d.helpers, ...d.jobs].filter((x) => x.running).length} : {};
    const had = document.activeElement, held = had && list.contains(had);
    const key = focus || (had && body.contains(had) && had.dataset.k);
    list.replaceChildren(...TABS.map(([k, label], i) => {
      const b = press(null, label, () => show(k)); b.setAttribute('role', 'tab'); b.setAttribute('aria-selected', String(k === tab)); b.tabIndex = k === tab ? 0 : -1;
      if (nums[k]) b.append(el('span', 'ov-cnt', String(nums[k])));
      b.onkeydown = (e) => {
        const way = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? TABS.length - 1 : 0;
        if (way) { e.preventDefault(); show(TABS[(i + way) % TABS.length][0]); }
      };
      return b;
    }));
    if (held) list.querySelector('[aria-selected=true]').focus();
    const top = body.scrollTop;
    body.replaceChildren(...(d ? VIEW[tab]() : [el('p', 'ov-lead', why || 'Loading…')]));
    body.scrollTop = top;
    const again = key && [...body.querySelectorAll('[data-k]')].find((b) => b.dataset.k === key);
    if (again) again.focus({preventScroll: true});
  }
  function show(k) {
    if (k !== tab) body.scrollTop = 0;
    tab = k; root.hidden = !k; paint();
  }
  // Polled: what somebody reads, or has marked to copy, stays as it is while nothing changed.
  function repaint() {
    const key = JSON.stringify([d, live, why]);
    if (key === painted) return;
    painted = key; paint();
  }
  return {root, show, get tab() { return tab; },
    focus() { list.querySelector('[aria-selected=true]').focus(); },
    set(next) { d = next; why = ''; repaint(); },
    now(next) { live = {...live, ...next}; repaint(); },
    fail(text) { if (!d) { why = text; repaint(); } }};
}
// Keeps an open panel up to date. The agent's own client reads the numbers once somebody looks, so the first answer can
// take a few seconds. ask(): the directory's answer; panel(): the open panel, or null once nobody looks.
const DETAILS_MS = 5000, DETAILS_SOON_MS = 1000, DETAILS_SOON = 12, SILENT_MS = 5000;
const silent = (name) => name + ' has not answered yet. The reporter that runs beside it may have stopped.';
function detailsLoop(ask, panel, name) {
  let timer = null, going = false, since = 0;   // since when somebody has been looking
  async function look(tries) {
    clearTimeout(timer); timer = null;
    if (!panel()) since = 0;
    if (going || !panel()) return;
    going = true;
    let soon = false;
    since = since || Date.now();
    try {
      const got = document.hidden ? null : await ask(), p = panel();
      if (p && got && got.details) p.set(got.details);
      soon = !!got && !got.ready && tries > 0;
      if (p && got && !got.details && Date.now() - since >= SILENT_MS) p.fail(silent(name));
    } catch (err) { const p = panel(); if (p) p.fail('Could not load this: ' + err.message); }
    going = false;
    if (panel()) timer = setTimeout(() => look(soon ? tries - 1 : DETAILS_SOON), soon ? DETAILS_SOON_MS : DETAILS_MS);
  }
  return () => look(DETAILS_SOON);
}

// ---- what the agent asks, in place of the message box while it waits. viewer/ask.py says what is in it.
// o: {answer({id, pick | text}), onPane()}.
const ARM_MS = 1000;   // a card that has just come up takes no key or click meant for what was there before
function askCard(o) {
  const root = el('div', 'ov-qa'), inner = el('div', 'ov-qin'), note = el('p', 'ov-qe'), more = el('button', 'ov-qmo', 'More below ↓');
  root.setAttribute('role', 'group'); root.setAttribute('aria-label', 'What it asks'); root.hidden = true; root.append(inner, more);
  root.tabIndex = 0; more.type = 'button';
  // It goes away when the answers come up, so the next of a few quick clicks must not land on one of them.
  more.onclick = () => { calm = Date.now() + ARM_MS; root.scrollBy(0, root.clientHeight * .7); };
  // The wait starts again with every click in it, so clicking on and on at one spot never answers.
  root.addEventListener('click', () => { if (Date.now() < calm) calm = Date.now() + ARM_MS; }, true);
  // What can be pressed comes after everything it is about, so somebody who sees it had the whole text on the screen.
  const inView = (n) => { const a = n.getBoundingClientRect(), b = root.getBoundingClientRect(); return a.top >= b.top - 1 && a.bottom <= b.bottom + 1; };
  const cue = () => { const last = [...inner.querySelectorAll('.ov-qo,.ov-qp')].pop(); more.hidden = !last || last.getBoundingClientRect().bottom <= root.getBoundingClientRect().bottom + 1; };
  root.addEventListener('scroll', cue, {passive: true});
  if (globalThis.ResizeObserver) new ResizeObserver(cue).observe(root);
  note.setAttribute('role', 'status');
  let ask = null, key = '', busy = false, picks = [], calm = 0;
  function lock(on) {
    busy = on;
    for (const c of inner.querySelectorAll('.ov-qo,.ov-qf input,.ov-qf button')) c.disabled = on;
    if (!on) for (const c of picks) c.classList.remove('on');
  }
  async function give(body, button) {
    if (busy || Date.now() < calm) return;
    const id = ask.id;
    note.textContent = ''; lock(true);
    if (button) button.classList.add('on');
    try { await o.answer({id, ...body}); }
    catch (err) { if (ask && ask.id === id) { lock(false); note.textContent = 'Could not answer: ' + err.message; } }
  }
  function build(hasPane) {
    const can = ask.can && ask.options.length > 0, head = el('div');
    picks = []; note.textContent = '';
    head.append(el('h3', null, ask.title || 'It has a question'));
    if (ask.why) head.append(el('p', null, ask.why));
    inner.replaceChildren(head);
    for (const [text, prompt] of [[ask.cmd, '$ '], [ask.detail, '']]) {
      if (!text) continue;
      const box = el('div', 'ov-term'), pre = el('pre', prompt ? 'ov-cmd' : null);
      if (prompt) pre.append(el('span', 'ov-ps', prompt));
      if (prompt || !ask.diff) pre.append(text);
      else text.split('\n').forEach((l, i) => pre.append(i ? '\n' : '', el('span', l[0] === '+' ? 'ov-add' : l[0] === '-' ? 'ov-del' : null, l)));
      box.append(pre); inner.append(box);
    }
    if (ask.plan) { const plan = el('div', 'ov-reply ov-md'); plan.append(...mdNodes(ask.plan)); inner.append(plan); }   // every character of it, so never as fields
    if (!can) {
      const row = el('div', 'ov-qp'), go = el('button', 'ov-cb ov-pri', 'Open the pane');
      row.append(el('p', null, (ask.pane ? ask.pane + ' ' : '') + (ask.options.length ? 'You can read this, but not answer it here.' : 'It has to be answered in the pane.')));
      go.type = 'button'; go.onclick = o.onPane;
      if (hasPane) row.append(go);
      inner.append(row);
      return;
    }
    const list = el('div', 'ov-qos'), form = el('form', 'ov-qf'), box = el('input', 'ov-qi'), send = el('button', 'ov-cb ov-sec', 'Send');
    let no = -1;
    ask.options.forEach((p, i) => {
      const b = el('button', 'ov-qo'), words = el('span');
      b.type = 'button'; words.append(el('b', null, p.label), p.note ? ' ' : '', p.note ? el('span', /^[A-Z]/.test(p.note) ? 'own' : null, p.note) : '');
      b.append(el('kbd', null, String(i + 1)), words);
      b.onclick = () => {
        // What a yes allows can stand in its note: with the end of that cut off, the click only brings it into view, clear of More below.
        const cut = b.getBoundingClientRect().bottom - root.getBoundingClientRect().bottom;
        if (!p.no && cut > 1) { calm = Date.now() + ARM_MS; root.scrollBy(0, cut + 60); return; }
        if (!p.no) { give({pick: i}, b); return; }
        no = i; box.placeholder = 'Say what to do instead, or just send'; box.focus();
      };
      picks.push(b); list.append(b);
    });
    box.type = 'text'; box.autocomplete = 'off'; box.maxLength = 4000; send.type = 'submit';
    box.placeholder = ask.free ? 'Or answer in your own words' : 'Say what to do instead';
    box.setAttribute('aria-label', box.placeholder);
    form.append(box, send);
    form.onsubmit = (e) => {
      e.preventDefault();
      const text = box.value.trim();
      if (text) give({text}); else if (no >= 0) give({pick: no}, picks[no]);
    };
    inner.append(list, form, note);
  }
  return {root,
    // A digit picks an option, but only once the keyboard has been quiet for a moment: somebody who was typing when the
    // card came up must not answer it. An option out of view is not picked either. True when the key was for the card.
    key(k) {
      const digit = /^[1-9]$/.test(k) && picks.length > 0;
      if (ask && Date.now() < calm) calm = Date.now() + ARM_MS;
      else if (digit && picks[k - 1] && !busy && inView(picks[k - 1])) picks[k - 1].click();
      return digit;
    },
    set(next, hasPane) {
      const was = ask, now = next ? [next.id, !!next.can, !!hasPane].join() : '';
      ask = next || null;
      if (now !== key) {
        if (ask && (!was || was.id !== ask.id)) calm = Date.now() + ARM_MS;
        key = now; busy = false; root.hidden = !ask; picks = [];
        if (ask) build(hasPane); else inner.replaceChildren();
        root.scrollTop = 0; cue();
      }
      if (!ask || !picks.length) return;
      const before = was && was.id === ask.id ? was.answered : undefined;
      if (ask.answered === 'sent' && !busy) lock(true);
      if (ask.answered === 'failed' && before !== 'failed') { lock(false); note.textContent = 'The agent did not take the answer. Try again, or answer in its pane.'; }
    }};
}

// ---- rich text. Everything becomes DOM nodes with text in them: nothing from a message is ever parsed as HTML, and
// links go to http(s) only. The counts in the patterns keep a hostile line from costing seconds.
const site = {ticket: null};   // from the host page: ticket number -> its address, or '' when there is none
function link(text, href) {
  const a = el('a', null, text);
  if (text !== href) a.dataset.to = href;
  a.href = href; a.target = '_blank'; a.rel = 'noopener noreferrer';
  return a;
}
const INLINE = [
  /(?<!`)(?<tick>`{1,3})(?!`)(?<code>[^\n]{1,1000}?)(?<!`)\k<tick>(?!`)/,
  /@_?\*\*(?<person>[^*|\n]{1,200})(?:\|\d+)?\*\*/,
  /#\*\*(?<channel>[^*\n]{1,200})\*\*/,
  /\*\*(?=\S)(?<bold>[^\n]{0,2000}?\S)\*\*/,
  /~~(?=\S)(?<struck>[^\n]{0,2000}?\S)~~/,
  /(?<![\w*])\*(?=[^\s*])(?<star>[^*\n]{0,1000}?[^\s*])\*(?![\w*])/,
  /(?<!\w)_(?=[^\s_])(?<under>[^_\n]{0,1000}?[^\s_])_(?!\w)/,
  /!?\[(?<label>[^\]\n]{0,200})\]\((?<href>https?:\/\/[^\s)]+|\/user_uploads\/[^\s)]+)\)/,
  /(?<bare>https?:\/\/[^\s<>()]*[^\s<>().,;:!?'"*])/,
  /(?<![\w/&#])#(?<ticket>\d{3,6})\b/,
].map((r) => r.source).join('|');
// Models write "&rarr;" and mean the arrow. The result is text in a node, never markup.
const NAMED = {amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', mdash: '\u2014', ndash: '–', hellip: '…', lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”',
  rarr: '→', larr: '←', harr: '↔', uarr: '↑', darr: '↓', bull: '•', middot: '·', trade: '™', copy: '©', reg: '®', deg: '°', times: '×', divide: '÷', plusmn: '±', sect: '§', para: '¶'};
const signs = (s) => s.replace(/&(?:#x([0-9a-f]{1,6})|#(\d{1,7})|([a-z]{2,6}));/gi, (all, hex, dec, name) => {
  const n = hex ? parseInt(hex, 16) : Number(dec);
  return name ? NAMED[name.toLowerCase()] || all : n > 31 && n <= 0x10ffff ? String.fromCodePoint(n) : all;
});
function inlineNodes(text) {
  const out = [], re = new RegExp(INLINE, 'g');
  let last = 0, m;
  const wrap = (tag, inner) => { const n = el(tag); n.append(...inlineNodes(inner)); return n; };
  while ((m = re.exec(text))) {
    const g = m.groups;
    let node = null;
    if (g.code != null) node = el('code', null, g.code);
    else if (g.person != null) node = el('span', 'ov-at', '@' + g.person);
    else if (g.channel != null) node = el('span', 'ov-at', '#' + g.channel.replace('>', ' › '));
    else if (g.bold != null) node = wrap('strong', g.bold);
    else if (g.struck != null) node = wrap('del', g.struck);
    else if (g.star != null || g.under != null) node = wrap('em', g.star || g.under);
    else if (g.href != null) node = g.href[0] === '/' ? fileChip(g.label || base0(g.href), g.href) : link(g.label || g.href, g.href);
    else if (g.bare != null) node = link(g.bare, g.bare);
    else {
      const address = site.ticket ? site.ticket(g.ticket) : '';
      if (!/^https?:\/\//.test(address)) continue;
      node = link('#' + g.ticket, address); node.classList.add('ov-tix'); delete node.dataset.to;
    }
    if (m.index > last) out.push(signs(text.slice(last, m.index)));
    out.push(node); last = re.lastIndex;
  }
  if (last < text.length) out.push(signs(text.slice(last)));
  return out;
}

function codeBlock(label, text) {
  const pre = el('pre', 'ov-code'), head = el('span', 'ov-codeh'), copy = el('button', 'ov-cp', 'Copy');
  copy.type = 'button'; copy.setAttribute('aria-label', 'Copy this code');
  copy.onclick = () => {
    if (navigator.clipboard) navigator.clipboard.writeText(text).then(() => { copy.textContent = 'Copied'; setTimeout(() => { copy.textContent = 'Copy'; }, 1200); }).catch(() => {});
  };
  head.append(el('span', null, label || 'text'), copy);
  pre.append(head, el('code', null, text));
  return pre;
}
const cells = (line) => line.trim().replace(/^\||\|$/g, '').split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, '|'));
function tableNode(rows, marks) {
  const table = el('table'), body = el('tbody'), side = marks.map((m) => /^:.*:$/.test(m) ? 'c' : /:$/.test(m) ? 'r' : null);
  rows.forEach((row, i) => {
    const tr = el('tr');
    for (let j = 0; j < Math.max(marks.length, row.length); j++) {   // a cell without a column is still text
      const c = el(i ? 'td' : 'th', side[j] || null);
      c.append(...inlineNodes(row[j] || '')); if (!i) c.scope = 'col'; tr.append(c);
    }
    if (i) body.append(tr); else { const head = el('thead'); head.append(tr); table.append(head); }
  });
  table.append(body);
  const wrap = el('div', 'ov-tblw'); wrap.append(table);
  wrap.tabIndex = 0; wrap.setAttribute('role', 'region'); wrap.setAttribute('aria-label', 'Table');   // a wide one scrolls, also with the keyboard
  return wrap;
}
// Markdown as DOM: headings, paragraphs, nested lists, quotes ("> " and Zulip's ```quote block), tables, code, rules.
const LIST = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/, FENCE = /^(\s*)(`{3,}|~{3,})\s*([^`]*)$/;
function mdNodes(src, depth = 0) {
  const out = [], lines = String(src || '').split('\n');
  let para = [];
  const flush = () => {
    if (!para.length) return;
    const p = el('p');
    para.forEach((line, j) => { if (j) p.append(el('br')); p.append(...inlineNodes(line)); });
    out.push(p); para = [];
  };
  const quote = (text) => { const q = el('blockquote'); q.append(...(depth < 6 ? mdNodes(text, depth + 1) : [text])); out.push(q); };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    let m = FENCE.exec(line);
    if (m) {
      flush();
      const body = [], [, indent, fence, info] = m, [lang, ...rest] = info.trim().split(/\s+/);
      const ends = (l) => { const t = l.trim(); return t.length >= fence.length && t === fence[0].repeat(t.length); };
      while (++i < lines.length && !ends(lines[i])) body.push(lines[i].startsWith(indent) ? lines[i].slice(indent.length) : lines[i].trimStart());
      if (lang === 'quote' || lang === 'spoiler') quote((rest.length ? '**' + rest.join(' ') + '**\n' : '') + body.join('\n'));
      else out.push(codeBlock(info.trim(), body.join('\n')));   // all its words: a plan may hide something after the language
      continue;
    }
    if (/^\s*>/.test(line)) {
      flush();
      const body = [];
      for (; i < lines.length && /^\s*>/.test(lines[i]); i++) body.push(lines[i].replace(/^\s*> ?/, ''));
      i--; quote(body.join('\n'));
      continue;
    }
    const under = line.includes('|') ? (lines[i + 1] || '').trim() : '';
    if (under.includes('|') && /^\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?$/.test(under)) {
      flush();
      const marks = cells(under), rows = [cells(line)];
      for (i += 2; i < lines.length && lines[i].includes('|'); i++) rows.push(cells(lines[i]));
      i--; out.push(tableNode(rows, marks));
      continue;
    }
    if ((m = /^(#{1,6})\s+(\S.*)$/.exec(line))) {
      flush();
      const h = el('h' + Math.min(5, m[1].length + 2));
      h.append(...inlineNodes(m[2].trimEnd().replace(/ #+$/, ''))); out.push(h);
      continue;
    }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { flush(); out.push(el('hr')); continue; }
    if (LIST.test(line)) {
      flush();
      const open = [];   // the lists around this item: {indent, list}
      for (; i < lines.length; i++) {
        const it = LIST.exec(lines[i]);
        if (!it) {
          if (!/^\s{2,}\S/.test(lines[i]) || FENCE.test(lines[i])) break;
          open[open.length - 1].list.lastChild.append(el('br'), ...inlineNodes(lines[i].trim()));
          continue;
        }
        const indent = it[1].length;
        while (open.length > 1 && indent < open[open.length - 1].indent) open.pop();
        if (!open.length || indent > open[open.length - 1].indent + 1) {
          const list = el(/\d/.test(it[2]) ? 'ol' : 'ul');
          if (list.tagName === 'OL') list.start = parseInt(it[2], 10);
          if (open.length) open[open.length - 1].list.lastChild.append(list); else out.push(list);
          open.push({indent, list});
        }
        const li = el('li'); li.append(...inlineNodes(it[3])); open[open.length - 1].list.append(li);
      }
      i--;
      continue;
    }
    if (!line.trim()) flush(); else para.push(line);
  }
  flush();
  return out;
}

// ---- pictures and files that came with a message. A picture shows as one once the page has it; anything else, and a
// picture that cannot be had, is a chip with its name.
function fileChip(name, to) {
  const c = el('span', 'ov-file');
  if (to) c.dataset.to = to;
  c.append(icon('attach'), name);
  return c;
}
const PICTURE = /\.(png|jpe?g|gif|webp)$/i, SHOW_TRIES = 25, SHOW_AGAIN_MS = 60000;
// By address, for as long as the page is open: the transcript is painted again with every record.
const pictures = new Map();
// Two at a time: the page's other requests share the server's few places with them.
let fetching = 0;
const fetchNext = [];
async function fetchPicture(address) {
  if (fetching === 2) await new Promise((go) => fetchNext.push(go)); else fetching++;
  try {
    const r = await viewFetch(address);
    if (r.status === 202 || r.status === 503) return null;   // on its way, or every place is taken
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || 'HTTP ' + r.status);
    return await r.blob();
  } finally {
    if (fetchNext.length) fetchNext.shift()(); else fetching--;
  }
}
async function loadPicture(p, address) {
  let url = address;
  for (let tries = 0; !address.startsWith('blob:'); tries++) {
    const data = await fetchPicture(address);
    if (data) { url = URL.createObjectURL(data); break; }
    if (tries === SHOW_TRIES) throw new Error('it did not come in time');
    await new Promise((go) => setTimeout(go, tries < 4 ? 500 : 1500));   // the agent's client brings it
  }
  const img = new Image();
  img.src = url;
  await img.decode().catch(() => { throw new Error('it cannot be opened as a picture'); });
  Object.assign(p, {url, width: img.naturalWidth || 1, height: img.naturalHeight || 1});
}
// changed(): the picture is here, or cannot be had, so its row has to be painted again.
function pictureNode(name, address, changed) {
  let p = pictures.get(address);
  if (!p || p.failed && Date.now() - p.failed > SHOW_AGAIN_MS) pictures.set(address, p = {});
  if (!p.url) {
    const chip = fileChip(name);
    if (p.failed) { chip.title = 'This picture cannot be shown here: ' + p.why; return chip; }
    const seen = new IntersectionObserver((all) => {
      if (!all.some((e) => e.isIntersecting)) return;
      seen.disconnect();
      p.going = p.going || loadPicture(p, address).catch((err) => { p.why = err.message; p.failed = Date.now(); });
      p.going.then(changed);
    });
    seen.observe(chip);
    return chip;
  }
  const b = el('button', 'ov-pic'), img = el('img');
  b.type = 'button'; b.title = name; b.setAttribute('aria-label', 'Open ' + name);
  img.alt = name; img.src = p.url;
  // Its size before it is drawn, so that nothing moves: at most 22rem wide and 13rem high.
  img.style.width = 'min(' + p.width + 'px,22rem,' + (13 * p.width / p.height).toFixed(3) + 'rem)'; img.style.aspectRatio = p.width + '/' + p.height;
  b.onclick = () => {
    const d = dialog(b.closest('.ov'), name), big = el('img'), row = el('div', 'ov-btns'), shut = el('button', 'ov-cb ov-sec', 'Close');
    d.classList.add('big'); big.src = p.url; big.alt = name; shut.type = 'button'; shut.onclick = () => d.close();
    row.append(el('span', null, name), shut); d.append(big, row); d.showModal();
  };
  b.append(img);
  return b;
}
// files: a path on the agent's box, or {name, url, ref} for one sent from this page. o.picture(ref) is its address.
function fileRow(files, o) {
  const box = el('div', 'ov-pics');
  for (const f of files) {
    const own = typeof f !== 'string', name = own ? f.name : base0(f) || f, ref = own ? f.ref : f;
    const address = own && f.url || (own || PICTURE.test(name)) && ref && o.picture && o.picture(ref);
    const node = address ? pictureNode(name, address, o.changed) : fileChip(name);
    if (!own && !node.title) node.title = f;
    box.append(node);
  }
  return box;
}
// The upload links in a message's text that name a file it brought along: the file itself shows below, so the link goes.
function withoutUploads(text, files) {
  const have = new Set(files.map(base0));
  if (!have.size) return text;
  return text.replace(/!?\[([^\]\n]{0,500})\]\(\/user_uploads\/([^\s)]+)\)/g, (all, name, path) => have.has(base0(path)) || have.has(name) ? '' : all).trim();
}

// A dialog on top of the view, removed when it closes.
function dialog(root, label) {
  const d = el('dialog', 'ov-dlg');
  d.setAttribute('aria-label', label);
  d.addEventListener('click', (e) => { if (e.target === d) d.close(); });
  d.addEventListener('close', () => d.remove());
  d.addEventListener('keydown', (e) => e.stopPropagation());
  root.append(d);
  return d;
}
// Before something that cannot be undone. The way back has the focus. keep: its words where Cancel would be unclear.
function confirmBox(root, title, text, go, run, keep = 'Cancel') {
  const d = dialog(root, title), row = el('div', 'ov-btns end');
  row.append(press('ov-cb ov-sec', keep, () => d.close()), press('ov-cb ' + (keep === 'Cancel' ? 'ov-pri' : 'ov-sec ov-yes'), go, () => { d.close(); run(); }));
  d.append(el('h3', null, title), el('p', null, text), row); d.showModal();
}

const clock = (ms) => new Date(ms).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});

// Day separators: "Today", "Yesterday", then the date.
export function dayLabel(ms, now = Date.now()) {
  const d = new Date(ms), t = new Date(now);
  const start = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((start(t) - start(d)) / 864e5);
  if (days === 0) return 'Today';
  if (days === 1) return 'Yesterday';
  return d.toLocaleDateString([], {weekday: 'short', month: 'short', day: 'numeric',
    ...(d.getFullYear() === t.getFullYear() ? {} : {year: 'numeric'})});
}

// ---- transcript rows, as the mockup draws them

function gutter(who, source, ts) {
  const g = el('div', 'ov-gut');
  if (who) g.append(el('span', 'ov-who', who));
  if (source) g.append(el('span', 'ov-ch', source));
  if (Number.isFinite(ts)) g.append(clock(ts));
  return g;
}

function rowEl(cls, gut, body) {
  const r = el('div', 'ov-row ' + cls);
  r.append(gut || el('div', 'ov-gut'), body);
  return r;
}

// Long text folds behind "Show N more lines", with a table, code or headings later than plain text. open holds the keys opened by hand, across repaints.
const CLAMP = 8;
function clamped(node, text, bd, key, open = new Set()) {
  const rich = !!node.querySelector('table,pre,h3,h4,h5,blockquote,dl'), cap = rich ? 26 : CLAMP;
  const lines = String(text || '').split('\n').length, long = lines > cap || String(text || '').length > (rich ? 2400 : 1200);
  node.classList.toggle('ov-rich', rich);
  bd.append(node);
  if (!long) return;
  const more = !rich && lines > cap ? 'Show ' + (lines - cap) + ' more lines' : 'Show more', b = el('button', 'ov-tgl', more);
  b.type = 'button';
  const paint = () => {
    const on = open.has(key);
    node.classList.toggle('ov-clamp', !on);
    b.textContent = on ? 'Show less' : more; b.setAttribute('aria-expanded', String(on));
  };
  b.onclick = () => { if (!open.delete(key)) open.add(key); paint(); };
  paint();
  bd.append(b);
}

// A message that is a result: its fields, not its JSON.
function resultNode(text) {
  const j = splitJSON(text);
  if (!j) return null;
  const all = el('div'), card = el('div', 'ov-card');
  if (j[0]) all.append(replyNode(j[0]));
  card.append(fields(j[1])); all.append(card);
  return all;
}

function wordsNode(text) {
  const result = resultNode(text);
  if (result) return result;
  const words = el('div', 'ov-tx ov-md');
  words.append(...mdNodes(text));
  return words;
}

function replyNode(text) {
  const result = resultNode(text);
  if (result) return result;
  const reply = el('div', 'ov-reply ov-md');
  reply.append(...mdNodes(text));
  return reply;
}

// Where a channel message came from: "Direct message", "#chan › topic", "Mentioned you in #chan › topic".
function channelMeta(g) {
  const cm = el('div', 'ov-cm'), where = [];
  if (g.channel && g.mkind !== 'dm' && g.channel !== 'dm') {
    where.push(el('span', 'ov-kd', g.channel.startsWith('#') ? g.channel : '#' + g.channel));
    if (g.topic) where.push(el('span', null, '›'), el('span', null, g.topic));
  }
  if (g.mkind === 'dm') cm.append(el('span', 'ov-kd', 'Direct message'));
  else if (g.mkind === 'mention') cm.append(el('span', 'ov-kd', 'Mentioned you'), ...(where.length ? [el('span', null, 'in')] : []));
  cm.append(...where);
  const mark = icon('tower', 'ov-i ov-ut');
  mark.setAttribute('aria-hidden', 'false'); mark.setAttribute('role', 'img'); mark.setAttribute('aria-label', 'From a channel');
  cm.append(mark);
  return cm;
}

const isBot = (g) => /(^|[-_.])bot@/i.test(g.sender || '');

// One non-step item as transcript rows: a message, a channel message, a batch divider or a system event.
function messageRows(g, o = {}) {
  if (g.kind === 'batch') {
    const what = g.n === 1 ? '1 message, held for a moment' : g.n + ' messages, delivered together';
    return [rowEl('ov-bh', null, el('div', 'ov-bd', what + (Number.isFinite(g.ts) ? ' · ' + clock(g.ts) : '')))];
  }
  if (g.kind === 'note') return [rowEl('ov-bh', null, el('div', 'ov-bd', g.text + (Number.isFinite(g.ts) ? ', ' + clock(g.ts) : '')))];
  if (g.kind === 'sys') {
    const bd = el('div', 'ov-bd');
    bd.append(el('b', null, g.label || 'system'), g.text ? ' · ' + g.text : '');
    return [rowEl('ov-sys ov-err', gutter('system', null, g.ts), bd)];
  }
  const bd = el('div', 'ov-bd'), rows = [];
  if (g.kind === 'channel') {
    bd.append(channelMeta(g));
    const files = g.images || [], text = withoutUploads(g.text, files);
    if (text) clamped(wordsNode(text), text, bd, g.key, o.open);
    if (files.length) bd.append(fileRow(files, o));
    const r = rowEl('ov-in ov-ext' + (isBot(g) ? ' ov-bot' : '') + (g.batch ? ' ov-bi' : ''), gutter(g.who, g.via, g.ts), bd);
    if (g.id != null) r.dataset.mid = String(g.id);
    return [r];
  }
  const user = g.kind === 'user';
  if (user) {
    if (g.text) clamped(wordsNode(g.text), g.text, bd, g.key, o.open);
    if (g.files) bd.append(fileRow(g.files, o));
    if (g.sent) {
      const words = el('div', 'ov-sm');
      words.append(...bd.childNodes, statusLine(g.sent, o.name || 'the agent'));
      bd.append(words);
      bd.classList.add('ov-sent'); bd.classList.toggle('ov-open', /^(queued|not_delivered)$/.test(g.sent.state));
      const b = g.urgent && o.onNow ? nowButton(() => o.onNow(g.webId)) : g.retry && o.onRetry ? retryButton(() => o.onRetry(g.webId)) : null;
      if (b) { b.dataset.now = g.webId; bd.append(b); }
    }
  } else clamped(replyNode(g.text), g.text, bd, g.key, o.open);
  const r = rowEl(user ? 'ov-in' : 'ov-ag', gutter(g.who, g.source, g.ts), bd);
  if (g.id != null) r.dataset.mid = String(g.id);
  if (g.err) r.classList.add('ov-failed');
  if (!user || g.text || g.sent || g.files) rows.push(r);
  if (user && g.reply) {
    const rb = el('div', 'ov-bd');
    clamped(replyNode(g.reply), g.reply, rb, g.key + '/reply', o.open);
    rows.push(rowEl('ov-ag', gutter(o.name || 'agent', null, g.ts), rb));
  }
  return rows;
}

// ---- tool cards: one line per call that says what it did and what came back; opened, its fields and the result.
// First what a call says about itself: the shell command in words, the main argument, a result as fields.
let root = '', short = [];     // the folder the agent works in: on a closed line, paths under it are shown without it
function setRoot(s) {
  if (root === (s.cwd || '')) return;
  root = s.cwd || '';
  const home = /^\/home\/[^/]+/.exec(root);
  short = [[root, '.', ''], ...(home ? [[home[0], '~', '~/']] : [])].filter(([dir]) => dir).flatMap(([dir, whole, start]) => {
    const at = '(^|[\\s\'"=(<>])' + dir.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');     // a path starts here, and the folder ends at a path border
    return [[new RegExp(at + '\\/?(?=[\\s\'";&|<>()]|$)', 'g'), whole, dir === root], [new RegExp(at + '\\/(?=[^\\s\'"\\/;&|<>()$~-])', 'g'), start, dir === root]];
  });
}
const SEARCH_VALUE_FLAGS = new Set(['-g', '--glob', '-t', '--type', '-T', '--type-not', '-A', '-B', '-C', '-m',
  '--max-count', '-e', '-f', '--context', '--after-context', '--before-context', '--max-depth', '-d']);
const HEAD_VALUE_FLAGS = new Set(['-n', '-c', '--lines', '--bytes']);
const HELPERS = new Set(['wc', 'tr', 'cut', 'sort', 'uniq', 'echo', 'true', 'column', 'fmt', 'pwd']);
// The arguments with which a program that looks around writes, deletes or runs something. Unsure: the line shows the command.
const ACTS = {find: /^-(delete|exec|ok|fprint|fls)/, fd: /^(-[a-zA-Z]*[xX]|--exec)/, sort: /^(-[a-zA-Z]*o|--(o|co))/, tree: /^-[a-zA-Z]*[oR]/,
  less: /^(-[a-zA-Z]*[oOkt]|--|\+)/, bat: /^(--pager|cache$)/, rg: /^--(pre(=|$)|hostname-bin)/, ag: /^--pager/, ack: /^--(pager|output)/, git: /^(-[a-zA-Z]*O|--(ou|ext|open|text))/};
const SED_LOOK = /^(?:(?:\d+|\$|\/(?:[^\/\\]|\\.)*\/)(?:,(?:\+?\d+|\$|\/(?:[^\/\\]|\\.)*\/))?[p=];?\s*)+$/;
const BRANCH_LOOK = /^(-[arv]+|--(all|remotes|verbose|show-current|list|contains|no-contains|merged|no-merged|(sort|format|contains|merged|no-merged)=.*))$/;
const GIT_PEEK = new Set(['status', 'diff', 'log', 'show', 'branch', 'rev-parse', 'blame', 'ls-files', 'grep', 'remote']);
const MAIN_ARGS = ['command', 'file_path', 'path', 'pattern', 'query', 'url', 'title', 'description', 'prompt', 'name'];
const OP_KEYS = ['operation', 'action', 'subcommand', 'method', 'op'];
const ID_KEY = /^(id|ids|identifier|index|number|[a-z]+_id|[a-z]+Id)$/;
const ZERO_TIME = /^0001-01-01([T ]00:00:00(\.0+)?(Z|[+-]00:?00)?)?$/;
const MD_FIELD = /^\s*\*\*([^*\n]{1,60}?):\*\*[ \t]*(.*)$/;
function rel(s, away){   // away === true: said in another folder, so the agent's own one stays (map() passes an index here)
  s = String(s ?? '');
  for(const [dir, as, own] of short) if(away !== true || !own) s = s.replace(dir, (m, before) => before + as);
  return s;
}
// The parts of a shell command. odd: it writes to a file, runs a command inside or has something else that is not read here.
function shSplit(s){
  const segs = [];
  let words = [], w = null, q = '', start = 0, i = 0, odd = false, here = false;
  const endWord = () => { if(w !== null){ words.push(w); w = null; } };
  const endSeg = at => { endWord(); if(words.length) segs.push({words, start, odd}); words = []; start = at; odd = false; };
  for(; i < s.length; i++){
    const c = s[i], next = s[i + 1] || '';
    if(q === "'"){ if(c === "'") q = ''; else w += c; continue; }
    if(c === '`' || c === '$' && (/[\w{(@*!?#$-]/.test(next) || !q && /['"]/.test(next))) odd = true;
    if(q === '"'){
      if(c === '"') q = '';
      else if(c === '\\' && next && '$`"\\\n'.includes(next)){ i++; if(next !== '\n') w += next; }
      else w += c;
      continue;
    }
    if(c === "'" || c === '"'){ q = c; w = w ?? ''; continue; }
    if(c === '\\' && next){ i++; if(next !== '\n') w = (w ?? '') + next; continue; }
    if(c === '\n'){ endSeg(i + 1); if(here) break; continue; }     // what follows is the text of a here-document
    if(/\s/.test(c)){ endWord(); continue; }
    if(c === '#' && w === null){ const end = s.indexOf('\n', i); i = (end < 0 ? s.length : end) - 1; continue; }
    if(c === '>' || c === '<' || c === '&' && next === '>'){
      const quiet = /^(?:<\s*\/dev\/null|&?>>?\s*(?:\/dev\/null|&\d))(?=[\s;|&)]|$)/.exec(s.slice(i, i + 40));     // 2>/dev/null, 2>&1
      if(quiet){ if(/^\d$/.test(w ?? '')) w = null; else endWord(); i += quiet[0].length - 1; continue; }
      odd = true;
      if(s.startsWith('<<<', i)) i += 2; else if(s.startsWith('<<', i)){ i++; here = true; }
      w = (w ?? '') + c;
      continue;
    }
    if(c === ';' || c === '|' || c === '&'){
      const two = s.slice(i, i + 2) === '&&' || s.slice(i, i + 2) === '||';
      if(two) i++;
      endSeg(i + 1);
      continue;
    }
    if('(){}'.includes(c)) odd = true;
    w = (w ?? '') + c;
  }
  if(q) odd = true;
  endSeg(s.length);
  return segs;
}
// For the closed line: without the shell around it and without the way into the agent's own folder. Opened, it is shown as it ran.
function unwrapCmd(cmd){
  let c = String(cmd ?? '').trim();
  const m = c.match(/^(?:\S*\/)?(?:ba|z)?sh\s+-l?c\s+([\s\S]+)$/);
  if(m){ const w = shSplit(m[1]); if(w.length === 1 && w[0].words.length === 1) c = w[0].words[0]; }
  let segs = shSplit(c);
  if(root && segs.length > 1 && !segs[0].odd && segs[0].words.length === 2 && segs[0].words[0] === 'cd' && segs[0].words[1].replace(/\/+$/, '') === root){
    const upTo = n => c.slice(0, segs[n].start), n = segs.length > 2 && segs[1].words.join(' ') === 'exit 1' && upTo(1).endsWith('||') ? 2 : 1;
    const before = upTo(n).trimEnd();     // only where the rest runs in that folder: not after `||` or `&`
    if(/(&&|;)$/.test(before) || upTo(n).endsWith('\n') && !/[|&]$/.test(before)){ c = c.slice(segs[n].start).trim(); segs = segs.slice(n); }
  }
  return {text: rel(c, /(^|[^\w./-])(cd|pushd|popd)(?![\w./-])/.test(c)), segs};
}
function plainArgs(a, valued){   // non-flag arguments, skipping the values of flags that take one
  const out = [];
  for(let i = 0; i < a.length; i++){
    if(a[i] === '--'){ out.push(...a.slice(i + 1)); break; }
    if(a[i].startsWith('-')){ if(valued.has(a[i])) i++; continue; }
    out.push(a[i]);
  }
  return out;
}
function segAction(words, piped){   // piped: not the first part, so it may be reading the previous one's output
  const cmd = String(words[0] || '').replace(/^(\/usr(\/local)?)?\/bin\//, ''), args = words.slice(1);
  if(ACTS[cmd] && args.some(x => ACTS[cmd].test(x))) return null;
  const pa = plainArgs(args, cmd === 'head' || cmd === 'tail' ? HEAD_VALUE_FLAGS : SEARCH_VALUE_FLAGS);
  const q = s => '"' + clipText(s, 60) + '"';
  if(cmd === 'uniq' && pa.length > 1) return null;     // its second file is the one it writes
  if(HELPERS.has(cmd)) return 'skip';
  if(['cat', 'bat', 'less', 'nl', 'head', 'tail'].includes(cmd)) return pa.length ? {verb: 'Read', what: pa.map(rel)} : 'skip';
  if(cmd === 'sed'){   // only sed -n '1,80p' file
    const [script, ...f] = args.filter(x => !/^-[nEr]$/.test(x));
    if(!args.includes('-n') || !SED_LOOK.test(script || '') || f.some(x => x.startsWith('-'))) return null;
    return f.length ? {verb: 'Read', what: f.map(rel)} : 'skip';
  }
  if((cmd === 'rg' || cmd === 'grep' || cmd === 'ag' || cmd === 'ack')){
    if(args.includes('--files')) return {verb: 'List', what: [rel(pa[0] || '.')]};
    if(args.some(x => /^(-[a-zA-Z]*[ef]|--(regexp|file)(=.*)?)$/.test(x)) || cmd === 'rg' && args.includes('-r')) return null;     // the pattern is not the first word
    if(!pa.length || (piped && pa.length === 1)) return 'skip';   // grep on a pipe: a filter, not a search
    return {verb: 'Search', what: [q(pa[0]) + (pa.length > 1 ? ' in ' + pa.slice(1).map(rel).join(', ') : '')]};
  }
  if(['ls', 'tree', 'eza', 'du'].includes(cmd)) return {verb: 'List', what: pa.length ? pa.map(rel) : ['.']};
  if(cmd === 'fd') return pa.length === 1 && args.length === 1 ? {verb: 'Search', what: ['files named ' + q(pa[0])]} : null;
  if(cmd === 'find'){
    const names = args.filter((x, i) => /^-i?name$/.test(args[i - 1] || ''));
    if(names.length > 1 || args.some(x => /^(!|-not|-o|-or)$/.test(x))) return null;
    return names.length ? {verb: 'Search', what: ['files named ' + q(names[0])]} : {verb: 'List', what: [rel(pa[0] || '.')]};
  }
  if(cmd === 'git'){
    const a = [...args];
    while(a[0] === '-C' || a[0] === '--no-pager') a.splice(0, a[0] === '-C' ? 2 : 1);
    const sub = a.shift(), lists = a.some(x => /^--(list|contains|no-contains|merged|no-merged)/.test(x));
    if(!GIT_PEEK.has(sub) || sub === 'remote' && !/^(-v|--verbose|(show|get-url)( .*)?)?$/.test(a.join(' '))) return null;
    if(sub === 'branch' && !a.every(x => BRANCH_LOOK.test(x) || lists && !x.startsWith('-'))) return null;
    return {verb: 'Git', what: ['git ' + rel(args.join(' '))]};
  }
  return null;
}
function exploreActions(segs){
  const acts = [];
  for(const [i, s] of segs.entries()){
    const a = s.odd ? null : segAction(s.words, i > 0);
    if(a === null) return null;
    if(a !== 'skip') acts.push(a);
  }
  return acts.length ? acts : null;
}
function isTest(segs){   // judged by the program each part runs, never by its arguments (`git add tests/x.py`)
  return segs.some(({words: w}) => {
    const c = String(w[0] || '').split('/').pop(), a = w.slice(1);
    if(/^(pytest|tox|jest|vitest|nox)$/.test(c) || c !== 'test' && /test|^check\.sh$/.test(c)) return true;
    if(/^python[\d.]*$/.test(c)) return a.includes('pytest') || a.includes('unittest') || /(^|\/)test[^/]*\.py$/.test(a[0] || '');
    if(c === 'go' || c === 'cargo') return a[0] === 'test';
    if(['npm', 'yarn', 'pnpm', 'bun'].includes(c)) return a[0] === 'test' || (a[0] === 'run' && /test/.test(a[1] || ''));
    return c === 'make' && /test|check/.test(a[0] || '');
  });
}
function isScalar(v){ return v === null || ['string', 'number', 'boolean'].includes(typeof v); }
function scalar(v){ return v === null ? '-' : v === undefined ? '' : String(v); }
function shape(v){
  if(Array.isArray(v)) return v.length + (v.length === 1 ? ' item' : ' items');
  if(v && typeof v === 'object'){ const n = Object.keys(v).length; return n + (n === 1 ? ' field' : ' fields'); }
  return typeof v;
}
function outline(v, ind, out, depth){
  out = out || []; ind = ind || ''; depth = depth || 0;
  if(out.length > 400){ if(out[out.length - 1] !== '…') out.push('…'); return out; }
  const ents = Array.isArray(v) ? v.map((x, i) => [String(i + 1) + '.', x]) : Object.entries(v);
  if(!ents.length) out.push(ind + '(empty)');
  for(const [k, x] of ents){
    if(x && typeof x === 'object' && depth < 8){ out.push(ind + k + (Array.isArray(v) ? '' : ':')); outline(x, ind + '  ', out, depth + 1); }
    else out.push(ind + k + (Array.isArray(v) ? ' ' : ': ') + (x && typeof x === 'object' ? shape(x) : x === null ? '-' : String(x)).replace(/\s+/g, ' '));
  }
  return out;
}
function argSummary(inp){
  if(!inp || typeof inp !== 'object' || Array.isArray(inp)) return '';
  const out = [], used = new Set();
  const op = OP_KEYS.find(k => typeof inp[k] === 'string' && inp[k]);
  if(op){ out.push(inp[op]); used.add(op); }
  for(const [k, v] of Object.entries(inp)){
    if(out.length >= 3) break;
    if(ID_KEY.test(k) && (typeof v === 'number' || (typeof v === 'string' && v && v.length < 40))){
      out.push(k.replace(/_id$|Id$/, '') + ' ' + v); used.add(k);
    }
  }
  const main = MAIN_ARGS.find(k => !used.has(k) && typeof inp[k] === 'string' && inp[k]);
  if(main) out.push(inp[main].replace(/\s+/g, ' '));
  if(!out.length)
    for(const [k, v] of Object.entries(inp)){
      if(out.length >= 3) break;
      if(!isBlank(v)) out.push(k + ': ' + (isScalar(v) ? scalar(v).replace(/\s+/g, ' ') : peek(v)));
    }
  return clipText(out.join(' · '), 120);
}
function tryJSON(s){
  const t = String(s ?? '').trim();
  if(!/^[\[{]/.test(t)) return undefined;
  const exact = (k, v, from) => typeof v === 'number' && !Number.isSafeInteger(v) && from && /^-?\d+$/.test(from.source) ? from.source : v;     // no rounded ids
  try{ return /\d{16}/.test(t) ? JSON.parse(t, exact) : JSON.parse(t); }catch(e){ return undefined; }
}
function isBlank(v){
  if(v === null || v === undefined || v === '') return true;
  if(typeof v === 'string') return ZERO_TIME.test(v.trim()) || !v.trim();
  if(Array.isArray(v)) return !v.length;
  if(typeof v === 'object') return !Object.keys(v).length;
  return false;
}
function entity(v){   // {id, title|name|username} -> {name, id} (labels, users, tasks); null when it isn't one
  if(!v || typeof v !== 'object' || Array.isArray(v)) return null;
  const n = ['title', 'name', 'username', 'login', 'label'].map(k => v[k]).find(x => typeof x === 'string' && x.trim());
  if(!n) return null;
  const id = (typeof v.id === 'number' || (typeof v.id === 'string' && v.id && v.id.length < 24)) ? '#' + v.id
           : typeof v.identifier === 'string' && v.identifier.length < 24 ? v.identifier : '';
  return {name: clipText(n.replace(/\s+/g, ' '), 80), id};
}
function entityLabel(v){ const e = entity(v); return e ? e.name + (e.id ? ' ' + e.id : '') : ''; }   // "opus #20"
function peek(v){   // one-line gist of a nested value: entity label, else its first meaningful scalars, else its shape
  if(isScalar(v)) return clipText(scalar(v).replace(/\s+/g, ' '), 60);
  const lab = entityLabel(v);
  if(lab) return lab;
  if(Array.isArray(v)){
    const labs = v.slice(0, 3).map(x => isScalar(x) ? scalar(x) : entityLabel(x));
    return labs.length && labs.every(Boolean) ? clipText(labs.join(', '), 60) + (v.length > 3 ? ' +' + (v.length - 3) : '') : shape(v);
  }
  const sc = Object.values(v || {}).filter(x => isScalar(x) && !isBlank(x)).slice(0, 2);
  return sc.length ? clipText(sc.map(x => scalar(x).replace(/\s+/g, ' ')).join(' · '), 60) : shape(v);
}
function jsonSpanEnd(lines, i, first){   // index of the line closing the JSON value opened on line i ({ or [), else -1
  let depth = 0, str = false, bs = false;
  for(let j = i; j < lines.length && j < i + 5000; j++){
    for(const ch of j === i ? first : lines[j]){
      if(str){ if(bs) bs = false; else if(ch === '\\') bs = true; else if(ch === '"') str = false; }
      else if(ch === '"') str = true;
      else if(ch === '{' || ch === '[') depth++;
      else if((ch === '}' || ch === ']') && --depth === 0) return j;
    }
  }
  return -1;
}
function mdRecord(s){
  const lines = String(s ?? '').split('\n'), prose = [], obj = {};
  let n = 0;
  for(let i = 0; i < lines.length; i++){
    const m = lines[i].match(MD_FIELD);
    if(!m){ prose.push(lines[i]); continue; }
    const k = m[1].trim(), raw = m[2].trim();
    let v = raw;
    if(/^[\[{]/.test(raw)){
      const end = jsonSpanEnd(lines, i, raw);
      const j = end < 0 ? undefined : tryJSON([raw].concat(lines.slice(i + 1, end + 1)).join('\n'));
      if(j !== undefined){ v = j; i = end; }
    }else if(/^-?\d+(\.\d+)?$/.test(raw) && raw.length < 16) v = Number(raw);
    else if(raw === 'true' || raw === 'false') v = raw === 'true';
    if(!(k in obj)) n++;
    obj[k] = v;
  }
  return n >= 4 ? {prose: prose.join('\n').replace(/\n{3,}/g, '\n\n').trim(), obj} : null;
}
function resultFact(v){   // the key fact of a parsed result for the card header: "#42 Some task title" / "12 items"
  if(Array.isArray(v)) return v.length + (v.length === 1 ? ' item' : ' items');
  if(!v || typeof v !== 'object') return '';
  const e = entity(v);
  if(e) return e.id ? e.id + ' ' + e.name : e.name;
  for(const k of ['error', 'message', 'reason', 'status', 'result']) if(typeof v[k] === 'string' && v[k].trim()) return clipText(v[k].replace(/\s+/g, ' '), 80);
  return '';
}

const clockS = (ms) => new Date(ms).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit', second: '2-digit'});
const lineCount = (s) => String(s).trimEnd().split('\n').length;
// The lines of a step's result, counted once: a view paints all its lines again whenever one is new.
const counted = new WeakMap();
function linesOf(s) {
  const at = s.got || s;
  let r = counted.get(at);
  if (!r || r.raw !== s.raw) {
    const all = String(s.raw || '').trimEnd().split('\n'), full = all.filter((l) => l.trim());
    counted.set(at, r = {raw: s.raw, n: all.length, full: full.length, first: full[0] || '', last: full[full.length - 1] || ''});
  }
  return r;
}
const sizeOf = (s) => { const b = String(s).length, l = lineCount(s); return (l > 1 ? l + ' lines, ' : '') + (b < 1024 ? b + ' B' : (b / 1024).toFixed(b < 10240 ? 1 : 0) + ' KB'); };
const oneLine = (s, n = 160) => clipText(String(s == null ? '' : s).replace(/\s+/g, ' ').trim(), n);

// Text as it is, in a box of its own that scrolls. Links work, everything else stays plain text.
const BOX = 20000;
function textBox(text, cls) {
  const box = el('pre', 'ov-tbx' + (cls ? ' ' + cls : '')), s = String(text).trimEnd(), shown = s.slice(0, BOX);
  let last = 0;
  for (const m of shown.matchAll(/https?:\/\/[^\s<>()"']*[^\s<>().,;:!?'"*]/g)) { box.append(shown.slice(last, m.index), link(m[0], m[0])); last = m.index + m[0].length; }
  box.append(shown.slice(last));
  if (s.length > BOX) box.append('\n', el('span', 'ov-hunk', '… ' + (s.length - BOX).toLocaleString() + ' more characters'));
  return scrolls(box, 'Text');
}
function scrolls(box, label) { box.dataset.sc = ''; box.tabIndex = 0; box.setAttribute('role', 'group'); box.setAttribute('aria-label', label); return box; }
// HTML a worker wrote (a summary, a ticket): parsed without running it, and only these tags are built again.
const TAGS = new Set(['P', 'UL', 'OL', 'LI', 'B', 'I', 'STRONG', 'EM', 'CODE', 'PRE', 'BR', 'A', 'BLOCKQUOTE']), GONE = new Set(['SCRIPT', 'STYLE', 'TEMPLATE', 'TITLE', 'TEXTAREA', 'NOSCRIPT', 'IFRAME', 'OBJECT', 'SVG', 'MATH']);
const ROWS = new Set(['DIV', 'SECTION', 'ARTICLE', 'HEADER', 'FOOTER', 'MAIN', 'NAV', 'ASIDE', 'TABLE', 'TR', 'CAPTION', 'FIGURE', 'FIGCAPTION', 'DL', 'DT', 'DD', 'HR', 'ADDRESS', 'DETAILS', 'SUMMARY']);
const FLAT = new Set(['HTML', 'HEAD', 'BODY', 'THEAD', 'TBODY', 'TFOOT', 'SPAN', 'U', 'S', 'DEL', 'INS', 'SMALL', 'FONT', 'LABEL', 'SUB', 'SUP', 'MARK', 'KBD', 'VAR', 'SAMP', 'CITE', 'Q', 'TIME', 'ABBR']);
const LOOKS = /^(class|id|style|target|rel|width|height|colspan|rowspan|align|valign|scope|lang|dir|role|aria-.*|data-.*)$/;     // attributes that say nothing to a reader
const isHtml = (s) => /^\s*<([a-z][a-z0-9]*)\b[^>]*>[\s\S]*<\/[a-z][a-z0-9]*\s*>/i.test(s);
function htmlNodes(s) {
  let gone = 0;
  const walk = (from, to, deep) => { for (const n of from.childNodes) {
    if (n.nodeType === 3) to.append(n.data);
    if (n.nodeType === 8) gone++;
    if (n.nodeType !== 1) continue;
    const tag = n.tagName.toUpperCase(), href = tag === 'A' && /^https?:\/\//.test(n.getAttribute('href') || '') ? n.getAttribute('href') : null;
    if (GONE.has(tag)) { gone++; continue; }
    const cell = tag === 'TD' || tag === 'TH', name = /^H[1-6]$/.test(tag) ? 'h4' : ROWS.has(tag) ? 'div' : TAGS.has(tag) && tag !== 'A' ? tag.toLowerCase() : null, other = !name && !cell && tag !== 'A' && !FLAT.has(tag);
    gone += other ? 1 : [...n.attributes].filter((a) => !LOOKS.test(a.name) && !(a.name === 'href' && href)).length;
    const out = href ? link('', href) : name && deep < 20 ? el(name) : to;
    if (out !== to) to.append(out);
    walk(n, out, deep + 1);
    if (cell || other) to.append(' ');
  } };
  const box = el('div', 'ov-md ov-prose'); walk(new DOMParser().parseFromString(s, 'text/html'), box, 0);
  if (gone) box.append(fold(n1(gone, 'part of this HTML is', 'parts of this HTML are') + ' left out. Show the source', () => textBox(s)));
  return box;
}
function prose(s) { if (isHtml(s)) return htmlNodes(s); const box = el('div', 'ov-md ov-prose'); box.append(...mdNodes(s)); return box; }

// A value the way somebody reads it: never JSON.
function fold(label, inside, cls) {
  const d = el('details', 'ov-fold' + (cls ? ' ' + cls : '')); d.append(el('summary', null, label));
  d.addEventListener('toggle', () => { if (d.open && d.children.length === 1) d.append(inside()); });
  return d;
}
function valueNode(v, depth) {
  if (typeof v === 'string') {
    if (/^https?:\/\/\S+$/.test(v)) return link(v, v);
    if (isHtml(v)) return htmlNodes(v);
    return v.includes('\n') || v.length > 220 ? textBox(v) : el('span', null, v);
  }
  if (isScalar(v)) return el('span', 'ov-num', v === true ? 'yes' : v === false ? 'no' : scalar(v));
  if (Array.isArray(v) && v.length <= 12 && v.every((x) => isScalar(x) && String(x).length < 60)) return el('span', null, v.length ? v.join(', ') : 'none');
  if (entity(v) && depth < 4) return fold(entityLabel(v), () => fields(v, depth + 1), 'ent');
  if (Array.isArray(v) && v.length <= 50 && depth < 4 && v.every((x) => entity(x))) { const box = el('div', 'ov-ents'); box.append(...v.map((x) => valueNode(x, depth))); return box; }
  if (!Array.isArray(v) && depth < 2 && Object.keys(v).length <= 12) return fields(v, depth + 1);
  return fold(peek(v), () => textBox(outline(v).join('\n')));
}
function fields(obj, depth = 0) {
  const dl = el('dl', 'ov-fl'), all = Object.entries(obj), none = all.length > 3 ? all.filter(([, v]) => isBlank(v)) : [];
  const add = (list) => { for (const [k, v] of list) { const dd = el('dd'); dd.append(valueNode(v, depth)); if (dd.querySelector('pre,.ov-prose,dl')) dd.className = 'wide'; dl.append(el('dt', null, k), dd); } };
  add(all.filter((e) => !none.includes(e)));
  if (none.length) { const dd = el('dd', 'all'); dd.append(fold(none.length + ' empty: ' + clipText(none.map(([k]) => k).join(', '), 120), () => { const b = el('dl', 'ov-fl'); for (const [k, v] of none) b.append(el('dt', null, k), el('dd', null, Array.isArray(v) || v && typeof v === 'object' ? 'none' : scalar(v) || 'none')); return b; })); dl.append(dd); }
  return dl.children.length ? dl : el('p', 'ov-none', 'Empty');
}
// A result as [nodes, a short fact for the closed line].
const single = (j) => { const k = j && typeof j === 'object' && !Array.isArray(j) ? Object.keys(j) : []; return k.length === 1 && typeof j[k[0]] === 'string' ? j[k[0]] : null; };
function resultOf(raw, plain) {
  let s = String(raw == null ? '' : raw);
  if (!s.trim()) return {none: true, fact: ''};
  if (!plain) {
    const j = tryJSON(s), one = single(j);
    if (one != null) s = one;
    else if (j && typeof j === 'object') return {text: s, fact: resultFact(j), node: () => Array.isArray(j) && !j.every((x) => entity(x)) ? textBox(outline(j).join('\n')) : Array.isArray(j) ? valueNode(j, 0) : fields(j)};
    const r = mdRecord(s);
    if (r) return {text: s, fact: resultFact(r.obj), node: () => { const box = el('div'); if (r.prose) box.append(prose(r.prose)); box.append(fields(r.obj)); return box; }};
    if (isHtml(s) || /^#{1,6} |\*\*[^*\n]+\*\*|^```/m.test(s)) return {text: s, fact: oneLine(s.replace(/[#*`]|<[^<>]*>/g, '')), node: () => { const b = prose(s); b.classList.add('ov-tbx'); return scrolls(b, 'Text'); }};
  }
  return {text: s, fact: lineCount(s) > 1 && plain ? '' : oneLine(s.trim().split('\n')[0].replace(/:$/, '')), node: () => textBox(s)};
}
// The same for a step, worked out once: a view paints all its lines again whenever one is new.
const results = new WeakMap();
function resultFor(s, plain) {
  const at = s.got || s;
  let r = results.get(at);
  if (!r || r.raw !== s.raw || r.plain !== !!plain) {
    results.set(at, r = {raw: s.raw, plain: !!plain, ...resultOf(s.raw, plain)});
    if (s.failed) r.why = resultFact(tryJSON(s.raw)) || String(s.raw || '').trim().split('\n')[0].replace(/^Error calling tool '[^']*': /, '');
  }
  return r;
}
// A message that is a JSON object, or words that end in one (a worker's result), as [words, object].
function splitJSON(text) {
  const s = String(text || ''), full = (v) => v && typeof v === 'object' && !Array.isArray(v) && Object.keys(v).length;
  const all = tryJSON(s); if (full(all)) return ['', all];
  // only the first 50 lines that start with a brace, more only in text that is no result
  if (s.trimEnd().endsWith('}')) for (const m of [...s.matchAll(/\n[ \t]*\{/g)].slice(0, 50)) { const j = tryJSON(s.slice(m.index + 1)); if (full(j)) return [s.slice(0, m.index).trim(), j]; }
  return null;
}

// ---- which line a step gets
function lookOf(s) {
  const i = s.input || {}, f = i.file_path || i.notebook_path || i.path;
  setRoot(s);
  if (/^(Read|read_file)$/.test(s.name) && f) return [{verb: 'Read', what: [rel(f)]}];
  if (/^(Grep|search_files)$/.test(s.name) && i.pattern) return [{verb: 'Search', what: ['"' + i.pattern + '"' + (i.path ? ' in ' + rel(i.path) : '')]}];
  if (/^(Glob|LS)$/.test(s.name)) return [{verb: 'List', what: [rel(i.pattern || i.path || '.')]}];
  return s.cmd ? exploreActions(unwrapCmd(cmdOf(s)).segs) : null;
}
const VERBS = {Read: 'Read', Search: 'Searched for', List: 'Listed', Git: 'Looked at'};
const doLine = (acts) => acts.map((a) => VERBS[a.verb] + ' ' + a.what.join(', ')).join(', then ');
const cmdOf = (s) => s.input && typeof s.input.command === 'string' ? s.input.command : s.cmd;
const isEdit = (s) => s.verb === 'Edited' || !!s.diff || !!s.patches;
function editCount(s) {
  if (s.patches) return s.patches.reduce((n, f) => ({plus: n.plus + (f.added || 0), minus: n.minus + (f.removed || 0)}), {plus: 0, minus: 0});
  return s.diff ? {plus: s.diff.new ? s.diff.new.split('\n').length : 0, minus: s.diff.old ? s.diff.old.split('\n').length : 0} : null;
}
const editPath = (s) => { const i = s.input || {}; return i.file_path || i.notebook_path || i.path || s.code; };
const n1 = (n, one, many) => n + ' ' + (n === 1 ? one : many);
// Neighbours that belong together become one line: a run of looking around, a run of edits.
function cardsOf(steps) {
  const out = [];
  for (const s of steps) {
    if (s.verb === 'Thought' && !String(s.text || '').trim()) continue;   // nothing was recorded
    const acts = s.kind === 'step' && !s.todo && s.verb !== 'Thought' ? lookOf(s) : null, kind = acts ? 'look' : s.kind === 'step' && isEdit(s) ? 'edit' : 'one', last = out[out.length - 1];
    if (kind !== 'one' && last && last.kind === kind) last.list.push({s, acts}); else out.push({kind, key: s.key, list: [{s, acts}]});
  }
  return out;
}
function headOf(c, going) {
  setRoot(c.list[0].s);
  const {s, acts} = c.list[0], many = c.list.length > 1, tail = c.list[c.list.length - 1].s;
  const bad = c.list.filter((x) => x.s.failed && !missed(x)).length, h = {ts: tail.ts, bad: bad > 0, going: !!going && c.list.some((x) => runs(x.s)), fact: many && bad ? bad + ' failed' : ''};
  if (s.kind === 'sys') return {...h, icon: 'event', name: s.label, arg: s.text};
  if (s.verb === 'Thought') return {...h, icon: 'think', name: 'Thinking', arg: oneLine(String(s.text).replace(/[*`#]/g, '')), soft: true, going: false};
  if (c.kind === 'look') {
    if (!many) return {...h, icon: 'look', name: VERBS[acts[0].verb], arg: acts[0].what.join(', ') + (acts.length > 1 ? ', then ' + doLine(acts.slice(1)).replace(/^./, (x) => x.toLowerCase()) : ''), fact: missed(c.list[0]) ? 'no matches' : s.failed ? failWord(s) : s.raw ? n1(linesOf(s).n, 'line', 'lines') : ''};
    const files = new Set(), n = {Search: 0, List: 0, Git: 0};
    for (const x of c.list) for (const a of x.acts) if (a.verb === 'Read') a.what.forEach((f) => files.add(f)); else n[a.verb]++;
    const bits = [files.size && n1(files.size, 'file', 'files'), n.Search && n1(n.Search, 'search', 'searches'), n.List && n1(n.List, 'listing', 'listings'), n.Git && n1(n.Git, 'git check', 'git checks')].filter(Boolean);
    return {...h, icon: 'look', name: 'Looked around', arg: bits.join(', '), soft: true};
  }
  if (c.kind === 'edit') {
    const names = new Set(c.list.flatMap((x) => x.s.patches ? x.s.patches.map((f) => f.path) : [editPath(x.s)])), sum = c.list.reduce((t, x) => { const e = !x.s.failed && editCount(x.s) || {plus: 0, minus: 0}; return {plus: t.plus + e.plus, minus: t.minus + e.minus}; }, {plus: 0, minus: 0});
    return {...h, icon: 'edit', name: names.size > 1 ? 'Edited ' + names.size + ' files' : /^(Write|write_file)$/.test(s.name) ? 'Wrote' : 'Edited', arg: [...names].map(base0).join(', '), pm: sum.plus || sum.minus ? sum : null, fact: s.failed && !many ? failWord(s) : h.fact};
  }
  if (s.todo) return {...h, icon: 'list', name: 'To-do list', arg: s.code || (s.todo.list ? s.todo.list.filter((t) => t.state === 'done').length + ' of ' + s.todo.list.length + ' done' : s.todo.add || s.todo.text || ''), soft: true};
  if (s.cmd) {
    const u = unwrapCmd(cmdOf(s)), test = isTest(u.segs), out = linesOf(s), first = u.text.split('\n')[0], last = out.last.replace(/^=+ | =+$/g, '');
    return {...h, icon: 'run', name: test ? 'Ran tests' : 'Ran', arg: first + (first.length < u.text.length ? ' …' : ''), ok: test && !s.failed && s.raw != null,
      fact: s.failed ? [s.exit || !test || !out.full ? failWord(s) : '', test && out.full ? oneLine(last, 60) : ''].filter(Boolean).join(', ') : s.stopped ? 'interrupted' : test && out.full ? oneLine(last, 80) : out.full === 1 ? oneLine(out.first) : out.full ? out.full + ' lines' : ''};
  }
  const r = s.raw != null ? resultFor(s, s.failed) : null, t = s.tool || s.verb;
  return {...h, icon: /^(Agent|Task)$/.test(s.name) ? 'helper' : /^Web|Searched the web/.test(t) ? 'web' : 'tool', name: /^(Agent|Task)$/.test(s.name) ? 'Helper' : s.verb === 'Used' && s.code ? s.code : t, arg: s.input ? argSummary(s.input) : s.verb === 'Used' ? '' : s.code,
    fact: s.failed ? oneLine(r && r.why || 'failed') : s.stopped ? 'interrupted' : r ? r.fact || (r.text && s.out ? sizeOf(r.text) : '') : ''};
}
const missed = (x) => x.s.failed && x.s.exit === 1 && !!x.acts && x.acts.every((a) => a.verb === 'Search');   // rg and grep say 1 for "no match"
const runs = (s) => s.kind === 'step' && s.verb !== 'Thought' && s.raw == null && !s.stopped && !s.done;     // no answer yet
const failWord = (s) => s.exit ? 'exit ' + s.exit : 'failed';

// ---- what is under the line
function lab(text, note, copy) {
  const h = el('div', 'ov-lab'); h.append(el('span', null, text));
  if (note) h.append(el('small', null, note));
  if (copy) {
    const b = press('ov-cp', 'Copy', () => navigator.clipboard && navigator.clipboard.writeText(copy).then(() => { b.textContent = 'Copied'; setTimeout(() => { b.textContent = 'Copy'; }, 1200); }).catch(() => {}));
    b.setAttribute('aria-label', 'Copy: ' + text); h.append(b);
  }
  return h;
}
function diffBox(lines) {
  const pre = el('pre', 'ov-tbx diff');
  for (const l of lines.slice(0, 400)) pre.append(el('span', l[0] === '+' ? 'ov-add' : l[0] === '-' ? 'ov-del' : l.startsWith('@@') ? 'ov-hunk' : null, l || ' '));
  if (lines.length > 400) pre.append(el('span', 'ov-hunk', '… ' + (lines.length - 400) + ' more lines'));
  return scrolls(pre, 'Changes');
}
function metaRow(s, ...more) {
  const m = el('div', 'ov-meta');
  m.append(...(s.stopped ? [el('span', null, 'interrupted')] : []), ...(s.ms != null ? [el('span', null, 'took ' + secs(s.ms))] : []), ...more);
  return m.children.length ? [m] : [];
}
// After the changes of an edit: what the tool said about it, and how long it took.
const editEnd = (s) => [...(s.failed ? [lab('Error'), textBox(s.raw || 'failed', 'bad')] : String(s.raw || '').trim() ? [fold('Result, ' + sizeOf(s.raw), () => textBox(s.raw))] : []), ...metaRow(s)];
function bodyOf(s, inGroup) {
  const out = [], i = s.input || {}, rest = (skip) => { const r = Object.fromEntries(Object.entries(i).filter(([k]) => !skip.includes(k))); if (Object.keys(r).length) out.push(fields(r)); };
  setRoot(s);
  if (s.kind === 'sys') return [s.rec ? fields(s.rec) : el('p', 'ov-none', s.text || 'Nothing more recorded.')];
  if (s.verb === 'Thought') return [prose(s.text)];
  if (s.patches) { for (const f of s.patches) out.push(lab(rel(f.path), f.cut ? f.cut + ' more lines are not here' : ''), diffBox(f.diff.split('\n'))); return [...out, ...editEnd(s)]; }
  if (s.diff) {
    if (!inGroup) out.push(lab(rel(editPath(s)), i.replace_all ? 'every place it occurs' : ''));
    out.push(diffBox([...(s.diff.old ? s.diff.old.split('\n').map((l) => '-' + l) : []), ...(s.diff.new ? s.diff.new.split('\n').map((l) => '+' + l) : [])]));
    return [...out, ...editEnd(s)];
  }
  if (s.todo && s.todo.list) return [todoRows(s.todo.list)];
  if (s.cmd) {
    const pre = el('pre', 'ov-tbx cmd'), n = linesOf(s).n, bad = s.failed && !missed({s, acts: lookOf(s)});
    if (i.description) out.push(el('p', 'ov-say', i.description));
    pre.append(el('span', 'ov-ps', '$ '), cmdOf(s));     // as it ran: the closed line is the short one
    if (String(s.raw || '').trim()) { pre.append('\n'); pre.append(...textBox(s.raw).childNodes); }
    out.push(scrolls(pre, 'Command and output')); rest(['command', 'description']);
    const ended = s.exit != null ? [el('span', bad ? 'bad' : null, 'exit ' + s.exit)] : s.failed ? [el('span', 'bad', 'failed')] : [];
    const size = s.raw ? [el('span', null, s.outLines > n ? 'last ' + n + ' of ' + s.outLines + ' lines' : sizeOf(s.raw))] : [];
    return [...out, ...(s.also ? [fields(s.also)] : []), ...metaRow(s, ...ended, ...size)];
  }
  if (/ › /.test(s.tool || '')) out.push(el('p', 'ov-full', s.tool));
  if (Object.keys(i).length) out.push(fields(i));
  if (s.raw == null) { if (!Object.keys(i).length) out.push(el('p', 'ov-none', s.code || 'Nothing more recorded.')); return out; }
  const r = resultFor(s, s.failed || /^(Read|Grep|Glob|LS|NotebookEdit|read_file|search_files)$/.test(s.name));
  if (r.none) out.push(lab('Result', 'empty'));
  else out.push(lab(s.failed ? 'Error' : 'Result', [sizeOf(r.text), s.ms != null ? 'took ' + secs(s.ms) : ''].filter(Boolean).join(', '), r.text), s.failed ? textBox(r.text, 'bad') : r.node());
  if (s.also) out.push(fields(s.also));
  return out;
}
// One line and, once it is opened, what is under it. `store` keeps which lines are open and the lines themselves.
function cardNode(key, h, body, store, deep) {
  const box = el('div', 'ov-tc' + (h.bad ? ' bad' : '') + (h.icon === 'think' ? ' think' : '') + (deep ? ' deep' : '')), b = el('button', 'ov-th');
  const words = String(h.name || ''), at = words.lastIndexOf(' › '), ln = el('span', 'ov-ln'), open = store.open;
  b.type = 'button'; b.dataset.k = key;
  if (!deep) b.append(icon(h.icon));
  if (words) { const name = el('b'); if (at > 0) name.append(el('span', 'srv', words.slice(0, at + 3))); name.append(at > 0 ? words.slice(at + 3) : words); name.title = words; b.append(name); }
  if (h.arg) { const arg = el('span', 'arg' + (h.soft ? ' soft' : ''), h.arg); arg.title = h.arg; ln.append(arg); }
  if (h.pm) ln.append(plusMinus(h.pm));
  if (h.fact) { const f = el('span', 'fact' + (h.ok ? ' ok' : ''), h.fact); f.title = h.fact; ln.append(f); }
  if (h.going) ln.append(el('span', 'going', 'running'));
  if (ln.firstChild) b.append(ln);
  b.classList.toggle('one', !words || !ln.firstChild);
  b.append(el('time', null, Number.isFinite(h.ts) ? clockS(h.ts) : ''), icon('down', 'ov-i chev'));
  box.append(b);
  let inside = null;
  const paint = () => {
    const on = open.has(key);
    b.setAttribute('aria-expanded', String(on)); box.classList.toggle('open', on);
    if (on && !inside) { inside = el('div', 'ov-tb'); inside.append(...body()); box.append(inside); }
    if (inside) inside.hidden = !on;
  };
  b.onclick = () => { if (!open.delete(key)) open.add(key); paint(); };
  paint();
  return box;
}
const cardStore = () => ({open: new Set(), kept: new Map()});
// The line from the last paint as long as it says the same: what is open, unfolded or scrolled in it stays that way.
function keptCard(store, key, h, list, body, deep) {
  const same = JSON.stringify([h, list.map(({s}) => [s.key, s.raw == null ? -1 : s.raw.length, s.exit, s.ms, s.stopped])]), had = store.kept.get(key);
  if (had && had.same === same) return had.node;
  const node = cardNode(key, h, body, store, deep);
  store.kept.set(key, {same, node});
  return node;
}
function cardList(steps, store, going) {
  const list = el('div', 'ov-tl'), cards = cardsOf(steps);
  for (const c of cards) {
    const key = 'c' + c.key;
    const inner = (x) => {
      const h = headOf({kind: c.kind, list: [x]}, going);
      return keptCard(store, key + '/' + x.s.key, c.kind === 'look' ? h : {...h, name: '', arg: rel(editPath(x.s))}, [x], () => bodyOf(x.s, true), true);
    };
    list.append(keptCard(store, key, headOf(c, going), c.list, () => c.list.length === 1 ? bodyOf(c.list[0].s) : c.list.map(inner)));
  }
  return list;
}
// Call it before the new rows are built, which takes the kept lines out of the old ones, and the answer with the new rows.
// Lines that stay keep their scroll position, and the keyboard stays where it was.
function holdRows(lw, store) {
  const at = lw.contains(document.activeElement) ? document.activeElement : null, line = at && at.closest('.ov-tc'), key = line && line.firstChild.dataset.k;
  const spots = [lw.parentElement, ...lw.querySelectorAll('[data-sc]')].filter((b) => b.scrollTop).map((b) => [b, b.scrollTop]);
  return (...rows) => {
    lw.replaceChildren(...rows);
    for (const [b, top] of spots) b.scrollTop = top;
    for (const [k, {node}] of store.kept) if (!lw.contains(node)) store.kept.delete(k);
    if (!at || document.activeElement === at) return;
    const to = at.isConnected ? at : [...lw.querySelectorAll('[data-now],.ov-th')].find((b) => at.dataset.now ? b.dataset.now === at.dataset.now : key && b.dataset.k === key);
    if (to) to.focus({preventScroll: true});
  };
}

// A turn's steps: the tally row (ticks, "N tool calls, Ns, K failed", Hide steps), then one line per step. The header's
// button shows or folds them all (allOpen), the one in the tally row this turn: openKeys has the turns that differ.
function stepsRows(g, prev, openKeys, allOpen, o, last) {
  const n = cardsOf(g.steps).length;
  if (!n) return [];
  let open = allOpen !== openKeys.has(g.key);
  const bd = el('div', 'ov-bd'), tally = rowEl('ov-tally', null, bd), going = !!o.working && last;
  tally.style.setProperty('--rail', prev && (prev.kind === 'user' || prev.kind === 'channel') ? 'var(--you)' : 'color-mix(in srgb,var(--agent) 45%,var(--rule))');
  const calls = g.steps.filter((s) => s.verb !== 'Thought');
  if (calls.length) {
    const tape = el('div', 'ov-tape'), longest = Math.max(1, ...calls.map((s) => s.ms || 0));
    tape.setAttribute('aria-hidden', 'true');
    for (const s of calls) {
      const tick = el('i', 'ov-tick' + (s.failed ? ' fail' : going && runs(s) ? ' go' : ''));
      tick.style.setProperty('--d', String(s.ms != null ? Math.max(.1, s.ms / longest) : .3));
      tick.title = [s.verb, s.code, s.ms != null ? secs(s.ms) : ''].filter(Boolean).join(' · ');
      tape.append(tick);
    }
    bd.append(tape);
  }
  const sum = el('span', 'ov-sum', partsText(g.parts, false));
  if (g.parts.failed) sum.append(', ', el('span', 'bad', g.parts.failed + ' failed'));
  const sep = el('span', 'ov-tsep', '·'), toggle = el('button', 'ov-tgl');
  sep.setAttribute('aria-hidden', 'true'); toggle.type = 'button';
  bd.append(sum, sep, toggle);
  const body = el('div', 'ov-bd');
  body.append(cardList(g.steps, o.cards, going));
  const steps = rowEl('ov-ag ov-stepsrow', gutter(o.name, null, g.steps[0] && g.steps[0].ts), body);
  // For the search: a closed line does not have its text on the page.
  steps.words = () => [body.textContent, ...g.steps.map((s) => [s.text, s.input && JSON.stringify(s.input), s.raw && s.raw.slice(0, BOX), s.patches && s.patches.map((f) => f.diff).join('\n')].filter(Boolean).join('\n'))].join('\n');
  const paint = () => {
    steps.classList.toggle('ov-f', !open);
    toggle.textContent = open ? n === 1 ? 'Hide step' : 'Hide steps' : 'Show ' + n + (n === 1 ? ' step' : ' steps');
    toggle.setAttribute('aria-expanded', String(open));
  };
  toggle.onclick = () => { open = !open; if (open !== allOpen) openKeys.add(g.key); else openKeys.delete(g.key); paint(); };
  paint();
  return [tally, steps];
}

const waits = (it) => !!(it.web && it.sent && it.sent.state === 'queued');   // the agent has not read it, so what it did before goes on
// Grouped items as transcript rows, with a day separator wherever the day changes. System records in a row share one
// list of lines. o: {name, working, open, cards}.
function turnNodes(groups, openKeys, allOpen, o = {}) {
  const out = [], now = Date.now(), all = [];
  for (const g of groups) {
    const before = all[all.length - 1];
    if (g.kind !== 'sys' || g.err) all.push(g);
    else if (before && before.type === 'events') before.list.push(g);
    else all.push({type: 'events', ts: g.ts, list: [g]});
  }
  let day = null, prev = null;
  all.forEach((g, i) => {
    const ts = g.type === 'steps' ? g.steps[0] && g.steps[0].ts : g.ts;
    if (Number.isFinite(ts)) {
      const label = dayLabel(ts, now);
      if (label !== day) { day = label; out.push(rowEl('ov-day', null, el('div', 'ov-bd', label))); }
    }
    if (g.type === 'events') { const bd = el('div', 'ov-bd'); bd.append(cardList(g.list, o.cards)); out.push(rowEl('ov-sys', gutter('system', null, g.ts), bd)); }
    else if (g.type === 'steps') out.push(...stepsRows(g, prev, openKeys, allOpen, o, all.slice(i + 1).every((x) => x.type === 'events' || waits(x))));
    else out.push(...messageRows(g, o));
    prev = g;
  });
  return out;
}

// A hermes session, live: rows from the sidecar's event stream (plus one backfill) painted into `log` as transcript
// rows, with the live tail line at the end and Load earlier at the top. limit keeps only the newest rows (the quick
// view) until Load earlier asks for more.
function liveView(log, o) {
  const cards = cardStore();
  let rows = [], es = null, retry = null, work = null, workSince = null, first = true, stopped = false;
  let follow = true, allOpen = !!o.stepsOn, more = false, max = o.limit || 300, todo = [];
  const page = o.limit || 100, tools = new Map(), openKeys = new Set(), openText = new Set(), controller = new AbortController();
  const lw = el('div', 'ov-lw'), earlier = el('div', 'ov-earlier'), loadBtn = el('button', 'ov-tgl', 'Load earlier');
  loadBtn.type = 'button'; earlier.append(loadBtn);
  const latest = latestButton(log, () => { follow = true; });
  log.replaceChildren(lw);
  const lastTs = () => {
    for (let i = rows.length - 1; i >= 0; i--) if (Number.isFinite(rows[i].ts)) return rows[i].ts * 1000;
    return null;
  };
  function paintWork() {
    o.onDoing({...hermesRuns(work, work && (work.since || workSince), lastTs()), todo});
  }
  function keepTools(list) {
    for (const r of list || []) if (r && r.role === 'tool' && Number.isFinite(r.id)) tools.set(r.id, r);
    while (tools.size > 2 * max) tools.delete(tools.keys().next().value);
  }
  function paint() {
    const items = attachResults(rows.flatMap((r) => rowItems(r, o.name)), tools.values());
    const put = holdRows(lw, cards), nodes = turnNodes(groupTurns(items), openKeys, allOpen, {name: o.name, working: !!work, open: openText, cards});
    if (!nodes.length && !work) nodes.push(el('p', 'ov-empty', o.empty || 'No messages in this session yet.'));
    earlier.hidden = !more; todo = todoOf(items);
    paintWork();
    put(earlier, ...nodes, latest);
    if (follow && o.scroll) log.scrollTop = log.scrollHeight;
    if (o.onPaint) o.onPaint();
  }
  function onFrame(p) {
    if (Array.isArray(p.rows) && p.rows.length) {
      keepTools(p.rows);
      rows = tailRows(rows, p.rows, max);
      if (first && rows.length >= max) more = true;
    }
    const next = workState(p);
    if (!!next !== !!work) { workSince = next ? Date.now() : null; o.onWork(next); }
    work = next;
    paint();
  }
  async function backfill(older) {
    const want = Math.min(max, page), before = rows.length ? '&before=' + rows[0].id : '';
    try {
      const r = await viewFetch(o.api + 'earlier?limit=' + want + '&session=' + encodeURIComponent(o.session) + before,
        {signal: controller.signal});
      if (!r.ok || stopped) return;
      const got = (await r.json()).rows || [];
      keepTools(got);
      more = got.length >= want;
      const fromBottom = log.scrollHeight - log.scrollTop;
      rows = tailRows(rows, got, max); paint();
      if (older) log.scrollTop = log.scrollHeight - fromBottom;
      else if (o.seek) seek(o.seek);
    } catch (e) { /* the stream still shows new rows */ }
  }
  loadBtn.onclick = () => { follow = false; max += page; backfill(true); };
  function connect() {
    if (stopped) return;
    if (es) es.close();
    const current = es = new EventSource(o.api + 'events?session=' + encodeURIComponent(o.session), {withCredentials: true});
    current.onopen = () => o.onNote('');
    current.onmessage = (m) => {
      let p; try { p = JSON.parse(m.data); } catch (e) { return; }
      o.onNote('');
      if (p && typeof p === 'object') onFrame(p);
      if (first) { first = false; if (rows.length < max) backfill(false); }
    };
    current.onerror = () => {
      if (stopped) return;
      o.onNote('Reconnecting to ' + o.name + '…');
      // An HTTP error closes an EventSource for good; retry like the tail view does.
      if (current.readyState === EventSource.CLOSED && retry === null) retry = setTimeout(() => { retry = null; connect(); }, 2000);
    };
  }
  function seek(id) {
    const target = log.querySelector('[data-mid="' + String(id).replace(/\D/g, '') + '"]');
    if (target) { follow = false; target.scrollIntoView({block: 'center'}); }
  }
  if (o.scroll) {
    log.addEventListener('scroll', () => { follow = log.scrollTop + log.clientHeight >= log.scrollHeight - 40; }, {passive: true});
  }
  paint();
  connect();
  return {
    destroy() { stopped = true; controller.abort(); clearTimeout(retry); if (es) es.close(); },
    seek,
    // Show or hide every step at once; returns whether they are now shown.
    toggleSteps() { allOpen = !allOpen; openKeys.clear(); paint(); return allOpen; },
  };
}

// The Latest button: shown while the reader is more than a screen from the end; it jumps back and resumes following.
function latestButton(log, onJump) {
  const b = el('button', 'ov-latest', 'Latest ↓');
  b.type = 'button'; b.hidden = true;
  b.onclick = () => { log.scrollTop = log.scrollHeight; b.hidden = true; if (onJump) onJump(); };
  log.addEventListener('scroll', () => { b.hidden = log.scrollHeight - log.scrollTop - log.clientHeight < 200; }, {passive: true});
  // Opening something moves the end away without a scroll event: do not jump there with the next line.
  log.addEventListener('click', (e) => { if (e.target.closest('.ov-th,.ov-tgl,summary')) requestAnimationFrame(() => log.dispatchEvent(new Event('scroll'))); });
  return b;
}

// The newest `n` messages and everything after the first of them (steps, system events), for the quick view.
function newest(items, n) {
  let seen = 0;
  for (let i = items.length - 1; i >= 0; i--) {
    if (['user', 'agent', 'channel'].includes(items[i].kind) && ++seen === n) {
      while (i > 0 && items[i - 1].batch) i--;
      if (i > 0 && items[i - 1].kind === 'batch') i--;
      return items.slice(i);
    }
  }
  return items;
}

// Messages sent from this page go where their time puts them: after a reload they are here before the transcript is.
export function inTime(items) {
  const sent = items.filter((it) => it.web && !it.arrived && Number.isFinite(it.ts)), rest = items.filter((it) => !sent.includes(it));
  for (const it of sent.sort((a, b) => a.ts - b.ts)) {
    let at = rest.length;
    while (at > 0 && !(rest[at - 1].ts <= it.ts)) at--;
    rest.splice(at, 0, it);
  }
  return rest;
}

// A Claude Code or Codex agent, live: tail records from the broker's transcript stream painted into `log` with the
// same rows as a hermes session. Records are keyed by their stream id, so a reconnect that replays them merges
// instead of doubling. System events (hooks, compaction, harness records) and to-do calls, whose list is in the live
// line, show only under Everything; errors always.
// o: {name, url, limit, scroll, empty, onNote(text), onPaint(), onCount(hidden), onNow(id), onRetry(id)}.
const TAIL_CAP = 1000, RUN_CAP = 4000;   // a finished run comes as up to 1,000 lines, each with several items
// run: {onEnd(), onRefused()} for the transcript of one worker run, which ends and is not asked for again.
function tailView(log, o) {
  const items = new Map(), twins = new Map(), notes = new Map(), openKeys = new Set(), openText = new Set(), cards = cardStore();
  let es = null, retry = null, stopped = false, follow = true, allOpen = !!o.stepsOn, every = false, seq = 0, frame = 0;
  // Whether the agent's reporter has ever sent a transcript: only then does the stream have a position.
  let sends = false, late = false;
  const lw = el('div', 'ov-lw'), latest = latestButton(log, () => { follow = true; });
  const wait = setTimeout(() => { late = true; if (!sends) schedule(); }, SILENT_MS);
  log.replaceChildren(lw);
  function put(list) {
    for (const one of list) {
      const it = joinSent(items, twins, one, o.from), old = items.get(it.key);
      // a web message moves through states (queued, delivered, reply) under one key; keep what earlier states said
      items.set(it.key, old && it.web ? {...old, ...it, text: it.text || old.text} : old && it.kind === 'channel' ? old : it);
    }
    while (items.size > (o.run ? RUN_CAP : TAIL_CAP)) items.delete(items.keys().next().value);
  }
  function paint() {
    frame = 0;
    const all = foldResults(inTime([...items.values()]));
    let list = all;
    const extra = (it) => it.kind === 'sys' && !it.err || !!it.todo && !it.failed, hidden = list.filter(extra).length;
    if (!every) list = list.filter((it) => !extra(it));
    if (o.limit) list = newest(list, o.limit);
    const put = holdRows(lw, cards), nodes = turnNodes(groupTurns(list), openKeys, allOpen, {name: o.name, working: !o.working || o.working(), open: openText, cards, onNow: o.onNow, onRetry: o.onRetry, picture: o.picture, changed: schedule});
    if (!nodes.length) nodes.push(el('p', 'ov-empty', sends ? o.empty || 'Nothing said yet.' : late ? silent(o.name) : 'Loading…'));
    put(...nodes, latest);
    if (follow && o.scroll !== false) log.scrollTop = log.scrollHeight;
    if (o.onCount) o.onCount(hidden);
    o.onDoing(whatRuns(all));
    if (o.onPaint) o.onPaint();
  }
  // Records arrive in bursts on connect: paint once per animation frame, not once per record.
  const schedule = () => { if (!frame) frame = requestAnimationFrame(paint); };
  let briefed = false;   // a run's first prompt is its ticket, a later one what came in meanwhile. Nobody types there.
  function again() {
    items.clear(); twins.clear(); briefed = false;
    for (const rec of notes.values()) put(recordItems(rec, o.name));   // the stream does not bring these back
    schedule();
  }
  function connect() {
    if (stopped) return;
    if (es) es.close();
    const current = es = new EventSource(o.url);
    current.onopen = () => {
      if (o.onNote) o.onNote('');
      if (o.run) { sends = true; again(); }   // a run's stream has no positions: it sends everything again
    };
    const position = (m) => { if (m.lastEventId && !sends) { sends = true; schedule(); } };
    current.addEventListener('cursor', position);
    current.onmessage = (m) => {
      position(m);
      let r; try { r = JSON.parse(m.data); } catch (e) { return; }
      const got = recordItems(r, o.name, 'k' + (m.lastEventId || 'n' + seq++));
      if (o.run) for (const it of got) if (it.kind === 'user' && it.who === TYPED.who) { Object.assign(it, {who: 'ticket', source: briefed ? 'update' : 'kickoff'}); briefed = true; }
      put(got);
      schedule();
    };
    current.addEventListener('reset', again);
    // The list is polled every few seconds; a turn that starts or ends here shows at once.
    current.addEventListener('presence', (m) => {
      let agent; try { agent = JSON.parse(m.data); } catch (e) { return; }
      o.onAgent(agent); schedule();
    });
    current.addEventListener('end', () => {
      current.close();
      if (o.run) { o.run.onEnd(); return; }
      if (o.onNote) o.onNote(o.name + ' is not sharing its transcript right now. Retrying…');
      if (retry === null) retry = setTimeout(() => { retry = null; connect(); }, 2000);
    });
    current.onerror = () => {
      if (stopped) return;
      if (o.run && current.readyState === EventSource.CLOSED) { o.run.onRefused(); return; }
      if (o.onNote) o.onNote('Reconnecting to ' + o.name + '…');
      // An HTTP error closes an EventSource for good; retry it.
      if (current.readyState === EventSource.CLOSED && retry === null) retry = setTimeout(() => { retry = null; connect(); }, 2000);
    };
  }
  if (o.scroll !== false) {
    log.addEventListener('scroll', () => { follow = log.scrollTop + log.clientHeight >= log.scrollHeight - 40; }, {passive: true});
  }
  paint();
  connect();
  return {
    destroy() { stopped = true; clearTimeout(retry); clearTimeout(wait); cancelAnimationFrame(frame); if (es) es.close(); },
    seek() {}, connect,
    // A web message this page just sent (the composer's receipt), shown at once and updated by the stream.
    note(rec) { if (!notes.has(rec.id)) follow = true; notes.set(rec.id, rec); put(recordItems(rec, o.name)); schedule(); },
    toggleSteps() { allOpen = !allOpen; openKeys.clear(); paint(); return allOpen; },
    toggleEvery() { every = !every; paint(); return every; },
  };
}

// Normalized session list from the sidecar's cfg: strings or {id|name, title, ts} objects, newest few.
export function sessionList(cfg) {
  const raw = cfg && Array.isArray(cfg.sessions) ? cfg.sessions : [];
  return raw.map((s) => {
    if (typeof s === 'string' && s) return {id: s, label: s, ts: null};
    if (!s || typeof s !== 'object') return null;
    const id = typeof s.id === 'string' && s.id ? s.id : typeof s.name === 'string' && s.name ? s.name : null;
    if (!id) return null;
    return {id, label: typeof s.title === 'string' && s.title ? s.title : id, ts: num(s.ts) || num(s.updated)};
  }).filter(Boolean).slice(0, 8);
}

// How a message that arrived over a channel is marked: a dashed rule (rail, the default), a small icon, or nothing.
// A per-browser Display setting (the dash's Settings tab writes the same key).
export const CHANNEL_MARK_KEY = 'agentdir.channelMark';
export function channelMark() {
  let v = null;
  try { v = localStorage.getItem(CHANNEL_MARK_KEY); } catch (e) { v = null; }
  return ['rail', 'icon', 'none'].includes(v) ? v : 'rail';
}

// The view's frame, shared by the Agents tab and the Fleet quick view: the one header row, the search row, the
// quick view's "Now" line, a note line, and the transcript (.log). o: {name, quick, back, onSteps(), onEvery(),
// onSession(id), onView(pane)}. With onView the header gets the Transcript | Pane switch once hasPane() says so.
// On a compact view the header tools and the session list move into the ··· menu (the ov-c items).
function viewShell(o) {
  const ov = el('div', 'ov mark-' + channelMark()), bar = el('header', 'ov-bar'), idn = el('div', 'ov-idn'), status = el('span');
  if (o.back != null) {
    const to = o.backTo || 'Agents', back = el('a', 'ov-back', '‹ ' + to);
    back.href = o.back; back.setAttribute('aria-label', 'Back to ' + to.toLowerCase());
    bar.append(back);
  }
  const title = el('span', 'ov-ti');
  if (!o.quick) idn.append(el('h2', 'ov-nm', o.name));
  if (o.panel) idn.append(title);
  idn.append(status);
  const sub = el('div', 'ov-sub'), hz = el('span', 'ov-hz'), sessName = el('span', 'ov-sessname');
  const sessBtn = el('button', 'ov-sess'), sess = popMenu(sessBtn, []);
  sessBtn.title = 'Switch session'; sess.wrap.classList.add('ov-sesswrap', 'left');
  sub.append(hz, sess.wrap, sessName);
  const stats = el('button', 'ov-hb ov-stats'), statsMenu = popMenu(stats, []);
  stats.title = 'Model and context';
  const changes = iconButton('ov-hb ov-ic ov-tool2', 'changes', 'Changed files'), keeps = iconButton('ov-hb ov-ic ov-tool2', 'folder', 'Memory and skills');
  const find = iconButton('ov-hb ov-ic', 'search', 'Search this session');
  const steps = el('button', 'ov-hb ov-steps', o.stepsOn ? 'Hide steps' : 'Show steps');
  steps.type = 'button'; steps.setAttribute('aria-pressed', String(!!o.stepsOn)); steps.title = 'Show or hide the tool steps in every turn';
  steps.hidden = !o.onSteps;
  const every = el('button', 'ov-hb ov-every', 'Everything'), hn = el('span', 'ov-hn');
  every.type = 'button'; every.setAttribute('aria-pressed', 'false'); every.hidden = true;
  every.title = 'Also show system events: hooks, compaction and harness records';
  hn.hidden = true; every.append(' ', hn);
  const tools = el('div', 'ov-tools');
  for (const n of [statsMenu.wrap, changes, keeps, find, every, steps]) n.classList.add('ov-txt');
  const copy = el('button', 'ov-hb ov-pt', 'Copy text'), zoom = el('button', 'ov-hb ov-pt');
  copy.type = zoom.type = 'button'; copy.title = 'Copy what is on the screen'; copy.hidden = zoom.hidden = true;
  tools.append(statsMenu.wrap, changes, keeps, find, every, steps, zoom, copy);
  const seg = el('div', 'ov-seg'), toLog = el('button', null, 'Transcript'), toPane = el('button', null, 'Pane');
  seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', 'View'); seg.hidden = true;
  toLog.type = toPane.type = 'button';
  toLog.onclick = () => setPane(false); toPane.onclick = () => { if (!paneOn) setPane(true); };
  seg.append(toLog, toPane);
  const moreBtn = el('button', 'ov-hb ov-ic', '···');
  moreBtn.setAttribute('aria-label', 'More actions'); moreBtn.title = 'More actions';
  const actions = popMenu(moreBtn, []);
  bar.append(idn, sub, el('span', 'ov-grow'), seg, tools, actions.wrap, el('span', 'ov-brk'));

  const search = el('form', 'ov-search'), q = el('input'), qn = el('span', 'ov-qn'), qx = el('button', 'ov-hb', 'Esc');
  search.setAttribute('role', 'search'); search.hidden = true; search.onsubmit = (e) => e.preventDefault();
  q.type = 'search'; q.autocomplete = 'off'; q.setAttribute('aria-label', 'Search this session');
  q.placeholder = 'Search everything ' + o.name + ' has said or run here';
  qx.type = 'button'; qx.setAttribute('aria-label', 'Close search');
  search.append(q, qn, qx);
  const qnow = el('p', 'ov-qnow'), note = el('p', 'ov-note'), log = el('div', 'log');
  qnow.hidden = true; note.hidden = true; note.setAttribute('role', 'status');
  log.tabIndex = 0; log.setAttribute('aria-label', o.name + ' conversation');
  const mid = el('div', 'ov-mid'), col = el('div', 'ov-col');
  col.append(log); mid.append(col); ov.append(bar, search, qnow, note, mid);

  // The Details panel, once the agent's client can fill it (offerDetails). Until then the model and context are a menu.
  const det = o.panel ? o.panel(() => openDetails(null)) : o.details ? detailsPanel({...o.details, name: o.name, onClose: () => openDetails(null), confirm: (...all) => confirmBox(ov, ...all)}) : null;
  const first = o.panel ? 'run' : 'session', tabButtons = [[stats, first], [changes, 'changes'], [keeps, 'memory']], cx = press('ov-cx', null, () => openDetails(first));
  let detOn = false, from = null;
  changes.hidden = keeps.hidden = cx.hidden = true;
  if (det) { mid.append(det.root); sub.append(cx); }
  // quiet: opened with the page, so the focus stays where it is.
  function openDetails(tab, quiet) {
    if (!det || tab && !detOn) return;
    const was = det.tab, back = !tab && det.root.contains(document.activeElement);
    if (tab && !was) from = document.activeElement;
    det.show(tab);
    for (const [b, k] of tabButtons) if (detOn) b.setAttribute('aria-pressed', String(k === tab));
    if (tab && !was && !quiet) det.focus();
    if (tab && !was && o.details) o.details.onOpen();
    if (back) (from && from.isConnected && from !== document.body && from.getClientRects().length ? from : log).focus();
  }
  for (const [b, k] of tabButtons.slice(1)) b.onclick = () => openDetails(det.tab === k ? null : k);
  // Before popMenu's own listener, which would open the menu.
  stats.addEventListener('click', (e) => { if (detOn) { e.stopImmediatePropagation(); openDetails(det.tab === first ? null : first); } }, true);

  // Shown under the transcript while the agent waits on something only its pane can answer.
  const ask = el('div', 'ov-ask'), askText = el('span'), askGo = el('button', 'ov-cb ov-pri', 'Open the pane');
  ask.hidden = true; askGo.type = 'button'; askGo.onclick = () => setPane(true);
  askText.append(el('b', null, 'Needs you at the pane.'), ' ' + o.name + ' waits for an answer there.');
  ask.append(askText, askGo); col.append(ask);

  let shareOf = '', extra = [], sessions = [], session = null, ctxItems = [], stepsOn = !!o.stepsOn, asking = false, hasPane = false, pane = null, paneOn = false;
  function setPane(on) {
    paneOn = on && hasPane;
    ov.classList.toggle('v-pane', paneOn);
    toLog.setAttribute('aria-pressed', String(!paneOn)); toPane.setAttribute('aria-pressed', String(paneOn));
    o.onView(paneOn); paintPane();
  }
  const copyPane = () => {
    if (navigator.clipboard) navigator.clipboard.writeText(pane.text()).then(() => {
      copy.textContent = 'Copied'; setTimeout(() => { copy.textContent = 'Copy text'; }, 1200);
    }).catch(() => {});
  };
  copy.onclick = copyPane; zoom.onclick = () => pane.toggleZoom();
  function paintPane() {
    const z = pane && pane.live() ? pane.zoom() : null;
    copy.hidden = !(pane && pane.live()); zoom.hidden = !z; zoom.textContent = z || '';
    paintActions();
  }
  function hits() {
    const t = q.value.trim().toLowerCase();
    let n = 0;
    for (const r of log.querySelectorAll('.ov-row.ov-in, .ov-row.ov-ag')) {
      const hit = !!t && (r.words ? r.words() : r.textContent).toLowerCase().includes(t);
      r.classList.toggle('hit', hit); n += hit;
    }
    qn.textContent = t ? n + (n === 1 ? ' match' : ' matches') : '';
  }
  const openFind = () => { search.hidden = false; q.focus(); };
  const closeFind = () => { search.hidden = true; q.value = ''; hits(); };
  q.addEventListener('input', hits);
  q.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeFind(); find.focus(); } });
  find.onclick = () => { if (search.hidden) openFind(); else closeFind(); };
  qx.onclick = () => { closeFind(); find.focus(); };
  function toggleSteps() {
    stepsOn = !!o.onSteps();
    steps.setAttribute('aria-pressed', String(stepsOn)); steps.textContent = stepsOn ? 'Hide steps' : 'Show steps';
    paintActions();
  }
  steps.onclick = toggleSteps;
  let everyOn = false;
  function toggleEvery() {
    everyOn = !!o.onEvery();
    every.setAttribute('aria-pressed', String(everyOn)); hn.hidden = everyOn || !Number(hn.textContent);
    paintActions();
  }
  every.onclick = toggleEvery;
  const sessionItems = (cls) => sessions.map((s) => ({label: s.label, cls,
    note: s.id === session ? 'current' : s.ts ? ago(Date.now() / 1000 - s.ts) : '',
    run: () => { if (s.id !== session && o.onSession) o.onSession(s.id); }}));
  function paintActions() {
    const c = 'ov-c', items = [];
    if (paneOn) {
      if (!zoom.hidden) items.push({label: zoom.textContent, cls: c, run: () => pane.toggleZoom()});
      if (!copy.hidden) items.push({label: 'Copy text', cls: c, run: copyPane});
      if (extra.length) items.push(...(items.length ? [{hr: c}] : []), ...extra);
      actions.set(items);
      return;
    }
    if (sessions.length > 1) items.push({heading: 'Session', cls: c}, ...sessionItems(c), {hr: c});
    if (detOn) items.push(...(o.panel ? [[first, 'Run details']] : TABS).map(([k, label]) => ({label, cls: 'ov-m', note: k === first ? shareOf : '', run: () => openDetails(k)})), {hr: c});
    else if (ctxItems.length) items.push(...ctxItems.map((it) => ({...it, cls: c})));
    items.push({label: 'Search', cls: c, run: openFind});
    if (o.onEvery && !every.hidden) items.push({label: everyOn ? 'Hide system events' : 'Show system events', cls: 'ov-m', run: toggleEvery});
    if (o.onSteps) items.push({label: stepsOn ? 'Hide steps' : 'Show steps', cls: 'ov-m', run: toggleSteps});
    if (extra.length) items.push({hr: c}, ...extra);
    actions.set(items);
  }
  paintActions();
  return {ov, log, col, details: det, openDetails,
    setStatus(st, label) { status.replaceChildren(chip(st, label)); },
    setTitle(text) { if (title.textContent !== text) title.textContent = title.title = text; },
    // m: {detail, host, model, tokens, limit, read, session, sessions}
    setMeta(m) {
      hz.textContent = [m.detail, m.host].filter(Boolean).join(' · '); hz.hidden = !hz.textContent;
      sessions = m.sessions || []; session = m.session || null;
      const label = (sessions.find((s) => s.id === session) || {}).label || session || '';
      sessBtn.textContent = label;
      sess.set(sessions.length > 1 ? sessionItems(null) : []);
      sessName.textContent = label; sessName.hidden = !label;
      sessName.classList.toggle('ov-solo', sessions.length <= 1);
      const known = !!m.model || m.tokens != null;
      stats.replaceChildren(m.model || '');
      const share = m.tokens != null && m.limit ? Math.round(m.tokens / m.limit * 100) : null;
      shareOf = [m.model, share != null ? share + '% of context' : m.tokens != null ? kTok(m.tokens) + ' tokens' : ''].filter(Boolean).join(', ');
      if (share != null) stats.append(m.model ? ', ' : '', el('b', null, share + '%'), meter(share));
      else if (m.tokens != null) stats.append(m.model ? ', ' : '', el('b', null, kTok(m.tokens)), ' tokens');
      stats.title = m.tokens != null ? kTok(m.tokens) + (m.limit ? ' of ' + kTok(m.limit) : '') + ' context used' : 'Model and context';
      ctxItems = known ? [{heading: m.tokens != null ? kTok(m.tokens) + (m.limit ? ' of ' + kTok(m.limit) : '') + ' context' : 'Model'},
        {text: m.model || 'Model not reported.'}] : [];
      if (m.tokens != null && m.read != null) ctxItems.push({text: 'Measured ' + ago(m.read)});
      if (det && m.details !== detOn) {
        if (!m.details) openDetails(null);
        detOn = m.details; changes.hidden = keeps.hidden = !detOn || !!o.panel;
        for (const [b, k] of tabButtons) if (detOn) b.setAttribute('aria-pressed', String(k === det.tab)); else b.removeAttribute('aria-pressed');
      }
      statsMenu.set(detOn ? [] : ctxItems);
      if (detOn) {
        statsMenu.wrap.hidden = false; stats.removeAttribute('aria-haspopup'); stats.removeAttribute('aria-expanded');
        if (!known) stats.textContent = 'Details';
        stats.setAttribute('aria-label', 'Details' + (shareOf ? ': ' + shareOf : ''));
        det.now({tokens: m.tokens, limit: m.limit, model: m.model, ...m.commands});
      } else { stats.setAttribute('aria-haspopup', 'menu'); stats.setAttribute('aria-expanded', 'false'); stats.removeAttribute('aria-label'); }
      cx.hidden = !detOn; cx.replaceChildren(...(share != null ? [shareOf.replace(' of context', ''), meter(share)] : [shareOf || 'Details']));
      cx.setAttribute('aria-label', 'Details' + (shareOf ? ': ' + shareOf : ''));
      paintActions();
    },
    setLive(...rows) { for (const row of rows) col.insertBefore(row, ask); },
    // What the agent says it is doing: a line under the header in the quick view, the status chip's tooltip in the tab.
    setNow(doing, waiting) {
      status.title = [doing, waiting].filter(Boolean).join(' ');
      if (!o.quick) return;
      qnow.hidden = !doing && !waiting;
      qnow.replaceChildren(el('b', null, 'Now'), doing + (doing && waiting ? ' ' : ''), el('span', 'w', waiting));
    },
    setNote(text) { note.textContent = text || ''; note.hidden = !text; },
    // How many system events Everything would add.
    setHidden(n) {
      hn.textContent = String(n || 0); hn.hidden = everyOn || !n;
      if (o.onEvery && every.hidden) { every.hidden = false; paintActions(); }
    },
    setActions(items) { extra = items || []; paintActions(); },
    // Whether this agent's pane can be opened here, and whether it waits for somebody at it.
    setPaneState(has, needs, asks) {
      asking = asks;
      if (has !== hasPane) {
        hasPane = has; seg.hidden = !has; ov.classList.toggle('has-pane', has);
        if (has || paneOn) setPane(paneOn);
      }
      ask.hidden = !(has && needs); ov.classList.toggle('asks', !ask.hidden || asking);
    },
    setPane,
    // The mounted pane.js view, or null.
    usePane(view) { pane = view; if (view) ov.append(view.root); paintPane(); },
    paintPane,
    refind: hits,
  };
}

const newer = (a, b) => a && a.last_beat > b.last_beat ? a : b;
export function mount(el0, ctx = {}) {
  const hostActs = !!ctx.canAct;
  ctx = {...ctx};   // from here on canAct says whether the open agent takes a message from this reader
  const standalone = !ctx.openAgent;
  const navigate = standalone ? (route) => { location.hash = '#' + encodeURIComponent(route); } : ctx.openAgent;
  const hrefOf = (route) => standalone ? '#' + encodeURIComponent(route)
    : location.hash.split('/').slice(0, 2).join('/') + '/' + encodeURIComponent(route);
  const routeNow = () => {
    if (!standalone) return ctx.agentName || '';
    try { return decodeURIComponent(location.hash.slice(1)); } catch (e) { return ''; }
  };
  const base = ctx.baseUrl || '/';
  site.ticket = ctx.ticketUrl || null;
  const summaryOf = (name) => { try { return ctx.agentSummary ? ctx.agentSummary(name) : null; } catch (e) { return null; } };
  const style = el('style', null, CSS);
  const wrap = el('div', 'adir');
  // A host that mounts the tab sizes it to the viewport (dash.py, data-fill); the standalone page scrolls instead.
  if (!standalone) wrap.dataset.fill = '';
  const listCard = el('div', 'adir-card adir-listcard'), list = el('nav', 'adir-list');
  list.setAttribute('aria-label', 'Agents');
  const empty = el('p', 'adir-empty', 'No agents registered yet.');
  const error = el('p', 'adir-sub'); error.setAttribute('role', 'status');
  const unsent = el('p', 'adir-empty adir-unsent'); unsent.setAttribute('role', 'status');
  listCard.append(unsent, list, empty, error);
  const detail = el('section', 'adir-card adir-detail');
  wrap.append(listCard, detail);
  el0.replaceChildren(style, wrap);

  let stopped = false, route = parseRoute(routeNow()), shown = null, shownMay = '', view = null, agents = [];
  let shell = null, viewStatus = null, replies = [], session = null, working = false, hermesComp = false, gone = false;
  let sessions = [], cfgInfo = {}, pane = null, nowLine = null, card = null;
  const items = new Map();
  let comp = null;
  paneNote = (text) => { if (shell) shell.setNote(text); else unsent.textContent = text; };

  function renderList() {
    empty.hidden = agents.length > 0;
    const names = new Set(agents.map((a) => a.name));
    for (const [name, it] of items) if (!names.has(name)) { it.remove(); items.delete(name); }
    for (const [i, agent] of agents.entries()) {
      let it = items.get(agent.name);
      if (!it) {
        it = el('a', 'adir-it');
        it.append(el('span', 'adir-grow'));
        it.firstChild.append(el('div', 'adir-nm'), el('div', 'adir-meta'));
        items.set(agent.name, it);
      }
      const info = describe(agent, summaryOf(agent.name));
      it.href = hrefOf(agent.name);
      it.classList.toggle('grey', agent.status === 'grey');
      it.setAttribute('aria-current', String(agent.name === route.name));
      it.querySelector('.adir-nm').textContent = agent.name;
      const label = agent.name === shown && viewStatus && !(summaryOf(agent.name) || {}).label && !needsYou(agent) ? viewStatus[1] : info.label;
      it.querySelector('.adir-meta').replaceChildren(needsYou(agent) ? el('b', null, label) : label,
        ' · ' + [(KIND[agent.kind] || agent.kind).replace(' ', '\u00a0'), agent.age >= 60 ? ago(agent.age) : ''].filter(Boolean).join(' · '));
      const at = list.children[i];
      if (at !== it) list.insertBefore(it, at || null);   // moving a link takes the keyboard focus off it
    }
  }

  function copyLink(name) {
    const url = location.origin + location.pathname + hrefOf(makeRoute(name, session));
    if (navigator.clipboard) navigator.clipboard.writeText(url).catch(() => {});
  }

  function closePane() {
    if (pane) paneLeft = pane.destroy();
    pane = null;
  }
  async function showPane(agent, mine, on) {
    closePane(); mine.usePane(null);
    if (!on) return;
    unsent.textContent = '';
    try {
      // The version the host put on this file's address: without it a page left open keeps the old pane.js after an upgrade.
      const {paneView} = await import(new URL(base + 'pane.js' + new URL(import.meta.url).search, location.href).href);
      await paneLeft;   // or keys typed now could overtake the last ones
      if (stopped || shell !== mine || pane || !mine.ov.classList.contains('v-pane')) return;
      pane = paneView({name: agent.name, url: paneBase(agent), canType: mayDo(agent, 'type', true),
        open: (signal) => paneFetch(agent, 'stream', {cache: 'no-store', signal}), pass: (signal) => panePass(agent.name, signal),
        assets: new URL(base, location.href).href, onTranscript: () => mine.setPane(false),
        onUnsent: () => paneNote('The last keys typed to ' + agent.name + ' may not have arrived. Check its pane.'),
        onChange: () => { if (pane) mine.paintPane(); }});
      mine.usePane(pane);
    } catch (err) { if (shell === mine) { mine.setPane(false); mine.setNote('The pane did not load. Reload the page to try again. ' + err.message); } }
  }

  const commandsOf = (agent) => ({can: mayDo(agent, 'compact', hostActs) && agent.can_command || [], command: agent.command,
    free: agent.status !== 'busy' && agent.status !== 'grey' && agent.compacting == null && !agent.ask});
  function updateHead(agent) {
    ctx.canAct = mayDo(agent, 'message', hostActs);
    if (!shell) return;
    const hasPane = !!(agent.pane_url && agent.pane_open && mayDo(agent, 'pane', hostActs));
    card.set(agent.ask, hasPane);
    shell.setPaneState(hasPane, paneNeeds(agent), !!agent.ask);
    const info = describe(agent, summaryOf(agent.name));
    const [state, label] = viewStatus && !(summaryOf(agent.name) || {}).label && !needsYou(agent) ? viewStatus : [info.state, info.label];
    shell.setStatus(state, label);
    shell.setMeta({detail: info.detail, host: cfgInfo.host, model: info.model || cfgInfo.model, tokens: info.tokens,
      limit: info.limit, read: info.read, details: !!agent.can_detail, commands: commandsOf(agent), session: hermesComp ? session : null, sessions: hermesComp ? sessions : []});
    shell.setNow(info.doing, info.waiting);
    nowLine.set(agent);
    if (!comp) return;
    if (hermesComp) {
      comp.update(ctx.canAct && agent.can_steer, ctx.canAct ? NO_MESSAGES(agent.name) : READ_ONLY(agent), replies, [], '');
      comp.working(working);
    } else {
      comp.update(ctx.canAct, READ_ONLY(agent), replies, agent.steer_messages, steerHint(agent));
      comp.working(interruptible(agent));
    }
  }

  async function showAgent(agent) {
    shown = agent.name; shownMay = String(agent.may); ctx.canAct = mayDo(agent, 'message', hostActs);
    comp = null; viewStatus = null; session = route.session || null; working = hermesComp = gone = false; sessions = []; cfgInfo = {};
    const live = agent.can_tail || agent.can_view;
    closePane();
    const mine = shell = viewShell({name: agent.name, stepsOn: true, back: standalone ? '#' : location.hash.split('/').slice(0, 2).join('/'),
      onSteps: live ? () => !!(view && view.toggleSteps()) : null,
      onEvery: agent.can_tail ? () => !!(view && view.toggleEvery()) : null,
      onSession: (id) => navigate(makeRoute(agent.name, id)), onView: (on) => showPane(agent, mine, on),
      details: agent.can_tail ? {onOpen: () => loadDetails(), run: (what) => agentPost(base, agent.name, 'command', {what}), insert: agent.can_steer_pull && ctx.canAct ? (text) => {
        if (mine.ov.clientWidth <= 980) mine.openDetails(null);   // there the panel lies over the box
        if (comp) comp.insert(text);
      } : null} : null});
    const loadDetails = detailsLoop(async () => {
      const response = await viewFetch(base + 'api/agents/' + encodeURIComponent(agent.name) + '/details');
      const got = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(got.error || 'HTTP ' + response.status);
      return got;
    }, () => !stopped && shell === mine && mine.details && mine.details.tab ? mine.details : null, agent.name);
    shell.setActions([{label: 'Copy link', run: () => copyLink(agent.name)}]);
    nowLine = liveLine({name: agent.name, canAct: (a) => mayDo(a, 'stop', hostActs), comp: () => comp, hermes: () => hermesComp, working: () => working});
    card = askCard({answer: (body) => agentPost(base, agent.name, 'answer', body), onPane: () => mine.setPane(true)});
    shell.setLive(nowLine.row, card.root);
    detail.classList.add('full');
    detail.setAttribute('aria-label', agent.name);
    detail.replaceChildren(shell.ov);
    if (agent.can_steer_pull) {
      comp = composer({name: agent.name, signal: ctx.signal, sink: () => view && view.note,
        ...steerOpts(base, agent.name, () => agents.find((a) => a.name === agent.name) || agent)});
    }
    if (agent.can_tail) {
      updateHead(agent);
      if (comp) shell.col.append(comp.form);
      view = tailView(shell.log, {name: agent.name, stepsOn: true, from: agent.pane_from, working: () => maybeBusy(agents.find((a) => a.name === agent.name)),
        picture: pictureFrom(base, agent.name, () => agents.find((a) => a.name === agent.name) || agent),
        url: base + 'api/agents/' + encodeURIComponent(agent.name) + '/transcript', onNow: (id) => comp && comp.now(id), onRetry: (id) => comp && comp.retry(id),
        onAgent: heard, onDoing: (d) => { nowLine.doing(d); if (mine.details) mine.details.now({todo: d.todo || []}); },
        onNote: (text) => shell.setNote(text), onPaint: () => shell.refind(), onCount: (n) => shell.setHidden(n)});
      if (comp) comp.recall(agent.steer_messages);
      return;
    }
    if (!agent.can_view) {
      updateHead(agent);
      shell.log.append(el('p', 'adir-note', !mayDo(agent, 'read', true) ? NOT_READ(agent.name) : agent.kind === 'hermes'
        ? agent.name + ' has not registered a live view, so only its presence shows here.'
        : agent.name + ' does not share its transcript, so only its presence shows here.'));
      if (comp) shell.col.append(comp.form);
      return;
    }
    // hermes with a view: transcript rows from the sidecar, and a say / stop / interrupt composer.
    const api = base + 'api/a/' + encodeURIComponent(agent.name) + '/';
    const acts = viewActions(api, () => session);
    hermesComp = true;
    comp = composer({name: agent.name, max: 8000, slash: true, signal: ctx.signal,
      send: acts.say, ...(mayDo(agent, 'stop', true) && {interrupt: acts.interrupt, stop: acts.stop})});
    shell.col.append(comp.form);
    shell.setNote('Connecting to ' + agent.name + '…');
    updateHead(agent);
    try {
      const cfgRes = await viewFetch(api + 'cfg' + (route.session ? '?session=' + encodeURIComponent(route.session) : ''));
      const cfg = await cfgRes.json();
      if (!cfgRes.ok) throw new Error(cfg.error || 'HTTP ' + cfgRes.status);
      if (shell !== mine || stopped) return;
      session = route.session || (cfg.session && cfg.session !== '*' ? cfg.session : cfg.main) || null;
      sessions = sessionList(cfg);
      cfgInfo = {host: text0(cfg.host), model: text0(cfg.model)};
      if (!session) { shell.setNote(agent.name + ' has no session yet.'); return; }
      shell.setNote('');
      view = liveView(shell.log, {name: agent.name, stepsOn: true, api, session, scroll: true, seek: route.id,
        onNote: (text) => shell.setNote(text),
        onDoing: (d) => nowLine.doing(d),
        onPaint: () => shell.refind(),
        onWork: (w) => {
          working = !!w;
          viewStatus = w ? ['run', 'Working'] : ['idle', 'Idle'];
          const current = agents.find((a) => a.name === agent.name);
          if (current) updateHead(current);
          renderList();
        }});
      updateHead(agents.find((a) => a.name === agent.name) || agent);
    } catch (err) {
      if (shell !== mine || stopped) return;
      shell.setNote('Could not open the live view: ' + err.message);
    }
  }

  function showRoute() {
    wrap.classList.toggle('picked', !!route.name);
    const agent = agents.find((a) => a.name === route.name);
    if (!route.name) {
      closePane();
      shown = null; shell = null;
      detail.classList.remove('full');
      detail.replaceChildren(el('p', 'adir-note', 'Pick an agent to see it live.'));
      return;
    }
    if (!agent) {
      if (shown !== route.name) {
        closePane(); shell = null; detail.classList.remove('full');
        detail.replaceChildren(el('p', 'adir-note', route.name + ' is not registered.'));
      } else if (shell) {
        gone = true;
        shell.setStatus('off', 'Gone'); shell.setNote(route.name + ' is not registered.');
        if (comp) comp.update(false, route.name + ' is not registered.', replies, []);
      }
      return;
    }
    if (gone && shell) { gone = false; shell.setNote(''); }
    if (shown === agent.name && shownMay !== String(agent.may)) {   // other rights by now: draw it anew, a draft stays
      if (view) { view.destroy(); view = null; }
      shown = null;
    }
    if (shown !== agent.name) showAgent(agent);
    else updateHead(agent);
  }

  const onHash = () => {
    const next = parseRoute(routeNow());
    if (next.name !== route.name || next.session !== route.session) {
      if (view) { view.destroy(); view = null; }
      shown = null;
    } else if (view && next.id && next.id !== route.id) view.seek(next.id);
    route = next;
    renderList(); showRoute();
  };
  if (standalone) window.addEventListener('hashchange', onHash);
  const onKey = (e) => {
    if (!shell || !card || e.defaultPrevented || e.repeat || e.ctrlKey || e.metaKey || e.altKey || shell.ov.classList.contains('v-pane') ||
      document.querySelector('dialog[open]') || (e.target && (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || e.target.isContentEditable))) return;
    if (card.key(e.key)) e.preventDefault();
    else if (e.key === 'd' && shell.details) { e.preventDefault(); shell.openDetails(shell.details.tab ? null : 'session'); }
  };
  document.addEventListener('keydown', onKey);
  // The open agent's own stream is quicker than the poll, whose answer may be the older one.
  function heard(agent) {
    if (!agent || agent.name !== shown) return;
    agents = agents.map((a) => a.name === agent.name ? agent : a);
    renderList(); showRoute();
  }
  const stopPoll = poller(ctx, (data, quick) => {
    agents = data.map((a) => newer(agents.find((b) => b.name === a.name), a)); replies = quick; renderList(); showRoute();
  }, error);
  showRoute();
  const cleanup = () => {
    stopped = true; stopPoll(); document.removeEventListener('keydown', onKey);
    if (standalone) window.removeEventListener('hashchange', onHash);
    closePane();
    if (view) { view.destroy(); view = null; }
  };
  if (ctx.signal) ctx.signal.addEventListener('abort', cleanup);
  return cleanup;
}

// ---- one worker run, live or finished, in the same view as an agent
// What the page knows about the run. o: {onClose(), onSession(session)}. set(run, every): every also shows what helps to
// find a fault: backend, steps and session.
function runPanel(o) {
  const root = el('aside', 'ov-det'), head = el('div', 'ov-dt'), body = el('div', 'ov-db'), shut = iconButton('ov-hb ov-ic', 'x', 'Close run details');
  root.setAttribute('aria-label', 'Run details'); root.hidden = true; body.tabIndex = 0; shut.onclick = () => o.onClose();
  head.append(el('h3', null, 'Run'), shut); root.append(head, body);
  root.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); o.onClose(); } });
  let tab = null, was = '';
  const day = (ms) => new Date(ms).toLocaleString([], {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'});
  const line = (k, v) => v == null || v === '' ? null : kv(k, v);
  const keyed = (k, node) => { node.dataset.k = k; return node; };
  function set(r, every) {
    const quiet = r.last ? (Date.now() - r.last) / 1000 : 0, last = !r.live || !r.last ? '' : quiet < 60 ? 'just now' : ago(quiet);
    const key = JSON.stringify([{...r, last}, every]);
    if (key === was) return;   // what somebody reads, or has marked to copy, stays as it is
    was = key;
    const top = body.scrollTop, at = document.activeElement, held = at && body.contains(at) && at.dataset.k;
    body.replaceChildren(...[
      part(null, r.title ? el('p', 'ov-rt' + (r.ticket || r.mr ? '' : ' on'), r.title) : null, r.ticket ? line('Ticket', keyed('ticket', link(r.ref, r.ticket))) : null, r.mr ? line('Merge request', keyed('mr', link(r.mr.label, r.mr.url))) : null),
      part('This run', line('Status', r.word + (r.why ? ': ' + r.why : '')), line('Kind of work', r.work), line('Started', r.started && day(r.started)),
        r.started && r.ended ? line('Ran for', dur(r.ended - r.started)) : null, line('Last activity', last), line('Turns', r.turns && String(r.turns)), line('Tokens', r.tokens && kTok(r.tokens))),
      part('Model', line('Model', r.model && shortModel(r.model)), line('Why this one', r.reason), line('Runs in', r.harness),
        ...(every ? [line('Backend', r.backend), line('Steps', r.steps && String(r.steps)), r.session ? line('Session', el('code', null, r.session)) : null] : [])),
      part(r.others.every((s) => s.started < r.started) ? 'Earlier sessions' : 'Other sessions', ...r.others.map((s) => {
        const b = keyed('s' + s.session, press('ov-lr', null, () => o.onSession(s))), w = el('span', 'gr');
        w.append('Started ' + day(s.started), el('small', null, [s.live ? 'Running now' : '', s.model && shortModel(s.model)].filter(Boolean).join(', '))); b.append(w);
        return b;
      }))].filter((n) => n.querySelector('.ov-kv,.ov-lr,.ov-rt.on')));
    body.scrollTop = top;
    const again = held && [...body.querySelectorAll('[data-k]')].find((n) => n.dataset.k === held);
    if (again) again.focus({preventScroll: true});
  }
  return {root, set, show(k) { tab = k; root.hidden = !k; }, get tab() { return tab; }, focus() { shut.focus(); }, now() {}};
}
const REFUSED_MS = 5000;
// ctx: {run(): the run as the page knows it now, key, url (null: no transcripts here), back, backTo, ticketUrl, signal, onSession(session),
// refused(): why there is no stream, {text, retry}, or null when the page moves on, send(text), cancel(): whether it was
// done, rerun: {state(): what running it again would do, or null, pick(model), go(): whether it was done}}.
export function mountRun(el0, ctx) {
  const wrap = el('div', 'adir run picked'), detail = el('section', 'adir-card adir-detail full');
  wrap.dataset.fill = ''; site.ticket = ctx.ticketUrl || null;
  let run = ctx.run(), view = null, doing = {}, every = false, ending = false, queued = false, over = null, retry = null, stopped = false;
  const shell = viewShell({name: run.ref, back: ctx.back, backTo: ctx.backTo, stepsOn: true, panel: (close) => runPanel({onClose: close, onSession: ctx.onSession}),
    onSteps: ctx.url ? () => !!(view && view.toggleSteps()) : null, onEvery: () => { every = !!(view && view.toggleEvery()); paint(); return every; }});
  const line = liveRow(() => confirmBox(shell.ov, 'Cancel ' + run.ref + '?', 'The worker stops now, and the ticket does not start again on its own.', 'Cancel run', async () => {
    ending = true; paint();
    if (!(await ctx.cancel())) { ending = false; paint(); }
  }, 'Keep it running'), 'Cancel run');
  const more = el('span', 'ov-again'), pickB = el('button', 'ov-hb ov-pick'), pick = popMenu(pickB, []);
  const go = press('ov-cb ov-pri', 'Run again', async () => { queued = true; paint(); if (!(await ctx.rerun.go())) { queued = false; paint(); } });
  more.append(pick.wrap, go); line.row.firstChild.append(more);
  const comp = composer({name: 'this run', key: 'run ' + ctx.key, signal: ctx.signal, sink: () => view && view.note, send: ctx.send, midTurn: true});
  shell.setLive(line.row); shell.col.append(comp.form);
  shell.setActions([{label: 'Copy link', run: () => { if (navigator.clipboard) navigator.clipboard.writeText(location.href).catch(() => {}); }}]);
  detail.setAttribute('aria-label', run.ref); detail.append(shell.ov); wrap.append(detail);
  el0.replaceChildren(el('style', null, CSS), wrap);
  function paintAgain() {
    const s = run.live ? null : ctx.rerun.state();
    if (run.live) queued = false;
    more.hidden = !s;
    if (!s) return;
    const model = s.model && shortModel(s.model);
    pickB.textContent = s.pick || (model ? 'Default, ' + model : s.loading ? 'Checking the model…' : 'Default model');
    pick.set(!s.choose ? [] : s.models.length ? [{heading: 'Model for this one run'}, {label: 'Default', note: model, run: () => { ctx.rerun.pick(null); paint(); }},
      ...s.models.map((m) => ({label: m, note: m === s.pick ? 'picked' : '', run: () => { ctx.rerun.pick(m); paint(); }}))]
      : [{text: s.why}, ...(s.pick ? [{label: 'Use the default', run: () => { ctx.rerun.pick(null); paint(); }}] : [])]);
    go.disabled = queued || s.blocked; go.textContent = queued ? 'Queued' : 'Run again';
  }
  function paint() {
    run = ctx.run();
    if (over && run.live && run.session !== over.session) { over = null; if (view) view.connect(); }   // the same ticket runs again
    shell.setTitle(run.title || ''); shell.setStatus(run.state, run.word);
    shell.setMeta({detail: run.harness, host: run.work, model: run.model && shortModel(run.model), tokens: run.tokens, details: true, commands: {}});
    shell.details.set(run, every);
    const stop = run.live && run.may.cancel, ran = run.started && run.ended ? 'after ' + dur(run.ended - run.started) : '';
    line.set({todo: doing.todo, ...(!run.live ? {state: 'idle', label: run.word + (run.ended ? ' at ' + clock(run.ended) : ''), what: ran}
      : ending ? {state: 'run', label: 'Cancelling…', stop, stopping: true}
      : run.state === 'run' ? {state: 'run', what: doing.what, since: doing.since || doing.turn, turn: doing.turn, stop}
      : {state: run.state, label: run.word, what: run.why, stop})});
    paintAgain();
    comp.form.hidden = !(run.live && run.may.message);
    comp.update(!comp.form.hidden, '', [], [], 'Enter sends. The run reads it when it gets to its next step.');
  }
  async function refused() {
    const why = await ctx.refused();
    if (stopped || !why) return;
    shell.setNote(why.text);
    if (why.retry) retry = setTimeout(() => view.connect(), REFUSED_MS);
  }
  if (ctx.url) {
    view = tailView(shell.log, {name: 'worker', url: ctx.url, stepsOn: true, working: () => run.live, onAgent() {}, onDoing: (d) => { doing = d; paint(); },
      onNote: (t) => shell.setNote(t), onPaint: () => shell.refind(), onCount: (n) => shell.setHidden(n),
      run: {onRefused: refused, onEnd: () => { over = {session: run.session}; }}});
  } else shell.log.append(el('p', 'adir-note', 'Transcripts are turned off on this broker (BROKER_STREAM_ENABLED), so only the details show.'));
  paint();
  if (detail.clientWidth > 1000) shell.openDetails('run', true);
  const tick = setInterval(paint, 1000);
  const cleanup = () => { stopped = true; clearInterval(tick); clearTimeout(retry); if (view) view.destroy(); };
  if (ctx.signal) ctx.signal.addEventListener('abort', cleanup);
  return cleanup;
}

// Fleet quick view: works on its own without opening the full view. The host's sheet header already names the agent
// and carries Full view and Close, so the view's header row carries status, harness, session and live state (the
// tools behind ···), then what it is doing and who it waits on, its newest turns in the same transcript rows as the
// tab, and the same composer. Claude Code and Codex lines come from the tail; hermes rows from its sidecar.
const QUICK_ROWS = 6;
const QUICK_CSS = BASE_CSS + `
/* The view fills the host sheet under its header, edge to edge: the sheet's .side padding is cancelled. */
.aqv{display:flex;flex-direction:column;height:min(640px,calc(100dvh - 104px));margin:-20px -24px -24px}
.aqv-sub{flex:none;margin:0;padding:8px 16px;font-size:13px;color:var(--t2)}
.aqv-sub:empty{display:none}
@media (max-width:720px){.aqv{height:calc(100dvh - 120px - env(safe-area-inset-bottom));margin:-16px}}`;

// One hermes transcript row as [who, text], or null for rows not worth a quick-view line (tool results, empty steps).
export function rowSummary(row, agentName) {
  if (!row || typeof row !== 'object') return null;
  const calls = Array.isArray(row.tool_calls) ? row.tool_calls : [];
  const images = Array.isArray(row.images) ? row.images.length : 0;
  let line = null;
  if (row.role === 'user') line = [row.sender || 'user', row.content || (images ? '[image]' : '')];
  else if (row.role === 'assistant') {
    if (row.content) line = [agentName || 'agent', row.content];
    else if (calls.length) line = ['tool', calls.map((c) => (c && (c.name || (c.function && c.function.name))) || 'tool').join(', ')];
    else if (row.reasoning) line = ['thinking', row.reasoning];
  }
  return line && line[1] ? [String(line[0]), plainText(line[1])] : null;
}

// Plain text, not markdown: keep link labels and drop **bold**, __bold__ and `code` markers.
export function plainText(s) {
  return String(s).replace(/\[([^\]\n]+)\]\([^)\s]+\)/g, '$1')
    .replace(/\*\*([^*\n]+)\*\*|__([^_\n]+)__|`([^`\n]+)`/g, (m, a, b, c) => a || b || c);
}

// Merge rows by id (a re-sent row replaces the old copy) and keep the newest `n` that have a summary.
export function tailRows(have, more, n = QUICK_ROWS) {
  const byId = new Map(have.map((r) => [r.id, r]));
  for (const r of more || []) if (r && Number.isFinite(r.id) && rowSummary(r)) byId.set(r.id, r);
  return [...byId.values()].sort((a, b) => a.id - b.id).slice(-n);
}

const base0 = (p) => String(p || '').split('/').filter(Boolean).pop() || '';
// A tool call in a few words: what ran or what it touched, never its full input.
export function toolLine(name, input) {
  const i = input && typeof input === 'object' ? input : {};
  const short = (v) => String(v).replace(/\s+/g, ' ').slice(0, 120);
  if (i.description) return [String(name), short(i.description)];
  if (i.command) return ['Ran', short(i.command)];
  const path = i.file_path || i.notebook_path || i.path;
  if (path) return [/^(Edit|MultiEdit|Write|NotebookEdit|write_file|edit_file|patch)$/.test(name) ? 'Edited'
    : /^(Read|read_file)$/.test(name) ? 'Read' : String(name), base0(path)];
  if (i.pattern) return [String(name), short(i.pattern)];
  if (i.url || i.query) return [String(name), short(i.url || i.query)];
  return [String(name), ''];
}

// ---- Claude Code and Codex tail records as transcript items: the same {kind, key, who, text, ts} items hermes rows
// give, so both kinds of agent paint through one renderer. Kinds beyond user/agent/step: channel (an inbound channel
// event), batch (the header of several held channel messages), result (a tool result, folded into its call by
// foldResults) and sys (harness bookkeeping, shown only under Everything unless it is an error).

const ENTITIES = {amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", '#39': "'"};
const unescapeAttr = (s) => String(s).replace(/&(amp|lt|gt|quot|apos|#39);/g, (m, k) => ENTITIES[k]);
function tagAttrs(s) {
  const out = {}, re = /([\w-]+)="([^"]*)"/g;
  let m;
  while ((m = re.exec(s))) out[m[1]] = unescapeAttr(m[2]);
  return out;
}
const CHANNEL_RE = /<channel\s([^>]*)>([\s\S]*?)<\/channel>/g;
const BATCH_LINE = /^--- \[(\d+)\/(\d+)\] (.*)$/;

// A channel event's time attribute ("2026-12-01 11:07:04 EST") as ms, or null when its zone is not one we know.
const ZONES = {UTC: 'Z', GMT: 'Z', EST: '-05:00', EDT: '-04:00', CST: '-06:00', CDT: '-05:00', MST: '-07:00', MDT: '-06:00',
  PST: '-08:00', PDT: '-07:00'};
export function attrTime(s) {
  const m = /^(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d(?::\d\d)?) ?([A-Z]{1,4}|[+-]\d\d:?\d\d)?$/.exec(String(s || '').trim());
  const zone = m && m[3] ? ZONES[m[3]] || (/^[+-]/.test(m[3]) ? m[3] : null) : null;
  return zone ? Date.parse(m[1] + 'T' + m[2] + zone) || null : null;
}

// One channel message as an item. a: the event's (or batch line's) attributes.
function channelItem(a, body, ts, key) {
  const t = attrTime(a.time);
  const images = String(a.image_path || '').split(',').map((p) => p.trim()).filter(Boolean);
  return {kind: 'channel', key: a.msg_id ? 'z' + a.msg_id : key, id: a.msg_id || null,
    who: String(a.sender_name || a.sender || a.source || 'channel'), sender: String(a.sender || ''),
    via: String(a.source || '').replace(/-channel$/, ''), mkind: String(a.kind || ''), channel: String(a.channel || ''), topic: String(a.topic || ''),
    text: String(body || '').trim(), images, ts: t || ts};
}

// One line of a held batch, {...attributes, "body": "..."}, or null. Masking a secret can break a line's JSON. The
// attributes come before the body, and a quote inside a value is escaped, so they can still be read on their own.
function heldLine(line) {
  const object = (s) => {
    try { const o = JSON.parse(s); return o && typeof o === 'object' && !Array.isArray(o) ? o : null; } catch (e) { return null; }
  };
  const o = object(line);
  if (o) return typeof o.body === 'string' ? {a: o, body: o.body} : null;
  const mark = ', "body": "', at = line.indexOf(mark), a = at > 0 ? object(line.slice(0, at) + '}') : null;
  const plain = {n: '\n', t: '\t', r: ''};
  return a && {a, body: line.slice(at + mark.length).replace(/"\}$/, '').replace(/\\(?:u([0-9a-f]{4})|(.))/g,
    (x, hex, c) => hex ? String.fromCharCode(parseInt(hex, 16)) : c in plain ? plain[c] : c)};
}

// The messages of a held batch as {a: attributes, body}. a: the batch's own attributes; its sender is only the newest
// message's, so text that no line claims is shown without one.
function heldParts(text, a) {
  const lines = text.split('\n'), first = lines.find((l) => /^(\{|--- \[)/.test(l)) || '', parts = [];
  const from = (own) => ({...own, source: a.source});
  if (first[0] === '{') {   // one JSON object per line; only the channel server starts a line
    for (const line of lines.slice(lines.indexOf(first))) {
      if (!line.trim()) continue;
      const p = heldLine(line) || {a: {}, body: line};
      parts.push({a: from(p.a), body: p.body});
    }
    return parts;
  }
  // Older channel servers: a header line per message. Only the next header of the announced number counts: a message can
  // hold a line that looks like one.
  let total = Number(a.count) || 0;
  for (const line of lines) {
    const b = BATCH_LINE.exec(line);
    if (b && !total) total = Number(b[2]);
    if (b && Number(b[1]) === parts.length + 1 && parts.length < total && Number(b[2]) === total) {
      parts.push({a: from(tagAttrs(b[3])), body: ''});
    } else if (parts.length) parts[parts.length - 1].body += line + '\n';
  }
  if (!parts.length && text.trim()) parts.push({a: from({}), body: text});   // no header to trust: show the text, never drop it
  return parts;
}

// Every <channel ...>BODY</channel> in a prompt as items, a batch split into a header plus one item per message.
// Empty when the text holds no channel tag.
export function channelItems(text, ts, key = 'c') {
  const out = [];
  let m, n = 0;
  CHANNEL_RE.lastIndex = 0;
  while ((m = CHANNEL_RE.exec(String(text || '')))) {
    const a = tagAttrs(m[1]), k = key + '.' + n++;
    if (a.kind !== 'batch') { out.push(channelItem(a, m[2], ts, k)); continue; }
    const parts = heldParts(m[2], a);
    out.push({kind: 'batch', key: k, n: parts.length || Number(a.count) || 0, via: String(a.source || '').replace(/-channel$/, ''), ts});
    parts.forEach((p, i) => out.push({...channelItem(p.a, p.body, ts, k + '.' + i), batch: k}));
  }
  return out;
}

// A web message the broker relayed (steer.py's broker/web_message records): one user item whose state moves
// from queued to delivered (or not delivered), and a reply when the worker answers.
function webItem(o, ts) {
  const state = ['sent', 'waking'].includes(o.state) ? 'queued' : String(o.state || 'queued');
  const item = {kind: 'user', key: 'w' + o.id, web: true, webId: String(o.id), who: 'you', source: 'web', ts,
    urgent: !!o.urgent, retry: !!o.retry, sent: {state, via: o.via, reason: o.reason, interrupt: o.interrupt, note: o.note}};
  if (Array.isArray(o.files) && o.files.length) item.files = o.files;
  if (state === 'reply') item.reply = String(o.text || '');
  else if (o.text) item.text = String(o.text);
  return item;
}

// The page's own message, back in the transcript: the pane server sent it to the agent as a direct message. from is
// the directory's pane_from {sender, prefix}. Any other channel message stays as it is, whatever its text says.
export function sentItem(it, from) {
  if (!from || it.kind !== 'channel' || it.sender !== from.sender) return it;
  const head = from.prefix ? from.prefix + '\n' : '';
  if (!it.text.startsWith(head)) return it;
  return {...webItem({id: '', state: 'delivered', via: 'wake', text: it.text.slice(head.length).trim()}, it.ts), key: it.key, id: it.id, arrived: true};
}

// One row per message sent from here: the composer's receipt and the copy the agent got become one item, whichever
// comes first. items: the view's items by key. twins: key of a copy -> key of the row it became. Returns the item to
// store. Limit: a receipt from the pane server has no bus id, so those pair on text and time.
const PAIR_MS = 120000;
export function joinSent(items, twins, it, from) {
  it = sentItem(it, from);
  const receipt = it.web && !it.arrived, row = twins.get(it.key);
  if (row && items.has(row)) return receipt ? {...items.get(row), ...it, key: row} : items.get(row);
  if (items.has(it.key) || !(receipt || it.arrived || it.kind === 'channel')) return it;
  const flat = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const pair = (r, a) => a.arrived ? flat(r.text) === flat(a.text) && Math.abs(r.ts - a.ts) < PAIR_MS
    : r.key.length > 8 && a.text.includes(r.key.slice(1));   // a wake's text names the message id
  for (const other of items.values()) {
    const r = receipt ? it : other, a = receipt ? other : it;
    if (other.paired || !r.web || r.arrived || !(a.arrived || a.kind === 'channel') || !pair(r, a)) continue;
    // A receipt that comes second still takes over the row of a wake, whose text is a frame around the message.
    twins.set(it.key, other.key);
    return a.arrived ? {...r, ...a, key: other.key, paired: true} : {...r, key: other.key, paired: true};
  }
  return it;
}

const toolTitle = (n) => {
  const p = String(n || 'tool').split('__');   // mcp__server__tool -> "server › tool"
  return p[0] === 'mcp' && p.length >= 3 ? p[1].replace(/_/g, ' ') + ' › ' + p.slice(2).join('__') : p.join('__');
};
const clipText = (s, n) => { s = String(s == null ? '' : s); return s.length > n ? s.slice(0, n) + '…' : s; };

// A Claude Code tool_use block as a step.
function useStep(b, key, ts, cwd) {
  const input = b.input && typeof b.input === 'object' ? b.input : {}, name = String(b.name || 'tool');
  const [verb, code] = toolLine(toolTitle(name), input);
  return {kind: 'step', key, verb, code, ts, callId: b.id != null ? String(b.id) : null, tool: toolTitle(name), name, input, cwd,
    cmd: typeof input.command === 'string' ? input.command.slice(0, 2000) : '', todo: todoCall(name, input), ...editOf(name, input)};
}

function blockText(c) {
  if (typeof c === 'string') return c;
  if (!Array.isArray(c)) return '';
  return c.map((x) => !x || !x.type ? '' : x.type === 'text' ? String(x.text || '') : x.type === 'tool_reference' && x.tool_name ? String(x.tool_name) : '[' + x.type + ']').filter(Boolean).join('\n');
}

// Codex events (adapters/codex.py writes {"type":"system","subtype":"codex","content":"<event json>"}).
const CODEX_QUIET = {'thread.started': 'Session started', 'turn.started': 'Turn started', 'item.started': 'Step started',
  'item.updated': 'Step updated'};
const CODEX_VERB = {command_execution: 'Ran', file_change: 'Edited', mcp_tool_call: 'Used', web_search: 'Searched the web',
  todo_list: 'Plan', reasoning: 'Thought', image_view: 'Viewed'};
function codexItems(ev, key, ts, agentName) {
  if (CODEX_QUIET[ev.type]) return [{kind: 'sys', key, label: CODEX_QUIET[ev.type], text: String(ev.item_type || ''), ts}];
  if (ev.type === 'turn.completed') {
    const u = ev.usage || {}, bits = [];
    if (Number.isFinite(u.input_tokens)) bits.push(kTok(u.input_tokens) + ' tokens read');
    if (Number.isFinite(u.output_tokens)) bits.push(kTok(u.output_tokens) + ' written');
    return [{kind: 'sys', key, label: 'Turn finished', text: bits.join(', '), ts}];
  }
  if (ev.type === 'turn.failed' || ev.type === 'error') {
    return [{kind: 'sys', key, err: true, label: ev.type === 'error' ? 'Codex error' : 'Turn failed',
      text: String(ev.message || 'No details recorded'), ts}];
  }
  if (ev.type !== 'item.completed') return [{kind: 'sys', key, label: 'codex', text: String(ev.type), ts}];
  const t = String(ev.item_type || ''), s = (v) => typeof v === 'string' && v.trim() ? v.trim() : '';
  if (t === 'agent_message' && s(ev.text)) return [{kind: 'agent', key, who: agentName || 'agent', text: s(ev.text), ts}];
  const step = {kind: 'step', key, ts, verb: CODEX_VERB[t] || 'Finished a step', code: '', callId: s(ev.id) || null, done: true};
  if (t === 'reasoning') step.text = s(ev.text);
  else if (t === 'command_execution') {
    Object.assign(step, {cmd: s(ev.command).slice(0, 2000), code: s(ev.command).split('\n')[0].slice(0, 120), input: {command: s(ev.command)}, cwd: s(ev.cwd).replace(/\/+$/, ''),
      out: clip(s(ev.output)), raw: s(ev.output), outLines: ev.output_lines || 0, exit: Number.isInteger(ev.exit_code) ? ev.exit_code : null});
    step.failed = !!step.exit || ev.failed === true;
  } else if (t === 'file_change') {
    const files = (Array.isArray(ev.files) ? ev.files.map((f) => f && (f.path || f.file)) : ev.paths || []).filter(Boolean);
    step.code = files.map((f) => base0(f)).join(', ');
    const patches = (Array.isArray(ev.files) ? ev.files : []).filter((f) => f && typeof f.diff === 'string' && f.diff);
    if (patches.length) step.patches = patches;
  } else if (t === 'todo_list' && Array.isArray(ev.todo)) {
    step.code = ev.todo.filter((i) => i && i.done).length + ' of ' + ev.todo.length + ' done';
    step.todo = {list: todoList(ev.todo.map((i) => i && {content: i.text, status: i.done ? 'completed' : i.now ? 'in_progress' : 'pending'}))};
    step.out = ev.todo.map((i) => (i && i.done ? '✓ ' : '○ ') + String(i && i.text || '')).join('\n');
  } else if (t === 'mcp_tool_call') step.code = s(ev.tool);
  else if (t === 'web_search') step.code = s(ev.query);
  else if (t === 'image_view') step.code = base0((ev.paths || [])[0] || '');
  if (ev.failed === true && t !== 'command_execution') Object.assign(step, {failed: true, out: clip(s(ev.output)), raw: s(ev.output)});
  return [step];
}

// Who wrote a prompt in a Claude Code transcript? Never "you" by default: a prompt typed in the pane may come from a
// launcher or another tool just as well. Only what was sent from this page is yours.
const TYPED = {who: 'pane', source: 'typed'};
// viewer/clients/tmux_turn.py types this line to start a turn for a waiting message (PROMPT there). Limit: a line changed
// with --prompt shows as typed in the pane.
const RESUME_LINE = 'New message from the Agents tab: read it first.';
// null: a prompt. Otherwise the item for a line the harness or our own client wrote.
function madeUp(o, text, key, ts) {
  if (/^\[Request interrupted by user[^\]]*\]$/.test(text)) return {kind: 'note', key, text: 'Interrupted', ts};
  const origin = o.origin && o.origin.kind;
  if (o.isMeta || o.isCompactSummary || o.promptSource === 'system' || (origin ? origin !== 'human' : /^</.test(text)) || text === RESUME_LINE) {
    return {kind: 'sys', key, label: o.isCompactSummary ? 'summary' : 'harness', text: clipText(text, 400), ts};
  }
  return null;
}

// One tail record (a Claude Code jsonl line, a projected Codex event, or a broker web message) as items. key
// prefixes the items' keys; the view passes the record's position.
export function recordItems(o, agentName, key = 'k') {
  if (!o || typeof o !== 'object' || o.isSidechain) return [];
  const ts = Date.parse(o.timestamp || '') || null, type = typeof o.type === 'string' ? o.type : '';
  if (type === 'broker' && o.subtype === 'web_message' && typeof o.id === 'string') return [webItem(o, ts)];
  if (type === 'system' && o.subtype === 'codex') {
    let ev = null;
    try { ev = JSON.parse(o.content); } catch (e) { ev = null; }
    if (ev && typeof ev === 'object' && typeof ev.type === 'string') return codexItems(ev, key, ts, agentName);
  }
  const att = o.attachment && typeof o.attachment === 'object' ? o.attachment : null;
  if (type === 'attachment' && att && att.type === 'queued_command' && typeof att.prompt === 'string') {
    const origin = att.origin && att.origin.kind;
    const inbound = origin === 'channel' || /^\s*<channel\s/.test(att.prompt) ? channelItems(att.prompt, ts, key) : [];
    if (origin === 'channel' || inbound.length) return inbound;   // some runners queue one without naming its origin
    if (origin === 'human' || att.commandMode === 'prompt') {
      const text = att.prompt.trim();
      return [madeUp({origin: {kind: 'human'}}, text, key, ts) || {kind: 'user', key, ...TYPED, text, ts}];
    }
  }
  if (type === 'user' || type === 'assistant') {
    const m = o.message && typeof o.message === 'object' ? o.message : {};
    const blocks = typeof m.content === 'string' ? [{type: 'text', text: m.content}] : Array.isArray(m.content) ? m.content : [];
    const err = !!(o.isApiErrorMessage || o.error), out = [], cwd = text0(o.cwd).replace(/\/+$/, '');
    blocks.forEach((b, i) => {
      if (!b || typeof b !== 'object') return;
      const k = key + '.' + i, text = typeof b.text === 'string' ? b.text.trim() : '';
      if (b.type === 'text' && text) {
        if (type === 'assistant') out.push({kind: 'agent', key: k, who: agentName || 'agent', text, ts, err});
        else if (/^<channel\s/.test(text) || (o.origin && o.origin.kind === 'channel')) out.push(...channelItems(text, ts, k));
        else out.push(madeUp(o, text, k, ts) || {kind: 'user', key: k, ...TYPED, text, ts});
      } else if (b.type === 'tool_use') out.push(useStep(b, k, ts, cwd));
      else if (b.type === 'tool_result') {
        out.push({kind: 'result', key: k, callId: b.tool_use_id != null ? String(b.tool_use_id) : null, ts,
          ...toolResult({content: blockText(b.content), is_error: b.is_error === true}),
          ...(/^(user-rejected|interrupted)$/.test(o.toolDenialKind || '') && {stopped: true, failed: false})});
      } else if (b.type === 'thinking' || b.type === 'redacted_thinking') {
        out.push({kind: 'step', key: k, verb: 'Thought', text: String(b.thinking || ''), ts});
      } else if (b.type !== 'text') out.push({kind: 'sys', key: k, label: type + ' · ' + String(b.type || '?'), text: '', ts});
    });
    return out;
  }
  if (type === 'system' || type === 'summary') {
    const text = typeof o.content === 'string' ? o.content : String(o.summary || o.subtype || '');
    return [{kind: 'sys', key, label: o.subtype ? type + ' · ' + o.subtype : type, text: clipText(text, 400), ts, rec: o,
      err: o.level === 'error' || /error/i.test(String(o.subtype || ''))}];
  }
  const nested = o[type] && typeof o[type] === 'object' && typeof o[type].type === 'string' ? ' · ' + o[type].type : '';
  return [{kind: 'sys', key, label: (type || 'record') + nested, text: '', ts, rec: o[type] && typeof o[type] === 'object' ? o[type] : o}];
}

// Fold result items into the step whose call they answer (adds out, exit, failed and ms), and drop them. A result
// with no matching call stays as a step of its own.
export function foldResults(items) {
  const calls = new Map(), out = [];
  for (const it of items || []) {
    if (!it) continue;
    if (it.kind === 'step' && it.callId) calls.set(it.callId, it);
    if (it.kind !== 'result') { out.push(it); continue; }
    const step = it.callId && calls.get(it.callId);
    const res = {out: it.out, raw: it.raw, exit: it.exit, failed: it.failed, stopped: it.stopped, also: it.also};
    if (step) Object.assign(step, res, {ms: Number.isFinite(it.ts) && Number.isFinite(step.ts) ? Math.max(0, it.ts - step.ts) : null});
    else out.push({kind: 'step', key: it.key, verb: 'Tool result', code: '', ts: it.ts, ...res});
  }
  return out;
}

export function quickView(el0, agentName, ctx = {}) {
  const hostActs = !!ctx.canAct;
  ctx = {...ctx};   // as in mount()
  const base = ctx.baseUrl || '/';
  site.ticket = ctx.ticketUrl || null;
  const api = base + 'api/a/' + encodeURIComponent(agentName) + '/';
  const summaryOf = () => { try { return ctx.agentSummary ? ctx.agentSummary(agentName) : null; } catch (e) { return null; } };
  let stopped = false, started = false, session = null, running = false, agent = null, gone = false,
    replies = [], comp = null, mode = null, feed = null, cfgInfo = {}, shownMay = '', shell, nowLine, card;
  const controller = new AbortController();
  const acts = viewActions(api, () => session);
  const wrap = el('div', 'aqv');
  // Presence errors (the poller clears its own on every success) stay apart from stream notes.
  const error = el('p', 'aqv-sub');
  error.setAttribute('role', 'status');
  // An empty view. The next show() fills it.
  function frame() {
    if (feed) { feed.destroy(); feed = null; }
    started = running = false; session = comp = mode = null; cfgInfo = {};
    shell = viewShell({name: agentName, quick: true,
      onSteps: () => !!(feed && feed.toggleSteps()),
      onEvery: () => !!(feed && feed.toggleEvery && feed.toggleEvery())});
    nowLine = liveLine({name: agentName, canAct: (a) => mayDo(a, 'stop', hostActs), comp: () => comp, hermes: () => mode === 'view', working: () => running});
    card = askCard({answer: (body) => agentPost(base, agentName, 'answer', body)});
    shell.setLive(nowLine.row, card.root);
    shell.col.insertBefore(error, shell.log);
    wrap.replaceChildren(shell.ov);
  }
  frame();
  el0.replaceChildren(el('style', null, QUICK_CSS), wrap);

  function paintSummary() {
    const info = describe(agent, summaryOf());
    // Without a status from the host, the sidecar's own run state is the better signal than directory presence.
    const [state, label] = running && !(summaryOf() || {}).label && !needsYou(agent) ? ['run', 'Working'] : [info.state, info.label];
    shell.setStatus(state, label);
    shell.setMeta({detail: info.detail, host: cfgInfo.host, model: info.model || cfgInfo.model, tokens: info.tokens,
      limit: info.limit, read: info.read, session, sessions: []});
    shell.setNow(info.doing, info.waiting);
    nowLine.set(agent); card.set(agent && agent.ask, false); shell.setPaneState(false, false, !!(agent && agent.ask));
  }

  function paintComposer() {
    if (!comp || !agent) return;
    ctx.canAct = mayDo(agent, 'message', hostActs);
    const ok = !!ctx.canAct && (mode === 'tail' ? agent.can_steer_pull : agent.can_steer);
    comp.update(ok, ctx.canAct ? NO_MESSAGES(agentName) : READ_ONLY(agent),
      replies, agent.steer_messages, mode === 'tail' ? steerHint(agent) : '');
    comp.working(mode === 'view' ? running : interruptible(agent));
  }

  // Claude Code / Codex: the tail stream, the newest few turns.
  function startTail() {
    mode = 'tail';
    feed = tailView(shell.log, {name: agentName, from: agent.pane_from, working: () => maybeBusy(agent), picture: pictureFrom(base, agentName, () => agent),
      url: base + 'api/agents/' + encodeURIComponent(agentName) + '/transcript',
      onAgent: (a) => { if (a && !stopped) { agent = a; show(); } }, onDoing: (d) => nowLine.doing(d),
      limit: QUICK_ROWS, onNow: (id) => comp && comp.now(id), onRetry: (id) => comp && comp.retry(id),
      onNote: (text) => shell.setNote(text), onPaint: () => shell.refind(), onCount: (n) => shell.setHidden(n)});
  }

  // hermes: the sidecar's event stream, through this module's proxy, in the tab's own renderer.
  async function startView() {
    mode = 'view';
    const mine = shell;
    try {
      const r = await viewFetch(api + 'cfg', {signal: controller.signal});
      const cfg = await r.json();
      if (!r.ok) throw new Error(cfg.error || 'HTTP ' + r.status);
      if (stopped || shell !== mine) return;
      session = cfg.session && cfg.session !== '*' ? cfg.session : cfg.main;
      cfgInfo = {host: text0(cfg.host), model: text0(cfg.model)};
      if (agent) paintSummary();
      if (!session) { shell.setNote(agentName + ' has no session yet.'); return; }
      feed = liveView(shell.log, {name: agentName, api, session, limit: QUICK_ROWS, scroll: true, empty: 'Nothing said yet.',
        onNote: (text) => shell.setNote(text),
        onDoing: (d) => nowLine.doing(d),
        onPaint: () => shell.refind(),
        onWork: (w) => { running = !!w; if (agent) paintSummary(); paintComposer(); }});
    } catch (err) {
      if (!stopped && shell === mine) shell.setNote('Live view unavailable: ' + err.message);
    }
  }

  function show() {
    if (started && shownMay !== String(agent.may)) frame();   // other rights by now: draw it anew, a draft stays
    if (!started) {
      started = true; shownMay = String(agent.may);
      if (agent.can_tail) startTail();
      else if (agent.can_view) startView();
      else shell.setNote(mayDo(agent, 'read', true) ? agentName + ' does not share its transcript, so only its presence shows here.' : NOT_READ(agentName));
      if (agent.can_steer_pull && mode === 'tail') {
        comp = composer({name: agentName, signal: controller.signal, sink: () => feed && feed.note,
          ...steerOpts(base, agentName, () => agent)});
        comp.recall(agent.steer_messages);
      } else if (mode === 'view') {
        comp = composer({name: agentName, max: 8000, slash: true, signal: controller.signal,
          send: acts.say, ...(mayDo(agent, 'stop', true) && {interrupt: acts.interrupt, stop: acts.stop})});
      }
      if (comp) shell.col.append(comp.form);
    }
    paintSummary();
    paintComposer();
  }

  const stopPoll = poller(ctx, (agents, quick) => {
    const found = agents.find((a) => a.name === agentName);
    agent = found ? newer(agent, found) : null;
    replies = quick;
    if (!agent) {
      gone = true;
      shell.setStatus('off', 'Gone'); shell.setNote(agentName + ' is not registered.');
      return;
    }
    if (gone) { gone = false; shell.setNote(''); }
    show();
  }, error);

  const cleanup = () => {
    if (stopped) return;
    stopped = true; stopPoll(); controller.abort();
    if (feed) { feed.destroy(); feed = null; }
  };
  if (ctx.signal) ctx.signal.addEventListener('abort', cleanup);
  return cleanup;
}
