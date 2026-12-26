import { api, query, latestRequest } from './api.js';
import { byId, value, element, button, table, bindActions, onClick, notify, report, confirmAction, formatTime, showModal } from './ui.js';

const loginStates = {
    verified: ['已验证登录', 'success'], stored: ['已保存凭据', 'info'],
    logged_in: ['已保存凭据', 'info'], expired: ['登录过期', 'danger'],
    not_logged_in: ['未登录', 'gray'], unverified: ['待校验', 'warning'],
    missing: ['账号缺失', 'danger'], invalid: ['环境异常', 'danger'],
};
const listRequest = latestRequest();
const detailRequest = latestRequest();
const storageKey = 'cppticketer_current_account';
let environments = [];
let currentFile = '';
let revision = '';
export const getAccount = file => environments.find(env => env.file === file);
export const currentAccount = () => currentFile;

export function loginBadge(state) {
    const [label, color] = loginStates[state] || ['未知', 'gray'];
    return element('span', label, 'badge badge-' + color);
}

export function fillAccountSelect(select, file, placeholder = '请选择环境') {
    select.replaceChildren(new Option(placeholder, ''));
    for (const env of environments) {
        const state = loginStates[env.login_state]?.[0] || '未知';
        select.add(new Option(`${env.name}（${state}）`, env.file));
    }
    select.value = getAccount(file) ? file : '';
}

function selectAccount(file, force = false) {
    currentFile = getAccount(file)?.file || '';
    try { localStorage.setItem(storageKey, currentFile); } catch { /* storage is optional */ }
    const env = getAccount(currentFile);
    fillAccountSelect(byId('current-account-select'), currentFile, environments.length ? '请选择账号' : '暂无账号');
    const badge = byId('current-account-status');
    const status = loginBadge(env?.login_state);
    badge.className = status.className;
    badge.textContent = env ? status.textContent : '未选择';
    byId('current-account-meta').textContent = env
        ? `Cookie ${env.cookie_count || 0} 个 · 更新于 ${formatTime(env.updated_at_ms)}`
        : '请创建环境并登录';
    for (const id of ['ticket-env-select', 'order-env-select']) {
        const select = byId(id);
        const previous = select.value;
        fillAccountSelect(select, force ? currentFile : previous);
        if (force || previous !== select.value) select.dispatchEvent(new Event('change'));
    }
    document.dispatchEvent(new Event('accounts-updated'));
}

export function loadEnvList(preferred) {
    return listRequest.run(signal => api('env/list', undefined, signal), envs => {
        const first = !revision;
        const nextRevision = JSON.stringify(envs.map(env => [env.file, env.updated_at_ms, env.login_state]));
        environments = envs;
        const fallback = envs.find(env => env.login_state === 'verified') || envs[0];
        const file = preferred || getAccount(currentFile)?.file || fallback?.file;
        const force = first || !!preferred || file !== currentFile || nextRevision !== revision;
        revision = nextRevision;
        renderAccounts();
        selectAccount(file, force);
    }, error => {
        if (!revision) byId('env-list').textContent = '无法读取账号，请刷新重试。';
        report(error);
    });
}

function renderAccounts() {
    const list = byId('env-list');
    if (!environments.length) {
        list.replaceChildren(element('p', '暂无环境。点击「创建环境」添加第一个账号。', 'empty-state'));
        return;
    }
    const rows = environments.map(env => {
        const name = element('div');
        name.append(element('strong', env.name), element('div', env.file, 'task-id'));
        if (env.error) name.append(element('p', env.error, 'hint'));
        const actions = element('div', null, 'actions');
        const detail = mode => openDetail(env, mode);
        actions.append(
            button('详情', () => detail('info')),
            button('登录', () => {
                byId('login-env-file').value = env.file;
                byId('login-modal-title').textContent = '登录账号 · ' + env.name;
                byId('login-country').value = '86';
                byId('login-phone').value = byId('login-code').value = '';
                showModal('login-modal');
            }, 'success'),
            button('改名称', () => {
                byId('rename-modal').dataset.file = env.file;
                byId('rename-value').value = env.display_name || env.name;
                showModal('rename-modal');
            }),
            button('编辑 Header', () => detail('header'), 'info'),
            button('编辑网络', () => detail('network'), 'info'),
            button('刷新 Cookie', async () => {
                if (!await confirmAction('刷新 Cookie', `将更新「${env.name}」的登录凭据。`, '刷新')) return;
                const data = await api('env/refresh_cookie', { file: env.file });
                await loadEnvList();
                notify(`已刷新 ${data.cookie_count} 项 Cookie`);
            }),
        );
        if (env.exit_ip) actions.append(button('测试 IP', async () => {
            const data = await api('env/test_exit_ip', { file: env.file });
            notify(`配置 IP ${data.configured_ip}\n实际 IP ${data.actual_ip}`, data.test_passed ? 'success' : 'warning',
                data.test_passed ? '测试通过' : '测试未通过');
        }));
        actions.append(button('删除', async () => {
            if (!await confirmAction('删除账号环境', `将删除「${env.name}」和其中的凭据。引用该账号的任务需要重新选择账号。`, '删除环境')) return;
            await api('env/delete', { file: env.file });
            await loadEnvList();
            notify('环境已删除');
        }, 'danger'));
        return [name, env.proxy || '—', env.exit_ip || '—', loginBadge(env.login_state), actions];
    });
    list.replaceChildren(table(['名称', '代理', '出口 IP', '登录状态', '操作'], rows));
}

function openDetail({ file, name }, mode) {
    return detailRequest.run(signal => query('env/detail', { file }, signal), env => {
        if (document.querySelector('dialog[open]')) return;
        const header = env.header || env.device_info || {};
        if (mode === 'header') {
            byId('edit-header-env-file').value = file;
            byId('edit-header-modal-title').textContent = '编辑 Header · ' + name;
            byId('edit-ua').value = header['User-Agent'] || '';
            byId('edit-equipment').value = header.equipmentType || '';
            byId('edit-app-version').value = header.appVersion || '';
            showModal('edit-header-modal');
        } else if (mode === 'network') {
            byId('edit-network-env-file').value = file;
            byId('edit-network-modal-title').textContent = '编辑网络 · ' + name;
            byId('edit-proxy').value = byId('edit-proxy').dataset.original = env.proxy || '';
            byId('edit-exit-ip').value = env.exit_ip || '';
            showModal('edit-network-modal');
        } else {
            byId('env-detail-content').replaceChildren(table(['项目', '内容'], [
                ['文件', file], ['代理', env.proxy || '未设置'], ['出口 IP', env.exit_ip || '未设置'],
                ['设备类型', header.equipmentType || '未知'], ['App 版本', header.appVersion || '未知'],
                ['Cookie 数量', env.cookie_count ?? 0],
            ]));
            showModal('env-detail-modal');
        }
    });
}

async function saveEnv(modal, path, data, preferred) {
    await api('env/' + path, data);
    byId(modal).close();
    await loadEnvList(preferred);
    notify(path === 'login' ? '已验证登录' : '环境已保存');
}

function loginFields() {
    const phone = value('login-phone');
    if (!phone) throw new Error('请输入手机号');
    return { file: value('login-env-file'), country: value('login-country'), phone };
}

export function initAccounts() {
    try { currentFile = localStorage.getItem(storageKey) || ''; } catch { /* storage is optional */ }
    byId('current-account-select').onchange = event => selectAccount(event.target.value, true);
    document.addEventListener('session-change', () => loadEnvList());
    onClick(byId('rename-save'), () => saveEnv('rename-modal', 'set_display_name', {
        file: byId('rename-modal').dataset.file, display_name: value('rename-value'),
    }));
    bindActions({
        loadEnvList,
        showCreateEnvModal() {
            byId('create-env-modal').querySelectorAll('input').forEach(node => node.value = '');
            showModal('create-env-modal');
        },
        createEnvironment() {
            const name = value('new-env-name');
            const displayName = value('new-env-display-name');
            if (!name && !displayName) throw new Error('请填写显示名称或内部标识');
            return saveEnv('create-env-modal', 'create', {
                name: name || 'env_' + Date.now().toString(36), display_name: displayName,
                proxy: value('new-env-proxy'), exit_ip: value('new-env-exit-ip'),
            });
        },
        async sendSmsCode() {
            await api('env/send_sms', loginFields());
            notify('验证码已发送');
        },
        doLogin() {
            const data = loginFields();
            data.code = value('login-code');
            if (!data.code) throw new Error('请输入验证码');
            return saveEnv('login-modal', 'login', data, data.file);
        },
        saveHeader() {
            const header = {};
            if (value('edit-ua')) header['User-Agent'] = value('edit-ua');
            if (value('edit-equipment')) header.equipmentType = value('edit-equipment');
            if (value('edit-app-version')) header.appVersion = value('edit-app-version');
            return saveEnv('edit-header-modal', 'update_header', { file: value('edit-header-env-file'), header });
        },
        saveNetworkConfig() {
            const config = { exit_ip: value('edit-exit-ip') };
            if (value('edit-proxy') !== byId('edit-proxy').dataset.original) config.proxy = value('edit-proxy');
            return saveEnv('edit-network-modal', 'update', { file: value('edit-network-env-file'), config });
        },
    });
    loadEnvList();
}
