const $ = id => document.getElementById(id);
const inBrowser = document.body.dataset.engine === 'browser';

/* The bank: either the local server, or the same Python code in a worker. */

const serverBank = {
  start: async () => {},
  crash: () => send('POST', '/simulate/crash'),
  async call(method, path, body) {
    const reply = await fetch(path, { method, body, headers: { 'Content-Type': 'application/json' } });
    return { ok: reply.ok, body: await reply.json() };
  },
};

function browserBank() {
  let worker;
  let starting;
  let disk = readDisk();
  let nextId = 0;
  const waiting = new Map();

  function stop() {
    worker?.terminate();
    waiting.forEach(({ reject }) => reject(new Error('The bank stopped.')));
    waiting.clear();
  }

  const post = message => new Promise((resolve, reject) => {
    const id = nextId++;
    waiting.set(id, { resolve, reject });
    worker.postMessage({ id, ...message });
  });

  /* The list of moves stays in this tab, so a reload does not lose it. */
  function readDisk() {
    try {
      const saved = sessionStorage.getItem('ledger');
      return saved && Uint8Array.from(atob(saved), letter => letter.charCodeAt(0));
    } catch {
      return null;
    }
  }

  function saveDisk() {
    try {
      sessionStorage.setItem('ledger', btoa(Array.from(disk, byte => String.fromCharCode(byte)).join('')));
    } catch (error) {
      console.warn('The moves will not survive a reload.', error);
    }
  }

  function launch() {
    stop();
    worker = new Worker('worker.js', { type: 'module' });
    worker.onmessage = ({ data }) => {
      if (data.progress) return onProgress(data.progress);
      const { resolve, reject } = waiting.get(data.id);
      waiting.delete(data.id);
      if (data.error) return reject(new Error(data.error));
      if (data.disk) {
        disk = data.disk;
        saveDisk();
      }
      resolve(data.reply);
    };
    worker.onerror = stop;
    const giveUp = setTimeout(stop, 90000);
    return post({ start: true, disk }).finally(() => clearTimeout(giveUp));
  }

  return {
    start() {
      const program = starting ?? launch();
      starting = null;
      return program;
    },
    /* Kills the running Python program. A new, empty one gets ready in the background. */
    async crash() {
      starting = launch();
      starting.catch(() => {});
    },
    wipe() {
      disk = null;
      try {
        sessionStorage.removeItem('ledger');
      } catch { /* storage is blocked, so nothing was saved */ }
    },
    call: (method, path, body) => post({ method, path, body }),
  };
}

let onProgress = () => {};
const bank = inBrowser ? browserBank() : serverBank;

async function send(method, path, body) {
  let reply;
  try {
    reply = await bank.call(method, path, body && JSON.stringify(body));
  } catch (error) {
    console.error(error);
    throw Object.assign(new Error('The bank did not answer. Please try again.'), { lost: true });
  }
  if (!reply.ok) throw new Error(reply.body.detail);
  return reply.body;
}

/* A request keeps its id until the bank answers, so trying again never moves money twice. */
const unanswered = new Map();

async function write(path, body) {
  const key = path + JSON.stringify(body);
  const request_id = unanswered.get(key) ?? crypto.randomUUID();
  unanswered.set(key, request_id);
  try {
    await send('POST', path, { ...body, request_id });
    unanswered.delete(key);
  } catch (error) {
    if (!error.lost) unanswered.delete(key);
    throw error;
  }
}

/* Small helpers */

const dollars = text => '$' + Number(text).toLocaleString('en-US', { minimumFractionDigits: 2 });

function make(tag, className, ...children) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  element.append(...children);
  return element;
}

function show(id, text, kind = 'good') {
  $(id).textContent = text;
  $(id).dataset.kind = kind;
}

function readAmount(id, smallest) {
  const typed = $(id).value.replace(/[$\s]/g, '');
  const text = typed.replaceAll(',', '');
  const isAmount = /^(\d+|\d{1,3}(,\d{3})+)(\.\d{1,2})?$/.test(typed);
  const valid = isAmount && Number(text) >= smallest && Number(text) <= 1e9;
  $(id).setAttribute('aria-invalid', !valid);
  if (valid) return text;
  $(id).focus();
  throw new Error(isAmount && Number(text) > 1e9 ? 'That is too much. The most is $1,000,000,000.' : 'Type an amount like 20 or 12.50.');
}

/* What the page knows */

let accounts = [];   // the present, or null after a crash
let moves = [];      // events written at the same instant are one move
let step = 'move';
let before = null;   // balances just before a crash
let looking = 0;     // latest time-travel request

const nameOf = id => names.get(id) ?? id;
const names = new Map();

function describe([event]) {
  const who = nameOf(event.stream_id);
  switch (event.type) {
    case 'AccountCreated': return `${who} opened an account with ${dollars(event.initial_balance)}`;
    case 'MoneyDeposited': return `${who} put in ${dollars(event.amount)}`;
    case 'MoneyWithdrawn': return `${who} took out ${dollars(event.amount)}`;
    case 'TransferInitiated':
      return `${who} sent ${nameOf(event.target_account_id)} ${dollars(event.amount)}`;
    case 'AccountFrozen': return `${who}’s account was frozen`;
  }
}

async function load(beforeDrawing) {
  const replay = await send('GET', '/queries/replay');
  if (replay.metrics.success) {
    const { events } = await send('GET', '/queries/events');
    const groups = new Map();
    for (const event of events) {
      if (event.owner) names.set(event.stream_id, event.owner);
      groups.set(event.occurred_at, [...(groups.get(event.occurred_at) ?? []), event]);
    }
    moves = [...groups.values()];
  }
  await beforeDrawing?.();
  accounts = Object.values(replay.state.accounts);
  drawAccounts(accounts, replay.validation);
  drawMoves();
  fillPeople();
  return replay;
}

/* Drawing */

function drawAccounts(list, validation) {
  $('accounts').replaceChildren(...list.map(account => {
    const card = make('li', '',
      make('span', 'face', [...account.owner][0].toUpperCase()),
      make('span', 'who', account.owner),
      make('strong', '', account.balance === null ? '?' : dollars(account.balance)));
    if (account.status === 'frozen') card.append(make('small', '', 'Frozen'));
    return card;
  }));
  const books = $('books');
  $('machine').classList.toggle('off', !validation);
  $('display-total').textContent = validation ? dollars(validation.total_balance) : '$ ? ? ?';
  $('display-text').textContent = !validation ? 'Crashed' : 'Money in the bank';
  if (!validation) {
    show('books', 'The bank is off, so nobody knows the balances.', 'bad');
  } else if (validation.is_valid) {
    show('books', `The sums are right. Money put in, minus money taken out, is ${dollars(validation.net_deposits)}. The accounts hold ${dollars(validation.total_balance)}.`);
  } else {
    show('books', `Something is wrong: ${validation.findings[0].message}`, 'bad');
  }
  books.hidden = !list.length;
}

function drawMoves() {
  const printed = $('moves').querySelectorAll('details').length;
  $('moves').replaceChildren(...moves.map((events, index) => {
    const time = new Date(events[0].occurred_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    const raw = make('pre', '', events.map(event => JSON.stringify(event, null, 2)).join('\n'));
    raw.tabIndex = 0;
    return make('li', printed && index >= printed ? 'new' : '',
      make('details', '', make('summary', '',
        make('span', 'number', String(index + 1)),
        make('span', 'what', describe(events)),
        make('time', '', time)), raw));
  }).reverse());
  $('moves').scrollTop = 0;
}

/* Rolls the paper back into the machine until only the first moves show. */
function rollTo(position) {
  [...$('moves').children].forEach((row, i) => row.classList.toggle('later', moves.length - i > position));
}

/* After a crash: goes through the paper from the first move and adds the money up again. */
async function addUp() {
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const rows = [...$('moves').children].reverse();
  let total = 0;
  $('machine').classList.remove('off');
  $('display-text').textContent = 'Adding up';
  for (const [i, events] of moves.entries()) {
    for (const event of events) {
      if (event.type === 'AccountCreated') total += Number(event.initial_balance);
      if (event.type === 'MoneyDeposited') total += Number(event.amount);
      if (event.type === 'MoneyWithdrawn') total -= Number(event.amount);
    }
    rows[i].classList.add('read');
    $('display-total').textContent = dollars(total.toFixed(2));
    await new Promise(done => setTimeout(done, Math.min(180, 2000 / moves.length)));
  }
}

function fillPeople() {
  for (const id of ['move-from', 'move-to', 'lab-account']) {
    const chosen = $(id).value;
    const active = accounts.filter(account => account.status === 'active' || id === 'lab-account');
    const repeated = name => active.filter(account => account.owner === name).length > 1;
    $(id).replaceChildren(...active.map(({ account_id, owner }) =>
      new Option(repeated(owner) ? `${owner} (${account_id.slice(-4)})` : owner, account_id)));
    if (active.some(account => account.account_id === chosen)) $(id).value = chosen;
    else if (id === 'move-to' && active[1]) $(id).value = active[1].account_id;
  }
  keepDifferent();
}

/* The sender cannot also be the receiver. */
function keepDifferent() {
  const from = $('move-from').value;
  for (const option of $('move-to').options) option.disabled = option.value === from;
  if ($('move-to').value === from || !$('move-to').value) {
    $('move-to').value = [...$('move-to').options].find(option => !option.disabled)?.value ?? '';
  }
}

function goTo(next, scroll = true) {
  const leavingPast = step === 'rewind' && next !== 'rewind';
  step = next;
  const off = accounts === null;
  for (const button of document.querySelectorAll('[data-step]')) {
    const current = button.dataset.step === step;
    button.removeAttribute('aria-current');
    if (current) button.setAttribute('aria-current', 'step');
    button.disabled = off ? !current : button.dataset.step === 'rebuild' && !before;
  }
  for (const panel of document.querySelectorAll('[data-panel]')) {
    panel.hidden = panel.dataset.panel !== step;
  }
  $('balances').hidden = step === 'open';
  $('open-account').hidden = $('lab').hidden = off || step === 'rewind';
  $('accounts-title').textContent = 'Balances now';
  if (step === 'rewind') {
    $('moment').max = moves.length;
    $('moment').value = moves.length;
    lookAt(moves.length);
  } else if (leavingPast) {
    const ticket = ++looking;
    load().catch(error => ticket === looking && broken(error));
  }
  const panel = document.querySelector(`[data-panel="${step}"]`);
  if (scroll && panel.getBoundingClientRect().bottom > innerHeight) panel.scrollIntoView({ block: 'center' });
}

async function lookAt(position) {
  const ticket = ++looking;
  const isNow = position === moves.length;
  $('moment').value = position;
  $('earlier').disabled = position <= 1;
  $('later').disabled = $('now').disabled = isNow;
  $('moment-text').textContent = `Move ${position} of ${moves.length}: ${describe(moves[position - 1])}`;
  rollTo(position);
  try {
    const until = encodeURIComponent(moves[position - 1][0].occurred_at);
    const past = await send('GET', '/queries/replay' + (isNow ? '' : `?until=${until}`));
    if (ticket !== looking) return;
    $('accounts-title').textContent = isNow ? 'Balances now' : `Balances after move ${position}`;
    drawAccounts(Object.values(past.state.accounts), past.validation);
    if (!isNow) $('display-text').textContent = `After move ${position}`;
  } catch (error) {
    if (ticket === looking) show('books', error.message, 'bad');
  }
}

function broken(error) {
  accounts = null;
  goTo('open');
  show('loading', error.message, 'bad');
  $('retry').hidden = false;
}

/* Actions */

let busy = false;
async function act(button, resultId, work) {
  if (busy) return;
  busy = true;
  button.setAttribute('aria-busy', 'true');
  show(resultId, '');
  try {
    await work();
    await new Promise(done => setTimeout(done, 500)); // the second half of a double-click does nothing
  } catch (error) {
    show(resultId, error.message, 'bad');
  } finally {
    busy = false;
    button.removeAttribute('aria-busy');
  }
}

$('move-kind').onchange = () => {
  const kind = $('move-kind').value;
  $('to-field').hidden = kind !== 'transfer';
  $('from-label').textContent = kind === 'transfer' ? 'Who sends it?' : 'Whose account?';
};
$('move-from').onchange = keepDifferent;

$('move-form').onsubmit = event => {
  event.preventDefault();
  act(event.submitter ?? $('move-form').querySelector('button'), 'move-result', async () => {
    const amount = readAmount('move-amount', 0.01);
    const kind = $('move-kind').value;
    const body = { amount };
    if (kind === 'transfer') {
      if (!$('move-to').value) throw new Error('Open a second account first, so there is someone to send to.');
      body.target_account_id = $('move-to').value;
    }
    await write(`/commands/accounts/${$('move-from').value}/${kind}`, body);
    await load();
    show('move-result', `Done. ${describe(moves.at(-1))}. It is now move ${moves.length} in the list.`);
    $('to-crash').hidden = false;
  });
};

$('account-form').onsubmit = event => {
  event.preventDefault();
  act(event.submitter ?? $('account-form').querySelector('button'), 'account-result', async () => {
    const owner = $('account-name').value.trim();
    if (!owner) {
      $('account-name').focus();
      throw new Error('Type a name first.');
    }
    const initial_balance = readAmount('account-amount', 0);
    await write('/commands/accounts', { owner, initial_balance });
    await load();
    $('account-name').value = '';
    show('account-result', `Done. ${owner} now has an account.`);
  });
};

$('to-crash').onclick = () => goTo('crash');
$('to-rewind').onclick = () => goTo('rewind');
$('now').onclick = () => {
  lookAt(moves.length);
  $('moment').focus();
};
$('moment').oninput = () => lookAt(Number($('moment').value));
$('earlier').onclick = () => lookAt(Number($('moment').value) - 1);
$('later').onclick = () => lookAt(Number($('moment').value) + 1);
document.querySelector('.steps').onclick = event => {
  const button = event.target.closest('button');
  if (button && !busy) goTo(button.dataset.step);
};

$('crash').onclick = () => act($('crash'), 'rebuild-result', async () => {
  looking++;
  onProgress = () => {};
  await bank.crash();
  before = accounts;
  accounts = null;
  drawAccounts(before.map(account => ({ ...account, balance: null })));
  $('rebuild-title').textContent = 'The bank crashed';
  $('rebuild-text').textContent = `Every balance is gone. But the list still has all ${moves.length} moves, so the bank can add them up again.`;
  $('rebuild').hidden = false;
  $('to-rewind').hidden = true;
  goTo('rebuild');
  $('rebuild').focus();
});

$('rebuild').onclick = () => act($('rebuild'), 'rebuild-result', async () => {
  show('rebuild-result', 'Starting the bank again…', 'wait');
  onProgress = text => show('rebuild-result', `${text}…`, 'wait');
  let replay;
  try {
    await bank.start();
    show('rebuild-result', 'Adding up every move, from the first one…', 'wait');
    replay = await load(addUp);
  } catch (error) {
    console.error(error);
    accounts = null;
    throw new Error('The bank could not start. Your list of moves is safe. Press the button to try again.');
  }
  const same = before.length === accounts.length
    && accounts.every(({ balance }, i) => balance === before[i].balance);
  $('rebuild-title').textContent = 'The bank is back';
  $('rebuild-text').textContent = `It read all ${moves.length} moves from the first one and added them up.`;
  $('rebuild').hidden = true;
  $('to-rewind').hidden = false;
  goTo('rebuild');
  if (same && replay.validation.is_valid) {
    show('rebuild-result', `All ${accounts.length} balances are the same as before the crash.`);
  } else {
    show('rebuild-result', 'The balances are not the same as before the crash.', 'bad');
  }
});

const TESTS = [
  ['duplicate', 'Send the same move twice', 'Will the money be counted two times?'],
  ['double-spend', 'Spend the same money twice', 'Two people try to take it all at the same moment.'],
  ['missing', 'Rip out a move', 'Will anyone notice the hole in the list?'],
  ['out-of-order', 'Mix up the order', 'What if the second move comes before the first?'],
  ['corruption', 'Fake a balance', 'Someone adds $9,999.99 to an account by hand.'],
];

$('tests').append(...TESTS.map(([path, title, question]) => {
  const button = make('button', '', 'Try it');
  button.type = 'button';
  button.setAttribute('aria-label', `Try it: ${title}`);
  const result = make('div', 'result');
  result.id = `test-${path}`;
  result.setAttribute('role', 'status');
  button.onclick = () => act(button, result.id, async () => {
    const answer = await send('POST', `/simulate/${path}`, { account_id: $('lab-account').value });
    show(result.id, `${answer.injected} ${answer.system_response}`, answer.recovered ? 'good' : 'wait');
  });
  return make('li', '', make('div', '', make('h3', '', title), make('p', '', question)), button, result);
}));
$('lab-account').onchange = () => TESTS.forEach(([path]) => show(`test-${path}`, ''));

/* Opening */

async function open() {
  accounts = null;
  before = null;
  $('reset').hidden = $('retry').hidden = $('to-crash').hidden = true;
  for (const id of ['move-result', 'account-result', ...TESTS.map(([path]) => `test-${path}`)]) show(id, '');
  $('move-form').reset();
  $('account-form').reset();
  $('move-kind').onchange();
  $('display-text').textContent = 'Opening';
  $('display-total').textContent = '$ . . .';
  goTo('open', false);
  onProgress = text => {
    show('loading', `${text}…`, 'wait');
    $('moves').prepend(make('li', 'progress new', make('div', '', text)));
  };
  onProgress('Turning the machine on');
  try {
    await bank.start();
    let replay = await load();
    if (replay.metrics.success && !accounts.length) {
      await send('POST', '/simulate/seed');
      replay = await load();
    }
    $('reset').hidden = !inBrowser;
    goTo('move', false);
  } catch (error) {
    console.error(error);
    show('loading', !inBrowser ? 'The bank’s server is not running. Start it, then try again.'
      : navigator.onLine ? 'The bank could not open. Its files did not load, or something in the page broke.'
        : 'You are offline. The bank needs the internet to open.', 'bad');
    $('retry').hidden = false;
    $('reset').hidden = !inBrowser;
  }
}

$('demo-note').hidden = !inBrowser;
$('retry').onclick = () => location.reload();
$('reset').onclick = () => {
  if (busy) return;
  bank.wipe();
  $('moves').replaceChildren();
  open().then(() => $('move-kind').focus());
};
open();
