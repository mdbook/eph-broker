// Made-up people, agents and tickets. Nothing here is real.
const DAY = 864e5, NOW = Date.now(), at = (days) => { const d = new Date(NOW + days * DAY); d.setHours(23, 59, 0, 0); return d.getTime(); };
const PERMS = [
  ['Agents', 'agents', [
    ['agents.see', 'See it', 'Name, status, model and what it is working on'],
    ['agents.read', 'Read its transcript', 'Also its details panel and pictures'],
    ['agents.message', 'Message it', 'Text and pictures'],
    ['agents.stop', 'Stop it', 'Ends the current turn, also to send a message now'],
    ['agents.compact', 'Compact or clear it', ''],
    ['agents.answer', 'Answer its questions', 'Can approve a command the agent asks about', 'A yes here can let the agent run a command that changes or deletes things.'],
    ['agents.pane', 'Watch the live pane', 'The terminal as it is, nothing left out', 'The transcript hides passwords it finds. The live terminal hides nothing.'],
    ['agents.type', 'Type into the pane', 'As good as a shell on that agent’s account', 'Whoever may type can run any command as that agent, without being asked again.']]],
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
    ['broker.roles', 'Manage access', 'As good as Admin', 'Whoever may change access can give themself everything else.']]]];
const ALLP = PERMS.flatMap((g) => g[2].map((p) => p[0]));
const NEEDS = {'agents.read': 'agents.see', 'agents.message': 'agents.see', 'agents.stop': 'agents.see', 'agents.compact': 'agents.see', 'agents.answer': 'agents.see',
  'agents.pane': 'agents.see', 'agents.type': 'agents.pane', 'work.read': 'work.see', 'work.message': 'work.see', 'work.cancel': 'work.see', 'work.rerun': 'work.see',
  'work.front': 'work.see', 'work.model': 'work.rerun'};
const OPER = ALLP.filter((p) => !['agents.answer', 'agents.pane', 'agents.type', 'broker.pause', 'broker.settings', 'broker.modules', 'broker.log', 'broker.roles'].includes(p));
const freshRoles = () => [
  {id: 'admin', name: 'Admin', built: 1, about: 'Everything, on everything', perms: ALLP.slice()},
  {id: 'operator', name: 'Operator', built: 1, about: 'Runs the day: message, stop, cancel, rerun', perms: OPER.slice()},
  {id: 'read-only', name: 'Read-only', built: 1, about: 'Sees and reads, changes nothing', perms: ['agents.see', 'agents.read', 'work.see', 'work.read', 'broker.usage']},
  {id: 'status-only', name: 'Status only', about: 'Names and status, no transcripts', perms: ['agents.see', 'work.see']},
  {id: 'pilot', name: 'Pilot', about: 'Operator who may also answer and type', perms: OPER.concat(['agents.answer', 'agents.pane', 'agents.type'])}];
const AGENTS = [
  {name: 'atlas', box: 'den', role: 'Research', st: 'run', word: 'Working, 4m', model: 'opus 5.6', now: 'Comparing three backup tools'},
  {name: 'harbor', box: 'attic', role: 'Backups', st: 'idle', word: 'Idle', model: 'sonnet 5.6', now: 'Nightly copy finished', fresh: 1},
  {name: 'juniper', box: 'den', role: 'Planner', st: 'run', word: 'Working, 12m', model: 'gpt-6.1', now: 'Splitting the garden site into tasks'},
  {name: 'kestrel', box: 'attic', role: 'Builder', st: 'ask', word: 'Needs an answer', model: 'opus 5.6', now: 'Wants to run a database migration'},
  {name: 'maple', box: 'attic', role: 'Tester', st: 'run', word: 'Working, 1m', model: 'sonnet 5.6', now: 'Checking the search page on phones'},
  {name: 'willow', box: 'den', role: 'Household', st: 'idle', word: 'Idle', model: 'opus 5.6', now: 'Waiting for the next bill'}];
const RUNS = [
  {id: 9101, title: 'Add search to the garden site', kind: 'code', repo: 'garden-site', st: 'run', word: 'Running', model: 'sonnet 5.6', time: '2m 00s', tok: '12k'},
  {id: 9102, title: 'Review the new color tokens', kind: 'review', repo: 'garden-site', st: 'run', word: 'Running', model: 'opus 5.6', time: '3m 10s', tok: '20k'},
  {id: 9103, title: 'Give willow read access to the bills folder', kind: 'general', repo: 'house-docs', st: 'run', word: 'Running', model: 'sonnet 5.6', time: '4m 05s', tok: '28k', names: 'willow'},
  {id: 9104, title: 'Update the backup guide', kind: 'docs', repo: 'house-docs', st: 'wait', word: 'Waiting', model: '-', time: '-', tok: '-'},
  {id: 9106, title: 'Sort this morning’s email', kind: 'email', repo: '', st: 'run', word: 'Running', model: 'haiku 5.5', time: '1m 12s', tok: '9k'},
  {id: 9105, title: 'Fix the login test', kind: 'code', repo: 'tool-shed', st: 'fail', word: 'Failed', model: 'opus 5.6', time: '9m 41s', tok: '71k'}];
const KINDS = ['email', 'general', 'research'], REPOS = ['garden-site', 'house-docs', 'tool-shed'], BOXES = ['attic', 'den'];
const all = (...except) => ({mode: 'all', hide: except, pick: []}), some = (...pick) => ({mode: 'some', hide: [], pick}), none = () => ({mode: 'none', hide: [], pick: []});
const rule = (role, agents = all(), work = all(), until = null) => ({role, agents, work, until});
const WHO = {
  'g:broker-admins': {people: ['kim']}, 'g:staff': {people: ['robin', 'sam']}, 'g:friends': {people: ['alex', 'jo', 'robin']}, 'g:night-shift': {people: ['sam']},
  'p:alex': {groups: ['friends'], seen: '2 hours ago'}, 'p:jo': {groups: ['friends'], seen: 'yesterday'}, 'p:kim': {groups: ['broker-admins'], seen: 'now'},
  'p:robin': {groups: ['friends', 'staff'], seen: '20 min ago'}, 'p:sam': {groups: ['night-shift', 'staff'], seen: '3 days ago'},
  't:wall-screen': {seen: '1 min ago'}, 'x:anyone': {}, 'x:local': {}};
const freshRules = () => ({
  'g:broker-admins': [rule('admin')],
  'g:staff': [rule('operator', all('willow'))],
  'g:friends': [rule('read-only', all('juniper', 'willow'), none())],
  'g:night-shift': [rule('pilot', some('box:attic'), none(), at(13))],
  'p:alex': [rule('operator', none(), some('repo:garden-site'), at(30))],
  'p:jo': [rule('operator', some('maple'), none(), at(-1))],
  'p:kim': [], 'p:robin': [], 'p:sam': [],
  't:wall-screen': [rule('status-only', all('willow'), all())],
  'x:anyone': [], 'x:local': []});
const LOG = [
  ['access', '12 min ago', 'kim', 'hid juniper from friends', 'Agents: all except willow', 'Agents: all except juniper, willow'],
  ['refused', '40 min ago', 'alex', 'tried to message atlas', '', 'Read-only has no \u201cMessage it\u201d. Nothing was sent.'],
  ['action', '1 hour ago', 'robin', 'reran ticket 9105', '', 'Model: opus 5.6'],
  ['access', '2 hours ago', 'kim', 'gave alex Operator on repo garden-site', 'No role of their own', 'Ends in 30 days'],
  ['access', 'Yesterday', 'rules file', 'was edited by hand on the host', 'staff: Read-only', 'staff: Operator'],
  ['access', 'Yesterday', 'broker', 'ended jo’s Operator on maple', 'Operator on maple', 'The end date had passed'],
  ['action', '2 days ago', 'sam', 'stopped harbor', '', ''],
  ['access', '3 days ago', 'kim', 'made the role Pilot', '', 'Operator, plus answer questions, watch and type into the pane']];
const freshLog = () => LOG.map((r) => r.slice());
