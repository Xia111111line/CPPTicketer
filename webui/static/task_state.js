export const statuses = {
    idle: ['待启动', 'gray'], queued: ['等待计划时间', 'warning'], starting: ['启动中', 'info'],
    waiting: ['等待开售', 'purple'], running: ['运行中', 'info'], stopping: ['停止中', 'warning'],
    stopped: ['已停止', 'gray'], success: ['成功', 'success'], partial_success: ['部分成功', 'warning'],
    needs_review: ['需要核对', 'danger'], interrupted: ['已中断', 'danger'], error: ['异常', 'danger'],
};
export const active = status => ['queued', 'starting', 'waiting', 'running', 'stopping'].includes(status);
export const requiresReview = status => ['success', 'partial_success', 'needs_review', 'interrupted'].includes(status);
export const modeName = mode => mode === 'presale' ? '预售' : '回流';

export function plannedTime(task) {
    // An explicit null means automatic / immediate, even if a previous run was scheduled.
    if (Object.hasOwn(task, 'effective_start_time_ms')) return task.effective_start_time_ms;
    return (active(task.status) ? task.scheduled_start_ms : null) ?? task.start_time_ms;
}

export function taskMessage(task) {
    const message = task.message?.trim();
    const reason = task.end_reason?.trim();
    return message || statuses[reason]?.[0] || reason || '';
}

export function requireRevision(task) {
    if (!Number.isSafeInteger(task?.revision) || task.revision < 0) {
        throw new Error('任务版本无效，请刷新列表后重新核对。');
    }
    return task.revision;
}

export function createTaskState() {
    let tasks = new Map();
    const selection = new Set();
    function replace(items) {
        const changed = items.filter(task => tasks.get(task.task_id)?.status !== task.status && tasks.has(task.task_id));
        tasks = new Map(items.map(task => [task.task_id, task]));
        for (const id of selection) if (!tasks.has(id)) selection.delete(id);
        return changed;
    }
    function visible({ keyword = '', status, sort }, nameFor = () => '') {
        const text = keyword.trim().toLowerCase();
        const rows = [...tasks.values()].filter(task => {
            if (status && task.status !== status) return false;
            return !text || [task.name, task.env_file, nameFor(task.env_file), task.event_id, task.ticket_name,
                task.ticket_id, task.task_id].join(' ').toLowerCase().includes(text);
        });
        if (sort === 'planned') rows.sort((a, b) => (plannedTime(a) || Infinity) - (plannedTime(b) || Infinity));
        if (sort === 'updated') rows.sort((a, b) => String(b.record_updated_at).localeCompare(String(a.record_updated_at)));
        if (sort === 'name') rows.sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'));
        if (sort === 'status') rows.sort((a, b) => Object.keys(statuses).indexOf(a.status) - Object.keys(statuses).indexOf(b.status));
        return rows;
    }
    return { replace, visible, selection, get: id => tasks.get(id), count: () => tasks.size };
}

export function differences(before, after) {
    return Object.keys(after).filter(key => JSON.stringify(before[key]) !== JSON.stringify(after[key]));
}

export function localDateTime(ms) {
    if (!ms) return '';
    const date = new Date(ms);
    return new Date(ms - date.getTimezoneOffset() * 60000).toISOString().slice(0, -1);
}
