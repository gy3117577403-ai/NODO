const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");
const {call, signInRole} = require("./verify_sheet_costs.cjs");
const {chooseHeight, openAuxiliary, waitAmount, waitTotal} = require("./verify_auxiliary_cost.cjs");
const {imageDifference, modelBounds} = require("./verify_accessory_library.cjs");
const manifest = require("./jingneng_ae202_catalog.json");

const origin = "http://127.0.0.1:8079";
const out = path.resolve(__dirname, "../../docs/验收/京能AE-202模型");
const placementProof = process.argv.includes("--placement");
const directoryRowsProof = process.argv.includes("--directory-rows");
const designModel = "nodo.draw.design";
const rateModel = "nodo.cost.auxiliary.price";
const lockCodes = ["30102000002", "30104000002"];
const rodCodes = ["30199000155", "30199000156"];
const hingeCode = "30209000001";
const sealCode = "30215000004";
const rowFor = (page, code) => page.getByRole("table", {name:"标配辅材"}).locator(`[data-aux-code="${code}"]`);
const review = page => page.locator(".nd-aux-review-dialog");
const canvasFor = area => area.locator(".nd-library-view canvas");
const frame = page => page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));

async function capture(page, name) {
    await frame(page);
    await page.screenshot({path:path.join(out,name), animations:"disabled"});
}

async function checkRendered(page, area, rotate=false) {
    const canvas = canvasFor(area);
    await canvas.waitFor();
    await frame(page);
    const initial = await canvas.screenshot();
    assert.ok((await modelBounds(page, initial)).height > 10, "三维视口应绘出实体轮廓");
    if (rotate) {
        const box = await canvas.boundingBox();
        const x = box.x + box.width / 2, y = box.y + box.height / 2;
        await page.mouse.move(x, y);
        await page.mouse.down();
        await page.mouse.move(x + 58, y + 24, {steps:8});
        await page.mouse.up();
        await frame(page);
        assert.ok(await imageDifference(page, initial, await canvas.screenshot()) > .003, "拖动应改变真实模型视角");
        await area.getByRole("button", {name:"复位视角", exact:true}).click();
    }
}

async function checkModelDialog(page, code, model, amount, screenshot) {
    await rowFor(page, code).locator(".nd-aux-inspect-button").click();
    const dialog = review(page);
    await dialog.locator(".nd-aux-model-meta").getByText(model + " · V01", {exact:false}).waitFor();
    assert.match(await dialog.locator(".nd-aux-review-calculation").innerText(), new RegExp(amount));
    assert.equal(await dialog.getByText("示例模型", {exact:true}).count(), 0);
    const panel = await dialog.boundingBox();
    const viewport = page.viewportSize();
    assert.ok(Math.abs(2 * panel.x + panel.width - viewport.width) < 12 &&
        Math.abs(2 * panel.y + panel.height - viewport.height) < 12, "真实模型在居中弹窗里预览");
    await checkRendered(page, dialog, lockCodes.includes(code));
    if (screenshot) await capture(page, screenshot);
    await dialog.getByRole("button", {name:"关闭核对", exact:true}).click();
    await dialog.waitFor({state:"hidden"});
}

async function readRegisteredModels(context) {
    const cards = await call(context, "nodo.draw.accessory", "list_accessory_models", []);
    const auxiliary = await call(context, rateModel, "list_auxiliary_models", []);
    const mapped = {};
    for (const model of manifest.models) {
        let card = cards.find(entry => entry.code === model.code);
        if (model.auxiliary) {
            assert.equal(card, undefined, model.code + " 不应列在附件库");
            card = auxiliary.find(entry => entry.code === model.code && entry.version === model.version);
            assert.ok(card?.imported_at, model.code + " 缺少型号接入时间");
            if (Array.isArray(model.auxiliary)) {
                const [code, variant] = model.auxiliary;
                const rates = await call(context, rateModel, "search_read", [[["code","=",code], ["variant","=",variant]]],
                    {fields:["cad_model_status","cad_imported_at"]});
                assert.equal(rates.length, 1);
                assert.equal(rates[0].cad_model_status, "pending");
                assert.equal(rates[0].cad_imported_at, card.imported_at);
                const preview = await call(context, rateModel, "auxiliary_model_preview", [[rates[0].id]]);
                assert.equal(preview.status, "ready");
                assert.equal(preview.model.id, card.id);
                assert.ok(card.linked);
            } else {
                assert.equal(card.match_note, model.auxiliary.matchNote);
            }
        }
        assert.ok(card, model.code);
        assert.equal(card.code, model.code);
        assert.equal(card.version, model.version);
        assert.equal(card.state, "pending");
        assert.equal(card.model_type, model.kind === "step" ? "固定 STEP" : "预览网格");
        const response = await context.request.get(origin + card.mesh);
        assert.ok(response.ok(), model.code);
        const mesh = await response.json();
        assert.ok(Object.values(mesh.dimensions).every(value => value > 0), model.code);
        assert.ok(mesh.parts.length && mesh.parts.every(part => part.vertices.length && part.triangles.length), model.code);
        mapped[model.code] = card.id;
    }
    return mapped;
}

async function verifyModelPlacement(page) {
    await page.goto(origin + "/odoo/accessory-price-library");
    await page.locator('[data-accessory-code="JN-FIXED-BASE"]').click();
    assert.equal(await page.getByRole("searchbox", {name:"搜索附件名称、型号或规格"}).inputValue(), "");
    assert.equal(await page.locator("[data-accessory-code]").filter({hasText:/JN-(?:MS813|MS821|AE-DOUBLE-SEAL)/}).count(), 0);
    await page.getByText(/797 × 100 × 597 mm/).waitFor();
    await checkRendered(page, page.getByRole("region", {name:"附件三维预览"}));
    await capture(page, "附件库-固定底座.png");

    await page.goto(origin + "/odoo/auxiliary-library");
    await page.locator('.nd-al-item[data-model-code="JN-MS821-PLASTIC"]').click();
    await page.getByRole("complementary", {name:"辅料型号摘要", exact:true}).getByText(/JN-MS821-PLASTIC.*V01/).waitFor();
    await page.getByText("接入时间", {exact:true}).waitFor();
    await checkRendered(page, page.getByRole("region", {name:"三维预览", exact:true}));
    await capture(page, "辅料库-MS821预览.png");
    await page.getByRole("button", {name:"查看档案", exact:true}).click();
    await page.getByRole("button", {name:"查看三维与安装规则", exact:true}).click();
    const popup = page.locator(".nd-aux-model-action");
    await popup.getByText(/JN-MS821-PLASTIC.*V01/).waitFor();
    await popup.getByText("模型来源", {exact:true}).waitFor();
    await checkRendered(page, popup);
    assert.equal(new URL(page.url()).pathname, "/odoo/auxiliary-library");
}

async function verifyAuxiliaryDirectory(page) {
    const models = manifest.models.filter(model => model.auxiliary);
    const directory = page.locator(".nd-al-model-directory");
    const preview = directory.getByRole("region", {name:"型号三维预览", exact:true});
    const row = code => directory.locator(`[data-model-code="${code}"]`);
    const time = () => preview.locator("time");
    const openDirectory = () => page.getByRole("button", {name:"型号目录", exact:true}).click();
    await page.goto(origin + "/odoo/auxiliary-library");
    await openDirectory();
    await page.getByRole("heading", {name:"辅料型号", exact:true}).waitFor();
    const entered = {};
    for (const model of models) {
        await row(model.code).click();
        await preview.getByRole("heading", {name:model.name, exact:true}).waitFor();
        await checkRendered(page, preview);
        assert.match(await time().innerText(), /\d{4}-\d{2}-\d{2} \d{2}:\d{2}/);
        entered[model.code] = await time().getAttribute("datetime");
        assert.ok(await row(model.code).locator(".nd-al-directory-status").isVisible());
    }
    await page.reload();
    await openDirectory();
    await row("JN-AE-HINGE").click();
    await preview.getByRole("heading", {name:"铰链", exact:true}).waitFor();
    await checkRendered(page, preview);
    assert.equal(await time().getAttribute("datetime"), entered["JN-AE-HINGE"]);
    await capture(page, "辅料库-型号与接入时间.png");
    return entered;
}

async function verifyDirectoryRows(page, context) {
    const url = origin + "/odoo/auxiliary-library";
    const sources = manifest.models.filter(model => model.auxiliary && !Array.isArray(model.auxiliary));
    const cards = await call(context, rateModel, "list_auxiliary_model_prices", []);
    const catalog = page.getByRole("complementary", {name:"辅料目录", exact:true});
    const row = code => catalog.locator(`[data-model-code="${code}"]`);
    const preview = page.getByRole("region", {name:"三维预览", exact:true});
    const details = page.getByRole("complementary", {name:"辅料型号摘要", exact:true});
    const time = details.locator("time");
    await page.goto(url);
    await row("JN-AE-HINGE").waitFor();
    const actualCodes = await catalog.locator("[data-model-code]").evaluateAll(rows => rows.map(item => item.dataset.modelCode));
    assert.deepEqual(actualCodes.sort(), [...new Set(cards.map(item => item.code))].sort());
    for (const model of sources) {
        const card = cards.find(item => item.code === model.code);
        assert.ok(card?.imported_at, model.code);
        await row(model.code).click();
        await details.getByRole("heading", {name:model.name, exact:true}).waitFor();
        await preview.getByText(`${model.code} · V01`, {exact:true}).waitFor();
        assert.equal(await row(model.code).getAttribute("aria-pressed"), "true");
        assert.equal(await time.getAttribute("datetime"), card.imported_at);
        assert.match(await time.innerText(), /\d{4}-\d{2}-\d{2} \d{2}:\d{2}/);
        const price = details.getByRole("region", {name:"当前单价", exact:true});
        await price.waitFor();
        if (!card.rate) assert.ok(await price.getByText("待补价", {exact:true}).isVisible());
        assert.equal(await page.locator(".nd-al-model-directory").count(), 0);
        await checkRendered(page, preview, model.code === "JN-AE-HINGE");
    }

    await row("JN-MS821-PLASTIC").click();
    await details.getByText(/JN-MS821-PLASTIC.*V01/).waitFor();
    await page.getByRole("region", {name:"当前单价", exact:true}).waitFor();
    await checkRendered(page, preview);

    await page.getByRole("button", {name:"型号目录", exact:true}).click();
    const dialog = page.locator(".nd-al-model-directory");
    await dialog.getByRole("complementary", {name:"辅料型号列表", exact:true}).waitFor();
    assert.equal(await dialog.locator("[data-model-code]").count(), cards.length);

    await page.reload();
    await row("JN-AE-HINGE").click();
    const hinge = cards.find(item => item.code === "JN-AE-HINGE");
    assert.equal(await time.getAttribute("datetime"), hinge.imported_at);
    await checkRendered(page, preview);
    await capture(page, "辅料库-型号价格主目录.png");
    return actualCodes;
}

async function verify() {
    fs.mkdirSync(out, {recursive:true});
    const browser = await chromium.launch({channel:"chrome"});
    try {
        const context = await signInRole(browser, "engineering");
        const page = await context.newPage();
        const errors = [];
        page.on("pageerror", error => errors.push(error.message));
        if (directoryRowsProof) {
            const codes = await verifyDirectoryRows(page, context);
            const costing = await signInRole(browser, "costing");
            const costPage = await costing.newPage();
            await costPage.goto(origin + "/odoo/auxiliary-library");
            await costPage.getByRole("region", {name:"当前单价", exact:true}).waitFor();
            await costPage.getByRole("complementary", {name:"辅料目录", exact:true}).waitFor();
            assert.equal(await costPage.getByRole("region", {name:"三维预览", exact:true}).locator("canvas").count(), 0);
            assert.equal(await costPage.getByRole("button", {name:"型号目录", exact:true}).count(), 0);
            assert.deepEqual(errors, []);
            console.log(JSON.stringify({directoryModels:codes, materialPreview:true, firstTimes:true,
                fullDirectory:true, costingPermissions:true, screenshots:1}));
            return;
        }
        const ids = await readRegisteredModels(context);
        const design = (await call(context, designModel, "list_designs", [])).find(item => item.source === "AE-202");
        assert.ok(design);
        const preview = () => call(context, designModel, "preview_auxiliary_costs", [[design.id]]);
        const baseline = await preview();
        assert.equal(baseline.height, 700);
        assert.deepEqual(baseline.saved, {items:[],lock:null});
        const url = `${origin}/odoo/technical-workbench?design=${design.id}`;
        await openAuxiliary(page, url);
        await chooseHeight(page, 800);
        await waitTotal(page, "24.20");
        assert.ok(await rowFor(page, lockCodes[0]).isVisible());
        assert.equal((await rowFor(page, hingeCode).locator(".nd-aux-model-mark").textContent()).trim(), "待匹配");
        await checkModelDialog(page, lockCodes[0], "JN-MS813-ZINC", "5\\.20 元",
            !placementProof && "AE-202-800mm-MS813.png");

        await chooseHeight(page, 801);
        await waitTotal(page, "39.60");
        assert.equal(await rowFor(page, lockCodes[0]).count(), 0);
        assert.equal((await page.locator("[data-aux-lock-difference]").textContent()).trim(), "+15.40 元/台");
        for (const code of rodCodes) {
            assert.equal((await rowFor(page, code).locator(".nd-aux-model-mark").textContent()).trim(), "待匹配");
        }
        await waitAmount(page, "[data-aux-review-count]", "3");
        await page.getByRole("button", {name:/^只看待核对/}).click();
        await rowFor(page, lockCodes[1]).waitFor({state:"hidden"});
        const filtered = page.getByRole("table", {name:"标配辅材"}).locator("[data-aux-code]");
        assert.deepEqual(await filtered.evaluateAll(rows => rows.map(row => row.dataset.auxCode)), [hingeCode,...rodCodes]);
        await waitTotal(page, "39.60");
        await page.getByRole("button", {name:"全部物料", exact:true}).click();
        await rowFor(page, lockCodes[1]).waitFor();
        if (!placementProof) await capture(page, "AE-202-801mm-辅材清单.png");
        await checkModelDialog(page, lockCodes[1], "JN-MS821-PLASTIC", "9\\.00 元",
            !placementProof && "AE-202-801mm-MS821.png");
        await rowFor(page, rodCodes[0]).locator(".nd-aux-inspect-button").click();
        await review(page).getByText("模型待匹配", {exact:true}).waitFor();
        assert.ok(await review(page).getByText("核对本物料编码对应的锁杆长度。", {exact:true}).isVisible());
        assert.match(await review(page).locator(".nd-aux-review-calculation").innerText(), /5\.80 元/);
        await review(page).getByRole("button", {name:"关闭核对", exact:true}).click();

        await page.getByRole("button", {name:"设计视图", exact:true}).click();
        await page.getByRole("button", {name:"材料", exact:true}).click();
        await page.getByRole("combobox", {name:"箱体材料", exact:true}).selectOption("stainless");
        await page.getByRole("button", {name:"报价", exact:true}).click();
        await page.getByRole("button", {name:"辅材", exact:true}).click();
        await waitTotal(page, "71.60");
        await checkModelDialog(page, lockCodes[1], "JN-MS821-STAINLESS", "23\\.00 元");
        await chooseHeight(page, 800);
        await waitTotal(page, "60.00");
        await checkModelDialog(page, lockCodes[0], "JN-MS813-STAINLESS", "23\\.00 元");

        await openAuxiliary(page, url);
        await waitTotal(page, "24.20");
        await checkModelDialog(page, sealCode, "JN-AE-DOUBLE-SEAL", "7\\.00 元",
            !placementProof && "AE-202-重开-双门密封胶.png");
        assert.deepEqual(await readRegisteredModels(context), ids);
        const reopened = await preview();
        for (const key of ["height","total","spec_edit","revision","saved"]) {
            assert.deepEqual(reopened[key], baseline[key]);
        }

        await verifyModelPlacement(page);
        const importedAt = await verifyAuxiliaryDirectory(page);
        assert.deepEqual(errors, []);
        console.log(JSON.stringify({design:design.id, models:ids, reference800:24.2, reference801:39.6,
            difference:15.4, stainless800:60, stainless801:71.6, pendingCodes:[hingeCode,...rodCodes],
            reviewFilter:true, reopened:true, placement:true, importedAt, screenshots:placementProof ? 3 : 7}));
    } finally {
        await browser.close();
    }
}

verify().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
