// Local acceptance of the existing quotation UI and its automatically generated AE-202 design.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { call, signInRole } = require("./verify_sheet_costs.cjs");

const origin = "http://127.0.0.1:8079";
const model = "sale.order";
const pictures = path.resolve(__dirname, "../../docs/验收/销售装配联动");
const button = (page, name) => page.getByRole("button", { name, exact: true });
const dialog = page => page.getByRole("dialog").filter({ has: button(page, "刷新状态") });
const attachment = (page, name) => page.locator(".o_quote_cabinet_allocations tr").filter({ hasText: name });

async function savedChange(page, action) {
    const saved = page.waitForResponse(r => r.url().includes("/save_selection_line") && r.ok());
    await action();
    const data = await (await saved).json();
    assert.ok(!data.error, data.error?.data?.message || data.error?.message);
}

async function status(page) {
    await button(page, "装配状态").click();
    await dialog(page).getByRole("region", { name: "销售选配与工程装配", exact: true }).waitFor();
    return dialog(page);
}

async function waitForCAD(page, view, outcome) {
    // This is a read of the current quote status only; no Engineering page is opened to dispatch the job.
    await view.getByText(outcome, { exact: true }).waitFor({ timeout: 180000 });
    assert.equal(await page.getByText("后台装配失败", { exact: true }).count(), 0);
}

async function verify() {
    fs.mkdirSync(pictures, { recursive: true });
    const browser = await chromium.launch({ channel: "chrome" });
    try {
        const sales = await signInRole(browser, "sales");
        const admin = await signInRole(browser, "admin");
        const [order] = await call(sales, model, "search_read", [[
            ["client_order_ref", "=", "AE-202 销售装配核对"],
        ], ["id", "name", "nodo_quote_stage", "order_line"]]);
        assert.ok(order, "请先准备本机销售装配核对样单。");
        assert.equal(order.nodo_quote_stage, "selection");
        assert.equal(order.order_line.length, 1);
        const [lineId] = order.order_line;
        const url = `${origin}/odoo/sales/${order.id}`;
        const salesPage = await sales.newPage();
        const adminPage = await admin.newPage();
        const errors = [];
        for (const page of [salesPage, adminPage]) page.on("pageerror", e => errors.push(e.message));
        await salesPage.goto(url);
        await button(salesPage, "配置").click();
        if (await attachment(salesPage, "A3 资料盒").count() === 0 || await attachment(salesPage, "A4 资料盒").count() === 0) {
            await salesPage.getByRole("button", { name: /添加附件/ }).click();
            const picker = salesPage.getByRole("dialog").filter({
                has: salesPage.getByRole("searchbox", { name: "搜索附件名称", exact: true }),
            });
            await picker.getByRole("checkbox", { name: "选择 A3 资料盒", exact: true }).check();
            await picker.getByRole("checkbox", { name: "选择 A4 资料盒", exact: true }).check();
            await savedChange(salesPage, () => button(picker, "确认选择").click());
            await picker.waitFor({ state: "hidden" });
        }
        const a3Check = attachment(salesPage, "A3 资料盒").getByRole("checkbox", { name: "计入报价", exact: true });
        const a4Check = attachment(salesPage, "A4 资料盒").getByRole("checkbox", { name: "计入报价", exact: true });
        for (const checkbox of [a3Check, a4Check]) {
            if (!await checkbox.isChecked()) await savedChange(salesPage, () => checkbox.check());
        }
        const a4Qty = attachment(salesPage, "A4 资料盒").getByRole("spinbutton", { name: "每台用量", exact: true });
        if (await a4Qty.inputValue() !== "2") {
            await savedChange(salesPage, async () => { await a4Qty.fill("2"); await a4Qty.press("Tab"); });
        }
        await salesPage.reload();
        const sellerView = await status(salesPage);
        await waitForCAD(salesPage, sellerView, "已自动装配 · 待技术确认");
        assert.equal(await sellerView.locator("[data-assembly-cost]").count(), 0);
        await sellerView.getByText("MS821 · 孔型、锁杆和扣座待核对", { exact: true }).waitFor();
        await salesPage.screenshot({ path: path.join(pictures, "AE-202-销售装配状态.png"), animations: "disabled" });

        const original = await call(admin, model, "get_nodo_draw_assembly", [[order.id], lineId]);
        assert.deepEqual(original.rows.map(item => [item.code, item.quantity]), [
            ["JN-ATT-010", 1], ["JN-ATT-011", 2],
        ]);
        for (const row of original.rows) {
            assert.ok(row.price > 0);
            assert.equal(row.amount, Number((row.price * row.quantity).toFixed(2)));
        }
        assert.equal(original.subtotal, 39.25);
        assert.equal(original.rows[1].status, "待工程核对");
        await adminPage.goto(url);
        const costView = await status(adminPage);
        assert.equal(await costView.locator("[data-assembly-cost]").textContent(), "39.25");
        await adminPage.screenshot({ path: path.join(pictures, "AE-202-附件39.25元.png"), animations: "disabled" });

        const workbench = await admin.newPage();
        workbench.on("pageerror", e => errors.push(e.message));
        await workbench.goto(new URL(original.workbench, origin).href);
        const display = workbench.getByText("销售装配核对版", { exact: true });
        await display.waitFor();
        assert.equal(await button(workbench, "一键出图").isEnabled(), false);
        const designId = Number(new URL(original.workbench, origin).searchParams.get("design"));
        assert.equal(await workbench.getByRole("combobox", { name: "选择设计", exact: true }).inputValue(), String(designId));
        const snapshot = await call(admin, "nodo.draw.design", "workspace", [[designId]]);
        const job = snapshot.jobs.find(j => j.operation === "preview" && j.state === "done");
        assert.ok(job, "没有完成的后台装配任务");
        assert.deepEqual(job.issues || [], []);
        const [instance] = snapshot.settings.instances;
        assert.deepEqual([instance.code, instance.face], ["JN-ATT-010", "door_right"]);
        const response = await admin.request.get(`${origin}/nodo/draw/file/${job.id}/mesh`);
        assert.equal(response.ok(), true);
        const mesh = await response.json();
        const mounted = mesh.parts.filter(part => part.accessoryId === instance.id);
        assert.equal(mounted.length, 1);
        assert.equal(mounted[0].group, "door_right");
        assert.equal(mounted[0].valid, true);
        assert.equal(mounted[0].solids, 1);
        assert.deepEqual(mesh.accessoryValidation.issues, []);
        await button(workbench, "打开柜门").click();
        await button(workbench, "合上柜门").waitFor();
        const canvas = workbench.locator(".nd-three-host canvas");
        const view = await canvas.boundingBox();
        assert.ok(view);
        const x = view.x + view.width * 0.43;
        const y = view.y + view.height * 0.55;
        await workbench.mouse.move(x, y);
        await workbench.mouse.down();
        await workbench.mouse.move(x + 185, y, { steps: 16 });
        await workbench.mouse.up();
        await workbench.waitForTimeout(450); // Let the open-door interpolation and orbit settle for the capture.
        await workbench.screenshot({ path: path.join(pictures, "AE-202-A3右门自动装配.png"), animations: "disabled" });

        await sellerView.getByText("关闭", { exact: true }).click();
        await button(salesPage, "配置").click();
        await savedChange(salesPage, () => a3Check.uncheck());
        await savedChange(salesPage, async () => { await a4Qty.fill("3"); await a4Qty.press("Tab"); });
        await salesPage.reload();
        const switched = await status(salesPage);
        await waitForCAD(salesPage, switched, "装配预览已生成");
        const replacement = await call(admin, model, "get_nodo_draw_assembly", [[order.id], lineId]);
        assert.equal(replacement.subtotal, Number((original.rows[1].price * 3).toFixed(2)));
        assert.notEqual(replacement.workbench, original.workbench);
        assert.deepEqual(replacement.rows.map(item => item.code), ["JN-ATT-011"]);
        const replacedDesign = Number(new URL(replacement.workbench, origin).searchParams.get("design"));
        const replaced = await call(admin, "nodo.draw.design", "workspace", [[replacedDesign]]);
        assert.deepEqual(replaced.settings.instances, []);
        const replacedJob = replaced.jobs.find(j => j.operation === "preview" && j.state === "done");
        assert.ok(replacedJob && replacedJob.id !== job.id);
        const switchedMesh = await (await admin.request.get(`${origin}/nodo/draw/file/${replacedJob.id}/mesh`)).json();
        assert.equal(switchedMesh.parts.some(part => part.accessoryId), false);
        const historic = await call(admin, "nodo.draw.design", "workspace", [[designId]]);
        assert.equal(historic.settings.instances[0].code, "JN-ATT-010");

        await switched.getByText("关闭", { exact: true }).click();
        await button(salesPage, "配置").click();
        await savedChange(salesPage, async () => { await a4Qty.fill("2"); await a4Qty.press("Tab"); });
        await savedChange(salesPage, () => a3Check.check());
        await button(salesPage, "提交核算").click();
        await button(salesPage, "撤回到选型").waitFor();
        const [submitted] = await call(sales, model, "read", [[order.id], ["nodo_quote_stage"]]);
        assert.equal(submitted.nodo_quote_stage, "costing");
        await button(salesPage, "撤回到选型").click();
        await button(salesPage, "提交核算").waitFor();
        const restored = await call(admin, model, "get_nodo_draw_assembly", [[order.id], lineId]);
        assert.equal(restored.workbench, original.workbench);
        assert.equal(restored.subtotal, 39.25);
        assert.deepEqual(errors, []);
        console.log(JSON.stringify({ quote: url, workbench: new URL(original.workbench, origin).href,
            baseline: original.subtotal, switched: replacement.subtotal, cadJob: job.id, restored: restored.subtotal }));
    } finally {
        await browser.close();
    }
}

verify().catch(error => { console.error(error); process.exitCode = 1; });
