import { api, latestRequest } from './api.js';
import { byId, value, bindActions, confirmAction, notify, report, formatTime } from './ui.js';
import { createTaskState, statuses, requiresReview, plannedTime, requireRevision, taskMessage } from './task_state.js';
import { createTaskView } from './task_view.js';
import { initEditor, initImport, futureTime } from './task_editor.js';
import { getAccount } from './accounts.js';
import { openLog } from './logs.js';

function summarize(result) {
    const lines = [];
    for (const [key, label] of [['started', '已启动'], ['queued', '已排程'], ['stopping', '停止中'], ['stopped', '已停止']]) {
        if (result[key]?.length) lines.push(`${label} ${result[key].length} 个任务`);
    }
    for (const entry of [...result.skipped || [], ...result.errors || []]) {
        lines.push(`${entry.name || entry.task_id} · ${entry.reason || entry.error}`);
    }
    notify(lines.join('\n') || '没有可执行的任务', result.skipped?.length || result.errors?.length ? 'warning' : 'success');
}

function connect(onSnapshot, refresh) {
    const status = byId('task-connection');
    let source;
    let poll;
    let retry;

    function fallback() {
        source?.close();
        source = null;
        clearTimeout(retry);
        if (!poll) {
            status.textContent = '实时连接中断，每 15 秒刷新';
            refresh();
            poll = setInterval(() => { if (!document.hidden) refresh(); }, 15000);
        }
        if (window.EventSource) retry = setTimeout(start, 30000);
    }

    function start() {
        if (!window.EventSource) { fallback(); return; }
        try {
            source = new EventSource('/api/task/events');
            source.onerror = fallback;
            source.onmessage = event => {
                if (event.target !== source) return;
                let snapshot;
                try { snapshot = JSON.parse(event.data); }
                catch { fallback(); return; }
                if (snapshot.type !== 'tasks' || !Array.isArray(snapshot.data)) return;
                clearInterval(poll);
                poll = null;
                status.textContent = '实时更新';
                onSnapshot(snapshot.data);
            };
        } catch { fallback(); }
    }
    window.addEventListener('pagehide', () => {
        source?.close();
        source = null;
        clearInterval(poll);
        poll = null;
        clearTimeout(retry);
    });
    window.addEventListener('pageshow', event => { if (event.persisted) start(); });
    document.addEventListener('visibilitychange', () => { if (!document.hidden && poll) refresh(); });
    start();
}

export function initTasks() {
    const state = createTaskState();
    const request = latestRequest();
    const edit = initEditor(refresh);
    initImport(refresh);
    const view = createTaskView(state, {
        edit: id => edit(state.get(id)), start: id => start([id]), stop: id => stop([id]),
        log: id => openLog('task', id, state.get(id).name),
        download(id) {
            const link = document.createElement('a');
            link.href = '/api/task/export?' + new URLSearchParams({ task_id: id });
            link.download = id + '.json';
            link.click();
        },
        async regenerate(id) {
            await api('task/regenerate', { task_id: id });
            await refresh();
            notify('JSON 已重新生成');
        },
        async remove(id) {
            if (!await confirmAction('删除任务', `将停止并删除「${state.get(id).name}」及对应的本地 JSON 文件。此操作无法撤销。`, '删除任务')) return;
            await api('task/delete', { task_id: id });
            await refresh();
            notify('任务已删除');
        },
    });

    function render() {
        const items = state.visible({
            keyword: value('task-search'), status: value('task-filter'), sort: value('task-sort'),
        }, file => getAccount(file)?.name);
        view.render(items);
    }

    function update(tasks) {
        const changed = state.replace(tasks);
        render();
        for (const task of changed) {
            if (!['success', 'partial_success', 'needs_review', 'error'].includes(task.status)) continue;
            const success = task.status === 'success';
            notify(`${task.name} · ${taskMessage(task) || '请前往官方 App 核对订单。'}`,
                success ? 'success' : 'warning', '任务' + statuses[task.status][0]);
            if (success || task.status === 'partial_success') byId('dingdong-sound').play().catch(() => {});
        }
    }

    function refresh() {
        return request.run(signal => api('task/list', undefined, signal), update, error => {
            byId('task-connection').textContent = '刷新失败，请检查服务连接';
            if (!state.count()) byId('task-empty').textContent = error.message;
            if (!document.hidden && byId('task-section').classList.contains('active')) report(error);
        });
    }

    async function start(ids, batch = false) {
        if (!ids.length) throw new Error('请勾选当前结果中的任务');
        const override = batch ? futureTime('task-batch-start-time') : null;
        const writeBack = batch && byId('task-write-back').checked;
        if (writeBack && !override) throw new Error('写回任务时必须填写统一时间');
        const tasks = ids.map(id => state.get(id));
        const expected = Object.fromEntries(tasks.map(task => [task.task_id, requireRevision(task)]));
        if (tasks.some(task => !task.event_id)) throw new Error('任务缺少活动 ID，请先编辑补全。');
        const review = tasks.some(task => requiresReview(task.status));
        const descriptions = tasks.map(task => {
            const time = override || plannedTime(task);
            return `${task.name} · ${getAccount(task.env_file)?.name || task.env_file} · ${task.ticket_name || task.ticket_id} · ${task.count} 人 · ${time ? formatTime(time) : task.mode === 'resale' ? '立即' : '自动读取开售时间'}`;
        });
        const warning = review ? '已有成功、部分成功、中断或待核对的记录，可能产生重复订单。请先到官方 App 核对。\n' : '';
        if (!await confirmAction('确认启动任务', warning + '任务运行后可能提交真实订单。' +
            (writeBack ? '统一时间也将写回任务配置。' : '') + '\n\n' + descriptions.join('\n'),
            review ? '已核对，重新启动' : '启动任务')) return;
        if (tasks.some(task => {
            const latest = state.get(task.task_id);
            return !latest || latest.status !== task.status || latest.revision !== task.revision ||
                latest.record_updated_at !== task.record_updated_at;
        })) throw new Error('任务已变化，请重新核对。');
        summarize(await api('task/start', {
            task_ids: ids, override_start_time_ms: override, write_back: writeBack, confirm_restart: review,
            expected_revisions: expected,
        }));
        await refresh();
    }

    async function stop(ids) {
        if (ids && !ids.length) throw new Error('请勾选当前结果中的任务');
        const message = ids ? `将停止 ${ids.length} 个任务。` : '将停止全部运行中和等待中的任务，包括当前筛选之外的任务。';
        if (!await confirmAction('停止任务', message + '已提交的订单需要在官方 App 核对。', '确认停止')) return;
        summarize(await api(ids ? 'task/stop' : 'task/stop_all', ids ? { task_ids: ids } : {}));
        await refresh();
    }

    for (const [key, [label]] of Object.entries(statuses)) byId('task-filter').add(new Option(label, key));
    byId('task-search').oninput = render;
    byId('task-filter').onchange = render;
    byId('task-sort').onchange = render;
    document.addEventListener('accounts-updated', render);
    bindActions({
        loadTaskList: refresh,
        startSelectedTasks: () => start(view.selected(), true),
        stopSelectedTasks: () => stop(view.selected()),
        stopAllTasks: () => stop(null),
        async cleanupEndedTasks() {
            if (!await confirmAction('清理已结束任务', '将移除成功、失败和已停止的记录。中断、部分成功、待核对和未同步记录会保留。本地任务 JSON 可重新导入。', '清理记录')) return;
            const data = await api('task/cleanup', {});
            notify(`已清理 ${data.count} 条记录`);
            await refresh();
        },
    });
    refresh();
    connect(tasks => {
        request.cancel();
        update(tasks);
    }, refresh);
}
