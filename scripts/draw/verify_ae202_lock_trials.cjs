const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");
const {call, signInRole} = require("./verify_sheet_costs.cjs");
const {imageDifference} = require("./verify_accessory_library.cjs");

const origin = "http://127.0.0.1:8079";
const output = process.env.NODO_LOCK_TRIAL_SCREENSHOTS;
const designModel = "nodo.draw.design";
const trialVersion = "锁具试装首版";
const canvas = page => page.locator(".nd-three-host canvas");
const panel = page => page.getByRole("region", {name:"右门锁具试装", exact:true});
const button = (page, name) => panel(page).getByRole("button", {name, exact:true});

async function settle(page) {
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
}

async function snapshot(page, name) {
    await settle(page);
    return page.screenshot(output ? {path:path.join(output, `${name}.png`), animations:"disabled"} : {});
}

async function trialData(context, designs, source, version) {
    const target = designs.find(design => design.source === source && design.source_version === version);
    assert.ok(target, "本机缺少已登记的试装副本");
    const data = await call(context, designModel, "workspace", [[target.id]]);
    const job = data.jobs.find(item => item.state === "done" && item.files.includes("mesh"));
    assert.ok(job);
    return {data, url:`/nodo/draw/file/${job.id}/mesh`};
}

async function openTrial(page, context, designs, source, version = trialVersion) {
    const result = await trialData(context, designs, source, version);
    const {data} = result;
    await page.goto(origin + `/odoo/technical-workbench?design=${data.id}`);
    await canvas(page).waitFor();
    assert.equal(await page.getByRole("combobox", {name:"选择设计"}).inputValue(), String(data.id));
    assert.equal(await page.getByRole("button", {name:"一键出图", exact:true}).count(), 0);
    await assert.rejects(call(context, designModel, "apply_design", [[data.id], data.edit_number, {}, "generate"]), /只读核对版本/);
    return result;
}

async function readMotion(page, url) {
    return page.evaluate(async path => {
        const {lockTrialModel} = odoo.loader.modules.get("@nodo_draw_cost/lock_trial");
        const mesh = await (await fetch(path)).json();
        const get = (model, id) => model.parts.find(part => part.id === id);
        const locked = lockTrialModel(mesh, false, 0, true);
        const released = lockTrialModel(mesh, true, 0, true);
        const opened = lockTrialModel(mesh, true, 90, true);
        return {
            lower:get(released, "rod-lower").bounds[0][2] - get(locked, "rod-lower").bounds[0][2],
            upper:get(released, "rod-upper").bounds[1][2] - get(locked, "rod-upper").bounds[1][2],
            keepers:["keeper-lower", "keeper-upper"].every(id => get(locked, id) === get(opened, id)),
            guides:["guide-lower", "guide-upper"].every(id =>
                get(opened, id).group === "door_right" && get(opened, id).bounds[0][1] - get(locked, id).bounds[0][1] < -400),
        };
    }, url);
}

async function verifyOffset(page, context, designs) {
    const source = "AE-202-MS813-试装";
    const baseline = await trialData(context, designs, source, trialVersion);
    const adjusted = await openTrial(page, context, designs, source, "锁舌进深 +1.0 mm");
    const proof = adjusted.data.bom.lock_trial;
    assert.equal(proof.baseline_mesh_sha256, baseline.data.bom.lock_trial.mesh_sha256);
    assert.deepEqual(proof.hole, [22,22]);
    assert.deepEqual(proof.datum, [537.5,0,400]);
    assert.equal(proof.work_offset, 1);
    assert.equal(proof.key_minimum, .5);
    assert.equal(proof.key_samples, 91);
    assert.equal(proof.sweep.samples, 91);
    assert.deepEqual(proof.sweep.collisions, []);
    assert.ok(proof.sweep.between_samples_bound > 0);
    assert.ok(proof.pull_angle > .05 && proof.pull_angle < .07 && proof.pull_gap < .001 && proof.pull_probe_overlap > 0);

    const [oldMesh, newMesh] = await Promise.all([baseline.url, adjusted.url].map(async url => {
        const response = await context.request.get(origin + url);
        assert.ok(response.ok());
        return response.json();
    }));
    assert.deepEqual(oldMesh.faces, newMesh.faces);
    assert.deepEqual(oldMesh.lockInspection, newMesh.lockInspection);
    const changed = newMesh.parts.filter((part, i) => part.id !== oldMesh.parts[i]?.id ||
        JSON.stringify(part) !== JSON.stringify(oldMesh.parts[i]));
    assert.deepEqual(changed.map(part => part.id), ["trial-cam"]);

    await panel(page).getByText("拉门可限位 · 锁舌运动无干涉", {exact:true}).waitFor();
    await panel(page).getByText("0.50 mm", {exact:true}).waitFor();
    await button(page, "拉门承力").click();
    await panel(page).getByText(`${proof.pull_angle.toFixed(2)}°`, {exact:true}).waitFor();
    assert.equal(await button(page, "拉门承力").getAttribute("aria-pressed"), "true");
    await snapshot(page, "800mm-MS813-进深版拉门承力");
    await button(page, "解锁 90°").click();
    assert.equal(await button(page, "解锁 90°").getAttribute("aria-pressed"), "true");
    const released = await snapshot(page, "800mm-MS813-进深版解锁90度");
    await button(page, "开到 90°").click();
    await panel(page).getByText("90°", {exact:true}).waitFor();
    assert.ok(await imageDifference(page, released, await snapshot(page, "800mm-MS813-进深版开门90度")) > .02);
    const slider = panel(page).getByRole("slider", {name:"右门角度", exact:true});
    await slider.fill("0");
    await panel(page).getByText("0°", {exact:true}).waitFor();
    await button(page, "关门锁定").click();
    assert.equal(await button(page, "关门锁定").getAttribute("aria-pressed"), "true");

    const pending = await trialData(context, designs, "AE-202-MS821-试装", trialVersion);
    assert.ok(pending.data.bom.lock_trial.pending.some(line => line.includes("长度") && line.includes("待核对")));
    assert.ok(pending.data.bom.lock_trial.pending.some(line => line.includes("孔型") && line.includes("待核对")));
    return {designId:adjusted.data.id, keyClearance:proof.key_minimum, swingClearance:proof.sweep.minimum.gap,
        pullTravel:proof.pull_travel, unchangedHole:true, ms821Pending:true};
}

async function verify() {
    if (output) fs.mkdirSync(output, {recursive:true});
    const browser = await chromium.launch({channel:"chrome"});
    try {
        const context = await signInRole(browser, "engineering");
        const page = await context.newPage();
        const errors = [];
        page.on("pageerror", error => { errors.push(error.message); console.error(error.stack); });
        const designs = await call(context, designModel, "list_designs", []);
        const source = designs.find(item => item.source === "AE-202");
        const original = await call(context, designModel, "workspace", [[source.id]]);
        assert.ok(!original.bom.lock_trial, "原版柜体应仍是正式结构快照");
        if (process.argv.includes("--ms813-offset")) {
            const result = await verifyOffset(page, context, designs);
            const after = await call(context, designModel, "workspace", [[source.id]]);
            assert.equal(after.edit_number, original.edit_number);
            assert.deepEqual(after.settings, original.settings);
            assert.deepEqual(errors, []);
            console.log(JSON.stringify(result));
            return;
        }

        const door813 = await openTrial(page, context, designs, "AE-202-MS813-试装");
        const small = door813.data.bom.lock_trial;
        assert.deepEqual(small.hole, [22,22]);
        assert.equal(small.projected_past_edge, 9);
        assert.ok(small.engaged_volume > 155 && small.engaged_volume < 156);
        assert.equal(small.released_volume, 0);
        await panel(page).getByText("锁舌与左门搭边干涉", {exact:true}).waitFor();
        const interference = await snapshot(page, "800mm-MS813-锁舌与搭边");
        await button(page, "关门解锁").click();
        assert.equal(await button(page, "关门解锁").getAttribute("aria-pressed"), "true");
        assert.ok(await imageDifference(page, interference, await snapshot(page, "800mm-MS813-解锁")) > .001);
        await button(page, "看方孔").click();
        await page.getByText("方孔观察 · 右门局部", {exact:true}).waitFor();
        assert.ok(await imageDifference(page, interference, await snapshot(page, "800mm-MS813-22毫米方孔")) > .01);

        const door821 = await openTrial(page, context, designs, "AE-202-MS821-试装");
        const large = door821.data.bom.lock_trial;
        assert.equal(large.sweep.samples, 91);
        assert.deepEqual(large.retraction_collisions, []);
        assert.deepEqual(large.sweep.collisions, []);
        assert.equal(large.release_gap, 7);
        assert.ok(large.panel_overlap > 0, "现有孔型仍待校核");
        await panel(page).getByText("上下杆有效长度及采购编码待核对").waitFor();
        await panel(page).getByText("右门锁体孔型及中间锁舌待核对").waitFor();
        assert.deepEqual(await readMotion(page, door821.url), {lower:15, upper:-15, keepers:true, guides:true});
        const closed = await snapshot(page, "801mm-MS821-上下杆与扣座");
        await button(page, "关门解锁").click();
        const slider = panel(page).getByRole("slider", {name:"右门角度", exact:true});
        await slider.fill("30");
        await panel(page).getByText("30°", {exact:true}).waitFor();
        await button(page, "开到 90°").click();
        await panel(page).getByText("90°", {exact:true}).waitFor();
        assert.ok(await imageDifference(page, closed, await snapshot(page, "801mm-MS821-开到90度")) > .02);
        await slider.fill("0");
        await button(page, "关门锁定").click();
        assert.equal(await button(page, "关门锁定").getAttribute("aria-pressed"), "true");

        const after = await call(context, designModel, "workspace", [[source.id]]);
        assert.equal(after.edit_number, original.edit_number);
        assert.deepEqual(after.settings, original.settings);
        assert.deepEqual(errors, []);
        console.log(JSON.stringify({cases:[door813.data.id,door821.data.id], samples:large.sweep.samples,
            clearMm:large.sweep.minimum.gap, trialOnly:true, originalDesign:source.id}));
    } finally {
        await browser.close();
    }
}

verify().catch(error => {console.error(error.stack); process.exitCode = 1;});
