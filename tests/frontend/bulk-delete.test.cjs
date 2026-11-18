const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const flush = async () => { for (let i = 0; i < 10; i++) await Promise.resolve(); };
async function setup() {
  const elements = new Map();
  for (const suffix of ['dialog', 'title', 'options', 'final', 'keep', 'files', 'submit', 'confirmation', 'summary']) {
    elements.set(`#bulk-delete-brush-${suffix}`, {
      dataset: {}, disabled: false, open: false, hidden: false, value: '', checked: false,
      hasAttribute() { return this.open; },
      addEventListener(_, callback) { this.closeHandler = callback; },
    });
  }
  const requests = [], errors = [], toasts = [];
  let reloads = 0;
  const state = { brushTaskSiteId: 'mteam', selectedBrushHashes: new Set() };
  const dependencies = {
    './api.js': { requestJson: async (url, options) => {
      requests.push({url, body: JSON.parse(options.body)});
      return url.endsWith('/preview')
        ? { confirmation_token: 'one-use', site_name: 'M-Team', count: 4, skipped_count: 2, protected_count: 2,
            keep_protected: requests.at(-1).body.keep_protected, delete_files: requests.at(-1).body.delete_files }
        : { message: '删除完成' };
    } },
    './brush.js': { loadBrushStatus: async () => { reloads++; } },
    './brush-sites.js': { brushSites: () => [{site_id: 'mteam', site_name: 'M-Team'}] },
    './dialogs.js': { openDialog: dialog => { dialog.open = true; dialog.returnValue = ''; } },
    './dom.js': { $: selector => elements.get(selector), showToast: message => toasts.push(message) },
    './messages.js': { notifyErrorToast: error => errors.push(error) },
    './state.js': { state },
    './tasks.js': { loadTasks: async () => { reloads++; } },
  };
  const context = vm.createContext({ console });
  const entry = new vm.SourceTextModule(fs.readFileSync(path.join(__dirname, '../../webapp/static/modules/bulk-delete.js'), 'utf8'), { context });
  await entry.link(name => new vm.SyntheticModule(Object.keys(dependencies[name]), function () {
    for (const [key, value] of Object.entries(dependencies[name])) this.setExport(key, value);
  }, { context }));
  await entry.evaluate();
  const el = suffix => elements.get(`#bulk-delete-brush-${suffix}`);
  return { el, requests, errors, toasts, state, reloads: () => reloads,
    start: () => entry.namespace.deleteAllBrushTasks(),
    close(value) { const d = el('dialog'); d.open = false; d.returnValue = value; d.closeHandler(); },
  };
}

test('default preserves protected tasks and cancel sends no requests', async () => {
  const app = await setup(); const work = app.start();
  assert.equal(app.el('keep').checked, true);
  app.close(''); await work;
  assert.equal(app.requests.length, 0);
});
test('second cancellation only previews and never deletes', async () => {
  const app = await setup(); const work = app.start();
  app.close('next'); await flush();
  assert.equal(app.requests.length, 1);
  assert.equal(app.requests[0].body.site_id, 'mteam');
  assert.equal(app.el('submit').disabled, true);
  assert.match(app.el('summary').textContent, /4 个任务.*跳过 2 个已保留任务/);
  app.close(''); await work;
  assert.equal(app.requests.length, 1);
});
test('typed second confirmation required even if a close event is forged', async () => {
  const app = await setup(); const work = app.start();
  app.close('next'); await flush(); app.close('confirm'); await work;
  assert.equal(app.requests.length, 1);
});
test('explicit options and token are submitted only after both confirmations, site remains captured', async () => {
  const app = await setup(); const work = app.start();
  app.el('keep').checked = false; app.el('files').checked = false;
  app.close('next'); await flush();
  assert.deepEqual(app.requests[0].body, {site_id: 'mteam', keep_protected: false, delete_files: false});
  app.state.brushTaskSiteId = 'another-site';
  assert.match(app.el('summary').textContent, /包含 2 个已保留任务/);
  app.el('confirmation').value = '删除'; app.el('confirmation').oninput();
  assert.equal(app.el('submit').disabled, false);
  app.close('confirm'); await work;
  assert.deepEqual(app.requests[1].body, {confirmation_token: 'one-use', confirmation: '删除'});
  assert.equal(app.reloads(), 2); assert.equal(app.errors.length, 0);
});
test('reopening restores the default preserve option', async () => {
  const app = await setup(); let work = app.start();
  app.el('keep').checked = false; app.close(''); await work;
  work = app.start(); assert.equal(app.el('keep').checked, true); app.close(''); await work;
});
