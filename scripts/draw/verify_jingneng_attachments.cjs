const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");
const {call, signInRole} = require("./verify_sheet_costs.cjs");
const {signIn} = require("./verify_auxiliary_model_prices.cjs");
const {modelBounds} = require("./verify_accessory_library.cjs");
const source = require("./jingneng_attachment_catalog.json");

const categoriesOnly = process.argv.includes("--categories-only") || process.env.NODO_ACCESSORY_CATEGORIES_ONLY === "1";
const output = path.resolve(__dirname, "../../docs/验收", categoriesOnly ? "附件分类标题" : "附件选型改版");
const library = "http://127.0.0.1:8079/odoo/accessory-price-library";
const priceModel = "nodo.cost.accessory.price";
const local = process.argv.includes("--local");
const blenderProductSizes = {
    "JN-ATT-009-LIGHT": [987, 115.918, 50],
    "JN-ATT-009-LIMIT": [269.099, 153.103, 32.12],
    "JN-ATT-036-GREEN-YELLOW": [249.947, 13.952, 2],
    "JN-ATT-036-SILVER": [249.947, 13.952, 2],
};
const directory = page => page.getByRole("complementary", {name:"附件目录", exact:true});
const details = page => page.getByRole("complementary", {name:"附件价格详情", exact:true});
const workspace = page => page.getByRole("region", {name:"当前附件", exact:true});
const preview = page => page.getByRole("region", {name:"附件三维预览", exact:true});
const row = (page, code) => directory(page).locator('[data-accessory-code="' + code + '"]');
const query = page => page.getByRole("searchbox", {name:"搜索附件名称、型号或规格", exact:true});
const category = page => page.getByRole("combobox", {name:"附件类别", exact:true});
const button = (area, name) => area.getByRole("button", {name, exact:true});
const family = (page, name) => directory(page).getByRole("region", {name, exact:true});
const choices = area => area.locator("[data-accessory-code]");
const series = area => area.getByRole("group", {name:"型号系列", exact:true});
const alternative = (popup, position) => popup.getByRole("combobox", {name:"对比型号 " + position, exact:true});
const title = (page, model) => workspace(page).getByRole("heading", {name:model, exact:true});
const capture = (page, name) => page.screenshot({path:path.join(output, name), animations:"disabled"});

async function pickPreview(page, code, screenshot) {
    await row(page, code).click();
    const reset = button(preview(page), "复位视角");
    await reset.waitFor({timeout:22000});
    const canvas = preview(page).locator("canvas");
    assert.ok((await modelBounds(page, await canvas.screenshot())).height > 10, code);
    if (screenshot) await capture(page, screenshot);
}

async function openLibrary(page) {
    await page.goto(library);
    const error = page.locator(".o_error_dialog");
    await directory(page).or(error).first().waitFor({timeout:20000});
    if (await error.isVisible()) {
        const details = error.locator("summary");
        if (await details.isVisible()) await details.click();
        throw new Error(await error.innerText());
    }
    await row(page, "JN-FIXED-BASE").waitFor();
}

async function verifyCatalogue(context) {
    const catalog = await call(context, priceModel, "list_accessory_price_catalog", []);
    const sourceCodes = new Set(source.models.map(model => model.code));
    const rows = catalog.models.filter(entry => sourceCodes.has(entry.code));
    const accessories = new Map(rows.map(entry => [entry.code, entry]));
    assert.equal(rows.length, source.models.length, "每个源型号只登记一个版次");
    assert.equal(accessories.size, rows.length);
    assert.equal(catalog.models.filter(item => item.code === "JN-FIXED-BASE").length, 1);
    assert.equal(catalog.models.some(item => item.code === "JN-AE-EYE-BOLT"), false);
    const auxiliary = await call(context, "nodo.cost.auxiliary.price", "list_auxiliary_model_prices", []);
    assert.equal(auxiliary.filter(item => item.code === "JN-AE-EYE-BOLT").length, 1);
    const labels = Object.fromEntries(catalog.categories);
    for (const item of source.models) {
        const actual = accessories.get(item.code);
        assert.ok(actual?.mesh && actual.thumbnail, item.code + " 缺少预览");
        assert.equal(actual.state, "pending");
        assert.equal(labels[actual.directory_category], item.categoryName, item.code);
        assert.equal(actual.catalog_specification, item.catalogSpecification ?? "", item.code);
        const dimensions = blenderProductSizes[item.code];
        if (dimensions) {
            const response = await context.request.get(new URL(actual.mesh, library).href);
            assert.ok(response.ok(), item.code);
            const mesh = await response.json();
            assert.ok(mesh.parts.length && mesh.parts.every(part => !/_不导出/.test(part.name)), item.code);
            for (const [axis, expected] of dimensions.entries()) {
                const span = Math.max(...mesh.parts.map(part => part.bounds[1][axis])) -
                    Math.min(...mesh.parts.map(part => part.bounds[0][axis]));
                assert.ok(Math.abs(span - expected) < 0.3, `${item.code} 展示对象影响外廓 ${span}`);
            }
            assert.ok(actual.evidence.includes(dimensions.join(" × ") + " mm"), item.code + " 档案外廓");
            if (item.code.startsWith("JN-ATT-036-")) {
                const colors = mesh.parts.map(part => part.color.map(channel => channel.toFixed(3)).join("/"));
                for (const color of ["0.015/0.280/0.045", "0.940/0.680/0.015"]) {
                    assert.equal(colors.includes(color), item.code.endsWith("GREEN-YELLOW"), item.code);
                }
            }
        }
    }
    if (!local) assert.equal(catalog.rates.filter(rate => sourceCodes.has(rate.code)).length, 0);
    return catalog.models.length;
}

async function openComparison(page, name) {
    const launch = button(workspace(page), "对比型号");
    const list = directory(page).locator(".nd-al-list");
    const top = await list.evaluate(element => element.scrollTop);
    const filters = [await query(page).inputValue(), await category(page).inputValue()];
    const popup = page.getByRole("dialog").filter({has:page.getByRole("heading", {name:"对比型号 · " + name, exact:true})});
    await launch.click();
    await popup.waitFor();
    return {popup, list, top, filters};
}

async function closeComparison(page, comparison) {
    const {popup, top, filters, list} = comparison;
    await button(popup.locator(".modal-footer"), "关闭").click();
    await popup.waitFor({state:"hidden"});
    assert.deepEqual([await query(page).inputValue(), await category(page).inputValue()], filters);
    assert.equal(await list.evaluate(element => element.scrollTop), top);
}

function contrast(ink, surface) {
    const luminance = color => color.match(/\d+(?:\.\d+)?/g).slice(0, 3).reduce((sum, value, i) => {
        const channel = Number(value) / 255;
        return sum + [0.2126, 0.7152, 0.0722][i] * (channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4);
    }, 0);
    const [dark, light] = [luminance(ink), luminance(surface)].sort((a, b) => a - b);
    return (light + 0.05) / (dark + 0.05);
}

async function verifyCategories(page) {
    const headings = directory(page).locator(".nd-ac-category-group > h3");
    const palette = await headings.evaluateAll(elements => elements.map(element => {
        const style = getComputedStyle(element);
        return {category:element.parentElement.dataset.category, ink:style.color, surface:style.backgroundColor,
            size:style.fontSize, weight:style.fontWeight, edge:style.borderInlineStartWidth};
    }));
    for (const key of ["base", "interior", "door", "ventilation", "mounting", "connection", "electrical", "sample"]) {
        assert.ok(palette.some(entry => entry.category === key), key);
    }
    assert.equal(new Set(palette.map(entry => entry.ink)).size, palette.length);
    for (const entry of palette) {
        assert.deepEqual([entry.size, entry.weight, entry.edge], ["16px", "600", "3px"], entry.category);
        assert.ok(contrast(entry.ink, entry.surface) >= 4.5, entry.category);
    }
    await category(page).selectOption("door");
    const doorHeading = directory(page).getByRole("heading", {name:"门与隔板", exact:true});
    await doorHeading.waitFor();
    assert.equal(await headings.count(), 1);
    const door = palette.find(entry => entry.category === "door");
    assert.equal(await doorHeading.evaluate(element => getComputedStyle(element).color), door.ink);
    assert.equal(await category(page).evaluate(element => getComputedStyle(element).color), door.ink);
    await pickPreview(page, "JN-ATT-023");
    const breadcrumb = workspace(page).locator(".nd-ac-path-category");
    assert.equal(await breadcrumb.textContent(), "门与隔板");
    assert.equal(await breadcrumb.evaluate(element => getComputedStyle(element).color), door.ink);
    await category(page).selectOption("");
    await doorHeading.evaluate(element => {
        const list = element.closest(".nd-al-list");
        list.scrollTop += element.getBoundingClientRect().top - list.getBoundingClientRect().top - 5;
    });
    const inView = await headings.evaluateAll(elements => elements.filter(element => {
        const bounds = element.getBoundingClientRect();
        const list = element.closest(".nd-al-list").getBoundingClientRect();
        return bounds.top >= list.top && bounds.bottom <= list.bottom;
    }).map(element => element.parentElement.dataset.category));
    assert.ok(["door", "ventilation", "mounting"].every(key => inView.includes(key)), inView.join(","));
    await capture(page, "附件目录-分类标题.png");
    await directory(page).screenshot({path:path.join(output, "门与隔板-分类对比.png"), animations:"disabled"});
    return palette.length;
}

async function verifyWheels(page) {
    const wheels = family(page, "福马轮");
    await category(page).selectOption("mounting");
    const heading = wheels.getByRole("button", {name:/福马轮.*12 个型号/});
    await heading.waitFor();
    assert.equal(await heading.getAttribute("aria-expanded"), "false");
    if (!local) assert.equal(await wheels.getByText("待补价", {exact:true}).count(), 1);
    await heading.click();
    await button(series(wheels), "GD-60").click();
    await row(page, "JN-ATT-037-GD-40-F").waitFor({state:"hidden"});
    assert.equal(await choices(wheels).count(), 3);
    await query(page).fill("gd-60-f");
    assert.equal(await choices(wheels).first().getAttribute("data-accessory-code"), "JN-ATT-037-GD-60-F");
    await query(page).press("Enter");
    await title(page, "GD-60-F").waitFor();
    await query(page).fill("GD-60-F-PEU");
    await row(page, "JN-ATT-037-GD-60-F").waitFor({state:"hidden"});
    assert.equal(await choices(wheels).count(), 1);
    await pickPreview(page, "JN-ATT-037-GD-60-F-PEU");
    await title(page, "GD-60-F-PEU").waitFor();
    await details(page).getByText("111 × 85 × 82 mm", {exact:true}).waitFor();
    await query(page).fill("");
    await row(page, "JN-ATT-037-GD-60-F").waitFor();
    assert.equal(await button(series(wheels), "GD-60").getAttribute("aria-pressed"), "true");
    assert.equal(await choices(wheels).count(), 3);
    const filterPositions = await series(wheels).getByRole("button").evaluateAll(buttons =>
        buttons.map(button => Math.round(button.getBoundingClientRect().top)));
    assert.equal(filterPositions.length, 7);
    assert.equal(new Set(filterPositions).size, 1);
    const modelText = row(page, "JN-ATT-037-GD-60-F-PEU").locator(".nd-ac-model-text");
    assert.deepEqual(await modelText.evaluate(node => {
        const style = getComputedStyle(node);
        return [node.textContent, style.fontSize, style.fontWeight, style.fontFamily.startsWith("Bahnschrift"), style.fontVariantNumeric];
    }), ["GD-60-F-PEU", "16px", "600", true, "tabular-nums"]);
    assert.equal(await row(page, "JN-ATT-037-GD-60-F-PEU").getAttribute("aria-pressed"), "true");
    await row(page, "JN-ATT-037-GD-60-F-PEU").click();
    await capture(page, "福马轮-GD-60三款.png");

    await row(page, "JN-ATT-037-GD-60-F-PUS").click();
    await details(page).getByText("共用参考模型 · 供货规格待核对", {exact:true}).waitFor();
    await button(preview(page), "复位视角").waitFor();
    await category(page).selectOption("");
    await row(page, "JN-ATT-037-GD-60-F-PUS").click();
    const comparison = await openComparison(page, "福马轮");
    assert.ok(comparison.top > 0, "在滚动过的目录里验证对比后回位");
    const {popup} = comparison;
    assert.match(await popup.getByRole("columnheader").nth(1).innerText(), /当前型号\s+GD-60-F-PUS/);
    assert.equal(await alternative(popup, 2).locator('option:checked').textContent(), "GD-60-F");
    assert.equal(await alternative(popup, 3).locator('option:checked').textContent(), "GD-60-F-PEU");
    await alternative(popup, 2).selectOption({label:"GD-100-F-PUS"});
    await popup.getByText(/GD-60-F-PUS、GD-100-F-PUS\s+共用参考模型/).waitFor();
    assert.equal(await alternative(popup, 3).getByRole("option", {name:"GD-100-F-PUS", exact:true}).count(), 0);
    await button(popup, "移除第三款").click();
    await alternative(popup, 3).waitFor({state:"hidden"});
    assert.equal(await popup.getByRole("columnheader").count(), 3);
    await capture(page, "福马轮-共用参考对比.png");
    await button(popup, "加入第三款").click();
    await alternative(popup, 3).waitFor();
    await closeComparison(page, comparison);
    assert.equal(await button(series(wheels), "GD-60").getAttribute("aria-pressed"), "true");
    assert.equal(await row(page, "JN-ATT-037-GD-60-F-PUS").getAttribute("aria-pressed"), "true");

    await query(page).fill("GD-60-F-PUS");
    const switching = (await openComparison(page, "福马轮")).popup;
    await alternative(switching, 2).selectOption({label:"GD-100-F-PUS"});
    await button(switching, "查看 GD-100-F-PUS").click();
    await switching.waitFor({state:"hidden"});
    await title(page, "GD-100-F-PUS").waitFor();
    assert.equal(await query(page).inputValue(), "GD-100-F-PUS");
    assert.equal(await button(series(wheels), "GD-100").getAttribute("aria-pressed"), "true");
    assert.equal(await row(page, "JN-ATT-037-GD-100-F-PUS").getAttribute("aria-pressed"), "true");
    await button(preview(page), "复位视角").waitFor();
}

async function verifyUprights(page) {
    const posts = family(page, "固定立柱");
    await category(page).selectOption("interior");
    await query(page).fill("8612.760");
    await row(page, "JN-ATT-003-8612.760").waitFor();
    assert.equal(await choices(posts).count(), 1);
    await pickPreview(page, "JN-ATT-003-8612.760");
    await title(page, "8612.760").waitFor();
    const comparison = await openComparison(page, "固定立柱");
    const {popup} = comparison;
    const length = popup.getByRole("row").filter({hasText:"模型长度"});
    assert.deepEqual(await length.getByRole("cell").allTextContents(), ["555 mm", "455 mm", "755 mm"]);
    assert.deepEqual(await popup.getByRole("row").nth(1).getByRole("cell").allTextContents(), ["555 mm", "455 mm", "755 mm"]);
    assert.match(await popup.getByRole("columnheader", {name:/8612\.760/}).innerText(), /当前型号/);
    if (!local) assert.equal(await popup.getByText("均待补价", {exact:true}).getAttribute("colspan"), "3");
    await capture(page, "固定立柱-三规格对比.png");
    await closeComparison(page, comparison);
    assert.equal(await row(page, "JN-ATT-003-8612.760").getAttribute("aria-pressed"), "true");
    await title(page, "8612.760").waitFor();
    const archive = details(page).getByText("模型档案与安装依据", {exact:true});
    assert.equal(await details(page).getByText("JN-ATT-003-8612.760", {exact:true}).isVisible(), false);
    await archive.click();
    await details(page).getByText("JN-ATT-003-8612.760", {exact:true}).waitFor();
}

async function verifyPricing(book) {
    await openLibrary(book);
    await query(book).fill("8612.760");
    await row(book, "JN-ATT-003-8612.760").click();
    await button(details(book), "填写单价").click();
    const dialog = book.getByRole("dialog").filter({has:book.locator(".nd-ac-specification")});
    await dialog.getByRole("heading", {name:"固定立柱 · 8612.760", exact:true}).waitFor();
    const spec = dialog.getByRole("textbox", {name:"采购规格", exact:true});
    await spec.waitFor();
    assert.equal(await spec.inputValue(), "8612.760");
    await dialog.locator('select[name="unit"]').selectOption("piece");
    await dialog.getByRole("spinbutton", {name:/单价/}).fill("38");
    const saved = book.waitForResponse(response => response.url().endsWith("/save_accessory_price"));
    await button(dialog, "保存单价").click();
    const {result, error} = await (await saved).json();
    assert.ok(Number.isInteger(result), error?.data?.message);
    await dialog.waitFor({state:"hidden"});
    await query(book).fill("固定立柱");
    await row(book, "JN-ATT-003-8612.760").getByText("38.00 元 / 件", {exact:true}).waitFor();
    assert.equal(await row(book, "JN-ATT-003-8612.760").getAttribute("data-rate-id"), String(result));
    await row(book, "JN-ATT-003-8612.750").getByText("待补价", {exact:true}).waitFor();
    await row(book, "JN-ATT-003-8612.780").getByText("待补价", {exact:true}).waitFor();
}

async function verify() {
    if (!local) assert.ok(/^nodo_test_[0-9]{14}$/.test(process.env.NODO_DRAW_BROWSER_DB));
    fs.mkdirSync(output, {recursive:true});
    const browser = await chromium.launch({channel:"chrome"});
    try {
        const engineer = local ? await signInRole(browser, "engineering") :
            await signIn(browser, "engineering", "jingnengattachment");
        const page = await engineer.newPage();
        const errors = [];
        page.on("pageerror", error => { errors.push(error.message); console.error(error.stack || error.message); });
        if (categoriesOnly) {
            await openLibrary(page);
            const count = await verifyCategories(page);
            assert.deepEqual(errors, []);
            console.log(JSON.stringify({database:local?"nodo_dev":"isolated", categoryStyles:count,
                distinctText:true, filteredCaption:true, screenshots:2}));
            return;
        }
        const count = await verifyCatalogue(engineer);
        if (!local) assert.equal(count, source.models.length + 3);
        await openLibrary(page);
        await verifyWheels(page);
        await verifyUprights(page);
        if (!local) {
            const costing = await signIn(browser, "costing", "jingnengattachment");
            const book = await costing.newPage();
            book.on("pageerror", error => errors.push(error.message));
            await verifyPricing(book);
        }
        assert.deepEqual(errors, []);
        console.log(JSON.stringify({database:local?"nodo_dev":"isolated", catalogueModels:count, exactMatching:true,
            wheelFamily:[12, 3], wheelSharedReference:true, uprightLengths:[455,555,755], compareReturnsToList:true,
            directComparison:true, replaceAndOpenModel:true,
            ...(local?{}:{independentPrice:true}), screenshots:3}));
    } finally {
        await browser.close();
    }
}

verify().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
