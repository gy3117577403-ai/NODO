// Verify the installed build against the saved local AE-202 quote and its existing prices.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const { call, signInRole } = require("./verify_sheet_costs.cjs");

const orderModel = "sale.order";
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const money = value => Number(value.toFixed(2));

async function openStatus(page) {
    await button(page, "装配状态").click();
    const dialog = page.getByRole("dialog").filter({ has: button(page, "刷新状态") });
    await dialog.getByRole("region", { name: "销售选配与工程装配", exact: true }).waitFor();
    return dialog;
}

async function verifyDisplayedSubtotal(dialog, report) {
    if (report.total === null) {
        await dialog.getByText("已核三项 " + report.subtotal.toFixed(2), { exact: true }).waitFor();
    } else {
        assert.equal(await dialog.locator('[data-cabinet-cost="total"]').textContent(), report.total.toFixed(2));
    }
}

async function verify() {
    const browser = await chromium.launch({ channel: "chrome" });
    try {
        const seller = await signInRole(browser, "sales");
        const costing = await signInRole(browser, "costing");
        const [order] = await call(seller, orderModel, "search_read", [[
            ["client_order_ref", "=", "AE-202 销售装配核对"],
        ], ["id", "name", "nodo_quote_stage", "order_line"]]);
        assert.ok(order, "请先准备本机 AE-202 销售装配核对样单。");
        assert.ok(["selection", "costing"].includes(order.nodo_quote_stage));
        const [line] = order.order_line;
        const url = "http://127.0.0.1:8079/odoo/sales/" + order.id;
        const salesPage = await seller.newPage();
        const costPage = await costing.newPage();
        const errors = [];
        for (const page of [salesPage, costPage]) page.on("pageerror", error => errors.push(error.message));

        await salesPage.goto(url);
        const sellerDialog = await openStatus(salesPage);
        assert.equal(await sellerDialog.getByRole("region", { name: "单柜成本核对", exact: true }).count(), 0);
        await sellerDialog.getByText("关闭", { exact: true }).click();
        const startedInSelection = order.nodo_quote_stage === "selection";
        if (startedInSelection) {
            await button(salesPage, "提交核算").click();
            await button(salesPage, "撤回到选型").waitFor();
        }
        try {
            await costPage.goto(url);
            await button(costPage, "计算报价").waitFor();
            const dialog = await openStatus(costPage);
            const costs = dialog.getByRole("region", { name: "单柜成本核对", exact: true });
            await costs.locator('[data-cabinet-cost="sheet"]').filter({ hasText: /\d+\.\d{2}/ }).waitFor({ timeout: 120000 });
            const status = await call(costing, orderModel, "get_nodo_draw_assembly", [[order.id], line]);
            const report = status.costs;
            assert.equal(report.sheet.state, "priced");
            assert.equal(report.sheet.rows.length, 7);
            assert.equal(report.sheet.pieces, 10);
            assert.equal(report.sheet.waste_factor, 1.2);
            const sheetSum = report.sheet.rows.reduce((sum, row) => {
                assert.ok(Math.abs(row.billable_weight - row.weight * 1.2) < 1e-9);
                return sum + row.billable_weight * row.unit;
            }, 0);
            assert.equal(report.sheet.amount, money(sheetSum));
            assert.equal(report.auxiliary.amount, money(report.auxiliary.rows.reduce(
                (sum, row) => sum + row.quantity * row.price, 0)));
            assert.equal(report.auxiliary.amount, 39.60);
            assert.equal(report.accessory.amount, 39.25);
            assert.equal(report.subtotal, money(report.sheet.amount + 39.60 + 39.25));
            assert.match(status.lock, /MS821.*待核对/);
            await verifyDisplayedSubtotal(dialog, report);
            await costs.getByText("核对取量与单价", { exact: true }).click();
            assert.equal(await costs.getByRole("table", { name: "板料明细" }).locator("tbody tr").count(), 7);
            assert.equal(await costs.getByRole("table", { name: "标配辅材明细" }).locator("tbody tr").count(), 5);

            await costPage.reload();
            const reopened = await openStatus(costPage);
            await verifyDisplayedSubtotal(reopened, report);
            assert.deepEqual(errors, []);
            console.log(JSON.stringify({
                url, order: order.name, sheet: report.sheet.amount, billableKg: report.sheet.billable,
                boardReview: report.sheet.rows.filter(row => row.needs_review).length,
                auxiliary: report.auxiliary.amount, accessory: report.accessory.amount, subtotal: report.subtotal,
            }));
        } finally {
            if (startedInSelection) {
                await button(salesPage, "撤回到选型").click();
                await button(salesPage, "提交核算").waitFor();
            }
        }
    } finally {
        await browser.close();
    }
}

verify().catch(error => { console.error(error); process.exitCode = 1; });
