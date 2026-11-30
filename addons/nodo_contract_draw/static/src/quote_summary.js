import { Component, onWillUnmount, signal, t, useLayoutEffect, useOnChange, usePlugin, useProps } from "@odoo/owl";
import { BusPlugin } from "@bus/services/bus_plugin";
import { Dialog } from "@web/core/dialog/dialog";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { Workbench } from "@nodo_draw/workbench";
import "@nodo_draw_cost/auxiliary_cost";

const MODEL = "nodo.draw.design";
const PRICE_TOPICS = ["sheet", "auxiliary", "accessory", "coating"];
const currency = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const BASIS_ACTIONS = {
    parts: "查看零件展开", auxiliary: "核对辅材", accessories: "核对附件", coating: "查看喷涂选面",
};

function amount(value) {
    return value == null ? "—" : currency.format(value);
}

function readAmount(value) {
    return value === "" || value == null ? null : Number(value);
}

function costRows(value, basis, rates) {
    const costs = basis?.costs;
    const { components, labor, freight, pricing, options } = value;
    const coatingArea = costs?.coating?.area;
    const sheetWeight = costs?.sheet?.billable;
    const tariff = options.quote == null;
    const sheet = costs?.sheet;
    const reference = count => count ? "review" : "";
    const pending = label => label ? (label.startsWith("待填") ? "empty" : "review") : "";
    const entries = [
        ["sheet", "板料", components.sheet,
            sheetWeight == null ? "同版展开用量" : `${sheetWeight.toFixed(3)} kg 计价重 · 系数 ${sheet.waste_factor}`,
            sheet?.label, sheet?.label ? "review" : "", "parts"],
        ["auxiliary", "辅材", components.auxiliary, "每台标配及适用选配",
            costs?.auxiliary?.label, reference(costs?.auxiliary?.label), "auxiliary"],
        ["accessory", "附件", components.accessory,
            costs?.accessory?.rows?.length ? `${costs.accessory.rows.length} 个采购规格` : "按每台选配",
            costs?.accessory?.label, costs?.accessory?.label === "未选配" ? "" : reference(costs?.accessory?.label), "accessories"],
        ["coating", "喷涂原料", components.coating,
            coatingArea == null ? "已保存的喷涂面与颜色" : `${coatingArea.toFixed(4)} m² 净面积`,
            costs?.coating?.label, costs?.coating?.label === "已确认免喷" ? "" : reference(costs?.coating?.label), "coating"],
        ["labor", "人工成本", labor.amount,
            labor.net_weight == null ? "适用板件的三维净重" : `${labor.net_weight.toFixed(3)} kg 净重 · 旧 JE 规则`,
            labor.amount == null ? labor.label : "规则试算", "review"],
        ["freight", "成本运费", freight.amount,
            options.mode === "manual" ? "按每台手填" : `按确认计重 × ${freight.rate} 元/kg`,
            freight.amount == null ? freight.label : options.mode === "manual" ? "手填" : "",
            freight.amount == null ? pending(freight.label) : ""],
        ["manufacturing", "制造成本", pricing?.manufacturing, `试算单价 × ${rates.manufacturing}%`,
            tariff ? "待填试算价" : "", tariff ? "empty" : ""],
        ["management", "管理费", pricing?.management, `试算单价 × ${rates.management}%`,
            tariff ? "待填试算价" : "", tariff ? "empty" : ""],
        ["tax", "内部税费", pricing?.tax, `扣减后税基 × ${rates.tax}%`,
            pricing?.error ? "税基为负" : tariff ? "待填试算价" : pricing?.tax == null ? "待核对扣减项" : "",
            pricing?.error ? "error" : tariff ? "empty" : pricing?.tax == null ? "review" : ""],
    ];
    return entries.map(([key, name, unit, source, status, tone, tab]) => {
        const missing = unit == null && !status;
        return { key, name, unit, source, status: status || (missing ? "待核对" : "已计"), tone: tone || (missing ? "review" : ""),
            tab, line: unit == null || !value.quantity ? null : unit * value.quantity };
    });
}

class QuoteCostDetailDialog extends Component {
    static template = "nodo_contract_draw.QuoteCostDetailDialog";
    static components = { Dialog };
    props = useProps({
        row: t.object(), value: t.object(), basis: t.any(), rates: t.object(),
        version: t.string(), linkedSale: t.boolean(), open: t.function(), close: t.function(),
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
}

class QuoteSummary extends Component {
    static template = "nodo_contract_draw.QuoteSummary";
    props = useProps({
        designId: t.number(), edit: t.number(), modelId: t.number(), blocked: t.boolean(),
        visible: t.boolean(), open: t.function(),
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
        const bus = usePlugin(BusPlugin);
        useOnChange(() => [this.props.visible, this.props.blocked, this.props.edit, this.props.modelId], (visible, blocked) => {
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

    async refresh() {
        clearTimeout(this.inputRefresh);
        if (!this.props.visible || this.props.blocked || this.closed) return;
        const ticket = ++this.readSequence;
        const inputs = this.draft();
        const draft = inputs && { mode: inputs.mode, quote: readAmount(inputs.quote), manual: readAmount(inputs.manual) };
        const quantity = this.quantity();
        this.loading.set(true);
        this.error.set("");
        try {
            const result = await this.call("workbench_quote_summary", this.props.edit, this.props.modelId, draft, quantity);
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
        this.quantity.set(input.value === "" ? 0 : input.valueAsNumber);
        return this.refresh();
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
            const record = await this.call("read_workbench_quote_version", versionId);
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
            && !this.props.blocked && !this.history() && !this.versionLoading();
    }

    async save() {
        const data = this.live();
        if (!this.canSave(data)) return;
        this.saving.set(true);
        try {
            await this.call("save_workbench_quote_version", this.props.edit, this.props.modelId, data.values.options,
                data.sale ? null : data.values.quantity, data.fingerprint, data.basis_fingerprint);
            if (this.closed) return;
            await this.restoreTrial();
        } catch (error) {
            if (!this.closed) this.error.set(error.data?.message || error.message);
        } finally {
            if (!this.closed) this.saving.set(false);
        }
    }

    rows(value, basis, rates, baseline) {
        const rows = costRows(value, basis, rates);
        if (!baseline) return rows;
        const before = Object.fromEntries(costRows(baseline, null, baseline.pricing?.rates || rates)
            .map(row => [row.key, row.unit]));
        return rows.map(row => ({ ...row, previous: before[row.key], delta: this.difference(row.unit, before[row.key]) }));
    }

    openCostDetail(row, value, basis, rates, version, linkedSale) {
        this.dialog.add(QuoteCostDetailDialog, { row, value, basis, rates, version, linkedSale, open: this.props.open });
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
