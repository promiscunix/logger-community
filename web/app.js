const $ = id => document.getElementById(id);
const read = (key, fallback) => localStorage.getItem('logger.' + key) ?? fallback;
const remember = (key, value) => localStorage.setItem('logger.' + key, value);
const join = (a, b) => a ? a + '/' + b : b;
const parent = path => path.split('/').slice(0, -1).join('/');
const workingBody = detail => typeof detail.body === 'string' && detail.body.trim() ? detail.body : detail.capture;
const defaultFilename = '{{DATE}}-{{TIME:HH_mm_ss_SSS}}';
const stagePreset = 'Lead → Finding → Brief → Dossier → Operation';
let vault = read('vault', '');
let folder = read('folder', ''), template = read('template', '');
let noteFolder = read('noteFolder', ''), noteTemplate = read('noteTemplate', '');
let logFilename = read('logFilename', defaultFilename), noteFilename = read('noteFilename', defaultFilename);
let chooser = false;
let vaultSelection = 0;
let progressionEnabled = read('progressionEnabled', 'false') === 'true', progressionNames = read('progression', stagePreset);
let promotion = JSON.parse(read('promotion', 'null'));
let recovered = JSON.parse(read('recovered', 'null'));
let note = read('note', ''), mode = read('mode', 'new');
let noteLabel = read('noteLabel', '');
const titleInput = $('noteTitle');
titleInput.value = read('draftTitle', '');
titleInput.oninput = () => { remember('draftTitle', titleInput.value); remember('draftVault', vault); };
let picking, directory, generation = 0;
let viewed = null;
let composing = false;
$('capture').oncompositionstart = () => { composing = true; };
$('capture').oncompositionend = () => { composing = false; };
const thought = $('thought');
const logThought = $('logThought');
thought.value = read('draft', '');
thought.oninput = () => { remember('draft', thought.value); remember('draftVault', vault); };
logThought.oninput = () => {
  thought.value = logThought.value;
  thought.oninput();
};
function editor() { return mode === 'new' ? logThought : thought; }
function focusDraft() { (['note', 'promote'].includes(mode) ? titleInput : editor()).focus(); }
const singleLine = text => text.replace(/\s+/g, space => /[\r\n\u2028\u2029]/.test(space) ? ' ' : space);
logThought.onpaste = event => {
  const text = event.clipboardData?.getData('text/plain');
  if (!text || !/[\r\n\u2028\u2029]/.test(text)) return;
  // Native text inputs strip newlines without adding word separators.
  event.preventDefault();
  logThought.setRangeText(singleLine(text), logThought.selectionStart, logThought.selectionEnd, 'end');
  logThought.oninput();
};
$('date').textContent = new Intl.DateTimeFormat(undefined, {weekday:'long', month:'long', day:'numeric'}).format(new Date());
function sync() {
  const stages = activeStages();
  if (mode === 'promote' && !stages.length && !promotion) { mode = 'note'; remember('mode', mode); }
  $('newLabel').textContent = 'New ' + (stages[0] || 'Log');
  $('noteLabel').textContent = 'New ' + (stages[1] || 'Note');
  $('promotionMode').hidden = !stages.length && !promotion;
  $('capture').elements.mode.forEach(input => { if (input.value === 'promote') input.disabled = !stages.length && !promotion; });
  $('vaultSetting').textContent = vault || 'Connect to Logger to choose a folder.';
  $('vaultChooser').hidden = !chooser;
  $('applyVault').disabled = $('vaultPicker').disabled = !chooser;
  $('folderSetting').textContent = folder || 'Vault root';
  $('noteFolderSetting').textContent = noteFolder || 'Vault root';
  $('noteTemplateSetting').textContent = noteTemplate || 'None';
  $('destination').textContent = (mode === 'promote' ? promotion?.note || 'Choose capture…' : mode === 'note' ? noteFolder : mode === 'append' && note ? parent(note) : folder) || 'Vault root';
  $('destination').disabled = false;
  $('destination').title = mode === 'append' ? 'Choose note to append to' : 'Choose destination folder';
  $('titleRow').hidden = !['note', 'promote'].includes(mode);
  titleInput.required = ['note', 'promote'].includes(mode);
  titleInput.disabled = !titleInput.required;
  logThought.hidden = logThought.disabled = mode !== 'new';
  logThought.required = mode === 'new';
  thought.hidden = thought.disabled = mode === 'new';
  thought.required = mode === 'append';
  // Keep the original multiline draft until the user edits or captures the log.
  logThought.value = singleLine(thought.value);
  thought.placeholder = mode === 'promote' ? 'Develop this capture…' : mode === 'note' ? 'Add note text…' : 'Add to this note…';
  $('entryLabel').htmlFor = mode === 'new' ? 'logThought' : 'thought';
  $('entryLabel').textContent = mode === 'promote' ? 'Developed body (editable)' : mode === 'new' ? 'Log entry' : mode === 'note' ? 'Note text (optional)' : 'Text to append';
  $('entryKind').textContent = mode === 'new' ? 'Single Line' : 'Multiline';
  $('entryShortcut').textContent = mode === 'new' ? 'Enter' : 'Ctrl / ⌘ Enter';
  $('entryHelp').textContent = mode === 'new' ? ' to capture. One thought, one line.' : ' to capture. Enter adds a new line.';
  $('captureKey').textContent = mode === 'new' ? '↵' : '⌘ / Ctrl ↵';
  $('templateSetting').textContent = template || 'None';
  $('target').textContent = mode === 'promote' ? promotion?.note || 'Choose capture…' : note ? noteLabel || note : 'Choose note…';
  $('targetLabel').textContent = mode === 'promote' ? 'Promote' : 'Append to';
  $('targetRow').hidden = !['append', 'promote'].includes(mode);
  $('captureContext').hidden = mode !== 'promote' || !promotion;
  $('originalCapture').textContent = promotion?.capture || '';
  $('captureLabel').textContent = mode === 'promote' ? 'Promote' : 'Capture';
  $('capture').elements.mode.value = mode;
}
if ((thought.value || titleInput.value) && read('draftVault', '') && vault !== read('draftVault', '')) switchVault(read('draftVault', ''));
if ((thought.value || titleInput.value) && vault && !read('draftVault', '')) remember('draftVault', vault);
sync();
focusDraft();
$('capture').elements.mode.forEach(input => input.onchange = () => {
  mode = input.value;
  remember('mode', mode);
  sync();
  focusDraft();
  if (mode === 'append' && !note) openPicker('note');
  if (mode === 'promote' && !promotion) openPicker('promote');
});
function status(message, error = false) {
  $('status').textContent = message;
  $('status').classList.toggle('error', error);
}
async function request(url, options) {
  let response;
  try { response = await fetch(url, {...options, headers: {'X-Capture': '1', ...options?.headers}}); }
  catch { throw new Error('Server unreachable. Your draft is on this device.'); }
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'Request failed.');
  return result;
}
function option(label, action) {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = label;
  button.onclick = action;
  $('items').append(button);
}
async function list(path) {
  const turn = ++generation;
  directory = path;
  $('location').textContent = path || 'Vault root';
  $('up').disabled = !path;
  $('choose').disabled = true;
  $('items').textContent = 'Loading…';
  try {
    const result = await request(picking === 'vault' ? '/api/roots' + (path ? '?path=' + encodeURIComponent(path) : '') :
      '/api/browse?folder=' + encodeURIComponent(path) + '&vault=' + encodeURIComponent(vault) + (['note', 'promote', 'browse'].includes(picking) ? '&titles=1' : '') +
      (picking === 'promote' ? '&type=' + encodeURIComponent(activeStages()[0] || promotion?.progression[0] || '') : ''));
    if (turn !== generation) return;
    $('items').replaceChildren();
    if (result.roots) {
      for (const root of result.roots) option(root, () => list(root));
      return;
    }
    for (const name of result.folders) option(name + '/', () => list(path === '/' ? '/' + name : join(path, name)));
    if (!['folder', 'noteFolder', 'vault'].includes(picking)) for (const name of result.notes) {
      const label = result.titles?.[name] || name;
      option(label, () => select(join(path, name), label));
    }
    if (!$('items').childElementCount) $('items').textContent = ['folder', 'noteFolder'].includes(picking) ? 'No subfolders.' : 'No matching files.';
    $('choose').disabled = false;
  } catch (e) { if (turn === generation) $('items').textContent = e.message; }
}
function openPicker(kind) {
  picking = kind;
  $('pickerTitle').textContent = {vault:'Choose folder or vault', folder:'Log destination folder', noteFolder:'Note destination folder', template:'Log template', noteTemplate:'Note template', note:'Append to note', promote:'Choose capture to promote', browse:'Browse notes'}[kind];
  $('choose').hidden = !['folder', 'noteFolder', 'vault'].includes(kind);
  $('none').hidden = !['template', 'noteTemplate'].includes(kind);
  $('rootHome').hidden = !['vault', 'browse'].includes(kind);
  $('rootHome').textContent = kind === 'vault' ? 'Allowed folders' : 'Vault root';
  $('picker').showModal();
  return list(kind === 'vault' ? '' : kind === 'template' ? parent(template) : kind === 'noteTemplate' ? parent(noteTemplate) : kind === 'promote' ? '' : kind === 'note' ? (note ? parent(note) : '') : kind === 'noteFolder' ? noteFolder : folder);
}
async function select(path, label) {
  if (picking === 'browse') return inspectNote(path, label);
  if (picking === 'promote') {
    try {
      if (thought.value || titleInput.value) throw Error('Capture or clear your current draft before choosing another capture.');
      const selectedVault = vault, turn = ++generation;
      const detail = await request('/api/note?note=' + encodeURIComponent(path) + '&vault=' + encodeURIComponent(vault));
      if (turn !== generation || selectedVault !== vault || mode !== 'promote') return;
      const stages = activeStages();
      if (!stages.length || String(detail.type).toLowerCase() !== stages[0].toLowerCase() || typeof detail.capture !== 'string' || !detail.revision)
        throw Error('Choose a capture with the first progression type and a capture property.');
      promotion = {note: path, revision: detail.revision, capture: detail.capture, vault, template: noteTemplate, progression: stages,
        bodyMode: 'replace', sourceBody: detail.body || ''};
      remember('promotion', JSON.stringify(promotion));
      thought.value = workingBody(detail); thought.oninput();
      titleInput.value = ''; remember('draftTitle', '');
      sync(); $('picker').close(); titleInput.focus();
    } catch (e) { $('items').textContent = e.message; status(e.message, true); }
    return;
  }
  if (picking === 'vault') {
    if (await chooseVault(path)) $('picker').close();
    return;
  }
  if (picking === 'folder') {
    folder = path;
  } else if (picking === 'noteFolder') noteFolder = path;
  else if (picking === 'noteTemplate') noteTemplate = path;
  else if (picking === 'template') template = path;
  else { note = path; noteLabel = label; remember('noteLabel', label); }
  remember(picking, path);
  saveVaultPreferences();
  sync();
  $('picker').close();
}
$('up').onclick = () => list(parent(directory));
$('choose').onclick = () => select(directory);
$('rootHome').onclick = () => list('');
$('none').onclick = () => select('');
$('cancel').onclick = () => { ++generation; $('picker').close(); };
$('picker').oncancel = () => { ++generation; };
$('browse').onclick = () => openPicker('browse');
// Deliberately small Markdown subset: all note text enters through textContent.
function textNode(text) {
  const node = document.createElement('span'); node.textContent = text; return node;
}
function inlineMarkdown(target, text, depth = 0) {
  if (depth > 8) { target.append(textNode(text)); return; }
  const tokens = /(!?\[[^\]\n]*\]\([^\s)]*\)|`[^`\n]+`|\*\*[^*\n]+\*\*|__[^_\n]+__|\*[^*\n]+\*|_[^_\n]+_)/g;
  let end = 0;
  for (const match of text.matchAll(tokens)) {
    target.append(textNode(text.slice(end, match.index)));
    const token = match[0]; let node;
    if (token.startsWith('!')) node = textNode(token);
    else if (token.startsWith('[')) {
      const link = /^\[([^\]]*)\]\((.*)\)$/.exec(token);
      if (/^https?:\/\/[^\s<>"'\\]+$/i.test(link[2])) {
        node = document.createElement('a'); node.href = link[2];
        node.rel = 'noopener noreferrer'; node.referrerPolicy = 'no-referrer'; node.textContent = link[1];
      } else node = textNode(token);
    } else if (token.startsWith('`')) { node = document.createElement('code'); node.textContent = token.slice(1, -1); }
    else {
      const strong = token.startsWith('**') || token.startsWith('__');
      node = document.createElement(strong ? 'strong' : 'em');
      inlineMarkdown(node, token.slice(strong ? 2 : 1, strong ? -2 : -1), depth + 1);
    }
    target.append(node); end = match.index + token.length;
  }
  target.append(textNode(text.slice(end)));
}
function renderMarkdown(target, body) {
  target.replaceChildren();
  if (!body) { target.textContent = '(Empty body)'; return; }
  const lines = body.replace(/\r\n?/g, '\n').split('\n');
  const cells = line => line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(cell => cell.trim());
  const separator = line => cells(line).every(cell => /^:?-{3,}:?$/.test(cell));
  let list = null;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!line.trim()) { list = null; continue; }
    const fence = /^\s{0,3}(`{3,}|~{3,})/.exec(line);
    if (fence) {
      const content = [], marker = fence[1][0], length = fence[1].length;
      while (++i < lines.length && !new RegExp('^\\s{0,3}' + marker + '{' + length + ',}\\s*$').test(lines[i])) content.push(lines[i]);
      const pre = document.createElement('pre'), code = document.createElement('code');
      code.textContent = content.join('\n'); pre.append(code); target.append(pre); list = null; continue;
    }
    if (line.includes('|') && i + 1 < lines.length && separator(lines[i + 1])) {
      const table = document.createElement('table'), head = document.createElement('thead'), tbody = document.createElement('tbody');
      const row = (values, tag) => { const tr = document.createElement('tr'); for (const value of values) {
        const cell = document.createElement(tag); if (tag === 'th') cell.scope = 'col'; inlineMarkdown(cell, value); tr.append(cell);
      } return tr; };
      head.append(row(cells(line), 'th')); i++;
      while (i + 1 < lines.length && lines[i + 1].trim() && lines[i + 1].includes('|')) tbody.append(row(cells(lines[++i]), 'td'));
      table.append(head, tbody); const scroll = document.createElement('div'); scroll.className = 'markdown-table';
      scroll.tabIndex = 0; scroll.setAttribute('role', 'region'); scroll.setAttribute('aria-label', 'Note table');
      scroll.append(table); target.append(scroll); list = null; continue;
    }
    const heading = /^(#{1,6})\s+(.+)$/.exec(line), item = /^\s*(?:([-+*])|\d+[.)])\s+(.+)$/.exec(line);
    if (heading) { const node = document.createElement('h' + heading[1].length); inlineMarkdown(node, heading[2]); target.append(node); list = null; }
    else if (item) {
      const tag = item[1] ? 'ul' : 'ol';
      if (!list || list.tagName.toLowerCase() !== tag) { list = document.createElement(tag); target.append(list); }
      const li = document.createElement('li'), task = /^\[([ xX])\]\s+(.*)$/.exec(item[2]);
      if (task) {
        const check = document.createElement('input'); check.type = 'checkbox'; check.disabled = true;
        check.checked = task[1] !== ' '; check.setAttribute('aria-label', check.checked ? 'Completed task' : 'Incomplete task');
        li.append(check); inlineMarkdown(li, task[2]);
      } else inlineMarkdown(li, item[2]);
      list.append(li);
    } else {
      const paragraph = document.createElement('p'); const content = [line];
      while (i + 1 < lines.length && lines[i + 1].trim() && !/^\s*(?:#{1,6}\s|[-+*]\s|\d+[.)]\s|`{3,}|~{3,})/.test(lines[i + 1]) &&
        !(lines[i + 1].includes('|') && i + 2 < lines.length && separator(lines[i + 2]))) content.push(lines[++i]);
      inlineMarkdown(paragraph, content.join('\n')); target.append(paragraph); list = null;
    }
  }
}
function viewerDirty() {
  return viewed && (viewed.draft.body !== (viewed.detail.body || '') || viewed.draft.yaml !== (viewed.detail.yaml || '') || viewed.draft.hasYaml !== (viewed.detail.hasYaml === true));
}
function leaveViewer() {
  if (viewed?.saving) { $('viewerStatus').textContent = 'Saving… Wait for the result before leaving.'; return false; }
  return !viewerDirty() || window.confirm('Discard unsaved note edits? This cannot be undone.');
}
function loadViewerFields() {
  $('viewerBodyEdit').value = viewed.draft.body; $('viewerYaml').value = viewed.draft.yaml;
  $('viewerHasYaml').checked = viewed.draft.hasYaml;
}
function renderViewer() {
  if (!viewed) return;
  const {detail, editing, saving, draft} = viewed, dirty = viewerDirty(), stages = activeStages();
  const eligible = !detail.fallback && detail.promotionSupported !== false && stages.length && String(detail.type).toLowerCase() === stages[0].toLowerCase() && typeof detail.capture === 'string' && detail.revision;
  $('viewerView').setAttribute('aria-pressed', String(!editing)); $('viewerEdit').setAttribute('aria-pressed', String(editing));
  $('viewerEdit').disabled = saving || detail.editable !== true;
  $('viewerView').disabled = saving;
  $('viewerBody').hidden = editing; $('viewerEditor').hidden = !editing;
  $('viewerPropertiesPanel').hidden = !editing;
  $('viewerSave').hidden = $('viewerCancelEdit').hidden = !editing;
  for (const id of ['viewerSave', 'viewerCancelEdit', 'viewerBodyEdit', 'viewerHasYaml']) $(id).disabled = saving;
  $('viewerYaml').disabled = saving || !draft.hasYaml;
  $('viewerSave').textContent = saving ? 'Saving…' : 'Save';
  $('viewerPromote').hidden = editing || dirty || !eligible;
  $('viewerPromote').disabled = saving || editing || dirty || !eligible;
  const type = String(detail.type).toLowerCase();
  const captureNote = typeof detail.capture === 'string' && (type === 'lead' || (type !== 'finding' && stages.length && type === stages[0].toLowerCase()));
  $('viewerCapture').hidden = editing || !captureNote || !!draft.body.trim();
  $('viewerCaptureText').textContent = detail.capture || '';
  if (captureNote && !draft.body.trim()) $('viewerBody').replaceChildren();
  else renderMarkdown($('viewerBody'), draft.body);
  $('viewerStatus').textContent = saving ? 'Saving…' : dirty ? 'Unsaved note draft. View is a preview; return to Edit to Save or Cancel.' :
    editing ? 'Editing this file. Save is explicit; Cancel discards edits.' : detail.editable !== true && detail.readOnlyReason ? detail.readOnlyReason :
    detail.fallback && detail.editable !== true ? 'Plain text properties are unsupported; edit this note in your normal editor.' :
    !stages.length && String(detail.type).toLowerCase() === 'lead' ? 'To promote this Lead, enable note progression in Settings (Lead → Finding).' :
    eligible ? 'Promote opens the capture editor for this same file.' : detail.editable !== true ? 'This note is read-only. Edit it in your normal editor.' : 'Only a first-stage note with a capture property can be promoted.';
}
for (const [id, key] of [['viewerBodyEdit', 'body'], ['viewerYaml', 'yaml']]) $(id).oninput = () => {
  if (!viewed || viewed.saving) return;
  viewed.draft[key] = $(id).value;
  // Do not rebuild the preview on each keystroke; retain editor selection/focus.
  $('viewerStatus').textContent = viewerDirty() ? 'Unsaved note draft.' : 'No unsaved changes.';
};
$('viewerHasYaml').onchange = () => { if (viewed && !viewed.saving) { viewed.draft.hasYaml = $('viewerHasYaml').checked; renderViewer(); } };
$('viewerEdit').onclick = () => { if (viewed?.detail.editable === true && !viewed.saving) { viewed.editing = true; renderViewer(); $('viewerBodyEdit').focus(); } };
$('viewerView').onclick = () => { if (viewed && !viewed.saving) { viewed.editing = false; renderViewer(); } };
$('viewerCancelEdit').onclick = () => {
  if (!viewed || !leaveViewer()) return;
  viewed.draft = {body: viewed.detail.body || '', yaml: viewed.detail.yaml || '', hasYaml: viewed.detail.hasYaml === true};
  viewed.editing = false; loadViewerFields(); renderViewer(); $('viewerEdit').focus();
};
$('viewerSave').onclick = async () => {
  if (!viewed || viewed.saving || !viewed.editing || viewed.detail.editable !== true) return;
  const selected = viewed;
  if (selected.vault !== vault) { $('viewerStatus').textContent = 'Vault changed. Your draft is retained; do not save to a different vault.'; return; }
  selected.saving = true; renderViewer();
  try {
    const result = await request('/api/edit', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({vault: selected.vault, note: selected.path, revision: selected.detail.revision,
        yaml: selected.draft.hasYaml ? selected.draft.yaml : '', hasYaml: selected.draft.hasYaml, body: selected.draft.body})});
    if (viewed !== selected) return;
    if (result.path !== selected.path || typeof result.revision !== 'string' || typeof result.body !== 'string' || typeof result.yaml !== 'string' || typeof result.hasYaml !== 'boolean')
      throw Error('Save returned an unexpected result. Keep your draft and check the file before retrying.');
    selected.detail = result; selected.draft = {body: result.body, yaml: result.yaml, hasYaml: result.hasYaml};
    selected.editing = false; selected.saving = false; loadViewerFields(); renderViewer();
    $('viewerStatus').textContent = 'Saved to ' + selected.path; $('viewerEdit').focus();
  } catch (e) { selected.saving = false; if (viewed === selected) { renderViewer(); $('viewerStatus').textContent = e.message + ' Your note draft is retained. Nothing was queued.'; } }
};
window.addEventListener('beforeunload', event => { if (viewerDirty() || viewed?.saving) { event.preventDefault(); event.returnValue = ''; } });
async function inspectNote(path, label) {
  const turn = ++generation, selectedVault = vault;
  try {
    const detail = await request('/api/note?note=' + encodeURIComponent(path) + '&vault=' + encodeURIComponent(vault) + '&view=1');
    if (turn !== generation || selectedVault !== vault || picking !== 'browse') return;
    viewed = {path, label, vault, directory, detail, editing: false, saving: false,
      draft: {body: detail.body || '', yaml: detail.yaml || '', hasYaml: detail.hasYaml === true}};
    $('viewerPath').textContent = path;
    $('viewerPropertiesPanel').open = false;
    loadViewerFields(); renderViewer();
    $('picker').close(); $('viewer').showModal();
  } catch (e) { if (turn === generation) $('items').textContent = e.message; }
}
function closeViewer() {
  if (!leaveViewer()) return;
  ++generation; viewed = null; $('viewer').close(); $('browse').focus();
}
$('viewerClose').onclick = closeViewer;
$('viewer').oncancel = event => { event.preventDefault(); closeViewer(); };
$('viewerBack').onclick = () => {
  if (!leaveViewer()) return;
  const path = viewed?.directory ?? folder;
  viewed = null; $('viewer').close(); $('picker').showModal(); return list(path);
};
function promoteViewedNote() {
  if (!viewed) return;
  if (viewed.saving || viewerDirty() || viewed.editing) {
    $('viewerStatus').textContent = 'Save or Cancel your note draft before promoting.'; return;
  }
  if (thought.value || (!logThought.hidden && logThought.value) || titleInput.value) {
    $('viewerStatus').textContent = 'Capture or clear your current draft before opening another editor.'; return;
  }
  if (viewed.vault !== vault) { $('viewerStatus').textContent = 'The selected vault changed. Close and browse again.'; return; }
  if ($('viewerPromote').disabled) return;
  if (promotion || recovered) {
    if (!window.confirm('Release the empty editor’s previous promotion or recovery context and open Promote? Queued captures will not change.')) return;
    promotion = null; recovered = null;
    remember('promotion', 'null'); remember('recovered', 'null');
    remember('draftVault', '');
  }
  mode = 'promote'; remember('mode', mode);
  promotion = {note: viewed.path, revision: viewed.detail.revision, capture: viewed.detail.capture,
    vault, template: noteTemplate, progression: activeStages(), bodyMode: 'replace', sourceBody: viewed.detail.body || ''};
  remember('promotion', JSON.stringify(promotion));
  thought.value = workingBody(viewed.detail); thought.oninput();
  closeViewer(); sync(); focusDraft();
}
$('viewerPromote').onclick = promoteViewedNote;
$('target').onclick = () => openPicker(mode === 'promote' ? 'promote' : 'note');
$('settings').onclick = () => {
  $('vaultPath').value = vault;
  $('settingsStatus').textContent = '';
  $('logFilename').value = logFilename;
  $('noteFilename').value = noteFilename;
  $('progressionEnabled').checked = progressionEnabled;
  $('progression').value = progressionNames;
  previews();
  $('preferences').showModal();
};
$('done').onclick = () => {
  try {
    renderFilename($('logFilename').value);
    renderFilename($('noteFilename').value);
    if ($('progressionEnabled').checked) parseStages($('progression').value);
    progressionEnabled = $('progressionEnabled').checked; progressionNames = $('progression').value;
    remember('progressionEnabled', progressionEnabled); remember('progression', progressionNames);
    logFilename = $('logFilename').value; noteFilename = $('noteFilename').value;
    remember('logFilename', logFilename); remember('noteFilename', noteFilename);
    saveVaultPreferences();
    $('preferences').close(); sync();
  } catch (e) { $('settingsStatus').textContent = e.message; }
};
$('destination').onclick = () => openPicker(mode === 'promote' ? 'promote' : mode === 'append' ? 'note' : mode === 'note' ? 'noteFolder' : 'folder');
$('folderSetting').onclick = () => openPicker('folder');
$('templateSetting').onclick = () => openPicker('template');
$('noteFolderSetting').onclick = () => openPicker('noteFolder');
$('noteTemplateSetting').onclick = () => openPicker('noteTemplate');
$('vaultPicker').onclick = () => openPicker('vault');
$('applyVault').onclick = () => chooseVault($('vaultPath').value);
$('progressionPreset').onclick = () => { $('progression').value = stagePreset; };

function parseStages(text) {
  const stages = text.split(/→|->/).map(stage => stage.trim());
  if (stages.length < 2 || stages.length > 10 || stages.some(stage => !/^[A-Za-z][A-Za-z -]{0,39}$/.test(stage)) ||
      new Set(stages.map(stage => stage.toLowerCase())).size !== stages.length)
    throw Error('Enter 2–10 distinct progression names separated by →.');
  return stages;
}
function activeStages() {
  try { return progressionEnabled ? parseStages(progressionNames) : []; }
  catch { return []; }
}

function saveVaultPreferences() {
  if (vault) remember('vaultSettings.' + vault, JSON.stringify({folder, template, noteFolder, noteTemplate, logFilename, noteFilename, progressionEnabled, progressionNames}));
}
function switchVault(path) {
  if (vault && vault !== path) {
    saveVaultPreferences();
    const saved = JSON.parse(read('vaultSettings.' + path, '{}'));
    folder = saved.folder ?? ''; template = saved.template ?? '';
    noteFolder = saved.noteFolder ?? ''; noteTemplate = saved.noteTemplate ?? '';
    logFilename = saved.logFilename ?? defaultFilename; noteFilename = saved.noteFilename ?? defaultFilename;
    progressionEnabled = saved.progressionEnabled ?? false; progressionNames = saved.progressionNames ?? stagePreset;
    note = noteLabel = '';
    for (const [key, value] of Object.entries({folder, template, noteFolder, noteTemplate, logFilename, noteFilename, note, noteLabel})) remember(key, value);
    remember('progressionEnabled', progressionEnabled); remember('progression', progressionNames);
    if (promotion?.vault !== path) { promotion = null; remember('promotion', 'null'); }
    if (recovered?.vault !== path) { recovered = null; remember('recovered', 'null'); }
  }
  vault = path; remember('vault', vault);
  $('vaultPath').value = vault;
  $('logFilename').value = logFilename; $('noteFilename').value = noteFilename;
  $('progressionEnabled').checked = progressionEnabled; $('progression').value = progressionNames;
  previews(); sync();
}
async function chooseVault(path) {
  const turn = ++vaultSelection, previous = vault;
  try {
    if (thought.value || titleInput.value) throw Error('Capture or clear your current draft before changing vaults.');
    const result = await request('/api/vault', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({path})});
    if (turn !== vaultSelection || previous !== vault) return false;
    if (thought.value || titleInput.value) throw Error('Your draft arrived while selecting a folder. Its vault has not changed.');
    switchVault(result.vault);
    $('settingsStatus').textContent = 'Using ' + vault + '. Existing queued captures are unchanged.';
    return true;
  } catch (e) { $('settingsStatus').textContent = e.message; status(e.message, true); return false; }
}
async function connect() {
  try {
    const context = await request('/api/context');
    if (typeof context.vault !== 'string' || !context.vault.startsWith('/')) return;
    if (!read('serverVault', '')) remember('serverVault', context.vault);
    if (!vault) switchVault(context.vault);
    chooser = context.chooser === true;
    sync();
    flushQueue();
  } catch { /* Cached vault binding supports offline captures. */ }
}

$('refreshPromotion').onclick = async () => {
  if (!promotion) return;
  const selected = promotion;
  try {
    const detail = await request('/api/note?note=' + encodeURIComponent(selected.note) + '&vault=' + encodeURIComponent(selected.vault));
    if (promotion !== selected) return;
    if (String(detail.type).toLowerCase() !== selected.progression[0].toLowerCase() || typeof detail.capture !== 'string' || !detail.revision)
      throw Error('This note is no longer a promotable capture. Your developed edits remain in the draft.');
    if (selected.bodyMode === 'replace') {
      if (typeof detail.body !== 'string') throw Error('Latest body is unavailable. Your draft and selected revision are unchanged.');
      if (detail.body !== selected.sourceBody && !window.confirm('The working body changed since selection.\n\nLatest body:\n' +
          detail.body + '\n\nYour pending body:\n' + thought.value +
          '\n\nUse the latest revision and REPLACE its body with your pending body when you Promote? Cancel to keep the old revision and reconcile first.')) {
        status('Reload cancelled. Your draft and selected revision are unchanged; reconcile the latest body before promoting.', true);
        return;
      }
    }
    promotion = {...selected, revision: detail.revision, capture: detail.capture,
      ...(selected.bodyMode === 'replace' ? {sourceBody: detail.body} : {})};
    remember('promotion', JSON.stringify(promotion)); sync();
    status('Capture version reloaded. Review its original text before promoting; your edits are unchanged.');
  } catch (e) { status(e.message, true); }
};

function localTimestamp(now = new Date()) {
  const pad = (value, digits = 2) => String(value).padStart(digits, '0');
  const offset = -now.getTimezoneOffset();
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}T${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}.${pad(now.getMilliseconds(), 3)}${offset < 0 ? '-' : '+'}${pad(Math.floor(Math.abs(offset) / 60))}:${pad(Math.abs(offset) % 60)}`;
}
function renderFilename(format, now = new Date()) {
  if (format.length > 160) throw Error('Filename format must be under 160 characters.');
  const stamp = localTimestamp(now);
  const stem = format.replaceAll('{{DATE}}', stamp.slice(0, 10)).replace(/{{TIME:([^}]+)}}/g, (_, pattern) => {
    if (!/^(?:HH|mm|ss|SSS|[_-])+$/.test(pattern)) throw Error('Time supports HH, mm, ss, SSS, underscores and hyphens.');
    return pattern.replace(/HH|mm|ss|SSS/g, token => ({HH: stamp.slice(11, 13), mm: stamp.slice(14, 16), ss: stamp.slice(17, 19), SSS: stamp.slice(20, 23)})[token]);
  });
  if (!/^[A-Za-z0-9][A-Za-z0-9 _.-]{0,179}$/.test(stem) || /[. ]$/.test(stem) || stem.includes('..'))
    throw Error('Use safe filename literals, {{DATE}} and {{TIME:HH_mm_ss_SSS}}; no paths or unknown tokens.');
  return stem + '.md';
}
function previews() {
  for (const kind of ['log', 'note']) {
    try { $(kind + 'Preview').textContent = renderFilename($(kind + 'Filename').value); }
    catch (e) { $(kind + 'Preview').textContent = e.message; }
  }
}
$('logFilename').oninput = previews;
$('noteFilename').oninput = previews;
const prefix = 'logger.outbox.';
let sending = false;
function queued() {
  return Object.keys(localStorage).filter(key => key.startsWith(prefix)).sort();
}
function showQueue() {
  const keys = queued();
  $('pending').textContent = keys.length ? keys.length + ' queued on this device' : '';
  const failed = keys.find(key => JSON.parse(localStorage.getItem(key))?.error);
  $('recover').hidden = !failed;
  if (failed) $('recover').title = JSON.parse(localStorage.getItem(failed)).error;
}
async function flushQueue() {
  if (sending) return;
  sending = true;
  try {
    for (const key of queued()) {
      const entry = JSON.parse(localStorage.getItem(key));
      if (!entry || entry.error) continue;
      const headers = {'Content-Type':'application/json', 'X-Capture':'1'};
      if (!entry.capture.vault) {
        entry.vault = entry.vault || read('serverVault', '');
        if (!entry.vault) break;
        localStorage.setItem(key, JSON.stringify(entry));
        headers['X-Logger-Vault'] = encodeURIComponent(entry.vault);
      }
      const response = await fetch('/api/capture', {method: 'POST',
        headers,
        body: JSON.stringify(entry.capture)});
      if (response.status >= 500) break;
      const result = await response.json();
      if (!response.ok) {
        entry.error = result.error || 'Capture rejected.';
        localStorage.setItem(key, JSON.stringify(entry));
        status(entry.error, true);
        continue;
      }
      if (!result.path) break;
      localStorage.removeItem(key);
      status('Saved to ' + result.path);
    }
  } catch {
    status('Waiting for Logger. Queued captures will retry.');
  } finally {
    sending = false;
    showQueue();
  }
}
$('recover').onclick = () => {
  if (thought.value || titleInput.value) { status('Capture or clear your current draft first.', true); return; }
  const key = queued().find(key => JSON.parse(localStorage.getItem(key))?.error);
  if (!key) return;
  const {capture, error, label, promotion: context, vault: legacyVault} = JSON.parse(localStorage.getItem(key));
  const intendedVault = capture.vault || legacyVault || read('serverVault', '');
  if (intendedVault) switchVault(intendedVault);
  recovered = capture; remember('recovered', JSON.stringify(recovered));
  if (Array.isArray(capture.progression)) {
    progressionNames = capture.progression.join(' → '); progressionEnabled = capture.progression.length > 0;
    remember('progression', progressionNames); remember('progressionEnabled', progressionEnabled);
  }
  mode = capture.mode;
  remember('mode', mode);
  if (mode === 'new') {
    folder = capture.folder; template = capture.template;
    remember('folder', folder); remember('template', template);
    if (capture.filename) { logFilename = capture.filename; remember('logFilename', logFilename); }
  } else if (mode === 'append') {
    note = capture.note; noteLabel = label || '';
    remember('note', note); remember('noteLabel', noteLabel);
  } else if (['note', 'promote'].includes(mode)) {
    titleInput.value = capture.title;
    remember('draftTitle', titleInput.value);
    if (mode === 'note') {
      noteFolder = capture.version === 2 ? capture.folder : 'Notes';
      noteTemplate = capture.version === 2 ? capture.template : 'Templates/Reg_Note_Template.md';
      remember('noteFolder', noteFolder); remember('noteTemplate', noteTemplate);
      if (capture.filename) { noteFilename = capture.filename; remember('noteFilename', noteFilename); }
    } else {
      promotion = {note: capture.note, revision: capture.revision, template: capture.template, progression: capture.progression,
        vault: capture.vault, capture: context?.capture || '', bodyMode: capture.bodyMode, sourceBody: context?.sourceBody};
      remember('promotion', JSON.stringify(promotion));
    }
  }
  remember('draft', capture.text);
  remember('draftVault', vault);
  thought.value = capture.text;
  localStorage.removeItem(key);
  sync(); showQueue(); status(error, true); editor().focus();
};
$('capture').onsubmit = event => {
  event.preventDefault();
  if (composing) return;
  if (['note', 'promote'].includes(mode) && !titleInput.value.trim()) { titleInput.focus(); return; }
  if (!['note', 'promote'].includes(mode) && !editor().value.trim()) { editor().focus(); return; }
  if (mode === 'append' && !note) { openPicker('note'); return; }
  try {
    if (!vault) throw Error('Connect to Logger once before queuing captures so the intended vault is known.');
    if (mode === 'promote' && !promotion) { openPicker('promote'); return; }
    if (['new', 'note'].includes(mode)) renderFilename(mode === 'note' ? noteFilename : logFilename);
    const id = crypto.randomUUID();
    const capture = {id, version: 2, vault, capturedAt: recovered?.capturedAt || localTimestamp(), mode, text: editor().value};
    if (mode === 'promote') Object.assign(capture, {note: promotion.note, revision: promotion.revision, template: promotion.template,
      vault: promotion.vault, progression: promotion.progression, title: titleInput.value.trim(), bodyMode: promotion.bodyMode});
    else if (mode === 'note') Object.assign(capture, {title: titleInput.value.trim(), folder: noteFolder, template: noteTemplate, filename: noteFilename, progression: activeStages()});
    else if (mode === 'append') Object.assign(capture, {folder: parent(note), note});
    else Object.assign(capture, {folder, template, filename: logFilename, progression: activeStages()});
    const entry = JSON.stringify({capture, label: mode === 'append' ? noteLabel : undefined, promotion: mode === 'promote' ? promotion : undefined});
    if (new Blob([JSON.stringify(capture)]).size > 1024 * 1024) throw Error('Capture must be under 1 MiB.');
    localStorage.setItem(prefix + Date.now() + '.' + id, entry);
    recovered = null; remember('recovered', 'null');
    remember('draft', '');
    remember('draftVault', '');
    thought.value = '';
    logThought.value = '';
    if (['note', 'promote'].includes(mode)) { titleInput.value = ''; remember('draftTitle', ''); }
    if (mode === 'promote') { promotion = null; remember('promotion', 'null'); sync(); }
    status('Queued on this device.');
    showQueue(); editor().focus(); flushQueue();
  } catch (e) { status(e.message, true); }
};
window.addEventListener('online', flushQueue);
window.addEventListener('pageshow', flushQueue);
window.addEventListener('storage', showQueue);
document.addEventListener('visibilitychange', () => { if (!document.hidden) flushQueue(); });
setInterval(() => { if (!document.hidden && queued().length) flushQueue(); }, 15000);
showQueue();
flushQueue();
connect();
$('capture').onkeydown = event => {
  if (event.key !== 'Enter') return;
  if (composing || event.isComposing || event.keyCode === 229) { event.preventDefault(); return; }
  if (event.target === editor() && ((event.ctrlKey || event.metaKey) ||
      (mode === 'new' && !event.shiftKey && !event.altKey))) {
    event.preventDefault(); $('capture').requestSubmit();
  }
};
if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js');
