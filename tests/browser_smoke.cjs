// Run from the repository root with playwright and an installed Chromium browser.
const { chromium } = require('playwright');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const readline = require('node:readline');

async function main() {
    const proc = spawn(process.env.PYTHON || 'python', ['-B', 'tests/ui_fixture.py'],
        { windowsHide: true, stdio: ['ignore', 'pipe', 'inherit'] });
    const lines = readline.createInterface({ input: proc.stdout });
    let browser, url;
    try {
        [url] = await Promise.race([once(lines, 'line'), once(proc, 'exit').then(() => {
            throw new Error('Fixture failed');
        })]);
        assert.match(url, /^http:\/\/127\.0\.0\.1:\d+$/);
        browser = await chromium.launch({headless: true, executablePath: process.env.CHROME_BIN});
        const page = await browser.newPage({viewport: {width: 1440, height: 920}});
        page.setDefaultTimeout(6000);
        const errors = [], sent = [];
        page.on('pageerror', e => errors.push(String(e)));
        page.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()); });
        await page.route('**/*', route => {
            const request = route.request(), uri = new URL(request.url());
            if (uri.origin !== url) { errors.push(uri.origin); return route.abort(); }
            sent.push(uri.pathname);
            if (uri.pathname === '/api/process/event_tickets') return route.fulfill({json: {
                success: true, data: {tickets: [{id: 12, name: "D'Art <演示>", price: 5000, remainder: 12}]}
            }});
            if (uri.pathname === '/api/order/purchasers') return route.fulfill({json: {
                success: true, data: {purchasers: [{id: 3, realname: '测试人', idcard: '****0123'}]}
            }});
            if (uri.pathname === '/api/order/submit' || uri.pathname === '/api/task/start') return route.abort();
            return route.continue();
        });
        await page.goto(url, {waitUntil:'domcontentloaded'});
        await page.waitForFunction(() => document.querySelector('#current-account-select').value);
        assert.equal(await page.evaluate(() => typeof window.anime?.animate), 'function');
        await page.selectOption('#current-account-select', 'environment_b.json');
        for (const id of ['order', 'ticket']) {
            assert.equal(await page.inputValue('#' + id + '-env-select'), 'environment_b.json');
        }
        await page.click('#order-tab');
        await page.fill('#order-event-id', '123');
        await page.click('[data-action="loadOrderTickets"]');
        await page.check('#order-ticket-list input');
        await page.click('[data-action="loadOrderPurchasers"]');
        await page.check('#order-purchaser-list input');
        await page.click('#order-preview');
        await page.waitForSelector('#order-submit');
        await page.click('#order-submit');
        await page.waitForSelector('#confirm-modal[open]');
        await page.keyboard.press('Escape');
        await page.waitForSelector('#confirm-modal', {state:'hidden'});
        await page.selectOption('#current-account-select', 'environment_a.json');
        assert.equal(await page.inputValue('#order-count'), '0');
        assert.equal(await page.isVisible('#order-submit'), false);
        assert.equal(sent.includes('/api/order/submit'), false);
        await page.click('#task-tab');
        await page.waitForSelector('#task-rows .task-check');
        await page.waitForFunction(() => document.querySelector('#task-connection').textContent === '实时更新');
        await page.locator('.task-check').first().check();
        await page.fill('#task-search', '无匹配');
        assert.equal(await page.locator('#task-rows tr:visible').count(), 0);
        await page.fill('#task-search', '');
        assert.equal(await page.locator('#task-rows input:checked').count(), 1);
        for (const width of [1440, 1180, 768, 390, 320]) {
            await page.setViewportSize({width, height:880});
            const clippedTabs = await page.locator('.nav-tabs').evaluate(nav => {
                const bounds = nav.getBoundingClientRect();
                return [...nav.querySelectorAll('.nav-tab')].filter(tab => {
                    const rect = tab.getBoundingClientRect();
                    return rect.left < bounds.left - 1 || rect.right > bounds.right + 1 ||
                        tab.scrollWidth > tab.clientWidth + 1;
                }).map(tab => tab.textContent);
            });
            assert.deepEqual(clippedTabs, [], 'Navigation clipped at ' + width);
            for (const tab of ['task', 'process', 'env', 'ticket', 'order']) {
                await page.click('#'+tab+'-tab');
                const overflow = await page.evaluate(() => document.documentElement.scrollWidth-innerWidth);
                assert.ok(overflow <= 1, tab + ' overflow ' + overflow);
                if (tab === 'task' && width !== 1440) {
                    const widths = await page.locator('#task-rows tr').first().evaluate(row => {
                        const card = row.getBoundingClientRect().width;
                        return [...row.cells].slice(1).map(cell => cell.getBoundingClientRect().width / card);
                    });
                    assert.ok(widths[0] > .65 && widths.slice(1).every(w => w > .85),
                        'Compressed task card at ' + width + ': ' + widths.join(', '));
                }
                if (process.env.SHOTS && tab === 'task') {
                    fs.mkdirSync(process.env.SHOTS, {recursive:true});
                    await page.screenshot({path:process.env.SHOTS+'/tasks-'+width+'.png',fullPage:true});
                }
            }
        }
        assert.deepEqual(errors, []);
        console.log('Desktop/mobile, SSE, account switching, preview, cancellation and selection passed');
    } finally {
        if (browser) await browser.close();
        if (url) await fetch(url + '/api/shutdown', {method:'POST',headers:{'X-Launcher-Key':'fixture'}}).catch(()=>proc.kill());
        else proc.kill();
    }
}
main().catch(error => {console.error(error); process.exitCode = 1;});
