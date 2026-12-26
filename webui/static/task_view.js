import { byId, button, element, formatTime } from './ui.js';
import { getAccount, loginBadge } from './accounts.js';
import { active, modeName, plannedTime, statuses, taskMessage } from './task_state.js';

function text(node, value) {
    const next = String(value ?? '');
    if (node.textContent !== next) node.textContent = next;
}

function createRow(id, actions) {
    const row = element('tr');
    row.dataset.taskId = id;
    const check = element('input', null, 'task-check');
    check.type = 'checkbox';
    check.value = id;
    check.onchange = () => actions.select(id, check.checked);
    row.insertCell().append(check);
    const name = element('strong', null, 'task-name');
    const account = element('div', null, 'task-sub');
    const login = element('div');
    const sync = element('div', null, 'task-error');
    row.insertCell().append(name, element('div', id, 'task-id'), account, login, sync);
    const ticket = element('div');
    const event = element('div', null, 'task-sub');
    row.insertCell().append(ticket, event);
    const planned = element('div');
    const started = element('div', null, 'task-sub');
    row.insertCell().append(planned, started);
    const badge = element('span');
    const count = element('span', null, 'task-progress');
    const reason = element('div', null, 'task-sub');
    row.insertCell().append(badge, count, reason);
    const controls = element('div', null, 'actions');
    const start = button('启动', () => actions.start(id), 'success');
    const stop = button('停止', () => actions.stop(id), 'danger');
    const edit = button('编辑', () => actions.edit(id), 'info');
    const regenerate = button('重建 JSON', () => actions.regenerate(id), 'warning');
    const remove = button('删除', () => actions.remove(id), 'danger');
    controls.append(start, stop, button('日志', () => actions.log(id)), edit,
        button('下载', () => actions.download(id)), regenerate, remove);
    row.insertCell().append(controls);

    function update(task) {
        const env = getAccount(task.env_file);
        const state = task.login_state || env?.login_state || 'missing';
        const [label, color] = statuses[task.status] || [task.status_label || '未知', 'gray'];
        const time = plannedTime(task);
        const auto = task.mode === 'presale' ? '自动读取开售时间' : '立即';
        const busy = active(task.status);
        const nameText = task.name || '未命名任务';
        check.setAttribute('aria-label', '选择任务 ' + nameText);
        text(name, nameText);
        text(account, env?.name || task.env_file || '缺少账号');
        if (login.dataset.state !== state) {
            login.dataset.state = state;
            login.replaceChildren(loginBadge(state));
        }
        text(sync, task.record_error || (!task.event_id ? '需编辑补充活动 ID' : task.json_pending ? 'JSON 文件待同步' : ''));
        text(ticket, (task.ticket_name || '票种 ' + task.ticket_id) + ' · ' + (task.count || 0) + ' 人');
        text(event, `${modeName(task.mode)} · 活动 ${task.event_id || '—'} / 票种 ${task.ticket_id || '—'}`);
        text(planned, '计划 ' + (time ? formatTime(time) : auto));
        text(started, '实际启动 ' + formatTime(task.started_at));
        text(badge, label);
        badge.className = 'badge badge-' + color;
        const target = task.target_count || task.count || 0;
        text(count, `完成 ${task.completed_count || 0}/${target} 单`);
        const message = taskMessage(task);
        text(reason, (!busy && task.status !== 'idle' ? '结束原因 ' : '') + (message || (busy || task.status === 'idle' ? '' : '—')));
        start.hidden = busy;
        stop.hidden = !busy;
        edit.disabled = busy || task.can_edit === false;
        remove.disabled = task.status === 'stopping';
        regenerate.hidden = !task.json_pending;
        controls.setAttribute('aria-label', '操作 ' + nameText);
    }
    return { row, check, update };
}

export function createTaskView(state, actions) {
    const body = byId('task-rows');
    const cache = new Map();
    const selectAll = byId('task-select-all');
    const selection = state.selection;
    let shown = [];

    function reflectSelection() {
        let count = 0;
        for (const id of shown) {
            const { row, check } = cache.get(id);
            check.checked = selection.has(id);
            row.classList.toggle('selected', check.checked);
            if (check.checked) count++;
        }
        selectAll.checked = count > 0 && count === shown.length;
        selectAll.indeterminate = count > 0 && count < shown.length;
        selectAll.disabled = !shown.length;
        byId('task-clear').disabled = !selection.size;
        text(byId('task-selection-info'), `当前已选 ${count}/${shown.length} · 共 ${state.count()} 个任务` +
            (selection.size > count ? `（另有 ${selection.size - count} 个隐藏选择，不参与操作）` : ''));
    }
    function select(id, selected) {
        if (selected) selection.add(id);
        else selection.delete(id);
    }
    selectAll.onchange = () => {
        shown.forEach(id => select(id, selectAll.checked));
        reflectSelection();
    };
    byId('task-clear').onclick = () => {
        selection.clear();
        reflectSelection();
    };

    function render(items) {
        const container = byId('task-list');
        const scroll = [container.scrollLeft, container.scrollTop];
        const focused = body.contains(document.activeElement) ? document.activeElement : null;
        shown = items.map(task => task.task_id);
        const keep = new Set(shown);
        for (const [id, entry] of cache) {
            if (!keep.has(id)) {
                entry.row.remove();
                cache.delete(id);
            }
        }
        items.forEach((task, index) => {
            const id = task.task_id;
            if (!cache.has(id)) cache.set(id, createRow(id, { ...actions, select(id, selected) {
                select(id, selected);
                reflectSelection();
            } }));
            const entry = cache.get(id);
            const signature = JSON.stringify([task, getAccount(task.env_file)?.name]);
            if (signature !== entry.signature) {
                entry.update(task);
                entry.signature = signature;
            }
            if (body.children[index] !== entry.row) body.insertBefore(entry.row, body.children[index] || null);
        });
        if (focused?.isConnected && document.activeElement !== focused) focused.focus({ preventScroll: true });
        body.closest('table').hidden = !items.length;
        byId('task-empty').hidden = !!items.length;
        if (!items.length) text(byId('task-empty'), state.count() ? '没有匹配的任务，请调整筛选条件。' : '暂无任务。新建任务或导入 JSON 即可开始。');
        container.scrollLeft = scroll[0];
        container.scrollTop = scroll[1];
        reflectSelection();
    }
    return { render, selected: () => shown.filter(id => selection.has(id)) };
}
