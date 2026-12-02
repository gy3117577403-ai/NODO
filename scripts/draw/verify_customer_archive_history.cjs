const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const { mkdir, readFile } = require('node:fs/promises');
const path = require('node:path');
const { chromium } = require('playwright');
const { rpc, call, waitForServer, view } = require('./verify_customer_quote.cjs');

const db = process.env.NODO_CUSTOMER_BROWSER_DB;
const origin = process.env.NODO_CUSTOMER_BROWSER_URL;
const output = path.resolve(__dirname, '../../docs/验收/报价版本与原图对比');
const companyName = '澄屿成套设备有限公司';
const issued = 'AE-202 跨年确认';
const missing = 'AE-202 客户确认待签';
const digest = (data) => createHash('sha256').update(data).digest('hex');

function capture(page, file) {
    return page.screenshot({ path: path.join(output, file), animations: 'disabled' });
}

async function pdfText(dialog, title) {
    const frame = dialog.frameLocator(`iframe[title="${title}"]`);
    const rendered = frame.locator('.page .canvasWrapper canvas').first();
    await rendered.waitFor();
    return rendered.evaluate(async () => {
        const pdf = globalThis.PDFViewerApplication.pdfDocument;
        const original = await pdf.getPage(1);
        const content = await original.getTextContent();
        return content.items.map(item => ({ text: item.str || '', x: item.transform?.[4] }));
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
        const [customer, homonym] = await call(context, 'res.partner', 'search_read', [
            [['ref', 'in', ['CY-0212', 'CY-0213']]], ['ref'],
        ], { order: 'ref' });
        const orders = await call(context, 'sale.order', 'search_read', [
            [['client_order_ref', 'in', [issued, missing]]], ['name', 'client_order_ref', 'amount_total', 'state'],
        ]);
        const order = orders.find(row => row.client_order_ref === issued);
        const pending = orders.find(row => row.client_order_ref === missing);
        assert.deepEqual([order.amount_total, order.state], [1000, 'sale']);
        const document = await call(context, 'res.partner', 'get_nodo_customer_archive_document', [[customer.id], order.id]);
        const [second, first] = document.versions;
        const history = await call(context, 'res.partner', 'get_nodo_customer_archive_history', [
            [customer.id], order.id, [first.id, second.id],
        ]);
        const [a0, b1] = history.versions.map(version => version.drawings[0]);
        const archiveUrl = (customerId, versionId) => `${origin}/nodo/contract/customer-archive/${customerId}/${order.id}/${versionId}`;
        const [oldBytes, newBytes] = await Promise.all([[first, a0], [second, b1]].map(async ([version, drawing]) => {
            const response = await context.request.get(`${archiveUrl(customer.id, version.id)}/drawing/${drawing.id}`);
            assert.equal(response.status(), 200);
            assert.equal(response.headers()['content-type'], 'application/pdf');
            const bytes = await response.body();
            assert.equal(digest(bytes), drawing.digest);
            return bytes;
        }));
        assert.notEqual(digest(oldBytes), digest(newBytes));
        const rejected = [
            `${archiveUrl(customer.id, second.id)}/drawing/${a0.id}`,
            `${archiveUrl(homonym.id, second.id)}/drawing/${b1.id}`,
            `${archiveUrl(homonym.id, second.id)}/quote`,
            `${archiveUrl(customer.id, second.id)}/drawing/${b1.id}?company_id=0`,
        ];
        for (const url of rejected) assert.equal((await context.request.get(url)).status(), 404);

        page = await context.newPage();
        page.on('pageerror', error => pageErrors.push(error.stack || error.message));
        page.on('console', message => {
            if (message.type() === 'error') consoleErrors.push(message.text());
        });
        page.setDefaultTimeout(20000);
        await view(page, 'customer-management', '.o_nodo_customer_list');
        const expand = page.getByRole('button', { name: '展开应用侧栏', exact: true });
        if (await expand.isVisible()) await expand.click();
        const directory = page.locator('.o_nodo_customer_list');
        const firstCustomer = directory.getByRole('row').filter({ hasText: customer.ref });
        const secondCustomer = directory.getByRole('row').filter({ hasText: homonym.ref });
        const marked = page.locator('button[data-customer-filter="key_customers"]');
        const cooperating = page.locator('button[data-customer-filter="cooperating"]');
        const more = page.locator('.o_nodo_customer_filters_panel');
        await firstCustomer.waitFor();
        await secondCustomer.waitFor();
        await marked.click();
        await secondCustomer.waitFor({ state: 'detached' });
        await cooperating.click();
        await page.getByRole('button', { name: /更多筛选/ }).click();
        await more.getByRole('button', { name: '公司客户', exact: true }).click();
        await more.getByRole('button', { name: '完成', exact: true }).click();
        await more.waitFor({ state: 'hidden' });
        await firstCustomer.getByText(companyName, { exact: true }).click();

        const archive = page.locator('.o_nodo_customer_archive');
        await archive.getByRole('tab', { name: '业务往来', exact: true }).click();
        const keyword = archive.getByRole('searchbox', { name: '搜索业务往来' });
        await keyword.fill('跨年确认');
        await archive.getByRole('button', { name: '筛选', exact: true }).click();
        await archive.getByText('共 1 笔业务', { exact: true }).waitFor();
        const row = archive.locator(`tr[data-order-id="${order.id}"]`);
        await row.getByRole('button', { name: order.name, exact: true }).click();
        const detail = page.getByRole('dialog');
        const back = detail.getByRole('button', { name: '返回', exact: true });
        await detail.getByRole('button', { name: '查看 V1', exact: true }).click();
        const facts = detail.getByLabel('当版信息', { exact: true });
        await facts.getByText(/[¥￥]900\.00/).waitFor();
        await detail.getByText('按 V1 快照复现', { exact: true }).waitFor();
        await facts.getByText('AE-202-GA／A0', { exact: true }).waitFor();
        await capture(page, '03-V1历史报价.png');

        await detail.getByRole('button', { name: '原图', exact: true }).click();
        assert.ok((await pdfText(detail, 'V1 · A0 原图')).some(item => item.text.includes('A0')));
        await detail.getByRole('group', { name: '查看版本' }).getByRole('button', { name: 'V2', exact: true }).click();
        await facts.getByText(/[¥￥]1,000\.00/).waitFor();
        await facts.getByText('AE-202-GA／B1', { exact: true }).waitFor();
        assert.ok((await pdfText(detail, 'V2 · B1 原图')).some(item => item.text.includes('B1')));
        await detail.getByRole('button', { name: '报价', exact: true }).click();
        const v2Quote = await pdfText(detail, 'V2 归档报价');
        assert.match(v2Quote.map(item => item.text).join(' '), /1,000\.00/);
        assert.match(v2Quote.map(item => item.text).join(' '), /V2/);
        await capture(page, '04-V2归档报价.png');

        await back.click();
        await detail.getByRole('button', { name: '对比两版', exact: true }).click();
        const comparison = detail.getByLabel('两版差异', { exact: true });
        await comparison.getByText(/[+][¥￥]100\.00/).waitFor();
        await comparison.getByText('铭牌从左门移到右门。', { exact: true }).waitFor();
        assert.equal(await comparison.locator('tbody tr').count(), 2);
        assert.equal(await detail.getByRole('combobox', { name: '对比前' }).inputValue(), String(first.id));
        assert.equal(await detail.getByRole('combobox', { name: '对比后' }).inputValue(), String(second.id));
        await capture(page, '01-两版差异.png');
        const price = comparison.getByRole('button', { name: '含税报价', exact: true });
        await price.click();
        await detail.getByLabel('两版报价明细', { exact: true }).getByText(`${order.name} / V1`, { exact: true }).waitFor();
        await price.click();
        await comparison.getByRole('button', { name: '客户原图', exact: true }).click();
        const artwork = await Promise.all(['V1 · A0 原图', 'V2 · B1 原图'].map(title => pdfText(detail, title)));
        const [left, right] = artwork.map(items => items.find(item => item.text.includes('铭牌'))?.x);
        assert.ok(left < 303 && right > 307 && right - left > 100, `铭牌坐标不符 ${left}, ${right}`);
        await capture(page, '02-A0与B1原图并排.png');

        await comparison.getByRole('button', { name: /预览 V2 签订件/ }).click();
        const signed = await pdfText(detail, '合同签订件 PDF');
        const signingText = signed.map(item => item.text).join(' ');
        assert.match(signingText, /合同签订件/);
        assert.match(signingText, /V2/);
        assert.match(signingText, /B1/);
        await detail.getByLabel('签约信息').getByText(`${order.name} / V2`, { exact: true }).waitFor();
        await capture(page, '05-V2签订件预览.png');
        const proof = document.agreements.find(agreement => agreement.reference === second.reference);
        const proofPath = `/web/content?model=nodo.contract.agreement&id=${proof.id}&field=signed_file&filename_field=signed_filename`;
        const response = await context.request.get(origin + proofPath);
        assert.equal(response.status(), 200);
        const [download] = await Promise.all([
            page.waitForEvent('download'), detail.getByRole('link', { name: '下载原件', exact: true }).click(),
        ]);
        assert.equal(download.suggestedFilename(), '签订件.pdf');
        assert.equal(digest(await readFile(await download.path())), digest(await response.body()));
        await back.click();
        await detail.getByLabel('两版原图', { exact: true }).waitFor();
        await comparison.getByText('铭牌从左门移到右门。', { exact: true }).waitFor();
        await back.click();
        await detail.getByRole('button', { name: '签订件.pdf', exact: true }).click();
        await detail.getByLabel('签约信息').getByText(`${order.name} / V2`, { exact: true }).waitFor();
        await detail.getByRole('button', { name: '关闭', exact: true }).last().click();
        await detail.waitFor({ state: 'hidden' });
        assert.equal(await keyword.inputValue(), '跨年确认');
        await archive.getByText('共 1 笔业务', { exact: true }).waitFor();

        await keyword.fill('客户确认待签');
        await archive.getByRole('button', { name: '筛选', exact: true }).click();
        await archive.locator(`tr[data-order-id="${pending.id}"]`).getByRole('button', { name: pending.name, exact: true }).click();
        await detail.getByRole('button', { name: '查看 V1', exact: true }).click();
        await detail.getByRole('button', { name: '原图', exact: true }).click();
        await detail.getByText('V1 原图未归档', { exact: true }).waitFor();
        assert.equal(await detail.locator('iframe').count(), 0);
        await capture(page, '06-原图缺档提示.png');
        await detail.getByRole('button', { name: '关闭', exact: true }).last().click();
        await archive.getByRole('button', { name: '返回客户列表', exact: true }).click();
        await page.locator('.o_nodo_customer_filter_result').getByText('符合 1 家', { exact: true }).waitFor();
        assert.equal(await marked.getAttribute('aria-pressed'), 'true');
        assert.equal(await cooperating.getAttribute('aria-pressed'), 'true');
        await page.getByText('公司客户', { exact: true }).first().waitFor();
        assert.equal(await secondCustomer.count(), 0);
        await capture(page, '07-返回保留筛选.png');
        assert.deepEqual(pageErrors, []);
        console.log('客户档案历史验收通过。V1／A0 和 V2／B1 原图、铭牌换门、含税 +100 元、签订件预览和下载、缺档与两处筛选回退均已核对。');
    } catch (error) {
        if (page) {
            const snapshot = await page.locator('body').ariaSnapshot({ timeout: 2000 }).catch(() => '');
            console.error(snapshot.slice(-5800));
            for (const item of [...pageErrors, ...consoleErrors]) console.error(item.slice(0, 1800));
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
