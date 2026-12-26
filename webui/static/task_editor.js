import { api, latestRequest } from './api.js';
import { byId, value, table, bindActions, notify, showModal, confirmAction, formatTime } from './ui.js';
import { currentAccount, fillAccountSelect, getAccount, loginBadge } from './accounts.js';
import { createChoices } from './choices.js';
import { active, differences, localDateTime, modeName, requireRevision } from './task_state.js';

const numeric = {
    time_offset: ['time-offset', 1000, '时间偏移（毫秒）'],
    delay: ['delay', 1, '预售重试间隔（毫秒）'],
    refresh_delay: ['refresh-delay', 1000, '刷新间隔（毫秒）'], order_delay: ['order-delay', 1, '下单延迟（毫秒）'],
    max_order_attempts: ['max-attempts', 1, '最大下单尝试次数'],
};
const labels = {
    name: '任务名称', env_file: '账号', mode: '任务模式', event_id: '活动 ID', ticket_id: '票种 ID',
    ticket_name: '票种名称', purchaser_ids: '购买人 ID', count: '数量', start_time_ms: '计划时间',
    presale_mode: '预售拆单方式', resale_mode: '回流拆单方式', use_global_proxy: '全局代理',
};

function describe(key, item) {
    if (key === 'start_time_ms') return item ? formatTime(item) : '自动 / 立即';
    if (key === 'env_file') return `${getAccount(item)?.name || '缺失账号'}（${item}）`;
    if (key === 'mode') return modeName(item);
    if (key === 'presale_mode' || key === 'resale_mode') return item === 'merge' ? '合并' : '分离';
    if (typeof item === 'boolean') return item ? '启用' : '关闭';
    if (numeric[key]) return item * numeric[key][1];
    if (Array.isArray(item)) return item.join('、');
    return item || '—';
}

export function futureTime(id) {
    const input = byId(id);
    if (!input.reportValidity()) throw new Error('请填写有效时间');
    if (!input.value) return null;
    const time = new Date(input.value).getTime();
    if (!Number.isFinite(time) || time <= Date.now()) throw new Error('请重新填写未来的计划时间，或清空此项。');
    return time;
}

export function initEditor(refresh) {
    let original;
    const modal = byId('task-editor-modal');
    const account = byId('task-env-select');
    const choices = createChoices('task', ticket => {
        if (ticket && !value('task-form-name')) {
            const name = getAccount(account.value)?.name || '';
            byId('task-form-name').value = `${name} ${ticket.name || ticket.id}`.trim().slice(0, 80);
        }
    });

    function updateFields() {
        byId('task-presale-options').hidden = value('task-mode') !== 'presale';
        byId('task-resale-options').hidden = value('task-mode') !== 'resale';
    }
    byId('task-mode').onchange = updateFields;
    modal.addEventListener('close', () => choices.reset());
    document.addEventListener('accounts-updated', () => {
        if (modal.open && account.value && !getAccount(account.value)) {
            fillAccountSelect(account, '');
            choices.reset();
            byId('task-form-message').textContent = '原账号已不可用，请重新选择账号、票种和购买人。';
        }
    });

    function open(task) {
        if (task && (active(task.status) || task.can_edit === false)) throw new Error('请先停止任务再修改。');
        original = task;
        const file = task ? task.env_file : currentAccount();
        const missing = !!task && (!getAccount(file) || task.env_exists === false);
        const hints = [];
        if (missing) hints.push('原账号缺失，请重新选择账号、票种和购买人。');
        if (task && !task.event_id) hints.push('旧任务缺少活动 ID。请补充后重新选择票种和购买人。');
        if (task?.start_time_ms && task.start_time_ms <= Date.now()) {
            hints.push('原计划时间已过，请重新选择时间。清空后将按自动开售时间或立即启动。');
        }
        byId('task-form-message').textContent = hints.join('\n');
        byId('task-modal-title').textContent = task ? '编辑抢票任务' : '新建抢票任务';
        byId('task-form-id').value = task?.task_id || '';
        byId('task-form-name').value = task?.name || '';
        fillAccountSelect(account, missing ? '' : file);
        byId('task-mode').value = task?.mode || 'presale';
        byId('task-event-id').value = task?.event_id || '';
        byId('task-start-time').value = localDateTime(task?.start_time_ms);
        for (const [key, [suffix, scale]] of Object.entries(numeric)) {
            const field = byId('task-' + suffix);
            field.value = task?.[key] == null ? field.defaultValue : task[key] * scale;
            if (key === 'max_order_attempts' && field.valueAsNumber > 3) field.value = 3;
        }
        byId('task-use-global-proxy').checked = task?.use_global_proxy !== false;
        for (const mode of ['presale', 'resale']) {
            for (const radio of document.getElementsByName('task-' + mode + '-mode')) {
                radio.checked = radio.value === (task?.[mode + '_mode'] || 'merge');
            }
        }
        choices.reset(missing || !task?.event_id ? undefined : task);
        updateFields();
        showModal('task-editor-modal');
    }

    function read() {
        if (!account.value || !getAccount(account.value)) throw new Error('请选择有效账号');
        if (!value('task-event-id')) throw new Error('请填写活动 ID');
        const { ticket, ids } = choices.read();
        const draft = {
            name: value('task-form-name'), env_file: account.value, mode: value('task-mode'),
            event_id: value('task-event-id'), ticket_id: String(ticket.id), ticket_name: ticket.name || '',
            purchaser_ids: ids, count: ids.length, start_time_ms: futureTime('task-start-time'),
            presale_mode: document.querySelector('[name="task-presale-mode"]:checked').value,
            resale_mode: document.querySelector('[name="task-resale-mode"]:checked').value,
            use_global_proxy: byId('task-use-global-proxy').checked,
        };
        if (!draft.name) draft.name = `${modeName(draft.mode)} ${draft.ticket_name || draft.ticket_id}`.slice(0, 80);
        for (const [key, [suffix, scale, label]] of Object.entries(numeric)) {
            const input = byId('task-' + suffix);
            if (!input.value || !input.checkValidity()) throw new Error('请检查' + label);
            draft[key] = input.valueAsNumber / scale;
        }
        return draft;
    }

    async function saveTaskFromModal() {
        const draft = read();
        if (original) {
            const revision = requireRevision(original);
            const changed = differences(original, draft);
            if (!changed.length) { notify('当前配置没有变化。'); return; }
            const details = table(['字段', '修改前', '修改后'], changed.map(key =>
                [labels[key] || numeric[key][2], describe(key, original[key]), describe(key, draft[key])]));
            if (!await confirmAction('核对任务修改', `将更新「${original.name}」的 ${changed.length} 项配置。`, '保存修改', details)) return;
            draft.task_id = original.task_id;
            draft.expected_revision = revision;
            // Preserve legacy options on export without offering controls the worker ignores.
            for (const key of ['burst_delay', 'aggressive_mode', 'aggressive_delay', 'aggressive_count', 'debug_mode']) {
                if (key in original) draft[key] = original[key];
            }
        }
        const data = await api(original ? 'task/update' : 'task/create', draft);
        modal.close();
        notify(data.json_pending ? '任务已保存，JSON 同步失败，请点击「重建 JSON」。' : '任务已保存',
            data.json_pending ? 'warning' : 'success');
        await refresh();
    }

    bindActions({ openNewTaskModal: () => open(), loadTaskTickets: choices.loadTickets,
        loadTaskPurchasers: choices.loadBuyers, saveTaskFromModal });
    return open;
}

export function initImport(refresh) {
    const modal = byId('task-import-modal');
    const request = latestRequest();
    let pending;
    function preview(data) {
        pending = null;
        return request.run(signal => api('task/preview_import', data, signal), result => {
            pending = data;
            const { summary, items } = result;
            byId('task-import-summary').textContent =
                `共 ${summary.total} 个文件，可导入 ${summary.importable} 个，重复 ${summary.duplicates} 个，无效 ${summary.invalid} 个`;
            byId('task-import-preview').replaceChildren(table(['文件', '任务', '账号', '登录状态', '票种', '计划时间', '校验结果'],
                items.map(item => {
                    const verdict = item.duplicate ? '重复，跳过' : item.errors?.length ? '不可导入' : '可导入';
                    return [item.source, item.name, item.env_file, loginBadge(item.login_state), item.ticket_name || item.ticket_id,
                        item.start_time_ms ? formatTime(item.start_time_ms) : '自动 / 立即',
                        [verdict, ...item.errors || [], ...item.warnings || []].join(' · ')];
                })));
            byId('task-import-confirm-btn').disabled = !summary.importable;
            showModal('task-import-modal');
        });
    }
    byId('task-upload').onclick = () => byId('task-import-files').click();
    byId('task-import-files').onchange = event => {
        const form = new FormData();
        for (const file of event.target.files) form.append('files', file, file.name);
        event.target.value = '';
        if (form.has('files')) preview(form).catch(error => notify(error.message, 'error'));
    };
    modal.addEventListener('close', () => pending = null);
    bindActions({
        previewTaskDirectory: () => preview({ directory: value('task-import-dir') || 'tasks' }),
        async confirmTaskImport() {
            if (!pending) return;
            const { summary } = await api('task/import', pending);
            modal.close();
            notify(`新增 ${summary.added} 个任务，重复跳过 ${summary.duplicates} 个，无效 ${summary.invalid} 个`);
            await refresh();
        },
    });
}
