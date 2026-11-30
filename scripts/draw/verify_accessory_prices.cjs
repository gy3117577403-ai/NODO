const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");
const {call} = require("./verify_sheet_costs.cjs");
const {signIn} = require("./verify_auxiliary_model_prices.cjs");
const {modelBounds} = require("./verify_accessory_library.cjs");

const origin = "http://127.0.0.1:8079";
const library = origin + "/odoo/accessory-price-library";
const priceModel = "nodo.cost.accessory.price";
const designModel = "nodo.draw.design";
const baseCode = "JN-FIXED-BASE";
const output = process.env.NODO_ACCESSORY_PRICE_SCREENSHOTS || path.resolve(__dirname, "../../docs/验收/附件价格库");
const button = (area, name) => area.getByRole("button", {name, exact:true});
const directory = page => page.getByRole("complementary", {name:"附件目录", exact:true});
const row = (page, code=baseCode) => directory(page).locator('[data-accessory-code="' + code + '"]');
const detail = page => page.getByRole("complementary", {name:"附件价格详情", exact:true});
const currentPrice = page => detail(page).getByRole("region", {name:"当前单价", exact:true});
const preview = page => page.getByRole("region", {name:"附件三维预览", exact:true});
const capture = (page, file) => page.screenshot({path:path.join(output, file), animations:"disabled"});

async function openLibrary(page, url=library) {
    await page.goto(url);
    const error = page.locator(".o_error_dialog");
    await directory(page).or(error).first().waitFor({timeout:18000});
    if (await error.isVisible()) {
        const summary = error.locator("summary");
        if (await summary.isVisible()) await summary.click();
        throw new Error(await error.innerText());
    }
    await row(page).first().waitFor();
}

async function captureMesh(page, filename) {
    await button(preview(page), "复位视角").waitFor();
    assert.ok((await modelBounds(page, await preview(page).locator("canvas").screenshot())).height > 10);
    await capture(page, filename);
}

async function enterPrice(page, action, specification, amount, filename) {
    await button(detail(page), action).click();
    const dialog = page.getByRole("dialog").filter({has:page.locator(".nd-ap-content")});
    await dialog.getByRole("heading", {name:"固定底座", exact:true}).waitFor();
    const spec = dialog.getByRole("textbox", {name:"采购规格", exact:true});
    assert.equal(await spec.isEditable(), true);
    await spec.fill(specification);
    await dialog.locator('select[name="unit"]').selectOption("set");
    await dialog.getByRole("spinbutton", {name:/单价/}).fill(String(amount));
    await dialog.getByRole("textbox", {name:"价格依据", exact:true}).fill("样件参考报价");
    if (filename) await capture(page, filename);
    const result = page.waitForResponse(response => response.url().endsWith("/save_accessory_price"));
    await button(dialog, "保存单价").click();
    const body = await (await result).json();
    assert.ok(Number.isInteger(body.result), body.error?.data?.message);
    await dialog.waitFor({state:"hidden"});
    return body.result;
}

async function setConditional(admin, rateId) {
    const pricedRow = row(admin).filter({hasText:"标准规格"});
    await pricedRow.click({button:"right"});
    const menu = admin.getByRole("menu", {name:"附件档案操作", exact:true});
    await menu.getByRole("menuitem", {name:"编辑档案", exact:true}).click();
    const form = admin.locator(".o_dialog .o_form_view");
    await form.locator('[name="standard_role"] .o_select_menu_toggler').click();
    await admin.locator(".o_field_selection_menu:visible").getByText("条件标配", {exact:true}).click();
    await form.locator('[name="selection_note"] input').fill("按柜体底座配置选用");
    await admin.locator(".o_form_button_save:visible").click();
    await form.waitFor({state:"hidden"});
    await detail(admin).getByText("条件标配", {exact:true}).waitFor();
    const filters = admin.getByRole("combobox", {name:"标配筛选", exact:true});
    await filters.selectOption("standard");
    await row(admin, "FC-CORNER-2020").waitFor({state:"hidden"});
    assert.equal(await directory(admin).locator("[data-accessory-code]").count(), 1);
    assert.equal(await pricedRow.getAttribute("data-rate-id"), String(rateId));
    await filters.selectOption("all");
    await pricedRow.click({button:"right"});
    await menu.getByRole("menuitem", {name:"归档价格", exact:true}).click();
    await pricedRow.getByText("价格已归档", {exact:true}).waitFor();
    await pricedRow.click({button:"right"});
    await menu.getByRole("menuitem", {name:"恢复价格", exact:true}).click();
    await pricedRow.getByText("100.00 元 / 套", {exact:true}).waitFor();
}

async function verifyDeletion(admin, standardId, alternateId) {
    const menu = admin.getByRole("menu", {name:"附件档案操作", exact:true});
    const remove = menu.getByRole("menuitem", {name:"删除价格档案", exact:true});
    await row(admin, "EX-COVER").click({button:"right"});
    const references = menu.getByLabel("引用原因", {exact:true});
    await references.getByText("1 份柜体交接清单使用此型号", {exact:true}).waitFor();
    assert.equal(await remove.isDisabled(), true);
    assert.equal(await menu.getByRole("menuitem", {name:"归档价格", exact:true}).isDisabled(), true);
    assert.equal(await menu.getByRole("menuitem", {name:"编辑档案", exact:true}).isEnabled(), true);
    await capture(admin, "附件档案-在用保护.png");
    await admin.keyboard.press("Escape");
    await admin.getByRole("searchbox", {name:"搜索附件名称、型号或规格", exact:true}).fill(baseCode);

    const rateRow = id => row(admin).and(admin.locator(`[data-rate-id="${id}"]`));
    const confirm = admin.getByRole("dialog").filter({hasText:"删除后无法恢复。"});
    await rateRow(alternateId).click({button:"right"});
    await remove.click();
    assert.match(await confirm.innerText(), /JN-FIXED-BASE · 不锈钢/);
    await capture(admin, "附件档案-删除确认.png");
    await button(confirm, "取消").click();
    await confirm.waitFor({state:"hidden"});
    await rateRow(alternateId).getByText("135.00 元 / 套", {exact:true}).waitFor();

    for (const id of [alternateId, standardId]) {
        await rateRow(id).click({button:"right"});
        await remove.click();
        await button(confirm, "删除价格档案").click();
        await confirm.waitFor({state:"hidden"});
        await rateRow(id).waitFor({state:"detached"});
        if (id === alternateId) await rateRow(standardId).getByText("100.00 元 / 套", {exact:true}).waitFor();
    }
    await openLibrary(admin);
    await row(admin).click();
    assert.equal(await row(admin).count(), 1);
    assert.equal(await row(admin).getAttribute("data-rate-id"), null);
    await currentPrice(admin).getByText("待补价", {exact:true}).waitFor();
    await button(preview(admin), "复位视角").waitFor();
    await row(admin).click({button:"right"});
    await menu.getByRole("menuitem", {name:"建立档案", exact:true}).waitFor();
    assert.equal(await remove.count(), 0);
}

async function verifyWorkbench(tab, context) {
    const [design] = (await call(context, designModel, "list_designs", [])).filter(item => item.source === "AE-202");
    assert.ok(design);
    const before = await call(context, designModel, "workspace", [[design.id]]);
    await tab.goto(origin + "/odoo/technical-workbench?design=" + design.id);
    const quote = button(tab, "报价");
    await quote.waitFor();
    assert.equal(await quote.evaluate(node => node.previousElementSibling.textContent.trim()), "装配");
    assert.equal(await button(tab, "附件库").count(), 0);
    assert.equal(await tab.locator(".o_menu_sections").getByText("附件库", {exact:true}).count(), 0);
    await quote.click();
    await tab.getByRole("group", {name:"报价页签", exact:true}).waitFor();
    await button(tab, "设计视图").click();
    await button(tab, "装配").click();
    await button(tab, "第1行从附件库选用").click();
    const picker = tab.locator(".nd-library-picker");
    await picker.getByRole("searchbox", {name:"搜索附件库", exact:true}).waitFor();
    await picker.locator(".nd-library-item").filter({hasText:baseCode}).click();
    await picker.getByText("待工程核对，暂不可安装", {exact:true}).waitFor();
    assert.equal(await button(picker, "应用到本行").isEnabled(), false);
    await picker.locator(".nd-library-item").filter({hasText:"EX-COVER"}).click();
    await button(picker.getByRole("group", {name:"选型安装面"}), "顶板").click();
    await button(picker, "应用到本行").click();
    await button(tab, "第1行从附件库选用").getByText("平板防尘罩", {exact:true}).waitFor();
    const after = await call(context, designModel, "workspace", [[design.id]]);
    assert.deepEqual(after.library, before.library);
    assert.equal(after.edit_number, before.edit_number);
}

async function verify() {
    assert.ok(/^nodo_test_[0-9]{14}$/.test(process.env.NODO_DRAW_BROWSER_DB), "只在一次性验收库执行");
    fs.mkdirSync(output, {recursive:true});
    const browser = await chromium.launch({channel:"chrome"});
    try {
        const [eng, cost, admin] = await Promise.all(["engineering", "costing", "admin"].map(role =>
            signIn(browser, role, "accessoryprice")));
        const [tech, book, administrator, work] = await Promise.all([eng.newPage(), cost.newPage(), admin.newPage(), eng.newPage()]);
        const errors = [];
        for (const page of [tech, book, administrator, work]) page.on("pageerror", error => {
            errors.push(error.message);
            console.error(error.stack || error.message);
        });
        await Promise.all([openLibrary(tech), openLibrary(book)]);
        await tech.locator(".o_menu_sections").getByText("附件价格库", {exact:true}).waitFor();
        assert.equal(await tech.getByRole("region", {name:"样件", exact:true}).locator("[data-accessory-code]").count(), 2);
        await row(tech).click();
        await currentPrice(tech).getByText("待补价", {exact:true}).waitFor();
        await detail(tech).getByText("待工程核对", {exact:true}).waitFor();
        await detail(tech).getByText("模型档案与安装依据", {exact:true}).click();
        await detail(tech).getByText("接入时间", {exact:true}).waitFor();
        await captureMesh(tech, "固定底座-待补价.png");
        assert.equal(await button(detail(tech), "填写单价").count(), 0);

        await row(book).click();
        await preview(book).getByText("三维预览限技术岗位和管理员", {exact:true}).waitFor();
        await row(book).click({button:"right"});
        assert.equal(await book.getByRole("menu", {name:"附件档案操作"}).count(), 0);
        const rateId = await enterPrice(book, "填写单价", "标准规格", 100, "固定底座-填写单价.png");
        await openLibrary(book);
        await row(book).filter({hasText:"标准规格"}).click();
        await currentPrice(book).getByText("100.00", {exact:true}).waitFor();
        assert.equal(await row(book).getAttribute("data-rate-id"), String(rateId));
        const alternate = await enterPrice(book, "新增规格", "不锈钢", 135);
        assert.notEqual(rateId, alternate);
        await row(book).filter({hasText:"不锈钢"}).getByText("135.00 元 / 套", {exact:true}).waitFor();
        const query = book.getByRole("searchbox", {name:"搜索附件名称、型号或规格", exact:true});
        await query.fill("不锈钢");
        await row(book, "FC-CORNER-2020").waitFor({state:"hidden"});
        assert.equal(await directory(book).locator("[data-accessory-code]").count(), 1);
        await currentPrice(book).getByText("135.00", {exact:true}).waitFor();

        await openLibrary(administrator, origin + "/odoo/accessory-library");
        await administrator.waitForURL("**/accessory-price-library");
        await setConditional(administrator, rateId);
        await openLibrary(tech);
        await row(tech).filter({hasText:"标准规格"}).click();
        await currentPrice(tech).getByText("100.00", {exact:true}).waitFor();
        await captureMesh(tech, "固定底座-单价和三维.png");
        await verifyWorkbench(work, eng);
        await verifyDeletion(administrator, rateId, alternate);
        assert.deepEqual(errors, []);
        console.log(JSON.stringify({migratedMenu:true, legacyRoute:true, preview:true, sampleRows:2, reopenedPrice:100,
            independentSpecification:135, roleFiltering:true, adminArchiveRestore:true, workbenchBOM:true, quoteEntry:true,
            referenceProtection:true, cancelDeletion:true, independentDeletion:true, modelReturnsToPending:true}));
    } finally {
        await browser.close();
    }
}

verify().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
