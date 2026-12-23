// The whole bank, running inside the page: the Python app from backend/app on Pyodide.
import { loadPyodide } from 'https://cdn.jsdelivr.net/pyodide/v314.0.8/full/pyodide.mjs';

const LEDGER = '/bank/data/ledger.db';
let python;
let browser;
let client;

const tell = progress => postMessage({ progress });

// Pyodide does not report a failed download to its caller. This passes it on to the page.
addEventListener('unhandledrejection', event => { throw event.reason; });

async function start(disk) {
  tell('Fetching Python, about 8 MB');
  const [py, source] = await Promise.all([
    loadPyodide({ packages: ['fastapi'] }),
    fetch('bank.zip').then(reply => {
      if (!reply.ok) throw new Error('The bank code is missing');
      return reply.arrayBuffer();
    }),
  ]);
  python = py;
  tell('Starting the bank');
  python.FS.mkdirTree('/bank/data');
  python.unpackArchive(source, 'zip', { extractDir: '/bank' });
  if (disk) python.FS.writeFile(LEDGER, disk);
  python.runPython("import os, sys; os.chdir('/bank'); sys.path.insert(0, '/bank')");
  browser = python.pyimport('app.browser');
  client = browser.start();
  tell('Reading the list of moves');
}

async function call({ method, path, body }) {
  const reply = JSON.parse(await browser.call(client, method, path, body));
  // The page keeps the event file, so it is still there after this worker is killed.
  const disk = method === 'GET' ? null : python.FS.readFile(LEDGER);
  return { reply, disk };
}

let queue = Promise.resolve();
onmessage = ({ data }) => {
  queue = queue.then(async () => {
    try {
      const result = data.start ? await start(data.disk) : await call(data);
      postMessage({ id: data.id, ...result });
    } catch (error) {
      postMessage({ id: data.id, error: error.message });
    }
  });
};
