const assert = require("node:assert/strict");
const fs = require("node:fs");
const { call } = require("./verify_sheet_costs.cjs");
const { button } = require("./verify_sale_labor_freight.cjs");

const agreementModel = "nodo.contract.agreement";

function fixturePdf(stream, width = 600, height = 800) {
    const objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${width} ${height}] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>`,
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        `<< /Length ${Buffer.byteLength(stream)} >>\nstream\n${stream}endstream`,
    ];
    let pdf = "%PDF-1.4\n";
    const offsets = objects.map((object, index) => {
        const offset = Buffer.byteLength(pdf);
        pdf += `${index + 1} 0 obj\n${object}\nendobj\n`;
        return String(offset).padStart(10, "0") + " 00000 n \n";
    });
    const xref = Buffer.byteLength(pdf);
    pdf += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n${offsets.join("")}`;
    pdf += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
    return Buffer.from(pdf);
}

function signedFixture(reference) {
    const caption = `NODO AE-202 | ${reference} | SIGNING FIXTURE`;
    return fixturePdf(`BT /F1 12 Tf 44 738 Td (${caption}) Tj ET\n`);
}

async function objectAction(page, trigger, method) {
    const response = page.waitForResponse(r => r.url().endsWith(`/${method}`) && r.ok())
        .then(r => r.json());
    await trigger.click();
    const data = await response;
    assert.ok(!data.error, data.error?.data?.message);
    return data.result;
}

async function openAgreement(page, orderUrl, contractName) {
    await page.goto(orderUrl);
    await button(page, "查看合同").click();
    await page.locator('h1 [name="name"]').getByText(contractName, { exact: true }).waitFor();
}

async function verifyAgreement({ salesPage, approvalPage, url, order, version, amount, capture = async () => {} }) {
    const sales = salesPage.context();
    const approval = approvalPage.context();
    const readOrder = async () => (await call(approval, "sale.order", "read", [[order.id], [
        "name", "state", "nodo_quote_stage", "nodo_agreement_id", "nodo_active_version_id", "amount_total",
    ]]))[0];
    const accepted = await readOrder();
    assert.deepEqual([accepted.state, accepted.nodo_quote_stage, accepted.nodo_active_version_id[0]], ["sent", "accepted", version.id]);
    const [agreeId, name] = accepted.nodo_agreement_id;
    assert.match(name, /^HT-\d{4}-\d+$/);
    const readAgreement = async () => (await call(sales, agreementModel, "read", [[agreeId], [
        "source_reference", "order_id", "version_id", "state", "amount", "tax_mode", "document", "signed_filename", "confirmed_at",
    ]]))[0];
    const draft = await readAgreement();
    assert.deepEqual([draft.state, draft.order_id[0], draft.version_id[0], draft.amount, draft.tax_mode],
        ["checking", order.id, version.id, amount, "included"]);
    assert.equal(draft.source_reference, `${order.name} / V${version.number}`);
    assert.deepEqual([draft.document.number, draft.document.version, draft.document.lines[0].quantity],
        [order.name, version.number, order.quantity]);
    assert.deepEqual(draft.document.lines[0].accessories.map(item => [item.name, item.quantity]), [["A3 资料盒", 1], ["A4 资料盒", 2]]);
    const cannotConfirm = () => assert.rejects(call(approval, "sale.order", "action_confirm", [[order.id]]), /完成合同校对.*签订/);
    await cannotConfirm();
    await openAgreement(salesPage, url, name);
    await salesPage.getByText("订货明细", { exact: true }).click();
    const detail = salesPage.locator('[name="order_detail"]');
    await detail.getByText(/A3 资料盒.*× 1/).waitFor();
    await detail.getByText(/A4 资料盒.*× 2/).waitFor();
    await capture(salesPage, "01-V2合同带入订货明细");

    await salesPage.getByText("合同条款", { exact: true }).click();
    await salesPage.locator('[name="delivery_method"] .o_select_menu_toggler').click();
    await salesPage.getByRole("menuitem", { name: "送货上门", exact: true }).click();
    await objectAction(salesPage, button(salesPage, "提交合同评审"), "action_submit_review");
    assert.equal((await readAgreement()).state, "review");
    await cannotConfirm();

    await openAgreement(approvalPage, url, name);
    await objectAction(approvalPage, button(approvalPage, "通过合同评审"), "action_approve_review");
    assert.equal((await readAgreement()).state, "to_sign");
    await cannotConfirm();
    await button(approvalPage, "确认销售订单").waitFor({ state: "hidden" });

    await openAgreement(salesPage, url, name);
    await button(salesPage, "登记合同签订").click();
    const dialog = salesPage.getByRole("dialog").filter({ hasText: "登记合同签订" });
    await dialog.getByText(draft.source_reference, { exact: true }).waitFor();
    const filename = `AE-202-V${version.number}-双方签订件.pdf`;
    const proof = signedFixture(`${name} / ${draft.source_reference}`);
    await dialog.locator('input[type="file"]').setInputFiles({ name: filename, mimeType: "application/pdf", buffer: proof });
    const uploaded = dialog.locator('[name="file"] input.o_select_file_button');
    await uploaded.waitFor();
    assert.equal(await uploaded.inputValue(), filename);
    await capture(salesPage, "02-上传V2签订件");
    await objectAction(salesPage, button(dialog, "保存签订记录"), "action_sign");
    await dialog.waitFor({ state: "hidden" });
    assert.equal((await readAgreement()).state, "signed");
    await button(salesPage, "确认销售订单").waitFor({ state: "hidden" });

    await openAgreement(approvalPage, url, name);
    await button(approvalPage, "确认销售订单").click();
    await approvalPage.locator('[name="nodo_agreement_id"]').getByText(name, { exact: true }).waitFor();
    const converted = await readOrder();
    assert.deepEqual([converted.name, converted.state, converted.nodo_quote_stage, converted.nodo_active_version_id[0], converted.amount_total],
        [order.name, "sale", "sale", version.id, amount]);
    await Promise.all([1, 2].map(() => call(approval, "sale.order", "action_confirm", [[order.id]])));
    assert.equal(await call(approval, "sale.order", "search_count", [[
        ["nodo_agreement_id", "=", agreeId], ["state", "=", "sale"],
    ]]), 1);
    assert.equal(await call(approval, "nodo.contract.quote.event", "search_count", [[
        ["order_id", "=", order.id], ["kind", "=", "order_confirmed"],
    ]]), 1);
    await capture(approvalPage, "03-销售订单反查合同");

    await openAgreement(approvalPage, url, name);
    const restored = await readAgreement();
    assert.deepEqual([restored.state, restored.document, restored.signed_filename, restored.version_id[0]],
        ["confirmed", draft.document, filename, version.id]);
    assert.ok(restored.confirmed_at);
    const link = approvalPage.locator('[name="signed_file"]').getByRole("link");
    await link.waitFor();
    assert.equal((await link.innerText()).trim(), filename);
    await capture(approvalPage, "04-合同反查V2与签订件");
    const [file] = await Promise.all([approvalPage.waitForEvent("download"), link.click()]);
    assert.equal(file.suggestedFilename(), filename);
    assert.deepEqual(fs.readFileSync(await file.path()), proof);
    return name;
}

module.exports = { verifyAgreement, fixturePdf };
