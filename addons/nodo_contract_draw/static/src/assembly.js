import { Component, onMounted, onWillUnmount, signal, t, useProps } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import "@nodo_contract/selection/selection";
import { Workbench } from "@nodo_draw/workbench";

class AssemblyStatus extends Component {
    static template = "nodo_contract_draw.AssemblyStatus";
    static components = { Dialog };
    props = useProps({ orderId: t.number(), lineId: t.number(), close: t.function() });
    data = signal(null);
    error = signal("");
    loading = signal(false);
    costDraft = signal(null);
    savedTrial = signal(null);
    savingCost = signal(false);

    setup() {
        this.orm = useService("orm");
        onMounted(() => this.refresh());
        onWillUnmount(() => {
            this.closed = true;
            clearTimeout(this.timer);
        });
    }

    async refresh(retrySheet = false) {
        if (this.loading()) return;
        clearTimeout(this.timer);
        this.loading.set(true);
        this.error.set("");
        try {
            const result = await this.orm.call("sale.order", "get_nodo_draw_assembly",
                [[this.props.orderId], this.props.lineId, this.costDraft()]);
            if (this.closed) return;
            this.data.set(result);
            const sheetState = result.costs?.sheet.state;
            const startSheet = (sheetState === "measure" && (!this.requestedSheet || retrySheet))
                || (sheetState === "failed" && retrySheet);
            if (startSheet) {
                this.requestedSheet = true;
                await this.orm.call("sale.order", "request_nodo_draw_sheet_usage",
                    [[this.props.orderId], this.props.lineId]);
            }
            if (!this.closed && (startSheet || ["queued", "running"].includes(result.state)
                || ["queued", "running"].includes(sheetState))) {
                this.timer = setTimeout(() => this.refresh(), 2400);
            }
        } catch (error) {
            if (!this.closed) this.error.set(error.data?.message || error.message);
        } finally {
            if (!this.closed) this.loading.set(false);
        }
    }

    amount(value, digits = 2) {
        return value === null || value === undefined ? "—" : Number(value).toFixed(digits);
    }

    async changeFreightMode(event) {
        await this.refreshCostTrial({ mode: event.target.value, manual: null });
    }

    async changeManualFreight(event) {
        const input = event.target;
        await this.refreshCostTrial({ manual: input.value === "" ? null : input.valueAsNumber });
    }

    async changeTrialQuote(event) {
        const input = event.target;
        await this.refreshCostTrial({ quote: input.value === "" ? null : input.valueAsNumber });
    }

    async refreshCostTrial(changes) {
        this.costDraft.set({ ...this.data()?.trial.values.options, ...changes });
        await this.refresh();
    }

    async readSavedTrial(event) {
        const id = Number(event.target.value);
        this.requestedTrial = id;
        this.error.set("");
        if (!id) {
            this.savedTrial.set(null);
            return;
        }
        try {
            const saved = await this.orm.call("sale.order", "read_nodo_cost_trial",
                [[this.props.orderId], this.props.lineId, id]);
            if (!this.closed && this.requestedTrial === id) this.savedTrial.set(saved);
        } catch (error) {
            if (!this.closed && this.requestedTrial === id) this.error.set(error.data?.message || error.message);
        }
    }

    async saveCostTrial() {
        const trial = this.data()?.trial;
        if (!trial?.can_save || this.loading() || this.savingCost() || this.savedTrial()) return;
        this.savingCost.set(true);
        this.error.set("");
        try {
            await this.orm.call("sale.order", "save_nodo_cost_trial",
                [[this.props.orderId], this.props.lineId, trial.values.options, trial.fingerprint]);
            if (this.closed) return;
            this.costDraft.set(null);
            await this.refresh();
        } catch (error) {
            if (!this.closed) this.error.set(error.data?.message || error.message);
        } finally {
            if (!this.closed) this.savingCost.set(false);
        }
    }
}

const QuoteSelectionTable = registry.category("fields").get("nodo_contract_quote_selection").component;
patch(QuoteSelectionTable.prototype, {
    async openAssemblyStatus(row) {
        if (!row.line_id || !this.props.record.resId || this.busy || !await this.flush()) return;
        this.dialog.add(AssemblyStatus, { orderId: this.props.record.resId, lineId: row.line_id });
    },
});

patch(Workbench.prototype, {
    async openOrderRelease() {
        const handoff = this.doc()?.order_handoff;
        if (!handoff) return;
        const action = await this.orm.call("nodo.contract.handoff", "action_open_engineering_release", [[handoff.id]]);
        return this.action.doAction(action);
    },
    async loadDesign(id) {
        const loaded = await super.loadDesign(id);
        if (loaded && (this.doc()?.sale_assembly_preview || this.doc()?.order_handoff)) this.selectTab("assembly");
        return loaded;
    },
    lockMountViewport() {
        return !this.doc()?.order_handoff && super.lockMountViewport();
    },
    ensureDraftPreview() {
        if (!this.doc()?.sale_assembly_preview) return super.ensureDraftPreview(...arguments);
    },
    previewScope() {
        if (this.doc()?.sale_assembly_preview && this.quoteOpen()) return "design";
        return super.previewScope(...arguments);
    },
    rowInfo(index) {
        const row = super.rowInfo(index);
        if (!this.doc()?.sale_assembly_preview || !row.placed) return row;
        const job = this.doc().jobs.find(item => item.operation === "preview");
        if (job?.state === "done") row.status = job.issues?.length ? "待技术核对" : "已自动装配";
        else row.status = job?.state === "failed" ? "后台装配失败" : "等待后台装配";
        return row;
    },
});
