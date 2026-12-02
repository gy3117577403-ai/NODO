import { after, animationFrame, expect, getFixture, test } from "@odoo/hoot";
import { click, edit } from "@odoo/hoot-dom";
import { App, Component, t, useProps, xml } from "@odoo/owl";
import { getTemplate } from "@web/core/templates";
import { AeAddonPicker } from "@nodo_contract/selection/ae_addon_picker";

class TestPartPreview extends Component {
    static template = xml`<div class="test_part_preview" t-out="this.props.src"/>`;
    props = useProps({ src: t.string(), name: t.string() });
}

class PickerTestDialog extends Component {
    static template = xml`<section><t t-call-slot="default"/><footer class="modal-footer"><t t-call-slot="footer"/></footer></section>`;
    props = useProps({ title: t.string(), size: t.string(), contentClass: t.string(), slots: t.object() });
}

class PickerWithPreview extends AeAddonPicker {
    static components = { Dialog: PickerTestDialog };
    get previewComponent() { return TestPartPreview; }
}

async function mountPicker(props) {
    const app = new App({ getTemplate, test: true });
    after(() => app.destroy());
    return app.createRoot(PickerWithPreview, { props }).mount(getFixture());
}

const accessory = (size, code) => ({
    id: code, name: `${size} 资料盒`, code, specification: `${size} · 碳钢`, category: "柜内安装",
    measure: "piece", unit: "件", preview: { mesh: `/part/${code}`, version: "V01", pending: true },
});

test.tags("nodo");
test("AE picker previews filtered models in one panel without changing the selected quantity", async () => {
    const a3 = accessory("A3", "JN-ATT-010");
    const a4 = accessory("A4", "JN-ATT-011");
    const bracket = { ...a3, id: "BRACKET", name: "壁挂件", code: "BRACKET", specification: "直角" };
    const applied = [];
    await mountPicker({
        title: "选择附件", items: [a3, a4, bracket], apply: (item, quantity) => applied.push([item.id, quantity]), close() {},
    });
    await click('[aria-label="搜索名称、型号或规格"]');
    await edit("资料盒");
    await animationFrame();
    expect(".o_nodo_ae_picker_row").toHaveCount(2);
    await click(".o_nodo_ae_picker_row:first-child .o_nodo_ae_picker_choice");
    await animationFrame();
    await click('[aria-label="每台用量"]');
    await edit("2");
    await click('[aria-label="预览三维 A3 资料盒 JN-ATT-010"]');
    await animationFrame();
    expect(".o_nodo_ae_picker_preview_layer .test_part_preview").toHaveText("/part/JN-ATT-010");
    expect(".o_nodo_ae_picker_list .test_part_preview").toHaveCount(0);
    await click('.o_nodo_ae_picker_preview_navigation button:last-child');
    await animationFrame();
    expect(".test_part_preview").toHaveCount(1);
    expect(".test_part_preview").toHaveText("/part/JN-ATT-011");
    await click('[aria-label="收起三维"]');
    await animationFrame();
    expect(".test_part_preview").toHaveCount(0);
    expect(".o_nodo_ae_picker_row").toHaveCount(2);
    expect(applied).toEqual([]);
    await click(".modal-footer .btn-primary");
    await animationFrame();
    expect(applied).toEqual([["JN-ATT-010", 2]]);
});

test.tags("nodo");
test("AE picker can add auxiliary material without a preview", async () => {
    const material = {
        id: 10, name: "接地编织带", code: "AE-EARTH", specification: "通用", category: "电气与布线",
        measure: "piece", unit: "件", preview: { issue: "暂无三维" },
    };
    const applied = [];
    await mountPicker({
        title: "选择辅料", items: [material], apply: (item, quantity) => applied.push([item.id, quantity]), close() {},
    });
    expect(".o_nodo_ae_picker_thumbnail").toHaveText("暂无三维");
    await click(".o_nodo_ae_picker_choice");
    await animationFrame();
    await click(".modal-footer .btn-primary");
    await animationFrame();
    expect(applied).toEqual([[10, 1]]);
});
