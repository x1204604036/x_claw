// Execute the actual page scripts with a small DOM and HTTP fixture.
// No browser or npm dependencies; this verifies behavior, not visual layout.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {fileURLToPath} from 'node:url';

class Element {
  constructor(tag = 'div') {
    this.tagName = tag; this.children = []; this.listeners = {};
    this.value = ''; this.hidden = false; this.disabled = false; this._text = '';
  }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map(child => child.textContent).join(''); }
  append(...children) { this.children.push(...children); }
  appendChild(child) { this.append(child); }
  replaceChildren(...children) {
    this.children = children; this._text = '';
    if (this.tagName === 'select') this.value = children[0]?.value || '';
  }
  add(option) { this.append(option); }
  addEventListener(event, callback) { (this.listeners[event] ||= []).push(callback); }
  async fire(event) {
    for (const callback of this.listeners[event] || []) await callback({target: this, preventDefault() {}});
    await settle();
  }
  get scrollHeight() { return this.children.length * 30; }
}
const settle = () => new Promise(resolve => setImmediate(resolve));
const id = number => '00000000-0000-4000-8000-' + String(number).padStart(12, '0');
const sessions = new Map();
for (let number = 1; number <= 55; number++) {
  const turns = number === 1 ? Array.from({length: 106}, (_, index) => ({
    seq: index + 1, user_text: index ? '历史问题 ' + (index + 1) : '<script>window.historyInjected=true</script>',
    assistant_text: '历史回答 ' + (index + 1), created_at: 1770000000 + index, model: 'ollama',
  })) : number === 2 ? [{seq: 1, user_text: '下拉框测试', assistant_text: '下拉框加载成功', created_at: 1770000002, model: 'ollama'}] : [];
  sessions.set(id(number), {session_id: id(number), created_at: 1770000000 + number, last_active_at: 1770000000 + number, turns});
}
let requests = [];
let heldListQuery = null, releaseList = null, heldHistoryId = null, releaseHistory = null;
const response = (data, status = 200) => ({ok: status >= 200 && status < 300, status, json: async () => data});
async function fetchFixture(raw, options = {}) {
  const url = new URL(raw, 'http://fixture');
  requests.push({url, method: options.method || 'GET'});
  if (url.pathname === '/api/models') return response({default: 'ollama', models: [{name: 'ollama', model: 'fixture'}]});
  if (url.pathname === '/api/sessions' && options.method === 'POST') {
    const next = id(sessions.size + 1);
    const item = {session_id: next, created_at: 1770001000, last_active_at: 1770001000, turns: []};
    sessions.set(next, item); return response(item);
  }
  if (url.pathname === '/api/sessions') {
    const query = (url.searchParams.get('session_id') || '').toLowerCase();
    if (query === heldListQuery) {
      heldListQuery = null;
      await new Promise(resolve => { releaseList = resolve; });
    }
    const found = [...sessions.values()].filter(item => item.session_id.includes(query)).reverse();
    const limit = Number(url.searchParams.get('limit') || 50), offset = Number(url.searchParams.get('offset') || 0);
    return response({sessions: found.slice(offset, offset + limit).map(item => ({
      session_id: item.session_id, created_at: item.created_at, last_active_at: item.last_active_at,
      turn_count: item.turns.length, preview: item.turns[0]?.user_text || '',
    })), total: found.length, limit, offset});
  }
  const match = url.pathname.match(/^\/api\/sessions\/([^/]+)(\/history)?$/);
  if (!match) throw new Error('Unexpected request: ' + raw);
  if (options.method === 'DELETE') { sessions.delete(match[1]); return response({deleted: true}); }
  const item = sessions.get(match[1]);
  if (!item) return response({detail: 'Session not found'}, 404);
  if (!match[2]) return response({...item, turns: item.turns.slice(-6)});
  if (match[1] === heldHistoryId) {
    heldHistoryId = null;
    await new Promise(resolve => { releaseHistory = resolve; });
  }
  const limit = Number(url.searchParams.get('limit') || 100), offset = Number(url.searchParams.get('offset') || 0);
  return response({...item, turns: item.turns.slice(offset, offset + limit), total: item.turns.length, limit, offset});
}
function loadPage(name, search = '', storage = new Map()) {
  const html = fs.readFileSync(fileURLToPath(new URL('../../x_claw/web/static/' + name + '.html', import.meta.url)), 'utf8');
  const nodes = new Map([...html.matchAll(/<([a-z]+)\b[^>]*\bid="([^"]+)"/g)].map(match => [match[2], new Element(match[1])]));
  const window = {location: {pathname: '/', search}, history: {
    replaceState(state, title, path) { window.location.search = ''; window.replacedPath = path; },
  }};
  const context = vm.createContext({
    document: {getElementById: key => nodes.get(key), querySelector: key => nodes.get(key.slice(1)), createElement: tag => new Element(tag)},
    Option: class extends Element { constructor(label, value) { super('option'); this.textContent = label; this.value = value; } },
    fetch: fetchFixture, URLSearchParams, window, localStorage: {
      getItem: key => storage.get(key) || null, setItem: (key, value) => storage.set(key, value),
    }, setTimeout, console,
  });
  const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)];
  vm.runInContext(scripts[0][1], context, {filename: name + '.html'});
  return {nodes, window, context, storage};
}

const page = loadPage('memories');
await settle();
const n = key => page.nodes.get(key);
assert.match(n('history-status').textContent, /50 \/ 55/);
assert.equal(n('session-more').hidden, false);
await n('session-more').fire('click');
assert.match(n('history-status').textContent, /55 \/ 55/);
assert.equal(n('session-more').hidden, true);
n('history-session-select').value = id(2);
await n('history-session-select').fire('change');
assert.match(n('history-messages').textContent, /下拉框加载成功/);
assert.match(n('history-continue').href, new RegExp(id(2)));

n('session-search').value = id(1).slice(-12);
await n('session-search-form').fire('submit');
assert.equal(n('history-session-select').value, id(1));
assert.match(n('history-status').textContent, /100 \/ 106/);
assert.equal(n('history-messages').children.length, 100);
assert.match(n('history-messages').textContent, /<script>window.historyInjected=true<\/script>/);
assert.equal(page.window.historyInjected, undefined, 'historical text must not execute');
await n('history-more').fire('click');
assert.equal(n('history-messages').children.length, 106);
assert.match(n('history-messages').textContent, /历史回答 106/);
assert.equal(n('history-more').hidden, true);
assert.equal(new URL(n('history-continue').href, 'http://fixture').searchParams.get('session_id'), id(1));

// An older search response must not replace a more recent search or its history.
heldListQuery = id(2);
n('session-search').value = id(2);
const oldSearch = n('session-search-form').fire('submit');
await settle();
n('session-search').value = id(1);
await n('session-search-form').fire('submit');
releaseList();
await oldSearch;
assert.equal(n('history-session-select').value, id(1));
assert.match(n('history-meta').textContent, new RegExp(id(1)));

// Quickly selecting a second session must ignore the first session's late data.
n('session-search').value = '';
await n('session-search-form').fire('submit');
await n('session-more').fire('click');
heldHistoryId = id(2);
n('history-session-select').value = id(2);
await n('history-session-select').fire('change');
n('history-session-select').value = id(1);
await n('history-session-select').fire('change');
releaseHistory();
await settle();
assert.match(n('history-meta').textContent, new RegExp(id(1)));
assert.match(n('history-messages').textContent, /历史回答 100/);
assert.doesNotMatch(n('history-messages').textContent, /下拉框加载成功/);
await n('history-load').fire('click');
assert.match(n('history-status').textContent, /100 \/ 106/);

n('session-search').value = 'does-not-exist';
await n('session-search-form').fire('submit');
assert.match(n('history-status').textContent, /未找到/);
assert.equal(n('history-continue').hidden, true);
n('session-search').value = id(55);
await n('session-search-form').fire('submit');
assert.match(n('history-messages').textContent, /暂无/);
assert.match(n('history-status').textContent, /0 \/ 0/);

// Continue a selected session, overriding a different saved session ID.
requests = [];
const storage = new Map([['x_claw_session_id', id(2)]]);
const chat = loadPage('index', '?session_id=' + id(1), storage);
await settle();
assert.equal(storage.get('x_claw_session_id'), id(1));
assert.match(chat.nodes.get('messages').textContent, /历史回答 106/);
await chat.nodes.get('new-session').fire('click');
assert.notEqual(storage.get('x_claw_session_id'), id(1));
assert.equal(sessions.get(id(1)).turns.length, 106);
assert.equal(requests.some(request => request.method === 'DELETE'), false, 'new session must retain historical sessions');
assert.equal(chat.window.replacedPath, '/');

const beforeMissing = sessions.size;
const missing = loadPage('index', '?session_id=' + id(999), storage);
await settle();
assert.match(missing.nodes.get('status').textContent, /指定会话不存在/);
assert.equal(sessions.size, beforeMissing, 'missing bookmarked sessions must not silently create a replacement');
console.log('history UI: search, selection, pagination, stale responses, literal text, continuation, retention and missing-session handling: ok');
