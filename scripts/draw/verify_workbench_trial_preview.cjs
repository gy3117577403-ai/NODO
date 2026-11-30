// Verify S00010 with read-only requests and inputs held in the workbench page.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { call, signInRole } = require("./verify_sheet_costs.cjs");
const { button, expectAmount } = require("./verify_sale_labor_freight.cjs");

const folder = path.resolve(__dirname, "../../docs/验收/工作台费用弹窗");
const metrics = ["[data-summary-cost-unit]", "[data-summary-gross]", "[data-summary-net]"];

async function verify() {
    const browser = await chromium.launch({ channel: "chrome" });
    try {
        const context = await signInRole(browser, "admin");
        const [sample] = await call(context, "sale.order", "search_read",
            [[["name", "=", "S00010"]], ["order_line"]]);
        assert.equal(sample?.order_line.length, 1);
        const [lineId] = sample.order_line;
        const snapshot = async () => {
            const [[order], [line], versions, formal] = await Promise.all([
                call(context, "sale.order", "read", [[sample.id], ["name", "state", "nodo_quote_stage", "write_date",
                    "nodo_active_version_id", "document_tax_mode", "amount_total", "amount_untaxed", "amount_tax"]]),
                call(context, "sale.order.line", "read", [[lineId], ["nodo_draw_design_id", "nodo_draw_cost_version_id",
                    "product_uom_qty", "price_unit", "discount", "nodo_freight", "nodo_quote_freight", "write_date"]]),
                call(context, "nodo.contract.cost.trial", "search_read",
                    [[["line_id", "=", lineId]], ["number", "fingerprint", "payload", "basis_snapshot", "write_date"]]),
                call(context, "nodo.contract.quote.version", "search_read",
                    [[["order_id", "=", sample.id]], ["number", "pricing_data", "customer_document", "write_date"]]),
            ]);
            return { order, line, versions, formal };
        };
        const before = await snapshot();
        assert.equal(before.order.nodo_quote_stage, "selection");
        assert.equal(before.order.nodo_active_version_id, false);
        assert.equal(before.line.product_uom_qty, 1);
        assert.ok(before.versions.length);
        const [designId] = before.line.nodo_draw_design_id;
        const [latestId] = before.line.nodo_draw_cost_version_id;
        const page = await context.newPage();
        await page.setViewportSize({ width: 1655, height: 881 });
        page.setDefaultTimeout(15000);
        const errors = [], writes = [];
        page.on("pageerror", error => errors.push(error.message));
        page.on("request", request => {
            if (/\/(save_workbench_quote_version|save_nodo_cost_trial|action_nodo_calculate|web_save)$/.test(request.url())) {
                writes.push(request.url());
            }
        });
        const url = `http://127.0.0.1:8079/odoo/technical-workbench?design=${designId}&tab=quote`;
        await page.goto(url);
        const summary = page.getByRole("region", { name: "核算汇总", exact: true });
        const quote = summary.getByRole("spinbutton", { name: "含税折后试算价", exact: true });
        const freight = summary.getByRole("spinbutton", { name: "手填每台成本运费", exact: true });
        const restore = button(summary, "恢复已存试算");
        const toggleChanges = button(summary, "查看成本变化");
        const changes = summary.getByRole("region", { name: "成本变化明细", exact: true });
        const expectMetrics = values => Promise.all(values.map((value, index) => expectAmount(summary, metrics[index], value)));
        const expectDelta = (key, value) => summary.locator(`[data-summary-delta="${key}"]`)
            .and(summary.getByText(value, { exact: true })).waitFor();
        const feeAmount = (key, column = "unit") => summary.locator(`[data-summary-item="${key}"] [data-summary-${column}]`);
        const dialogFor = name => page.getByRole("dialog", { name: `${name}计价依据`, exact: true });
        const openFee = async (trigger, name) => {
            await trigger.click();
            const dialog = dialogFor(name);
            await dialog.waitFor();
            return dialog;
        };
        const closeFee = async dialog => {
            await button(dialog.locator(".modal-footer"), "关闭").click();
            await dialog.waitFor({ state: "hidden" });
        };
        const screenshot = async name => {
            await page.locator(".o_loading_indicator").waitFor({ state: "hidden" });
            await page.screenshot({ path: path.join(folder, name + ".png"), animations: "disabled" });
        };
        const expectChanges = async expected => {
            const rows = changes.locator("[data-cost-change]");
            await rows.first().waitFor();
            assert.deepEqual(await rows.evaluateAll(items => items.map(item => [
                item.dataset.costChange,
                item.querySelector(".nd-qs-change-values").textContent.trim(),
                item.querySelector(".nd-qs-change-amount").textContent.trim(),
            ])), expected);
        };
        const expectFocus = selector => page.waitForFunction(value => document.activeElement?.matches(value), selector);

        await expectMetrics(["912.67", "21.24%", "8.73%"]);
        assert.equal(await quote.inputValue(), "1000");
        assert.equal(await freight.inputValue(), "80");
        assert.ok(await quote.isEditable() && await freight.isEditable());
        await button(summary, "保存核算版本").waitFor({ state: "hidden" });

        fs.mkdirSync(folder, { recursive: true });
        const sheet = await openFee(feeAmount("sheet"), "板料");
        await expectAmount(sheet, "[data-cost-dialog-unit]", "309.18");
        await expectAmount(sheet, "[data-cost-dialog-line]", "309.18");
        await sheet.getByText("基础重量 × 1.2 × 板材单价", { exact: true }).waitFor();
        const plates = sheet.getByRole("table", { name: "板件展开与价格依据" });
        assert.equal(await plates.locator("tbody tr").count(), 7);
        assert.equal(await plates.locator('[data-area-review="pending"]').count(), 5);
        await plates.getByText("AE-202 样柜试算", { exact: true }).first().waitFor();
        await screenshot("S00010-板料计价依据");
        await page.keyboard.press("Escape");
        await sheet.waitFor({ state: "hidden" });
        await expectFocus('[data-summary-item="sheet"] [data-summary-unit]');

        for (const fee of [
            { key: "auxiliary", name: "辅材", unit: "39.60", rule: "各规格每台用量 × 辅材单价，逐项加总", text: "柜体高 > 800 mm" },
            { key: "accessory", name: "附件", unit: "39.25", rule: "每台选配用量 × 对应采购规格单价，逐项加总", text: "A3 资料盒", column: "line" },
            { key: "coating", name: "喷涂原料", unit: "31.81", rule: "已选喷涂面的净面积 × 色号与纹理对应的原料单价", text: "RAL7035" },
            { key: "labor", name: "人工成本", unit: "247.81", rule: "（基础人工费 ＋ 重量系数 × 适用板件净重）× 人工调整系数", text: "人工公式表xlsx.xlsx · JE 第 7 行" },
            { key: "freight", name: "成本运费", unit: "80.00", rule: "手填按每台运费取值。自动按每台确认计重 × 1 元/kg。", text: "待核对计重" },
            { key: "management", name: "管理费", unit: "50.00", rule: "含税折后试算单价 × 5%" },
        ]) {
            const dialog = await openFee(feeAmount(fee.key, fee.column), fee.name);
            await expectAmount(dialog, "[data-cost-dialog-unit]", fee.unit);
            await dialog.getByText(fee.rule, { exact: true }).waitFor();
            if (fee.text) await dialog.getByText(fee.text, { exact: true }).first().waitFor();
            if (fee.key === "accessory") {
                await button(dialog, "核对附件").click();
                await dialog.waitFor({ state: "hidden" });
                const tabs = page.locator(".nd-quote-tabs");
                await tabs.getByRole("button", { name: "附件", exact: true, pressed: true }).waitFor();
                await button(tabs, "核算汇总").click();
            } else {
                await closeFee(dialog);
            }
        }

        // Recalculation must complete with each field still in focus.
        let started = performance.now();
        await quote.fill("1050");
        await expectMetrics(["924.67", "24.80%", "11.94%"]);
        const quoteMs = Math.round(performance.now() - started);
        assert.ok(await quote.evaluate(input => document.activeElement === input));
        await expectDelta("unit", "+12.00 元");
        await summary.getByRole("button", { name: /只看待核对/ }).click();
        await summary.locator('[data-summary-item="manufacturing"]').waitFor({ state: "hidden" });
        await toggleChanges.click();
        await expectChanges([
            ["manufacturing", "40.00 → 42.00", "+2.00"],
            ["management", "50.00 → 52.50", "+2.50"],
            ["tax", "75.02 → 82.52", "+7.50"],
        ]);
        await button(changes, "查看制造成本计价依据").press("Enter");
        const manufacturing = dialogFor("制造成本");
        await expectAmount(manufacturing, "[data-cost-dialog-unit]", "42.00");
        await manufacturing.getByText(/1,050\.00\s*×\s*4%\s*＝\s*42\.00/).waitFor();
        await closeFee(manufacturing);
        await expectFocus('[data-cost-change="manufacturing"] button');
        await summary.locator('[data-summary-item="manufacturing"]').waitFor({ state: "hidden" });
        await summary.getByRole("button", { name: /查看全部/ }).click();

        started = performance.now();
        await freight.fill("100");
        await expectMetrics(["941.67", "22.89%", "10.32%"]);
        const freightMs = Math.round(performance.now() - started);
        assert.ok(await freight.evaluate(input => document.activeElement === input));
        await expectAmount(summary, '[data-summary-item="freight"] [data-summary-unit]', "100.00");
        await expectDelta("unit", "+29.00 元");
        await expectDelta("gross", "+1.65 个百分点");
        await expectDelta("net", "+1.59 个百分点");
        await summary.getByText("临时试算", { exact: true }).waitFor();
        await expectChanges([
            ["freight", "80.00 → 100.00", "+20.00"],
            ["manufacturing", "40.00 → 42.00", "+2.00"],
            ["management", "50.00 → 52.50", "+2.50"],
            ["tax", "75.02 → 79.52", "+4.50"],
        ]);
        const taxTrigger = button(changes, "查看内部税费计价依据");
        const tax = await openFee(taxTrigger, "内部税费");
        await expectAmount(tax, "[data-cost-dialog-unit]", "79.52");
        await tax.getByText("+4.50", { exact: true }).waitFor();
        await expectAmount(tax, "[data-summary-tax-base]", "530.16");
        const deductible = tax.getByRole("table", { name: "内部税费扣减明细" });
        assert.deepEqual(await deductible.locator("tbody td").allTextContents(),
            ["1,050.00", "−309.18", "−39.60", "−39.25", "−31.81", "−100.00"]);
        await tax.getByText(/530\.16\s*×\s*15%\s*＝\s*79\.52/).waitFor();
        await screenshot("S00010-内部税费计价依据");

        await page.setViewportSize({ width: 980, height: 800 });
        await page.waitForFunction(() => {
            const grid = document.querySelector(".nd-qs-grid");
            const side = grid?.querySelector(".nd-qs-side");
            const costs = grid?.querySelector(".nd-qs-card");
            return side && costs && side.getBoundingClientRect().bottom <= costs.getBoundingClientRect().top
                && grid.scrollWidth <= grid.clientWidth + 1;
        });
        const paper = await tax.locator(".modal-content").boundingBox();
        assert.ok(Math.abs(paper.x + paper.width / 2 - 490) <= 2, "弹窗应在窄窗中水平居中");
        assert.ok(paper.y >= 0 && paper.y + paper.height <= 800, "弹窗应在窄窗可视范围内");
        await closeFee(tax);
        await expectFocus('[data-cost-change="tax"] button');
        await expectMetrics(["941.67", "22.89%", "10.32%"]);
        await page.setViewportSize({ width: 1655, height: 881 });

        const history = summary.getByRole("combobox", { name: "核算版本", exact: true });
        await history.selectOption(String(latestId));
        await summary.locator("[data-summary-version]").filter({ hasText: /查看 V/ }).waitFor();
        assert.ok(await quote.isDisabled() && await freight.isDisabled());
        await toggleChanges.waitFor({ state: "hidden" });
        const historical = await openFee(feeAmount("sheet"), "板料");
        const stored = before.versions.find(version => version.id === latestId);
        await historical.getByText(`历史 V${String(stored.number).padStart(2, "0")}`, { exact: true }).waitFor();
        await expectAmount(historical, "[data-cost-dialog-unit]", "309.18");
        if (!stored.basis_snapshot) {
            await historical.getByText("逐件用量和价源随新版核算记录保存。", { exact: false }).waitFor();
            assert.equal(await historical.locator("tbody tr").count(), 0);
        }
        assert.equal(await button(historical, "查看零件展开").count(), 0);
        await closeFee(historical);
        await history.selectOption("");
        await expectMetrics(["941.67", "22.89%", "10.32%"]);

        // A tax error still opens its calculation, without presenting an amount.
        await quote.fill("400");
        await summary.getByRole("alert").filter({ hasText: "税基为负" }).waitFor();
        const invalidTax = await openFee(feeAmount("tax"), "内部税费");
        await expectAmount(invalidTax, "[data-cost-dialog-unit]", "—");
        await expectAmount(invalidTax, "[data-summary-tax-base]", "-119.84");
        await invalidTax.getByRole("alert").filter({ hasText: "税基为负" }).waitFor();
        await closeFee(invalidTax);

        await restore.click();
        await expectMetrics(["912.67", "21.24%", "8.73%"]);
        assert.equal(await quote.inputValue(), "1000");
        assert.equal(await freight.inputValue(), "80");
        await restore.waitFor({ state: "hidden" });
        await toggleChanges.waitFor({ state: "hidden" });
        assert.equal(await summary.locator("[data-summary-delta]").count(), 0);

        assert.deepEqual(await snapshot(), before);
        assert.deepEqual(writes, []);
        assert.deepEqual(errors, []);
        console.log(JSON.stringify({ url, quoteMs, freightMs, preview: [941.67, 22.89, 10.32],
            restored: [912.67, 21.24, 8.73], feeDialogs: 9, versionCount: before.versions.length, formalCount: before.formal.length }));
    } finally {
        await browser.close();
    }
}

verify().catch(error => { console.error(error); process.exitCode = 1; });
