import { api, latestRequest } from './api.js';
import { byId, value, bindActions, notify, report, confirmAction, element, table, button } from './ui.js';
import { openLog } from './logs.js';
import { active, statuses, modeName } from './task_state.js';

const list = latestRequest();

export function loadProcessList() {
    return list.run(signal => api('process/list', undefined, signal), items => {
        const container = byId('process-list');
        if (!items.length) {
            container.replaceChildren(element('p', '暂无进程。启动任务后可在此查看。', 'empty-state'));
            return;
        }
        container.replaceChildren(table(['ID', '名称', '模式', '状态', '开始时间', '消息', '操作'], items.map(item => {
            const actions = element('div', null, 'actions');
            if (active(item.status)) actions.append(button('停止', async () => {
                if (!await confirmAction('停止进程', `确认停止「${item.name}」？已提交的订单请到官方 App 核对。`, '停止进程')) return;
                await api('process/stop', { process_id: item.id });
                await loadProcessList();
            }, 'danger'));
            actions.append(button('日志', () => openLog('process', item.id, item.name)));
            const [label, color] = statuses[item.status] || [item.status, 'gray'];
            return [item.id, item.name, modeName(item.mode), element('span', label, 'badge badge-' + color), item.start_time, item.message, actions];
        })));
    }, report);
}

function showNotificationSettings(data) {
    byId('yhchat-enabled').checked = data.enabled;
    byId('yhchat-user-id').value = data.user_id || '';
    const token = byId('yhchat-token');
    token.value = '';
    token.placeholder = data.has_token ? '已保存，留空沿用' : '输入机器人 Token';
}

function settings() {
    return { user_id: value('yhchat-user-id'), token: value('yhchat-token'), enabled: byId('yhchat-enabled').checked };
}

function displayProxy(data) {
    const servers = data.servers || [];
    byId('proxy-server-list').value = servers.join('\n');
    byId('proxy-import-input').value = '';
    byId('proxy-api-protocol').value = data.api_protocol || 'auto';
    byId('proxy-config-status').textContent = servers.length ? `当前全局代理 ${servers.length} 个 · 已保存的凭据不回显，修改时请整行替换` : '当前使用直连';
}

async function saveProxy(payload) {
    displayProxy(await api('process/proxy_config', payload));
    notify('代理配置已保存');
}

export function initProcesses() {
    // Do not copy old browser-saved credentials to a different local server.
    try {
        if (localStorage.getItem('yhchat_config')) {
            notify('请在进程管理中重新保存云湖通知配置。保存后将清除旧的浏览器副本。', 'warning');
        }
    } catch { /* storage is optional */ }
    api('process/yhchat_config').then(showNotificationSettings).catch(report);
    api('process/proxy_config').then(displayProxy).catch(report);
    bindActions({
        loadProcessList,
        async cleanupStoppedProcesses() {
            if (!await confirmAction('清理进程', '将清理已停止的进程记录。', '清理记录')) return;
            await api('process/cleanup', {});
            await loadProcessList();
            notify('已清理停止的进程');
        },
        async saveYHChatConfig() {
            showNotificationSettings(await api('process/yhchat_config', settings()));
            try { localStorage.removeItem('yhchat_config'); } catch { /* storage is optional */ }
            notify('云湖配置已保存');
        },
        async testYHChatNotification() {
            if (!await confirmAction('发送测试通知', `将向云湖用户「${value('yhchat-user-id')}」发送一条测试消息。`, '发送通知')) return;
            await api('process/test_notification', settings());
            notify('已发送测试通知');
        },
        async importProxyInput() {
            const input = value('proxy-import-input');
            if (!input) throw new Error('请填写代理地址或 API 链接');
            if (!await confirmAction('导入代理', '将读取输入的代理地址或提取链接，并替换现有代理列表。', '导入并替换')) return;
            const data = await api('process/proxy_import', { input, api_protocol: value('proxy-api-protocol') });
            displayProxy(data);
            notify(data.message || '已导入代理');
        },
        async saveProxyConfig() {
            if (!value('proxy-server-list') && !await confirmAction('保存空代理列表', '将清空代理并恢复直连。', '清空列表')) return;
            await saveProxy({ servers_text: value('proxy-server-list'), api_url: value('proxy-import-input') || undefined,
                api_protocol: value('proxy-api-protocol') });
        },
        async clearProxyConfig() {
            if (!await confirmAction('清空代理', '将清空全局代理列表并恢复直连。', '清空代理')) return;
            await saveProxy({ servers_text: '', api_url: '', api_protocol: 'auto' });
        },
        async testProxy() {
            const servers = value('proxy-server-list').split(/\r?\n/).map(row => row.trim()).filter(Boolean);
            if (!servers.length) throw new Error('代理列表为空');
            const data = await api('process/test_proxy', { servers });
            const results = data.results.map((item, index) => `第 ${index + 1} 项 · ` +
                (item.success ? `可用 · ${item.latency_ms} ms · HTTP ${item.status_code}` : '连接失败'));
            byId('proxy-config-status').textContent = [`可用 ${data.reachable}/${data.total} 个`, ...results].join('\n');
        },
    });
}
