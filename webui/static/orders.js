import { api, query, latestRequest } from './api.js';
import { byId, value, element, button, table, onClick, bindActions, notify, report, confirmAction } from './ui.js';
import { getAccount } from './accounts.js';
import { createChoices } from './choices.js';

function initSearch() {
    const events = latestRequest();
    const detail = latestRequest();
    const account = () => value('ticket-env-select');
    const list = byId('event-list');
    const card = byId('ticket-info-card');
    const tickets = byId('ticket-list');

    function reset() {
        events.cancel();
        detail.cancel();
        card.hidden = true;
        list.replaceChildren();
    }
    byId('ticket-env-select').onchange = reset;
    byId('search-city').onchange = reset;
    byId('search-keyword').oninput = reset;
    byId('search-keyword').onkeydown = event => {
        if (event.key === 'Enter' && !event.isComposing) document.querySelector('[data-action="searchEvents"]').click();
    };

    function inspect(id) {
        if (!account()) throw new Error('请先选择账号');
        card.hidden = false;
        tickets.textContent = '正在查询票种…';
        return detail.run(signal => query('ticket/event_detail', { event_id: id, env_file: account() }, signal), data => {
            if (!Array.isArray(data?.tickets)) throw new Error('票种数据格式异常，请稍后重试。');
            if (!data.tickets.length) { tickets.textContent = '暂无票种'; return; }
            tickets.replaceChildren(table(['ID', '票种', '场次', '价格', '余票', '限购', '实名'],
                data.tickets.map(t => [t.id, t.name, t.square, '¥' + (t.price / 100).toFixed(2),
                    t.remainder, t.purchase_limit, t.is_real_name ? '是' : '否'])));
        }, error => tickets.textContent = error.message);
    }
    bindActions({
        searchEvents() {
            const keyword = value('search-keyword');
            if (!keyword) throw new Error('请输入搜索关键词');
            reset();
            list.textContent = '正在搜索活动…';
            return events.run(signal => query('ticket/search', { keyword, city: value('search-city'), env_file: account() }, signal),
                data => {
                    if (!Array.isArray(data)) throw new Error('活动数据格式异常，请稍后重试。');
                    if (!data.length) { list.textContent = '没有匹配的活动，请尝试其他关键词。'; return; }
                    list.replaceChildren(table(['ID', '活动名称', '地点', '时间', '操作'], data.map(event => [
                        event.id, event.eventName || event.name, event.address, event.eventTime,
                        button('查看票种', () => inspect(event.id), 'primary'),
                    ])));
                }, error => list.textContent = error.message);
        },
    });
    api('ticket/cities').then(cities => {
        for (const city of cities) byId('search-city').add(new Option(city.name, city.code));
    }).catch(report);
}

export function initOrders() {
    initSearch();
    const output = byId('order-result');
    const submit = byId('order-submit');
    const preview = byId('order-preview');
    const request = latestRequest();
    let pending;
    let timer;
    let submitting = false;

    function invalidate() {
        request.cancel();
        clearTimeout(timer);
        pending = null;
        submit.hidden = true;
        if (!submitting) output.textContent = '选择票种和购买人后，点击「模拟下单」核对信息。';
    }
    const choices = createChoices('order', invalidate);
    byId('order-use-proxy').onchange = invalidate;
    document.querySelectorAll('[name="order-mode"]').forEach(input => input.onchange = invalidate);
    for (const action of ['all', 'none']) {
        byId('order-buyers-' + action).onclick = () => {
            for (const input of byId('order-purchaser-list').querySelectorAll('input')) {
                if (input.checked !== (action === 'all')) input.click();
            }
        };
    }

    function payload() {
        const { ticket, ids } = choices.read();
        if (!value('order-event-id')) throw new Error('请输入活动 ID');
        return {
            env_file: value('order-env-select'), event_id: value('order-event-id'),
            ticket_id: String(ticket.id), purchaser_ids: ids.join(','), count: ids.length,
            order_mode: document.querySelector('[name="order-mode"]:checked').value,
            use_proxy: byId('order-use-proxy').checked,
        };
    }

    onClick(preview, () => {
        if (submitting) return;
        invalidate();
        const body = payload();
        const { ticket, names } = choices.read();
        const summary = [
            `账号　${getAccount(body.env_file).name}（${body.env_file}）`,
            `活动　#${body.event_id}`,
            `票种　${ticket.name} ${ticket.square || ''}（#${ticket.id}）`,
            `购买人　${names.join('、')}`,
            `数量　${body.count} 人 · ${body.order_mode === 'combined' ? '合并下单' : '分离下单'}`,
            `票面合计　¥${(ticket.price * body.count / 100).toFixed(2)}（以平台为准）`,
        ].join('\n');
        output.textContent = '正在本地校验…';
        return request.run(signal => api('order/test', body, signal), data => {
            if (data.status !== 'simulated' || !data.confirmation_token) {
                output.textContent = '未获得有效的模拟结果，请检查本地服务版本。';
                return;
            }
            pending = { body, summary, token: data.confirmation_token };
            submit.hidden = false;
            output.replaceChildren(element('p', '模拟完成，尚未提交订单。', 'alert alert-success'),
                element('p', summary), element('p', `预览有效期 ${data.expires_in} 秒。真实提交可能占用购买资格。`, 'hint'));
            timer = setTimeout(() => {
                invalidate();
                output.textContent = '预览已过期，请重新模拟。';
            }, data.expires_in * 1000);
        }, error => output.textContent = error.message);
    });

    onClick(submit, async () => {
        const order = pending;
        if (!order || submitting) return;
        if (!await confirmAction('确认提交真实订单', order.summary + '\n\n将向平台提交真实订单，可能占用购买资格。请先确认没有重复订单。', '确认真实下单')) return;
        if (order !== pending || JSON.stringify(payload()) !== JSON.stringify(order.body)) {
            invalidate();
            throw new Error('预览已过期或选择已改变，请重新模拟。');
        }
        submitting = true;
        invalidate();
        preview.disabled = true;
        output.textContent = '正在提交，请勿重复操作…';
        try {
            const data = await api('order/submit', { ...order.body, confirmation_token: order.token, confirmed: true });
            const labels = { success: '已提交', partial_success: '部分成功', needs_review: '请核对订单', error: '提交失败' };
            output.replaceChildren(element('p', `${labels[data.status] || '状态未知'} · 已完成 ${data.completed_count}/${data.target_count}`,
                'alert alert-' + (data.status === 'success' ? 'success' : 'warning')), element('p', order.summary));
            if (data.message) output.append(element('p', data.message));
            for (const result of data.results || []) {
                if (result.message) output.append(element('p', result.message, 'hint'));
            }
            output.append(element('p', '请到官方 App 核对订单和付款状态。'));
            if (data.login_expired) {
                notify(`已完成 ${data.completed_count}/${data.target_count}，请先在官方 App 核对订单再登录。`, 'warning', '登录已过期');
                document.dispatchEvent(new Event('session-change'));
            }
        } catch (error) {
            output.textContent = error.message + '\n提交结果可能未同步，请在官方 App 核对后再操作。';
        } finally {
            submitting = false;
            preview.disabled = false;
        }
    });

    bindActions({
        loadOrderTickets: choices.loadTickets,
        loadOrderPurchasers: choices.loadBuyers,
        async testProxyLatency() {
            const data = await api('order/test_proxy_latency', {});
            notify(`HTTP ${data.status_code} · ${data.latency_ms} ms\n${data.message || ''}`,
                data.status_code === 200 ? 'success' : 'warning', '代理延迟');
        },
    });
}
