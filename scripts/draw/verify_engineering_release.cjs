const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { createHash } = require("node:crypto");
const { spawnSync } = require("node:child_process");
const { call } = require("./verify_sheet_costs.cjs");
const { button } = require("./verify_sale_labor_freight.cjs");
const { action, signIn } = require("./verify_ae_quote.cjs");
const { fixturePdf } = require("./verify_agreement.cjs");

const origin = "http://127.0.0.1:8079";
const handoffModel = "nodo.contract.handoff";
const model = "nodo.draw.order.release";
const checkModel = `${model}.check`;
const designModel = "nodo.draw.design";
const jobModel = "nodo.draw.job";
const sha = content => createHash("sha256").update(content).digest("hex");
const releaseUrl = id => `${origin}/odoo/engineering-releases/${id}`;
const fileUrl = (id, key, kind = "formal") => `${origin}/nodo/draw/order-release/${id}/${kind}/${key}`;

const notes = {
    source: "隔离样单按 V2／B1 原图核对。右门铭牌的两处工艺孔对应 H1、H2。",
    sheet: "宽 1000、深 300、高 801 mm，逐面核对板厚和当前设计的展开及孔位。",
    a3: "每台 1 件，核对右门内侧 CAD 试装与隔距件、紧固说明。",
    a4: "每台 2 件，按隔离安装附图分别记录 A4-01、A4-02 的安装位置与干涉核对。",
    ms821: "按隔离装配附图核对右门锁位、上下锁杆与扣座。",
    bom: "逐行核对柜体结构与订单选配，A3 一件、A4 两件、MS821 锁具及配套锁杆逐项列明。",
};

function proof(code) {
    const lines = code === "a4"
        ? ["A4 HOLDER - A4-01 AND A4-02", "LEFT DOOR, U=140, V=240 AND V=540", "TWO LOCATIONS - CHECK AGAINST INSTALLATION VIEW"]
        : ["MS821 LOCK ASSEMBLY - DOOR LOCK, TWO RODS AND KEEPERS", "CONTROLLED BY THE MATCHED INSTALLATION DRAWING", "LOCK, RETRACT AND OPEN DOOR CHECKS"];
    const format = (size, x, y, text) => `BT /F1 ${size} Tf ${x} ${y} Td (${text}) Tj ET`;
    const stream = [format(16, 44, 740, "ISOLATED ACCEPTANCE DATA - AE-202 B1"),
        ...lines.map((line, i) => format(11, 44, 687 - 24 * i, line))].join("\n") + "\n";
    return fixturePdf(stream).toString("base64");
}

async function read(ctx, id) {
    return (await call(ctx, model, "read", [[id], ["name", "state", "blockers", "job_state", "job_note", "job_id",
        "quote_reference", "drawing_revision", "manifest", "archive_digest", "released_by", "design_edit"]]))[0];
}

async function setChecks(ctx, id, missing = "", holeU = 92) {
    const checks = await call(ctx, checkModel, "search_read", [[['release_id', '=', id]], ["code", "verdict"]]);
    assert.equal(checks.length, 6);
    for (const item of checks) {
        const values = { verdict: item.code === missing ? "pending" : "passed",
            evidence: item.code === "sheet" ? `${notes.sheet} 安装板 H3 横向 ${holeU} mm。` : notes[item.code] };
        if (["a4", "ms821"].includes(item.code) && values.verdict === "passed") {
            values.filename = `${item.code.toUpperCase()}-安装校核.pdf`;
            values.evidence_pdf = proof(item.code);
        } else if (item.code === missing) {
            Object.assign(values, { evidence: "", filename: false, evidence_pdf: false });
        }
        await call(ctx, checkModel, "write", [[item.id], values]);
    }
}

async function completeCheckInWorkbench(page, release, code, name) {
    await page.getByRole("row").filter({ has: page.getByRole("cell", { name, exact: true }) }).click();
    const dialog = page.getByRole("dialog");
    await dialog.locator('[name="verdict"] .o_select_menu_toggler').click();
    await page.getByText("已通过", { exact: true }).filter({ visible: true }).last().click();
    await dialog.locator('[name="evidence"] textarea').fill(notes[code]);
    const filename = `${code.toUpperCase()}-安装校核.pdf`;
    await dialog.locator('input[type="file"]').setInputFiles({ name: filename, mimeType: "application/pdf",
        buffer: Buffer.from(proof(code), "base64") });
    await dialog.locator('.o_form_button_save').click();
    await dialog.waitFor({ state: "hidden" });
    const saved = page.waitForResponse(r => r.url().includes(`/call_kw/${model}/web_save`) && r.ok());
    await page.locator('.o_form_status_indicator .o_form_button_save').click();
    const { error } = await (await saved).json();
    assert.ok(!error, error?.data?.message);
    const [check] = await call(page.context(), checkModel, "search_read", [[['release_id', '=', release], ['code', '=', code]],
        ["verdict", "filename"]]);
    assert.deepEqual([check.verdict, check.filename], ["passed", filename]);
    await page.locator('[name="blockers"]').waitFor({ state: "hidden" });
}

async function changeHole(ctx, design, u) {
    const current = await call(ctx, designModel, "workspace", [[design]]);
    const holes = [
        { id: "H1", face: "door_right", type: "circle", diameter: 5, u: 105, v: 700 },
        { id: "H2", face: "door_right", type: "circle", diameter: 5, u: 170, v: 700 },
        { id: "H3", face: "mount", type: "circle", diameter: 6, u, v: 94 },
    ];
    const result = await call(ctx, designModel, "apply_design", [[design], current.edit_number, { ...current.settings, holes }, "save"]);
    assert.deepEqual(result.issues, []);
}

async function waitForCandidate(ctx, id) {
    const until = Date.now() + 12 * 60_000;
    while (Date.now() < until) {
        const record = await read(ctx, id);
        if (record.job_state === "done") return record;
        if (record.job_state === "failed") throw Error(`${record.name} CAD ${record.job_note}`);
        await new Promise(resolve => setTimeout(resolve, 2500));
    }
    throw Error("等待隔离样单的候选 CAD 图包超时");
}

function inspectBundle(body, holeU, revision) {
    const verify = String.raw`
import csv, hashlib, io, json, sys, zipfile
raw = sys.stdin.buffer.read()
with zipfile.ZipFile(io.BytesIO(raw)) as pack:
    manifest = json.loads(pack.read('工程放行清单.json'))
    assert manifest['engineering_revision'] == sys.argv[1]
    assert manifest['quote'].endswith(' / V2') and manifest['drawing_revision'] == 'B1'
    assert pack.testzip() is None
    for item in manifest['files'].values():
        data = pack.read(item['path'])
        assert len(data) == item['size']
        assert hashlib.sha256(data).hexdigest() == item['sha256']
    cover = pack.read('工程放行单.txt').decode('utf-8-sig')
    assert all(value in cover for value in [manifest['order'], 'V2', 'B1', sys.argv[1], '技术负责人'])
    assert manifest['files']['source_pdf']['sha256'] == manifest['source_sha256']
    assert pack.read('校核/a4.pdf').startswith(b'%PDF-') and pack.read('校核/ms821.pdf').startswith(b'%PDF-')
    rows = list(csv.reader(io.StringIO(pack.read('工程BOM.csv').decode('utf-8-sig'))))
    assert rows[1][4] == sys.argv[1] and rows[1][5] == '1'
    for code, qty in [('JN-ATT-010', '1'), ('JN-ATT-011', '2'), ('30104000002', '1'),
                      ('30199000155', '1'), ('30199000156', '1')]:
        matching = [row for row in rows[4:] if row[2] == code]
        assert len(matching) == 1 and matching[0][6:8] == [qty, qty], (code, matching)
        if code != 'JN-ATT-010':
            assert matching[0][8] in pack.namelist()
    hole_rows = list(csv.reader(io.StringIO(pack.read('孔位表.csv').decode('utf-8-sig'))))
    assert len([row for row in hole_rows if row[0] in ('H1', 'H2', 'H3')]) == 3
    assert float(next(row for row in hole_rows if row[0] == 'H3')[4]) == float(sys.argv[2])
    drawing = next(row['key'] for row in manifest['drawings'] if row['category'] == 'assembly')
    print(json.dumps({'dwg': drawing, 'bomRows': len(rows) - 4, 'holeU': float(sys.argv[2])}))
`;
    const result = spawnSync("python", ["-c", verify, revision, String(holeU)], { input: body, maxBuffer: 400_000 });
    assert.equal(result.status, 0, result.stderr?.toString() || String(result.error));
    return JSON.parse(result.stdout);
}

async function currentArchive(ctx, id, holeU, revision) {
    const record = await read(ctx, id);
    assert.deepEqual([record.state, record.name, record.drawing_revision, record.released_by[1]],
        ["released", revision, "B1", "技术负责人"]);
    const response = await ctx.request.get(fileUrl(id, "bundle"));
    assert.equal(response.status(), 200);
    const body = await response.body();
    assert.equal(sha(body), record.archive_digest);
    const { dwg, bomRows } = inspectBundle(body, holeU, revision);
    for (const key of ["bom", dwg]) {
        const download = await ctx.request.get(fileUrl(id, key));
        assert.equal(download.status(), 200);
        assert.equal(sha(await download.body()), record.manifest.files[key].sha256);
    }
    return { body, record, bomRows };
}

async function rememberJobFolders(engineering, design) {
    const jobs = await call(engineering, jobModel, "search_read", [[['design_id', '=', design]], ["token"]]);
    const tokens = jobs.map(job => job.token);
    assert.ok(tokens.every(token => /^[0-9a-f]{32}$/.test(token)));
    if (tokens.length) {
        const exchange = path.resolve(__dirname, "../../.nodo-draw/exchange");
        fs.appendFileSync(path.join(exchange, `${process.env.NODO_DRAW_BROWSER_DB}-ae-quote-jobs.txt`), "\n" + tokens.join("\n"));
    }
}

async function releaseEngineeringRevision({ engineeringPage, leadPage, id, revision, holeU }) {
    const engineering = engineeringPage.context();
    const lead = leadPage.context();
    await setChecks(engineering, id, "", holeU);
    await engineeringPage.goto(releaseUrl(id));
    await action(engineeringPage, "提交技术复核", "action_submit_release");
    const submitted = await read(engineering, id);
    assert.equal(submitted.state, "review");
    await assert.rejects(call(engineering, model, "action_approve_release", [[id]]), /无权/);
    assert.equal((await lead.request.get(fileUrl(id, "bundle"))).status(), 404);
    assert.equal((await engineering.request.get(`${origin}/nodo/draw/file/${submitted.job_id[0]}/bundle`)).status(), 404);
    console.log(`${revision} 候选 CAD 已提交`);
    await waitForCandidate(lead, id);
    const candidate = await lead.request.get(fileUrl(id, "assembly", "candidate"));
    assert.equal(candidate.status(), 200);
    assert.match(candidate.headers()["content-type"], /svg/);
    const candidateBom = await lead.request.get(fileUrl(id, "bom", "candidate"));
    assert.equal(candidateBom.status(), 200);
    assert.match((await candidateBom.body()).toString("utf8"), /A4 资料盒/);
    assert.equal((await lead.request.get(fileUrl(id, "bundle"))).status(), 404);
    await leadPage.goto(releaseUrl(id));
    await action(leadPage, "复核并正式放行", "action_approve_release", true);
    await button(leadPage, "下载正式图包").waitFor();
    return currentArchive(lead, id, holeU, revision);
}

async function verifyEngineeringRelease({ browser, salesPage, engineeringPage, order, url, capture }) {
    const engineering = engineeringPage.context();
    const lead = await signIn(browser, "release");
    const leadPage = await lead.newPage();
    leadPage.setDefaultTimeout(14000);
    const [handoff] = await call(engineering, handoffModel, "search_read", [[['order_reference', '=', order.name]], ["quote_reference", "drawing_revision"]]);
    assert.deepEqual([handoff.quote_reference, handoff.drawing_revision], [`${order.name} / V2`, "B1"]);
    await engineeringPage.goto(`${origin}/odoo/order-handoffs/${handoff.id}`);
    await action(engineeringPage, "接收交接", "action_receive");
    await button(engineeringPage, "打开订单工程副本").click();
    await engineeringPage.waitForURL(/\/technical-workbench\?design=\d+/);
    const design = Number(new URL(engineeringPage.url()).searchParams.get("design"));
    try {
        await button(engineeringPage.locator('.nd-workbar'), "技术校核").click();
        await engineeringPage.locator('.nd-order-release-form').waitFor();
        const [first] = await call(engineering, model, "search_read", [[['handoff_id', '=', handoff.id]], ["name"]]);
        assert.equal(first.name, "V01");
        await changeHole(engineering, design, 92);
        for (const [missing, name, file] of [["a4", "A4 资料盒", "01-A4待核对拦截"],
            ["ms821", "MS821 锁具", "02-MS821待核对拦截"]]) {
            const message = `${name} · 待核对`;
            await setChecks(engineering, first.id, missing);
            await engineeringPage.goto(releaseUrl(first.id));
            await engineeringPage.locator('[name="blockers"]').getByText(message, { exact: true }).waitFor();
            await button(engineeringPage, "提交技术复核").waitFor({ state: "hidden" });
            await assert.rejects(call(engineering, model, "action_submit_release", [[first.id]]), new RegExp(message));
            assert.equal((await lead.request.get(fileUrl(first.id, "bundle"))).status(), 404);
            await capture(engineeringPage, file);
            await completeCheckInWorkbench(engineeringPage, first.id, missing, name);
        }

        async function releaseVersion(id, revision, holeU, picture) {
            const archive = await releaseEngineeringRevision({ engineeringPage, leadPage, id, revision, holeU });
            await capture(leadPage, picture);
            return archive;
        }

        const v1 = await releaseVersion(first.id, "V01", 92, "03-V01已放行");
        await engineeringPage.goto(releaseUrl(first.id));
        await button(engineeringPage, "新建改版").click();
        await engineeringPage.locator('[name="name"]').getByText("V02", { exact: true }).waitFor();
        const [second] = await call(engineering, model, "search_read", [[['handoff_id', '=', handoff.id], ['name', '=', 'V02']], ["name"]]);
        await setChecks(engineering, second.id);
        await changeHole(engineering, design, 112);
        await assert.rejects(call(engineering, model, "action_submit_release", [[second.id]]), /设计已变化/);
        const v2 = await releaseVersion(second.id, "V02", 112, "04-V02重新校核放行");
        assert.notEqual(v1.record.archive_digest, v2.record.archive_digest);
        assert.notEqual(v1.record.design_edit, v2.record.design_edit);

        await salesPage.goto(url);
        await button(salesPage, "技术交接").click();
        await button(salesPage, "放行记录").click();
        for (const [revision, state] of [["V01", "已替代"], ["V02", "已放行"]]) {
            const row = salesPage.getByRole("row").filter({ hasText: revision });
            await row.getByText(state, { exact: true }).waitFor();
        }
        await capture(salesPage, "05-订单反查V01与V02");
        await salesPage.getByRole("row").filter({ hasText: "V01" }).click();
        const [download] = await Promise.all([salesPage.waitForEvent("download"), button(salesPage, "下载正式图包").click()]);
        assert.match(download.suggestedFilename(), /-V01-正式工程图包\.zip$/);
        assert.deepEqual(fs.readFileSync(await download.path()), v1.body);
        return { order: order.name, quote: "V2", drawing: "B1", v01: v1.record.archive_digest, v02: v2.record.archive_digest,
            bomRows: v2.bomRows, hole: [92, 112], historyPreserved: true };
    } finally {
        await rememberJobFolders(engineering, design);
    }
}

module.exports = { verifyEngineeringRelease, releaseEngineeringRevision, changeHole, setChecks, rememberJobFolders };
