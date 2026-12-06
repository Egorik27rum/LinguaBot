const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

test('student Mini App renders the public task and role name', async () => {
  const state = {
    registered: true,
    task: { id: 7, title: 'Mars shuttle', public_description: 'Ask when the next shuttle leaves.' },
    role: { name: 'Ticket clerk' },
  };
  const app = {
    innerHTML: '',
    addEventListener(event, handler) {
      assert.equal(event, 'click');
      this.click = handler;
    },
  };
  const title = {};
  const elements = { app, title, toast: {} };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../webapp/app.js'), 'utf8'), {
    window: {},
    document: { getElementById: (id) => elements[id] },
    fetch: async (url) => {
      assert.equal(url, '/api/student/state');
      return { ok: true, json: async () => state };
    },
  });
  await new Promise(setImmediate);
  assert.match(app.innerHTML, /data-view="task"/);
  assert.match(app.innerHTML, /data-view="role"/);

  const visit = async (view) => {
    app.click({ target: { closest: () => ({ dataset: { action: 'go', view } }) } });
    await new Promise(setImmediate);
  };
  await visit('task');
  assert.equal(title.textContent, 'Текущее задание');
  assert.match(app.innerHTML, /Mars shuttle/);
  assert.match(app.innerHTML, /Ask when the next shuttle leaves\./);

  await visit('role');
  assert.equal(title.textContent, 'Роль ассистента');
  assert.match(app.innerHTML, /Ticket clerk/);
});
