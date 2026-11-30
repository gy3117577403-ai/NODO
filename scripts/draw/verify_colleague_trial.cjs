const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const { call } = require('./verify_sheet_costs.cjs');
const { rememberJobFolders } = require('./verify_engineering_release.cjs');

const address = 'http://127.0.0.1:8079';
const db = process.env.NODO_DRAW_BROWSER_DB;

async function signIn(browser, login, password) {
    const session = await browser.newContext();
    const response = await session.request.post(`${address}/web/session/authenticate`, { data: {
        jsonrpc: '2.0', method: 'call', id: 1, params: { db, login, password },
    } });
    const data = await response.json();
    assert.ok(data.result?.uid, data.error?.data?.message);
    assert.equal(data.result.db, db);
    return session;
}

async function openPage(page, action, selector) {
    const response = await page.goto(`${address}/odoo/${action}`);
    assert.equal(response.status(), 200);
    await page.locator(selector).first().waitFor({ timeout: 30000 });
    assert.equal(new URL(page.url()).pathname, `/odoo/${action}`);
}

async function verify() {
    assert.match(db, /^nodo_test_\d{14}$/);
    const browser = await chromium.launch({ channel: 'chrome', headless: true });
    try {
        const admin = await signIn(browser, 'admin@nodo.test', process.env.NODO_TRIAL_ADMIN_PASSWORD);
        const sales = await signIn(browser, 'sales@nodo.test', process.env.NODO_TRIAL_SALES_PASSWORD);
        const expected = process.env.NODO_TRIAL_EXPECTED_MODULES.split(',').sort();
        const modules = await call(admin, 'ir.module.module', 'search_read', [
            [['name', 'in', expected], ['state', '=', 'installed']], ['name'],
        ]);
        assert.deepEqual(modules.map(module => module.name).sort(), expected);

        const quote = await call(sales, 'sale.order', 'search_read', [
            [['client_order_ref', '=', 'AE-202 样柜报价']], ['nodo_quote_stage', 'nodo_quote_drawing_ids'],
        ]);
        assert.equal(quote.length, 1);
        assert.equal(quote[0].nodo_quote_stage, 'selection');
        const [drawingId] = quote[0].nodo_quote_drawing_ids;
        const [drawing] = await call(sales, 'nodo.contract.drawing', 'read', [[drawingId], [
            'name', 'width_mm', 'height_mm', 'depth_mm', 'accessory_selection_data',
        ]]);
        assert.deepEqual([drawing.name, drawing.width_mm, drawing.height_mm, drawing.depth_mm], ['AE-202-B1.pdf', 1000, 801, 300]);
        assert.deepEqual(drawing.accessory_selection_data.allocations.map(row => [row.name, row.quantity]), [
            ['A3 资料盒', 1], ['A4 资料盒', 2],
        ]);
        const pdf = await sales.request.get(`${address}/web/content?model=nodo.contract.drawing&field=file_data&id=${drawingId}`);
        assert.equal(pdf.status(), 200);
        assert.equal((await pdf.body()).subarray(0, 5).toString(), '%PDF-');

        const quotePage = await sales.newPage();
        await openPage(quotePage, `sales/${quote[0].id}`, '.o_form_view');
        const adminPage = await admin.newPage();
        const pages = [
            ['technical-workbench', '.nd-workbar'],
            ['sheet-costs', '.o_list_view'],
            ['accessory-price-library', '.nd-accessory-prices'],
            ['order-handoffs', '.o_list_view'],
            ['engineering-releases', '.o_list_view'],
            ['engineering-procurement', '.o_list_view'],
            ['production-handoffs', '.o_list_view'],
            ['workshop-jobs', '.o_list_view'],
        ];
        for (const [action, selector] of pages) await openPage(adminPage, action, selector);
        await call(sales, 'nodo.contract.drawing', 'action_confirm_selection', [[drawingId]]);
        const [saved] = await call(sales, 'sale.order', 'read', [[quote[0].id], ['order_line']]);
        assert.equal(saved.order_line.length, 1);
        const [line] = await call(admin, 'sale.order.line', 'read', [saved.order_line, ['nodo_draw_design_id']]);
        await rememberJobFolders(admin, line.nodo_draw_design_id[0]);
        const assembly = await call(admin, 'sale.order', 'get_nodo_draw_assembly', [[quote[0].id], line.id]);
        assert.deepEqual(assembly.rows.map(row => [row.code, row.quantity]), [['JN-ATT-010', 1], ['JN-ATT-011', 2]]);
        assert.equal(assembly.subtotal, 39.25);
        console.log(`试用安装通过 ${modules.length} 个模块，${pages.length + 1} 个网页入口，以及 AE-202 图纸选型与附件取价。`);
    } finally {
        await browser.close();
    }
}

verify().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
