const assert = require('node:assert/strict');
const { mkdir } = require('node:fs/promises');
const path = require('node:path');
const { chromium } = require('playwright');
const { rpc, call, waitForServer, view } = require('./verify_customer_quote.cjs');

const db = process.env.NODO_CUSTOMER_BROWSER_DB;
const origin = process.env.NODO_CUSTOMER_BROWSER_URL;
const output = path.resolve(__dirname, '../../docs/验收/客户成交指标');
const cancelled = process.argv.includes('--cancelled');

function metric(row, key) {
    return row.locator(`button[data-sales-metric="${key}"]`);
}

function rowLink(order) {
    return `/odoo/sales/${order.id}`;
}

async function capture(page, name) {
    await page.screenshot({ path: path.join(output, name), animations: 'disabled' });
}

async function closeDialog(dialog) {
    await dialog.getByRole('button', { name: '关闭', exact: true }).last().click();
    await dialog.waitFor({ state: 'hidden' });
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
        const session = await rpc(context, '/web/session/authenticate', {
            db, login: 'customer-metrics@nodo.test', password: process.env.NODO_CUSTOMER_BROWSER_PASSWORD,
        });
        assert.equal(session.db, db);
        const documents = await call(context, 'sale.order', 'search_read', [
            [['client_order_ref', 'in', ['AE-202 跨年确认', 'AE-202 客户确认待签', '杉汀上年确认', '杉汀当年确认']]],
            ['client_order_ref', 'state', 'date_order', 'amount_untaxed', 'amount_total', 'nodo_agreement_id'],
        ]);
        const crossYear = documents.find(order => order.client_order_ref === 'AE-202 跨年确认');
        const pending = documents.find(order => order.client_order_ref === 'AE-202 客户确认待签');
        const older = documents.find(order => order.client_order_ref === '杉汀上年确认');
        const recent = documents.find(order => order.client_order_ref === '杉汀当年确认');
        assert.deepEqual([crossYear.amount_untaxed, crossYear.amount_total], [800, 1000]);
        assert.equal(recent.state, cancelled ? 'cancel' : 'sale');
        const companyYear = Number(crossYear.date_order.slice(0, 4)) + 1;

        page = await context.newPage();
        page.on('pageerror', error => pageErrors.push(error.stack || error.message));
        page.setDefaultTimeout(18000);
        await view(page, 'customer-sales-report', '.o_nodo_customer_sales_list');
        await page.waitForFunction(() => {
            const toolbar = document.querySelector('.o_nodo_customer_overview');
            return toolbar && getComputedStyle(toolbar).display === 'flex';
        });
        const collapsedSidebar = page.getByRole('button', { name: '展开应用侧栏', exact: true });
        if (await collapsedSidebar.isVisible()) await collapsedSidebar.click();
        const directory = page.locator('.o_nodo_customer_sales_list');
        const first = directory.getByRole('row').filter({ hasText: 'CY-0212' });
        const sameName = directory.getByRole('row').filter({ hasText: 'CY-0213' });
        const filter = (name) => page.locator(`button[data-customer-filter="${name}"]`);
        const resultCount = page.locator('.o_nodo_customer_filter_result [role="status"]');
        const total = page.locator('[data-sales-summary="total"]');
        const clear = page.getByRole('button', { name: '清空筛选', exact: true });
        await directory.getByRole('columnheader', { name: /签约率/ }).waitFor();
        for (const [row, department, owner] of [[first, '商务部', '销售一组'], [sameName, '项目部', '销售二组']]) {
            for (const label of ['澄屿成套设备有限公司', department, owner]) {
                await row.getByText(label, { exact: true }).waitFor();
            }
        }
        await metric(first, 'activity').getByText('1 单 / 3 份').waitFor();
        await metric(first, 'signing').getByText('33.3%', { exact: true }).waitFor();
        await metric(first, 'signing').getByText('1 / 3 份已签', { exact: true }).waitFor();
        await metric(sameName, 'signing').getByText('100%', { exact: true }).waitFor();
        for (const key of ['total', 'year']) await metric(first, key).getByText(/[¥￥]1,000\.00/).waitFor();
        assert.equal(await first.locator('.o_nodo_customer_last_deal').getAttribute('href'), rowLink(crossYear));
        await first.getByText(`${companyYear}-01-01`, { exact: true }).waitFor();

        if (cancelled) {
            await metric(sameName, 'total').getByText(/[¥￥]2,500\.00/).waitFor();
            await metric(sameName, 'year').getByText(/[¥￥]0\.00/).waitFor();
            await metric(sameName, 'activity').getByText('1 单 / 2 份').waitFor();
            assert.equal(await sameName.locator('.o_nodo_customer_last_deal').getAttribute('href'), rowLink(older));
            await sameName.getByText(`${companyYear - 1}-12-31`, { exact: true }).waitFor();
            await page.locator('[data-sales-summary="total"]').getByText(/[¥￥]3,500\.00/).waitFor();
            await capture(page, '04-取消订单后重算.png');
            console.log('撤单验收通过。杉汀减少 500 元成交额及一张订单，最近成交回到上年，两份签约均有合同依据。');
        } else {
            await metric(sameName, 'total').getByText(/[¥￥]3,000\.00/).waitFor();
            await metric(sameName, 'year').getByText(/[¥￥]500\.00/).waitFor();
            await metric(sameName, 'activity').getByText('2 单 / 2 份').waitFor();
            assert.equal(await sameName.locator('.o_nodo_customer_last_deal').getAttribute('href'), rowLink(recent));
            await page.locator('[data-sales-summary="total"]').getByText(/[¥￥]4,000\.00/).waitFor();
            await page.locator('[data-sales-summary="year"]').getByText(/[¥￥]1,500\.00/).waitFor();
            await capture(page, '01-客户成交指标.png');

            const dialog = page.getByRole('dialog');
            await metric(first, 'signing').click();
            await dialog.getByRole('heading', { name: '签约率明细' }).waitFor();
            const resultRows = dialog.locator('tbody tr');
            assert.equal(await resultRows.count(), 3);
            const signedRow = resultRows.filter({ hasText: 'AE-202 跨年确认' });
            for (const label of ['V2', '已签约', crossYear.nodo_agreement_id[1], `${companyYear}-01-01`]) {
                await signedRow.getByText(label, { exact: true }).waitFor();
            }
            await resultRows.filter({ hasText: 'AE-202 客户确认待签' })
                .getByText('客户已确认 · 待签约', { exact: true }).waitFor();
            await resultRows.filter({ hasText: 'AE-202 失标归档' }).getByText('失标', { exact: true }).waitFor();
            await capture(page, '02-签约率及原报价.png');
            const sourceLink = signedRow.locator(`a[href="${rowLink(crossYear)}"]`);
            const [original] = await Promise.all([context.waitForEvent('page'), sourceLink.click()]);
            await original.locator('.o_nodo_quote_customer_header').waitFor();
            assert.equal(new URL(original.url()).pathname, rowLink(crossYear));
            await original.getByRole('button', { name: '查看合同', exact: true }).click();
            await original.locator('[name="signed_file"]').waitFor();
            await original.close();
            await closeDialog(dialog);

            await metric(first, 'activity').click();
            await dialog.getByRole('button', { name: '报价 3', exact: true }).click();
            await dialog.getByText('AE-202 客户确认待签', { exact: true }).waitFor();
            assert.equal(await dialog.locator('tbody tr').count(), 3);
            assert.equal(await dialog.locator(`a[href="${rowLink(crossYear)}"]`).count(), 1);
            await closeDialog(dialog);

            await metric(first, 'year').click();
            await dialog.getByText(`${companyYear}-01-01`, { exact: true }).waitFor();
            assert.equal(await dialog.locator('tbody tr').count(), 1);
            const orderLink = dialog.locator(`a[href="${rowLink(crossYear)}"]`);
            await orderLink.waitFor();
            await capture(page, '03-跨年成交核对.png');
            await closeDialog(dialog);

            await filter('all').getByText('2', { exact: true }).waitFor();
            await filter('following').getByText('1', { exact: true }).waitFor();
            await filter('cooperating').getByText('1', { exact: true }).waitFor();
            const keyCustomers = filter('key_customers');
            await keyCustomers.getByText('1', { exact: true }).waitFor();
            await keyCustomers.click();
            await sameName.waitFor({ state: 'detached' });
            await filter('cooperating').click();
            await page.locator('button[data-customer-filter="cooperating"][aria-pressed="true"]').waitFor();
            assert.equal(await keyCustomers.getAttribute('aria-pressed'), 'true');
            await resultCount.getByText('符合 1 家', { exact: true }).waitFor();
            assert.match(await resultCount.innerText(), /共 2 家/);
            await total.getByText(/[¥￥]1,000\.00/).waitFor();
            await capture(page, '05-重点客户与合作中.png');
            await total.click();
            await dialog.getByText('筛选结果', { exact: true }).waitFor();
            assert.equal(await dialog.locator('tbody tr').count(), 1);
            assert.equal(await dialog.locator(`a[href="${rowLink(crossYear)}"]`).count(), 1);
            await closeDialog(dialog);

            await filter('following').click();
            await resultCount.getByText('符合 0 家', { exact: true }).waitFor();
            assert.equal(await keyCustomers.getAttribute('aria-pressed'), 'true');
            await filter('all').click();
            await first.waitFor();
            await clear.click();
            await sameName.waitFor();

            const moreButton = page.getByRole('button', { name: /更多筛选/ });
            const more = page.locator('.o_nodo_customer_filters_panel');
            await moreButton.click();
            await more.getByRole('heading', { name: '更多筛选' }).waitFor();
            await more.getByLabel('省份', { exact: true }).selectOption({ label: '江苏省' });
            await first.waitFor({ state: 'detached' });
            await total.getByText(/[¥￥]3,000\.00/).waitFor();
            await more.getByLabel('城市', { exact: true }).selectOption({ label: '杉汀' });
            await more.getByLabel('负责人', { exact: true }).selectOption({ label: '销售二组' });
            await sameName.waitFor();
            await more.getByRole('button', { name: '完成', exact: true }).click();
            await more.waitFor({ state: 'hidden' });
            await clear.click();
            await first.waitFor();

            await moreButton.click();
            await more.getByRole('button', { name: '有待签合同', exact: true }).click();
            await sameName.waitFor({ state: 'detached' });
            await resultCount.getByText('符合 1 家', { exact: true }).waitFor();
            assert.match(await resultCount.innerText(), /共 2 家/);
            await total.getByText(/[¥￥]1,000\.00/).waitFor();
            await capture(page, '06-更多筛选待签合同.png');
            await more.getByRole('button', { name: '完成', exact: true }).click();
            await more.waitFor({ state: 'hidden' });
            await total.click();
            await dialog.getByText('筛选结果', { exact: true }).waitFor();
            const filteredRows = dialog.locator('tbody tr');
            assert.equal(await filteredRows.count(), 1);
            await filteredRows.getByText('CY-0212', { exact: true }).waitFor();
            await filteredRows.locator(`a[href="${rowLink(crossYear)}"]`).waitFor();
            await capture(page, '07-筛选成交合计原单.png');
            await closeDialog(dialog);

            await metric(first, 'signing').click();
            const pendingRow = dialog.locator('tbody tr').filter({ hasText: 'AE-202 客户确认待签' });
            await pendingRow.getByText('客户已确认 · 待签约', { exact: true }).waitFor();
            await capture(page, '08-待签合同对应报价.png');
            const [pendingOriginal] = await Promise.all([
                context.waitForEvent('page'), pendingRow.locator(`a[href="${rowLink(pending)}"]`).click(),
            ]);
            await pendingOriginal.locator('.o_nodo_quote_customer_header').waitFor();
            assert.equal(new URL(pendingOriginal.url()).pathname, rowLink(pending));
            await pendingOriginal.getByRole('button', { name: '查看合同', exact: true }).click();
            await pendingOriginal.getByText(pending.nodo_agreement_id[1], { exact: true }).first().waitFor();
            await pendingOriginal.close();
            await closeDialog(dialog);
            await clear.click();
            await sameName.waitFor();
            await total.getByText(/[¥￥]4,000\.00/).waitFor();
            const sortTotal = directory.getByRole('columnheader', { name: /累计成交/ });
            await sortTotal.click();
            await sortTotal.locator('[data-icon="arrow_upward"]').waitFor();
            await sortTotal.click();
            await directory.locator('tbody .o_data_row').first().getByText(/CY-0213/).waitFor();
            await page.reload();
            await page.locator('[data-sales-summary="year"]').getByText(/[¥￥]1,500\.00/).waitFor();
            console.log('客户筛选验收通过。同名公司各自统计，叠加条件和待签合同均命中 CY-0212，1 家 / 2 家、成交 1,000 元，可查待签原报价和成交订单。');
        }
        assert.deepEqual(pageErrors, []);
    } catch (error) {
        if (page) {
            const state = await page.locator('body').ariaSnapshot({ timeout: 1500 }).catch(() => '');
            console.error(new URL(page.url()).pathname, state.slice(0, 5000));
            const details = await page.locator('.o_error_detail pre').allTextContents().catch(() => []);
            for (const message of [...pageErrors, ...details]) console.error(message.slice(0, 3000));
        }
        throw error;
    } finally {
        await browser.close();
    }
}

verify().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
