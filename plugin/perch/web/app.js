// The Perch page: it shows what the server sends and posts what the owner types.
// Text from a window only ever goes in as text, never as HTML.

const STATES = { working: 'Working', idle: 'Idle', waiting: 'Waiting on you' };
const ANSWER = { // what to do about a card from a window
  box: 'Answer in its window',
  plan: 'Answer in its window',
  ask: 'Answer in its window',
  permission: 'Answer in its window. Goes away once Claude goes on.',
  blocked: 'Answer in its window. If you say no there, press Clear here.',
  stopped: 'Look in its window',
};
const POSTS = { // when posts don't reach a window by themselves
  typing: 'Gets posts only when you type there.',
  never: 'Gets posts once you type something there.',
};
const SWITCHES = { // on each window's card: the name, and what it means
  alone: [
    'Works alone',
    'May push, merge and delete files of its project without asking you, even after a post. ' +
      'For a window in your home folder, that is every project in there. If a project goes live ' +
      'on a push or a merge, that happens too. Everything else still asks.',
  ],
  private: ['Private', 'A private window shows only its name and state, no posts.'],
};
const REACTIONS = ['👍', '🎉', '😂', '👏', '❤️', '👀', '🙏', '🔥'];
const POST_MAX = 500;
const TOP = 100; // posts the server sends by itself
const MORE = 50; // posts for each "Show older"
const QUIET = 40_000; // the server says something every 15 seconds, so after this it hangs
const PATIENCE = 10_000; // a question gets no alert while someone may be answering it already
const REACH = 500; // for so long a click can still be meant for a card that just went away

const ONLY_HERE = { redirect: 'error', cache: 'no-store' }; // for every request

const $ = (id) => document.getElementById(id);
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

let key = ''; // signs what this page asks; it ends when Perch stops
let connected = true; // Perch is on the line; the page just came from there
let lost = false; // the page says that Perch stopped
let state = null; // the newest answer

// talking to Perch

class Refused extends Error {}

/** One request. Throws Refused, with words to show, or another error when Perch isn't there.
 *
 *  Once Perch stops, another program can take its port. So the page never sends its key: it signs
 *  what it asks, and believes only an answer that is signed too. */
async function call(path, body, options = { signal: AbortSignal.timeout(5_000) }) {
  if (!key) throw new Error('no key');
  const method = body ? 'POST' : 'GET';
  const url = new URL(`/api/page/${path}`, location.href);
  const sent = body ? JSON.stringify(body) : '';
  if (sent.length > 20_000) throw new Refused('That is too much at once.');
  const nonce = crypto.randomUUID();
  const signed = await sign(`${method} ${url.pathname}${url.search} ${nonce} ${sent}`);
  const headers = { 'X-Perch': `${nonce} ${signed}` };
  const reply = await fetch(url, {
    ...ONLY_HERE,
    ...options,
    method,
    headers,
    body: sent || undefined,
  });
  if (reply.headers.get('X-Perch') !== (await sign(`answer ${nonce}`))) {
    throw new Error('not the Perch that let this page in');
  }
  if (reply.ok && path === 'live') return reply;
  const said = await reply.json();
  if (!reply.ok) throw new Refused(said.error);
  return said;
}

async function sign(text) {
  const bytes = (words) => new TextEncoder().encode(words);
  const hmac = { name: 'HMAC', hash: 'SHA-256' };
  const mine = await crypto.subtle.importKey('raw', bytes(key), hmac, false, ['sign']);
  const signed = new Uint8Array(await crypto.subtle.sign('HMAC', mine, bytes(text)));
  return [...signed].map((byte) => byte.toString(16).padStart(2, '0')).join('');
}

/** The code in the address works once. This tab then keeps the key, so it can be reloaded. Not in
 *  its storage, because some browsers are told to give a page none. */
async function enter() {
  const code = location.hash.slice(1);
  key = history.state?.key ?? '';
  if (!code) return;
  const body = JSON.stringify({ code });
  const reply = await fetch('/api/page/enter', { ...ONLY_HERE, method: 'POST', body });
  const said = await reply.json();
  if (reply.ok) key = said.key;
  history.replaceState({ key }, '', '/');
  if (!key) throw new Refused(said.error);
}

async function start() {
  let first;
  try {
    await enter();
    first = await call('state');
  } catch (e) {
    $('locked').hidden = false;
    if (e instanceof Refused) $('locked').querySelector('.problem').textContent = e.message;
    return;
  }
  draw(first);
  others = new BroadcastChannel('perch');
  others.onmessage = ({ data }) => hear(data);
  follow();
  refresh();
  setInterval(refresh, 30_000); // some things change only because time passes
  setInterval(drawAges, 10_000);
}

let others = null; // the other open Perch pages in this browser

function hear(news) {
  connected = news !== 'dropped';
  if (news !== 'here' || lost) refresh();
}

function tell(news) {
  others.postMessage(news);
  hear(news);
}

/** Hold the line on which Perch says that something changed. One page does it for all of them,
 *  because a browser allows six connections to one address. */
async function follow() {
  const decoder = new TextDecoder();
  let wait = 1_000;
  const hold = async () => {
    const line = new AbortController();
    let quiet = setTimeout(() => line.abort(), QUIET);
    try {
      const reader = (await call('live', undefined, { signal: line.signal })).body.getReader();
      for (let part = await reader.read(); !part.done; part = await reader.read()) {
        clearTimeout(quiet);
        quiet = setTimeout(() => line.abort(), QUIET);
        wait = 250;
        tell(decoder.decode(part.value).includes('data:') ? 'changed' : 'here');
      }
    } catch {
      // refresh() shows it when it lasts
    }
    clearTimeout(quiet);
    line.abort(); // an answer that wasn't Perch's may still be open
    tell('dropped');
  };
  for (;;) {
    await navigator.locks.request('perch', hold).catch(hold); // without storage there are no locks
    await sleep(wait);
    wait = Math.min(2 * wait, 30_000);
  }
}

let busy = false;
let again = false;

/** Get the state and show it, until there is no more news and Perch answers. */
async function refresh() {
  again = true;
  if (busy) return;
  busy = true;
  let answered = Date.now();
  while (again) {
    again = false;
    const next = connected ? await call('state').catch(() => null) : null;
    if (next) {
      answered = Date.now();
      setLost(false);
      draw(next);
      await sleep(100);
    } else {
      again = true;
      if (Date.now() - answered > 1_000) setLost(true); // a short break is no news
      await sleep(connected ? 1_000 : 200);
    }
  }
  busy = false;
}

function setLost(on) {
  if (on === lost) return;
  lost = on;
  document.body.classList.toggle('lost', on);
  const words = [
    el('b', {}, 'Perch stopped. This page may be out of date.'),
    ' To go on, type ',
    el('code', {}, '! perch open'),
    ' in a Claude window.',
  ];
  $('notice').replaceChildren(...(on ? words : []));
}

/** Do what was clicked or typed. When it can't be done, say why in `problem`. */
async function act(path, body, problem = $('notice')) {
  const say = (words) => {
    if (problem !== $('notice') || !lost) problem.textContent = words; // that bar says it already
  };
  try {
    if (!connected) throw new Refused('Perch stopped. Nothing was sent.');
    await call(path, body);
    say('');
    return true;
  } catch (e) {
    const unsure = body.once
      ? 'No answer from Perch. You can send it again. It will not be posted twice.'
      : 'No answer from Perch. Check whether it worked before you try again.';
    say(e instanceof Refused ? e.message : unsure);
    return false;
  }
}

// building blocks

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name in node) node[name] = value;
    else node.setAttribute(name, value);
  }
  node.append(...children.filter((child) => child));
  return node;
}

/** `does` names what a control is for, so it can be found again after its card was redrawn. */
function button(does, label, onclick, props = {}) {
  const node = el('button', { type: 'button', onclick, ...props }, label);
  node.dataset.does = does;
  return node;
}

function summary(does, props, ...children) {
  const node = el('summary', props, ...children);
  node.dataset.does = does;
  return node;
}

/** A window keeps its colour for as long as it keeps its emoji. */
function colour(emoji) {
  return `c${[...emoji].reduce((sum, sign) => sum + sign.codePointAt(0), 0) % 9}`;
}

function avatar(emoji, tint = colour(emoji)) {
  return el('span', { className: `avatar ${tint}`, 'aria-hidden': 'true' }, emoji);
}

function ago(at) {
  const minutes = Math.floor((Date.now() / 1000 - at) / 60);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes}m`;
  return minutes < 1440 ? `${Math.floor(minutes / 60)}h` : `${Math.floor(minutes / 1440)}d`;
}

function age(at) {
  const then = new Date(at * 1000);
  const props = { dateTime: then.toISOString(), title: then.toLocaleString(), 'aria-live': 'off' };
  return el('time', props, ago(at));
}

function drawAges() {
  for (const time of document.querySelectorAll('time')) {
    const now = ago(Date.parse(time.dateTime) / 1000);
    if (time.textContent !== now) time.textContent = now;
  }
}

const drawn = new WeakMap(); // element: what it shows
let hop = false; // new cards and posts hop in; not when a list is first filled
let moved = -Infinity; // when a card last left "Needs you", and the ones below it moved up

/** Make a list show these items. What didn't change keeps its element. What did change gets a new
 *  one in the same place, still open if it was open and still in use if it was in use. */
function keep(list, items, build, empty) {
  const settled = steady(list);
  if (!items.length) items = [{ id: 'none' }];
  const old = new Map([...list.children].map((node) => [node.dataset.id, node]));
  const nodes = items.map((item) => {
    const had = old.get(String(item.id));
    const shows = JSON.stringify(item) + (item.id === 'none' ? empty : '');
    if (had && drawn.get(had) === shows) return had;
    const node = item.id === 'none' ? el('p', { className: 'none' }, empty) : build(item);
    node.dataset.id = item.id;
    drawn.set(node, shows);
    if (had) replace(had, node);
    else if (hop) node.classList.add('new');
    return node;
  });
  const stay = new Set(nodes);
  const gone = [...list.children].filter((node) => !stay.has(node));
  const used = gone.find((node) => node.contains(document.activeElement));
  let next = used;
  while (next && !stay.has(next)) next = next.nextElementSibling;
  gone.forEach((node) => node.remove());
  if (gone.length && list === $('asks')) moved = performance.now();
  nodes.forEach((node, i) => {
    if (list.children[i] !== node) list.insertBefore(node, list.children[i] ?? null);
  });
  settled();
  if (used) settle(next ?? list.lastElementChild);
}

/** What someone is reading stays in its place when something comes or goes above it. Safari needs
 *  help with that, others do it by themselves. Call what this returns after the change. */
function steady(list) {
  const box = [$('app'), list.closest('section')].find((one) => one.scrollTop > 0);
  if (!box || CSS.supports('overflow-anchor', 'auto')) return () => {};
  const edge = box.getBoundingClientRect().top;
  const seen = [...box.querySelectorAll('[data-id]')]
    .map((node) => [node.parentElement, node.dataset.id, node.getBoundingClientRect()])
    .filter(([, , { bottom }]) => bottom > edge);
  return () => {
    for (const [parent, id, { top }] of seen) {
      const now = [...parent.children].find((node) => node.dataset.id === id);
      if (now) return void (box.scrollTop += now.getBoundingClientRect().top - top);
    }
  };
}

/** Put the cursor on a card, not on a button in it: a key that is still down would press it. */
function settle(card) {
  card.tabIndex = -1;
  card.focus({ preventScroll: true });
}

function replace(had, node) {
  const open = [...had.querySelectorAll('details')].map((details) => details.open);
  node.querySelectorAll('details').forEach((details, i) => (details.open = open[i] ?? false));
  const does = had.contains(document.activeElement) && document.activeElement.dataset.does;
  had.replaceWith(node);
  if (does) {
    const controls = [...node.querySelectorAll('[data-does]')];
    (controls.find((control) => control.dataset.does === does) ?? controls[0])?.focus({
      preventScroll: true,
    });
  }
}

// the left column

let known = null; // the questions seen so far; only a new one raises an alert

const late = (event) => performance.now() - moved < REACH && event.stopPropagation();
$('asks').addEventListener('click', late, true);

function draw(next) {
  hop = state !== null;
  state = next;
  $('app').hidden = false;
  document.title = state.asks.length ? `(${state.asks.length}) Perch` : 'Perch';
  const windows = new Map(state.windows.map((win) => [win.id, win]));
  const asks = state.asks.map((ask) => {
    const { folder, job } = windows.get(ask.window?.id) ?? {};
    return { ...ask, folder, job };
  });
  keep($('asks'), asks, askCard, 'Nothing needs you right now.');
  keep(
    $('windows'),
    state.windows,
    windowCard,
    'No windows are open. A Claude window joins by itself when it starts.',
  );
  drawSettings();
  raiseAlerts();
  drawFeed();
}

function askCard(ask) {
  const who = [ask.window, ask.other].filter((win) => win);
  const from = who.map((win) => `${win.emoji} ${win.name}`).join(' and ') || '🐦 Perch';
  const clear = { 'aria-label': `Clear the card from ${who[0]?.name ?? 'Perch'}` };
  return el(
    'article',
    { className: 'ask' },
    el(
      'div',
      { className: 'top' },
      el('b', {}, from),
      el('span', { className: 'folder small dim' }, ask.folder),
      age(ask.at),
    ),
    ask.job && el('p', { className: 'small dim', dir: 'auto' }, ask.job),
    el('p', { dir: 'auto' }, ask.text || 'Waiting on you.'),
    el(
      'div',
      { className: 'top' },
      el('b', { className: 'small' }, ANSWER[ask.kind] ?? ''),
      ask.kind === 'runaway'
        ? button('allow', 'Let them continue', () => act('allow', { id: ask.id }))
        : button('clear', 'Clear', () => act('clear', { id: ask.id }), clear),
    ),
  );
}

function windowCard(win) {
  const { id, emoji, job, step, total, running } = win;
  const things = `${running} ${running === 1 ? 'thing' : 'things'}`;
  const does = running && win.state === 'idle' ? `Idle, ${things} running` : STATES[win.state];
  const late = `No update for ${spell(win.stale_minutes)}`;
  const about = [
    win.private && 'Private · ',
    win.alone && 'Works alone · ',
    win.stale_minutes ? el('span', { className: 'late' }, late) : does,
  ];
  const stand = [];
  if (typeof step === 'number') stand.push(`Step ${step}${total ? ` of ${total}` : ''}`);
  if (win.card_at && !win.stale_minutes) {
    stand.push(stand.length && ' · ', 'updated ', age(win.card_at));
  }
  const switches = Object.entries(SWITCHES).flatMap(([what, [label, means]]) => [
    button(what, label, () => act(what, { id, on: !win[what] }), {
      role: 'switch',
      'aria-checked': String(win[what]),
      'aria-label': `${label}, ${win.name}`,
    }),
    el('p', { className: 'dim' }, means),
  ]);
  const quiet = win.state === 'idle' && !job && !POSTS[win.posts];
  return el(
    'article',
    { className: quiet ? 'window quiet' : 'window' },
    el(
      'details',
      {},
      summary(
        'more',
        {},
        avatar(emoji),
        el(
          'span',
          { className: 'body' },
          el(
            'span',
            { className: 'title' },
            el('b', {}, win.name),
            el('span', { className: 'small dim' }, ...about),
            el('span', { className: 'folder small dim' }, win.folder),
          ),
          job && el('span', { dir: 'auto' }, job),
          total && typeof step === 'number' && bar(emoji, step, total, win.state === 'working'),
          stand.length && el('span', { className: 'small dim' }, ...stand),
          win.next && el('span', { className: 'small dim', dir: 'auto' }, `Next: ${win.next}`),
          POSTS[win.posts] && el('span', { className: 'small dim' }, POSTS[win.posts]),
        ),
      ),
      el(
        'div',
        { className: 'more small' },
        !win.private && el('p', { dir: 'auto' }, el('b', {}, 'Done: '), win.done || 'nothing yet'),
        ...switches,
      ),
    ),
  );
}

function spell(minutes) {
  return minutes < 120 ? `${minutes} minutes` : `${Math.floor(minutes / 60)} hours`;
}

/** Up to twenty steps get a piece each; more would be too thin to see. */
function bar(emoji, step, total, working) {
  const line = el('span', { className: `bar ${colour(emoji)}`, 'aria-hidden': 'true' });
  const piece = (kind, size) => {
    const node = el('i', { className: kind });
    node.style.flexGrow = size;
    return node;
  };
  const full = step === total && !working ? step : Math.max(step - 1, 0);
  if (total <= 20) {
    for (let i = 0; i < total; i += 1) {
      line.append(piece(i < full ? 'past' : i < step ? 'now' : 'ahead', 1));
    }
  } else {
    line.append(piece('past', full), piece('now', step - full), piece('ahead', total - step));
  }
  return line;
}

let renaming = false;

function drawSettings() {
  $('hello').hidden = Boolean(state.owner) && !renaming;
  $('called').textContent = state.owner ? `Your windows call you ${state.owner}.` : '';
  $('rename').hidden = !state.owner;
  drawAlertSwitch();
}

$('rename').onclick = () => {
  renaming = !renaming;
  drawSettings();
  $('owner').value = state.owner;
  $('owner').focus();
};

$('hello').onsubmit = async (event) => {
  event.preventDefault();
  const name = $('owner').value;
  if (!(await act('owner', { name }, $('hello').querySelector('.problem')))) return;
  renaming = false;
  $('hello').hidden = true;
  $('rename').hidden = false;
  $('rename').focus(); // the box that had the cursor is gone
};

// alerts

const alertsOn = () => state.alerts && Notification.permission === 'granted';

function drawAlertSwitch() {
  const alerts = $('alerts');
  alerts.hidden = !('Notification' in window);
  if (alerts.hidden) return;
  const { permission } = Notification;
  alerts.textContent = permission === 'denied' ? 'Alerts are blocked in this browser' : 'Alerts';
  alerts.setAttribute('aria-checked', String(alertsOn()));
  $('again').hidden = !state.alerts || permission !== 'default';
}

async function switchAlerts() {
  const on = !alertsOn() && (await Notification.requestPermission()) === 'granted';
  if (!(await act('alerts', { on }))) return;
  state.alerts = on;
  if (on) raise('Alerts are on', 'perch');
  drawAlertSwitch();
}

$('alerts').onclick = switchAlerts;
$('again').querySelector('button').onclick = switchAlerts;

const raised = new Map(); // alerts still showing, by question

/** Only what stays open for a while gets an alert, and the alert goes away with the question. */
function raiseAlerts() {
  const fresh = known && state.asks.filter((ask) => !known.has(ask.id));
  known = new Set(state.asks.map((ask) => ask.id));
  for (const [id, alert] of raised) {
    if (!known.has(id)) {
      alert.close();
      raised.delete(id);
    }
  }
  fresh?.forEach((ask) => setTimeout(() => raiseFor(ask), PATIENCE));
}

/** An alert can show on a locked screen, so it names the window and never the question. */
function raiseFor({ id, kind, window: win }) {
  if (!known.has(id) || document.hasFocus() || $('alerts').hidden || !alertsOn()) return;
  const news = kind === 'stopped' ? 'stopped' : 'is waiting on you';
  const title = win && kind in ANSWER ? `${win.name} ${news}` : 'Perch has something for you';
  raised.set(id, raise(title, `perch-${id}`));
}

function raise(title, tag) {
  const alert = new Notification(title, { tag }); // the tag keeps two open pages to one alert
  alert.onclick = () => window.focus();
  return alert;
}

// the feed

const posts = new Map(); // what is loaded, by number
let query = '';
let older = false; // "Show older" was used, so keep what it brought
let more = false; // there may be older ones still
let hidden = ''; // the private windows, whose posts the server leaves out

const search = (rest) => call(`posts?q=${encodeURIComponent(query)}&${rest}`);

async function drawFeed(fresh = false) {
  const asked = query;
  let top = state.posts;
  if (asked) {
    try {
      top = (await search(`limit=${TOP}`)).posts;
    } catch {
      return; // refresh() says when Perch is gone
    }
    if (asked !== query) return; // typed on meanwhile
  }
  const before = hidden;
  hidden = state.windows.filter((win) => win.private).map((win) => win.id).join();
  if (fresh || !older || hidden !== before || !top.some((post) => posts.has(post.id))) {
    posts.clear();
    older = false;
    more = top.length === TOP;
  }
  top.forEach((post) => posts.set(post.id, post));
  if (fresh) hop = false;
  drawPosts();
}

function drawPosts() {
  const newestFirst = [...posts.values()].sort((a, b) => b.id - a.id);
  const empty = query
    ? `No post has “${query}”.`
    : 'Nothing here yet. Windows post when something happens.';
  keep($('posts'), newestFirst, postRow, empty);
  $('older').hidden = !more;
}

$('older').onclick = async () => {
  const asked = query;
  const last = Math.min(...posts.keys());
  try {
    const found = (await search(`before=${last}&limit=${MORE}`)).posts;
    if (asked !== query) return;
    older = true;
    more = found.length === MORE;
    found.forEach((post) => posts.set(post.id, post));
  } catch {
    return;
  }
  hop = false;
  const used = document.activeElement === $('older');
  drawPosts();
  const [first] = [...$('posts').children].filter((node) => Number(node.dataset.id) < last);
  if (used && first) settle(first); // to go on reading there
};

$('query').oninput = async () => {
  const typed = $('query').value.trim();
  await sleep(150);
  if (typed !== $('query').value.trim() || typed === query) return;
  query = typed;
  drawFeed(true);
};

function postRow(post) {
  const react = async (emoji) => {
    if (!(await act('react', { post: post.id, emoji }))) return;
    if (state.posts.some(({ id }) => id === post.id)) return; // those come by themselves
    const [now] = (await call(`posts?q=&before=${post.id + 1}&limit=1`)).posts;
    if (now?.id === post.id) posts.set(now.id, now);
    drawPosts();
  };
  const chips = post.reactions.map(({ emoji, count, mine }) =>
    button(emoji, `${emoji} ${count}`, () => react(emoji), { 'aria-pressed': String(mine) }),
  );
  const pick = el(
    'details',
    { className: 'pick', name: 'pick' }, // with the same name, only one is open
    summary('pick', { 'aria-label': `Add a reaction to post ${post.id}` }, '🙂'),
    ...REACTIONS.map((emoji) =>
      button(`pick ${emoji}`, emoji, () => {
        pick.open = false;
        pick.querySelector('summary').focus({ preventScroll: true }); // the button just went away
        react(emoji);
      }),
    ),
  );
  return el(
    'article',
    { className: 'post' },
    post.owner ? avatar('🙂', 'you') : avatar(post.emoji),
    el(
      'div',
      { className: 'body' },
      el('b', {}, post.owner ? 'You' : post.name),
      ' ', // where the line can break
      age(post.at),
      el('p', { dir: 'auto' }, ...withNames(post.text)),
      ...notes(post).map((note) => el('p', { className: 'small dim' }, note)),
      el('div', { className: 'reactions' }, ...chips, pick),
    ),
  );
}

$('posts').onkeydown = ({ key: pressed, target }) => {
  const pick = pressed === 'Escape' && target.closest('.pick[open]');
  if (!pick) return;
  pick.open = false;
  pick.querySelector('summary').focus({ preventScroll: true });
};

/** Names and `code` stand out. */
function withNames(text) {
  return text.split(/(`[^`]+`|@[a-z0-9-]+)/i).map((part, i, all) => {
    if (i % 2 && part[0] === '`') return el('code', {}, part.slice(1, -1));
    return i % 2 && !/[\w.]$/.test(all[i - 1]) ? el('span', { className: 'at' }, part) : part;
  });
}

function notes({ waiting, held, missed }) {
  return [
    waiting.length && `Not seen yet: ${waiting.join(', ')}. They get it when they work next.`,
    held.length && `On hold for ${held.join(', ')}.`,
    missed.length && `${missed.join(', ')} closed or left before it arrived.`,
  ].filter((note) => note);
}

// writing a post

const box = $('text');
let offered = []; // windows whose names fit what is being typed after an @
let chosen = 0;

/** Counted the way Perch does it: spaces and line breaks in a row are one. */
const lengthOf = (text) => [...text.trim().replace(/\s+/g, ' ')].length;

box.oninput = () => {
  $('compose').querySelector('.problem').textContent = ''; // it was about the text before this
  box.style.height = 'auto';
  box.style.height = `${box.scrollHeight + box.offsetHeight - box.clientHeight}px`;
  const length = lengthOf(box.value);
  $('count').textContent = length > POST_MAX * 0.8 ? `${length} of ${POST_MAX}` : '';
  $('count').classList.toggle('late', length > POST_MAX);
  const typed = box.value.slice(0, box.selectionStart).match(/(?:^|\s)@([a-z0-9-]*)$/i);
  const start = typed?.[1].toLowerCase();
  offered = typed ? state.windows.filter(({ name }) => name.startsWith(start) && name !== start) : [];
  chosen = 0;
  drawOffer();
};

function drawOffer() {
  $('names').replaceChildren(
    ...offered.map((win, i) =>
      el(
        'li',
        {
          id: `name-${i}`,
          role: 'option',
          'aria-selected': String(i === chosen),
          onmousedown: (event) => event.preventDefault(), // the box keeps the cursor
          onclick: () => take(win),
        },
        `${win.emoji} ${win.name}`,
      ),
    ),
  );
  $('names').hidden = !offered.length;
  $('names').children[chosen]?.scrollIntoView({ block: 'nearest' });
  if (offered.length) box.setAttribute('aria-activedescendant', `name-${chosen}`);
  else box.removeAttribute('aria-activedescendant');
}

function take({ name }) {
  const before = box.value.slice(0, box.selectionStart).replace(/@[a-z0-9-]*$/i, `@${name} `);
  const after = box.value.slice(box.selectionStart);
  box.value = before + after;
  box.setSelectionRange(before.length, before.length);
  box.oninput();
}

box.onkeydown = (event) => {
  if (event.isComposing) return;
  const { key: pressed, shiftKey } = event;
  const move = { ArrowDown: 1, ArrowUp: -1 }[pressed];
  if (offered.length && move) {
    chosen = (chosen + move + offered.length) % offered.length;
    drawOffer();
  } else if (offered.length && (pressed === 'Enter' || pressed === 'Tab') && !shiftKey) {
    take(offered[chosen]);
  } else if (offered.length && pressed === 'Escape') {
    offered = [];
    drawOffer();
  } else if (pressed === 'Enter' && !shiftKey) {
    $('compose').requestSubmit();
  } else {
    return;
  }
  event.preventDefault();
};

box.onblur = () => {
  offered = [];
  drawOffer();
};

let attempt = null; // the last post, until Perch says it has it. Sent again, it keeps its mark.

$('compose').onsubmit = async (event) => {
  event.preventDefault();
  const text = box.value;
  if (!text.trim()) return;
  if (attempt?.text !== text) attempt = { text, once: crypto.randomUUID() };
  const mine = attempt;
  if (!(await act('post', mine, $('compose').querySelector('.problem')))) return;
  if (attempt === mine) attempt = null;
  if (box.value !== text) return;
  box.value = '';
  box.oninput();
};

addEventListener('hashchange', () => location.reload()); // a new link, opened in this same tab
start();
