/* CPPticketer reusable task board and account center. */
let currentAccountFile = localStorage.getItem('cppticketer_current_account') || '';
let taskList = [];
let taskPollTimer = null;
let currentTaskLogId = null;
let pendingTaskImport = null;
let taskFormSelectedPurchasers = new Set();
let taskFormTicket = { id: '', name: '' };

const TASK_STATUS_META = {
    idle: { label: '待启动', cls: 'badge-gray' },
    queued: { label: '等待计划时间', cls: 'badge-warning' },
    starting: { label: '启动中', cls: 'badge-info' },
    waiting: { label: '等待开售', cls: 'badge-purple' },
    running: { label: '抢票中', cls: 'badge-info' },
    stopped: { label: '已停止', cls: 'badge-gray' },
    success: { label: '成功', cls: 'badge-success' },
    error: { label: '异常', cls: 'badge-danger' },
    interrupted: { label: '已中断', cls: 'badge-danger' },
};

const LOGIN_STATE_META = {
    logged_in: { label: '已登录', cls: 'badge-success' },
    not_logged_in: { label: '未登录', cls: 'badge-warning' },
    unverified: { label: '待校验', cls: 'badge-warning' },
    missing: { label: '环境缺失', cls: 'badge-danger' },
    invalid: { label: '环境异常', cls: 'badge-danger' },
};

function escapeHtml(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, ch => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
}

function getEnvByFile(file) {
    return (envList || []).find(env => env.file === file);
}

function formatEpochMs(ms) {
    if (!ms) return '-';
    const date = new Date(Number(ms));
    if (Number.isNaN(date.getTime())) return '-';
    return date.toLocaleString('zh-CN', { hour12: false });
}

function toDatetimeLocalValue(ms) {
    if (!ms) return '';
    const date = new Date(Number(ms));
    if (Number.isNaN(date.getTime())) return '';
    const pad = number => String(number).padStart(2, '0');
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

function loginStateOf(env) {
    if (!env) return 'missing';
    return env.login_state || (env.has_login ? 'logged_in' : 'not_logged_in');
}

function loginBadgeHtml(state) {
    const meta = LOGIN_STATE_META[state] || { label: '未知', cls: 'badge-gray' };
    return `<span class="badge ${meta.cls}">${meta.label}</span>`;
}

function ensureCurrentAccount() {
    const files = new Set((envList || []).map(env => env.file));
    if (!currentAccountFile || !files.has(currentAccountFile)) {
        const preferred = (envList || []).find(env => loginStateOf(env) === 'logged_in') || (envList || [])[0];
        currentAccountFile = preferred ? preferred.file : '';
        try { localStorage.setItem('cppticketer_current_account', currentAccountFile); } catch (e) {}
    }
    renderAccountCenter();
    updateEnvSelects();
}

function setCurrentAccount(file) {
    currentAccountFile = getEnvByFile(file) ? file : '';
    try { localStorage.setItem('cppticketer_current_account', currentAccountFile); } catch (e) {}
    renderAccountCenter();
    updateEnvSelects();
    const taskEnv = document.getElementById('task-env-select');
    const taskId = document.getElementById('task-form-id');
    if (taskEnv && taskId && !taskId.value) taskEnv.value = currentAccountFile;
}

async function renameEnvDisplay(file) {
    const env = getEnvByFile(file);
    const current = env ? (env.display_name || env.name || '') : '';
    const value = prompt('输入显示名称（中文即可；只改显示名，不改环境文件名）', current);
    if (value === null) return;
    const displayName = value.trim();
    if (displayName.length > 40) { alert('显示名称不能超过 40 个字符'); return; }
    const result = await apiRequest('/api/env/set_display_name', {
        method: 'POST',
        body: JSON.stringify({ file, display_name: displayName }),
    });
    if (!result.success) { alert(result.error || '修改显示名称失败'); return; }
    await loadEnvList();
    await loadTaskList();
}

function renderAccountCenter() {
    const select = document.getElementById('current-account-select');
    const badge = document.getElementById('current-account-status');
    const meta = document.getElementById('current-account-meta');
    if (!select || !badge || !meta) return;
    select.innerHTML = '';
    if (!envList || envList.length === 0) {
        const option = document.createElement('option');
        option.value = '';
        option.textContent = '暂无环境';
        select.appendChild(option);
        badge.className = 'badge badge-gray';
        badge.textContent = '未选择';
        meta.textContent = '请先到“环境管理”创建环境并登录账号';
        return;
    }
    envList.forEach(env => {
        const option = document.createElement('option');
        option.value = env.file;
        const state = loginStateOf(env);
        option.textContent = `${env.name}（${(LOGIN_STATE_META[state] || {}).label || '未知'}）`;
        select.appendChild(option);
    });
    select.value = currentAccountFile || '';
    const env = getEnvByFile(currentAccountFile);
    if (!env) {
        badge.className = 'badge badge-gray';
        badge.textContent = '未选择';
        meta.textContent = '';
        return;
    }
    const state = loginStateOf(env);
    const info = LOGIN_STATE_META[state] || { label: '未知', cls: 'badge-gray' };
    badge.className = `badge ${info.cls}`;
    badge.textContent = info.label;
    const updated = env.updated_at_ms ? ` · 更新于 ${formatEpochMs(env.updated_at_ms)}` : '';
    meta.textContent = `Cookie ${env.cookie_count || 0} 个${updated}`;
}

function statusMeta(task) {
    const key = task.status || 'idle';
    return TASK_STATUS_META[key] || { label: task.status_label || key, cls: 'badge-gray' };
}

function modeText(mode) {
    return mode === 'presale' ? '预售' : '回流';
}

function getSelectedTaskIds() {
    return Array.from(document.querySelectorAll('.task-check:checked')).map(el => el.value);
}

function updateTaskSelectionInfo() {
    const checks = Array.from(document.querySelectorAll('.task-check'));
    const checked = checks.filter(el => el.checked);
    const info = document.getElementById('task-selection-info');
    if (info) info.textContent = `已选择 ${checked.length} 个任务（共 ${checks.length} 个）`;
    const selectAll = document.getElementById('task-select-all');
    if (selectAll) {
        selectAll.checked = checks.length > 0 && checked.length === checks.length;
        selectAll.indeterminate = checked.length > 0 && checked.length < checks.length;
    }
}

function toggleAllTasks(checked) {
    document.querySelectorAll('.task-check').forEach(el => { el.checked = checked; });
    updateTaskSelectionInfo();
}

function taskTimeText(task) {
    const ms = task.effective_start_time_ms || task.start_time_ms;
    if (ms) return formatEpochMs(ms);
    return task.mode === 'presale' ? '自动读取开售时间' : '立即';
}

function renderTaskList(preservedSelection = []) {
    const container = document.getElementById('task-list');
    if (!container) return;
    const selected = new Set(preservedSelection);
    if (!taskList || taskList.length === 0) {
        container.innerHTML = '<div class="empty-state"><div class="empty-state-icon">📋</div><p>暂无抢票任务</p></div>';
        updateTaskSelectionInfo();
        return;
    }
    let html = '<div style="overflow-x:auto;"><table class="table task-table"><thead><tr>' +
        '<th style="width:32px;"><input type="checkbox" id="task-select-all" onchange="toggleAllTasks(this.checked)"></th>' +
        '<th>任务</th><th>账号</th><th>模式</th><th>活动 / 票种</th><th>数量</th><th>抢票时间</th><th>状态</th><th>操作</th>' +
        '</tr></thead><tbody>';
    taskList.forEach(task => {
        const id = escapeHtml(task.task_id);
        const env = getEnvByFile(task.env_file);
        const envName = env ? env.name : (task.env_file || '-');
        const loginState = task.login_state || loginStateOf(env);
        const meta = statusMeta(task);
        const canStart = !['queued', 'starting', 'waiting', 'running'].includes(task.status);
        const canStop = ['queued', 'starting', 'waiting', 'running'].includes(task.status);
        const canEdit = task.can_edit !== false && !['queued', 'starting', 'waiting', 'running'].includes(task.status);
        const checked = selected.has(task.task_id) ? 'checked' : '';
        const extra = task.record_error ? `<div class="task-sub" style="color:var(--danger);">${escapeHtml(task.record_error)}</div>` : '';
        html += `<tr>
            <td><input type="checkbox" class="task-check" value="${id}" ${checked} onchange="updateTaskSelectionInfo()"></td>
            <td><div class="task-name">${escapeHtml(task.name || '未命名任务')}</div><div class="task-id">${id}</div>${extra}</td>
            <td>${escapeHtml(envName)}<div style="margin-top:3px;">${loginBadgeHtml(loginState)}</div></td>
            <td>${modeText(task.mode)}</td>
            <td>${escapeHtml(task.event_id || '-')} / ${escapeHtml(task.ticket_id || '-')}${task.ticket_name ? `<div class="task-sub">${escapeHtml(task.ticket_name)}</div>` : ''}</td>
            <td>${Number(task.count || 0)} 人<br><span style="color:var(--muted);font-size:12px;">已选 ${(task.purchaser_ids || []).length} 人</span></td>
            <td>${escapeHtml(taskTimeText(task))}</td>
            <td><span class="badge ${meta.cls}">${escapeHtml(meta.label)}</span>${task.message ? `<div class="task-sub">${escapeHtml(task.message)}</div>` : ''}</td>
            <td><div class="actions">
                ${canStart ? `<button class="btn btn-sm btn-success" onclick="startTaskOne('${id}')">启动</button>` : ''}
                ${canStop ? `<button class="btn btn-sm btn-danger" onclick="stopTaskOne('${id}')">停止</button>` : ''}
                <button class="btn btn-sm btn-secondary" onclick="showTaskLog('${id}')">日志</button>
                <button class="btn btn-sm btn-info" onclick="editTask('${id}')" ${canEdit ? '' : 'disabled title="请先停止任务再修改"'}>编辑</button>
                <button class="btn btn-sm btn-secondary" onclick="downloadTask('${id}')">下载</button>
                <button class="btn btn-sm btn-danger" onclick="deleteTask('${id}')">删除</button>
            </div></td>
        </tr>`;
    });
    html += '</tbody></table></div>';
    container.innerHTML = html;
    updateTaskSelectionInfo();
}

async function loadTaskList() {
    const selected = getSelectedTaskIds();
    try {
        const result = await apiRequest('/api/task/list');
        if (result.success) {
            taskList = result.data || [];
            renderTaskList(selected);
        } else {
            const container = document.getElementById('task-list');
            if (container) container.innerHTML = `<div class="alert alert-error">${escapeHtml(result.error || '加载任务失败')}</div>`;
        }
    } catch (e) {
        console.error('loadTaskList failed', e);
    }
}

function startTaskPolling() {
    if (taskPollTimer) return;
    taskPollTimer = setInterval(() => {
        const section = document.getElementById('task-section');
        if (section && section.classList.contains('active') && !document.hidden) loadTaskList();
    }, 2500);
}

function formatTaskActionSummary(data) {
    const lines = [];
    if (data && data.started && data.started.length) {
        lines.push(`已启动 ${data.started.length} 个任务`);
    }
    if (data && data.queued && data.queued.length) {
        lines.push(`已排程 ${data.queued.length} 个任务：` + data.queued.map(x => `${x.name}（${x.scheduled_start_local || formatEpochMs(x.scheduled_start_ms)}）`).join('；'));
    }
    if (data && data.stopped && data.stopped.length) {
        lines.push(`已停止 ${data.stopped.length} 个任务`);
    }
    if (data && data.skipped && data.skipped.length) {
        lines.push(`跳过 ${data.skipped.length} 个：` + data.skipped.map(x => `${x.name || x.task_id}（${x.reason}）`).join('；'));
    }
    if (data && data.errors && data.errors.length) {
        lines.push('错误：' + data.errors.map(x => `${x.name || x.task_id}（${x.error}）`).join('；'));
    }
    return lines.join('\n');
}

async function submitTaskStart(taskIds, overrideStartMs, writeBack) {
    const result = await apiRequest('/api/task/start', {
        method: 'POST',
        body: JSON.stringify({
            task_ids: taskIds,
            override_start_time_ms: overrideStartMs,
            write_back: writeBack,
        }),
    });
    if (!result.success) {
        alert(result.error || '启动任务失败');
        return false;
    }
    const summary = formatTaskActionSummary(result.data || {});
    alert(summary || '没有任务被启动');
    await loadTaskList();
    loadProcessList();
    return true;
}

async function startSelectedTasks() {
    const ids = getSelectedTaskIds();
    if (!ids.length) { alert('请先勾选任务'); return; }
    const timeValue = document.getElementById('task-batch-start-time').value;
    let overrideStartMs = null;
    if (timeValue) {
        overrideStartMs = new Date(timeValue).getTime();
        if (!Number.isFinite(overrideStartMs)) { alert('统一抢票时间格式不正确'); return; }
        if (overrideStartMs <= Date.now()) { alert('统一抢票时间必须晚于当前时间'); return; }
    }
    const writeBack = document.getElementById('task-write-back').checked;
    if (writeBack && overrideStartMs === null) { alert('勾选写回时必须填写统一抢票时间'); return; }
    const risky = taskList.filter(t => ids.includes(t.task_id) && ['interrupted', 'success'].includes(t.status));
    if (risky.length && !confirm('所选任务中包含已中断或已成功的任务，可能已经存在订单。请先核对订单，确定仍要重新启动吗？')) return;
    await submitTaskStart(ids, overrideStartMs, writeBack);
}

async function startTaskOne(taskId) {
    const task = taskList.find(t => t.task_id === taskId);
    if (task && ['interrupted', 'success'].includes(task.status)) {
        if (!confirm('该任务之前已中断或已成功，可能已经存在订单。请先核对订单，确定仍要重新启动吗？')) return;
    }
    await submitTaskStart([taskId], null, false);
}

async function submitTaskStop(taskIds, stopAll) {
    const url = stopAll ? '/api/task/stop_all' : '/api/task/stop';
    const body = stopAll ? {} : { task_ids: taskIds };
    const result = await apiRequest(url, { method: 'POST', body: JSON.stringify(body) });
    if (!result.success) { alert(result.error || '停止任务失败'); return; }
    alert(formatTaskActionSummary(result.data || {}) || '没有任务需要停止');
    await loadTaskList();
    loadProcessList();
}

async function stopSelectedTasks() {
    const ids = getSelectedTaskIds();
    if (!ids.length) { alert('请先勾选任务'); return; }
    if (!confirm(`确定要停止所选的 ${ids.length} 个任务吗？`)) return;
    await submitTaskStop(ids, false);
}

async function stopTaskOne(taskId) {
    if (!confirm('确定要停止这个任务吗？')) return;
    await submitTaskStop([taskId], false);
}

async function stopAllTasks() {
    if (!confirm('确定要停止全部运行中和等待中的任务吗？')) return;
    await submitTaskStop([], true);
}

async function cleanupEndedTasks() {
    if (!confirm('清理任务面板中的已停止/已结束任务记录。\n\n不会删除 tasks/ 下的任务 JSON 文件；需要时可用“扫描目录导入”重新载入。继续吗？')) return;
    const result = await apiRequest('/api/task/cleanup', { method: 'POST', body: JSON.stringify({}) });
    if (!result.success) { alert(result.error || '清理失败'); return; }
    alert(`已清理 ${result.data ? result.data.count : 0} 条任务记录，任务 JSON 文件已保留`);
    await loadTaskList();
}

async function deleteTask(taskId) {
    const task = taskList.find(t => t.task_id === taskId);
    const name = task ? task.name : taskId;
    if (!confirm(`确定删除任务“${name}”吗？\n运行中的任务会先被停止，且 tasks/ 下对应 JSON 文件也会删除。`)) return;
    const result = await apiRequest('/api/task/delete', { method: 'POST', body: JSON.stringify({ task_id: taskId }) });
    if (!result.success) { alert(result.error || '删除失败'); return; }
    await loadTaskList();
}

function downloadTask(taskId) {
    const link = document.createElement('a');
    link.href = `/api/task/export?task_id=${encodeURIComponent(taskId)}`;
    link.download = `${taskId}.json`;
    document.body.appendChild(link);
    link.click();
    link.remove();
}

async function showTaskLog(taskId) {
    currentTaskLogId = taskId;
    const task = taskList.find(t => t.task_id === taskId);
    document.getElementById('task-log-meta').textContent = task ? `${task.name} · ${task.task_id}` : taskId;
    document.getElementById('task-log-content').textContent = '正在加载...';
    showModal('task-log-modal');
    await refreshTaskLog();
}

async function refreshTaskLog() {
    if (!currentTaskLogId) return;
    const result = await apiRequest(`/api/task/logs?task_id=${encodeURIComponent(currentTaskLogId)}&lines=300`);
    if (!result.success) {
        document.getElementById('task-log-content').textContent = result.error || '日志加载失败';
        return;
    }
    const data = result.data || {};
    const meta = document.getElementById('task-log-meta');
    meta.textContent = `状态：${data.status || '-'} · 消息：${data.message || '-'} · 进程：${data.process_id || '-'}`;
    document.getElementById('task-log-content').textContent = data.logs || '暂无日志（任务可能尚未启动）';
}

function populateTaskEnvSelect(selectedFile) {
    const select = document.getElementById('task-env-select');
    if (!select) return;
    select.innerHTML = '';
    if (!envList || envList.length === 0) {
        const option = document.createElement('option');
        option.value = '';
        option.textContent = '暂无环境，请先创建环境';
        select.appendChild(option);
        return;
    }
    envList.forEach(env => {
        const option = document.createElement('option');
        option.value = env.file;
        const state = loginStateOf(env);
        option.textContent = `${env.name}（${(LOGIN_STATE_META[state] || {}).label || '未知'}）`;
        select.appendChild(option);
    });
    select.value = getEnvByFile(selectedFile) ? selectedFile : (currentAccountFile || envList[0].file);
}

function resetTaskModalFields() {
    document.getElementById('task-form-id').value = '';
    document.getElementById('task-modal-title').textContent = '新建抢票任务';
    document.getElementById('task-form-name').value = '';
    document.getElementById('task-mode').value = 'presale';
    document.getElementById('task-event-id').value = '';
    document.getElementById('task-ticket-id').value = '';
    document.getElementById('task-ticket-name').value = '';
    document.getElementById('task-ticket-selected').textContent = '';
    document.getElementById('task-ticket-list').innerHTML = '<p style="color:var(--muted);margin:4px 0;">输入活动 ID 后点击“查询票种”</p>';
    document.getElementById('task-purchaser-list').innerHTML = '<p style="color:var(--muted);margin:4px 0;">请先选择环境并加载购买人</p>';
    document.getElementById('task-purchaser-selected').textContent = '';
    document.getElementById('task-count').value = '1';
    document.getElementById('task-start-time').value = '';
    document.getElementById('task-time-offset').value = '0';
    document.getElementById('task-delay').value = '150';
    document.getElementById('task-burst-delay').value = '70';
    document.getElementById('task-refresh-delay').value = '1000';
    document.getElementById('task-order-delay').value = '100';
    document.getElementById('task-max-attempts').value = '10';
    document.getElementById('task-aggressive-mode').checked = false;
    document.getElementById('task-aggressive-delay').value = '50';
    document.getElementById('task-aggressive-count').value = '20';
    document.getElementById('task-use-global-proxy').checked = true;
    document.getElementById('task-debug-mode').checked = false;
    document.querySelector('input[name="task-presale-mode"][value="merge"]').checked = true;
    document.querySelector('input[name="task-resale-mode"][value="merge"]').checked = true;
    document.getElementById('task-form-message').textContent = '';
    taskFormSelectedPurchasers = new Set();
    taskFormTicket = { id: '', name: '' };
    updateTaskSelectedPurchaserSummary();
    updateTaskModeFields();
    updateTaskAggressiveFields();
}

function openNewTaskModal() {
    if (!envList || envList.length === 0) {
        alert('请先到“环境管理”创建并登录一个环境');
        return;
    }
    resetTaskModalFields();
    populateTaskEnvSelect(currentAccountFile);
    showModal('task-editor-modal');
}

function updateTaskModeFields() {
    const mode = document.getElementById('task-mode').value;
    document.getElementById('task-presale-options').style.display = mode === 'presale' ? 'block' : 'none';
    document.getElementById('task-resale-options').style.display = mode === 'resale' ? 'block' : 'none';
}

function updateTaskAggressiveFields() {
    document.getElementById('task-aggressive-config').style.display =
        document.getElementById('task-aggressive-mode').checked ? 'grid' : 'none';
}

function updateTaskSelectedPurchaserSummary() {
    const count = taskFormSelectedPurchasers.size;
    document.getElementById('task-purchaser-selected').textContent = count ? `已选 ${count} 人` : '';
    document.getElementById('task-count').value = String(Math.max(1, count));
}

function onTaskPurchaserToggle(input) {
    const value = String(input.value);
    if (input.checked) taskFormSelectedPurchasers.add(value);
    else taskFormSelectedPurchasers.delete(value);
    updateTaskSelectedPurchaserSummary();
}

function onTaskEnvChanged() {
    taskFormSelectedPurchasers = new Set();
    taskFormTicket = { id: '', name: '' };
    document.getElementById('task-ticket-id').value = '';
    document.getElementById('task-ticket-name').value = '';
    document.getElementById('task-ticket-selected').textContent = '';
    document.getElementById('task-ticket-list').innerHTML = '<p style="color:var(--muted);margin:4px 0;">输入活动 ID 后点击“查询票种”</p>';
    document.getElementById('task-purchaser-list').innerHTML = '<p style="color:var(--muted);margin:4px 0;">请点击“加载购买人”</p>';
    updateTaskSelectedPurchaserSummary();
}

async function loadTaskPurchasers(preselected) {
    const envFile = document.getElementById('task-env-select').value;
    if (!envFile) { alert('请先选择环境/账号'); return; }
    if (Array.isArray(preselected)) {
        taskFormSelectedPurchasers = new Set(preselected.map(String));
    }
    const container = document.getElementById('task-purchaser-list');
    container.innerHTML = '<p style="color:var(--muted);margin:4px 0;">正在加载购买人...</p>';
    const result = await apiRequest(`/api/process/purchasers?env_file=${encodeURIComponent(envFile)}`);
    if (!result.success) {
        container.innerHTML = `<div class="alert alert-error">${escapeHtml(result.error || '加载购买人失败')}</div>`;
        updateTaskSelectedPurchaserSummary();
        return;
    }
    const purchasers = (result.data && result.data.purchasers) || [];
    if (!purchasers.length) {
        container.innerHTML = '<div class="alert alert-warning">该账号没有返回购买人，请先在 ALLCPP 官方 App 添加；当前已选 ID 会保留。</div>';
        updateTaskSelectedPurchaserSummary();
        return;
    }
    container.innerHTML = '';
    purchasers.forEach((p, index) => {
        const id = String(p.id);
        const label = document.createElement('label');
        label.className = 'checkbox-row';
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.value = id;
        input.id = `task-buyer-${index}`;
        input.checked = taskFormSelectedPurchasers.has(id);
        input.addEventListener('change', () => onTaskPurchaserToggle(input));
        const span = document.createElement('span');
        const idcard = p.idcard ? String(p.idcard) : '';
        const masked = idcard.length > 8 ? `${idcard.slice(0, 4)}********${idcard.slice(-4)}` : idcard;
        span.textContent = `${p.realname || '购买人'}${masked ? `（${masked}）` : ''}`;
        label.appendChild(input);
        label.appendChild(span);
        container.appendChild(label);
    });
    updateTaskSelectedPurchaserSummary();
}

async function loadTaskTickets() {
    const envFile = document.getElementById('task-env-select').value;
    const eventId = document.getElementById('task-event-id').value.trim();
    if (!envFile) { alert('请先选择环境/账号'); return; }
    if (!eventId) { alert('请输入活动 ID'); return; }
    const container = document.getElementById('task-ticket-list');
    container.innerHTML = '<p style="color:var(--muted);margin:4px 0;">正在查询票种...</p>';
    const result = await apiRequest(`/api/process/event_tickets?event_id=${encodeURIComponent(eventId)}&env_file=${encodeURIComponent(envFile)}`);
    if (!result.success) {
        container.innerHTML = `<div class="alert alert-error">${escapeHtml(result.error || '查询票种失败')}</div>`;
        return;
    }
    const tickets = (result.data && result.data.tickets) || [];
    if (!tickets.length) {
        container.innerHTML = '<div class="alert alert-warning">该活动暂无可用票种</div>';
        return;
    }
    container.innerHTML = '';
    tickets.forEach(ticket => {
        const id = String(ticket.id);
        const row = document.createElement('div');
        row.className = 'checkbox-row ticket-row';
        row.dataset.ticketId = id;
        if (taskFormTicket.id === id) row.style.background = 'var(--accent-soft)';
        const price = Number(ticket.price || 0) / 100;
        row.textContent = `${ticket.name || id}${ticket.square ? ` [${ticket.square}]` : ''} · ${price.toFixed(2)} 元 · 余票 ${ticket.remainder} · #${id}`;
        row.addEventListener('click', () => selectTaskTicket(ticket));
        container.appendChild(row);
    });
}

function selectTaskTicket(ticket) {
    const id = String(ticket.id);
    taskFormTicket = { id, name: String(ticket.name || '') };
    document.getElementById('task-ticket-id').value = id;
    document.getElementById('task-ticket-name').value = taskFormTicket.name;
    document.getElementById('task-ticket-selected').textContent = `已选：${taskFormTicket.name || id}（#${id}）`;
    document.querySelectorAll('#task-ticket-list .ticket-row').forEach(row => {
        row.style.background = row.dataset.ticketId === id ? 'var(--accent-soft)' : '';
    });
    const nameInput = document.getElementById('task-form-name');
    if (!nameInput.value.trim()) {
        const env = getEnvByFile(document.getElementById('task-env-select').value);
        nameInput.value = `${env ? env.name : ''} ${taskFormTicket.name || id}`.trim().slice(0, 80);
    }
}

async function editTask(taskId) {
    let task = taskList.find(t => t.task_id === taskId);
    if (!task) {
        const result = await apiRequest(`/api/task/detail?task_id=${encodeURIComponent(taskId)}`);
        if (!result.success) { alert(result.error || '任务不存在'); return; }
        task = result.data;
    }
    if (task.can_edit === false) { alert('任务正在运行或排队，请先停止后再修改'); return; }
    resetTaskModalFields();
    document.getElementById('task-form-id').value = task.task_id;
    document.getElementById('task-modal-title').textContent = '编辑抢票任务';
    document.getElementById('task-form-name').value = task.name || '';
    populateTaskEnvSelect(task.env_file);
    document.getElementById('task-mode').value = task.mode || 'presale';
    document.getElementById('task-event-id').value = task.event_id || '';
    taskFormTicket = { id: String(task.ticket_id || ''), name: task.ticket_name || '' };
    document.getElementById('task-ticket-id').value = taskFormTicket.id;
    document.getElementById('task-ticket-name').value = taskFormTicket.name;
    document.getElementById('task-ticket-selected').textContent = taskFormTicket.id ? `已选：${taskFormTicket.name || taskFormTicket.id}（#${taskFormTicket.id}）` : '';
    document.getElementById('task-ticket-list').innerHTML = '<p style="color:var(--muted);margin:4px 0;">已保留原票种；可重新查询并选择</p>';
    taskFormSelectedPurchasers = new Set((task.purchaser_ids || []).map(String));
    updateTaskSelectedPurchaserSummary();
    const startMs = task.start_time_ms;
    if (startMs && startMs > Date.now()) {
        document.getElementById('task-start-time').value = toDatetimeLocalValue(startMs);
    } else if (startMs) {
        document.getElementById('task-form-message').textContent = '原抢票时间已经过去；本次保存时请重新填写未来时间，或留空使用自动开售时间/立即开始。';
    }
    document.getElementById('task-time-offset').value = String(Math.round(Number(task.time_offset || 0) * 1000 * 100) / 100);
    document.getElementById('task-delay').value = task.delay ?? 150;
    document.getElementById('task-burst-delay').value = task.burst_delay ?? 70;
    document.getElementById('task-refresh-delay').value = Math.round(Number(task.refresh_delay ?? 1.0) * 1000);
    document.getElementById('task-order-delay').value = task.order_delay ?? 100;
    document.getElementById('task-max-attempts').value = task.max_order_attempts ?? 10;
    document.getElementById('task-aggressive-mode').checked = !!task.aggressive_mode;
    document.getElementById('task-aggressive-delay').value = task.aggressive_delay ?? 50;
    document.getElementById('task-aggressive-count').value = task.aggressive_count ?? 20;
    document.getElementById('task-use-global-proxy').checked = task.use_global_proxy !== false;
    document.getElementById('task-debug-mode').checked = !!task.debug_mode;
    const presaleRadio = document.querySelector(`input[name="task-presale-mode"][value="${task.presale_mode || 'merge'}"]`);
    const resaleRadio = document.querySelector(`input[name="task-resale-mode"][value="${task.resale_mode || 'merge'}"]`);
    if (presaleRadio) presaleRadio.checked = true;
    if (resaleRadio) resaleRadio.checked = true;
    updateTaskModeFields();
    updateTaskAggressiveFields();
    showModal('task-editor-modal');
    await loadTaskPurchasers((task.purchaser_ids || []).map(String));
}

async function saveTaskFromModal() {
    const taskId = document.getElementById('task-form-id').value.trim();
    const envFile = document.getElementById('task-env-select').value;
    const mode = document.getElementById('task-mode').value;
    const eventId = document.getElementById('task-event-id').value.trim();
    const ticketId = document.getElementById('task-ticket-id').value.trim();
    const selectedPurchasers = Array.from(taskFormSelectedPurchasers);
    if (!envFile) { alert('请选择环境/账号'); return; }
    if (!ticketId) { alert('请选择票种'); return; }
    if (!selectedPurchasers.length) { alert('请至少加载并选择一个购买人'); return; }
    let startTimeMs = null;
    const startValue = document.getElementById('task-start-time').value;
    if (startValue) {
        startTimeMs = new Date(startValue).getTime();
        if (!Number.isFinite(startTimeMs)) { alert('抢票时间格式不正确'); return; }
        if (startTimeMs <= Date.now()) { alert('抢票时间必须晚于当前时间'); return; }
    }
    if (mode === 'presale' && !eventId && !startTimeMs) {
        alert('预售未填写抢票时间时必须填写活动 ID，以便自动读取开售时间');
        return;
    }
    if (mode === 'resale' && !eventId) { alert('回流模式必须填写活动 ID'); return; }

    const getNumber = (id, fallback) => {
        const value = Number(document.getElementById(id).value);
        return Number.isFinite(value) ? value : fallback;
    };
    const payload = {
        name: document.getElementById('task-form-name').value.trim(),
        env_file: envFile,
        mode,
        event_id: eventId,
        ticket_id: ticketId,
        ticket_name: taskFormTicket.name || '',
        purchaser_ids: selectedPurchasers,
        count: selectedPurchasers.length,
        start_time_ms: startTimeMs,
        time_offset: getNumber('task-time-offset', 0) / 1000,
        delay: Math.round(getNumber('task-delay', 150)),
        burst_delay: Math.round(getNumber('task-burst-delay', 70)),
        refresh_delay: getNumber('task-refresh-delay', 1000) / 1000,
        order_delay: Math.round(getNumber('task-order-delay', 100)),
        max_order_attempts: Math.round(getNumber('task-max-attempts', 10)),
        presale_mode: document.querySelector('input[name="task-presale-mode"]:checked')?.value || 'merge',
        resale_mode: document.querySelector('input[name="task-resale-mode"]:checked')?.value || 'merge',
        aggressive_mode: document.getElementById('task-aggressive-mode').checked,
        aggressive_delay: Math.round(getNumber('task-aggressive-delay', 50)),
        aggressive_count: Math.round(getNumber('task-aggressive-count', 20)),
        debug_mode: document.getElementById('task-debug-mode').checked,
        use_global_proxy: document.getElementById('task-use-global-proxy').checked,
    };
    const url = taskId ? '/api/task/update' : '/api/task/create';
    if (taskId) payload.task_id = taskId;
    const result = await apiRequest(url, { method: 'POST', body: JSON.stringify(payload) });
    if (!result.success) {
        alert(result.error || '保存任务失败');
        return;
    }
    closeModal('task-editor-modal');
    await loadTaskList();
    alert(taskId ? '任务已更新，JSON 文件已保存' : '任务已生成并保存为可复用 JSON');
}

/* ---------------- import preview ---------------- */
async function requestTaskImport(url) {
    if (!pendingTaskImport) return { success: false, error: '没有待导入内容' };
    try {
        let response;
        if (pendingTaskImport.type === 'files') {
            const form = new FormData();
            pendingTaskImport.files.forEach(file => form.append('files', file, file.name));
            response = await fetch(url, { method: 'POST', body: form });
        } else {
            response = await fetch(url, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ directory: pendingTaskImport.directory }),
            });
        }
        return await response.json();
    } catch (e) {
        return { success: false, error: e.message };
    }
}

async function previewTaskFiles(fileList) {
    const files = Array.from(fileList || []).filter(file => file.name.toLowerCase().endsWith('.json'));
    const input = document.getElementById('task-import-files');
    if (!files.length) { alert('请选择 .json 任务文件'); if (input) input.value = ''; return; }
    pendingTaskImport = { type: 'files', files };
    const result = await requestTaskImport('/api/task/preview_import');
    if (input) input.value = '';
    handleImportPreview(result);
}

async function previewTaskDirectory() {
    const directory = document.getElementById('task-import-dir').value.trim();
    if (!directory) { alert('请输入 JSON 文件夹路径，例如 tasks'); return; }
    pendingTaskImport = { type: 'directory', directory };
    const result = await requestTaskImport('/api/task/preview_import');
    handleImportPreview(result);
}

function handleImportPreview(result) {
    if (!result.success) {
        alert(result.error || '读取任务失败');
        pendingTaskImport = null;
        return;
    }
    renderTaskImportPreview(result.data || {}, false);
    showModal('task-import-modal');
}

function renderTaskImportPreview(data, afterImport) {
    const items = data.items || [];
    const summary = data.summary || {};
    const summaryBox = document.getElementById('task-import-summary');
    if (afterImport) {
        summaryBox.textContent = `导入完成：新增 ${summary.added || 0} 个，重复跳过 ${summary.duplicates || 0} 个，无效 ${summary.invalid || 0} 个`;
    } else {
        summaryBox.textContent = `共 ${summary.total || 0} 个文件：可导入 ${summary.importable || 0} 个，重复 ${summary.duplicates || 0} 个，无效 ${summary.invalid || 0} 个`;
    }
    let html = '<table class="table"><thead><tr><th>文件</th><th>任务</th><th>账号</th><th>票种</th><th>时间</th><th>校验结果</th></tr></thead><tbody>';
    items.forEach(item => {
        const problems = []
            .concat((item.errors || []).map(x => `错误：${x}`))
            .concat((item.warnings || []).map(x => `提醒：${x}`));
        let verdict = '';
        if (item.duplicate) verdict = '重复，将跳过';
        else if (item.errors && item.errors.length) verdict = '不可导入';
        else verdict = item.imported ? '已导入' : '可导入';
        const timeText = item.start_time_ms ? formatEpochMs(item.start_time_ms) : (item.mode === 'presale' ? '自动读取' : '立即');
        html += `<tr>
            <td style="max-width:160px;word-break:break-all;">${escapeHtml(item.source || '-')}</td>
            <td>${escapeHtml(item.name || '未命名')}<div class="task-id">${escapeHtml(item.task_id || '-')}</div></td>
            <td>${escapeHtml(item.env_file || '-')} ${loginBadgeHtml(item.login_state)}</td>
            <td>${modeText(item.mode)} · ${escapeHtml(item.ticket_name || item.ticket_id || '-')}</td>
            <td>${escapeHtml(timeText)}</td>
            <td><strong>${escapeHtml(verdict)}</strong>${problems.length ? `<div class="task-sub" style="color:${(item.errors || []).length ? 'var(--danger)' : '#7b5b21'};">${escapeHtml(problems.join('；'))}</div>` : ''}</td>
        </tr>`;
    });
    html += '</tbody></table>';
    document.getElementById('task-import-preview').innerHTML = html;
    const confirmBtn = document.getElementById('task-import-confirm-btn');
    if (confirmBtn) confirmBtn.disabled = afterImport || !(summary.importable > 0);
}

async function confirmTaskImport() {
    const result = await requestTaskImport('/api/task/import');
    if (!result.success) { alert(result.error || '导入任务失败'); return; }
    const data = result.data || {};
    renderTaskImportPreview(data, true);
    pendingTaskImport = null;
    closeModal('task-import-modal');
    const s = data.summary || {};
    alert(`导入完成：新增 ${s.added || 0} 个，重复跳过 ${s.duplicates || 0} 个，无效 ${s.invalid || 0} 个`);
    await loadTaskList();
}

function cancelTaskImport() {
    pendingTaskImport = null;
    closeModal('task-import-modal');
}
