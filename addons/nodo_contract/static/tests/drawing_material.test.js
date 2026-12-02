import { after, animationFrame, expect, getFixture, test } from "@odoo/hoot";
import { click } from "@odoo/hoot-dom";
import { App, Component, proxy, t, useProps, xml } from "@odoo/owl";
import { getTemplate } from "@web/core/templates";

class StandardAddonsPanel extends Component {
    static template = xml`<t t-call="nodo_contract.DrawingStandardAddons" rows="this.state.rows" material="this.material"/>`;
    props = useProps({ editable: t.boolean(), onActivate: t.function().optional() });
    material = { key: "material", value: "SECC" };
    data = { quantity: 1 };
    state = proxy({ editing: "", addonErrors: {}, addons: { ready: true }, rows: [
        { id: "hinge", code: "30209000001", name: "箱铰链配件", issue: "请选择材质", quantity: 3, unit: "件" },
        { id: "lock", code: "30102000002", name: "MS813 小方锁", issue: "请选择材质", quantity: 1, unit: "件" },
        { id: "seal", code: "30215000004", name: "密封胶", issue: "待补价", quantity: 2, unit: "件" },
    ] });

    get assist() { return { editable: this.props.editable }; }
    format(value) { return value; }
    activate(field, event) {
        this.state.editing = field.key;
        this.props.onActivate?.(field.key, event.currentTarget.tagName);
    }
}

class AddonGroupsPanel extends StandardAddonsPanel {
    static template = xml`<t t-call="nodo_contract.DrawingAddonGroups" groups="this.groups" material="this.material"/>`;

    get groups() {
        return [
            {
                type: "accessory", label: "附件", source: "附件价格库", addLabel: "添加附件",
                standard: [{ id: "feet", name: "支脚", code: "FEET", quantity: 4, unit: "件" }],
                optional: [{ id: "a3", name: "A3 资料盒", code: "A3", quantity: 1, unit: "件" }],
            },
            {
                type: "auxiliary", label: "辅料", source: "辅材单价", addLabel: "添加辅料",
                standard: this.state.rows,
                optional: [{ id: 1, name: "接地编织带", code: "EARTH", quantity: 1, unit: "件" }],
            },
        ];
    }

    openAddons(type, row) {
        this.props.onActivate?.(type, row?.id);
    }
}

async function mountPanel(Panel, props) {
    const app = new App({ getTemplate, test: true });
    after(() => app.destroy());
    return app.createRoot(Panel, { props }).mount(getFixture());
}

test.tags("nodo");
test("drawing material prompt opens the shared material chooser once", async () => {
    const activated = [];
    const panel = await mountPanel(StandardAddonsPanel, { editable: true, onActivate: (...args) => activated.push(args) });
    expect(".o_nodo_ae_material_action").toHaveCount(1);
    await click(".o_nodo_ae_material_action");
    await animationFrame();
    expect(activated).toEqual([["material", "BUTTON"]]);
    expect('.o_nodo_ae_material_action[aria-expanded="true"]').toHaveCount(1);
    panel.state.rows = [{ ...panel.state.rows[0], issue: "" }, { ...panel.state.rows[1], issue: "" }, panel.state.rows[2]];
    await animationFrame();
    expect(".o_nodo_ae_material_action").toHaveCount(0);
    expect(".o_nodo_ae_row_issue").toHaveText("待补价");
});

test.tags("nodo");
test("drawing material prompt is read only when selection is unavailable", async () => {
    await mountPanel(StandardAddonsPanel, { editable: false });
    expect(".o_nodo_ae_material_action").toHaveCount(0);
    expect(".o_nodo_ae_list_header .o_nodo_ae_row_issue").toHaveText("材质待确认");
});

test.tags("nodo");
test("drawing addon groups keep their own standard rows, selections and catalog actions", async () => {
    const opened = [];
    await mountPanel(AddonGroupsPanel, { editable: true, onActivate: (type, id) => opened.push([type, id]) });
    const attachments = '[data-addon-type="accessory"]';
    const auxiliary = '[data-addon-type="auxiliary"]';
    expect(`${attachments} [aria-label="标配"] [data-addon-code="FEET"]`).toHaveCount(1);
    expect(`${auxiliary} [aria-label="标配"] [data-addon-code="30102000002"]`).toHaveCount(1);
    expect(`${attachments} .o_nodo_ae_material_action`).toHaveCount(0);
    expect(`${auxiliary} .o_nodo_ae_material_action`).toHaveCount(1);
    expect(`${attachments} [aria-label="自选"] [data-addon-code="A3"]`).toHaveCount(1);
    expect(`${auxiliary} [aria-label="自选"] [data-addon-code="EARTH"]`).toHaveCount(1);
    await click(`${attachments} .o_nodo_ae_addon_heading button`);
    await click(`${auxiliary} .o_nodo_ae_addon_heading button`);
    await click(`${attachments} [aria-label="调整 A3 资料盒"]`);
    await click(`${auxiliary} [aria-label="调整 接地编织带"]`);
    expect(opened).toEqual([["accessory", undefined], ["auxiliary", undefined], ["accessory", "a3"], ["auxiliary", 1]]);
});
