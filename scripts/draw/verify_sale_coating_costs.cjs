// Local acceptance on the saved AE-202 quote with visibly marked reference rates.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { call, signInRole } = require("./verify_sheet_costs.cjs");

const origin = "http://127.0.0.1:8079";
const photos = path.resolve(__dirname, "../../docs/验收/销售喷涂原料");
const orderModel = "sale.order";
const designModel = "nodo.draw.design";
const priceModel = "nodo.cost.coating.price";
const grey = "RAL7035|gloss";
const blue = "RAL5015|orange";
const money = value => Number(value.toFixed(2));
const button = (where, name) => where.getByRole("button", { name, exact: true });
const workspace = page => page.getByRole("region", { name: "喷涂工作区", exact: true });
const inspector = page => workspace(page).getByRole("region", { name: "当前板件", exact: true });
const part = (page, id) => workspace(page).locator('[data-coating-part="' + id + '"]');

async function rateRecord(context, key) {
    const [code, finish] = key.split("|");
    const [rate] = await call(context, priceModel, "search_read", [[
        ["color_code", "=", code], ["finish", "=", finish], ["active", "=", true],
    ], ["price_per_m2", "basis"]]);
    return rate;
}

async function ensureReferenceRate(context, key, color, reference) {
    if (await rateRecord(context, key)) return;
    const [code, finish] = key.split("|");
    await call(context, priceModel, "create", [[{
        color_code: code, color_name: color, finish, price_per_m2: reference,
        basis: "reference", source_note: "AE-202 S00010 喷涂核对参考价",
    }]]);
}

async function openSaleStatus(page) {
    await button(page, "装配状态").click();
    const dialog = page.getByRole("dialog").filter({ has: button(page, "刷新状态") });
    await dialog.getByRole("region", { name: "销售选配与工程装配", exact: true }).waitFor();
    return dialog;
}

async function chooseCoatingColor(page, key, manual = false) {
    const dialog = page.getByRole("dialog").filter({ has: page.locator(".nd-coating-color-dialog") });
    if (manual) {
        const [code, finish] = key.split("|");
        await dialog.getByLabel("色号", { exact: true }).fill(code);
        await dialog.getByLabel("纹理", { exact: true }).selectOption(finish);
    } else {
        await dialog.getByLabel("库内色价", { exact: true }).selectOption(key);
    }
    await button(dialog, "确认色号").click();
    await dialog.waitFor({ state: "hidden" });
}

async function selectSampleFaces(page) {
    const area = workspace(page);
    await button(area, "设置喷涂").click();
    await area.getByLabel("批量设置外壳主面", { exact: true }).selectOption("outer");
    await area.getByText(/5\s*件\s*·\s*7\s*面/).waitFor();
    await button(area, "选色并带入").click();
    await chooseCoatingColor(page, grey);
    for (const id of ["mount", "brace_left", "brace_right", "brace_left_right", "brace_right_right"]) {
        await part(page, id).getByRole("rowheader").getByRole("button").click();
        await button(inspector(page), "本件免喷").click();
        await part(page, id).getByText("免喷", { exact: true }).waitFor();
    }
    await part(page, "door_right").locator('[data-coating-side="inner"]').click();
    await area.locator("[data-coating-focus]").filter({ hasText: "右门板 · 内侧" }).waitFor();
    await button(inspector(page), "选色并喷").click();
    await chooseCoatingColor(page, blue, true);
    await button(area, "保存喷涂方案").click();
    await area.getByText("喷涂方案已保存", { exact: true }).waitFor();
}

async function verify() {
    fs.mkdirSync(photos, { recursive: true });
    const browser = await chromium.launch({ channel: "chrome" });
    try {
        const [technical, costing, sales] = await Promise.all(
            ["engineering", "costing", "sales"].map(role => signInRole(browser, role)));
        const [order] = await call(sales, orderModel, "search_read", [[
            ["client_order_ref", "=", "AE-202 销售装配核对"],
        ], ["id", "name", "nodo_quote_stage", "order_line"]]);
        assert.equal(order?.name, "S00010");
        assert.ok(["selection", "costing"].includes(order.nodo_quote_stage));
        const [line] = order.order_line;
        const [row] = await call(costing, "sale.order.line", "read", [[line], ["nodo_draw_design_id", "nodo_height"]]);
        const [design] = row.nodo_draw_design_id;
        assert.equal(row.nodo_height, 801);
        const [before] = await call(technical, designModel, "read", [[design], ["settings", "coating_revision"]]);
        const saleLink = origin + "/odoo/sales/" + order.id;
        const workbenchLink = origin + "/odoo/technical-workbench?design=" + design + "&tab=coating";
        const salesPage = await sales.newPage();
        const costPage = await costing.newPage();
        const workPage = await technical.newPage();
        const errors = [];
        for (const page of [salesPage, costPage, workPage]) page.on("pageerror", error => errors.push(error.message));
        await salesPage.goto(saleLink);
        const startedInSelection = order.nodo_quote_stage === "selection";
        try {
            if (startedInSelection) {
                await button(salesPage, "提交核算").click();
                await button(salesPage, "撤回到选型").waitFor();
            }
            await costPage.goto(saleLink);
            const waitingDialog = await openSaleStatus(costPage);
            const read = () => call(costing, orderModel, "get_nodo_draw_assembly", [[order.id], line]);
            if (!before.coating_revision) {
                const waiting = await read();
                assert.equal(waiting.costs.coating.label, "待确认喷涂面");
                assert.equal(await waitingDialog.locator('[data-cabinet-cost="coating"]').innerText(), "待核对");
                assert.equal(await waitingDialog.locator('[data-cabinet-cost="total"]').innerText(), "待核对");
            }

            await ensureReferenceRate(costing, grey, "浅灰", 10);
            await workPage.goto(workbenchLink);
            const area = workspace(workPage);
            await area.locator(".nd-coating-stage canvas").waitFor({ timeout: 120000 });
            assert.equal(await area.locator("[data-coating-part]").count(), 10);
            if (!before.coating_revision) await selectSampleFaces(workPage);

            if (!await rateRecord(costing, blue)) {
                await button(waitingDialog, "刷新状态").click();
                await waitingDialog.getByText(/1 个色价待补/).waitFor();
                const pending = (await read()).costs;
                assert.equal(pending.coating.amount, null);
                assert.equal(pending.total, null);
                assert.ok(pending.coating.issues.some(issue => issue.name === "右门板" && issue.issue === "待补价"));
                await ensureReferenceRate(costing, blue, "天蓝", 16);
            }
            await workPage.goto(workbenchLink);
            await area.locator(".nd-coating-stage canvas").waitFor({ timeout: 120000 });
            const savedVersion = area.getByText("已存 V01", { exact: true });
            if (!await savedVersion.isVisible()) {
                await button(area, "保存核算版本").click();
                await area.getByText(/已保存喷涂核算 V/).waitFor();
                await workPage.goto(workbenchLink);
            }
            await savedVersion.waitFor();
            await part(workPage, "door_right").locator('[data-coating-side="inner"]').click();
            await area.locator("[data-coating-focus]").filter({ hasText: "右门板 · 内侧" }).waitFor();
            await workPage.bringToFront();
            await workPage.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
            await workPage.screenshot({ path: path.join(photos, "AE-202-同版三维喷涂面.png"), animations: "disabled" });

            await costPage.reload();
            const pricedDialog = await openSaleStatus(costPage);
            await pricedDialog.locator('[data-cabinet-cost="total"]').filter({ hasText: /\d+\.\d{2}/ }).waitFor();
            const report = (await read()).costs;
            const [after] = await call(technical, designModel, "read",
                [[design], ["settings", "coating_revision", "coating_plan"]]);
            assert.deepEqual(after.settings, before.settings);
            const saved = after.coating_plan;
            const areaByColor = new Map();
            let selected = 0;
            for (const board of saved.sale_measurement.parts) {
                for (const face of board.faces) {
                    const color = saved.plan.parts[board.id][face.id];
                    areaByColor.set(color, (areaByColor.get(color) || 0) + face.area_mm2 / 1e6);
                    selected++;
                }
            }
            assert.equal(selected, 8);
            assert.equal(Object.keys(saved.plan.parts).length, 10);
            assert.equal(report.subtotal, 388.03);
            let expected = 0;
            for (const color of report.coating.colors) {
                assert.ok(Math.abs(color.area - areaByColor.get(color.key)) < 1e-9);
                assert.equal(color.scope, color.key === grey ? "外侧" : "内侧");
                const price = await rateRecord(costing, color.key);
                assert.equal(color.rate.price, price.price_per_m2);
                expected += areaByColor.get(color.key) * price.price_per_m2;
            }
            assert.equal(report.coating.colors.length, 2);
            assert.equal(report.coating.amount, money(expected));
            assert.equal(report.total, money(report.subtotal + money(expected)));
            assert.equal(await pricedDialog.locator('[data-cabinet-cost="total"]').innerText(), report.total.toFixed(2));
            await pricedDialog.getByText("核对喷涂面与色价", { exact: true }).click();
            assert.equal(await pricedDialog.getByRole("table", { name: "喷涂原料按色号明细" }).locator("tbody tr").count(), 2);
            await costPage.screenshot({ path: path.join(photos, "AE-202-销售喷涂原料合计.png"), animations: "disabled" });

            const sellerDialog = await openSaleStatus(salesPage);
            assert.equal(await sellerDialog.getByRole("region", { name: "单柜成本核对" }).count(), 0);
            await sellerDialog.getByText("关闭", { exact: true }).click();
            assert.deepEqual(errors, []);
            console.log(JSON.stringify({ saleLink, workbenchLink, revision: after.coating_revision, selected,
                colors: report.coating.colors.map(({ key, scope, area, amount, rate }) =>
                    ({ key, scope, area, amount, unitPrice: rate.price, basis: rate.basis })),
                area: report.coating.area, coating: report.coating.amount, prior: report.subtotal, total: report.total }));
        } finally {
            if (startedInSelection) {
                const undo = button(salesPage, "撤回到选型");
                if (await undo.isVisible()) {
                    await undo.click();
                    await button(salesPage, "提交核算").waitFor();
                }
            }
        }
    } finally {
        await browser.close();
    }
}

verify().catch(error => { console.error(error); process.exitCode = 1; });
