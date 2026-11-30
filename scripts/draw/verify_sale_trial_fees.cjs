// Verify AE-202 manufacturing, management, tax and margins in the local sales screen.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { call, signInRole } = require("./verify_sheet_costs.cjs");
const { button, expectAmount, changeQuantity, openTrial, save } = require("./verify_sale_labor_freight.cjs");

const folder = path.resolve(__dirname, "../../docs/验收/销售费用与利润");
const model = "sale.order";
const pricing = {
    rates: { manufacturing: 4, management: 5, tax: 15 },
    manufacturing: 40, management: 50, tax_base: 500.16, tax: 75.02,
    gross_margin: 21.24, net_margin: 8.73, error: "",
};
const quoteInput = view => view.getByRole("spinbutton", { name: "含税折后价", exact: true });

async function changeQuote(view, amount) {
    const input = quoteInput(view);
    await input.fill(String(amount));
    await input.press("Tab");
}

async function verifyPricing(view, quantity) {
    const summary = view.getByRole("table", { name: "费用与利润试算" });
    for (const [key, amount] of Object.entries({
        manufacturing: "40.00", management: "50.00", tax_base: "500.16", tax: "75.02",
        gross_margin: "21.24%", net_margin: "8.73%",
    })) {
        await expectAmount(summary, `[data-pricing="${key}"]`, amount);
    }
    assert.equal(await quoteInput(view).inputValue(), "1000");
    await expectAmount(view, "[data-freight-unit]", "80.00");
    await expectAmount(view, "[data-trial-unit]", "912.67");
    await expectAmount(view, "[data-trial-line]", quantity === 1 ? "912.67" : "1825.34");
}

async function screenshot(page, view, name) {
    await view.scrollIntoViewIfNeeded();
    await page.screenshot({ path: path.join(folder, name + ".png"), animations: "disabled" });
}

async function verify() {
    fs.mkdirSync(folder, { recursive: true });
    const browser = await chromium.launch({ channel: "chrome" });
    try {
        const [sales, costing] = await Promise.all(["sales", "costing"].map(role => signInRole(browser, role)));
        const [order] = await call(sales, model, "search_read", [[
            ["client_order_ref", "=", "AE-202 销售装配核对"],
        ], ["id", "name", "order_line"]]);
        assert.equal(order?.name, "S00010");
        const [line] = order.order_line;
        const nativeFields = ["nodo_draw_design_id", "nodo_freight_mode", "nodo_freight", "nodo_quote_freight_mode",
            "nodo_quote_freight", "price_unit", "discount", "product_uom_qty"];
        const orderFields = ["nodo_active_version_id", "nodo_version_number", "nodo_quote_stage", "state", "amount_total"];
        const nativeLine = async () => (await call(costing, "sale.order.line", "read", [[line], nativeFields]))[0];
        const nativeOrder = async () => (await call(costing, model, "read", [[order.id], orderFields]))[0];
        const assembly = async () => (await call(costing, model, "get_nodo_draw_assembly", [[order.id], line])).trial;
        const readVersion = id => call(costing, model, "read_nodo_cost_trial", [[order.id], line, id]);
        const beforeLine = await nativeLine();
        const beforeOrder = await nativeOrder();
        assert.equal(beforeLine.product_uom_qty, 1);
        assert.equal(beforeOrder.nodo_active_version_id, false);
        assert.equal(beforeOrder.nodo_quote_stage, "selection");
        const legacyHeader = (await assembly()).versions.find(version => version.name === "V04");
        const legacy = await readVersion(legacyHeader.id);
        assert.deepEqual(legacy.values.options, { mode: "manual", manual: 80 });
        assert.deepEqual([legacy.values.quantity, legacy.values.unit, legacy.values.line], [2, 747.65, 1495.3]);
        assert.equal(legacy.values.pricing, undefined);
        const url = "http://127.0.0.1:8079/odoo/sales/" + order.id;
        const salesPage = await sales.newPage();
        const costPage = await costing.newPage();
        const errors = [];
        for (const page of [salesPage, costPage]) page.on("pageerror", error => errors.push(error.message));
        const results = [];
        await salesPage.goto(url);
        try {
            for (const quantity of [1, 2]) {
                await changeQuantity(salesPage, quantity);
                await button(salesPage, "提交核算").click();
                await button(salesPage, "撤回到选型").waitFor();
                let view = await openTrial(costPage, url);
                assert.equal(await view.getByRole("spinbutton", { name: "手填每台成本运费" }).inputValue(), "80");
                if (quantity === 1) {
                    await changeQuote(view, 490);
                    await view.getByRole("alert").getByText("税基为负（-9.84 元/台）。请核对试算报价和扣减项。", { exact: true }).waitFor();
                    assert.equal(await button(view, "保存成本试算").isDisabled(), true);
                    await expectAmount(view, "[data-trial-unit]", "待核对");
                    await screenshot(costPage, view, "AE-202-负税基校验");
                }
                await changeQuote(view, 1000);
                await verifyPricing(view, quantity);
                const version = await save(view, costPage);
                view = await openTrial(costPage, url);
                await view.getByText("已保存 " + version.name, { exact: true }).waitFor();
                await verifyPricing(view, quantity);
                const { values } = await readVersion(version.id);
                assert.deepEqual(values.pricing, pricing);
                assert.deepEqual(values.options, { mode: "manual", manual: 80, quote: 1000 });
                assert.deepEqual([values.quantity, values.unit, values.line],
                    [quantity, 912.67, quantity === 1 ? 912.67 : 1825.34]);
                assert.equal(values.model, legacy.values.model);
                if (quantity === 2) {
                    const history = view.getByRole("combobox", { name: "成本试算版本" });
                    await history.selectOption(String(legacyHeader.id));
                    await view.getByText("查看 V04", { exact: true }).waitFor();
                    await expectAmount(view, "[data-trial-line]", "1495.30");
                    assert.equal(await view.getByRole("table", { name: "费用与利润试算" }).count(), 0);
                    await history.selectOption(String(results[0].id));
                    await view.getByText("查看 " + results[0].version, { exact: true }).waitFor();
                    await verifyPricing(view, 1);
                    await history.selectOption("0");
                    await verifyPricing(view, 2);
                }
                await screenshot(costPage, view, quantity === 1 ? "AE-202-一台成本利润保存重开" : "AE-202-两台成本利润保存重开");
                results.push({ id: version.id, version: version.name, quantity, job: values.model,
                    unit: values.unit, line: values.line, ...values.pricing });
                await button(salesPage, "撤回到选型").click();
                await button(salesPage, "提交核算").waitFor();
            }
            assert.deepEqual(errors, []);
        } finally {
            await salesPage.goto(url);
            await button(salesPage, "装配状态").waitFor();
            const returnSelection = button(salesPage, "撤回到选型");
            if (await returnSelection.isVisible()) await returnSelection.click();
            await button(salesPage, "提交核算").waitFor();
            await changeQuantity(salesPage, 1);
        }
        assert.deepEqual(await readVersion(legacyHeader.id), legacy);
        assert.deepEqual(await nativeLine(), beforeLine);
        assert.deepEqual(await nativeOrder(), beforeOrder);
        console.log(JSON.stringify({ url, results }));
    } finally {
        await browser.close();
    }
}

verify().catch(error => { console.error(error); process.exitCode = 1; });
