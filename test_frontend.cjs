const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const {runInNewContext} = require('node:vm');
const {randomUUID} = require('node:crypto');

// Run the real app with isolated storage/network and a small DOM test double.
// Native default actions below model only the controls used here, not rendering.
const html = readFileSync(join(__dirname, 'web/index.html'), 'utf8');
const source = readFileSync(join(__dirname, 'web/app.js'), 'utf8');
const draftKey = 'logger.draft';
const outboxPrefix = 'logger.outbox.';
const settle = () => new Promise(resolve => setImmediate(resolve));

function boot(stored = {}, respond = async () => { throw Error('Offline'); }, confirm = () => false) {
  const storage = {'logger.vault': '/test/vault', 'logger.serverVault': '/test/vault', ...stored};
  const localStorage = Object.assign(Object.create({
    getItem(key) { return storage[key] ?? null; },
    setItem(key, value) { storage[key] = String(value); this[key] = String(value); },
    removeItem(key) { delete storage[key]; delete this[key]; },
  }), storage);
  const elements = {};
  const listeners = {};
  const document = {hidden: false, activeElement: null,
    getElementById: id => elements[id], addEventListener() {}};
  function element(tag, attrs) {
    let value = attrs.value || '', text = '';
    const children = [];
    return {tagName: tag.toUpperCase(), type: attrs.type || '', checked: 'checked' in attrs,
      hidden: 'hidden' in attrs, disabled: 'disabled' in attrs,
      required: 'required' in attrs, title: '',
      get textContent() { return text + children.map(child => child.textContent).join(''); },
      set textContent(value) { text = String(value); children.length = 0; },
      setAttribute(name, value) { this[name] = String(value); },
      selectionStart: 0, selectionEnd: 0,
      get value() { return value; },
      set value(text) {
        value = String(text);
        if (this.tagName === 'INPUT' && this.type === 'text') value = value.replace(/[\r\n]/g, '');
        if (this.tagName === 'TEXTAREA') value = value.replace(/\r\n?/g, '\n');
        this.selectionStart = this.selectionEnd = value.length;
      },
      focus() { if (!this.disabled && !this.hidden) document.activeElement = this; },
      classList: {toggle() {}},
      setRangeText(text, start, end) {
        const before = this.value;
        this.value = before.slice(0, start) + text + before.slice(end);
        this.selectionStart = this.selectionEnd = start + text.length;
      },
      showModal() { this.open = true; }, close() { this.open = false; },
      replaceChildren() { text = ''; children.length = 0; }, append(...nodes) { children.push(...nodes); },
      get children() { return children; }, get childElementCount() { return children.length; }};
  }
  for (const match of html.matchAll(/<(\w+)\b([^>]*)>/g)) {
    const attrs = Object.fromEntries([...match[2].matchAll(/([\w-]+)(?:="([^"]*)")?/g)]
      .map(attr => [attr[1], attr[2] ?? '']));
    if (attrs.id) elements[attrs.id] = element(match[1], attrs);
  }
  const form = elements.capture;
  document.createElement = tag => element(tag, {});
  const modes = ['new', 'note', 'promote', 'append'].map(value => element('input', {type: 'radio', value}));
  Object.defineProperty(modes, 'value', {get() { return this.find(input => input.checked)?.value; },
    set(value) { this.forEach(input => input.checked = input.value === value); }});
  form.elements = {mode: modes};
  function fire(target, type, properties = {}) {
    const event = {target, defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; }, ...properties};
    for (const current of target === form ? [form] : [target, form]) {
      current['on' + type]?.(event);
    }
    return event;
  }
  form.requestSubmit = () => {
    const invalid = Object.values(elements).find(control => !control.disabled && control.required && !control.value);
    if (invalid) { invalid.focus(); return; }
    fire(form, 'submit');
  };
  const requests = [];
  runInNewContext(source, {document, localStorage, Blob, crypto: {randomUUID},
    navigator: {}, window: {addEventListener(name, handler) { listeners[name] = handler; }, confirm}, setInterval() {},
    fetch: async (url, options) => {
      requests.push({url, headers: options?.headers, capture: options?.body && JSON.parse(options.body)});
      return respond(url, options);
    }});
  const editor = () => elements.logThought && !elements.logThought.hidden ? elements.logThought : elements.thought;
  return {elements, storage, requests, editor, fire, form, listeners,
    get focused() { return document.activeElement; },
    queued: () => Object.entries(storage).filter(([key]) => key.startsWith(outboxPrefix)).map(([, value]) => JSON.parse(value)),
    mode(value) { const input = modes.find(input => input.value === value); input.checked = true; input.onchange(); },
    type(text, target = editor()) { target.value = text; fire(target, 'input'); },
    key(properties = {}, target = editor()) {
      const event = fire(target, 'keydown', {key: 'Enter', ...properties});
      if (!event.defaultPrevented && event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) {
        if (target.tagName === 'TEXTAREA') {
          target.setRangeText('\n', target.selectionStart, target.selectionEnd);
          fire(target, 'input');
        } else form.requestSubmit();
      }
      return event;
    },
    paste(text, target = editor()) {
      const event = fire(target, 'paste', {clipboardData: {getData: () => text}});
      if (!event.defaultPrevented) {
        target.setRangeText(text, target.selectionStart, target.selectionEnd);
        fire(target, 'input');
      }
      return event;
    }};
}

test('plain Enter captures a New Log without sentence validation', async () => {
  const app = boot();
  await settle();
  app.type('Two sentences. Still one line!');
  app.key();
  assert.equal(app.queued().length, 1);
  assert.equal(app.queued()[0].capture.text, 'Two sentences. Still one line!');
  assert.equal(app.editor().tagName, 'INPUT');
  assert.equal(app.editor().type, 'text');
  assert.equal(app.storage[draftKey], '');
  assert.equal(app.editor().value, '');
  assert.equal(app.elements.thought.value, '');
});

test('stored multiline drafts are projected as one log line without changing the draft', () => {
  const text = 'First line\nSecond line\n\nThird line';
  const app = boot({[draftKey]: text, 'logger.note': 'Notes/existing.md'});
  assert.equal(app.editor().value, 'First line Second line Third line');
  assert.equal(app.storage[draftKey], text);
  app.mode('note');
  assert.equal(app.editor().tagName, 'TEXTAREA');
  assert.equal(app.editor().value, text);
  app.mode('new');
  assert.equal(app.editor().value, 'First line Second line Third line');
  app.mode('append');
  assert.equal(app.editor().value, text);
  assert.equal(app.storage[draftKey], text);
});

for (const mode of ['new', 'note', 'append']) {
  test(`${mode}: pasted line breaks retain word boundaries and replace the selection`, () => {
    const app = boot({'logger.mode': mode, 'logger.note': 'Notes/existing.md'});
    const text = 'first\r\n  second\rthird\n\nfourth\u2028fifth\u2029sixth';
    app.type('Before replace after');
    app.editor().selectionStart = 7;
    app.editor().selectionEnd = 14;
    app.paste(text);
    const expected = 'Before ' + (mode === 'new' ? 'first second third fourth fifth sixth' : text.replace(/\r\n?/g, '\n')) + ' after';
    assert.equal(app.editor().value, expected);
    assert.equal(app.storage[draftKey], expected);
    app.mode(mode === 'new' ? 'note' : 'new');
    app.mode(mode);
    assert.equal(app.editor().value, expected);
  });
}

for (const mode of ['new', 'note', 'append']) {
  test(`${mode}: IME Enter and modifier shortcuts do not capture during composition`, async () => {
    const app = boot({'logger.mode': mode, 'logger.note': 'Notes/existing.md', 'logger.draftTitle': 'A title'});
    await settle();
    app.type('変換');
    for (const modifier of [{}, {ctrlKey: true}, {metaKey: true}]) {
      app.key({...modifier, isComposing: true});
      app.key({...modifier, keyCode: 229});
    }
    assert.equal(app.queued().length, 0);
    assert.equal(app.editor().value, '変換');
    app.fire(app.editor(), 'compositionstart');
    app.key({ctrlKey: true});
    app.form.requestSubmit();
    assert.equal(app.queued().length, 0);
    app.fire(app.editor(), 'compositionend');
    app.key({ctrlKey: true});
    assert.equal(app.queued().length, 1);
    assert.equal(app.queued()[0].capture.text, '変換');
  });
}

for (const mode of ['new', 'note', 'append']) {
  test(`${mode}: only the visible controls are enabled and required, with focus on the right field`, () => {
    const app = boot({'logger.mode': mode, 'logger.note': 'Notes/existing.md'});
    function check(selected) {
      assert.equal(app.elements.logThought.hidden, selected !== 'new');
      assert.equal(app.elements.logThought.disabled, selected !== 'new');
      assert.equal(app.elements.logThought.required, selected === 'new');
      assert.equal(app.elements.thought.hidden, selected === 'new');
      assert.equal(app.elements.thought.disabled, selected === 'new');
      assert.equal(app.elements.thought.required, selected === 'append');
      assert.equal(app.elements.titleRow.hidden, selected !== 'note');
      assert.equal(app.elements.noteTitle.required, selected === 'note');
      assert.equal(app.elements.noteTitle.disabled, selected !== 'note');
      assert.equal(app.focused, selected === 'note' ? app.elements.noteTitle : app.editor());
    }
    check(mode);
    for (const selected of ['note', 'new', 'append']) { app.mode(selected); check(selected); }
  });
}

for (const mode of ['new', 'note', 'append']) {
  for (const shortcut of ['ctrlKey', 'metaKey', 'button']) {
    test(`${mode}: ${shortcut} captures through the existing outbox`, async () => {
      const app = boot({'logger.mode': mode, 'logger.note': 'Notes/existing.md', 'logger.draftTitle': 'A title'});
      await settle();
      app.type('First');
      if (mode !== 'new') {
        app.key();
        assert.equal(app.queued().length, 0);
        assert.equal(app.editor().value, 'First\n');
        app.paste('Second\nThird');
      }
      const expected = app.editor().value;
      if (shortcut === 'button') app.form.requestSubmit();
      else app.key({[shortcut]: true});
      assert.equal(app.queued().length, 1);
      const capture = app.queued()[0].capture;
      assert.equal(capture.mode, mode);
      assert.equal(capture.text, expected);
      if (mode === 'note') assert.equal(capture.title, 'A title');
      if (mode === 'append') assert.equal(capture.note, 'Notes/existing.md');
      assert.equal(app.editor().value, '');
      assert.equal(app.focused, app.editor());
    });
  }
  test(`${mode}: rejected multiline captures recover without losing their draft or destination`, async () => {
    const text = 'Rejected first\nRejected second';
    const capture = {id: randomUUID(), mode, text, title: 'Recovered title',
      folder: 'OldLogs', template: 'Templates/Old.md', note: 'Notes/old.md'};
    const key = outboxPrefix + '1.rejected';
    const app = boot({'logger.mode': mode === 'new' ? 'note' : 'new',
      [key]: JSON.stringify({capture, error: 'Destination unavailable', label: 'Old note'})});
    await settle();
    assert.equal(app.elements.recover.hidden, false);
    app.elements.recover.onclick();
    assert.equal(app.elements.recover.hidden, true);
    assert.equal(app.storage[draftKey], text);
    assert.equal(app.editor().value, mode === 'new' ? 'Rejected first Rejected second' : text);
    assert.equal(app.focused, app.editor());
    const restored = boot(app.storage);
    assert.equal(restored.elements.thought.value, text);
    restored.mode(mode === 'note' ? 'append' : 'note');
    assert.equal(restored.editor().value, text);
    if (mode === 'new') {
      assert.equal(app.storage['logger.folder'], 'OldLogs');
      assert.equal(app.storage['logger.template'], 'Templates/Old.md');
    }
    if (mode === 'append') assert.equal(app.storage['logger.note'], 'Notes/old.md');
    if (mode === 'note') assert.equal(app.elements.noteTitle.value, 'Recovered title');
    app.form.requestSubmit();
    assert.equal(app.queued().length, 1);
    assert.notEqual(app.queued()[0].capture.id, capture.id);
    assert.equal(app.queued()[0].capture.text, mode === 'new' ? 'Rejected first Rejected second' : text);
  });
}

test('recovery does not overwrite a current log draft', () => {
  const key = outboxPrefix + '1.rejected';
  const app = boot({[key]: JSON.stringify({capture: {mode: 'new', text: 'Old draft'}, error: 'Rejected'})});
  app.type('Current draft');
  app.elements.recover.onclick();
  assert.equal(app.editor().value, 'Current draft');
  assert.equal(app.queued().length, 1);
  assert.equal(app.elements.status.textContent, 'Capture or clear your current draft first.');
});

test('a server-rejected new log remains recoverable for editing and retry', async () => {
  const app = boot({}, async () => ({ok: false, status: 400,
    json: async () => ({error: 'Choose an existing destination folder.'})}));
  await settle();
  app.type('Try again');
  app.key();
  await settle();
  assert.equal(app.queued().length, 1);
  assert.equal(app.elements.recover.hidden, false);
  app.elements.recover.onclick();
  assert.equal(app.editor().value, 'Try again');
  assert.equal(app.storage[draftKey], 'Try again');
  assert.equal(app.queued().length, 0);
  app.type('Edited retry');
  app.key();
  await settle();
  assert.equal(app.queued().length, 1);
  assert.equal(app.queued()[0].capture.text, 'Edited retry');
});

test('ordinary single-line log paste preserves spacing and uses native insertion', () => {
  const app = boot();
  app.type('Before ');
  const event = app.paste('two  spaces');
  assert.equal(event.defaultPrevented, false);
  app.mode('note');
  app.mode('new');
  assert.equal(app.editor().value, 'Before two  spaces');
});

test('old offline multiline log captures are delivered unchanged and acknowledged', async () => {
  const capture = {id: randomUUID(), mode: 'new', folder: 'Logs', template: 'Templates/Log_Template.md', text: 'Old first\nOld second'};
  const app = boot({[outboxPrefix + '1.old']: JSON.stringify({capture})}, async () =>
    ({ok: true, status: 200, json: async () => ({path: 'Logs/saved.md'})}));
  await settle();
  const writes = app.requests.filter(request => request.url === '/api/capture');
  assert.equal(writes.length, 1);
  assert.deepEqual(writes[0].capture, capture);
  assert.equal(app.queued().length, 0);
  assert.equal(app.elements.status.textContent, 'Saved to Logs/saved.md');
});

test('empty logs and appends cannot capture; regular notes still allow an empty body', async () => {
  const app = boot({'logger.note': 'Notes/existing.md'});
  await settle();
  app.key();
  assert.equal(app.queued().length, 0);
  app.type('   ');
  app.form.requestSubmit();
  assert.equal(app.queued().length, 0);
  app.mode('append');
  app.form.requestSubmit();
  assert.equal(app.queued().length, 0);
  app.mode('note');
  app.type('', app.editor());
  app.form.requestSubmit();
  assert.equal(app.queued().length, 0);
  app.type('Title only', app.elements.noteTitle);
  app.form.requestSubmit();
  assert.equal(app.queued().length, 1);
  assert.equal(app.queued()[0].capture.text, '');
});

test('service worker updates only the shell cache to v10, retaining unrelated caches', async () => {
  const handlers = {};
  const deleted = [];
  let installed;
  runInNewContext(readFileSync(join(__dirname, 'web/sw.js'), 'utf8'), {
    self: {addEventListener(name, handler) { handlers[name] = handler; }},
    caches: {
      async open(name) { installed = name; return {async addAll(assets) { assert.ok(assets.includes('/app.js')); }}; },
      async keys() { return ['logger-shell-v4', 'logger-shell-v5', 'logger-shell-v6', 'logger-shell-v7', 'logger-shell-v8', 'logger-shell-v9', 'logger-shell-v10', 'other-app']; },
      async delete(name) { deleted.push(name); },
    },
  });
  let pending;
  const event = {waitUntil(promise) { pending = promise; }};
  handlers.install(event); await pending;
  assert.equal(installed, 'logger-shell-v10');
  handlers.activate(event); await pending;
  assert.deepEqual(deleted, ['logger-shell-v4', 'logger-shell-v5', 'logger-shell-v6', 'logger-shell-v7', 'logger-shell-v8', 'logger-shell-v9']);
});

test('settings keep independent destinations, templates and formats in bound timestamped captures', async () => {
  const app = boot({'logger.folder': 'Inbox', 'logger.template': 'Templates/Lead.md',
    'logger.noteFolder': 'Knowledge', 'logger.noteTemplate': '', 'logger.logFilename': 'log-{{DATE}}',
    'logger.noteFilename': 'note-{{TIME:HH_mm_ss_SSS}}'});
  await settle();
  app.type('A capture'); app.key();
  let capture = app.queued()[0].capture;
  assert.equal(capture.version, 2);
  assert.equal(capture.vault, '/test/vault');
  assert.equal(capture.folder, 'Inbox');
  assert.equal(capture.template, 'Templates/Lead.md');
  assert.equal(capture.filename, 'log-{{DATE}}');
  assert.match(capture.capturedAt, /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}[+-]\d\d:\d\d$/);
  app.mode('note'); app.type('Title', app.elements.noteTitle); app.type('Body');
  app.form.requestSubmit();
  capture = app.queued().find(entry => entry.capture.mode === 'note').capture;
  assert.equal(capture.folder, 'Knowledge');
  assert.equal(capture.template, '');
  assert.equal(capture.filename, 'note-{{TIME:HH_mm_ss_SSS}}');
  app.elements.settings.onclick();
  assert.equal(app.elements.logFilename.value, 'log-{{DATE}}');
  assert.equal(app.elements.noteFilename.value, 'note-{{TIME:HH_mm_ss_SSS}}');
  assert.equal(app.elements.noteFolderSetting.textContent, 'Knowledge');
  assert.equal(app.elements.noteTemplateSetting.textContent, 'None');
});

test('local folder picker changes only future captures and refuses to retarget a draft', async () => {
  const app = boot({'logger.vault': '', 'logger.serverVault': ''}, async (url, options) => {
    if (url === '/api/context') return {ok: true, json: async () => ({vault: '/qa/a', chooser: true})};
    if (url === '/api/roots') return {ok: true, json: async () => ({roots: ['/qa/a', '/qa/b']})};
    if (url.startsWith('/api/roots?')) return {ok: true, json: async () => ({folders: []})};
    if (url === '/api/vault') return {ok: true, json: async () => ({vault: JSON.parse(options.body).path})};
    throw Error('Offline capture transport');
  });
  await settle();
  assert.equal(app.storage['logger.vault'], '/qa/a');
  app.type('First root'); app.key(); await settle();
  await app.elements.vaultPicker.onclick(); await settle();
  assert.deepEqual(app.elements.items.children.map(child => child.textContent), ['/qa/a', '/qa/b']);
  await app.elements.items.children[1].onclick(); await settle();
  await app.elements.choose.onclick();
  assert.equal(app.storage['logger.vault'], '/qa/b');
  assert.equal(app.queued()[0].capture.vault, '/qa/a');
  app.type('Second root');
  app.elements.vaultPath.value = '/qa/a';
  await app.elements.applyVault.onclick();
  assert.equal(app.storage['logger.vault'], '/qa/b');
  assert.match(app.elements.settingsStatus.textContent, /draft/i);
  app.key();
  assert.deepEqual(app.queued().map(entry => entry.capture.vault), ['/qa/a', '/qa/b']);
});

test('progression seeds promotion with the full working body and its original path and revision', async () => {
  const app = boot({'logger.noteTemplate': 'Templates/Finding_Template.md'}, async url => {
    if (url.startsWith('/api/browse?')) return {ok: true, json: async () => ({folders: [], notes: ['original.md'], titles: {'original.md': 'Original capture'}})};
    if (url.startsWith('/api/note?')) return {ok: true, json: async () => ({capture: 'Original capture', type: 'Lead', revision: 'revision-one', body: 'Existing body\n\nAppended passage\n'})};
    throw Error('Offline');
  });
  assert.equal(app.elements.promotionMode.hidden, true);
  app.elements.settings.onclick();
  app.elements.progressionPreset.onclick();
  app.elements.progressionEnabled.checked = true;
  app.elements.done.onclick();
  assert.equal(app.elements.newLabel.textContent, 'New Lead');
  assert.equal(app.elements.noteLabel.textContent, 'New Finding');
  assert.equal(app.elements.promotionMode.hidden, false);
  app.mode('promote'); await settle();
  assert.ok(app.requests.some(request => request.url.includes('&type=Lead')));
  await app.elements.items.children[0].onclick(); await settle();
  assert.equal(app.elements.originalCapture.textContent, 'Original capture');
  assert.equal(app.editor().value, 'Existing body\n\nAppended passage\n');
  assert.equal(app.elements.noteTitle.value, '');
  assert.equal(app.focused, app.elements.noteTitle);
  app.type('Developed title', app.elements.noteTitle);
  app.type('Edited development'); app.key({ctrlKey: true});
  const capture = app.queued()[0].capture;
  assert.equal(capture.mode, 'promote');
  assert.equal(capture.note, 'original.md');
  assert.equal(capture.revision, 'revision-one');
  assert.equal(capture.template, 'Templates/Finding_Template.md');
  assert.deepEqual(capture.progression, ['Lead', 'Finding', 'Brief', 'Dossier', 'Operation']);
  assert.equal(capture.title, 'Developed title');
  assert.equal(capture.text, 'Edited development');
  assert.equal(capture.bodyMode, 'replace');
  assert.equal(capture.vault, '/test/vault');
  assert.equal(capture.filename, undefined);
  assert.equal(capture.folder, undefined);
});

for (const mode of ['new', 'note', 'promote']) {
  test(`${mode}: recovery retains the queued vault, capture time and selected options`, async () => {
    const capture = {id: randomUUID(), version: 2, vault: '/qa/original', capturedAt: '2026-11-17T23:05:06.007-08:00',
      mode, text: 'Original draft', title: 'Title', folder: 'Originals', template: 'Templates/Original.md',
      filename: 'original-{{DATE}}', note: 'Originals/lead.md', revision: 'original-revision', progression: ['Lead', 'Finding']};
    const key = outboxPrefix + '1.original';
    const app = boot({[key]: JSON.stringify({capture, error: 'Rejected', promotion: {capture: 'Raw capture'}})});
    app.elements.recover.onclick();
    assert.equal(app.storage['logger.vault'], '/qa/original');
    assert.equal(app.editor().value, 'Original draft');
    if (mode !== 'new') assert.equal(app.elements.noteTitle.value, 'Title');
    app.form.requestSubmit();
    const retried = app.queued()[0].capture;
    assert.equal(retried.vault, capture.vault);
    assert.equal(retried.capturedAt, capture.capturedAt);
    assert.equal(retried.template, capture.template);
    if (mode === 'promote') {
      assert.equal(retried.note, capture.note);
      assert.equal(retried.revision, capture.revision);
      assert.equal(Object.hasOwn(retried, 'bodyMode'), false);
    } else {
      assert.equal(retried.folder, capture.folder);
      assert.equal(retried.filename, capture.filename);
    }
  });
}

test('legacy offline payload stays unchanged but is pinned to the original configured vault', async () => {
  const capture = {id: randomUUID(), mode: 'new', folder: 'Logs', template: 'Templates/Old.md', text: 'Old\nmultiline'};
  const key = outboxPrefix + '1.old';
  const app = boot({'logger.serverVault': '/original/vault', 'logger.vault': '/new/vault', [key]: JSON.stringify({capture})});
  await settle();
  const write = app.requests.find(request => request.url === '/api/capture');
  assert.deepEqual(write.capture, capture);
  assert.equal(write.headers['X-Logger-Vault'], encodeURIComponent('/original/vault'));
  assert.equal(app.queued()[0].vault, '/original/vault');
});

test('a stored draft remains bound when another tab changes the selected vault', () => {
  const app = boot({'logger.vault': '/qa/new', 'logger.draftVault': '/qa/original', 'logger.draft': 'Unsent thought'});
  app.key();
  assert.equal(app.queued()[0].capture.vault, '/qa/original');
});

test('explicit promotion reload preserves developed edits while updating the source revision', async () => {
  const promotion = {vault: '/test/vault', note: 'original.md', revision: 'old', capture: 'Original',
    template: '', progression: ['Lead', 'Finding']};
  const app = boot({'logger.mode': 'promote', 'logger.promotion': JSON.stringify(promotion),
    'logger.draft': 'Developed edits', 'logger.draftTitle': 'My title'}, async url => {
    if (url.startsWith('/api/note?')) return {ok: true, json: async () => ({revision: 'new', type: 'Lead', capture: 'Changed original'})};
    throw Error('Offline');
  });
  await app.elements.refreshPromotion.onclick();
  assert.equal(app.editor().value, 'Developed edits');
  assert.equal(app.elements.noteTitle.value, 'My title');
  assert.equal(app.elements.originalCapture.textContent, 'Changed original');
  app.form.requestSubmit();
  assert.equal(app.queued()[0].capture.revision, 'new');
  assert.equal(app.queued()[0].capture.text, 'Developed edits');
});

test('full-body reload requires explicit review before accepting a changed latest body', async () => {
  let accepted = false;
  const prompts = [];
  const promotion = {vault: '/test/vault', note: 'original.md', revision: 'old', capture: 'Raw',
    template: '', progression: ['Lead', 'Finding'], bodyMode: 'replace', sourceBody: 'Old body'};
  const app = boot({'logger.mode': 'promote', 'logger.promotion': JSON.stringify(promotion),
    'logger.draft': 'Pending edits', 'logger.draftTitle': 'Title'}, async url => {
    if (url.startsWith('/api/note?')) return {ok: true, json: async () => ({revision: 'new', type: 'Lead', capture: 'Raw', body: 'Latest body\n\nNew append'})};
    throw Error('Offline');
  }, message => { prompts.push(message); return accepted; });
  await app.elements.refreshPromotion.onclick();
  assert.equal(JSON.parse(app.storage['logger.promotion']).revision, 'old');
  assert.equal(app.editor().value, 'Pending edits');
  assert.match(prompts[0], /Latest body\n\nNew append/);
  assert.match(prompts[0], /Pending edits/);
  accepted = true;
  await app.elements.refreshPromotion.onclick();
  const current = JSON.parse(app.storage['logger.promotion']);
  assert.equal(current.revision, 'new');
  assert.equal(current.sourceBody, 'Latest body\n\nNew append');
  assert.equal(app.editor().value, 'Pending edits');
  app.form.requestSubmit();
  assert.equal(app.queued()[0].capture.bodyMode, 'replace');
  assert.equal(app.queued()[0].capture.revision, 'new');
});

test('replacement promotion recovery retains its marker and source snapshot across reload', () => {
  const capture = {id: randomUUID(), version: 2, vault: '/test/vault', capturedAt: '2026-11-17T23:05:06.007-08:00',
    mode: 'promote', note: 'lead.md', text: 'Edited body', title: 'Title', revision: 'old',
    template: '', progression: ['Lead', 'Finding'], bodyMode: 'replace'};
  const app = boot({[outboxPrefix + '1.new']: JSON.stringify({capture, error: 'Stale',
    promotion: {capture: 'Raw', sourceBody: 'Selected body'}})});
  app.elements.recover.onclick();
  const restored = boot(app.storage);
  assert.equal(restored.editor().value, 'Edited body');
  assert.equal(JSON.parse(restored.storage['logger.promotion']).sourceBody, 'Selected body');
  restored.form.requestSubmit();
  assert.equal(restored.queued()[0].capture.bodyMode, 'replace');
});

test('a late folder-selection response cannot retarget a newly typed draft', async () => {
  let finish;
  const app = boot({}, async url => {
    if (url === '/api/vault') return new Promise(resolve => { finish = resolve; });
    throw Error('Offline');
  });
  app.elements.vaultPath.value = '/qa/other';
  const selection = app.elements.applyVault.onclick();
  app.type('Typed while selection was pending');
  finish({ok: true, json: async () => ({vault: '/qa/other'})});
  await selection;
  assert.equal(app.storage['logger.vault'], '/test/vault');
  app.key();
  assert.equal(app.queued()[0].capture.vault, '/test/vault');
});

test('disabling progression leaves an ordinary visible mode without dropping the draft', () => {
  const app = boot({'logger.mode': 'promote', 'logger.progressionEnabled': 'true', 'logger.draft': 'Keep this draft'});
  app.elements.settings.onclick();
  app.elements.progressionEnabled.checked = false;
  app.elements.done.onclick();
  assert.equal(app.form.elements.mode.value, 'note');
  assert.equal(app.elements.promotionMode.hidden, true);
  assert.equal(app.editor().value, 'Keep this draft');
});

test('settings pickers, None and validated filename edits persist without coupling modes', async () => {
  const app = boot({'logger.template': 'Templates/Keep.md', 'logger.noteFolder': 'OldNotes',
    'logger.noteTemplate': 'Templates/Old.md'}, async url => {
    if (url.startsWith('/api/browse?')) return {ok: true, json: async () => ({folders: ['Inbox'], notes: ['Template.md']})};
    throw Error('Offline');
  });
  app.elements.settings.onclick();
  await app.elements.folderSetting.onclick();
  await app.elements.items.children[0].onclick();
  await app.elements.choose.onclick();
  assert.equal(app.storage['logger.folder'], 'Inbox');
  assert.equal(app.storage['logger.noteFolder'], 'OldNotes');
  await app.elements.noteTemplateSetting.onclick();
  await app.elements.none.onclick();
  assert.equal(app.storage['logger.noteTemplate'], '');
  assert.equal(app.storage['logger.template'], 'Templates/Keep.md');
  app.type('../unsafe', app.elements.logFilename);
  app.elements.done.onclick();
  assert.equal(app.elements.preferences.open, true);
  assert.match(app.elements.settingsStatus.textContent, /safe filename/i);
  app.type('entry-{{TIME:HH_mm_ss_SSS}}', app.elements.logFilename);
  assert.match(app.elements.logPreview.textContent, /^entry-\d\d_\d\d_\d\d_\d{3}\.md$/);
  app.elements.done.onclick();
  const restored = boot(app.storage);
  restored.elements.settings.onclick();
  assert.equal(restored.elements.logFilename.value, 'entry-{{TIME:HH_mm_ss_SSS}}');
  assert.equal(restored.elements.noteTemplateSetting.textContent, 'None');
});

test('editor labels and shortcut hints follow the real capture mode', () => {
  const app = boot({'logger.note': 'Notes/existing.md'});
  for (const [mode, label, field, kind, shortcut] of [
    ['new', 'Log entry', 'logThought', 'Single Line', 'Enter'],
    ['note', 'Note text (optional)', 'thought', 'Multiline', 'Ctrl / ⌘ Enter'],
    ['append', 'Text to append', 'thought', 'Multiline', 'Ctrl / ⌘ Enter'],
  ]) {
    app.mode(mode);
    assert.equal(app.elements.entryLabel?.textContent, label);
    assert.equal(app.elements.entryLabel?.htmlFor, field);
    assert.equal(app.elements.entryKind?.textContent, kind);
    assert.equal(app.elements.entryShortcut?.textContent, shortcut);
    assert.equal(app.elements.entryHelp?.textContent, mode === 'new'
      ? ' to capture. One thought, one line.' : ' to capture. Enter adds a new line.');
  }
});

function browseApp(stored = {}, detail = {}, confirm = () => false) {
  return boot({'logger.folder': 'Logs', ...stored}, async url => {
    if (url.startsWith('/api/browse?')) return {ok: true, json: async () => ({folders: [], notes: ['view.md'], titles: {'view.md': 'Readable title'}})};
    if (url.startsWith('/api/note?')) return {ok: true, json: async () => ({path: 'Logs/view.md', properties: {capture: 'Raw capture', aliases: ['Alias']}, capture: 'Raw capture', type: 'Lead', revision: 'view-revision', body: '# Heading\n\n<script>unsafe</script>\nFull body', yaml: 'type: Lead\ncapture: Raw capture\n', hasYaml: true, editable: true, fallback: false, ...detail})};
    throw Error('Offline');
  }, confirm);
}

const descendants = node => [node, ...node.children.flatMap(descendants)];
async function openView(app) {
  await app.elements.browse.onclick(); await app.elements.items.children[0].onclick();
}

test('View renders safe working Markdown without repeating the raw capture', async () => {
  const body = '# Heading\n\n**strong** and *emphasis* with `code`\n\n- [x] Done\n- Item\n\n1. First\n\n```js\n<script>literal</script>\n```\n\n| A | B |\n| --- | --- |\n| one | two |\n\n[Safe](https://example.com) [Bad](javascript:alert) ![Remote](https://example.com/image.png) <img src=x>';
  const app = browseApp({}, {body}); await openView(app);
  const nodes = descendants(app.elements.viewerBody);
  for (const tag of ['H1', 'STRONG', 'EM', 'CODE', 'UL', 'OL', 'TABLE', 'TH', 'TD']) assert.ok(nodes.some(node => node.tagName === tag), tag);
  assert.equal(nodes.filter(node => node.tagName === 'A').length, 1);
  assert.equal(nodes.find(node => node.tagName === 'A').href, 'https://example.com');
  assert.equal(nodes.some(node => ['IMG', 'SCRIPT', 'IFRAME'].includes(node.tagName)), false);
  assert.equal(app.elements.viewerCapture.hidden, true);
  assert.equal(app.elements.viewerCaptureText.textContent, 'Raw capture');
  assert.equal(app.elements.viewerPropertiesPanel.open, false);
  const finding = browseApp({}, {type: 'Finding', body: 'Developed'}); await openView(finding);
  assert.equal(finding.elements.viewerCapture.hidden, true);
});

test('Markdown does not activate HTML, images, wikilinks or non-HTTP protocols', async () => {
  const body = '<script>alert(1)</script> <iframe src="https://example.com"></iframe>\n\n[script](javascript:alert) [data](data:text/html,test) [file](file:///etc/passwd) [relative](/api/edit) [scheme](//example.com) [[Note]] ![image](https://example.com/image.png)';
  const app = browseApp({}, {body}); await openView(app);
  const nodes = descendants(app.elements.viewerBody);
  assert.equal(nodes.some(node => ['A', 'IMG', 'SCRIPT', 'IFRAME', 'OBJECT', 'EMBED'].includes(node.tagName)), false);
  assert.match(app.elements.viewerBody.textContent, /\[\[Note\]\]/);
  assert.equal(app.requests.some(request => /^https?:/.test(request.url)), false);
  assert.equal(app.requests.some(request => request.url === '/api/edit'), false);
});

test('Properties exist only in Edit, precede the body, and collapse on note change', async () => {
  const app = browseApp(); await openView(app);
  assert.equal(app.elements.viewerProperties, undefined);
  assert.equal(app.elements.viewerPropertiesPanel.hidden, true);
  assert.ok(html.indexOf('id="viewerPropertiesPanel"') < html.indexOf('id="viewerBodyEdit"'));
  app.elements.viewerEdit.onclick();
  assert.equal(app.elements.viewerPropertiesPanel.hidden, false);
  assert.equal(app.elements.viewerPropertiesPanel.open, false);
  app.elements.viewerPropertiesPanel.open = true;
  app.elements.viewerView.onclick();
  assert.equal(app.elements.viewerPropertiesPanel.hidden, true);
  await app.elements.viewerBack.onclick(); await app.elements.items.children[0].onclick();
  assert.equal(app.elements.viewerPropertiesPanel.open, false);
  assert.equal(app.elements.viewerPropertiesPanel.hidden, true);
});

test('editable fallback has no unsupported/read-only message and keeps YAML only in Edit', async () => {
  const app = browseApp({}, {fallback: true, editable: true}); await openView(app);
  assert.doesNotMatch(app.elements.viewerStatus.textContent, /unsupported|read.only|normal editor/i);
  assert.equal(app.elements.viewerEdit.disabled, false);
  assert.equal(app.elements.viewerPropertiesPanel.hidden, true);
  app.elements.viewerEdit.onclick();
  assert.equal(app.elements.viewerYaml.value, 'type: Lead\ncapture: Raw capture\n');
});

test('read-only ownership reason wins over Lead promotion guidance', async () => {
  for (const stored of [{}, {'logger.progressionEnabled': 'true'}]) {
    const reason = 'This note is read-only: Logger cannot preserve its ownership.';
    const app = browseApp(stored, {editable: false, readOnlyReason: reason});
    await openView(app);
    assert.equal(app.elements.viewerEdit.disabled, true);
    assert.equal(app.elements.viewerStatus.textContent, reason);
    assert.equal(app.elements.viewerCapture.hidden, true);
  }
});

test('Lead and custom first-stage captures need no empty-body placeholder', async () => {
  for (const type of ['Lead', 'Seed']) {
    const app = browseApp({'logger.progressionEnabled': 'true', 'logger.progression': 'Seed → Finding'}, {type, body: ''});
    await openView(app);
    assert.equal(app.elements.viewerCapture.hidden, false);
    assert.equal(app.elements.viewerCaptureText.textContent, 'Raw capture');
    assert.equal(app.elements.viewerBody.textContent, '');
    assert.equal(app.elements.viewerPropertiesPanel.hidden, true);
  }
});

test('removing a YAML header sends empty YAML but rechecking retains its disabled draft', async () => {
  const app = browseApp(); await openView(app); app.elements.viewerEdit.onclick();
  app.type('title: Keep this draft', app.elements.viewerYaml);
  app.elements.viewerHasYaml.checked = false; app.elements.viewerHasYaml.onchange();
  assert.equal(app.elements.viewerYaml.disabled, true);
  await app.elements.viewerSave.onclick();
  assert.equal(app.requests.at(-1).capture.hasYaml, false);
  assert.equal(app.requests.at(-1).capture.yaml, '');
  app.elements.viewerHasYaml.checked = true; app.elements.viewerHasYaml.onchange();
  assert.equal(app.elements.viewerYaml.disabled, false);
  assert.equal(app.elements.viewerYaml.value, 'title: Keep this draft');
});

test('View/Edit previews unsaved Markdown and navigation protects drafts', async () => {
  const app = browseApp({'logger.progressionEnabled': 'true'}); await openView(app);
  app.elements.viewerEdit.onclick(); app.type('# Unsaved', app.elements.viewerBodyEdit);
  app.elements.viewerView.onclick();
  assert.equal(app.elements.viewerBody.textContent, 'Unsaved');
  assert.equal(app.elements.viewerPromote.hidden, true);
  app.elements.viewerPromote.onclick();
  assert.equal(app.form.elements.mode.value, 'new');
  app.elements.viewerClose.onclick(); await app.elements.viewerBack.onclick();
  const escape = app.fire(app.elements.viewer, 'cancel');
  assert.equal(escape.defaultPrevented, true);
  assert.equal(app.elements.viewer.open, true);
  let prevented = false;
  app.listeners.beforeunload({preventDefault() { prevented = true; }});
  assert.equal(prevented, true);
  app.elements.viewerEdit.onclick();
  assert.equal(app.elements.viewerBodyEdit.value, '# Unsaved');
  app.elements.viewerCancelEdit.onclick();
  assert.equal(app.elements.viewerBodyEdit.value, '# Unsaved');
  assert.equal(app.queued().length, 0);
});

test('explicit Save preserves empty headers, path and returned revision; never queues', async () => {
  const detail = {path: 'view.md', properties: {}, type: '', capture: null, revision: 'old', body: 'Before', yaml: '', hasYaml: true, editable: true};
  const app = boot({}, async (url, options) => {
    if (url.startsWith('/api/browse?')) return {ok: true, json: async () => ({folders: [], notes: ['view.md']})};
    if (url.startsWith('/api/note?')) return {ok: true, json: async () => detail};
    if (url === '/api/edit') return {ok: true, json: async () => ({...detail, ...JSON.parse(options.body), path: 'view.md', revision: 'new'})};
    throw Error('Offline');
  });
  await openView(app); app.elements.viewerEdit.onclick(); app.type('After', app.elements.viewerBodyEdit);
  assert.equal(app.requests.filter(request => request.url === '/api/edit').length, 0);
  await app.elements.viewerSave.onclick();
  const write = app.requests.find(request => request.url === '/api/edit');
  assert.deepEqual(write.capture, {vault: '/test/vault', note: 'view.md', revision: 'old', yaml: '', hasYaml: true, body: 'After'});
  assert.equal(write.headers['X-Capture'], '1');
  assert.equal(app.elements.viewerBody.textContent, 'After');
  app.elements.viewerEdit.onclick(); app.elements.viewerHasYaml.checked = false; app.elements.viewerHasYaml.onchange();
  await app.elements.viewerSave.onclick();
  assert.equal(app.requests.at(-1).capture.revision, 'new');
  assert.equal(app.requests.at(-1).capture.hasYaml, false);
  assert.equal(app.queued().length, 0);
});

for (const status of [400, 403, 409, 500]) test(`edit HTTP ${status} retains raw fields and original revision`, async () => {
  const yaml = 'type: Lead\r\ncapture: Original\r\n';
  const detail = {path: 'view.md', properties: {}, type: 'Lead', capture: 'Original', revision: 'original', body: '', yaml, hasYaml: true, editable: true};
  const app = boot({}, async url => {
    if (url.startsWith('/api/browse?')) return {ok: true, json: async () => ({folders: [], notes: ['view.md']})};
    if (url.startsWith('/api/note?')) return {ok: true, json: async () => detail};
    if (url === '/api/edit') return {ok: false, status, json: async () => ({error: 'Rejected version'})};
    throw Error('Offline');
  });
  await openView(app); app.elements.viewerEdit.onclick();
  assert.equal(app.elements.viewerYaml.value, yaml.replace(/\r\n/g, '\n'));
  assert.equal(app.elements.viewerPropertiesPanel.open, false);
  app.type('My body', app.elements.viewerBodyEdit);
  await app.elements.viewerSave.onclick();
  assert.equal(app.requests.at(-1).capture.yaml, yaml, 'untouched YAML bytes retained despite textarea normalization');
  assert.equal(app.elements.viewerBodyEdit.value, 'My body');
  assert.equal(app.elements.viewerEditor.hidden, false);
  assert.match(app.elements.viewerStatus.textContent, /Rejected version.*retained/);
  await app.elements.viewerSave.onclick();
  assert.equal(app.requests.at(-1).capture.revision, 'original');
  assert.equal(app.queued().length, 0);
});

test('confirmed Cancel restores saved fields and clears unload guard without writing', async () => {
  const app = browseApp({}, {}, () => true); await openView(app);
  app.elements.viewerEdit.onclick(); app.type('Discard me', app.elements.viewerBodyEdit);
  app.type('title: Discard', app.elements.viewerYaml);
  app.elements.viewerCancelEdit.onclick();
  assert.equal(app.elements.viewerBodyEdit.value.startsWith('# Heading'), true);
  assert.equal(app.elements.viewerYaml.value, 'type: Lead\ncapture: Raw capture\n');
  assert.equal(app.elements.viewerEditor.hidden, true);
  app.listeners.beforeunload({preventDefault() { assert.fail('clean note must not warn'); }});
  assert.equal(app.requests.some(request => request.url === '/api/edit'), false);
});

test('Save pending blocks duplicate Save, Cancel, navigation and unload', async () => {
  let finish;
  const detail = {path: 'view.md', properties: {}, revision: 'old', body: 'Before', yaml: '', hasYaml: false, editable: true};
  const app = boot({}, async url => {
    if (url.startsWith('/api/browse?')) return {ok: true, json: async () => ({folders: [], notes: ['view.md']})};
    if (url.startsWith('/api/note?')) return {ok: true, json: async () => detail};
    if (url === '/api/edit') return new Promise(resolve => { finish = resolve; });
    throw Error('Offline');
  }, () => true);
  await openView(app); app.elements.viewerEdit.onclick(); app.type('After', app.elements.viewerBodyEdit);
  const saving = app.elements.viewerSave.onclick();
  await app.elements.viewerSave.onclick(); app.elements.viewerCancelEdit.onclick(); app.elements.viewerClose.onclick();
  await app.elements.viewerBack.onclick();
  assert.equal(app.elements.viewer.open, true);
  assert.equal(app.elements.viewerBodyEdit.disabled, true);
  let warned = false;
  app.listeners.beforeunload({preventDefault() { warned = true; }});
  assert.equal(warned, true);
  assert.equal(app.requests.filter(request => request.url === '/api/edit').length, 1);
  assert.equal(app.requests.at(-1).capture.hasYaml, false);
  finish({ok: true, json: async () => ({...detail, body: 'After', revision: 'new'})}); await saving;
  assert.equal(app.elements.viewerBody.textContent, 'After');
  assert.equal(app.elements.viewerBodyEdit.disabled, false);
});

test('failed edits retain body and raw YAML without queuing', async () => {
  const app = browseApp(); await openView(app); app.elements.viewerEdit.onclick();
  app.type('Unsaved body', app.elements.viewerBodyEdit); app.type('title: Unsaved', app.elements.viewerYaml);
  await app.elements.viewerSave.onclick();
  assert.equal(app.elements.viewerBodyEdit.value, 'Unsaved body');
  assert.equal(app.elements.viewerYaml.value, 'title: Unsaved');
  assert.equal(app.elements.viewerEditor.hidden, false);
  assert.equal(app.queued().length, 0);
  assert.match(app.elements.viewerStatus.textContent, /draft|unreachable/i);
});

test('Browse starts at the log destination, reaches root, and inspects without writing', async () => {
  const app = browseApp({[draftKey]: 'Keep draft'});
  await app.elements.browse.onclick();
  assert.match(app.requests.at(-1).url, /folder=Logs&vault=.*&titles=1/);
  assert.equal(app.elements.rootHome.hidden, false);
  await app.elements.items.children[0].onclick();
  assert.equal(app.elements.viewer.open, true);
  assert.equal(app.elements.viewerPath.textContent, 'Logs/view.md');
  assert.equal(app.elements.viewerCaptureText.textContent, 'Raw capture');
  assert.equal(app.elements.viewerPropertiesPanel.hidden, true);
  assert.match(app.elements.viewerBody.textContent, /<script>unsafe<\/script>\nFull body/);
  assert.equal(app.storage[draftKey], 'Keep draft');
  assert.equal(app.queued().length, 0);
  await app.elements.viewerBack.onclick();
  await app.elements.rootHome.onclick();
  assert.match(app.requests.at(-1).url, /folder=&vault=/);
  app.elements.cancel.onclick();
  assert.equal(app.elements.picker.open, false);
});

test('Browse removes Append only; the main Append and capture draft remain intact', async () => {
  const app = browseApp();
  await app.elements.browse.onclick(); await app.elements.items.children[0].onclick();
  assert.equal(app.elements.viewerAppend, undefined);
  assert.equal(app.form.elements.mode.some(input => input.value === 'append'), true);
  assert.equal(app.queued().length, 0);
  app.type('New draft');
  await app.elements.browse.onclick(); await app.elements.items.children[0].onclick();
  app.elements.viewerPromote.onclick();
  assert.equal(app.editor().value, 'New draft');
  assert.equal(app.queued().length, 0);
  assert.match(app.elements.viewerStatus.textContent, /draft/i);
});

test('viewer Promote preserves configured stages, revision and same-file editor route', async () => {
  const app = browseApp({'logger.progressionEnabled': 'true', 'logger.progression': 'Lead → Finding → Brief', 'logger.noteTemplate': 'Templates/Finding.md'});
  await app.elements.browse.onclick(); await app.elements.items.children[0].onclick();
  assert.equal(app.elements.viewerPromote.disabled, false);
  app.elements.viewerPromote.onclick();
  assert.equal(app.form.elements.mode.value, 'promote');
  assert.equal(app.editor().value, '# Heading\n\n<script>unsafe</script>\nFull body');
  assert.equal(app.queued().length, 0);
  app.type('Title', app.elements.noteTitle); app.form.requestSubmit();
  const capture = app.queued()[0].capture;
  assert.equal(capture.note, 'Logs/view.md');
  assert.equal(capture.revision, 'view-revision');
  assert.equal(capture.bodyMode, 'replace');
  assert.equal(capture.template, 'Templates/Finding.md');
  assert.deepEqual(capture.progression, ['Lead', 'Finding', 'Brief']);
});

test('viewer explains disabled progression and safely displays fallback text', async () => {
  for (const detail of [{}, {fallback: true, editable: false, yaml: 'custom: &anchor value\n', body: '<img src=x onerror=bad>\n'}]) {
    const app = browseApp({}, detail);
    await app.elements.browse.onclick(); await app.elements.items.children[0].onclick();
    assert.equal(app.elements.viewerPromote.disabled, true);
    assert.match(app.elements.viewerStatus.textContent, /progression|plain text/i);
    if (detail.fallback) {
      assert.equal(app.elements.viewerBody.textContent, detail.body.trimEnd());
      assert.equal(app.elements.viewerEdit.disabled, true);
      assert.equal(descendants(app.elements.viewerBody).some(node => node.tagName === 'IMG'), false);
    }
    app.elements.viewerClose.onclick();
    assert.equal(app.elements.viewer.open, false);
  }
});

test('both promotion entry points fall back to capture only for blank legacy bodies', async () => {
  for (const body of ['', ' \n\t', undefined]) {
    for (const route of ['picker', 'browse']) {
      const app = browseApp({'logger.progressionEnabled': 'true'}, {body});
      if (route === 'browse') {
        await openView(app);
        assert.equal(app.elements.viewerCapture.hidden, false);
        app.elements.viewerPromote.onclick();
      } else {
        app.mode('promote'); await settle();
        await app.elements.items.children[0].onclick();
      }
      assert.equal(app.editor().value, 'Raw capture');
      app.type('Title', app.elements.noteTitle); app.form.requestSubmit();
      assert.equal(app.queued()[0].capture.bodyMode, 'replace');
    }
  }
});

test('legacy promotion drafts and marked/unmarked outboxes keep their original body semantics', async () => {
  const promotion = {note: 'old.md', vault: '/test/vault', capture: 'Original', revision: 'old',
    template: '', progression: ['Lead', 'Finding']};
  const draft = boot({'logger.mode': 'promote', 'logger.promotion': JSON.stringify(promotion),
    'logger.draft': 'Additional text', 'logger.draftTitle': 'Title'});
  draft.form.requestSubmit();
  assert.equal(Object.hasOwn(draft.queued()[0].capture, 'bodyMode'), false);
  for (const marked of [false, true]) {
    const capture = {...draft.queued()[0].capture, ...(marked ? {bodyMode: 'replace'} : {})};
    const app = boot({[outboxPrefix + 'unchanged']: JSON.stringify({capture})});
    await settle();
    assert.deepEqual(app.requests.find(request => request.url === '/api/capture').capture, capture);
  }
});

test('viewer does not offer promotion for ordinary notes or missing captures', async () => {
  for (const detail of [{type: ''}, {type: 'Finding'}, {capture: null}, {fallback: true}, {promotionSupported: false}]) {
    const app = browseApp({'logger.progressionEnabled': 'true'}, detail);
    await app.elements.browse.onclick(); await app.elements.items.children[0].onclick();
    assert.equal(app.elements.viewerPromote.disabled, true);
    app.elements.viewerPromote.onclick();
    assert.equal(app.form.elements.mode.value, 'new');
    assert.equal(app.queued().length, 0);
  }
});

test('cancelled browsing cannot reopen a viewer from a late detail response', async () => {
  let finish;
  const app = boot({}, async url => {
    if (url.startsWith('/api/browse?')) return {ok: true, json: async () => ({folders: [], notes: ['view.md']})};
    if (url.startsWith('/api/note?')) return new Promise(resolve => { finish = resolve; });
    throw Error('Offline');
  });
  await app.elements.browse.onclick();
  const pending = app.elements.items.children[0].onclick();
  app.elements.cancel.onclick();
  finish({ok: true, json: async () => ({properties: {}, body: 'Late response'})});
  await pending;
  assert.notEqual(app.elements.viewer.open, true);
  assert.equal(app.queued().length, 0);
});

for (const kind of ['promote']) {
  test(`viewer ${kind} confirms release of empty promotion/recovery context and preserves queue`, async () => {
    let accepted = false;
    const prompts = [];
    const promotion = JSON.stringify({note: 'old.md', vault: '/test/vault', capture: 'Old capture', revision: 'old', progression: ['Lead', 'Finding']});
    const recovered = JSON.stringify({mode: 'promote', capturedAt: '2020-01-01T00:00:00.000-08:00'});
    const queued = JSON.stringify({capture: {mode: 'append', text: 'Queued text'}, error: 'Keep queued'});
    const app = browseApp({'logger.mode': 'promote', 'logger.progressionEnabled': 'true', [draftKey]: 'Old capture',
      'logger.promotion': promotion, 'logger.recovered': recovered,
      [outboxPrefix + 'pending']: queued}, {}, message => { prompts.push(message); return accepted; });
    app.type('');
    await app.elements.browse.onclick(); await app.elements.items.children[0].onclick();
    const action = app.elements[kind === 'append' ? 'viewerAppend' : 'viewerPromote'];
    action.onclick();
    assert.equal(prompts.length, 1);
    assert.match(prompts[0], /empty|context/i);
    assert.equal(app.elements.viewer.open, true);
    assert.equal(app.storage['logger.promotion'], promotion);
    assert.equal(app.storage['logger.recovered'], recovered);
    accepted = true; action.onclick();
    assert.equal(prompts.length, 2);
    assert.equal(app.elements.viewer.open, false);
    assert.equal(app.form.elements.mode.value, kind);
    assert.equal(app.storage['logger.recovered'], 'null');
    if (kind === 'append') assert.equal(app.storage['logger.promotion'], 'null');
    else assert.equal(JSON.parse(app.storage['logger.promotion']).note, 'Logs/view.md');
    assert.equal(app.storage[outboxPrefix + 'pending'], queued);
    assert.equal(app.queued().length, 1);
    const restored = boot(app.storage);
    assert.equal(restored.form.elements.mode.value, kind);
    assert.equal(restored.storage['logger.recovered'], 'null');
  });
}

test('viewer never offers to release nonempty body or title drafts', async () => {
  for (const field of ['thought', 'noteTitle']) {
    let prompts = 0;
    const context = JSON.stringify({mode: 'note', text: 'Recovered original'});
    const app = browseApp({'logger.mode': 'note', 'logger.recovered': context}, {}, () => { prompts++; return true; });
    app.type('Do not discard', app.elements[field]);
    await app.elements.browse.onclick(); await app.elements.items.children[0].onclick();
    app.elements.viewerPromote.onclick();
    assert.equal(prompts, 0);
    assert.equal(app.elements[field].value, 'Do not discard');
    assert.equal(app.storage['logger.recovered'], context);
    assert.equal(app.elements.viewer.open, true);
  }
});
