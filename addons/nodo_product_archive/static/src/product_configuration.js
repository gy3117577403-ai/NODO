import { Component, onWillDestroy, onWillStart, proxy, signal, t, useProps } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useOwnedDialogs, useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { useSetupAction } from "@web/search/action_hook";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { formatSalesAmount } from "@nodo_contract/customer/customer_sales";
import { amount, costRows, COST_LABELS, QuoteCostDetailDialog } from "@nodo_contract_draw/quote_summary";

const MODEL = "nodo.product.configuration";
const HISTORY = "nodo.product.archive";
const AXES = [["width_mm", "宽度"], ["depth_mm", "深度"], ["height_mm", "高度"]];
const STATES = { draft: "草稿", published: "已启用", retired: "已停用" };
const COATINGS = { orange: "橘纹", gloss: "平光", none: "免喷" };
const TABS = [
    ["configuration", "配置与三维"], ["drawings", "出图资料"], ["pricing", "报价与成本"],
];
const FILTERS = { query: "", kind: "", state: "", page: 1, layout: "list" };
const errorText = (error) => error.data?.message || error.message || "暂时无法读取，请重试。";
const swatches = { RAL7035: "#C5C7C4", RAL7016: "#383E42", RAL9005: "#171819", RAL9010: "#F0EDE3" };
const swatch = (color) => swatches[color?.match(/RAL\s*\d{4}/i)?.[0].replace(/\s/g, "").toUpperCase()];
const customerName = (row) => row.customer ? row.customer.name + (row.customer.code ? " · " + row.customer.code : "") : "通用";

export class ProductFlatPreview extends Component {
    static template = "nodo_product_archive.ProductFlatPreview";
    static components = { Dialog };
    props = useProps({ file: t.object(), close: t.function() });
}

export class ConfigurationDraftDialog extends Component {
    static template = "nodo_product_archive.ConfigurationDraftDialog";
    static components = { Dialog };
    props = useProps({ lineId: t.number().optional(), archiveId: t.number().optional(), previous: t.object().optional(),
        name: t.string().optional(), onSaved: t.function(), close: t.function() });

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.canPrepare = signal(false);
        this.state = proxy({
            name: this.props.name || this.props.previous?.name || "",
            scope: this.props.previous && !this.props.previous.customer ? "common" : "customer",
            selected: this.props.lineId || 0, query: "", lines: [], loading: false, busy: false, error: "",
        });
        if (!this.props.lineId && !this.props.archiveId) onWillStart(async () => {
            this.canPrepare.set(await user.hasGroup("base.group_system") || await user.hasGroup("nodo_base.group_role_sales"));
            await this.search();
        });
    }

    async search(event) {
        event?.preventDefault();
        this.state.loading = true;
        try {
            this.state.lines = await this.orm.call(MODEL, "get_sources", [this.state.query]);
            this.state.error = "";
        } catch (error) { this.state.error = errorText(error); }
        finally { this.state.loading = false; }
    }

    async save() {
        if (this.state.busy || !this.state.name.trim()) return;
        this.state.busy = true;
        this.state.error = "";
        try {
            const result = await this.orm.call(MODEL, "save_draft", [
                this.state.name, this.state.scope, Number(this.state.selected), this.props.previous?.id || 0,
                this.props.archiveId || 0,
            ]);
            this.props.close();
            await this.props.onSaved(result);
        } catch (error) { this.state.error = errorText(error); }
        finally { this.state.busy = false; }
    }

    prepareBaseline() {
        this.props.close();
        return this.action.doAction({ type: "ir.actions.act_window", name: "准备基准报价", res_model: "sale.order",
            views: [[false, "form"]], target: "current", context: { nodo_quote_entry: true } });
    }
}

export class ProductUseDialog extends Component {
    static template = "nodo_product_archive.ProductUseDialog";
    static components = { Dialog };
    props = useProps({ orderId: t.number().optional(), entry: t.object().optional(), source: t.string().optional(),
        onApplied: t.function().optional(), close: t.function() });
    axes = AXES;

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useOwnedDialogs();
        this.state = proxy({
            source: this.props.source || "template", query: "", data: null, selected: null, dimensions: {}, quantity: 1,
            exact: false, customers: [], customer: 0, customerQuery: "", error: "", loading: false, busy: false, page: 1,
        });
        this.request = 0;
        this.token = crypto.randomUUID();
        onWillStart(async () => {
            if (this.props.entry) {
                this.pick(this.props.entry);
                if (this.needsCustomer) await this.findCustomers();
            } else await this.load();
        });
        onWillDestroy(() => this.request++);
    }

    get canApply() { return this.state.selected && (this.props.orderId || this.state.source === "history" || this.state.customer); }
    get needsCustomer() { return !this.props.orderId && this.state.source !== "history" && !this.state.selected?.customer; }
    get pages() { return Math.max(1, Math.ceil((this.state.data?.total || 0) / (this.state.data?.page_size || 1))); }

    async load() {
        const request = ++this.request;
        this.state.loading = true;
        this.state.error = "";
        try {
            const data = await this.orm.call("sale.order", "get_product_sources", [[this.props.orderId], this.state.source,
                { query: this.state.query, page: this.state.page }]);
            if (request === this.request) this.state.data = data;
        } catch (error) { if (request === this.request) this.state.error = errorText(error); }
        finally { if (request === this.request) this.state.loading = false; }
    }

    search(event) {
        event.preventDefault();
        this.state.page = 1;
        return this.load();
    }

    switchSource(source) {
        Object.assign(this.state, { source, page: 1, selected: null, data: null, error: "" });
        return this.load();
    }

    page(value) { this.state.page = value; return this.load(); }

    pick(row) {
        this.token = crypto.randomUUID();
        this.state.selected = row;
        this.state.dimensions = { ...row.dimensions };
        this.state.exact = Boolean(row.exact);
        this.state.customer = row.customer?.id || row.customer_id || 0;
        this.state.error = "";
    }

    setExact(exact) {
        this.state.exact = exact;
        if (exact) this.state.dimensions = { ...this.state.selected.dimensions };
    }

    openStandard() { this.dialog(ConfigurationDetail, { entryId: this.state.selected.id }); }

    async findCustomers(event) {
        event?.preventDefault();
        try {
            this.state.customers = await this.orm.call(MODEL, "get_customers", [this.state.customerQuery]);
            this.state.error = "";
        } catch (error) { this.state.error = errorText(error); }
    }

    async apply(event) {
        event?.preventDefault();
        if (this.state.busy || !this.canApply) return;
        const dimensions = Object.fromEntries(AXES.map(([key]) => [key, Number(this.state.dimensions[key])]));
        const quantity = Number(this.state.quantity);
        if (!Object.values(dimensions).every(size => Number.isFinite(size) && size >= 1 && size <= 10000)
            || !Number.isSafeInteger(quantity) || quantity < 1) {
            this.state.error = "请核对宽、深、高及台数。台数须为正整数。";
            return;
        }
        this.state.busy = true;
        this.state.error = "";
        const source = this.state.source;
        const selected = this.state.selected;
        const inputs = { ...dimensions, quantity, mode: this.state.exact ? "exact" : "configuration", token: this.token };
        try {
            if (this.props.orderId) {
                await this.orm.call("sale.order", "apply_product_source", [[this.props.orderId], source, selected.id, inputs]);
                this.props.close();
                await this.props.onApplied?.();
            } else {
                const args = source === "history" ? [selected.id, inputs] : [selected.id, Number(this.state.customer), inputs];
                const action = await this.orm.call(source === "history" ? HISTORY : MODEL,
                    source === "base" ? "create_base_quote" : "create_quote", args);
                this.props.close();
                await this.action.doAction(action);
            }
        } catch (error) { this.state.error = errorText(error); }
        finally { this.state.busy = false; }
    }
}

export class ConfigurationDetail extends Component {
    static template = "nodo_product_archive.ConfigurationDetail";
    static components = { Dialog };
    props = useProps({ entryId: t.number(), onChanged: t.function().optional(), close: t.function() });
    tabs = TABS;
    amount = amount;
    money = formatSalesAmount;
    coating = (name) => COATINGS[name] || name;
    status = (value) => STATES[value];

    setup() {
        this.orm = useService("orm");
        this.dialog = useOwnedDialogs();
        this.state = proxy({ data: null, tab: "configuration", loading: false, changing: false, error: "", nodes: [], picked: "" });
        onWillStart(() => this.load(this.props.entryId));
    }

    get data() { return this.state.data; }
    get header() { return this.data?.header; }
    get viewer() { return registry.category("nodoOrderArchive").get("cabinet"); }
    get detailedCosts() {
        const values = this.data.prices?.values;
        return Boolean(values?.components && values.labor && values.freight && values.options);
    }
    get selections() {
        return [["accessory", "附件"], ["auxiliary", "辅材"], ["model", "随柜体装配"]]
            .map(([category, label]) => ({ label, rows: this.data.items.filter(row => row.category === category) }))
            .filter(group => group.rows.length);
    }
    get costItems() {
        const prices = this.data.prices || {};
        if (this.detailedCosts) return costRows(prices.values, prices.basis, prices.rates);
        return Object.entries(COST_LABELS).map(([key, name]) => {
            const part = prices.partial?.costs?.[key];
            const unit = part?.amount ?? prices.values?.components?.[key];
            return { key, name, unit, line: null, source: part?.label || "", detail: Boolean(part),
                status: unit == null ? "待核对" : part?.label || "已归档", tone: unit == null ? "review" : "" };
        });
    }

    async load(id) {
        this.state.loading = true;
        this.state.error = "";
        try {
            this.state.data = await this.orm.call(MODEL, "get_detail", [id]);
            this.state.picked = "";
            this.state.nodes = [];
        } catch (error) { this.state.error = errorText(error); }
        finally { this.state.loading = false; }
    }

    pick(item, key) {
        const selected = this.state.picked !== key;
        this.state.picked = selected ? key : "";
        this.state.nodes = selected ? item.instances.flatMap(part => [...part.nodes, part.host_node]) : [];
    }

    openFile(file) { this.dialog(ProductFlatPreview, { file }); }
    openCost(row) {
        const prices = this.data.prices;
        if (!this.detailedCosts && !row.detail) return;
        const value = this.detailedCosts ? prices.values : { model: this.data.batch, quantity: 1, labor: {}, options: {} };
        this.dialog(QuoteCostDetailDialog, {
            row, value, basis: prices.basis || prices.partial, rates: prices.rates || {}, version: this.header.version,
            linkedSale: true, sheets: this.data.files.filter(file => file.format === "SVG"),
            previewSheet: file => this.openFile(file),
        });
    }

    useTemplate() { this.dialog(ProductUseDialog, { source: "template", entry: this.header }); }
    revise() {
        this.dialog(ConfigurationDraftDialog, { previous: this.header, onSaved: async (row) => {
            await this.load(row.id);
            await this.props.onChanged?.();
        } });
    }

    async change(state) {
        if (this.state.changing) return;
        this.state.changing = true;
        try {
            const id = this.header.id;
            if (state === "refresh") await this.orm.call(MODEL, "refresh_draft", [id]);
            else await this.orm.call(MODEL, "change_state", [id, state]);
            await this.load(id);
            await this.props.onChanged?.();
        } catch (error) { this.state.error = errorText(error); }
        finally { this.state.changing = false; }
    }

    retire() {
        this.dialog(ConfirmationDialog, { title: "停用产品模板", body: "现有报价可以继续查看此版，新报价从已启用版本选择。",
            confirmLabel: "停用模板", confirm: () => this.change("retired") });
    }
}

class ConfigurationCatalog extends Component {
    static template = "nodo_product_archive.ConfigurationCatalog";
    props = useProps({ ...standardActionServiceProps });
    root = signal.ref();
    status = (value) => STATES[value];
    coating = (name) => COATINGS[name] || name;
    swatch = swatch;
    customerName = customerName;
    states = [["", "当前模板"], ["published", "已启用"], ["draft", "草稿"], ["retired", "已停用"]];

    setup() {
        this.orm = useService("orm");
        this.dialog = useOwnedDialogs();
        this.state = proxy({ filters: { ...FILTERS, ...this.props.state?.productConfigurations }, data: null, loading: true, error: "" });
        this.request = 0;
        useSetupAction({ rootRef: this.root, getLocalState: () => ({ productConfigurations: { ...this.state.filters } }) });
        onWillStart(() => this.load());
        onWillDestroy(() => this.request++);
    }

    get pages() { return Math.max(1, Math.ceil((this.state.data?.total || 0) / (this.state.data?.page_size || 1))); }
    get hasFilters() { return Boolean(this.state.filters.query || this.state.filters.kind || this.state.filters.state); }
    count(key) {
        const counts = this.state.data?.counts || {};
        return key ? counts[key] || 0 : (counts.published || 0) + (counts.draft || 0);
    }

    async load() {
        const request = ++this.request;
        this.state.loading = true;
        this.state.error = "";
        try {
            const data = await this.orm.call(MODEL, "get_catalog", [{ ...this.state.filters }]);
            if (request === this.request) {
                this.state.data = data;
                this.state.filters.page = data.page;
            }
        } catch (error) { if (request === this.request) this.state.error = errorText(error); }
        finally { if (request === this.request) this.state.loading = false; }
    }

    search(event) { event.preventDefault(); return this.filter("page", 1); }
    filter(key, val) {
        if (key !== "page") this.state.filters.page = 1;
        this.state.filters[key] = val;
        return this.load();
    }
    clear() {
        Object.assign(this.state.filters, { query: "", kind: "", state: "", page: 1 });
        return this.load();
    }
    open(row) { this.dialog(ConfigurationDetail, { entryId: row.id, onChanged: () => this.load() }); }
    createTemplate() { this.dialog(ConfigurationDraftDialog, { onSaved: async row => { await this.load(); this.open(row); } }); }
}

registry.category("actions").add("nodo_product_archive.configuration", ConfigurationCatalog);

const QuoteSelectionTable = registry.category("fields").get("nodo_contract_quote_selection").component;
patch(QuoteSelectionTable.prototype, {
    setup() {
        super.setup(...arguments);
        this.productDialogs = useOwnedDialogs();
        this.productMaintainer = signal(false);
        onWillStart(async () => this.productMaintainer.set(
            await user.hasGroup("base.group_system") || await user.hasGroup("nodo_base.group_role_engineering")));
    },

    async openProductPicker(source) {
        if (this.busy || !await this.flush()) return;
        try {
            const orderId = await this.ensureOrder();
            this.productDialogs(ProductUseDialog, { orderId, source, onApplied: () => this.reloadRoot() });
        } catch (error) { this.fail(error); }
    },

    saveProductTemplate(row) {
        const customer = this.props.record.data.partner_id?.display_name;
        this.productDialogs(ConfigurationDraftDialog, {
            lineId: row.line_id, name: [row.product_name, customer].filter(Boolean).join(" · "),
            onSaved: (template) => this.productDialogs(ConfigurationDetail, { entryId: template.id }),
        });
    },

    openProductTemplate(id) { this.productDialogs(ConfigurationDetail, { entryId: id }); },
});
