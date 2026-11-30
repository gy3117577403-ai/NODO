// Run the saved AE-202 sample through the two cost-freight modes and quote quantities.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { call, signInRole } = require("./verify_sheet_costs.cjs");

const folder = path.resolve(__dirname, "../../docs/验收/销售人工与成本运费");
const model = "sale.order";
const button = (page, name) => page.getByRole("button", { name, exact: true });
const panel = page => page.getByRole("region", { name: "人工与成本运费", exact: true });
const money = value => Number(value.toFixed(2));

async function expectAmount(view, selector, amount) {
    await view.locator(selector).filter({ hasText: new RegExp("^" + amount.replace(".", "\\.") + "$") }).waitFor();
}

async function changeQuantity(salesPage, quantity) {
    const input = salesPage.getByRole("spinbutton", { name: "数量", exact: true });
    if (await input.inputValue() === String(quantity)) return;
    const response = salesPage.waitForResponse(r => r.url().includes("/save_selection_line") && r.ok());
    await input.fill(String(quantity));
    await input.press("Tab");
    const data = await (await response).json();
    assert.ok(!data.error, data.error?.data?.message);
}

async function openTrial(costPage, url) {
    await costPage.goto(url);
    await button(costPage, "装配状态").click();
    const view = panel(costPage);
    await view.getByText("旧 JE 公式试算", { exact: true }).waitFor();
    return view;
}

async function save(view, page) {
    const response = page.waitForResponse(r => r.url().includes("/save_nodo_cost_trial") && r.ok());
    await button(view, "保存成本试算").click();
    const output = await (await response).json();
    assert.ok(!output.error, output.error?.data?.message);
    await view.getByText("已保存 " + output.result.name, { exact: true }).waitFor();
    return output.result;
}

async function verify() {
    fs.mkdirSync(folder, { recursive: true });
    const browser = await chromium.launch({ channel: "chrome" });
    try {
        const [sales, costing] = await Promise.all(["sales", "costing"].map(role => signInRole(browser, role)));
        const [order] = await call(sales, model, "search_read", [[
            ["client_order_ref", "=", "AE-202 销售装配核对"],
        ], ["id", "name", "nodo_quote_stage", "order_line"]]);
        assert.equal(order?.name, "S00010");
        const [line] = order.order_line;
        const nativeFields = ["nodo_draw_design_id", "nodo_freight_mode", "nodo_freight", "nodo_quote_freight_mode",
            "nodo_quote_freight", "price_unit", "product_uom_qty"];
        const readNative = async () => (await call(costing, "sale.order.line", "read", [[line], nativeFields]))[0];
        const before = await readNative();
        const [original] = await call(costing, model, "read", [[order.id], ["nodo_active_version_id"]]);
        assert.equal(original.nodo_active_version_id, false);
        assert.equal(before.product_uom_qty, 1);
        assert.equal(order.nodo_quote_stage, "selection");
        const url = "http://127.0.0.1:8079/odoo/sales/" + order.id;
        const salesPage = await sales.newPage();
        const costPage = await costing.newPage();
        const errors = [];
        for (const page of [salesPage, costPage]) page.on("pageerror", error => errors.push(error.message));
        const live = async () => (await call(costing, model, "get_nodo_draw_assembly", [[order.id], line])).trial.values;
        const results = [];
        let oneVersion;
        await salesPage.goto(url);
        try {
            for (const quantity of [1, 2]) {
                await changeQuantity(salesPage, quantity);
                await button(salesPage, "提交核算").click();
                await button(salesPage, "撤回到选型").waitFor();
                let view = await openTrial(costPage, url);
                const freightMode = view.getByRole("combobox", { name: "成本运费方式" });
                if (await freightMode.inputValue() !== "auto") await freightMode.selectOption("auto");
                await expectAmount(view, "[data-freight-unit]", "待核对");
                await expectAmount(view, "[data-trial-line]", "待核对");
                await view.getByText("A3 资料盒 · 自动计重待核对", { exact: true }).waitFor();
                await view.getByText("A4 资料盒 · 自动计重待核对", { exact: true }).waitFor();
                const autoVersion = await save(view, costPage);
                const auto = await live();
                assert.equal(auto.quantity, quantity);
                assert.equal(auto.freight.rate, 1);
                assert.ok(Math.abs(auto.freight.cabinet_weight - 61.83528313525821) < 1e-8);
                assert.deepEqual([auto.freight.known, auto.freight.known_line, auto.freight.amount],
                    [61.84, money(61.84 * quantity), null]);
                assert.equal(auto.unit, null);
                assert.equal(auto.labor.parts.reduce((n, part) => n + part.quantity, 0), 10);
                assert.ok(Math.abs(auto.labor.net_weight - 51.636714088505684) < 1e-8);
                assert.equal(auto.labor.reference.weight, 62.4);
                assert.equal(auto.labor.amount, 247.81);
                if (quantity === 2) {
                    await costPage.screenshot({ path: path.join(folder, "AE-202-两台自动运费待核对.png"), animations: "disabled" });
                }

                await freightMode.selectOption("manual");
                const fee = view.getByRole("spinbutton", { name: "手填每台成本运费" });
                await fee.fill("80");
                await fee.press("Tab");
                await expectAmount(view, "[data-freight-unit]", "80.00");
                const manualVersion = await save(view, costPage);
                view = await openTrial(costPage, url);
                await view.getByText("已保存 " + manualVersion.name, { exact: true }).waitFor();
                await expectAmount(view, "[data-trial-unit]", "747.65");
                await expectAmount(view, "[data-trial-line]", money(747.65 * quantity).toFixed(2));
                assert.equal(await view.getByRole("spinbutton", { name: "手填每台成本运费" }).inputValue(), "80");
                const manual = await live();
                assert.equal(manual.model, auto.model);
                assert.equal(manual.prior, 419.84);
                assert.equal(manual.freight.line, 80 * quantity);
                assert.equal(manual.line, money(747.65 * quantity));
                if (quantity === 1) {
                    oneVersion = manualVersion;
                    await view.getByText("核对 JE 净重与旧表", { exact: true }).click();
                    assert.equal(await view.getByRole("table", { name: "计工板件净重" }).locator("tbody tr").count(), 7);
                    await view.scrollIntoViewIfNeeded();
                    await costPage.screenshot({ path: path.join(folder, "AE-202-一台人工净重对照.png"), animations: "disabled" });
                } else {
                    const history = view.getByRole("combobox", { name: "成本试算版本" });
                    await history.selectOption(String(oneVersion.id));
                    await view.getByText("查看 " + oneVersion.name, { exact: true }).waitFor();
                    await expectAmount(view, "[data-trial-line]", "747.65");
                    await history.selectOption("0");
                    await expectAmount(view, "[data-trial-line]", "1495.30");
                    await costPage.screenshot({ path: path.join(folder, "AE-202-两台手填运费保存重开.png"), animations: "disabled" });
                }
                results.push({ quantity, job: auto.model, auto: autoVersion.name, manual: manualVersion.name,
                    net: auto.labor.net_weight, labor: manual.labor.amount, automaticKnown: auto.freight.known,
                    automaticKnownLine: auto.freight.known_line, manualFreight: manual.freight.amount,
                    unit: manual.unit, line: manual.line });
                await button(salesPage, "撤回到选型").click();
                await button(salesPage, "提交核算").waitFor();
            }
            assert.equal(results[0].job, results[1].job);
            await button(salesPage, "装配状态").click();
            const dialog = salesPage.getByRole("dialog").filter({ has: button(salesPage, "刷新状态") });
            await dialog.getByRole("region", { name: "销售选配与工程装配", exact: true }).waitFor();
            assert.equal(await panel(salesPage).count(), 0);
            await dialog.getByText("关闭", { exact: true }).click();
            assert.deepEqual(errors, []);
        } finally {
            await salesPage.goto(url);
            await button(salesPage, "装配状态").waitFor();
            const returnSelection = button(salesPage, "撤回到选型");
            if (await returnSelection.isVisible()) await returnSelection.click();
            await button(salesPage, "提交核算").waitFor();
            await changeQuantity(salesPage, 1);
        }
        assert.deepEqual(await readNative(), before);
        const [after] = await call(costing, model, "read", [[order.id], ["nodo_active_version_id", "nodo_quote_stage"]]);
        assert.deepEqual([after.nodo_active_version_id, after.nodo_quote_stage], [false, "selection"]);
        console.log(JSON.stringify({ url, results }));
    } finally {
        await browser.close();
    }
}

if (require.main === module) {
    verify().catch(error => { console.error(error); process.exitCode = 1; });
}

module.exports = { button, expectAmount, changeQuantity, openTrial, save };
