import { Component, onWillDestroy, onWillStart, proxy, signal, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useOwnedDialogs, useService } from "@web/core/utils/hooks";
import { useSetupAction } from "@web/search/action_hook";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";

import { ProductFlatPreview, ProductUseDialog } from "./product_configuration";

const MODEL = "nodo.product.configuration";
const AXES = [["width_mm", "宽"], ["depth_mm", "深"], ["height_mm", "高"]];
const errorMessage = (error) => error.data?.message || error.message || "读取失败，请重试。";

class BaseModels extends Component {
    static template = "nodo_product_archive.BaseModels";
    props = useProps({ ...standardActionServiceProps });
    root = signal.ref();
    axes = AXES;

    setup() {
        this.orm = useService("orm");
        this.dialog = useOwnedDialogs();
        this.state = proxy({ models: [], current: this.props.state?.baseModel || "", details: null, loading: false,
            tab: "model", model: null, stage: "", previewError: "", error: "" });
        this.detailRequest = 0;
        this.previewRequest = 0;
        useSetupAction({ rootRef: this.root, getLocalState: () => ({ baseModel: this.state.current }) });
        onWillStart(() => this.load());
        onWillDestroy(() => { this.detailRequest++; this.resetPreview(); });
    }

    get family() { return this.state.models.find(group => group.variants.some(row => row.id === this.state.current)); }
    get selected() { return this.family?.variants.find(row => row.id === this.state.current); }
    get viewer() { return registry.category("nodoOrderArchive").get("cabinet"); }

    async load() {
        try {
            this.state.models = await this.orm.call(MODEL, "get_base_models", []);
            const key = this.selected?.id || this.state.models[0]?.variants[0]?.id;
            if (key) await this.choose(key);
        } catch (error) { this.state.error = errorMessage(error); }
    }

    async choose(key) {
        const request = ++this.detailRequest;
        this.resetPreview();
        Object.assign(this.state, { current: key, details: null, loading: true, error: "" });
        try {
            const details = await this.orm.call(MODEL, "get_base_model", [key]);
            if (request === this.detailRequest) this.state.details = details;
        } catch (error) { if (request === this.detailRequest) this.state.error = errorMessage(error); }
        finally { if (request === this.detailRequest) this.state.loading = false; }
    }

    resetPreview() {
        this.previewRequest++;
        clearTimeout(this.poll);
        Object.assign(this.state, { model: null, stage: "", previewError: "" });
    }

    async preview() {
        const request = ++this.previewRequest;
        const key = this.state.current;
        Object.assign(this.state, { model: null, stage: "等待 CAD 计算", previewError: "" });
        try {
            const job = await this.orm.call(MODEL, "request_base_preview", [key]);
            await this.readPreview(key, job, request);
        } catch (error) { this.previewFailed(error, request); }
    }

    async readPreview(key, job, request) {
        if (request !== this.previewRequest) return;
        const status = await this.orm.call(MODEL, "get_base_preview", [key, job]);
        if (request !== this.previewRequest) return;
        if (status.state === "failed") throw Error(status.error || "三维生成失败");
        if (status.state === "done") {
            if (!status.src) throw Error("同规格的三维文件尚未就绪");
            this.state.stage = "";
            this.state.model = { src: status.src, state: "base", batch: status.id };
            return;
        }
        this.state.stage = status.stage || "正在计算";
        this.poll = setTimeout(() => this.readPreview(key, job, request).catch(error => this.previewFailed(error, request)), 750);
    }

    previewFailed(error, request) {
        if (request !== this.previewRequest) return;
        this.state.stage = "";
        this.state.previewError = errorMessage(error);
    }

    openDrawing(file) { this.dialog(ProductFlatPreview, { file }); }
    createQuote() { this.dialog(ProductUseDialog, { source: "base", entry: this.selected }); }
}

registry.category("actions").add("nodo_product_archive.base_models", BaseModels);
