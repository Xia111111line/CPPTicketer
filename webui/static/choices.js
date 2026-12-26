import { api, query, latestRequest } from './api.js';
import { byId, value, element } from './ui.js';

export function ticketText(ticket) {
    const square = ticket.square ? ' · ' + ticket.square : '';
    return `${ticket.name || '票种'}${square} · ¥${(Number(ticket.price || 0) / 100).toFixed(2)} · 余票 ${ticket.remainder ?? '—'} · #${ticket.id}`;
}

// Each form owns its selections. Neither hidden inputs nor previously rendered DOM
// can carry a buyer or a ticket into a different account or event.
export function createChoices(prefix, onChange) {
    const field = suffix => byId(prefix + '-' + suffix);
    const account = () => value(prefix + '-env-select');
    const eventId = () => value(prefix + '-event-id');
    const tickets = latestRequest();
    const buyers = latestRequest();
    let selectedTicket;
    let selectedBuyers = new Map();
    let scope;
    let ticketEvent;

    function update() {
        field('count').value = selectedBuyers.size;
        const counter = prefix === 'task' ? field('purchaser-selected') : field('selected-info');
        counter.textContent = `已选 ${selectedBuyers.size} 人`;
        if (prefix === 'task') {
            field('ticket-selected').textContent = selectedTicket
                ? `已选 ${selectedTicket.name || ''}（#${selectedTicket.id}）` : '';
        }
        onChange(selectedTicket);
    }

    function clearTicket() {
        tickets.cancel();
        selectedTicket = null;
        ticketEvent = eventId();
        field('ticket-list').textContent = '输入活动 ID 后查询票种';
        update();
    }

    function reset(original) {
        buyers.cancel();
        scope = account();
        selectedBuyers = new Map();
        clearTicket();
        field('purchaser-list').textContent = '请选择账号并加载购买人';
        if (original && original.env_file === scope) {
            selectedTicket = { id: original.ticket_id, name: original.ticket_name };
            field('ticket-list').textContent = '已保留原票种，可重新查询并选择。';
            for (const id of original.purchaser_ids || []) selectedBuyers.set(String(id), '原购买人');
            field('purchaser-list').textContent = '已保留原购买人，点击「加载购买人」可重新确认。';
            update();
        }
    }

    function option(kind, key, label, checked, change) {
        const row = element('label', null, 'checkbox-row');
        const input = element('input');
        input.type = kind;
        input.value = key;
        input.name = prefix + '-' + kind;
        input.checked = checked;
        input.onchange = () => change(input.checked);
        row.append(input, element('span', label));
        return row;
    }

    function loadTickets() {
        if (!account() || !eventId()) throw new Error('请先选择账号并输入活动 ID');
        clearTicket();
        const list = field('ticket-list');
        list.textContent = '正在查询票种…';
        return tickets.run(signal => query('process/event_tickets', { env_file: account(), event_id: eventId() }, signal),
            data => {
                list.textContent = data.tickets.length ? '' : '该活动暂无票种';
                for (const ticket of data.tickets) {
                    list.append(option('radio', ticket.id, ticketText(ticket), false, () => {
                        selectedTicket = ticket;
                        update();
                    }));
                }
            }, error => list.textContent = error.message);
    }

    function loadBuyers() {
        if (!account()) throw new Error('请先选择账号');
        const previous = new Set(selectedBuyers.keys());
        selectedBuyers.clear();
        update();
        const list = field('purchaser-list');
        list.textContent = '正在加载购买人…';
        return buyers.run(signal => prefix === 'task'
            ? query('process/purchasers', { env_file: account() }, signal)
            : api('order/purchasers', { env_file: account() }, signal), data => {
            list.textContent = data.purchasers.length ? '' : '暂无购买人，请先在官方 App 中添加。';
            for (const buyer of data.purchasers) {
                const id = String(buyer.id);
                const name = [buyer.realname || '购买人', buyer.idcard].filter(Boolean).join(' · ');
                const checked = previous.has(id);
                if (checked) selectedBuyers.set(id, name);
                list.append(option('checkbox', id, name, checked, selected => {
                    if (selected) selectedBuyers.set(id, name);
                    else selectedBuyers.delete(id);
                    update();
                }));
            }
            update();
        }, error => list.textContent = error.message);
    }

    function read() {
        if (!scope || scope !== account()) throw new Error('请重新选择账号');
        if (!selectedTicket?.id || ticketEvent !== eventId()) throw new Error('请先选择当前活动的票种');
        if (!selectedBuyers.size) throw new Error('请至少选择一位购买人');
        return { ticket: selectedTicket, ids: [...selectedBuyers.keys()], names: [...selectedBuyers.values()] };
    }

    field('env-select').addEventListener('change', () => reset());
    field('event-id').addEventListener('input', () => reset());
    return { reset, read, loadTickets, loadBuyers };
}
