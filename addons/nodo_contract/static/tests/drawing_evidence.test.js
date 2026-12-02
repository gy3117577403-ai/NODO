import { after, animationFrame, expect, getFixture, test } from "@odoo/hoot";
import { click } from "@odoo/hoot-dom";
import { App, Component, proxy, t, useProps, xml } from "@odoo/owl";
import { drawingSpecifications } from "@nodo_contract/selection/drawing_results";
import { DrawingVisionSession } from "@nodo_contract/selection/vision";
import { getTemplate } from "@web/core/templates";

class DrawingEvidencePanel extends Component {
    static template = xml`
        <div>
            <t t-call="nodo_contract.DrawingResultsLabel" field="this.props.field"/>
            <t t-if="this.state.key" t-call="nodo_contract.DrawingResultsAction" field="this.props.field"/>
        </div>`;

    props = useProps({ field: t.object() });
    state = proxy({ key: "" });
    assist = { editable: false };

    canCaptureField() { return false; }
    reviewField(field) { this.state.key = field.key; }
    activeEvidence(field) { return field.evidence; }
    optionLabel(option) { return `${option.label} ${option.value} ${option.unit}`; }
}

async function openWidthEvidence(sourceText) {
    const vision = { runs: [{ id: "page-read", page: 1, items: [{
        id: "width", field: "width_mm", label: "宽度", value: 260, candidate: 260, unit: "mm",
        reader: "paddle", status: "explicit", text: sourceText,
    }] }] };
    const field = drawingSpecifications({ record: { data: {} }, state: { boxes: {} }, axes: [], vision }, false).width_mm;
    const app = new App({ getTemplate, test: true });
    after(() => app.destroy());
    await app.createRoot(DrawingEvidencePanel, { props: { field } }).mount(getFixture());
    await click('button[aria-label="定位原图 · 宽度"]');
    await animationFrame();
    expect('[data-review-field="width_mm"] strong').toHaveText("宽度 260 mm");
}

test.tags("nodo");
test("drawing evidence shows the original text when a dimension is opened", async () => {
    await openWidthEvidence("柜宽 260 mm");
    expect(".o_nodo_spec_evidence_text").toHaveText("柜宽 260 mm");
});

test.tags("nodo");
test("drawing evidence renders without repeating a dimension when the text equals its value", async () => {
    await openWidthEvidence("260");
    expect(".o_nodo_spec_evidence_text").toHaveCount(0);
});

test.tags("nodo");
test("drawing vision shows immediate progress and displays a partial result after polling", async () => {
    const reply = Promise.withResolvers();
    const vision = new DrawingVisionSession({
        record: { resId: 17 }, orm: { call: () => reply.promise },
        editable: true, canView: true, state: {}, cancelTool() {}, choosePane() {},
    });
    vision.previewPage = () => ({ page: 1, rotation: 90 });
    vision.state.loading = false;
    vision.state.review = { source: {}, page_enabled: true, configured: true };
    const submitted = vision.send();
    expect(vision.progress).toBe("正在提交识图");
    expect(vision.canSend).toBe(false);
    reply.resolve({ page_enabled: true, configured: true, state: "queued" });
    await submitted;
    expect(vision.progress).toBe("识图排队中");
    vision.state.review = { page_enabled: true, configured: true, state: "ready", stage: "overview",
        notice: "深度未读清，可右键框取原图。" };
    expect(vision.progress).toBe("");
    expect(vision.feedback).toBe("深度未读清，可右键框取原图。");
    expect(vision.canSend).toBe(true);
});

test.tags("nodo");
test("drawing evidence keeps an adopted value but discards unused historical OCR suggestions", () => {
    const view = drawingSpecifications({
        record: { data: { width_mm: 260, ae_selection_data: { reviewed: ["width_mm"] } } },
        state: { boxes: {} }, axes: [],
        vision: { runs: [{ id: "old", mode: "page", page: 1, items: [
            { id: "w", field: "width_mm", value: "260", decision: "apply", reader: "paddle", candidate: 260 },
            { id: "d", field: "depth_mm", value: "150", reader: "paddle", candidate: 150 },
        ] }, { id: "openai", mode: "page", page: 1, provider: "openai", items: [
            { id: "h", field: "overall_height_mm", value: "240", status: "explicit", candidate: 240 },
        ] }] },
    }, false);
    expect(view.width_mm.editValue).toBe(260);
    expect(view.width_mm.status).toBe("confirmed");
    expect(view.depth_mm.value).toBe("");
    expect(view.height_mm.evidence.sourceLabel).toBe("OpenAI");
});

test.tags("nodo");
test("drawing appearance shows OpenAI choices and retains already confirmed selections", () => {
    const data = { material: "SECC", coating_type: "orange" };
    const assist = { record: { data }, state: { boxes: {} }, axes: [], vision: { runs: [{
        id: "api", page: 1, mode: "page", provider: "openai", items: [
            { id: "m", field: "material", value: "SUS304 不锈钢", text: "箱体用 SUS304 不锈钢", candidate: "SUS304", status: "explicit" },
            { id: "c", field: "coating", value: "平光喷塑", text: "箱体采用平光喷塑", candidate: "gloss", status: "explicit" },
        ],
    }] } };
    const suggested = drawingSpecifications(assist, false);
    expect(suggested.material.value).toBe("SUS304");
    expect(suggested.material.editValue).toBe("SECC");
    expect(suggested.coating_type.value).toBe("平光");
    expect(suggested.coating_type.evidence.sourceLabel).toBe("OpenAI");
    expect(suggested.coating_type.evidence.displayValue).toBe("平光");

    data.ae_selection_data = { reviewed: ["material", "coating_type"] };
    const verified = drawingSpecifications(assist, false);
    expect(verified.material.value).toBe("SECC");
    expect(verified.coating_type.value).toBe("橘纹");
    expect(verified.coating_type.status).toBe("confirmed");

    data.material = false;
    assist.vision.runs[0].items[0] = {
        id: "m2", field: "material", value: "Q235B", text: "材料 Q235B", candidate: null, status: "unclear",
    };
    const unresolved = drawingSpecifications(assist, false).material;
    expect(unresolved.value).toBe("");
    expect(unresolved.evidence.value).toBe("Q235B");
});
