export const byId = id => document.getElementById(id);
export const value = id => byId(id).value.trim();

export function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
}

export function table(headings, rows) {
    const result = element('table', null, 'table');
    const header = result.createTHead().insertRow();
    for (const title of headings) header.append(element('th', title));
    const body = result.createTBody();
    for (const row of rows) {
        const tr = body.insertRow();
        for (const item of row) tr.insertCell().append(item ?? '—');
    }
    return result;
}

function enter(node) {
    if (!window.anime?.animate || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    window.anime.animate(node, { opacity: [0, 1], y: [8, 0], duration: 180, ease: 'outCubic' });
}

export function notify(message, type = 'success', title = '') {
    const dialogs = document.querySelectorAll('dialog[open]');
    const dialog = dialogs[dialogs.length - 1];
    let region = byId('notices');
    if (dialog) {
        region = dialog.querySelector('.notices');
        if (!region) {
            region = element('div', null, 'notices');
            region.setAttribute('aria-live', 'polite');
            dialog.append(region);
        }
    }
    const notice = element('div', null, 'notice alert alert-' + type);
    if (type === 'error') notice.setAttribute('role', 'alert');
    const body = element('div');
    if (title) body.append(element('strong', title));
    body.append(element('p', message));
    const close = element('button', '×', 'modal-close');
    close.setAttribute('aria-label', '关闭通知');
    close.onclick = () => notice.remove();
    notice.append(body, close);
    region.append(notice);
    while (region.children.length > 4) region.firstChild.remove();
    enter(notice);
    if (type === 'success' && !title) setTimeout(() => notice.remove(), 4200);
}

export function report(error) {
    if (error.name !== 'AbortError') notify(error.message || '操作失败，请检查服务连接', 'error');
}

export function onClick(node, action) {
    // Preserve keyboard focus and ignore accidental double clicks while a request is in flight.
    node.addEventListener('click', async () => {
        if (node.hasAttribute('aria-busy')) return;
        node.setAttribute('aria-busy', 'true');
        try { await action(); }
        catch (error) { report(error); }
        finally { node.removeAttribute('aria-busy'); }
    });
}

export function bindActions(handlers) {
    for (const [name, handler] of Object.entries(handlers)) {
        for (const node of document.querySelectorAll(`[data-action="${name}"]`)) onClick(node, handler);
    }
}

export function button(text, action, color = 'secondary') {
    const node = element('button', text, 'btn btn-sm btn-' + color);
    node.type = 'button';
    onClick(node, action);
    return node;
}

export function showModal(id) {
    const dialog = byId(id);
    if (dialog.open) return;
    dialog.returnValue = '';
    dialog.querySelector('.modal-content').scrollTop = 0;
    dialog.showModal();
    enter(dialog.querySelector('.modal-content'));
}

export function confirmAction(title, message, label, details) {
    const dialog = byId('confirm-modal');
    if (dialog.open) return Promise.resolve(false);
    byId('confirm-title').textContent = title;
    byId('confirm-text').textContent = message;
    byId('confirm-action').textContent = label;
    byId('confirm-details').replaceChildren(...(details ? [details] : []));
    return new Promise(resolve => {
        dialog.addEventListener('close', () => resolve(dialog.returnValue === 'yes'), { once: true });
        showModal('confirm-modal');
    });
}

export function initDialogs() {
    byId('confirm-action').onclick = () => byId('confirm-modal').close('yes');
    for (const dialog of document.querySelectorAll('dialog')) {
        dialog.addEventListener('close', () => dialog.querySelector('.notices')?.remove());
        dialog.querySelectorAll('[data-close]').forEach(btn => btn.onclick = () => dialog.close());
    }
}

export function formatTime(value) {
    if (!value) return '—';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString('zh-CN', { hour12: false });
}
