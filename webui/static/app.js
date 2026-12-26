import { byId, initDialogs } from './ui.js';
import { initAccounts, loadEnvList } from './accounts.js';
import { initOrders } from './orders.js';
import { initTasks } from './task_board.js';
import { initLogs } from './logs.js';
import { initProcesses, loadProcessList } from './processes.js';

function initNavigation() {
    const tabs = [...document.querySelectorAll('.nav-tab')];
    const nav = document.querySelector('.nav-tabs');
    nav.setAttribute('role', 'tablist');
    const layout = matchMedia('(max-width: 1100px)');
    function orientation() { nav.setAttribute('aria-orientation', layout.matches ? 'horizontal' : 'vertical'); }
    layout.addEventListener('change', orientation);
    orientation();
    function activate(selected) {
        for (const tab of tabs) {
            const active = tab === selected;
            tab.classList.toggle('active', active);
            tab.tabIndex = active ? 0 : -1;
            tab.setAttribute('aria-selected', active);
            byId(tab.dataset.section + '-section').classList.toggle('active', active);
        }
    }
    tabs.forEach((tab, index) => {
        const id = tab.dataset.section;
        const panel = byId(id + '-section');
        tab.id = id + '-tab';
        tab.setAttribute('role', 'tab');
        tab.setAttribute('aria-controls', panel.id);
        panel.setAttribute('role', 'tabpanel');
        panel.setAttribute('aria-labelledby', tab.id);
        tab.onclick = () => {
            activate(tab);
            if (id === 'env') loadEnvList();
            if (id === 'process') loadProcessList();
        };
        tab.onkeydown = event => {
            const keys = { ArrowRight: index + 1, ArrowDown: index + 1, ArrowLeft: index - 1, ArrowUp: index - 1,
                Home: 0, End: tabs.length - 1 };
            if (!(event.key in keys)) return;
            event.preventDefault();
            const next = tabs[(keys[event.key] + tabs.length) % tabs.length];
            next.focus();
            next.click();
        };
    });
    activate(tabs[0]);
}

initDialogs();
initNavigation();
initLogs();
initOrders();
initTasks();
initProcesses();
initAccounts();
