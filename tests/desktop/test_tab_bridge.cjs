const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');
const { shellUrl } = require('../../electron/desktop-tabs.cjs');

test('desktop startup preserves the paper target inside the tab shell', () => {
  const url = new URL(shellUrl('http://127.0.0.1:8765', '/open?id=abc&block=p1'));
  assert.equal(url.pathname, '/web/tabs.html');
  assert.equal(url.searchParams.get('open'), '/open?id=abc&block=p1');
});

test('only same-origin shell children inherit desktop calls, without quit listeners', () => {
  const source = fs.readFileSync(path.join(__dirname, '../../noetis/web/js/common/desktop-bridge.js'), 'utf8');
  const pickFolder = () => 'folder';
  for (const origin of ['http://127.0.0.1:8765', 'https://example.com']) {
    const parent = { location: { origin }, noetisTabs: {}, noetisDesktop: { pickFolder, onBeforeQuit() {} } };
    const window = { parent };
    vm.runInNewContext(source, { window, location: { origin: 'http://127.0.0.1:8765' } });
    if (origin.startsWith('https:')) assert.equal(window.noetisDesktop, undefined);
    else {
      assert.equal(window.noetisDesktop.pickFolder(), 'folder');
      assert.equal(window.noetisDesktop.onBeforeQuit, undefined);
    }
  }
});

test('preload reports a failed or rejected tab save to the main process', async () => {
  const source = fs.readFileSync(path.join(__dirname, '../../electron/preload.cjs'), 'utf8');
  let bridge, listener;
  const sent = [];
  const electron = {
    contextBridge: { exposeInMainWorld(_name, value) { bridge = value; } },
    ipcRenderer: { on(_name, callback) { listener = callback; }, send(...args) { sent.push(args); }, removeListener() {} },
  };
  vm.runInNewContext(source, { require: () => electron, process: { platform: 'win32' } });
  bridge.onBeforeQuit(async () => [true, false]);
  await listener();
  assert.equal(sent.at(-1)[1].ok, false);
  bridge.onBeforeQuit(async () => { throw new Error('offline'); });
  await listener();
  assert.equal(sent.at(-1)[1].error, 'offline');
  bridge.onBeforeQuit(async () => [true, true]);
  await listener();
  assert.equal(sent.at(-1)[1].ok, true);
});

test('preload exposes frameless window controls', async () => {
  const source = fs.readFileSync(path.join(__dirname, '../../electron/preload.cjs'), 'utf8');
  let bridge, maximizeListener;
  const calls = [];
  const electron = {
    contextBridge: { exposeInMainWorld(_name, value) { bridge = value; } },
    ipcRenderer: {
      invoke(...args) { calls.push(args); return Promise.resolve(args[0] === 'noetis:window-is-maximized' ? true : { maximized: true }); },
      on(name, callback) { if (name === 'noetis:window-maximized') maximizeListener = callback; },
      removeListener() {},
      send() {},
    },
  };
  vm.runInNewContext(source, { require: () => electron, process: { platform: 'linux' } });
  assert.equal(bridge.platform, 'linux');
  await bridge.minimize();
  await bridge.toggleMaximize();
  await bridge.close();
  assert.equal(await bridge.isMaximized(), true);
  assert.deepEqual(calls.map(call => call[0]), [
    'noetis:window-minimize',
    'noetis:window-toggle-maximize',
    'noetis:window-close',
    'noetis:window-is-maximized',
  ]);
  let state;
  bridge.onMaximized(value => { state = value; });
  maximizeListener(null, { maximized: false });
  assert.deepEqual(state, { maximized: false });
});
