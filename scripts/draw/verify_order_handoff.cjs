const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { fixturePdf } = require("./verify_agreement.cjs");
const { call } = require("./verify_sheet_costs.cjs");
const { button } = require("./verify_sale_labor_freight.cjs");

const model = "nodo.contract.handoff";
const origin = "http://127.0.0.1:8079";
const drawingNumber = "AE-202-GA";
const requirements = "B1 铭牌改至右门内侧上方标注位置。柜体尺寸、开门组合和资料盒用量按 V2 确认。";

function drawing(revision) {
    const b1 = revision === "B1";
    const plateX = b1 ? 440 : 220;
    const text = (size, x, y, value) => `BT /F1 ${size} Tf ${x} ${y} Td (${value}) Tj ET`;
    const line = (x, y, xx, yy) => `${x} ${y} m ${xx} ${yy} l S`;
    const stream = [
        "0.12 0.22 0.19 RG 0.12 0.22 0.19 rg 1.2 w",
        "30 28 840 584 re S",
        text(24, 67, 563, "AE-202   DOUBLE DOOR ENCLOSURE"),
        text(12, 67, 541, "GENERAL ARRANGEMENT  /  ALL DIMENSIONS IN mm"),
        "146 167 405 324 re S", "156 177 385 304 re S", line(349, 177, 349, 481),
        "326 306 7 35 re S", "367 306 7 35 re S", "646 167 122 324 re S", "655 177 104 304 re S",
        "[5 4] 0 d 0.65 w", "404 232 92 151 re S", "[] 0 d",
        text(10, 418, 304, "A3 HOLDER"),
        line(146, 153, 146, 131), line(551, 153, 551, 131), line(146, 141, 551, 141), text(13, 330, 150, "1000"),
        line(132, 167, 108, 167), line(132, 491, 108, 491), line(118, 167, 118, 491), text(13, 81, 326, "801"),
        line(646, 153, 646, 131), line(768, 153, 768, 131), line(646, 141, 768, 141), text(13, 693, 150, "300"),
        text(12, 313, 116, "FRONT VIEW"), text(12, 678, 116, "SIDE VIEW"),
        "0.11 0.32 0.60 RG 0.11 0.32 0.60 rg 1.5 w", `${plateX} 442 66 22 re S`,
        line(plateX + 33, 464, plateX + 33, 503), text(10, plateX - 24, 509, b1 ? "B1  NAMEPLATE LOCATION" : "A0  NAMEPLATE LOCATION"),
        "0.12 0.22 0.19 RG 0.12 0.22 0.19 rg 0.75 w", line(30, 98, 870, 98), line(554, 28, 554, 98),
        text(12, 50, 73, b1 ? "B1 CHANGE: relocate nameplate on the right door." : "A0 ISSUE: nameplate on the left door."),
        text(11, 50, 49, "SECC  /  RAL7035  /  1000 W x 300 D x 801 H"),
        text(15, 575, 71, drawingNumber), text(12, 575, 49, `REVISION ${revision}`),
        line(740, 28, 740, 98), text(11, 766, 72, "SHEET"), text(15, 766, 48, "01 / 01"),
    ].join("\n") + "\n";
    return { name: `AE-202-总装-${revision}.pdf`, mimeType: "application/pdf", buffer: fixturePdf(stream, 900, 640) };
}

async function submit(page, dialog, label, method, errorPattern) {
    const [response] = await Promise.all([
        page.waitForResponse(r => r.url().endsWith(`/${method}`) && r.ok()),
        button(dialog, label).click(),
    ]);
    const { error } = await response.json();
    if (errorPattern) {
        assert.match(error?.data?.message || "", errorPattern);
        return;
    }
    assert.ok(!error, error?.data?.message);
    await dialog.waitFor({ state: "hidden" });
}

async function archiveQuoteDrawing(page, url, revision) {
    await page.goto(url);
    const [opened] = await Promise.all([
        page.waitForResponse(r => r.url().endsWith('/action_nodo_archive_handoff_drawing') && r.ok()),
        button(page, "归档交接图纸").click(),
    ]);
    const { error } = await opened.json();
    assert.ok(!error, error?.data?.message);
    const dialog = page.getByRole("dialog").filter({ hasText: "归档交接图纸" });
    await dialog.locator('[name="drawing_number"] input').fill(drawingNumber);
    await dialog.locator('[name="drawing_revision"] input').fill(revision);
    await dialog.locator('[name="requirements"] textarea').fill(revision === "B1" ? requirements : "铭牌位置见 A0 总装图。");
    await dialog.locator('input[type="file"]').setInputFiles(drawing(revision));
    await submit(page, dialog, "归档原图", "action_submit");
    await page.locator('[name="nodo_handoff_archive_label"]').getByText(`${drawingNumber} · ${revision} · AE-202-总装-${revision}.pdf`).waitFor();
}

async function assertDrawing(page, id) {
    const frame = page.frameLocator('iframe[name="drawing_pdf"]');
    await frame.locator(".page canvas").first().waitFor();
    await frame.locator(".textLayer").getByText("REVISION B1", { exact: true }).waitFor();
    const file = await page.request.get(`${origin}/web/content?model=${model}&field=drawing_pdf&id=${id}`);
    assert.equal(file.status(), 200);
    assert.deepEqual(await file.body(), drawing("B1").buffer);
}

async function verifyOrderHandoff({ salesPage, approvalPage, engineeringPage, order, url, capture }) {
    const engineering = engineeringPage.context();
    const [record] = await call(engineering, model, "search_read", [[['order_reference', '=', order.name]], [
        "id", "quote_reference", "drawing_revision", "drawing_number", "quantity", "state",
    ]]);
    assert.deepEqual([record.quote_reference, record.drawing_revision, record.drawing_number, record.quantity, record.state],
        [`${order.name} / V2`, "B1", drawingNumber, 1, "pending"]);
    const orderDomain = [["order_reference", "=", order.name]];
    assert.equal(await call(engineering, model, "search_count", [orderDomain]), 1);
    const read = async () => (await call(engineering, model, "read", [[record.id],
        ["state", "drawing_revision", "received_by", "received_at", "return_note", "drawing_filename"]]))[0];

    await engineeringPage.goto(`${origin}/odoo/technical-workbench`);
    await button(engineeringPage.locator(".nd-workbar"), "订单交接").click();
    const row = engineeringPage.getByRole("row").filter({ hasText: `${order.name} · 01` });
    await row.getByText("待接收", { exact: true }).waitFor();
    await row.click();
    await assertDrawing(engineeringPage, record.id);
    await engineeringPage.getByText("1000 × 300 × 801 mm", { exact: true }).waitFor();
    await engineeringPage.getByText(requirements, { exact: true }).waitFor();
    for (const [name, quantity, status] of [["A3 资料盒", 1, "右门内侧试装"], ["A4 资料盒", 2, "工程待核对"],
        ["MS821 大锁", 1, "工程待核对"]]) {
        const detail = engineeringPage.getByRole("row").filter({ hasText: name });
        assert.equal(await detail.getByText(`${quantity} 件`, { exact: true }).count(), 2);
        await detail.getByText(new RegExp(status)).waitFor();
    }
    const handoffUrl = engineeringPage.url();
    await capture(engineeringPage, "01-V2原图与选配");

    const reason = "请补交客户确认的 B1 总装原图，保留 V2 的图号和版次。";
    await button(engineeringPage, "退回交接").click();
    const returnDialog = engineeringPage.getByRole("dialog").filter({ hasText: "退回交接" });
    await returnDialog.locator('[name="reason"] .o_select_menu_toggler').click();
    await engineeringPage.getByRole("menuitem", { name: "原图缺失或无法读取", exact: true }).click();
    await returnDialog.locator('[name="note"] textarea').fill(reason);
    await submit(engineeringPage, returnDialog, "确认退回", "action_return");
    await engineeringPage.getByText("暂无可交接原图", { exact: true }).waitFor();
    await button(engineeringPage, "接收交接").waitFor({ state: "hidden" });
    await assert.rejects(call(engineering, model, "action_receive", [[record.id]]), /缺少客户确认原图/);
    await capture(engineeringPage, "02-缺图退回");

    await salesPage.goto(url);
    await button(salesPage, "技术交接").click();
    await button(salesPage, "补齐资料并重提").click();
    const supplement = salesPage.getByRole("dialog").filter({ hasText: "补齐资料并重提" });
    await supplement.locator('[name="supplement_note"] textarea').fill("补交客户确认的 V2 总装 B1 原图。");
    const old = { ...drawing("A0"), name: drawing("B1").name };
    await supplement.locator('input[type="file"]').setInputFiles(old);
    await submit(salesPage, supplement, "保存并重提", "action_submit", /文件内容与客户确认版本的归档原图不一致/);
    const blocked = salesPage.getByRole("dialog").filter({ hasText: "文件内容与客户确认版本的归档原图不一致" });
    await blocked.waitFor();
    assert.equal((await read()).state, "returned");
    await capture(salesPage, "03-错版文件被拦截");
    await blocked.getByRole("button", { name: /^(确定|关闭|确认)$/ }).last().click();
    await blocked.waitFor({ state: "hidden" });
    await supplement.locator('input[type="file"]').setInputFiles(drawing("B1"));
    await submit(salesPage, supplement, "保存并重提", "action_submit");
    assert.equal((await read()).state, "pending");

    await engineeringPage.goto(handoffUrl);
    await assertDrawing(engineeringPage, record.id);
    await button(engineeringPage, "接收交接").click();
    await button(engineeringPage, "打开订单工程副本").waitFor();
    const accepted = await read();
    assert.deepEqual([accepted.state, accepted.drawing_revision, accepted.return_note], ["accepted", "B1", reason]);
    assert.ok(accepted.received_at && accepted.received_by);
    await engineeringPage.reload();
    await assertDrawing(engineeringPage, record.id);
    const history = engineeringPage.locator('[name="timeline"]');
    for (const event of ["技术接收", "销售补件重提", "技术退回", "销售订单确认"]) {
        await history.getByText(event, { exact: true }).waitFor();
    }
    await history.scrollIntoViewIfNeeded();
    await capture(engineeringPage, "04-重开反查接收与补件");
    await Promise.all([1, 2].map(() => call(approvalPage.context(), "sale.order", "action_confirm", [[order.id]])));
    assert.equal(await call(engineering, model, "search_count", [orderDomain]), 1);

    await button(engineeringPage, "打开订单工程副本").click();
    await engineeringPage.waitForURL(/\/technical-workbench\?design=\d+/);
    const designId = Number(new URL(engineeringPage.url()).searchParams.get("design"));
    await engineeringPage.getByText("订单工程副本 · B1", { exact: true }).waitFor();
    await engineeringPage.locator('.nd-assembly').getByText('A3 资料盒', { exact: true }).first().waitFor();
    const [job] = await call(engineering, "nodo.draw.job", "search_read", [[
        ["design_id", "=", designId], ["operation", "=", "preview"],
    ], ["token"]]);
    assert.match(job.token, /^[0-9a-f]{32}$/);
    const exchange = path.resolve(__dirname, "../../.nodo-draw/exchange");
    fs.appendFileSync(path.join(exchange, `${process.env.NODO_DRAW_BROWSER_DB}-ae-quote-jobs.txt`), `\n${job.token}`);
    const design = await call(engineering, "nodo.draw.design", "workspace", [[designId]]);
    assert.deepEqual([design.order_handoff.id, design.order_handoff.quote, design.order_handoff.drawing,
        design.settings.width, design.settings.depth, design.settings.height], [record.id, `${order.name} / V2`, "B1", 1000, 300, 801]);
    assert.equal(await button(engineeringPage, "一键出图").isEnabled(), false);
    await assert.rejects(call(engineering, "nodo.draw.design", "apply_design", [[designId], design.edit_number, {}, "generate"]), /正式出图尚未开放/);
    assert.deepEqual(design.settings.instances.map(item => [item.code, item.face]), [["JN-ATT-010", "door_right"]]);
    const canvas = engineeringPage.locator('.nd-three-host canvas');
    await canvas.waitFor({ timeout: 75_000 });
    const preview = (await call(engineering, "nodo.draw.design", "workspace", [[designId]])).jobs.find(row => row.id === job.id);
    assert.equal(preview.state, "done");
    const mesh = await engineering.request.get(`${origin}/nodo/draw/file/${job.id}/mesh`);
    assert.ok(mesh.ok());
    const mounted = (await mesh.json()).parts.filter(part => part.accessoryId === design.settings.instances[0].id);
    assert.deepEqual(mounted.map(part => [part.group, part.valid]), [["door_right", true]]);
    await button(engineeringPage, "打开柜门").click({ timeout: 75_000 });
    await button(engineeringPage, "合上柜门").waitFor();
    const viewport = await canvas.boundingBox();
    const x = viewport.x + viewport.width * .43;
    const y = viewport.y + viewport.height * .55;
    await engineeringPage.mouse.move(x, y);
    await engineeringPage.mouse.down();
    await engineeringPage.mouse.move(x + 185, y, { steps: 16 });
    await engineeringPage.mouse.up();
    await engineeringPage.waitForTimeout(450); // Let the open-door view settle before capture.
    await capture(engineeringPage, "05-打开订单工程副本");
    await engineeringPage.getByRole("link", { name: "订单工程副本 · B1", exact: true }).click();
    await assertDrawing(engineeringPage, record.id);
    return { id: record.id, design: designId, order: order.name, quote: "V2", drawing: "B1", handoffCount: 1 };
}

module.exports = { archiveQuoteDrawing, verifyOrderHandoff };
