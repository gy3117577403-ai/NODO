// Verify the sales follow-up and revision path in the disposable AE-202 database.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { action, signIn, customerAcceptance } = require("./verify_ae_quote.cjs");
const { verifyAgreement } = require("./verify_agreement.cjs");
const { archiveQuoteDrawing, verifyOrderHandoff } = require("./verify_order_handoff.cjs");
const { verifyEngineeringRelease } = require("./verify_engineering_release.cjs");
const { verifyEngineeringProcurement } = require("./verify_engineering_procurement.cjs");
const { verifyProductionHandoff } = require("./verify_production_handoff.cjs");
const { call } = require("./verify_sheet_costs.cjs");
const { button, expectAmount, openTrial, save } = require("./verify_sale_labor_freight.cjs");

const origin = "http://127.0.0.1:8079/odoo/sales";
const orderModel = "sale.order";
const versionModel = "nodo.contract.quote.version";
const eventModel = "nodo.contract.quote.event";
const releaseMode = process.argv.includes("--release");
const procurementMode = process.argv.includes("--procurement");
const productionMode = process.argv.includes("--production");
const handoffMode = releaseMode || procurementMode || productionMode || process.argv.includes("--handoff");
const agreementMode = handoffMode || process.argv.includes("--agreement");
const output = process.env.NODO_AE_QUOTE_SCREENSHOTS || path.resolve(__dirname, "../../docs/验收", productionMode ? "AE-202生产交接" : procurementMode ? "AE-202工程采购交接" : releaseMode ? "AE-202技术校核与出图放行" : handoffMode ? "AE-202订单技术交接"
    : agreementMode ? "AE-202销售合同与转单" : "AE-202报价客户跟进");
const followupDate = new Date(Date.now() + 2 * 86400000).toISOString().slice(0, 10);
const drawingFeedback = "客户要求按 B1 图纸调整铭牌位置，柜体尺寸与附件清单按原确认规格。";
const revisedRemark = "B1 修订：铭牌位置按客户新图要求。";
const lossReason = "客户本轮暂停采购，项目暂缓。";

async function take(page, name) {
    await page.locator(".o_loading_indicator").waitFor({ state: "hidden" });
    await page.screenshot({ path: path.join(output, `${name}.png`), animations: "disabled" });
}

async function checkBadge(badge) {
    assert.ok(await badge.evaluate(node => node.scrollWidth <= node.clientWidth + 1), "状态文字应完整显示");
}

async function feedback(page, number, label, note, scheduled = false) {
    await page.getByText("客户跟进", { exact: true }).click();
    await button(page, "登记客户反馈").click();
    const dialog = page.getByRole("dialog").filter({ hasText: "登记客户反馈" });
    const version = dialog.locator('[name="version_id"] input');
    await version.waitFor();
    assert.match(await version.inputValue(), new RegExp(`/ V${number}$`));
    await dialog.locator('[name="kind"] .o_select_menu_toggler').click();
    await page.getByRole("menuitem", { name: label, exact: true }).click();
    if (scheduled) {
        const date = dialog.locator('[name="followup_at"] input');
        await date.fill(`${followupDate} 14:30:00`);
        await date.press("Tab");
    }
    await dialog.locator('[name="note"] textarea').fill(note);
    const result = page.waitForResponse(r => r.url().endsWith("/action_record") && r.ok()).then(response => response.json());
    await button(dialog, "保存反馈").click();
    const { error } = await result;
    assert.ok(!error, error?.data?.message);
    await dialog.waitFor({ state: "hidden" });
    await page.locator('[name="nodo_feedback_event_ids"]').getByText(note, { exact: true }).waitFor();
}

async function verify() {
    assert.match(process.env.NODO_DRAW_BROWSER_DB, /^nodo_test_[0-9]{14}$/);
    fs.mkdirSync(output, { recursive: true });
    const browser = await chromium.launch({ channel: "chrome" });
    try {
        const [sales, costing, approval] = await Promise.all(["sales", "costing", "approval"].map(role => signIn(browser, role)));
        const [salesPage, costPage, approvalPage] = await Promise.all([sales, costing, approval].map(ctx => ctx.newPage()));
        const errors = [];
        for (const page of [salesPage, costPage, approvalPage]) {
            page.setDefaultTimeout(14000);
            page.on("pageerror", error => errors.push(error.message));
        }
        const [order] = await call(sales, orderModel, "search_read", [[
            ["client_order_ref", "=", "AE-202 本地核算 · 1 台"],
        ], ["name", "order_line", "user_id"]]);
        assert.equal(order.order_line.length, 1);
        const [line] = order.order_line;
        const url = `${origin}/${order.id}`;
        const readOrder = async () => (await call(approval, orderModel, "read", [[order.id], [
            "state", "nodo_quote_stage", "nodo_active_version_id", "nodo_customer_feedback", "nodo_followup_version",
            "nodo_next_followup_at", "amount_total",
        ]]))[0];
        const readVersion = async id => (await call(approval, versionModel, "read", [[id], [
            "number", "calculated_by", "approved_by", "approved_at", "sent_at", "accepted_at", "customer_document",
        ]]))[0];
        const listRow = () => salesPage.getByRole("row").filter({ has: salesPage.getByText(order.name, { exact: true }) });
        const prepare = async (number, price, cost) => {
            await salesPage.goto(url);
            await action(salesPage, "提交核算", "action_nodo_submit_costing");
            const trial = await openTrial(costPage, url);
            await trial.getByRole("combobox", { name: "成本运费方式" }).selectOption("manual");
            const fee = trial.getByRole("spinbutton", { name: "手填每台成本运费" });
            await fee.fill("80");
            await fee.press("Tab");
            await expectAmount(trial, "[data-freight-unit]", "80.00");
            const quote = trial.getByRole("spinbutton", { name: "含税折后价", exact: true });
            await quote.fill(String(price));
            await quote.press("Tab");
            await expectAmount(trial, "[data-trial-unit]", cost);
            await save(trial, costPage);
            await costPage.getByRole("dialog").filter({ has: trial }).getByText("关闭", { exact: true }).click();
            await button(costPage, "计算报价").click();
            await button(costPage, "提交批准").waitFor();
            const result = await readOrder();
            assert.equal(result.amount_total, price);
            const versionId = result.nodo_active_version_id[0];
            assert.equal((await readVersion(versionId)).number, number);
            await salesPage.goto(url);
            await action(salesPage, "提交批准", "action_nodo_submit_approval");
            await approvalPage.goto(url);
            await action(approvalPage, "批准报价", "action_nodo_approve");
            assert.equal((await readOrder()).nodo_quote_stage, "approved");
            return versionId;
        };

        if (handoffMode) await archiveQuoteDrawing(salesPage, url, "A0");
        const first = await prepare(1, 1000, "912.67");
        await salesPage.goto(url);
        await action(salesPage, "登记已发出", "action_nodo_mark_sent", true);
        const firstSent = await readVersion(first);
        assert.ok(firstSent.approved_at && firstSent.sent_at);
        await feedback(salesPage, 1, "客户要求改图", drawingFeedback, true);
        const tracked = await readOrder();
        assert.equal(tracked.nodo_customer_feedback, "drawing_change");
        assert.equal(tracked.nodo_next_followup_at, `${followupDate} 06:30:00`);
        await checkBadge(salesPage.locator('[name="nodo_feedback_event_ids"] td[name="kind"] .badge'));
        if (!agreementMode) await take(salesPage, "01-V1客户要求改图");

        await salesPage.goto(origin);
        await listRow().getByText("客户要求改图", { exact: true }).waitFor();
        const list = salesPage.locator(".o_list_table").filter({ has: listRow() });
        await list.getByRole("columnheader", { name: /报价单号/ }).waitFor();
        await list.getByRole("columnheader", { name: /负责人/ }).waitFor();
        await list.getByRole("columnheader", { name: /下次跟进时间/ }).waitFor();
        assert.equal((await listRow().locator('td[name="user_id"]').innerText()).trim(), order.user_id[1]);
        assert.match(await listRow().locator('td[name="nodo_next_followup_at"]').innerText(), /14:30/);
        if (!agreementMode) await take(salesPage, "02-报价列表负责人和跟进时间");

        await approvalPage.goto(url);
        await approvalPage.getByText("客户跟进", { exact: true }).click();
        await approvalPage.getByText(drawingFeedback, { exact: true }).waitFor();
        assert.equal(await button(approvalPage, "登记客户反馈").count(), 0);
        await action(approvalPage, "退回并重新选型", "action_nodo_return_selection", true);
        assert.equal((await readOrder()).nodo_quote_stage, "selection");
        await call(sales, "sale.order.line", "write", [[line], { nodo_manual_remark: true, nodo_remark: revisedRemark }]);
        if (handoffMode) await archiveQuoteDrawing(salesPage, url, "B1");
        const second = await prepare(2, 1050, "924.67");
        assert.deepEqual(await readVersion(first), firstSent);
        const secondApproved = await readVersion(second);
        assert.match(secondApproved.customer_document.lines[0].remark, /B1 修订/);
        assert.equal(secondApproved.sent_at, false);
        await approvalPage.getByText("流转记录", { exact: true }).click();
        const flow = approvalPage.locator('[name="nodo_quote_event_ids"]');
        await flow.getByText(drawingFeedback, { exact: true }).waitFor();
        await flow.getByRole("row").filter({ hasText: /V2.*批准报价/ }).waitFor();
        await checkBadge(flow.getByRole("row").filter({ hasText: drawingFeedback }).locator('td[name="kind"] .badge'));
        if (!agreementMode) await take(approvalPage, "03-V2重新核算和批准");

        await salesPage.goto(url);
        await action(salesPage, "登记已发出", "action_nodo_mark_sent", true);
        const pending = await readOrder();
        assert.deepEqual([pending.nodo_followup_version, pending.nodo_customer_feedback, pending.nodo_next_followup_at],
            ["V2", "pending", false]);
        if (agreementMode) {
            await customerAcceptance(salesPage, order.name, 2);
            const contract = await verifyAgreement({ salesPage, approvalPage, url, order: { ...order, quantity: 1 },
                version: secondApproved, amount: 1050, capture: handoffMode ? undefined : take });
            assert.deepEqual(await readVersion(first), firstSent);
            if (handoffMode) {
                const engineering = await signIn(browser, "engineering");
                const engineeringPage = await engineering.newPage();
                engineeringPage.setDefaultTimeout(14000);
                engineeringPage.on("pageerror", error => errors.push(error.message));
                const verifyHandoff = productionMode ? verifyProductionHandoff : procurementMode ? verifyEngineeringProcurement
                    : releaseMode ? verifyEngineeringRelease : verifyOrderHandoff;
                const handoff = await verifyHandoff({ browser, salesPage, approvalPage, engineeringPage, order, url, capture: take });
                console.log(JSON.stringify({ ...handoff, contract }));
            }
            assert.deepEqual(errors, []);
            console.log(JSON.stringify({ order: order.name, version: "V2", contract, amount: 1050, orderCount: 1 }));
            return;
        }
        await feedback(salesPage, 2, "失标", lossReason);
        await salesPage.reload();
        await salesPage.getByText("客户跟进", { exact: true }).click();
        await salesPage.getByText(lossReason, { exact: true }).waitFor();
        await button(salesPage, "登记客户确认").waitFor({ state: "hidden" });
        await button(salesPage, "登记客户反馈").waitFor({ state: "hidden" });
        const lost = await readOrder();
        assert.deepEqual([lost.nodo_customer_feedback, lost.nodo_next_followup_at, lost.nodo_quote_stage, lost.state],
            ["lost", false, "sent", "sent"]);
        assert.equal((await readVersion(second)).accepted_at, false);
        await assert.rejects(call(approval, orderModel, "action_confirm", [[order.id]]), /失标/);
        await take(salesPage, "04-V2失标与历史反馈");

        const events = await call(sales, eventModel, "search_read", [[
            ["order_id", "=", order.id], ["kind", "in", ["drawing_change", "lost", "approve"]],
        ], ["version_label", "kind", "note"]]);
        assert.deepEqual(events.map(row => [row.version_label, row.kind]),
            [["V2", "lost"], ["V2", "approve"], ["V1", "drawing_change"], ["V1", "approve"]]);
        assert.deepEqual(errors, []);
        console.log(JSON.stringify({ order: order.name, followup_at: tracked.nodo_next_followup_at,
            approved: [firstSent.customer_document.total, secondApproved.customer_document.total], feedback: ["V1 改图", "V2 失标"], orderCreated: false }));
    } finally {
        await browser.close();
    }
}

verify().catch(error => { console.error(error); process.exitCode = 1; });
