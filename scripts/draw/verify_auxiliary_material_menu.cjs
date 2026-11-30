const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require("playwright");
const {call} = require("./verify_sheet_costs.cjs");
const {signIn} = require("./verify_auxiliary_model_prices.cjs");
const {chooseHeight, openAuxiliary, waitAmount} = require("./verify_auxiliary_cost.cjs");
const {modelBounds} = require("./verify_accessory_library.cjs");

const library = "http://127.0.0.1:8079/odoo/auxiliary-library";
const rateModel = "nodo.cost.auxiliary.price";
const designModel = "nodo.draw.design";
const ring = "30315000020";
const disposable = "N-CLIP-08";
const output = path.resolve(__dirname, "../../docs/验收/辅料档案管理");
const button = (area, name) => area.getByRole("button", {name, exact:true});
const archiveList = page => page.getByRole("complementary", {name:"辅料目录", exact:true});
const row = (page, code) => archiveList(page).locator('[data-material-code="' + code + '"]');
const modelRow = (page, code) => archiveList(page).locator('[data-model-code="' + code + '"]');
const menuFor = page => page.getByRole("menu", {name:"物料档案操作", exact:true});
const menuItem = (menu, name) => menu.getByRole("menuitem", {name, exact:true});
const capture = (page, file) => page.screenshot({path:path.join(output, file), animations:"disabled"});

async function openMenu(page, item) {
    await item.click({button:"right"});
    const menu = menuFor(page);
    await menuItem(menu, "编辑档案").waitFor();
    assert.equal(await menu.evaluate(element => getComputedStyle(element).position), "fixed");
    return menu;
}

async function makeFixtures(admin, tech) {
    const [disposableId, picked, handed, race] = await call(admin, rateModel, "create", [[
        {code:disposable, name:"弹簧固定扣", price_per_unit:2.5},
        {code:"N-MOUNT-14", name:"安装扣件", price_per_unit:3},
        {code:"N-BRACKET-12", name:"侧板支撑件", price_per_unit:6},
        {code:"N-SPACER-16", name:"隔套", price_per_unit:1.8},
    ]]);
    const [design] = (await call(tech, designModel, "list_designs", [])).filter(item => item.source === "AE-202");
    assert.ok(design);
    const before = await call(tech, designModel, "preview_auxiliary_costs", [[design.id]]);
    const current = await call(tech, designModel, "save_auxiliary_choices", [
        [design.id], before.spec_edit, before.revision, {items:[{id:picked, quantity:1}], lock:null},
    ]);
    await call(admin, designModel, "handoff_bom", [{
        source:"AE-MATERIAL-REF", title:"双开门基础柜", kind:"double", width:1000, height:700, depth:300,
        quantity:1, lines:[{code:"n-bracket-12", quantity:1}],
    }]);
    return {disposableId, picked, handed, race, design:design.id, current};
}

async function verifyConcurrentUse(admin, tech, fixtures) {
    const {design, current, race, picked} = fixtures;
    const results = await Promise.allSettled([
        call(tech, designModel, "save_auxiliary_choices", [
            [design], current.spec_edit, current.revision,
            {items:[{id:picked, quantity:1}, {id:race, quantity:1}], lock:null},
        ]),
        call(admin, rateModel, "unlink", [[race]]),
    ]);
    assert.equal(results.filter(result => result.status === "fulfilled").length, 1,
        "同时选用与删除须只有一步成功");
    const after = await call(tech, designModel, "preview_auxiliary_costs", [[design]]);
    const stillExists = await call(admin, rateModel, "search_count", [[["id","=",race]]]);
    assert.equal(after.saved.items.some(item => item.id === race), Boolean(stillExists));
}

async function archivedFilter(page) {
    await button(page, "切换搜索面板").click();
    const filter = page.getByRole("menuitemcheckbox", {name:"已归档", exact:true});
    await filter.click();
    await page.keyboard.press("Escape");
    if (await filter.isVisible()) await button(page, "切换搜索面板").click();
    await filter.waitFor({state:"hidden"});
}

async function verifyDirectory(page, costing) {
    const filters = page.getByRole("group", {name:"标配筛选", exact:true});
    const roles = filter => archiveList(page).locator(`[data-catalog-role="${filter}"]`);
    const lockGroup = page.getByRole("region", {name:"锁具与门控", exact:true});
    const cabinetRule = page.getByRole("region", {name:"AE 柜标配规则", exact:true});
    const price = page.getByRole("region", {name:"当前单价", exact:true});
    const preview = page.getByRole("region", {name:"三维预览", exact:true});
    const rods = ["30199000155", "30199000156"];

    const standardFilter = button(filters, "标配");
    const loadError = page.locator(".o_error_dialog");
    await standardFilter.or(loadError).first().waitFor({timeout:15000}).catch(async error => {
        throw new Error(`${error.message}\n${(await page.locator("body").innerText()).slice(-1400)}`);
    });
    if (await loadError.isVisible()) {
        const details = loadError.locator("summary");
        if (await details.isVisible()) await details.click();
        throw new Error(await loadError.innerText());
    }
    assert.equal(await archiveList(page).locator('[aria-pressed="true"][data-model-code]').count(), 1);
    await standardFilter.click();
    await row(page, "30209000001").first().click();
    assert.equal(await roles("fixed").count(), 2);
    assert.equal(await roles("nonstandard").count(), 0);
    assert.match(await cabinetRule.innerText(), /单开门\s*3 件[\s\S]*双开门\s*6 件/);
    for (const code of rods) assert.equal(await lockGroup.locator(`[data-material-code="${code}"]`).count(), 1);
    const ms821 = modelRow(page, "JN-MS821-PLASTIC");
    assert.equal(await row(page, "30104000002").count(), 2, "同档案的型号和价格只显示一行");
    await ms821.click();
    await cabinetRule.getByText("MS821 · 柜体高 > 800 mm", {exact:true}).waitFor();
    await price.getByText("9.00", {exact:true}).waitFor();
    await preview.getByRole("button", {name:"复位视角", exact:true}).waitFor();
    assert.ok((await modelBounds(page, await preview.locator("canvas").screenshot())).height > 10);
    await capture(page, "辅料分类-条件标配.png");

    const linked = await openMenu(page, ms821);
    await linked.getByText(/30104000002.*普钢配置/).waitFor();
    await linked.getByText(/AE 柜标配规则.*MS821/).waitFor();
    assert.equal(await menuItem(linked, "删除物料").isEnabled(), false);
    await page.keyboard.press("Escape");

    await button(filters, "非标配").click();
    assert.equal(await roles("fixed").count() + await roles("conditional").count(), 0);
    const newRod = modelRow(page, "JN-AE-LOCK-ROD");
    await newRod.click();
    await price.getByText("待补价", {exact:true}).waitFor();
    await cabinetRule.getByText("非标配", {exact:true}).waitFor();
    await preview.getByText("JN-AE-LOCK-ROD · V01", {exact:true}).waitFor();
    await preview.getByRole("button", {name:"复位视角", exact:true}).waitFor();
    await capture(page, "辅料分类-非标配型号.png");
    assert.ok(await button(page, "填写单价").isVisible());

    await button(filters, "全部").click();
    const search = page.locator(".o_searchview_input");
    await search.fill("JN-AE-LOCK-ROD");
    await search.press("Enter");
    await page.locator(".o_searchview_facet").getByText("JN-AE-LOCK-ROD", {exact:true}).waitFor();
    await modelRow(page, "JN-AE-LOCK-ROD").waitFor();
    await ms821.waitFor({state:"hidden"});
    assert.equal(await archiveList(page).locator("[data-catalog-role]").count(), 1);
    await page.goto(library);

    await modelRow(costing, "JN-MS821-PLASTIC").click();
    await costing.getByText("三维预览限技术岗位和管理员", {exact:true}).waitFor();
    await costing.getByRole("region", {name:"AE 柜标配规则"}).getByText("条件标配", {exact:true}).waitFor();
}

async function verifyAeHeights(work, design) {
    await openAuxiliary(work, `http://127.0.0.1:8079/odoo/technical-workbench?design=${design}`);
    const standard = work.getByRole("table", {name:"标配辅材", exact:true});
    for (const [height, expected, amount] of [[800, ["30102000002"], "24.20"],
        [801, ["30104000002", "30199000155", "30199000156"], "39.60"]]) {
        await chooseHeight(work, height);
        await waitAmount(work, "[data-aux-standard-subtotal]", amount);
        const codes = await standard.locator("[data-aux-code]").evaluateAll(items => items.map(item => item.dataset.auxCode));
        assert.deepEqual(codes.filter(code => !["30209000001", "30215000004"].includes(code)), expected);
    }
}

async function verify() {
    assert.ok(/^nodo_test_[0-9]{14}$/.test(process.env.NODO_DRAW_BROWSER_DB), "只在一次性验收库执行");
    const browser = await chromium.launch({channel:"chrome"});
    try {
        const [admin, tech, costing] = await Promise.all(["admin", "engineering", "costing"].map(role => signIn(browser, role)));
        const fixtures = await makeFixtures(admin, tech);
        const [page, techPage, costPage] = await Promise.all([admin.newPage(), tech.newPage(), costing.newPage()]);
        const work = await tech.newPage();
        const errors = [];
        for (const tab of [page, techPage, costPage, work]) tab.on("pageerror", error => {
            errors.push(error.message);
            console.error(error.stack || error.message);
            if (error.cause) console.error(error.cause);
        });
        await Promise.all([page.goto(library), techPage.goto(library), costPage.goto(library)]);
        await verifyDirectory(page, costPage);
        await verifyAeHeights(work, fixtures.design);
        for (const [tab, role] of [[techPage, tech], [costPage, costing]]) {
            await row(tab, disposable).click({button:"right"});
            assert.equal(await menuFor(tab).count(), 0);
            await assert.rejects(call(role, rateModel, "auxiliary_material_management", [[fixtures.disposableId]]), /仅管理员/);
        }

        await row(page, ring).filter({hasText:"普钢配置"}).click();
        let menu = await openMenu(page, row(page, ring).filter({hasText:"不锈钢配置"}));
        await menu.getByText(/30315000020.*不锈钢配置/).waitFor();
        await menu.getByText(/AE 柜标配规则.*吊环/).waitFor();
        assert.equal(await menuItem(menu, "删除物料").isEnabled(), false);
        assert.equal(await menuItem(menu, "归档").isEnabled(), false);
        await capture(page, "吊环在用物料右键菜单.png");
        await page.keyboard.press("Escape");
        await menu.waitFor({state:"hidden"});

        for (const [code, reason] of [["N-MOUNT-14", /已保存自选/], ["N-BRACKET-12", /交接清单/]]) {
            menu = await openMenu(page, row(page, code));
            await menu.getByText(reason).waitFor();
            assert.equal(await menuItem(menu, "删除物料").isEnabled(), false);
            await page.keyboard.press("Escape");
            await menu.waitFor({state:"hidden"});
        }
        await assert.rejects(call(admin, rateModel, "unlink", [[fixtures.picked]]), /已保存自选/);
        await assert.rejects(call(admin, rateModel, "write", [[fixtures.handed], {active:false}]), /交接清单/);
        await assert.rejects(call(costing, rateModel, "write", [[fixtures.disposableId], {active:false}]), /仅管理员/);

        menu = await openMenu(page, row(page, disposable));
        await menuItem(menu, "编辑档案").click();
        const form = page.locator(".o_dialog .o_form_view");
        const input = form.locator('[name="name"] input');
        await input.fill("弹簧固定扣 · 加厚");
        await form.locator('[name="directory_category"] .o_select_menu_toggler').click();
        await page.locator(".o_field_selection_menu:visible").getByText("吊装与固定", {exact:true}).click();
        await page.locator(".o_form_button_save:visible").click();
        await form.waitFor({state:"hidden"});
        await row(page, disposable).getByText("弹簧固定扣 · 加厚", {exact:true}).waitFor();
        assert.equal(await page.getByRole("region", {name:"吊装与固定"}).locator(`[data-material-code="${disposable}"]`).count(), 1);

        menu = await openMenu(page, row(page, disposable));
        assert.ok(await menuItem(menu, "归档").isEnabled());
        await menuItem(menu, "归档").click();
        await row(page, disposable).waitFor({state:"hidden"});
        await page.getByText("物料已归档。", {exact:true}).waitFor();
        let [item] = await call(admin, rateModel, "read", [[fixtures.disposableId], ["active", "name"]]);
        assert.equal(item.active, false);
        await archivedFilter(page);
        menu = await openMenu(page, row(page, disposable));
        assert.ok(await menuItem(menu, "恢复").isEnabled());
        await menuItem(menu, "恢复").click();
        await row(page, disposable).waitFor({state:"hidden"});
        await page.getByText("物料已恢复。", {exact:true}).waitFor();
        [item] = await call(admin, rateModel, "read", [[fixtures.disposableId], ["active", "name"]]);
        assert.deepEqual([item.active, item.name], [true, "弹簧固定扣 · 加厚"]);

        await page.goto(library);
        menu = await openMenu(page, row(page, disposable));
        assert.ok(await menuItem(menu, "删除物料").isEnabled());
        await menuItem(menu, "删除物料").click();
        const confirm = page.locator(".o_dialog .modal-content:visible").filter({hasText:"删除后无法恢复"});
        await confirm.getByText(/弹簧固定扣.*N-CLIP-08/).waitFor();
        await button(confirm, "取消").click();
        await confirm.waitFor({state:"hidden"});
        assert.equal(await call(admin, rateModel, "search_count", [[["id","=",fixtures.disposableId]]]), 1);
        menu = await openMenu(page, row(page, disposable));
        await menuItem(menu, "删除物料").click();
        await confirm.getByText(/弹簧固定扣.*N-CLIP-08/).waitFor();
        await capture(page, "无引用物料删除确认.png");
        await button(confirm, "删除物料").click();
        await confirm.waitFor({state:"hidden"});
        await row(page, disposable).waitFor({state:"hidden"});
        assert.equal(await call(admin, rateModel, "search_count", [[["id","=",fixtures.disposableId]]],
            {context:{active_test:false}}), 0);
        await verifyConcurrentUse(admin, tech, fixtures);
        assert.deepEqual(errors, []);
        console.log(JSON.stringify({directory:true, standard800:24.2, standard801:39.6, exactModelSearch:true,
            modelPreview:true, categoryEdit:true, menu:true, sameCodeVariants:true, edit:true, archive:true, restore:true,
            deleteUnused:true, references:["标准规则", "已保存自选", "交接清单"], permissions:true, concurrentReference:true}));
    } finally {
        await browser.close();
    }
}

verify().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
