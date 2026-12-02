const assert = require('node:assert/strict');
const { mkdir, readFile } = require('node:fs/promises');
const path = require('node:path');
const { chromium } = require('playwright');
const { rpc, call, waitForServer, view } = require('./verify_customer_quote.cjs');

const db = process.env.NODO_CUSTOMER_BROWSER_DB;
const origin = process.env.NODO_CUSTOMER_BROWSER_URL;
const output = path.resolve(__dirname, '../../docs/验收/客户档案与业务往来');
const companyName = '澄屿成套设备有限公司';

async function capture(page, file) {
    await page.screenshot({ path: path.join(output, file), animations: 'disabled' });
}

async function checkArchiveTableLayout(archive, field) {
    const renderer = archive.locator(`[name="${field}"] .o_nodo_archive_relation_list > .o_list_renderer`);
    await renderer.locator('tbody .o_data_row').first().waitFor();
    const layout = await renderer.evaluate((element) => {
        const frame = element.closest('.o_nodo_archive_relations') || element.parentElement;
        const title = frame.querySelector('h2');
        const bounds = frame.getBoundingClientRect();
        const list = element.getBoundingClientRect();
        return {
            insideFrame: list.left >= bounds.left && list.right <= bounds.right,
            belowTitle: !title || list.top >= title.getBoundingClientRect().bottom,
            listMargin: getComputedStyle(element).margin,
            headerPosition: getComputedStyle(element.querySelector('thead')).position,
            hasVisibleFiller: [...element.querySelectorAll('tbody > tr:not([class]), tfoot')]
                .some((row) => row.getClientRects().length > 0),
        };
    });
    assert.deepEqual(layout, {
        insideFrame: true, belowTitle: true, listMargin: '0px', headerPosition: 'static', hasVisibleFiller: false,
    });
}

async function verify() {
    assert.match(db, /^nodo_test_\d{14}$/);
    assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
    await mkdir(output, { recursive: true });
    const browser = await chromium.launch({ channel: 'chrome', headless: true });
    const pageErrors = [];
    const consoleErrors = [];
    let page;
    try {
        const context = await browser.newContext({
            viewport: { width: 1655, height: 881 }, locale: 'zh-CN', timezoneId: 'Asia/Shanghai', acceptDownloads: true,
        });
        await waitForServer(context);
        const session = await rpc(context, '/web/session/authenticate', {
            db, login: 'customer-metrics@nodo.test', password: process.env.NODO_CUSTOMER_BROWSER_PASSWORD,
        });
        assert.equal(session.db, db);
        const [first, second] = await call(context, 'res.partner', 'search_read', [
            [['ref', 'in', ['CY-0212', 'CY-0213']]], ['ref', 'name'],
        ], { order: 'ref' });
        const [order] = await call(context, 'sale.order', 'search_read', [
            [['client_order_ref', '=', 'AE-202 跨年确认']], ['name', 'state', 'amount_untaxed', 'amount_total', 'nodo_agreement_id'],
        ]);
        assert.equal(first.name, second.name);
        assert.deepEqual([order.state, order.amount_untaxed, order.amount_total], ['sale', 800, 1000]);

        page = await context.newPage();
        page.on('pageerror', error => pageErrors.push(error.stack || error.message));
        page.on('console', message => {
            if (message.type() === 'error') consoleErrors.push(message.text());
        });
        page.setDefaultTimeout(18000);
        await view(page, 'customer-management', '.o_nodo_customer_list');
        const expandSidebar = page.getByRole('button', { name: '展开应用侧栏', exact: true });
        if (await expandSidebar.isVisible()) await expandSidebar.click();
        const directory = page.locator('.o_nodo_customer_list');
        const firstRow = directory.getByRole('row').filter({ hasText: first.ref });
        const secondRow = directory.getByRole('row').filter({ hasText: second.ref });
        await firstRow.getByText(companyName, { exact: true }).waitFor();
        await secondRow.getByText(companyName, { exact: true }).waitFor();
        const marked = page.locator('button[data-customer-filter="key_customers"]');
        const cooperating = page.locator('button[data-customer-filter="cooperating"]');
        const count = page.locator('.o_nodo_customer_filter_result [role="status"]');
        await marked.click();
        await secondRow.waitFor({ state: 'detached' });
        await cooperating.click();
        await page.locator('button[data-customer-filter="cooperating"][aria-pressed="true"]').waitFor();
        const more = page.locator('.o_nodo_customer_filters_panel');
        await page.getByRole('button', { name: /更多筛选/ }).click();
        await more.getByRole('button', { name: '公司客户', exact: true }).click();
        await more.getByRole('button', { name: '完成', exact: true }).click();
        await more.waitFor({ state: 'hidden' });
        await count.getByText('符合 1 家', { exact: true }).waitFor();
        await Promise.all([
            page.waitForURL(`**/odoo/customer-management/${first.id}`),
            firstRow.getByText(companyName, { exact: true }).click(),
        ]);

        const archive = page.locator('.o_nodo_customer_archive');
        const business = archive.getByRole('tab', { name: '业务往来', exact: true });
        const identity = archive.locator('.o_nodo_archive_identity');
        const profile = archive.locator('.o_nodo_archive_profile');
        await archive.getByRole('heading', { name: companyName, exact: true }).waitFor();
        assert.match(await identity.innerText(), /CY-0212.*砚湾.*销售一组/s);
        await profile.getByText('商务部', { exact: true }).waitFor();
        await profile.getByText(/砚湾财务部/).waitFor();
        await profile.getByText(/砚湾收货区/).waitFor();
        const orderRow = archive.locator(`tr[data-order-id="${order.id}"]`);
        await orderRow.getByText(/[¥￥]1,000\.00/).waitFor();
        assert.equal(await archive.locator('[data-sales-metric]').count(), 0);
        assert.equal(new URL(page.url()).pathname, `/odoo/customer-management/${first.id}`);
        await capture(page, '01-客户档案首屏.png');

        await archive.getByRole('button', { name: /查看全部/ }).click();
        await archive.getByRole('searchbox', { name: '搜索业务往来' }).waitFor();
        assert.match(await business.getAttribute('class'), /active/);
        await archive.getByRole('button', { name: '报价', exact: true }).click();
        await archive.getByText('共 3 笔业务', { exact: true }).waitFor();
        assert.equal(await orderRow.count(), 1);
        await archive.getByRole('searchbox', { name: '搜索业务往来' }).fill('跨年确认');
        await archive.getByRole('button', { name: '筛选', exact: true }).click();
        await archive.getByText('共 1 笔业务', { exact: true }).waitFor();
        await archive.getByRole('button', { name: '重置', exact: true }).click();
        await archive.getByText('共 3 笔业务', { exact: true }).waitFor();
        await capture(page, '02-业务往来.png');
        await orderRow.getByRole('button', { name: order.name, exact: true }).click();
        const detail = page.getByRole('dialog');
        await detail.getByRole('heading', { name: `业务明细 · ${order.name}` }).waitFor();
        const v1 = detail.getByRole('row').filter({ has: page.getByText('V1', { exact: true }) });
        const v2 = detail.getByRole('row').filter({ has: page.getByText('V2', { exact: true }) });
        assert.equal(await v1.count(), 1);
        assert.equal(await v1.getByText('客户已确认', { exact: true }).count(), 0);
        await v2.getByText('客户已确认', { exact: true }).waitFor();
        const contract = detail.getByRole('row').filter({ hasText: order.nodo_agreement_id[1] });
        assert.match(await contract.innerText(), /V2/);
        const [proof] = await Promise.all([
            page.waitForEvent('download'), contract.getByRole('link', { name: '下载签订件', exact: true }).click(),
        ]);
        assert.equal(proof.suggestedFilename(), '签订件.pdf');
        assert.match((await readFile(await proof.path())).subarray(0, 8).toString(), /^%PDF-/);
        await detail.getByLabel('销售订单', { exact: true }).getByText(/[¥￥]1,000\.00/).waitFor();
        await capture(page, '03-V2合同与含税订单.png');

        const [agreementPage] = await Promise.all([
            context.waitForEvent('page'), contract.getByRole('link', { name: order.nodo_agreement_id[1], exact: true }).click(),
        ]);
        await agreementPage.locator('[name="source_reference"]').getByText(/V2/).first().waitFor();
        await agreementPage.close();
        const [original] = await Promise.all([
            context.waitForEvent('page'), detail.getByRole('link', { name: '查看原单', exact: true }).click(),
        ]);
        await original.locator('.o_nodo_quote_customer_header').waitFor();
        assert.equal(new URL(original.url()).pathname, `/odoo/sales/${order.id}`);
        await original.getByText(order.name, { exact: true }).first().waitFor();
        await original.close();
        await detail.getByRole('button', { name: '关闭', exact: true }).last().click();
        await detail.waitFor({ state: 'hidden' });
        await archive.getByText('共 3 笔业务', { exact: true }).waitFor();
        await archive.getByRole('tab', { name: '跟进记录', exact: true }).click();
        await checkArchiveTableLayout(archive, 'nodo_customer_feedback_ids');

        await archive.getByRole('button', { name: '返回客户列表', exact: true }).click();
        await count.getByText('符合 1 家', { exact: true }).waitFor();
        assert.match(await count.innerText(), /共 2 家/);
        assert.equal(await marked.getAttribute('aria-pressed'), 'true');
        assert.equal(await cooperating.getAttribute('aria-pressed'), 'true');
        await page.getByText('公司客户', { exact: true }).first().waitFor();
        await firstRow.waitFor();
        assert.equal(await secondRow.count(), 0);
        await capture(page, '04-返回保留筛选.png');

        await page.getByRole('button', { name: '清空筛选', exact: true }).click();
        await secondRow.getByText(companyName, { exact: true }).click();
        await profile.getByText('项目部', { exact: true }).waitFor();
        await profile.getByText(/杉汀收货区/).waitFor();
        assert.match(await identity.innerText(), /CY-0213.*杉汀.*销售二组/s);
        assert.equal(new URL(page.url()).pathname, `/odoo/customer-management/${second.id}`);
        await archive.locator('[data-sales-metric="total"]').getByText(/[¥￥]3,000\.00/).waitFor();
        await archive.getByRole('tab', { name: '联系人与地址', exact: true }).click();
        await archive.locator('.o_field_widget[name="child_ids"]').getByText('项目部', { exact: true }).waitFor();
        await checkArchiveTableLayout(archive, 'child_ids');
        await business.click();
        await archive.getByText('共 2 笔业务', { exact: true }).waitFor();
        assert.equal(await orderRow.count(), 0);
        assert.equal(await archive.getByText('杉汀当年确认', { exact: true }).count(), 1);
        await archive.getByRole('tab', { name: '概览', exact: true }).click();
        await profile.getByText('项目部', { exact: true }).waitFor();
        await capture(page, '05-同名公司独立档案.png');

        await archive.getByRole('button', { name: '编辑档案', exact: true }).click();
        const alias = archive.locator('.o_field_widget[name="nodo_customer_alias"] input');
        await alias.fill('仅校对编辑入口');
        await page.locator('.o_form_button_cancel:visible').first().click();
        await profile.getByText('澄屿配电', { exact: true }).waitFor();
        await archive.getByRole('button', { name: '新建报价', exact: true }).click();
        const customerLink = page.locator('.o_nodo_quote_customer_header').getByRole('link', { name: /查看客户档案/ });
        await customerLink.waitFor();
        assert.equal(await customerLink.getAttribute('href'), `/odoo/customer-management/${second.id}`);
        assert.deepEqual(pageErrors, []);
        console.log('客户档案浏览器验收通过。两家同名公司资料与单据独立、V1/V2 同属一笔、下载 V2 签订件、打开含税 1000 元原单、返回保留三项筛选。');
    } catch (error) {
        if (page) {
            const state = await page.locator('body').ariaSnapshot({ timeout: 2000 }).catch(() => '');
            console.error(new URL(page.url()).pathname, state.slice(0, 4800));
            const details = await page.locator('.o_error_detail pre').allTextContents().catch(() => []);
            const dialogs = await page.getByRole('dialog').allTextContents().catch(() => []);
            for (const message of dialogs) console.error(message.slice(0, 1500));
            for (const message of [...pageErrors, ...consoleErrors, ...details]) console.error(message.slice(0, 3200));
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

module.exports = { checkArchiveTableLayout };
