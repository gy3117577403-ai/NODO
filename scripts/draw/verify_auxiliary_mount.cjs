const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");
const {imageDifference} = require("./verify_accessory_library.cjs");
const {waitTotal} = require("./verify_auxiliary_cost.cjs");
const {signIn} = require("./verify_auxiliary_model_prices.cjs");
const {call, signInRole} = require("./verify_sheet_costs.cjs");

const origin = "http://127.0.0.1:8079";
const designModel = "nodo.draw.design";
const local = process.argv.includes("--local");
const localHeight = process.argv.find(arg => /^--height=(800|801)$/.test(arg))?.split("=")[1];
const output = process.env.NODO_AUXILIARY_MOUNT_SCREENSHOTS;
const button = (page, name) => page.getByRole("button", {name, exact:true});
const heightField = page => page.getByRole("spinbutton", {name:"柜高", exact:true});
const canvas = page => page.locator(".nd-three-host canvas");
const mount = page => page.getByRole("status", {name:"右门锁具挂载", exact:true});
const expected = [
    {height:800, scheme:"MS813", model:"JN-MS813-ZINC", inventory:"30102000002", unit:5.2, total:24.2,
        panel:"R_面板31x35x7_H圆角芯孔", bounds:[[522,-7,382.5],[553,0,417.5]], notice:"孔型不符 · 仅外观预览"},
    {height:801, scheme:"MS821", model:"JN-MS821-PLASTIC", inventory:"30104000002", unit:9, total:39.6,
        panel:"R_锁面壳117x28x7_H芯孔圆角", bounds:[[523.5,-7,342],[551.5,0,459]], notice:"孔位已对齐 · 安装尺寸待核对"},
];

async function capture(page, name) {
    if (output) await page.screenshot({path:path.join(output, name + ".png"), animations:"disabled"});
}

async function waitLock(page, target) {
    await page.locator(`[data-lock-model="${target.model}"]`).waitFor({timeout:150000});
    await mount(page).getByText(target.unit.toFixed(2) + " 元/件", {exact:true}).waitFor();
    await mount(page).getByText(target.notice, {exact:true}).waitFor();
    await canvas(page).waitFor();
}

// Observe what the live workbench passes to the viewport. The real renderer
// still handles the model, pivots, mouse input and screenshots.
async function watchViewport(page) {
    await page.evaluate(() => {
        const workbench = odoo.loader.modules.get("@nodo_draw/workbench").Workbench.prototype;
        const display = workbench.threeDisplayModel;
        workbench.threeDisplayModel = function(base) {
            const model = display.call(this, base);
            if (model && model !== base) {
                window.nodoLockAcceptance = {base, model, opened:this.opened(), explosion:this.explosion()};
            }
            return model;
        };
    });
}

async function checkViewport(page, target, opened = false, explosion = 0) {
    await page.waitForFunction(([height, opened, explosion]) => {
        const proof = window.nodoLockAcceptance;
        return proof?.model.dimensions.height === height && proof.opened === opened && proof.explosion === explosion;
    }, [target.height, opened, explosion]);
    const proof = await page.evaluate(({code, panel}) => {
        const {base, model} = window.nodoLockAcceptance;
        const lock = model.parts.slice(base.parts.length);
        return {parts:lock.map(part => ({id:part.id, group:part.group, bounds:part.bounds})),
            panel:lock.find(part => part.id.startsWith(`aux-lock:${code}:`) && part.name === panel)?.bounds,
            host:model.parts.find(part => part.id === "door_right")?.group,
            viewOnly:model.parameters === base.parameters && model.faces === base.faces &&
                base.parts.every((part, index) => model.parts[index] === part)};
    }, {code:target.model, panel:target.panel});
    assert.ok(proof.viewOnly);
    assert.equal(proof.host, "door_right");
    assert.ok(proof.parts.length > 0 && proof.parts.every(item =>
        item.id.startsWith(`aux-lock:${target.model}:`) && item.group === proof.host));
    assert.ok(proof.panel, "右门三维应显示对应锁具的实际面壳");
    for (const [end, vector] of target.bounds.entries()) {
        assert.ok(vector.every((component, i) => Math.abs(proof.panel[end][i] - component) < .001),
            JSON.stringify({actual:proof.panel, expected:target.bounds}));
    }
    if (target.scheme === "MS813") assert.ok(proof.parts.every(item => item.bounds[1][1] <= .0001));
    else assert.ok(proof.parts.some(item => item.bounds[1][1] > 0));
}

async function checkMotion(page, target) {
    const closed = await canvas(page).screenshot();
    await button(page, "打开柜门").click();
    await checkViewport(page, target, true);
    await page.waitForTimeout(500);
    const opened = await canvas(page).screenshot();
    assert.ok(await imageDifference(page, closed, opened) > .012, "柜门三维应真实转动");
    await capture(page, `AE-202-${target.height}-开门`);

    await button(page, "拆解").click();
    const slider = page.getByRole("slider", {name:"拆解比例", exact:true});
    await slider.fill("100");
    await checkViewport(page, target, true, 100);
    await slider.press("Escape");
    await page.waitForTimeout(650);
    assert.ok(await imageDifference(page, opened, await canvas(page).screenshot()) > .015, "拆解应移动真实板件");
    await capture(page, `AE-202-${target.height}-开门拆解`);
}

async function verify() {
    if (local) assert.ok(output, "本机截图请指定输出目录");
    else assert.match(process.env.NODO_DRAW_BROWSER_DB || "", /^nodo_test_[0-9]{14}$/);
    if (output) fs.mkdirSync(output, {recursive:true});
    const browser = await chromium.launch({channel:"chrome"});
    try {
        const context = local ? await signInRole(browser, "engineering") : await signIn(browser, "engineering");
        const designs = await call(context, designModel, "list_designs", []);
        const design = designs.find(row => row.source === (local ? "AE-202-锁具核对" : "AE-202"));
        assert.ok(design, "请先准备 AE-202 锁具核对副本");
        if (local) assert.equal(design.source_version, "锁具核对首版");
        const url = origin + `/odoo/technical-workbench?design=${design.id}`;
        const page = await context.newPage();
        page.setDefaultTimeout(25000);
        const errors = [];
        page.on("pageerror", error => { errors.push(error.message); console.error(error.stack); });
        const targets = local && localHeight ? expected.filter(target => target.height === Number(localHeight)) : expected;
        for (const target of targets) {
            await page.goto(url);
            await heightField(page).waitFor();
            assert.equal(await page.getByRole("combobox", {name:"选择设计"}).inputValue(), String(design.id));
            if (Number(await heightField(page).inputValue()) !== target.height) {
                await heightField(page).fill(String(target.height));
                const saved = page.waitForResponse(response => response.url().endsWith("/apply_design"));
                await button(page, "保存并预览柜体").click();
                const result = await (await saved).json();
                assert.ok(!result.error && !result.result.issues.length, JSON.stringify(result.error || result.result.issues));
            }
            await waitLock(page, target);
            await button(page, "报价").click();
            await button(page, "辅材").click();
            await waitTotal(page, target.total.toFixed(2));
            const standard = page.getByRole("table", {name:"标配辅材", exact:true});
            const rate = standard.locator(`[data-aux-code="${target.inventory}"]`);
            assert.match(await rate.innerText(), new RegExp(target.unit.toFixed(2).replace(".", "\\.")));
            for (const code of ["30199000155", "30199000156"]) {
                assert.equal(await standard.locator(`[data-aux-code="${code}"]`).count(), target.height === 801 ? 1 : 0);
            }
            await button(page, "查看挂载").click();
            await waitLock(page, target);

            await page.goto(url);
            await waitLock(page, target);
            assert.equal(Number(await heightField(page).inputValue()), target.height);
            await watchViewport(page);
            await button(page, "复位视角").click();
            await checkViewport(page, target);
            await capture(page, `AE-202-${target.height}-保存重开`);
            await checkMotion(page, target);
        }
        assert.deepEqual(errors, []);
        console.log(JSON.stringify({database:local ? "nodo_dev" : "isolated", designId:design.id, url,
            heights:targets.map(target => target.height), prices:targets.map(target => target.unit),
            totals:targets.map(target => target.total), reopened:true, openAndExplode:true, output}));
    } finally {
        await browser.close();
    }
}

verify().catch(error => { console.error(error.stack); process.exitCode = 1; });
