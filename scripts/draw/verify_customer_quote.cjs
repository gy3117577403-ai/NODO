const assert = require('node:assert/strict');
const { mkdir } = require('node:fs/promises');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const { chromium } = require('playwright');

const origin = process.env.NODO_CUSTOMER_BROWSER_URL;
const db = process.env.NODO_CUSTOMER_BROWSER_DB;
const output = path.resolve(__dirname, '../../docs/验收/客户管理与报价');
const customerName = '澄屿成套设备';
const orderReference = '配电柜送货核对';

async function rpc(context, route, params) {
    const response = await context.request.post(origin + route, { data: { jsonrpc: '2.0', method: 'call', id: 1, params } });
    const data = await response.json();
    assert.ok(!data.error, data.error?.data?.message || data.error?.message);
    return data.result;
}

function call(context, model, method, args, kwargs = {}) {
    return rpc(context, `/web/dataset/call_kw/${model}/${method}`, { model, method, args, kwargs });
}

async function waitForServer(context) {
    for (let attempt = 0; attempt < 25; attempt++) {
        const health = await context.request.get(`${origin}/web/health`, { timeout: 1000 }).catch(() => null);
        if (health?.ok()) return;
        await delay(800);
    }
    throw Error('隔离客户验收服务未就绪。');
}

function quoteField(page, name) {
    return page.locator(`.o_nodo_quote_customer_header [name="${name}"] input:visible`);
}

async function waitForValue(page, name, value) {
    const input = quoteField(page, name);
    await input.waitFor();
    await page.waitForFunction(({ name, value }) => [...document.querySelectorAll(`.o_nodo_quote_customer_header [name="${name}"] input`)]
        .some(input => input.getClientRects().length && input.value.includes(value)), { name, value });
}

async function selectDetail(page, field, name) {
    await quoteField(page, field).fill(name);
    await page.locator('.o-autocomplete--dropdown-menu:visible').getByRole('option', { name: new RegExp(name) }).click();
    await waitForValue(page, field, name);
}

async function view(page, action, selector) {
    const response = await page.goto(`${origin}/odoo/${action}`);
    assert.equal(response.status(), 200);
    await page.locator(selector).first().waitFor();
}

async function screenshot(page, name) {
    await page.screenshot({ path: path.join(output, name), animations: 'disabled' });
}

async function verify() {
    assert.match(db, /^nodo_test_\d{14}$/);
    assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
    await mkdir(output, { recursive: true });
    const browser = await chromium.launch({ channel: 'chrome', headless: true });
    let page;
    const pageErrors = [];
    try {
        const context = await browser.newContext({ viewport: { width: 1655, height: 881 }, locale: 'zh-CN', timezoneId: 'Asia/Shanghai' });
        await waitForServer(context);
        const authentication = await rpc(context, '/web/session/authenticate', {
            db, login: 'customer-sales@nodo.test', password: process.env.NODO_CUSTOMER_BROWSER_PASSWORD,
        });
        assert.equal(authentication.db, db);
        const [customer, homonym] = await call(context, 'res.partner', 'search_read', [
            [['ref', 'in', ['CY-0212', 'CY-0213']]], ['ref', 'user_id'],
        ], { order: 'ref' });

        page = await context.newPage();
        page.on('pageerror', error => pageErrors.push(error.stack || error.message));
        page.setDefaultTimeout(25000);
        await view(page, 'sales', '.o_list_view');
        await page.getByRole('button', { name: '展开应用侧栏', exact: true }).click();
        await page.getByRole('button', { name: '客户关系管理', exact: true }).click();
        await page.locator('.o_menu_sections').getByText('客户管理', { exact: true }).click();
        const directory = page.locator('.o_nodo_customer_list');
        const customerRow = directory.getByRole('row').filter({ hasText: 'CY-0212' });
        const homonymRow = directory.getByRole('row').filter({ hasText: 'CY-0213' });
        await customerRow.getByText('顾航', { exact: true }).waitFor();
        await homonymRow.waitFor();
        assert.equal(await directory.getByText('NODO', { exact: true }).count(), 0);
        await page.getByRole('button', { name: '新建客户', exact: true }).waitFor();
        const pending = page.getByRole('button', { name: '待跟进', exact: true });
        await pending.click();
        await homonymRow.waitFor({ state: 'detached' });
        assert.equal(await pending.getAttribute('aria-pressed'), 'true');
        await customerRow.locator('.o_nodo_customer_followup a').waitFor();
        await pending.click();
        await homonymRow.waitFor();
        await screenshot(page, '01-客户管理.png');

        await customerRow.getByText(customerName, { exact: true }).click();
        const archive = page.locator('.o_nodo_customer_archive');
        await archive.getByRole('tab', { name: '联系人与地址', exact: true }).click();
        for (const name of ['顾航', '沈遥', '一号收货点', '二号收货点']) {
            await archive.locator('.o_field_widget[name="child_ids"]').getByText(name, { exact: true }).waitFor();
        }
        await screenshot(page, '02-客户档案.png');
        await archive.getByText('跟进记录', { exact: true }).click();
        await archive.getByText('客户要求改图', { exact: true }).waitFor();
        await archive.getByRole('tab', { name: '业务往来', exact: true }).click();
        await archive.locator('.o_nodo_archive_table tbody tr').filter({ hasText: 'V1' })
            .getByRole('button', { name: /^S\d+$/ }).click();
        const historyDialog = page.getByRole('dialog');
        await historyDialog.getByRole('link', { name: '查看原单', exact: true }).waitFor();
        await historyDialog.getByRole('button', { name: '关闭', exact: true }).last().click();
        await page.getByRole('button', { name: '新建报价', exact: true }).click();
        await waitForValue(page, 'partner_id', customerName);
        await waitForValue(page, 'nodo_quote_contact_id', '顾航');
        await waitForValue(page, 'partner_invoice_id', '开票处');
        await waitForValue(page, 'partner_shipping_id', '一号收货点');
        await view(page, 'sales/new', '.o_nodo_quote_customer_header');

        const customerInput = quoteField(page, 'partner_id');
        await customerInput.fill(customerName);
        const dropdown = page.locator('.o-autocomplete--dropdown-menu:visible');
        await dropdown.getByRole('option', { name: /CY-0212.*砚湾/ }).waitFor();
        await dropdown.getByRole('option', { name: /CY-0213.*杉汀/ }).waitFor();
        await dropdown.getByRole('option', { name: '选择客户…' }).click();
        const dialog = page.getByRole('dialog');
        const firstResult = dialog.getByRole('row').filter({ hasText: 'CY-0212' });
        const secondResult = dialog.getByRole('row').filter({ hasText: 'CY-0213' });
        await firstResult.waitFor();
        await secondResult.waitFor();
        await screenshot(page, '03-同名客户选择.png');
        await secondResult.getByText(customerName, { exact: true }).click();
        await dialog.waitFor({ state: 'hidden' });
        await waitForValue(page, 'nodo_quote_contact_id', '姚衡');
        await waitForValue(page, 'partner_shipping_id', '杉汀收货点');
        const customerLink = page.getByRole('link', { name: '查看客户档案' });
        assert.equal(await customerLink.getAttribute('href'), `/odoo/customer-management/${homonym.id}`);

        await customerInput.fill('沈遥');
        await dropdown.getByRole('option', { name: /CY-0212.*砚湾/ }).click();
        await waitForValue(page, 'nodo_quote_contact_id', '顾航');
        await waitForValue(page, 'partner_shipping_id', '一号收货点');
        await selectDetail(page, 'nodo_quote_contact_id', '沈遥');
        await selectDetail(page, 'partner_shipping_id', '二号收货点');
        await quoteField(page, 'client_order_ref').fill(orderReference);
        const draftUrl = page.url();
        const [opened] = await Promise.all([context.waitForEvent('page'), customerLink.click()]);
        await opened.locator('.o_nodo_customer_archive').waitFor();
        assert.equal(new URL(opened.url()).pathname, `/odoo/customer-management/${customer.id}`);
        assert.equal(page.url(), draftUrl);
        assert.equal(await quoteField(page, 'client_order_ref').inputValue(), orderReference);
        assert.equal(await call(context, 'sale.order', 'search_count', [[['client_order_ref', '=', orderReference]]]), 0);
        await opened.close();

        const save = page.waitForResponse(response => response.url().includes('/sale.order/web_save') && response.ok());
        await page.locator('.o_form_button_save:visible').first().click();
        const savedResponse = await (await save).json();
        assert.ok(!savedResponse.error, savedResponse.error?.data?.message);
        const [saved] = await call(context, 'sale.order', 'search_read', [
            [['client_order_ref', '=', orderReference]], ['partner_id', 'partner_invoice_id', 'partner_shipping_id', 'nodo_quote_contact_id', 'user_id'],
        ]);
        assert.equal(saved.partner_id[0], customer.id);
        assert.equal(saved.user_id[0], authentication.uid);
        await view(page, `sales/${saved.id}`, '.o_nodo_quote_customer_header');
        await waitForValue(page, 'nodo_quote_contact_id', '沈遥');
        await waitForValue(page, 'partner_invoice_id', '开票处');
        await waitForValue(page, 'partner_shipping_id', '二号收货点');
        await page.locator('.o_nodo_quote_customer_header').getByText('0571-00000022').waitFor();
        await screenshot(page, '04-报价回填.png');
        assert.deepEqual(pageErrors, []);
        console.log('客户管理浏览器验收通过。一级入口、待跟进、两个联系人和两个地址、同名客户、双向跳转以及保存重开。');
    } catch (error) {
        if (page) {
            const state = await page.locator('body').ariaSnapshot({ timeout: 1500 }).catch(() => '');
            console.error(new URL(page.url()).pathname, state.slice(0, 4300));
            const details = await page.locator('.o_error_detail pre').allTextContents().catch(() => []);
            for (const message of [...pageErrors, ...details]) console.error(message.slice(0, 3500));
        }
        throw error;
    } finally {
        await browser.close();
    }
}

if (require.main === module) {
    verify().catch(error => {
        console.error(error);
        process.exitCode = 1;
    });
}

module.exports = { rpc, call, waitForServer, view };
