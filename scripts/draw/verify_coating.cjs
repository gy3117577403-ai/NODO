// Test the technical role in a disposable database and the installed entry read-only.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");
const {call, signInRole} = require("./verify_sheet_costs.cjs");

const origin = "http://127.0.0.1:8079";
const database = process.env.NODO_DRAW_BROWSER_DB;
const password = process.env.NODO_DRAW_BROWSER_PASSWORD;
const output = path.resolve(__dirname, "../../docs/验收/喷涂同屏工作台");
const designModel = "nodo.draw.design";
const rateModel = "nodo.cost.coating.price";
const light = "RAL7035|gloss";
const blue = "RAL5015|orange";
const custom = "RAL9016|gloss";
const viewport = {width:1655, height:881};
const button = (where, name) => where.getByRole("button", {name, exact:true});
const workspace = page => page.getByRole("region", {name:"喷涂工作区", exact:true});
const dialog = (page, suffix) => page.getByRole("dialog").filter({has:page.locator(".nd-coating-" + suffix)});
const boardRow = (page, id) => workspace(page).locator('[data-coating-part="' + id + '"]');
const side = (page, id, face) => boardRow(page, id).locator('[data-coating-side="' + face + '"]');
const inspector = page => workspace(page).getByRole("region", {name:"当前板件", exact:true});

async function signIn(browser, role) {
    const context = await browser.newContext({viewport});
    const response = await context.request.post(origin + "/web/session/authenticate", {data:{
        jsonrpc:"2.0", method:"call", id:1, params:{db:database, login:"coating." + role + "@nodo.test", password},
    }});
    const body = await response.json();
    if (body.error) throw Error(body.error.data?.message || body.error.message);
    assert.equal(body.result.db, database);
    assert.ok(body.result.uid);
    return context;
}

async function expectText(page, selector, value) {
    await page.waitForFunction(([sel, expected]) => document.querySelector(sel)?.textContent.trim() === expected,
        [selector, String(value)], {timeout:45000});
}

async function openCoating(page, link) {
    if (link) await page.goto(link);
    const area = workspace(page);
    const ready = area.locator(".nd-coating-stage canvas");
    const retry = button(area, "重新读取");
    for (let attempt = 0; attempt < 3; attempt++) {
        await ready.or(retry).first().waitFor({timeout:100000});
        if (await ready.isVisible()) return;
        const message = await area.getByRole("alert").innerText();
        if (attempt === 2 || !/CAD 计算服务.*(?:离线|尚未就绪)/.test(message)) throw Error(message);
        await retry.click();
        await retry.waitFor({state:"hidden"});
    }
}

async function shot(page, name) {
    await page.bringToFront();
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    await page.screenshot({path:path.join(output, name + ".png"), animations:"disabled"});
}

function responseFrom(page, method) {
    const route = "/web/dataset/call_kw/" + designModel + "/" + method;
    return page.waitForResponse(response => new URL(response.url()).pathname === route && response.ok(),
        {timeout:90000}).then(response => response.json()).then(body => {
        if (body.error) throw Error(body.error.data?.message || body.error.message);
        return body.result;
    });
}

async function savePlan(page) {
    const response = responseFrom(page, "save_coating");
    await button(workspace(page), "保存喷涂方案").click();
    const data = await response;
    await workspace(page).getByText("喷涂方案已保存", {exact:true}).waitFor();
    return data;
}

async function saveVersion(page, number) {
    const pageArea = workspace(page);
    await button(pageArea, "保存核算版本").click();
    await pageArea.getByText("已保存喷涂核算 V" + number, {exact:true}).waitFor();
}

async function chooseColor(page, entry, key, manual = "") {
    await button(inspector(page), entry).click();
    await finishColor(page, key, manual);
}

async function finishColor(page, key, manual = "") {
    const editor = dialog(page, "color-dialog");
    await editor.waitFor();
    if (manual) {
        await editor.getByLabel("色号", {exact:true}).fill(manual);
        await editor.getByLabel("纹理", {exact:true}).selectOption(key.split("|")[1]);
    } else {
        await editor.getByLabel("库内色价", {exact:true}).selectOption(key);
    }
    await button(editor, "确认色号").click();
    await editor.waitFor({state:"hidden"});
}

async function chooseTemplate(page) {
    await button(workspace(page), "套用模板").click();
    const picker = dialog(page, "picker");
    await button(picker, "预览差异").click();
    await workspace(page).getByText(/项拟采用/).waitFor();
}

async function locatePart(page, id) {
    await boardRow(page, id).getByRole("rowheader").getByRole("button").click();
    await inspector(page).waitFor();
}

async function ensureLayout(page, requireAllRows = true) {
    const metrics = await workspace(page).evaluate(element => {
        const layout = element.querySelector(".nd-coating-layout");
        const stage = element.querySelector(".nd-coating-stage");
        const grid = element.querySelector(".nd-coating-grid-wrap");
        return {view: stage.clientWidth / layout.clientWidth, tableWidth:grid.clientWidth,
            scrollWidth:grid.scrollWidth, tableHeight:grid.clientHeight, scrollHeight:grid.scrollHeight};
    });
    assert.ok(metrics.view >= .58 && metrics.view <= .76, JSON.stringify(metrics));
    assert.ok(metrics.scrollWidth <= metrics.tableWidth + 1, JSON.stringify(metrics));
    if (requireAllRows) assert.ok(metrics.scrollHeight <= metrics.tableHeight + 2, JSON.stringify(metrics));
}

function expectedSize(geometry) {
    let area = 0;
    let cost = 0;
    for (const part of geometry.parts.filter(part => !part.internal)) {
        for (const face of part.faces) {
            const rate = face.side === "outer" ? 10 : part.id === "door_right" && face.side === "inner" ? 16 : 0;
            if (rate) {
                area += face.area_mm2 / 1e6;
                cost += face.area_mm2 * rate / 1e6;
            }
        }
    }
    return {area, total:Math.round(cost * 100) / 100};
}

async function verifyConcurrentEdits(page, link) {
    const area = workspace(page);
    await button(area, "设置喷涂").click();
    await side(page, "door_right", "inner").click();
    await chooseColor(page, "设置色号", custom, "RAL 9016");
    const peer = await page.context().newPage();
    try {
        await openCoating(peer, link);
        await button(workspace(peer), "设置喷涂").click();
        await side(peer, "door", "outer").click();
        await chooseColor(peer, "设置色号", blue);
        await savePlan(peer);

        await page.bringToFront();
        await button(area, "核对当前版本").click({timeout:45000});
        await boardRow(page, "door_right").getByText("换色", {exact:true}).click();
        const accept = inspector(page).getByRole("checkbox", {name:"采用本件变更"});
        await accept.check();

        await peer.bringToFront();
        await button(workspace(peer), "设置喷涂").click();
        await side(peer, "top", "outer").click();
        await chooseColor(peer, "设置色号", blue);
        await savePlan(peer);

        await page.bringToFront();
        await button(area, "重新预览").click({timeout:45000});
        await button(area, "带入草稿").waitFor();
        await boardRow(page, "door_right").getByText("换色", {exact:true}).click();
        assert.equal(await accept.isChecked(), false);
        await accept.check();
        await button(area, "带入草稿").click();
        const saved = await savePlan(page);
        assert.equal(saved.plan.parts.door_right["door_right:002"], custom);
        assert.deepEqual(Object.values(saved.plan.parts.door), [blue]);
        assert.deepEqual(Object.values(saved.plan.parts.top), [blue]);
    } finally {
        await peer.close();
    }
}

async function verifyFlow(browser, page, link) {
    const area = workspace(page);
    await expectText(page, "[data-coating-total]", "待设置");
    assert.equal(await area.locator("[data-coating-part]").count(), 10);
    await ensureLayout(page);

    await button(area, "套用模板").click();
    const empty = dialog(page, "picker");
    await empty.getByText(/暂无模板/).waitFor();
    assert.ok((await empty.locator(".nd-coating-picker").boundingBox()).width <= 520);
    await button(empty, "取消").click();

    await side(page, "door_right", "inner").click();
    await expectText(page, "[data-coating-focus]", "右门板 · 内侧");
    const innerView = area.locator('.nd-coating-stage[data-coating-view="rear"] canvas');
    await innerView.waitFor();
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const box = await innerView.boundingBox();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await area.locator('.nd-coating-stage[data-coating-hit="door_right:002"]').waitFor();
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
    await expectText(page, "[data-coating-focus]", "右门板 · 内侧");
    assert.equal(await side(page, "door_right", "inner").innerText(), "—");
    await button(area, "设置喷涂").click();
    await button(inspector(page), "选中此面").click();
    await boardRow(page, "door_right").getByText("待选色", {exact:true}).last().waitFor();
    await button(inspector(page), "取消此面").click();
    await boardRow(page, "door_right").getByText("待选面", {exact:true}).waitFor();
    await locatePart(page, "door_right");
    await button(inspector(page), "本件免喷").click();
    await boardRow(page, "door_right").getByText("免喷", {exact:true}).waitFor();

    await area.getByLabel("批量设置外壳主面", {exact:true}).selectOption("outer");
    await area.getByText(/5\s*件\s*·\s*7\s*面/).waitFor();
    await button(area, "选色并带入").click();
    await finishColor(page, light);
    for (const id of ["mount","brace_left","brace_right","brace_left_right","brace_right_right"]) {
        await locatePart(page, id);
        await button(inspector(page), "本件免喷").click();
        await boardRow(page, id).getByText("免喷", {exact:true}).waitFor();
    }
    await side(page, "door_right", "inner").click();
    await chooseColor(page, "选色并喷", blue, "ral 5015");
    const before = await savePlan(page);
    const base = expectedSize(before.geometry);
    assert.equal(before.plan.parts.door_right["door_right:002"], blue);
    assert.ok(Math.abs(before.report.area - base.area) < 1e-9);
    assert.equal(before.report.total, base.total);
    await saveVersion(page, "01");

    await button(area, "另存模板").click();
    const template = dialog(page, "template-save");
    await template.getByLabel("模板名称").fill("AE 双门 · 外浅灰内天蓝");
    await template.getByLabel("喷涂依据（选填）").fill("外壳外侧平光，右门内侧橘纹。");
    await button(template, "保存模板").click();
    await area.getByText("已保存为喷涂模板", {exact:true}).waitFor();

    await button(area, "设置喷涂").click();
    await side(page, "door_right", "inner").click();
    await chooseColor(page, "设置色号", custom, "RAL 9016");
    await boardRow(page, "door_right").getByText("缺价", {exact:true}).waitFor();
    const quoteTabs = page.getByRole("group", {name:"报价页签", exact:true});
    await button(quoteTabs, "辅材").click();
    await button(quoteTabs, "喷涂").click();
    await openCoating(page);
    await expectText(page, "[data-coating-focus]", "右门板 · 内侧");
    await side(page, "door", "outer").click();
    await button(inspector(page), "取消此面").click();
    await boardRow(page, "door").getByText("待选面", {exact:true}).waitFor();
    const handSelected = await savePlan(page);
    await area.getByText("最近核算 V01", {exact:true}).waitFor();
    assert.equal(handSelected.plan.parts.door_right["door_right:002"], custom);
    assert.equal(handSelected.plan.parts.door, undefined);

    await chooseTemplate(page);
    await boardRow(page, "door_right").getByText("换色", {exact:true}).click();
    const adoption = inspector(page).getByRole("checkbox", {name:"采用本件变更"});
    await adoption.waitFor();
    assert.equal(await adoption.isChecked(), false);
    assert.match(await inspector(page).innerText(), /RAL9016[\s\S]*RAL5015/);
    assert.equal(await side(page, "door_right", "inner").innerText(), "RAL9016");
    await expectText(page, "[data-coating-total]", "23.08");
    await shot(page, "AE-202-模板差异");
    await button(area, "带入草稿").click();
    assert.equal((await savePlan(page)).plan.parts.door_right["door_right:002"], custom);
    await expectText(page, "[data-coating-total]", "23.08");
    assert.ok(await button(area, "保存核算版本").isDisabled());
    await area.getByRole("button", {name:/个色价待补/}).click();
    await page.waitForFunction(() => document.querySelectorAll(".nd-coating [data-coating-part]").length === 1);
    await side(page, "door_right", "inner").click();
    await button(area, "查看喷涂费用明细").click();
    const pricing = dialog(page, "price-details");
    await pricing.getByText("待补价", {exact:true}).waitFor();
    await button(pricing, "返回核对").click();
    await expectText(page, "[data-coating-focus]", "右门板 · 内侧");
    await shot(page, "AE-202-缺价处理");

    const costing = await signIn(browser, "costing");
    const newRate = await call(costing, rateModel, "create", [[{color_code:"RAL9016", color_name:"交通白",
        finish:"gloss", price_per_m2:16, source_note:"AE 双门原料参考价"}]]);
    await expectText(page, "[data-coating-total]", base.total.toFixed(2));
    await expectText(page, "[data-coating-focus]", "右门板 · 内侧");
    await call(costing, rateModel, "write", [Array.isArray(newRate) ? newRate : [newRate], {active:false}]);
    await expectText(page, "[data-coating-total]", "23.08");

    await button(area, "设置喷涂").click();
    await chooseColor(page, "设置色号", blue);
    await savePlan(page);
    await button(page, "设计视图").click();
    await button(page, "规格").click();
    const height = page.getByRole("spinbutton", {name:"柜高", exact:true});
    assert.equal(await height.inputValue(), "700");
    await height.fill("800");
    const resized = responseFrom(page, "apply_design");
    await button(page, "保存并预览柜体").click();
    await resized;
    await openCoating(page, link);
    await area.getByText("模型变更，待复核", {exact:true}).waitFor();
    await chooseTemplate(page);
    await button(area, "带入草稿").click();
    const after = await savePlan(page);
    const adjusted = expectedSize(after.geometry);
    assert.equal(after.geometry.dimensions.height, 800);
    assert.ok(Math.abs(after.report.area - adjusted.area) < 1e-9);
    assert.equal(after.report.total, adjusted.total);
    await saveVersion(page, "02");

    await openCoating(page, link);
    await expectText(page, "[data-coating-total]", adjusted.total.toFixed(2));
    await area.getByText("已存 V02", {exact:true}).waitFor();
    await button(area, "查看配色").click();
    await ensureLayout(page);
    await shot(page, "AE-202-整柜喷涂核对");
    await button(area, "核算版本").click();
    const history = dialog(page, "history");
    await expectText(page, "[data-coating-history-total]", "31.78 元/台");
    await history.getByLabel("喷涂核算版次").selectOption({index:1});
    await expectText(page, "[data-coating-history-total]", "28.46 元/台");
    await page.keyboard.press("Escape");
    await history.waitFor({state:"hidden"});

    await page.setViewportSize({width:1280, height:720});
    await side(page, "door_right", "inner").click();
    await expectText(page, "[data-coating-focus]", "右门板 · 内侧");
    await ensureLayout(page);
    await shot(page, "AE-202-右门内侧-1280");
    await verifyConcurrentEdits(page, link);
    return {design:"AE-202", parts:after.geometry.parts.length, base, adjusted, preserved:custom,
        concurrentEdits:true, screenshots:4};
}

async function main() {
    const live = process.argv.includes("--local-smoke");
    if (!live && (!/^nodo_test_\d{14}$/.test(database ?? "") || !password)) {
        throw Error("请用 scripts/nodo.ps1 test nodo_draw_cost -CoatingTemplateBrowser 运行隔离验收。");
    }
    if (!live) fs.mkdirSync(output, {recursive:true});
    const browser = await chromium.launch({channel:"chrome"});
    let page;
    const errors = [];
    try {
        const engineer = live ? await signInRole(browser, "engineering") : await signIn(browser, "engineering");
        const design = (await call(engineer, designModel, "list_designs", [])).find(item => item.source === "AE-202");
        assert.ok(design, "找不到 AE-202");
        const link = origin + "/odoo/technical-workbench?design=" + design.id + "&tab=coating";
        page = await engineer.newPage();
        page.setDefaultTimeout(20000);
        page.on("pageerror", error => errors.push(error.message));
        page.on("console", message => {
            if (message.type() === "error" && /Owl|TypeError|CSS error/i.test(message.text())) errors.push(message.text());
        });
        await openCoating(page, link);
        if (live) {
            await side(page, "door_right", "inner").click();
            await expectText(page, "[data-coating-focus]", "右门板 · 内侧");
            await button(workspace(page), "套用模板").click();
            await dialog(page, "picker").waitFor();
            await button(dialog(page, "picker"), "取消").click();
            assert.deepEqual(errors, []);
            console.log(JSON.stringify({live:true, design:design.id, link}));
        } else {
            const result = await verifyFlow(browser, page, link);
            assert.deepEqual(errors, []);
            console.log(JSON.stringify(result));
        }
    } catch (error) {
        console.error(JSON.stringify({errors, current:page && await workspace(page).allTextContents().catch(() => []),
            dialogs:page && await page.getByRole("dialog").allTextContents()}));
        throw error;
    } finally {
        await browser.close();
    }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
