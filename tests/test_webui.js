// No browser, real credentials, backend or network access required.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { api, latestRequest } from '../webui/static/api.js';
import { createChoices } from '../webui/static/choices.js';
import { redactLog, filterLines } from '../webui/static/logs.js';
import { active, createTaskState, differences, localDateTime, plannedTime, requireRevision,
    requiresReview, taskMessage } from '../webui/static/task_state.js';

const tasks = [
    { task_id: 'a', name: 'Alpha', status: 'idle', env_file: 'one', start_time_ms: 200, event_id: '43' },
    { task_id: 'b', name: 'Beta', status: 'running', env_file: 'two', scheduled_start_ms: 100, ticket_name: '夜场' },
    { task_id: 'c', name: 'Gamma', status: 'idle', env_file: 'three' },
];

test('selection survives filters and fresh snapshots and drops deleted tasks', () => {
    const state = createTaskState();
    assert.deepEqual(state.replace(tasks), []);
    state.selection.add('a');
    state.selection.add('b');
    assert.deepEqual(state.visible({ status: 'running' }), [tasks[1]]);
    const changed = { ...tasks[0], status: 'partial_success' };
    assert.deepEqual(state.replace([changed, tasks[2]]), [changed]);
    assert.deepEqual([...state.selection], ['a']);
    assert.deepEqual(state.replace([changed, tasks[2]]), []);
});

test('search combines display names, task names, event and ticket fields with status', () => {
    const state = createTaskState();
    state.replace(tasks);
    assert.deepEqual(state.visible({ keyword: 'ALPH' }), [tasks[0]]);
    assert.deepEqual(state.visible({ keyword: '主号' }, file => file === 'two' ? '主号' : ''), [tasks[1]]);
    assert.deepEqual(state.visible({ keyword: '43' }), [tasks[0]]);
    assert.deepEqual(state.visible({ keyword: '夜场', status: 'idle' }), []);
    assert.deepEqual(state.visible({ sort: 'planned' }).map(t => t.task_id), ['b', 'a', 'c']);
    assert.deepEqual(state.visible({ sort: 'created' }), tasks);
});

test('terminal statuses with uncertain or completed submissions require review', () => {
    assert.equal(active('stopping'), true);
    for (const status of ['success', 'partial_success', 'needs_review', 'interrupted']) {
        assert.equal(requiresReview(status), true);
        assert.equal(active(status), false);
    }
    assert.equal(requiresReview('idle'), false);
});

test('restarting a task never displays the previous one-time schedule as its next run', () => {
    const stopped = { ...tasks[1], status: 'stopped', start_time_ms: null, effective_start_time_ms: null };
    assert.equal(plannedTime(stopped), null);
    assert.equal(plannedTime({ ...stopped, effective_start_time_ms: 300 }), 300);
    const state = createTaskState();
    state.replace([stopped, tasks[0]]);
    assert.deepEqual(state.visible({ sort: 'planned' }), [tasks[0], stopped]);
    // Older snapshots do not carry effective_start_time_ms.
    assert.equal(plannedTime({ ...tasks[1], status: 'queued', start_time_ms: 200 }), 100);
    assert.equal(plannedTime({ ...tasks[1], status: 'error', start_time_ms: 200 }), 200);
});

test('task outcomes favor the worker explanation and translate known status codes', () => {
    assert.equal(taskMessage({ message: '响应超时，请核对订单', end_reason: 'needs_review' }), '响应超时，请核对订单');
    assert.equal(taskMessage({ message: ' ', end_reason: 'error' }), '异常');
    assert.equal(taskMessage({ end_reason: '用户取消' }), '用户取消');
    assert.equal(taskMessage({}), '');
});

test('editing and starting require an intact revision, including the initial zero', () => {
    assert.equal(requireRevision({ revision: 0 }), 0);
    assert.equal(requireRevision({ revision: 123 }), 123);
    for (const revision of [undefined, null, '1', -1, 0.5, Number.MAX_SAFE_INTEGER + 1]) {
        assert.throws(() => requireRevision({ revision }), /版本/);
    }
});

test('edit differences ignore runtime fields, keep milliseconds, and compare arrays by value', () => {
    const time = Date.UTC(2028, 8, 3, 13, 4, 2, 531);
    assert.equal(new Date(localDateTime(time)).getTime(), time);
    const saved = { ...tasks[0], purchaser_ids: ['1', '2'] };
    assert.deepEqual(differences(saved, { purchaser_ids: ['1', '2'], name: '改名' }), ['name']);
    assert.deepEqual(differences(saved, { purchaser_ids: ['2', '1'] }), ['purchaser_ids']);
});

test('a superseded response cannot overwrite newer choices or surface a stale error', async () => {
    const request = latestRequest();
    const output = [];
    const callback = item => output.push(item);
    let resolve, reject;
    const first = request.run(() => new Promise(done => resolve = done), callback);
    const second = request.run(() => new Promise((_, fail) => reject = fail), callback, callback);
    await request.run(async () => 'new', callback);
    resolve('obsolete');
    reject(new Error('obsolete'));
    await Promise.all([first, second]);
    assert.deepEqual(output, ['new']);
});

test('changing account or event clears even an imported task’s ticket and buyers', t => {
    const fields = new Map();
    const field = id => {
        if (!fields.has(id)) {
            const node = new EventTarget();
            node.value = '';
            fields.set(id, node);
        }
        return fields.get(id);
    };
    globalThis.document = { getElementById: field };
    t.after(() => delete globalThis.document);
    const selection = createChoices('task', () => {});
    field('task-env-select').value = 'one';
    field('task-event-id').value = '43';
    const task = { ...tasks[0], ticket_id: 'T', purchaser_ids: ['p'] };
    selection.reset(task);
    assert.deepEqual(selection.read().ids, ['p']);
    field('task-event-id').value = '44';
    field('task-event-id').dispatchEvent(new Event('input'));
    assert.equal(field('task-count').value, 0);
    assert.throws(() => selection.read(), /票种/);
    field('task-event-id').value = '43';
    selection.reset(task);
    field('task-env-select').value = 'two';
    field('task-env-select').dispatchEvent(new Event('change'));
    selection.reset(task);
    assert.equal(field('task-count').value, 0);
    assert.throws(() => selection.read(), /票种/);
});

test('log export masks credentials, links, ID numbers and legacy rows before filtering', () => {
    const lines = [
        '[INFO] account 11010119900101001X',
        '[ERROR] RPC https://local.invalid/private?code=abc',
        '[WARNING] RPC cookie: private',
        '[DEBUG] {"token":"private"}',
        'legacy PHONE=12345678901',
    ].map(redactLog);
    assert.doesNotMatch(lines.join('\n'), /private|abc|\d{10}/);
    assert.deepEqual(filterLines(lines, 'rPc', 'warning'), [lines[2]]);
    assert.deepEqual(filterLines(lines, '', 'info'), [lines[0], lines[4]]);
});

test('API uses the same origin session and CSRF for JSON and file uploads', async t => {
    globalThis.document = { querySelector: () => ({ content: 'csrf-for-test' }) };
    t.after(() => delete globalThis.document);
    const calls = [];
    t.mock.method(globalThis, 'fetch', async (path, options) => {
        calls.push({ path, ...options });
        return Response.json({ success: true, data: [] });
    });
    await api('task/list');
    await api('order/test', { event_id: '43' });
    await api('task/preview_import', new FormData());
    for (const call of calls) {
        assert.equal(call.credentials, 'same-origin');
        assert.equal(call.mode, 'same-origin');
        assert.equal(call.headers['X-CSRF-Token'], 'csrf-for-test');
    }
    assert.equal(calls[1].path, '/api/order/test');
    assert.equal(calls[1].headers['Content-Type'], 'application/json');
    assert.equal(calls[2].headers['Content-Type'], undefined);
});

test('empty search results stay distinct from timeouts, invalid replies and connection errors', async t => {
    globalThis.document = { querySelector: () => ({ content: 'csrf-for-test' }) };
    t.after(() => delete globalThis.document);
    const search = () => api('ticket/search?keyword=test');
    const fetchMock = t.mock.method(globalThis, 'fetch', async () => Response.json({ success: true, data: [] }));
    assert.deepEqual(await search(), []);
    fetchMock.mock.mockImplementation(async () =>
        Response.json({ success: false, code: 'timeout', error: '查询超时' }, { status: 504 }));
    await assert.rejects(search(), /查询超时/);
    fetchMock.mock.mockImplementation(async () => new Response('<html>'));
    await assert.rejects(search(), /格式异常/);
    fetchMock.mock.mockImplementation(async () => { throw new TypeError('Failed to fetch'); });
    await assert.rejects(search(), /连接本地服务/);
    fetchMock.mock.mockImplementation(async () => { throw new DOMException('Canceled', 'AbortError'); });
    await assert.rejects(search(), { name: 'AbortError' });
});

test('template has native labelled dialogs, unique IDs and no inline script or event handlers', () => {
    const html = readFileSync(new URL('../webui/templates/index.html', import.meta.url), 'utf8');
    const ids = [...html.matchAll(/\sid="([^"]+)"/g)].map(match => match[1]);
    assert.equal(ids.length, new Set(ids).size);
    assert.doesNotMatch(html, /<script(?![^>]*\ssrc=)|\son[a-z]+=|\sstyle=/i);
    for (const match of html.matchAll(/<dialog[^>]*>/g)) {
        const label = match[0].match(/aria-labelledby="([^"]+)"/)?.[1];
        assert.ok(ids.includes(label), match[0]);
    }
    for (const [tag, id] of html.matchAll(/<(?:input|select|textarea)[^>]*?\sid="([^"]+)"[^>]*>/g)) {
        if (tag.includes('type="hidden"') || tag.includes('aria-label=')) continue;
        const wrappingLabel = html.slice(0, html.indexOf(tag)).match(/<label[^>]*>\s*$/);
        assert.ok(html.includes('for="' + id + '"') || wrappingLabel, tag);
    }
});
