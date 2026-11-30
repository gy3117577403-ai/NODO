const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");
const {call, signInRole} = require("./verify_sheet_costs.cjs");
const {signIn} = require("./verify_auxiliary_model_prices.cjs");

const local = process.argv.includes("--local");
const origin = "http://127.0.0.1:8079";
const model = "nodo.draw.design";
const output = process.env.NODO_ACCESSORY_QUOTE_SCREENSHOTS || path.resolve(__dirname, "../../docs/验收/附件报价");
const selections = [
    {code:"JN-ATT-010", name:"A3 资料盒", quantity:1, specification:"A3 · 碳钢"},
    {code:"JN-ATT-011", name:"A4 资料盒", quantity:2, specification:"A4 · 碳钢"},
    {code:"JN-ATT-026", name:"壁挂件", quantity:1, specification:"标准规格"},
];
const button = (scope, name) => scope.getByRole("button", {name, exact:true});
const quote = page => page.getByRole("region", {name:"附件核算", exact:true});
const line = (page, code) => quote(page).locator('[data-quote-accessory="' + code + '"]');
const assembly = page => page.getByRole("complementary", {name:"装配", exact:true});

async function designFor(context) {
    const list = await call(context, model, "list_designs", []);
    const original = list.find(item => item.source === "AE-202");
    assert.ok(original, "本机缺少 AE-202");
    if (!local) return original.id;
    const source = "AE-202-附件核对";
    const title = "双开门基础柜";
    const version = "附件核算首版";
    const existing = list.find(item => item.source === source);
    assert.ok(existing, "请先从 AE-202 的工程快照建立独立核对副本");
    assert.equal(existing.name, title);
    assert.equal(existing.source_version, version);
    return existing.id;
}

async function add(page, item) {
    await button(quote(page), "添加附件").click();
    const picker = page.getByRole("dialog").filter({has:page.getByRole("searchbox", {name:"搜索附件型号或规格", exact:true})});
    await picker.getByRole("searchbox", {name:"搜索附件型号或规格", exact:true}).fill(item.code);
    await picker.getByRole("button", {name:new RegExp(item.code)}).click();
    await picker.getByRole("spinbutton", {name:"每台用量", exact:true}).fill(String(item.quantity));
    await button(picker, "加入选配").click();
    await picker.waitFor({state:"hidden"});
    await line(page, item.code).waitFor();
    if (item.amount === null) await line(page, item.code).getByText("待补价", {exact:true}).waitFor();
    else await line(page, item.code).getByText(item.amount.toFixed(2), {exact:true}).waitFor();
}

async function save(page) {
    await button(quote(page), "保存附件选配").click();
    await quote(page).getByText("附件选配已保存并同步到装配", {exact:true}).waitFor();
}

async function verifyAssembly(page, items) {
    await button(quote(page), "查看装配").click();
    for (const [i, item] of items.entries()) {
        const row = assembly(page).getByRole("group", {name:`第${i+1}行 ${item.code}`, exact:true});
        await row.getByText(item.name, {exact:true}).waitFor();
        assert.match(await row.innerText(), new RegExp(`×\\s*${item.quantity}\\s*件`));
        await row.getByText("待工程核对", {exact:true}).waitFor();
    }
}

async function verify() {
    if (!local) assert.match(process.env.NODO_DRAW_BROWSER_DB || "", /^nodo_test_[0-9]{14}$/);
    fs.mkdirSync(output, {recursive:true});
    const browser = await chromium.launch({channel:"chrome"});
    let page;
    try {
        const context = local ? await signInRole(browser, "engineering") : await signIn(browser, "engineering", "accessoryquote");
        const priceRows = await call(context, "nodo.cost.accessory.price", "search_read", [
            [["code", "in", selections.map(item => item.code)], ["unit", "=", "piece"]], ["code", "specification", "price_per_unit"],
        ]);
        const expected = selections.map(item => {
            const price = priceRows.find(row => row.code === item.code && row.specification === item.specification)?.price_per_unit;
            return {...item, price: price > 0 ? price : null, amount: price > 0 ? Number((price * item.quantity).toFixed(2)) : null};
        });
        assert.ok(expected[0].amount > 0 && expected[1].amount > 0);
        assert.equal(expected[2].amount, null);
        const subtotal = Number((expected[0].amount + expected[1].amount).toFixed(2));
        const subtotalText = new RegExp(`^${subtotal.toFixed(2).replace(".", "\\.")}$`);
        const id = await designFor(context);
        const url = origin + `/odoo/technical-workbench?design=${id}&tab=accessories`;
        page = await context.newPage();
        page.setDefaultTimeout(18000);
        const errors = [];
        page.on("pageerror", error => {errors.push(error.message); console.error(error.stack);});
        const record = await call(context, model, "accessory_quote", [[id]]);
        for (const row of record.saved) {
            const item = expected.find(item => item.code === row.code);
            assert.ok(item && row.quantity === item.quantity && row.specification === item.specification && row.source_index === null,
                "AE-202 核对副本中已有其他选配");
        }
        await page.goto(url);
        await quote(page).waitFor();
        assert.equal(await quote(page).locator(".nd-aq-heading").evaluate(node => getComputedStyle(node).display), "flex");
        const pending = expected[2];
        if (record.saved.some(row => row.code === pending.code)) {
            await button(line(page, pending.code), "移除 壁挂件").click();
            await save(page);
        }
        for (const item of expected.slice(0, 2)) {
            if (!record.saved.some(row => row.code === item.code)) await add(page, item);
        }
        await quote(page).locator("[data-accessory-subtotal]").filter({hasText:subtotalText}).waitFor();
        if (await button(quote(page), "保存附件选配").isEnabled()) await save(page);
        assert.equal((await call(context, model, "accessory_quote", [[id]])).total, subtotal);
        await page.screenshot({path:path.join(output, "AE-202-附件39.25元.png"), animations:"disabled"});

        await verifyAssembly(page, expected.slice(0, 2));
        await button(assembly(page), "核对附件选配").click();
        await add(page, pending);
        await quote(page).getByText("1 项待核对", {exact:true}).waitFor();
        await save(page);
        await page.goto(url);
        await quote(page).waitFor();
        await line(page, pending.code).getByText("待补价", {exact:true}).waitFor();
        await quote(page).locator("[data-accessory-subtotal]").filter({hasText:subtotalText}).waitFor();
        const reloaded = await call(context, model, "accessory_quote", [[id]]);
        assert.equal(reloaded.total, null);
        assert.equal(reloaded.subtotal, subtotal);
        assert.equal(reloaded.missing, 1);
        assert.deepEqual(reloaded.rows.map(({code, quantity, specification, price, amount}) => ({code, quantity, specification, price, amount})),
            expected.map(({name, ...item}) => item));
        await page.screenshot({path:path.join(output, "AE-202-缺价保存重开.png"), animations:"disabled"});
        await verifyAssembly(page, expected);
        await page.screenshot({path:path.join(output, "AE-202-附件同步装配.png"), animations:"disabled"});

        assert.deepEqual(errors, []);
        console.log(JSON.stringify({database:local ? "nodo_dev" : "isolated", designId:id, url, eachCabinet:subtotal,
            exactPrice:true, assembly:true, missingPrice:true, reopened:true, output}));
    } catch (error) {
        if (page && process.env.NODO_ACCESSORY_QUOTE_SCREENSHOTS) {
            await page.screenshot({path:path.join(output, "附件报价验收失败.png"), timeout:4000}).catch(() => {});
        }
        throw error;
    } finally {
        await browser.close();
    }
}

verify().catch(error => {console.error(error.stack); process.exitCode = 1;});
