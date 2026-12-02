import { Component, onWillUnmount, signal, t, useLayoutEffect, useOnChange, usePlugin, useProps } from "@odoo/owl";
import { BusPlugin } from "@bus/services/bus_plugin";
import { Dialog } from "@web/core/dialog/dialog";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { Workbench } from "@nodo_draw/workbench";
import "@nodo_draw_cost/auxiliary_cost";

const MODEL = "nodo.draw.design";
const PRICE_TOPICS = ["sheet", "auxiliary", "accessory", "coating", "labor"];
const currency = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const BASIS_ACTIONS = {
    parts: "查看零件展开", auxiliary: "核对辅材", accessories: "核对附件", coating: "查看喷涂选面",
};
export const COST_LABELS = {
    sheet: "板料", auxiliary: "辅材", accessory: "附件", coating: "喷涂原料", labor: "人工成本",
    packaging: "包装成本", freight: "成本运费", manufacturing: "制造成本", management: "管理费", tax: "内部税费",
};

export function amount(value) {
    return value == null ? "—" : currency.format(value);
}

function readAmount(value) {
    return value === "" || value == null ? null : Number(value);
}

export function costRows(value, basis, rates, archived = false) {
    const costs = basis?.costs;
    const { components, labor, freight, pricing, options } = value;
    const coatingArea = costs?.coating?.area;
    const sheetWeight = costs?.sheet?.billable;
    const tariff = options.quote == null;
    const sheet = costs?.sheet;
    const reference = count => count ? "review" : "";
    const pending = label => label ? (label.startsWith("待填") ? "empty" : "review") : "";
    const entries = [
        ["sheet", components.sheet,
            sheetWeight == null ? "同版展开用量" : `${sheetWeight.toFixed(3)} kg 计价重 · 系数 ${sheet.waste_factor}`,
            sheet?.label, sheet?.label ? "review" : "", "parts"],
        ["auxiliary", components.auxiliary, "每台标配及适用选配",
            costs?.auxiliary?.label, reference(costs?.auxiliary?.label), "auxiliary"],
        ["accessory", components.accessory,
            costs?.accessory?.rows?.length ? `${costs.accessory.rows.length} 个采购规格` : "按每台选配",
            costs?.accessory?.label, costs?.accessory?.label === "未选配" ? "" : reference(costs?.accessory?.label), "accessories"],
        ["coating", components.coating,
            coatingArea == null ? "已保存的喷涂面与颜色" : `${coatingArea.toFixed(4)} m² 净面积`,
            costs?.coating?.label, costs?.coating?.label === "已确认免喷" ? "" : reference(costs?.coating?.label), "coating"],
        ["labor", labor.amount,
            labor.net_weight == null ? "同版柜体与人工记录" : `${labor.net_weight.toFixed(3)} kg 三维净重`,
            labor.label || "历史核算", labor.kind === "measured" ? "" : "review"],
        ["packaging", null, "包装价格库", archived ? "当版未计" : "规则待定", archived ? "" : "review"],
        ["freight", freight.amount,
            options.mode === "manual" ? "按每台手填" : `按确认计重 × ${freight.rate} 元/kg`,
            freight.amount == null ? freight.label : options.mode === "manual" ? "手填" : "",
            freight.amount == null ? pending(freight.label) : ""],
        ["manufacturing", pricing?.manufacturing, `试算单价 × ${rates.manufacturing}%`,
            tariff ? "待填试算价" : "", tariff ? "empty" : ""],
        ["management", pricing?.management, `试算单价 × ${rates.management}%`,
            tariff ? "待填试算价" : "", tariff ? "empty" : ""],
        ["tax", pricing?.tax, `扣减后税基 × ${rates.tax}%`,
            pricing?.error ? "税基为负" : tariff ? "待填试算价" : pricing?.tax == null ? "待核对扣减项" : "",
            pricing?.error ? "error" : tariff ? "empty" : pricing?.tax == null ? "review" : ""],
    ];
    return entries.map(([key, unit, source, status, tone, tab]) => {
        const missing = unit == null && !status;
        return { key, name: COST_LABELS[key], unit, source, status: status || (missing ? "待核对" : "已计"), tone: tone || (missing ? "review" : ""),
            tab, line: unit == null || !value.quantity ? null : unit * value.quantity };
    });
}

export class QuoteCostDetailDialog extends Component {
    static template = "nodo_contract_draw.QuoteCostDetailDialog";
    static components = { Dialog };
    props = useProps({
        row: t.object(), value: t.object(), basis: t.any(), rates: t.object(),
        version: t.string(), linkedSale: t.boolean(), open: t.function().optional(), close: t.function(),
        sheets: t.array(t.object()).optional(), previewSheet: t.function().optional(),
        editLabor: t.function().optional(), clearLabor: t.function().optional(),
        openLabor: t.function().optional(), openPackaging: t.function().optional(),
    });
    modal = signal.ref();
    amount = amount;
    basisActions = BASIS_ACTIONS;

    setup() {
        useLayoutEffect((modal) => {
            if (modal) {
                modal.setAttribute("aria-label", `${this.props.row.name}计价依据`);
                modal.setAttribute("aria-modal", "true");
            }
        }, () => [this.modal()]);
    }

    priceBasis(basis) {
        return { business: "业务价", reference: "参考价", trial: "试算价" }[basis] || "";
    }

    taxInputs(value) {
        return [
            { label: "含税折后试算单价", amount: value.options.quote },
            { label: "板料", amount: value.components.sheet, deduct: true },
            { label: "辅材", amount: value.components.auxiliary, deduct: true },
            { label: "附件", amount: value.components.accessory, deduct: true },
            { label: "喷涂原料", amount: value.components.coating, deduct: true },
            { label: "成本运费", amount: value.freight.amount, deduct: true },
        ];
    }

    async openBasis() {
        await this.props.close();
        this.props.open(this.props.row.tab);
    }

    async editLabor() {
        await this.props.close();
        this.props.editLabor();
    }

    async clearLabor() {
        await this.props.close();
        this.props.clearLabor();
    }

    openLabor() {
        return this.props.openLabor();
    }
}

class LaborEstimateDialog extends Component {
    static template = "nodo_contract_draw.LaborEstimateDialog";
    static components = { Dialog };
    props = useProps({
        amount: t.number().optional(), reason: t.string().optional(),
        quantity: t.number(), confirm: t.function(), close: t.function(),
    });
    error = signal("");

    async confirm(event) {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        const amount = readAmount(form.get("amount"));
        const reason = form.get("reason").trim();
        if (amount == null || !Number.isFinite(amount) || amount < 0.01 || amount >= 10 ** 14 || !reason) {
            this.error.set("请填写大于零的每台人工估算及依据。");
            return;
        }
        this.props.confirm({ amount, reason });
        await this.props.close();
    }
}

export class QuoteSummary extends Component {
    static template = "nodo_contract_draw.QuoteSummary";
    props = useProps({
        designId: t.number().optional(), edit: t.number().optional(), modelId: t.number().optional(),
        measurement: t.string().optional(),
        orderId: t.number().optional(), lineId: t.number().optional(),
        blocked: t.boolean(), visible: t.boolean(), open: t.function().optional(), onSaved: t.function().optional(),
    });
    live = signal(null);
    baseline = signal(null);
    history = signal(null);
    draft = signal(null);
    quantity = signal(null);
    loading = signal(false);
    saving = signal(false);
    versionLoading = signal(false);
    error = signal("");
    onlyReview = signal(false);
    changesOpen = signal(false);
    amount = amount;
    readSequence = 0;
    versionSequence = 0;

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        this.action = useService("action");
        const bus = usePlugin(BusPlugin);
        useOnChange(() => [this.props.visible, this.props.blocked, this.props.edit, this.props.modelId, this.props.measurement], (visible, blocked) => {
            if (!visible || blocked) {
                clearTimeout(this.inputRefresh);
                this.readSequence++;
                this.loading.set(false);
                return;
            }
            this.refresh();
            const sync = () => {
                if (!document.hidden && !this.history() && !this.saving()) {
                    clearTimeout(this.priceRefresh);
                    this.priceRefresh = setTimeout(() => this.refresh(), 150);
                }
            };
            const unsubscribe = PRICE_TOPICS.map(key => bus.subscribe(`nodo.cost/${key}_prices_changed`, sync));
            window.addEventListener("focus", sync);
            return () => {
                unsubscribe.forEach(stop => stop());
                window.removeEventListener("focus", sync);
                clearTimeout(this.priceRefresh);
            };
        });
        onWillUnmount(() => {
            clearTimeout(this.inputRefresh);
            this.readSequence++;
            this.versionSequence++;
            this.closed = true;
        });
    }

    call(method, ...args) {
        return this.orm.call(MODEL, method, [[this.props.designId], ...args]);
    }

    get salesTab() { return Boolean(this.props.orderId); }

    saleCall(method, ...args) {
        return this.orm.call("sale.order", method, [[this.props.orderId], this.props.lineId, ...args]);
    }

    async refresh() {
        clearTimeout(this.inputRefresh);
        if (!this.props.visible || this.props.blocked || this.closed) return;
        const ticket = ++this.readSequence;
        const inputs = this.draft();
        const draft = inputs && {
            mode: inputs.mode, quote: readAmount(inputs.quote), manual: readAmount(inputs.manual),
            labor_estimate: inputs.labor_estimate,
        };
        const quantity = this.quantity();
        this.loading.set(true);
        this.error.set("");
        try {
            const result = this.salesTab
                ? await this.saleCall("preview_nodo_sales_quote_cost", draft, quantity)
                : await this.call("workbench_quote_summary", this.props.edit, this.props.modelId, draft, quantity);
            if (ticket !== this.readSequence) return;
            if (draft === null && quantity === null) this.baseline.set(result.values ?? null);
            this.live.set(result);
        } catch (error) {
            if (ticket === this.readSequence) this.error.set(error.data?.message || error.message);
        } finally {
            if (ticket === this.readSequence) this.loading.set(false);
        }
    }

    editOptions(changes, liveInput = false) {
        this.draft.set({ ...(this.draft() || this.live().values.options), ...changes });
        if (!liveInput) return this.refresh();
        this.queueRefresh();
    }

    queueRefresh() {
        clearTimeout(this.inputRefresh);
        this.readSequence++;
        this.loading.set(true);
        this.inputRefresh = setTimeout(() => this.refresh(), 250);
    }

    changeAmount(event, key) {
        return this.editOptions({ [key]: event.target.value }, true);
    }

    changeQuantity(event) {
        const input = event.target;
        // An empty edited field is invalid; null is reserved for the saved/default quantity.
        const quantity = input.value === "" ? 0 : input.valueAsNumber;
        this.quantity.set(this.salesTab && quantity === this.live().sale.quantity ? null : quantity);
        return this.salesTab ? this.queueRefresh() : this.refresh();
    }

    hasDraft() {
        return this.draft() !== null || this.quantity() !== null;
    }

    restoreTrial() {
        this.draft.set(null);
        this.quantity.set(null);
        this.changesOpen.set(false);
        return this.refresh();
    }

    difference(value, baseline) {
        if (value == null || baseline == null) return "";
        const delta = Math.round((value - baseline) * 100) / 100;
        return delta ? (delta > 0 ? "+" : "−") + amount(Math.abs(delta)) : "";
    }

    async selectVersion(event) {
        const versionId = Number(event.target.value);
        const ticket = ++this.versionSequence;
        this.error.set("");
        this.versionLoading.set(Boolean(versionId));
        if (!versionId) {
            this.history.set(null);
            return this.refresh();
        }
        try {
            const record = this.salesTab
                ? await this.saleCall("read_nodo_cost_trial", versionId)
                : await this.call("read_workbench_quote_version", versionId);
            if (ticket === this.versionSequence) this.history.set(record);
        } catch (error) {
            if (ticket !== this.versionSequence) return;
            event.target.value = this.history()?.header.id || "";
            this.error.set(error.data?.message || error.message);
        } finally {
            if (ticket === this.versionSequence) this.versionLoading.set(false);
        }
    }

    canSave(data) {
        return data.can_save && !this.loading() && !this.saving() && !this.error()
            && !this.props.blocked && !this.history() && !this.versionLoading()
            && (!this.salesTab || this.quantity() === null);
    }

    async save() {
        const data = this.live();
        if (!this.canSave(data)) return;
        this.saving.set(true);
        try {
            if (this.salesTab) {
                await this.saleCall("save_nodo_cost_trial", data.values.options, data.fingerprint, data.basis_fingerprint);
            } else {
                await this.call("save_workbench_quote_version", this.props.edit, this.props.modelId, data.values.options,
                    data.sale ? null : data.values.quantity, data.fingerprint, data.basis_fingerprint);
            }
            if (this.closed) return;
            await this.restoreTrial();
            this.props.onSaved?.();
        } catch (error) {
            if (!this.closed) this.error.set(error.data?.message || error.message);
        } finally {
            if (!this.closed) this.saving.set(false);
        }
    }

    async postToSale() {
        const data = this.live();
        if (!data.can_post || this.hasDraft() || this.saving() || this.loading() || this.history()) return;
        this.saving.set(true);
        this.error.set("");
        try {
            const action = await this.call("action_nodo_post_engineering_quote", this.props.edit,
                this.props.modelId, data.basis_fingerprint);
            if (!this.closed) await this.action.doAction(action);
        } catch (error) {
            if (!this.closed) this.error.set(error.data?.message || error.message);
        } finally {
            if (!this.closed) this.saving.set(false);
        }
    }

    rows(value, basis, rates, baseline, archived) {
        const rows = costRows(value, basis, rates, archived);
        if (!baseline) return rows;
        const before = Object.fromEntries(costRows(baseline, null, baseline.pricing?.rates || rates)
            .map(row => [row.key, row.unit]));
        return rows.map(row => ({ ...row, previous: before[row.key], delta: this.difference(row.unit, before[row.key]) }));
    }

    openCostDetail(row, value, basis, rates, version, linkedSale) {
        const props = { row, value, basis, rates, version, linkedSale, open: this.props.open };
        if (row.key === "packaging" && !version && !this.live()?.frozen) {
            props.openPackaging = () => this.action.doAction({
                type: "ir.actions.act_window",
                name: "包装价格库",
                res_model: "nodo.cost.packaging.price",
                views: [[false, "list"], [false, "form"]],
                target: "new",
            });
        }
        if (row.key === "labor") {
            const editable = !version && !this.live()?.frozen && this.live()?.can_preview && value.labor.key;
            const savedEstimate = value.options.labor_estimate;
            if (editable && value.quantity && value.labor.kind !== "measured") {
                props.editLabor = () => this.dialog.add(LaborEstimateDialog, {
                    amount: savedEstimate?.amount, reason: savedEstimate?.reason, quantity: value.quantity,
                    confirm: estimate => this.editOptions({
                        labor_estimate: { ...estimate, key: value.labor.key, quantity: value.quantity },
                    }),
                });
            }
            if (!version && !this.live()?.frozen && this.live()?.can_preview && (savedEstimate || value.labor.base != null)) {
                props.clearLabor = () => this.editOptions({ labor_estimate: null });
            }
            const evidenceId = value.labor.evidence?.id;
            if (evidenceId || (editable && value.model)) {
                props.openLabor = () => this.action.doAction({
                    type: "ir.actions.act_window",
                    name: evidenceId ? "人工实测记录" : "登记人工实测",
                    res_model: "nodo.cost.labor.measurement",
                    res_id: evidenceId || false,
                    views: [[false, "form"]],
                    target: "new",
                    context: { default_design_id: value.design, labor_model_batch: value.model },
                }, { onClose: () => !this.history() && this.refresh() });
            }
        }
        this.dialog.add(QuoteCostDetailDialog, props);
    }
}

patch(Workbench, { components: { ...Workbench.components, QuoteSummary } });
patch(Workbench.prototype, {
    quoteSummaryOpen() {
        return this.quoteOpen() && this.quotePage() === "summary";
    },
    quoteTableOpen() {
        return this.quoteSummaryOpen() || super.quoteTableOpen(...arguments);
    },
    openInitialTab(tab) {
        if (tab === "quote") return this.openQuote("summary");
        return super.openInitialTab(...arguments);
    },
    quoteSummaryBlocked() {
        const auxiliary = this.quoteAuxiliaryCosts();
        return this.dirty() || this.busy() || this.accessoryQuotePending()
            || (auxiliary?.designId === this.doc()?.id && !!auxiliary?.pending)
            || !!this.coatingSession(this.doc().id).draft;
    },
});
