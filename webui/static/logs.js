import { query, latestRequest } from './api.js';
import { byId, value, showModal, onClick } from './ui.js';

const request = latestRequest();
let current;
let timer;
let lines = [];
let displayed = [];

export function redactLog(line) {
    return line
        .replace(/(?:cookie|authorization|token|secret|password|api[_-]?key|sessionid|purchaser_?ids?|mobile|phone|idcard|order_?info|pay_?url|订单信息|支付链接|配置|验证码|身份证|手机号|购买人\s*ID)["']?\s*[:=：].*/i, '[敏感字段已隐藏]')
        .replace(/(?:https?|socks5h?|alipays?):\/\/\S+/gi, '[链接已隐藏]')
        .replace(/\d{10,}[xX]?/g, '****');
}

export function filterLines(rows, keyword, level) {
    const needle = keyword.trim().toLowerCase();
    return rows.filter(line => {
        if (needle && !line.toLowerCase().includes(needle)) return false;
        const tag = line.match(/\[(INFO|DEBUG|WARN(?:ING)?|ERROR|CRITICAL)\]/i)?.[1].toLowerCase();
        const severity = tag === 'warn' ? 'warning' : tag === 'critical' ? 'error' : tag;
        return !level || (severity || 'info') === level;
    });
}

function render() {
    const box = byId('task-log-content');
    displayed = filterLines(lines, value('log-search'), value('log-level'));
    const next = displayed.length ? displayed.join('\n') : lines.length ? '没有匹配的日志。' : '暂无日志。';
    const position = box.scrollTop;
    if (box.textContent !== next) box.textContent = next;
    box.scrollTop = byId('log-paused').checked ? position : box.scrollHeight;
    byId('task-log-meta').textContent = `最近 ${lines.length} 行，符合筛选 ${displayed.length} 行 · 已脱敏`;
    byId('log-export').disabled = !displayed.length;
}

function refresh() {
    clearTimeout(timer);
    const { type, id, cursor } = current;
    const params = { [type + '_id']: id, lines: '500' };
    if (cursor) params.cursor = cursor;
    return request.run(signal => query(type + '/logs', params, signal), data => {
        const raw = Array.isArray(data.logs) ? data.logs.map(row => row.trimEnd()).join('\n') : data.logs || '';
        const append = cursor && data.reset === false;
        current.cursor = data.cursor;
        if (raw || !append || current.failed) {
            const incoming = raw.split(/\r?\n/).filter(Boolean).map(redactLog);
            lines = (append ? lines.concat(incoming) : incoming).slice(-500);
            render();
            current.failed = false;
        }
        if (byId('task-log-modal').open) timer = setTimeout(refresh, 4000);
    }, error => {
        current.failed = true;
        byId('task-log-meta').textContent = error.message + ' · 请手动刷新';
    });
}

export function openLog(type, id, name) {
    current = { type, id };
    lines = [];
    byId('log-search').value = byId('log-level').value = '';
    byId('log-paused').checked = false;
    byId('log-title').textContent = (type === 'task' ? '任务日志 · ' : '进程日志 · ') + name;
    render();
    byId('task-log-content').textContent = '正在读取日志…';
    showModal('task-log-modal');
    return refresh();
}

export function initLogs() {
    byId('task-log-modal').addEventListener('close', () => {
        clearTimeout(timer);
        request.cancel();
    });
    byId('log-paused').onchange = render;
    byId('log-search').oninput = render;
    byId('log-level').onchange = render;
    onClick(byId('log-refresh'), refresh);
    onClick(byId('log-export'), () => {
        const blob = new Blob([displayed.map(redactLog).join('\n')], { type: 'text/plain;charset=utf-8' });
        const link = document.createElement('a');
        link.href = URL.createObjectURL(blob);
        link.download = `${current.type}-${current.id}-redacted.txt`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    });
}
