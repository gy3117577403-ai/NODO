// Exercise the workbench on an isolated copy of the current AE-202 cost evidence.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { action, signIn } = require("./verify_ae_quote.cjs");
const { call } = require("./verify_sheet_costs.cjs");
const { button, changeQuantity, openTrial } = require("./verify_sale_labor_freight.cjs");

const origin = "http://127.0.0.1:8079";
const model = "sale.order";
const output = path.resolve(__dirname, "../../docs/验收/AE-202核算汇总");
const workbenchFields = ["nodo_draw_design_id", "price_unit", "nodo_freight", "nodo_quote_freight"];

function expectText(scope, selector, text) {
    return scope.locator(selector).and(scope.getByText(text, { exact: true })).waitFor();
}

async function setNumber(scope, name, value) {
    const input = scope.getByRole("spinbutton", { name, exact: true });
    await input.fill(String(value));
    await input.press("Tab");
}

async function openSummary(page, url) {
    await page.goto(url);
    await button(page, "报价").click();
    const summary = page.getByRole("region", { name: "核算汇总", exact: true });
    await summary.getByRole("table", { name: "逐项成本" }).waitFor();
    assert.equal(await page.locator(".nd-quote-tabs").getByRole("button", { name: "核算汇总" }).getAttribute("aria-pressed"), "true");
    return summary;
}

async function saveVersion(page, scope, name) {
    const response = page.waitForResponse(r => r.url().endsWith("/save_workbench_quote_version"));
    await button(scope, "保存核算版本").click();
    const data = await (await response).json();
    assert.ok(!data.error, data.error?.data?.message);
    assert.equal(data.result.name, name);
    await expectText(scope, "[data-summary-version]", "已保存 " + name);
    return data.result;
}

async function readTotals(scope, quantity) {
    await expectText(scope, "[data-summary-cost-unit]", "912.67");
    await expectText(scope, "[data-summary-cost-line]", quantity === 1 ? "912.67" : "1,825.34");
    await expectText(scope, "[data-summary-gross]", "21.24%");
    await expectText(scope, "[data-summary-net]", "8.73%");
    const rated = {sheet: "309.18", auxiliary: "39.60", accessory: "39.25", coating: "31.81", labor: "247.81",
        freight: "80.00", manufacturing: "40.00", management: "50.00", tax: "75.02"};
    for (const [key, text] of Object.entries(rated)) {
        await expectText(scope, `[data-summary-item="${key}"] [data-summary-unit]`, text);
    }
    assert.equal(await scope.getByRole("spinbutton", { name: "试算台数" }).inputValue(), String(quantity));
}

async function screenshot(page, name) {
    await page.screenshot({ path: path.join(output, name + ".png"), animations: "disabled" });
}

async function verify() {
    assert.match(process.env.NODO_DRAW_BROWSER_DB || "", /^nodo_test_[0-9]{14}$/);
    fs.mkdirSync(output, { recursive: true });
    const browser = await chromium.launch({ channel: "chrome" });
    try {
        const [sales, costing] = await Promise.all(["sales", "costing"].map(role => signIn(browser, role)));
        const [salesPage, workPage, costPage] = await Promise.all([sales.newPage(), costing.newPage(), costing.newPage()]);
        const errors = [];
        for (const page of [salesPage, workPage, costPage]) page.on("pageerror", error => {
            errors.push(error.message);
            console.error(error.message);
        });
        workPage.on("console", entry => {
            if (entry.type() === "error" && /^(?:TypeError|OwlError):/.test(entry.text())) {
                errors.push(entry.text().split("\n")[0]);
            }
        });
        const [order] = await call(sales, model, "search_read", [[["client_order_ref", "=", "AE-202 本地核算 · 1 台"]],
            ["id", "order_line", "name"]]);
        const [lineId] = order.order_line;
        const readLine = async () => (await call(costing, "sale.order.line", "read", [[lineId], workbenchFields]))[0];
        const before = await readLine();
        const [designId] = before.nodo_draw_design_id;
        const url = origin + "/odoo/technical-workbench?design=" + designId;
        const salesURL = origin + "/odoo/sales/" + order.id;

        await salesPage.goto(salesURL);
        await action(salesPage, "提交核算", "action_nodo_submit_costing");
        let summary = await openSummary(workPage, url);
        await button(summary, "成本运费").click();
        const freight = summary.getByRole("table", { name: "附件自动运费计重" });
        await freight.getByText("A3 资料盒", { exact: true }).waitFor();
        assert.deepEqual(await freight.locator("tbody tr td:last-child").allTextContents(), ["待核对计重", "待核对计重"]);
        await expectText(summary, "[data-summary-cost-unit]", "—");
        await button(summary, "成本运费").click();

        await summary.getByRole("combobox", { name: "成本运费方式" }).selectOption("manual");
        await setNumber(summary, "手填每台成本运费", 80);
        await setNumber(summary, "含税折后试算价", 1000);
        await readTotals(summary, 1);
        const one = await saveVersion(workPage, summary, "V01");
        summary = await openSummary(workPage, url);
        await readTotals(summary, 1);
        await expectText(summary, "[data-summary-version]", "已保存 V01");
        await screenshot(workPage, "AE-202-一台保存重开");

        const salesTrial = await openTrial(costPage, salesURL);
        await salesTrial.getByText("已保存 V01", { exact: true }).waitFor();
        const saleTrial = async () => (await call(costing, model, "get_nodo_draw_assembly", [[order.id], lineId])).trial;
        assert.equal((await saleTrial()).current.id, one.id);
        assert.equal((await saleTrial()).values.unit, 912.67);

        await action(salesPage, "撤回到选型", "action_nodo_return_selection");
        await changeQuantity(salesPage, 2);
        await action(salesPage, "提交核算", "action_nodo_submit_costing");
        summary = await openSummary(workPage, url);
        await readTotals(summary, 2);
        const two = await saveVersion(workPage, summary, "V02");
        summary = await openSummary(workPage, url);
        await readTotals(summary, 2);
        await expectText(summary, "[data-summary-version]", "已保存 V02");
        const currentSale = await saleTrial();
        assert.equal(currentSale.current.id, two.id);
        assert.equal(currentSale.values.model, (await call(costing, model, "read_nodo_cost_trial", [[order.id], lineId, one.id])).values.model);
        await button(summary, "内部税费").click();
        const taxDialog = workPage.getByRole("dialog", { name: "内部税费计价依据", exact: true });
        await expectText(taxDialog, "[data-summary-tax-base]", "500.16");
        await screenshot(workPage, "AE-202-两台保存重开");
        await button(taxDialog.locator(".modal-footer"), "关闭").click();

        const history = summary.getByRole("combobox", { name: "核算版本" });
        await history.selectOption(String(one.id));
        await expectText(summary, "[data-summary-version]", "查看 V01");
        await readTotals(summary, 1);
        await summary.getByRole("button", { name: /只看待核对/ }).click();
        await summary.locator('[data-summary-item="manufacturing"]').waitFor({ state: "hidden" });
        await button(summary, "板料").click();
        const sheetDialog = workPage.getByRole("dialog", { name: "板料计价依据", exact: true });
        const areaRows = sheetDialog.locator('[data-area-review="pending"]');
        await areaRows.first().waitFor();
        assert.equal(await areaRows.count(), 5);
        assert.deepEqual(await areaRows.locator("b").allTextContents(),
            ["围板", "左门板", "右门板", "安装板", "门内加强件"]);
        await screenshot(workPage, "AE-202-历史版本待校核");
        await button(sheetDialog.locator(".modal-footer"), "关闭").click();
        await history.selectOption("");
        await expectText(summary, "[data-summary-version]", "已保存 V02");
        await summary.getByRole("button", { name: /查看全部/ }).click();
        await button(summary, "板料").click();
        await button(sheetDialog, "查看零件展开").click();
        await workPage.getByRole("button", { name: "选择右门板并查看展开图" }).click();
        await workPage.waitForFunction(() =>
            document.querySelector('[data-flat-key="door_right"] img')?.naturalWidth > 0);
        await button(workPage.locator(".nd-quote-tabs"), "核算汇总").click();
        await readTotals(summary, 2);

        const book = "nodo.cost.accessory.price";
        const [rate] = await call(costing, book, "search_read", [[["code", "=", "JN-ATT-010"]], ["price_per_unit"]]);
        await call(costing, book, "write", [[rate.id], { price_per_unit: rate.price_per_unit + 1 }]);
        await button(summary, "刷新价格").click();
        await expectText(summary, "[data-summary-cost-unit]", "913.52");
        await summary.getByText("金额或依据有更新，可保存新版本", { exact: true }).waitFor();
        await history.selectOption(String(two.id));
        await expectText(summary, "[data-summary-version]", "查看 V02");
        await readTotals(summary, 2);
        assert.deepEqual(await readLine(), before);
        const [after] = await call(costing, model, "read", [[order.id], ["state", "nodo_quote_stage", "nodo_active_version_id"]]);
        assert.deepEqual([after.state, after.nodo_quote_stage, after.nodo_active_version_id], ["draft", "costing", false]);
        assert.deepEqual(errors, []);
        console.log(JSON.stringify({ order: order.name, designId, versions: [one, two], gross: 21.24, net: 8.73,
            unit: 912.67, totals: [912.67, 1825.34], pendingArea: 5, updatedUnit: 913.52 }));
    } finally {
        await browser.close();
    }
}

verify().catch(error => { console.error(error); process.exitCode = 1; });
