// Exercise the actual NODO sales, costing and approval screens in the disposable database.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { call } = require("./verify_sheet_costs.cjs");
const { button, expectAmount, openTrial, save } = require("./verify_sale_labor_freight.cjs");
const { verifyAgreement } = require("./verify_agreement.cjs");

const origin = "http://127.0.0.1:8079";
const model = "sale.order";
const output = path.resolve(__dirname, "../../docs/验收/AE-202正式报价");
const database = process.env.NODO_DRAW_BROWSER_DB;
const password = process.env.NODO_DRAW_BROWSER_PASSWORD;

async function signIn(browser, role) {
    const context = await browser.newContext({ viewport: { width: 1655, height: 881 } });
    const response = await context.request.post(origin + "/web/session/authenticate", { data: {
        jsonrpc: "2.0", method: "call", id: 1,
        params: { db: database, login: `ae-quote.${role}@nodo.test`, password },
    } });
    const { result, error } = await response.json();
    if (error) throw Error(error.data?.message || error.message);
    assert.equal(result.db, database);
    assert.ok(result.uid);
    return context;
}

async function action(page, name, method, confirmation = false) {
    const response = page.waitForResponse(r => r.url().endsWith("/" + method) && r.ok());
    await button(page, name).click();
    if (confirmation) await page.getByRole("dialog").getByRole("button", { name: /^(确认|确定)$/ }).click();
    const data = await (await response).json();
    assert.ok(!data.error, data.error?.data?.message);
}

async function screenshot(page, name) {
    await page.screenshot({ path: path.join(output, name + ".png"), animations: "disabled" });
}

async function openQuote(page, url) {
    const loaded = page.waitForResponse(r => r.url().includes("/sale.order/web_read") && r.ok());
    await page.goto(url);
    const { error } = await (await loaded).json();
    if (error) throw Error(error.data?.debug || error.data?.message || error.message);
}

async function download(page, buttonName, fileName) {
    const pending = page.waitForEvent("download", { timeout: 90_000 });
    await button(page, buttonName).click();
    const file = await pending;
    assert.equal(path.extname(file.suggestedFilename()), path.extname(fileName));
    await file.saveAs(path.join(output, fileName));
}

async function customerAcceptance(page, orderName, version) {
    const note = page.locator('.o_field_widget[name="nodo_acceptance_note"] textarea');
    await note.fill(`确认 ${orderName} / V${version} 报价。`);
    const saved = page.waitForResponse(r => r.url().endsWith("/web_save") && r.ok());
    await page.locator(".o_form_button_save:visible").click();
    const data = await (await saved).json();
    assert.ok(!data.error, data.error?.data?.message);
    await action(page, "登记客户确认", "action_nodo_accept");
}

async function verify() {
    assert.match(database, /^nodo_test_[0-9]{14}$/);
    fs.mkdirSync(output, { recursive: true });
    const browser = await chromium.launch({ channel: "chrome" });
    try {
        const [sales, costing, approval] = await Promise.all(["sales", "costing", "approval"].map(role => signIn(browser, role)));
        const [salesPage, costPage, approvalPage] = await Promise.all([sales, costing, approval].map(ctx => ctx.newPage()));
        const errors = [];
        for (const page of [salesPage, costPage, approvalPage]) page.on("pageerror", error => errors.push(error.message));
        const summary = [];
        for (const quantity of [1, 2]) {
            const title = quantity === 1 ? "一台" : "两台";
            const [order] = await call(sales, model, "search_read", [[
                ["client_order_ref", "=", `AE-202 本地核算 · ${quantity} 台`],
            ], ["id", "name", "order_line", "nodo_quote_stage"]]);
            assert.equal(order.nodo_quote_stage, "selection");
            const salesURL = `${origin}/odoo/sales/${order.id}`;
            const [line] = order.order_line;
            const state = async () => (await call(approval, model, "read", [[order.id], [
                "state", "nodo_quote_stage", "document_tax_mode", "amount_total", "amount_tax", "amount_untaxed", "nodo_active_version_id",
            ]]))[0];
            await salesPage.goto(salesURL);
            await action(salesPage, "提交核算", "action_nodo_submit_costing");
            const view = await openTrial(costPage, salesURL);
            await view.getByRole("combobox", { name: "成本运费方式" }).selectOption("manual");
            const fee = view.getByRole("spinbutton", { name: "手填每台成本运费" });
            await fee.fill("80");
            await fee.press("Tab");
            await expectAmount(view, "[data-freight-unit]", "80.00");
            const quote = view.getByRole("spinbutton", { name: "含税折后价", exact: true });
            await quote.fill("1000");
            await quote.press("Tab");
            await expectAmount(view, "[data-trial-unit]", "912.67");
            await expectAmount(view, "[data-trial-line]", quantity === 1 ? "912.67" : "1825.34");
            const trialVersion = await save(view, costPage);
            const dialog = costPage.getByRole("dialog").filter({ has: view });
            await dialog.getByText("关闭", { exact: true }).click();
            await action(costPage, "计算报价", "action_nodo_calculate");
            const cooked = await state();
            assert.equal(cooked.document_tax_mode, "tax_included");
            assert.equal(cooked.amount_total, 1000 * quantity);
            assert.ok(cooked.amount_tax > 0);
            const versionId = cooked.nodo_active_version_id[0];
            const [version] = await call(approval, "nodo.contract.quote.version", "read", [[versionId], [
                "number", "name", "pricing_data", "customer_document",
            ]]);
            const { cost_snapshot: { trial }, cost_version_id: costId, source } = version.pricing_data[line];
            assert.equal(source, "ae_202");
            assert.equal(costId, trialVersion.id);
            assert.deepEqual([trial.unit, trial.line, trial.pricing.gross_margin, trial.pricing.net_margin],
                [912.67, quantity === 1 ? 912.67 : 1825.34, 21.24, 8.73]);
            assert.deepEqual([trial.pricing.tax_base, trial.pricing.tax, trial.freight.amount], [500.16, 75.02, 80]);
            const document = version.customer_document;
            assert.equal(document.tax_included, true);
            assert.equal(document.lines[0].unit, "台");
            assert.equal(document.total, 1000 * quantity);
            assert.deepEqual([document.lines[0].quantity, document.lines[0].unit_price, document.lines[0].total],
                [quantity, 1000, 1000 * quantity]);
            assert.match(document.lines[0].remark, /A3 资料盒 × 1、A4 资料盒 × 2/);
            assert.match(document.lines[0].remark, /柜价已含运费/);
            if (quantity === 1) {
                await assert.rejects(call(sales, model, "action_nodo_quote_pdf", [[order.id]]), /请先批准/);
                await assert.rejects(call(sales, model, "action_nodo_quote_excel", [[order.id]]), /请先批准/);
            }

            await salesPage.goto(salesURL);
            await action(salesPage, "提交批准", "action_nodo_submit_approval");
            await openQuote(approvalPage, salesURL);
            await button(approvalPage, "批准报价").waitFor();
            await approvalPage.getByText("报价与成本", { exact: true }).click();
            await approvalPage.locator('[name="nodo_quote_versions"]').getByText(version.name, { exact: true }).click();
            const costVersion = approvalPage.getByRole("dialog");
            await costVersion.getByText("净利率：8.73%", { exact: true }).waitFor();
            if (quantity === 2) await screenshot(approvalPage, "AE-202-两台批准前核对");
            await approvalPage.keyboard.press("Escape");
            await costVersion.waitFor({ state: "hidden" });
            await action(approvalPage, "批准报价", "action_nodo_approve");
            assert.equal((await state()).nodo_quote_stage, "approved");

            await salesPage.goto(salesURL);
            await download(salesPage, "客户 PDF", `AE-202-${title}-客户报价.pdf`);
            await download(salesPage, "客户 Excel", `AE-202-${title}-客户报价.xlsx`);
            assert.equal((await state()).nodo_quote_stage, "approved");
            await action(salesPage, "登记已发出", "action_nodo_mark_sent", true);
            await customerAcceptance(salesPage, order.name, version.number);
            await verifyAgreement({ salesPage, approvalPage, url: salesURL, order: { ...order, quantity },
                version, amount: 1000 * quantity });
            const converted = await state();
            assert.deepEqual([converted.state, converted.nodo_quote_stage, converted.amount_total, converted.nodo_active_version_id[0]],
                ["sale", "sale", 1000 * quantity, versionId]);
            const [soldLine] = await call(approval, "sale.order.line", "read", [[line], [
                "product_uom_qty", "price_unit", "price_total", "nodo_specification", "nodo_attachments",
            ]]);
            assert.deepEqual([soldLine.product_uom_qty, soldLine.price_unit, soldLine.price_total, soldLine.nodo_specification],
                [quantity, 1000, 1000 * quantity, "1000 × 300 × 801"]);
            const attachments = await call(approval, "nodo.contract.selection.attachment", "read", [
                soldLine.nodo_attachments, ["quantity", "selected"],
            ]);
            assert.deepEqual(attachments.filter(row => row.selected).map(row => row.quantity).sort(), [1, 2]);
            const [accepted] = await call(approval, "nodo.contract.quote.version", "read", [[versionId], [
                "approved_at", "sent_at", "accepted_at", "customer_document",
            ]]);
            assert.ok(accepted.approved_at && accepted.sent_at && accepted.accepted_at);
            assert.deepEqual(accepted.customer_document, document);
            await approvalPage.goto(salesURL);
            await button(approvalPage, "客户 PDF").waitFor();
            await approvalPage.getByText("报价明细", { exact: true }).click();
            await screenshot(approvalPage, `AE-202-${title}销售订单`);
            summary.push({ order: order.name, version: version.number, quantity, total: converted.amount_total,
                tax: converted.amount_tax, unitCost: trial.unit, costTotal: trial.line, state: converted.nodo_quote_stage });
        }
        assert.deepEqual(errors, []);
        console.log(JSON.stringify(summary));
    } finally {
        await browser.close();
    }
}

if (require.main === module) {
    verify().catch(error => { console.error(error); process.exitCode = 1; });
}

module.exports = { action, signIn, customerAcceptance };
