const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require("playwright");
const {call} = require("./verify_sheet_costs.cjs");
const {openAuxiliary, waitAmount, waitTotal} = require("./verify_auxiliary_cost.cjs");
const {modelBounds} = require("./verify_accessory_library.cjs");

const origin = "http://127.0.0.1:8079";
const library = origin + "/odoo/auxiliary-library";
const database = process.env.NODO_DRAW_BROWSER_DB;
const password = process.env.NODO_DRAW_BROWSER_PASSWORD;
const output = path.resolve(__dirname, "../../docs/验收/京能AE-202模型");
const priceModel = "nodo.cost.auxiliary.price";
const ring = "JN-AE-EYE-BOLT";
const pending = [ring, "JN-AE-HINGE", "JN-AE-HINGE-PLATE", "JN-AE-LOCK-ROD"];
const button = (area, name) => area.getByRole("button", {name, exact:true});
const row = (page, code) => page.getByRole("complementary", {name:"辅料目录", exact:true})
    .locator('[data-model-code="' + code + '"]');
const capture = (page, name) => page.screenshot({path:path.join(output, name), animations:"disabled"});

async function signIn(browser, role, accountPrefix="auxpricing") {
    const context = await browser.newContext({viewport:{width:1655, height:881}});
    const response = await context.request.post(origin + "/web/session/authenticate", {data:{
        jsonrpc:"2.0", method:"call", id:1, params:{db:database, login:accountPrefix + "." + role + "@nodo.test", password},
    }});
    const body = await response.json();
    if (body.error) throw Error(body.error.data?.message || body.error.message);
    assert.equal(body.result.db, database);
    assert.ok(body.result.uid);
    return context;
}

async function priceEditor(page, name) {
    await button(page, name).click();
    const dialog = page.locator(".nd-aux-model-price-dialog");
    await dialog.getByRole("heading", {name:"吊环 · 4568.000", exact:true}).waitFor();
    assert.equal(await dialog.locator(".nd-ap-fields").evaluate(element => getComputedStyle(element).display),
        "grid", "型号价格弹窗样式应已加载");
    return dialog;
}

async function savePrice(page, dialog) {
    const response = page.waitForResponse(item => item.url().endsWith("/save_auxiliary_model_price"));
    await button(dialog, "保存单价").click();
    const result = await (await response).json();
    assert.ok(!result.error, result.error?.data?.message);
    await dialog.waitFor({state:"hidden"});
    return result.result;
}

async function verify() {
    assert.ok(/^nodo_test_[0-9]{14}$/.test(database) && password, "请从一次性测试库入口运行");
    const browser = await chromium.launch({channel:"chrome"});
    try {
        const [costing, engineering, admin] = await Promise.all(
            ["costing", "engineering", "admin"].map(role => signIn(browser, role)),
        );
        const [book, tech, work, adminBook] = await Promise.all(
            [costing.newPage(), engineering.newPage(), engineering.newPage(), admin.newPage()],
        );
        const errors = [];
        for (const page of [book, tech, work, adminBook]) page.on("pageerror", error => errors.push(error.message));
        await Promise.all([book.goto(library), tech.goto(library), adminBook.goto(library)]);
        for (const code of pending) {
            await row(book, code).getByText("待补价", {exact:true}).waitFor();
        }
        assert.equal(await book.getByRole("complementary", {name:"辅料目录", exact:true}).locator("[data-model-code]").count(), 9);
        await row(book, "JN-MS821-PLASTIC").getByText("9.00 元 / 件", {exact:true}).waitFor();
        await row(tech, ring).click();
        const preview = tech.getByRole("region", {name:"三维预览", exact:true});
        const canvas = preview.locator("canvas");
        await canvas.waitFor();
        await tech.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
        assert.ok((await modelBounds(tech, await canvas.screenshot())).height > 10);
        assert.equal(await button(tech, "填写单价").count(), 0);
        assert.equal(await button(adminBook, "关联物料").count(), 0);

        const rates = () => call(costing, priceModel, "search_read",
            [[["code","=","30315000020"]]], {fields:["code", "variant", "price_per_unit"]});
        const originalRates = await rates();
        assert.equal(originalRates.length, 2);
        const [design] = (await call(engineering, "nodo.draw.design", "list_designs", [])).filter(d => d.source === "AE-202");
        assert.ok(design);
        const calc = () => call(engineering, "nodo.draw.design", "preview_auxiliary_costs", [[design.id]]);
        const original = await calc();
        assert.equal(original.total, 24.2, JSON.stringify({missing:original.missing, issues:original.issues, optional:original.optional}));
        const workUrl = origin + "/odoo/technical-workbench?design=" + design.id;
        await openAuxiliary(work, workUrl);
        await waitTotal(work, "24.20");

        await row(adminBook, ring).click();
        const proof = await priceEditor(adminBook, "填写单价");
        await proof.locator('select[name="unit"]').selectOption("piece");
        await proof.getByRole("spinbutton", {name:/单价/}).fill("3.00");
        await capture(adminBook, "辅料库-吊环型号填价.png");
        await button(proof, "取消").click();
        await proof.waitFor({state:"hidden"});

        await row(book, ring).click();
        await book.getByText("三维预览限技术岗位和管理员", {exact:true}).waitFor();
        let dialog = await priceEditor(book, "填写单价");
        assert.equal(await button(dialog, "保存单价").isEnabled(), false);
        await dialog.locator('select[name="unit"]').selectOption("piece");
        await dialog.getByRole("spinbutton", {name:/单价/}).fill("3");
        await dialog.getByRole("textbox", {name:"价格依据", exact:true}).fill("AE-202 型号参考价");
        const id = await savePrice(book, dialog);
        assert.ok(Number.isInteger(id) && id > 0);
        await row(book, ring).getByText("3.00 元 / 件", {exact:true}).waitFor();
        await book.reload();
        await row(book, ring).click();
        await book.getByRole("complementary", {name:"辅料型号摘要", exact:true}).getByText("3.00", {exact:true}).waitFor();
        for (const code of pending.filter(code => code !== ring)) {
            await row(book, code).getByText("待补价", {exact:true}).waitFor();
        }
        assert.deepEqual(await rates(), originalRates);

        await button(work, "添加辅材").click();
        const drawer = work.getByRole("region", {name:"选料抽屉"});
        await drawer.getByRole("searchbox", {name:"搜索物料名称或编码"}).fill(ring);
        await drawer.locator('[data-picker-code="' + ring + '"]').click();
        await drawer.getByRole("spinbutton", {name:"添加的每台用量"}).fill("2");
        await waitAmount(work, "[data-picker-amount]", "6.00 元/台");
        await button(work, "加入清单").click();
        await drawer.waitFor({state:"hidden"});
        await waitTotal(work, "30.20");
        await button(work, "保存辅材选配").click();
        await work.getByText("辅材选配已保存", {exact:true}).waitFor();
        await openAuxiliary(work, workUrl);
        await waitTotal(work, "30.20");
        const option = work.getByRole("table", {name:"自选辅材"}).locator('[data-aux-code="' + ring + '"]');
        await option.getByText("吊环 · 4568.000", {exact:true}).waitFor();
        const priced = (await calc()).optional.find(item => item.code === ring);
        assert.deepEqual([priced.rate_id, priced.quantity, priced.price, priced.amount], [id, 2, 3, 6]);
        await capture(work, "AE-202-吊环自选取价.png");

        dialog = await priceEditor(book, "编辑单价");
        assert.equal(await dialog.getByRole("textbox", {name:"计价单位", exact:true}).inputValue(), "件");
        await dialog.getByRole("spinbutton", {name:/单价/}).fill("");
        assert.equal(await savePrice(book, dialog), id);
        await row(book, ring).getByText("待补价", {exact:true}).waitFor();
        await option.getByText("待补价", {exact:true}).waitFor();
        const unpriced = await calc();
        assert.equal(unpriced.total, null);
        assert.equal(unpriced.known_subtotal, 24.2);
        assert.equal(unpriced.optional.find(item => item.code === ring).issue, "待补价");
        assert.deepEqual(await rates(), originalRates);
        assert.deepEqual(errors, []);
        console.log(JSON.stringify({model:ring, rows:9, pendingInitially:pending.length, originalTotal:24.2,
            quantity:2, price:3, lineAmount:6, total:30.2, reopened:true, restoredUnpriced:true, originalRatesPreserved:true}));
    } finally {
        await browser.close();
    }
}

if (require.main === module) {
    verify().catch(error => {
        console.error(error);
        process.exitCode = 1;
    });
}

module.exports = {signIn};
