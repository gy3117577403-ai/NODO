const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const { action, signIn } = require('./verify_ae_quote.cjs');
const { button } = require('./verify_sale_labor_freight.cjs');
const { call } = require('./verify_sheet_costs.cjs');
const { fixturePdf } = require('./verify_agreement.cjs');
const { releaseEngineeringRevision, changeHole, rememberJobFolders } = require('./verify_engineering_release.cjs');
const { sendToPurchase, nextVersion, createPurchase, confirmPurchase, one, read } = require('./verify_engineering_procurement.cjs');

const origin = 'http://127.0.0.1:8079';
const model = 'nodo.mrp.handoff';
const jobModel = 'nodo.mrp.execution';
const intakeModel = 'nodo.mrp.intake';
const pickingModel = 'stock.picking';
const moveModel = 'stock.move';
const supplyModel = 'nodo.supply.engineering';
const materialModel = `${supplyModel}.material`;
const releaseModel = 'nodo.draw.order.release';
const targetSheet = '冷轧板 · 1.5 mm';
const productionUrl = id => `${origin}/odoo/production-handoffs/${id}`;
const jobUrl = id => `${origin}/odoo/workshop-jobs/${id}`;
const field = (page, name) => page.locator(`[name="${name}"]`);

async function makePage(ctx) {
    const page = await ctx.newPage();
    page.setDefaultTimeout(18000);
    return page;
}

async function acceptPurchaseReceipt(ctx, purchaseId, readyQuantity) {
    const stock = await one(ctx, pickingModel, [['purchase_id', '=', purchaseId], ['state', 'not in', ['done', 'cancel']]], ['move_ids', 'name']);
    assert.equal(stock.move_ids.length, 1);
    await call(ctx, moveModel, 'write', [stock.move_ids, { quantity: readyQuantity, picked: true }]);
    await call(ctx, pickingModel, 'button_validate', [[stock.id]]);
    const receipt = await read(ctx, pickingModel, stock.id, ['state', 'location_dest_id']);
    assert.equal(receipt.state, 'done');
    return receipt;
}

async function allocateApprovedStock(ctx, warehouse, destination, parts) {
    const picking = await call(ctx, pickingModel, 'create', [{ picking_type_id: warehouse.int_type_id[0],
        location_id: warehouse.lot_stock_id[0], location_dest_id: destination, origin: '本批已合格库存分配',
        move_ids: parts.map(row => [0, 0, { product_id: row.product.id, uom_id: row.product.uom_id[0], product_uom_qty: row.quantity }]) }]);
    await call(ctx, pickingModel, 'action_confirm', [[picking]]);
    await call(ctx, pickingModel, 'action_assign', [[picking]]);
    const stock = await read(ctx, pickingModel, picking, ['state', 'move_ids']);
    assert.equal(stock.state, 'assigned');
    await call(ctx, moveModel, 'write', [stock.move_ids, { picked: true }]);
    await call(ctx, pickingModel, 'button_validate', [[picking]]);
    assert.equal((await read(ctx, pickingModel, picking, ['state'])).state, 'done');
}

async function expectJobStatus(page, id, status) {
    await page.goto(jobUrl(id));
    await page.locator('.nd-production-job').waitFor();
    await field(page, 'status').getByText(status, { exact: true }).waitFor();
}

function inspectPack(body, engineering, hole) {
    const script = String.raw`
import csv, hashlib, io, json, sys, zipfile
with zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())) as z:
    manifest = json.loads(z.read('工单放行清单.json'))
    assert manifest['engineering_revision'] == sys.argv[1] and manifest['customer_revision'] == 'B1'
    assert manifest['quote'].endswith(' / V2')
    assert manifest['source_sha256'] == sys.argv[2]
    files = manifest['files']
    for key, entry in files.items():
        assert hashlib.sha256(z.read(entry['path'])).hexdigest() == entry['sha256']
    bom = list(csv.reader(io.StringIO(z.read('工程BOM.csv').decode('utf-8-sig'))))
    assert bom[1][3:5] == ['B1', sys.argv[1]]
    assert files['bom']['sha256'] == sys.argv[3]
    if sys.argv[4] != 'none':
        assert any(entry['path'].endswith('.dwg') for entry in files.values())
        holes = list(csv.reader(io.StringIO(z.read('孔位表.csv').decode('utf-8-sig'))))
        h3 = next(row for row in holes if row[0] == 'H3')
        assert float(h3[4]) == float(sys.argv[4])
    if sys.argv[5] == 'blank':
        assert len(files) == 2 and 'layout' in files
    print(json.dumps(files))
`;
    const result = spawnSync('python', ['-c', script, engineering.record.name, engineering.record.archive_digest,
        engineering.record.manifest.files.bom.sha256, hole === 'blank' ? 'none' : String(hole ?? 'none'), String(hole)], { input: body });
    assert.equal(result.status, 0, result.stderr?.toString() || String(result.error));
    const files = JSON.parse(result.stdout);
    for (const [key, entry] of Object.entries(files)) {
        if (key !== 'layout') assert.equal(entry.sha256, engineering.record.manifest.files[key].sha256);
    }
    return files;
}

async function download(ctx, job, mode, engineering, hole) {
    const response = await ctx.request.get(`${origin}/nodo/production/job/${job}/${mode}`);
    assert.equal(response.status(), 200);
    return inspectPack(await response.body(), engineering, hole);
}

async function verifyProductionHandoff({ browser, engineeringPage, order, capture }) {
    const engineering = engineeringPage.context();
    const [lead, buyer, planner, operator, quality, warehouseUser] = await Promise.all(
        ['release', 'buyer', 'planner', 'operator', 'quality', 'warehouse'].map(role => signIn(browser, role)));
    const [leadPage, buyerPage, plannerPage, operatorPage, qualityPage] = await Promise.all(
        [lead, buyer, planner, operator, quality].map(makePage));
    const source = await one(engineering, 'nodo.contract.handoff', [['order_reference', '=', order.name]], ['quote_reference', 'drawing_revision']);
    assert.deepEqual([source.quote_reference, source.drawing_revision], [`${order.name} / V2`, 'B1']);
    await engineeringPage.goto(`${origin}/odoo/order-handoffs/${source.id}`);
    await action(engineeringPage, '接收交接', 'action_receive');
    await button(engineeringPage, '打开订单工程副本').click();
    await engineeringPage.waitForURL(/\/technical-workbench\?design=\d+/);
    const design = Number(new URL(engineeringPage.url()).searchParams.get('design'));
    try {
        const build = async (id, revision, holeU) => {
            await changeHole(engineering, design, holeU);
            return releaseEngineeringRevision({ engineeringPage, leadPage, id, revision, holeU });
        };
        await button(engineeringPage.locator('.nd-workbar'), '技术校核').click();
        await engineeringPage.locator('.nd-order-release-form').waitFor();
        const first = await one(engineering, releaseModel, [['handoff_id', '=', source.id]], ['name']);
        await build(first.id, 'V01', 92);
        const v02 = await nextVersion(engineeringPage, first.id, source.id, 'V02');
        await build(v02, 'V02', 112);
        const v03 = await nextVersion(engineeringPage, v02, source.id, 'V03');
        const oldEngineering = await build(v03, 'V03', 132);
        console.log('V03 工程图纸和 BOM 已锁定');
        const supply = await one(buyer, supplyModel, [['order_reference', '=', order.name]], ['state']);
        await sendToPurchase(leadPage, buyerPage, v03, supply.id);
        const caseRecord = await one(planner, model, [['order_reference', '=', order.name]], ['warehouse_id', 'version']);
        assert.equal(caseRecord.version, 'V03');
        const vendor = await one(buyer, 'res.partner', [['name', '=', '澄野物料']], ['name']);
        const materials = await call(buyer, materialModel, 'search_read', [[['flow_id', '=', supply.id], ['needed', '=', true]],
            ['code', 'kind', 'bom_qty']]);
        const planMaterial = (row, qty) => call(lead, materialModel, 'write', [[row.id], { planned_qty: qty,
            plan_basis: `本批批准排版用料 ${qty} 张。` }]);
        const sheet = materials.find(row => row.code === targetSheet);
        assert.ok(sheet);
        const inStock = [];
        let otherSheet = 0;
        for (const row of materials) {
            let code = row.code;
            if (row.kind === 'raw') {
                code = row === sheet ? 'AE-SHEET-PURCHASE-01' : `AE-SHEET-PROD-${String(++otherSheet).padStart(2, '0')}`;
                await planMaterial(row, row === sheet ? 2 : 1);
            }
            const product = await one(buyer, 'product.product', [['default_code', '=', code]], ['uom_id']);
            await call(buyer, materialModel, 'write', [[row.id], { product_id: product.id, supplier_id: vendor.id,
                mapping_basis: '隔离样单，同版工程材料与确认实物料号一一核对。', needed_on: '2026-12-10' }]);
            if (row !== sheet && row.code !== 'JN-ATT-011') inStock.push({ product, quantity: row.kind === 'raw' ? 1 : row.bom_qty });
        }
        const firstBuy = await createPurchase(buyerPage, supply.id, targetSheet, 2);
        await confirmPurchase(buyerPage, engineeringPage, firstBuy);
        await planMaterial(sheet, 3);
        const secondBuy = await createPurchase(buyerPage, supply.id, targetSheet, 1);
        await confirmPurchase(buyerPage, engineeringPage, secondBuy);

        const template = await one(planner, 'mrp.bom', [['code', '=', 'AE-202-生产工序']], ['code']);
        const staff = await one(planner, 'res.users', [['name', '=', '车间操作工']], ['name']);
        await call(planner, model, 'write', [[caseRecord.id], { template_id: template.id, operator_id: staff.id,
            planned_on: '2026-12-09 01:00:00' }]);
        await plannerPage.goto(productionUrl(caseRecord.id));
        await action(plannerPage, '接收生产批次', 'action_accept');
        const batch = await read(planner, model, caseRecord.id, ['warehouse_id', 'intake_location_id', 'ready_location_id']);
        const warehouse = await read(warehouseUser, 'stock.warehouse', batch.warehouse_id[0], ['int_type_id', 'lot_stock_id']);
        await allocateApprovedStock(warehouseUser, warehouse, batch.ready_location_id[0], inStock);
        const pdf = fixturePdf('BT /F1 14 Tf 44 734 Td (ISOLATED PANEL NESTING - PLATE BLANKS ONLY) Tj ET\n'
            + '1 w 44 468 140 180 re S 190 468 140 180 re S 337 468 140 180 re S\n');
        await call(lead, model, 'write', [[batch.id], { layout_pdf: pdf.toString('base64'),
            layout_note: '按三张原板统一排板坯。安装板 H3 由后加工工位单独加工。' }]);
        await leadPage.goto(productionUrl(batch.id));
        await action(leadPage, '核定工艺与备料', 'action_review_process');
        await plannerPage.reload();
        await action(plannerPage, '生成制造单与工单', 'action_create_manufacturing');
        await call(planner, model, 'action_create_manufacturing', [[batch.id]]);
        const parts = await read(planner, model, batch.id, ['job_ids', 'production_name']);
        assert.equal(parts.job_ids.length, 4);
        const getJob = scope => one(planner, jobModel, [['id', 'in', parts.job_ids], ['scope', '=', scope]], ['scope', 'status', 'version']);
        const [cut, side, mount, assembly] = await Promise.all(['cut', 'remaining', 'part', 'assemble'].map(getJob));

        const receipt2 = await acceptPurchaseReceipt(warehouseUser, firstBuy.id, 2);
        assert.equal(receipt2.location_dest_id[0], batch.intake_location_id[0]);
        const lot2 = await one(quality, intakeModel, [['picking_id', '=', receipt2.id]], ['quantity', 'state']);
        assert.deepEqual([lot2.quantity, lot2.state], [2, 'pending']);
        await qualityPage.goto(`${origin}/odoo/production-intakes/${lot2.id}`);
        await action(qualityPage, '合格放行', 'action_accept_quality');
        await plannerPage.goto(productionUrl(batch.id));
        await action(plannerPage, '保存预排', 'action_preplan');
        assert.ok((await read(planner, model, batch.id, ['planned_at'])).planned_at);
        await expectJobStatus(operatorPage, cut.id, '缺料待备');
        await field(operatorPage, 'block_note').getByText(/缺 1 张/).waitFor();
        await assert.rejects(call(operator, jobModel, 'action_start_work', [[cut.id]]), /缺 1 张/);
        await field(plannerPage, 'planned_at').waitFor();
        await capture(plannerPage, '01-V03缺料可预排');

        const receipt1 = await acceptPurchaseReceipt(warehouseUser, secondBuy.id, 1);
        assert.equal(receipt1.location_dest_id[0], batch.intake_location_id[0]);
        const lot1 = await one(quality, intakeModel, [['picking_id', '=', receipt1.id]], ['quantity', 'state']);
        assert.deepEqual([lot1.quantity, lot1.state], [1, 'pending']);
        await call(planner, model, 'action_reassign_stock', [[batch.id]]);
        await assert.rejects(call(planner, jobModel, 'action_issue', [[cut.id]]), /缺 1 张/);
        await assert.rejects(call(operator, jobModel, 'action_start_work', [[cut.id]]), /缺 1 张/);
        await plannerPage.reload();
        await plannerPage.getByText('分批收货与检验', { exact: true }).click();
        await plannerPage.getByRole('row').filter({ hasText: '待检' }).waitFor();
        await capture(plannerPage, '02-两张合格一张待检');

        await qualityPage.goto(`${origin}/odoo/production-intakes/${lot1.id}`);
        await action(qualityPage, '合格放行', 'action_accept_quality');
        await expectJobStatus(plannerPage, cut.id, '可下达');
        await action(plannerPage, '下达工单', 'action_issue');
        await expectJobStatus(operatorPage, cut.id, '已下达');
        await action(operatorPage, '开始／继续加工', 'action_start_work');
        await field(operatorPage, 'status').getByText('加工中', { exact: true }).waitFor();
        await field(operatorPage, 'finished_at').waitFor({ state: 'hidden' });
        const stockTable = field(operatorPage, 'material_facts').getByRole('table');
        const coldRoll = stockTable.getByRole('row').filter({ hasText: targetSheet });
        assert.deepEqual((await coldRoll.getByRole('cell').allTextContents()).slice(1), ['3', '3', '0', '张']);
        assert.ok((await stockTable.boundingBox()).width >= 700, '领料明细应该展开到主内容宽度');
        await download(operator, cut.id, 'work', oldEngineering, 'blank');
        await capture(operatorPage, '03-三张合格齐套开下料');
        await action(operatorPage, '报完工', 'action_report_finished');
        await call(planner, jobModel, 'action_issue', [[side.id]]);
        await call(operator, jobModel, 'action_start_work', [[side.id]]);
        await call(operator, jobModel, 'action_report_finished', [[side.id]]);

        await call(planner, jobModel, 'action_issue', [[mount.id]]);
        await expectJobStatus(operatorPage, mount.id, '已下达');
        await action(operatorPage, '开始／继续加工', 'action_start_work');
        const oldFiles = await download(operator, mount.id, 'work', oldEngineering, 132);
        await capture(operatorPage, '04-V03安装板工单锁版');
        const v04 = await nextVersion(engineeringPage, v03, source.id, 'V04');
        await assert.rejects(call(operator, jobModel, 'action_report_finished', [[mount.id]]), /改版.*暂缓/);
        assert.equal((await operator.request.get(`${origin}/nodo/production/job/${mount.id}/work`)).status(), 404);
        const newEngineering = await build(v04, 'V04', 152);
        await sendToPurchase(leadPage, buyerPage, v04, supply.id);
        for (const row of materials.filter(row => row.kind === 'raw')) await planMaterial(row, row === sheet ? 3 : 1);
        await call(lead, model, 'write', [[batch.id], { change_basis: '安装板旧孔尚未加工，确认板坯沿用，按 V04 加工新位置。' }]);
        await leadPage.goto(productionUrl(batch.id));
        await action(leadPage, '按差异换发工单', 'action_reissue', true);
        const refreshed = await read(planner, model, batch.id, ['job_ids', 'version']);
        assert.deepEqual([refreshed.job_ids.length, refreshed.version], [5, 'V04']);
        const after = await read(planner, jobModel, mount.id, ['status', 'replaced_by_id', 'finished_qty']);
        assert.deepEqual([after.status, after.finished_qty], ['retired', 0]);
        const replacementId = after.replaced_by_id[0];
        for (const id of [cut.id, side.id]) {
            const completed = await read(planner, jobModel, id, ['status', 'version', 'finished_qty']);
            assert.deepEqual([completed.status, completed.version, completed.finished_qty], ['done', 'V03', 1]);
        }
        assert.equal((await read(planner, jobModel, assembly.id, ['version'])).version, 'V03');
        const oldNative = await one(planner, 'mrp.workorder', [['production_id.name', '=', parts.production_name],
            ['name', '=', '安装板后加工孔'], ['state', '=', 'cancel']], ['state']);
        await assert.rejects(call(planner, 'mrp.workorder', 'button_start', [[oldNative.id]]), /停用/);
        await assert.rejects(call(operator, jobModel, 'action_start_work', [[mount.id]]), /停用/);
        await assert.rejects(call(operator, jobModel, 'action_report_finished', [[mount.id]]), /停用/);
        assert.equal((await operator.request.get(`${origin}/nodo/production/job/${mount.id}/work`)).status(), 404);
        assert.equal((await operator.request.get(`${origin}/nodo/production/job/${mount.id}/archive`)).status(), 404);
        assert.deepEqual(await download(planner, mount.id, 'archive', oldEngineering, 132), oldFiles);
        await download(operator, replacementId, 'work', newEngineering, 152);
        await expectJobStatus(operatorPage, mount.id, '停用已换发');
        await capture(operatorPage, '05-V03旧工单停止开工和报工');
        await plannerPage.goto(productionUrl(batch.id));
        await field(plannerPage, 'version').getByText('V04', { exact: true }).first().waitFor();
        await capture(plannerPage, '06-V04仅换发安装板');
        const retained = await download(planner, side.id, 'archive', oldEngineering);
        const retainedNames = Object.values(retained).map(entry => entry.path);
        for (const name of ['door.dwg', 'door_right.dwg', 'brace.dwg', 'body_weld.dwg', 'door_weld.dwg', 'door_right_weld.dwg']) {
            assert.ok(retainedNames.includes(`dwg/${name}`), `已完成的自制工单缺少 ${name}`);
        }
        assert.ok(retainedNames.every(name => !name.includes('/mount') && name !== '孔位表.csv'));
        await expectJobStatus(plannerPage, side.id, '已完工');
        await field(plannerPage, 'finished_at').waitFor({ state: 'visible' });
        for (const name of ['左门·门板', '右门·门板', '围板']) {
            await field(plannerPage, 'part_facts').getByText(name, { exact: true }).waitFor();
        }
        await capture(plannerPage, '08-V03已完工零件可追溯');
        await call(planner, jobModel, 'action_issue', [[replacementId]]);
        await call(operator, jobModel, 'action_start_work', [[replacementId]]);
        await call(operator, jobModel, 'action_report_finished', [[replacementId]]);
        await expectJobStatus(operatorPage, assembly.id, '缺料待备');
        await field(operatorPage, 'block_note').getByText(/A4 资料盒 缺 2 件/).waitFor();
        await assert.rejects(call(planner, jobModel, 'action_issue', [[assembly.id]]), /A4 资料盒 缺 2/);
        await assert.rejects(call(operator, jobModel, 'action_start_work', [[assembly.id]]), /A4 资料盒 缺 2/);
        await capture(operatorPage, '07-外购A4不足拦截总装');
        return { order: order.name, manufacturing: parts.production_name, initial: 'V03', revision: 'V04', h3: [132, 152],
            receipts: [firstBuy.name, secondBuy.name], releasedQuantity: [2, 1], replacementOrders: 1, retainedCompleted: 2,
            assemblyShortage: 'A4 两件', originalPackPreserved: true };
    } finally {
        await rememberJobFolders(engineering, design);
    }
}

module.exports = { verifyProductionHandoff };
