const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { action, signIn } = require("./verify_ae_quote.cjs");
const { button } = require("./verify_sale_labor_freight.cjs");
const { call } = require("./verify_sheet_costs.cjs");
const { releaseEngineeringRevision, changeHole, setChecks, rememberJobFolders } = require("./verify_engineering_release.cjs");

const origin = "http://127.0.0.1:8079";
const handoffModel = "nodo.contract.handoff";
const releaseModel = "nodo.draw.order.release";
const flowModel = "nodo.supply.engineering";
const materialModel = `${flowModel}.material`;
const transferModel = `${flowModel}.version`;
const purchaseModel = "purchase.order";
const flowUrl = id => `${origin}/odoo/engineering-procurement/${id}`;
const releaseUrl = id => `${origin}/odoo/engineering-releases/${id}`;
const field = (page, name) => page.locator(`[name="${name}"]`);
const dateAfter = days => new Date(Date.now() + 8 * 3600000 + days * 86400000).toISOString().slice(0, 10);

async function one(ctx, model, domain, fields) {
    const rows = await call(ctx, model, "search_read", [domain, fields]);
    assert.equal(rows.length, 1, `${model} ${JSON.stringify(domain)}`);
    return rows[0];
}

async function read(ctx, model, id, fields) {
    return (await call(ctx, model, "read", [[id], fields]))[0];
}

async function save(page, model) {
    const pending = page.waitForResponse(r => r.ok() && r.url().includes(`/call_kw/${model}/web_save`));
    await page.locator('.o_form_status_indicator .o_form_button_save').click();
    const { error } = await (await pending).json();
    assert.ok(!error, error?.data?.message);
}

async function detail(page, flow, code) {
    await page.goto(flowUrl(flow));
    const row = page.getByRole("row").filter({ has: page.getByRole("cell", { name: code, exact: true }) });
    await row.locator('button[name="action_open_detail"]').click();
    await page.locator('.nd-supply-material').waitFor();
}

async function nextVersion(engineeringPage, previous, handoff, name) {
    await engineeringPage.goto(releaseUrl(previous));
    await button(engineeringPage, "新建改版").click();
    await field(engineeringPage, "name").getByText(name, { exact: true }).waitFor();
    return (await one(engineeringPage.context(), releaseModel,
        [['handoff_id', '=', handoff], ['name', '=', name]], ["name"])).id;
}

async function sendToPurchase(leadPage, buyerPage, id, flow) {
    const lead = leadPage.context();
    const buyer = buyerPage.context();
    await leadPage.goto(releaseUrl(id));
    await action(leadPage, "移交采购", "action_transfer_purchase");
    await leadPage.locator('.nd-supply-engineering').waitFor();
    const repeat = await Promise.all([call(lead, releaseModel, "action_transfer_purchase", [[id]]),
        call(lead, releaseModel, "action_transfer_purchase", [[id]])]);
    assert.deepEqual(repeat.map(item => item.res_id), [flow, flow]);
    const current = await read(buyer, flowModel, flow, ["current_transfer_id"]);
    const versions = await call(buyer, transferModel, "search_read", [[['flow_id', '=', flow]], ["name"]]);
    assert.equal(versions.filter(item => item.id === current.current_transfer_id[0]).length, 1);
    await buyerPage.goto(flowUrl(flow));
    await action(buyerPage, "接收采购交接", "action_receive_transfer");
    await field(buyerPage, "state").getByText("已接收", { exact: true }).waitFor();
    return { id: current.current_transfer_id[0], count: versions.length };
}

async function createPurchase(page, flow, code, expectedQty) {
    await detail(page, flow, code);
    const pending = page.waitForResponse(r => r.ok() && r.url().endsWith('/action_create_purchase_draft'));
    await button(page, "按缺口生成采购草稿").click();
    const { result, error } = await (await pending).json();
    assert.ok(!error, error?.data?.message);
    await field(page, "nodo_origin_version").waitFor();
    const order = await read(page.context(), purchaseModel, result.res_id, ["name", "order_line", "nodo_origin_version", "state"]);
    const line = await read(page.context(), 'purchase.order.line', order.order_line[0], ["product_qty"]);
    assert.deepEqual([order.state, order.order_line.length, line.product_qty], ["draft", 1, expectedQty]);
    return { ...order, url: page.url() };
}

async function confirmPurchase(buyerPage, engineeringPage, purchase) {
    await assert.rejects(call(buyerPage.context(), purchaseModel, "button_confirm", [[purchase.id]]), /核对采购规格/);
    await engineeringPage.goto(purchase.url);
    await action(engineeringPage, "确认规格已核对", "action_nodo_review_specs");
    await buyerPage.reload();
    await action(buyerPage, "确认采购单", "button_confirm");
    assert.equal((await read(buyerPage.context(), purchaseModel, purchase.id, ["state"])).state, "purchase");
}

async function verifyEngineeringProcurement({ browser, salesPage, engineeringPage, order, capture }) {
    const engineering = engineeringPage.context();
    const lead = await signIn(browser, "release");
    const buyer = await signIn(browser, "buyer");
    const leadPage = await lead.newPage();
    const buyerPage = await buyer.newPage();
    for (const page of [leadPage, buyerPage]) page.setDefaultTimeout(16000);
    const handoff = await one(engineering, handoffModel, [['order_reference', '=', order.name]], ["drawing_revision", "quote_reference"]);
    assert.deepEqual([handoff.drawing_revision, handoff.quote_reference], ["B1", `${order.name} / V2`]);
    await engineeringPage.goto(`${origin}/odoo/order-handoffs/${handoff.id}`);
    await action(engineeringPage, "接收交接", "action_receive");
    const flow = await one(buyer, flowModel, [['order_reference', '=', order.name]], ["state"]);
    assert.equal(flow.state, "tracking");
    await button(engineeringPage, "打开订单工程副本").click();
    await engineeringPage.waitForURL(/\/technical-workbench\?design=\d+/);
    const design = Number(new URL(engineeringPage.url()).searchParams.get("design"));
    try {
        await button(engineeringPage.locator('.nd-workbar'), "技术校核").click();
        await engineeringPage.locator('.nd-order-release-form').waitFor();
        const v01 = (await one(engineering, releaseModel, [['handoff_id', '=', handoff.id]], ["name"])).id;
        await changeHole(engineering, design, 92);
        await releaseEngineeringRevision({ engineeringPage, leadPage, id: v01, revision: "V01", holeU: 92 });
        const v02 = await nextVersion(engineeringPage, v01, handoff.id, "V02");
        await changeHole(engineering, design, 112);
        const vendor = await one(buyer, "res.partner", [['name', '=', '澄野物料']], ["name"]);
        const getMaterial = code => one(buyer, materialModel, [['flow_id', '=', flow.id], ['code', '=', code]], ["name", "required_qty", "status"]);
        for (const [missing, code, name, leadDays, screenshot] of [
            ["a4", "JN-ATT-011", "A4 资料盒", 21, "01-A4待核对可跟进"],
            ["ms821", "30104000002", "MS821 锁具", 12, "02-MS821待核对可跟进"],
        ]) {
            await setChecks(engineering, v02, missing, 112);
            const item = await getMaterial(code);
            assert.equal(item.status, "待工程校核");
            const unaffected = await getMaterial(missing === 'a4' ? '30104000002' : 'JN-ATT-011');
            assert.notEqual(unaffected.status, "待工程校核");
            await call(buyer, materialModel, "write", [[item.id], { supplier_id: vendor.id, needed_on: dateAfter(18),
                follow_on: dateAfter(2), buffer_days: 2 }]);
            await detail(buyerPage, flow.id, code);
            await field(buyerPage, "lead_days").locator('input').fill(String(leadDays));
            await field(buyerPage, "lead_confirmed").locator('input[type=checkbox]').check();
            await field(buyerPage, "lead_basis").locator('textarea').fill(`澄野物料回复预计 ${leadDays} 天到厂。工程核对期间持续跟进。`);
            await save(buyerPage, materialModel);
            assert.equal((await read(buyer, materialModel, item.id, ["due_on"])).due_on, dateAfter(18 - leadDays - 2));
            await field(buyerPage, "status").getByText("待工程校核", { exact: true }).waitFor();
            await field(buyerPage, "engineering_number").getByText("V02", { exact: true }).waitFor();
            await button(buyerPage, "按缺口生成采购草稿").waitFor({ state: "hidden" });
            await assert.rejects(call(buyer, materialModel, "action_create_purchase_draft", [[item.id]]), new RegExp(`${name}.*待核对`));
            await assert.rejects(call(lead, releaseModel, "action_transfer_purchase", [[v02]]), /完成放行/);
            await capture(buyerPage, screenshot);
        }
        assert.equal(await call(buyer, purchaseModel, "search_count", [[['nodo_engineering_flow_id', '=', flow.id]]]), 0);

        const archive = await releaseEngineeringRevision({ engineeringPage, leadPage, id: v02, revision: "V02", holeU: 112 });
        const firstTransfer = await sendToPurchase(leadPage, buyerPage, v02, flow.id);
        assert.equal(firstTransfer.count, 1);
        for (const [code, qty] of [['JN-ATT-010', 1], ['JN-ATT-011', 2], ['30104000002', 1], ['30199000155', 1], ['30199000156', 1]]) {
            assert.equal((await getMaterial(code)).required_qty, qty);
        }
        await capture(buyerPage, "03-V02采购接收");
        const a3 = await getMaterial("JN-ATT-010");
        const a3Product = await one(buyer, "product.product", [['default_code', '=', 'JN-ATT-010']], ["name"]);
        const sheetProduct = await one(buyer, "product.product", [['default_code', '=', 'AE-SHEET-PURCHASE-01']], ["name"]);
        const raws = await call(buyer, materialModel, "search_read", [[['flow_id', '=', flow.id], ['kind', '=', 'raw']], ["code"]]);
        assert.ok(raws.length > 0);
        const raw = raws[0];
        const map = (id, product) => call(buyer, materialModel, "write", [[id], { product_id: product, supplier_id: vendor.id,
            mapping_basis: "已按隔离供货记录核对型号与计量单位", needed_on: dateAfter(18) }]);
        await map(a3.id, a3Product.id);
        await map(raw.id, sheetProduct.id);
        const plan = (amount, basis) => call(lead, materialModel, "write", [[raw.id], { planned_qty: amount, plan_basis: basis }]);
        await plan(2, "V02 隔离排版确认使用 2 张原板。");
        const a3Purchase = await createPurchase(buyerPage, flow.id, "JN-ATT-010", 1);
        await confirmPurchase(buyerPage, engineeringPage, a3Purchase);
        const firstPurchase = await createPurchase(buyerPage, flow.id, raw.code, 2);
        await confirmPurchase(buyerPage, engineeringPage, firstPurchase);
        await buyerPage.goto(firstPurchase.url);
        await field(buyerPage, "nodo_origin_drawing").getByText("AE-202-GA / B1", { exact: true }).waitFor();
        await field(buyerPage, "nodo_origin_version").getByText("V02", { exact: true }).waitFor();
        await field(buyerPage, "nodo_origin_quote").getByText(`${order.name} / V2`, { exact: true }).waitFor();
        await capture(buyerPage, "04-采购单反查V2-B1-V02");
        await button(buyerPage, "查工程采购来源").click();
        await buyerPage.locator('.nd-supply-version').waitFor();
        await field(buyerPage, "digest").getByText(archive.record.archive_digest, { exact: true }).waitFor();
        const publishedBom = await buyer.request.get(`${origin}/nodo/supply/engineering/${firstTransfer.id}/bom`);
        assert.equal(publishedBom.status(), 200);
        assert.equal(createHash('sha256').update(await publishedBom.body()).digest('hex'), archive.record.manifest.files.bom.sha256);
        assert.notEqual((await salesPage.context().request.get(`${origin}/nodo/supply/engineering/${firstTransfer.id}/bom`)).status(), 200);

        const v03 = await nextVersion(engineeringPage, v02, handoff.id, "V03");
        await assert.rejects(call(buyer, materialModel, "action_create_purchase_draft", [[a3.id]]), /改版期间/);
        await changeHole(engineering, design, 132);
        await releaseEngineeringRevision({ engineeringPage, leadPage, id: v03, revision: "V03", holeU: 132 });
        const secondTransfer = await sendToPurchase(leadPage, buyerPage, v03, flow.id);
        assert.equal(secondTransfer.count, 2);
        await plan(2, "V03 仅改安装板工艺孔，原板需求仍为 2 张。");
        for (const id of [a3.id, raw.id]) {
            assert.equal((await read(buyer, materialModel, id, ["gap_qty"])).gap_qty, 0);
            await assert.rejects(call(buyer, materialModel, "action_create_purchase_draft", [[id]]), /无需新增/);
        }
        await buyerPage.reload();
        await field(buyerPage, "engineering_number").getByText("V03", { exact: true }).waitFor();
        await capture(buyerPage, "05-V03改孔采购增量为零");
        assert.equal(await call(buyer, purchaseModel, "search_count", [[['nodo_engineering_flow_id', '=', flow.id]]]), 2);

        await plan(3, "补充排版经技术负责人核定，隔离样单需 3 张原板。");
        assert.equal((await read(buyer, materialModel, raw.id, ["gap_qty"])).gap_qty, 1);
        const extra = await createPurchase(buyerPage, flow.id, raw.code, 1);
        assert.equal(extra.nodo_origin_version, "V03");
        assert.equal((await read(buyer, purchaseModel, firstPurchase.id, ["nodo_origin_version"])).nodo_origin_version, "V02");
        await assert.rejects(call(buyer, materialModel, "action_create_purchase_draft", [[raw.id]]), /无需新增/);
        await detail(buyerPage, flow.id, raw.code);
        await capture(buyerPage, "06-原料增加只补1张");
        return { order: order.name, firstRelease: "V02", revisedRelease: "V03", origin: ["V2", "B1"],
            firstPurchase: firstPurchase.name, extra: extra.name, transferCounts: [1, 2], hole: [112, 132],
            unchanged: 0, raw: { ordered: 2, requirement: 3, additional: 1 } };
    } finally {
        await rememberJobFolders(engineering, design);
    }
}

module.exports = { verifyEngineeringProcurement, sendToPurchase, nextVersion, createPurchase, confirmPurchase, one, read };
