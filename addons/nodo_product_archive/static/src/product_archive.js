import { Component, onWillDestroy, onWillStart, proxy, signal, t, useProps } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";
import { useOwnedDialogs, useService } from "@web/core/utils/hooks";
import { url } from "@web/core/utils/urls";
import { useSetupAction } from "@web/search/action_hook";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { formatActivityTime } from "@nodo_contract/customer/customer_archive_history";
import { formatSalesAmount } from "@nodo_contract/customer/customer_sales";
import { openCustomerBusinessDocument } from "@nodo_contract/overview/overview";
import { costRows, QuoteCostDetailDialog } from "@nodo_contract_draw/quote_summary";
import { ConfigurationDetail, ConfigurationDraftDialog, ProductFlatPreview, ProductUseDialog } from "./product_configuration";

const MODEL = "nodo.product.archive";
const FILTERS = [
    { value: "", label: "全部型号", key: "all" },
    { value: "reusable", label: "可复用", key: "reusable" },
    { value: "review", label: "待核对", key: "review" },
    { value: "missing", label: "缺三维", key: "missing" },
];
const TABS = [
    { key: "configuration", label: "配置与三维" }, { key: "drawings", label: "出图资料" },
    { key: "pricing", label: "报价与成本" },
    { key: "history", label: "历史报价" }, { key: "changes", label: "变更与资料" },
];
const EMPTY_FILTERS = { query: "", customer: 0, series: "", status: "", page: 1, layout: "list" };
const COST_COMPONENTS = [
    ["sheet", "板料成本", ["板料", "材料成本", "板料成本"]],
    ["auxiliary", "辅材成本", ["辅材", "辅材成本"]],
    ["accessory", "附件成本", ["附件", "附件成本"]],
    ["coating", "喷涂原料", ["喷涂原料", "喷涂费用", "喷塑费用"]],
    ["labor", "人工成本", ["人工", "人工成本"]],
    ["manufacturing", "制造成本", ["制造成本"]],
    ["freight", "成本运费", ["成本运费", "运费（成本侧）"]],
    ["management", "管理费用", ["管理费", "管理费用"]],
    ["tax", "内部税费", ["税费", "内部税费"]],
];
const COST_TOTALS = [
    ["unit", "成本单价", ["成本单价"]],
    ["line", "成本总价", ["成本行合计", "成本总价"]],
    ["gross", "毛利率", ["毛利率"]],
    ["net", "净利率", ["净利率"]],
];
const COST_METADATA = ["计价依据", "计价来源", "成本试算版本"];
const detailError = (error, fallback) => error.data?.message || fallback;
const money = (value, currency) => currency ? formatSalesAmount(value ?? null, currency) : "—";

function archivedCost(key, label, record) {
    const value = typeof record?.value === "string" ? record.value.trim() : record?.value;
    const pending = value == null || ["", "—", "-", "--", "未归档"].includes(value)
        || (typeof value === "string" && value.startsWith("待"));
    return {
        key, label, record,
        value: pending ? "—" : value,
        status: !record ? "未归档" : pending ? "待核对" : "已归档",
        tone: pending ? "pending" : "ready",
    };
}

function groupRows(rows, field) {
    const groups = new Map();
    for (const row of rows) {
        const key = row[field];
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(row);
    }
    return Array.from(groups, ([key, items]) => ({ key, items }));
}

class ProductArchivePdf extends Component {
    static template = "nodo_product_archive.ProductArchivePdf";
    static components = { Dialog };
    props = useProps({ title: t.string(), src: t.string(), close: t.function() });

    get viewer() {
        return "/web/static/lib/pdfjs/web/viewer.html?file=" +
            encodeURIComponent(url(this.props.src)) + "#pagemode=none&zoom=page-fit";
    }
}

class ArchiveCostEvidence extends Component {
    static template = "nodo_product_archive.ArchiveCostEvidence";
    static components = { Dialog };
    props = useProps({ row: t.object(), reference: t.string(), close: t.function() });
}

class ProductArchiveDetail extends Component {
    static template = "nodo_product_archive.ProductArchiveDetail";
    static components = { Dialog };
    props = useProps({ entryId: t.number(), tab: t.string(), close: t.function() });
    tabs = TABS;
    money = money;
    date = formatActivityTime;

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useOwnedDialogs();
        this.notification = useService("notification");
        this.state = proxy({
            data: null, tab: this.props.tab, loading: false, error: "", selectedItem: "", nodes: [],
            before: 0, comparison: null, comparing: false, compareError: "",
        });
        this.detailRequest = 0;
        this.compareRequest = 0;
        onWillStart(() => this.load(this.props.entryId));
        onWillDestroy(() => { this.detailRequest++; this.compareRequest++; });
    }

    get data() { return this.state.data; }
    get header() { return this.data?.header; }
    get snapshot() { return this.data?.snapshot; }
    get cabinet() { return this.snapshot?.cabinet; }
    get viewer() { return registry.category("nodoOrderArchive").get("cabinet"); }
    get history() { return groupRows(this.data.versions, "order"); }
    get otherVersions() { return this.data.versions.filter((item) => item.id !== this.header.id); }
    get drawingStage() {
        const { releases, can_read_release: allowed } = this.data.drawings;
        const current = releases.find((item) => item.state !== "superseded");
        if (!allowed) return { label: "按工程权限查看", tone: "" };
        if (current?.state === "released") {
            return current.bundle ? { label: "正式图纸已放行", tone: "ready" } : { label: "放行文件待核对", tone: "pending" };
        }
        return { label: current?.label || "正式图纸未放行", tone: "pending" };
    }

    get priceBreakdown() {
        const assigned = new Set();
        const costs = this.snapshot.costs;
        const read = ([key, label, aliases]) => {
            const record = costs.find((row) => aliases.includes(row.label) || aliases.includes(row.label.split("（")[0]));
            if (record) assigned.add(record.label);
            return archivedCost(key, label, record);
        };
        const components = COST_COMPONENTS.map(read);
        const totals = COST_TOTALS.map(read);
        return {
            components, totals,
            known: components.filter((row) => row.tone === "ready").length,
            source: costs.filter((row) => COST_METADATA.includes(row.label)),
            other: costs.filter((row) => !assigned.has(row.label) && !COST_METADATA.includes(row.label))
                .map((row) => archivedCost(row.label, row.label, row)),
        };
    }

    get components() {
        const items = this.cabinet?.items || [];
        const groups = [
            ["附件", items.filter((item) => item.category === "accessory")],
            ["辅材", items.filter((item) => item.category === "auxiliary")],
            ["当版清单", items.filter((item) => !item.category || item.category === "model")],
        ];
        return groups.filter(([, rows]) => rows.length).map(([label, rows]) => ({ label, rows }));
    }

    async load(id) {
        const request = ++this.detailRequest;
        this.compareRequest++;
        Object.assign(this.state, { loading: true, error: "", comparison: null, comparing: false, compareError: "",
            selectedItem: "", nodes: [] });
        try {
            const data = await this.orm.call(MODEL, "get_detail", [id]);
            if (request !== this.detailRequest) return;
            this.state.data = data;
            const index = data.versions.findIndex((item) => item.id === id);
            const older = data.versions.slice(index + 1);
            const previous = older.find((item) => item.order_id === data.header.order_id) || older[0];
            this.state.before = previous?.id || 0;
            if (this.state.tab === "changes") this.compare();
        } catch (error) {
            if (request === this.detailRequest) this.state.error = detailError(error, "产品版本读取失败，请重试。");
        } finally {
            if (request === this.detailRequest) this.state.loading = false;
        }
    }

    selectTab(tab) {
        this.state.tab = tab;
        if (tab === "changes" && !this.state.comparison && !this.state.comparing) this.compare();
    }

    async openHistoryVersion(id) {
        this.state.tab = "pricing";
        if (id !== this.header.id) await this.load(id);
    }

    async compare() {
        const request = ++this.compareRequest;
        const before = this.state.before;
        this.state.comparison = null;
        this.state.compareError = "";
        this.state.comparing = Boolean(before);
        if (!before) return;
        try {
            const result = await this.orm.call(MODEL, "compare_versions", [before, this.header.id]);
            if (request === this.compareRequest) this.state.comparison = result;
        } catch (error) {
            if (request === this.compareRequest) this.state.compareError = detailError(error, "版本对比读取失败。");
        } finally {
            if (request === this.compareRequest) this.state.comparing = false;
        }
    }

    pickBefore(event) {
        this.state.before = Number(event.target.value);
        this.compare();
    }

    pickItem(item, id) {
        const selected = this.state.selectedItem !== id;
        this.state.selectedItem = selected ? id : "";
        this.state.nodes = selected ? [...new Set(item.instances.flatMap((part) => [...part.nodes, part.host_node]))] : [];
    }

    quantity(row) { return row.quantity == null ? "待核对" : row.quantity + " " + (row.unit || ""); }

    location(row) {
        return [...new Set((row.instances || []).map((instance) => instance.face).filter(Boolean))].join("、");
    }

    openPdf(src, title) {
        if (src) this.dialog(ProductArchivePdf, { src, title });
    }

    openDrawing(drawing) {
        if (drawing?.src) this.openPdf(drawing.src, drawing.number + " / " + drawing.revision + " 原图");
    }

    openCost(row) {
        const detail = this.data.cost_evidence;
        const values = detail?.values;
        const canExplain = values?.components && values?.labor && values?.freight && values?.options;
        const savedRow = canExplain && costRows(values, detail.basis, detail.rates).find((item) => item.key === row.key);
        if (savedRow) {
            this.dialog(QuoteCostDetailDialog, { row: savedRow, value: detail.values, basis: detail.basis,
                rates: detail.rates, version: this.header.reference, linkedSale: true,
                sheets: this.data.drawings.flats, previewSheet: file => this.openFlat(file) });
            return;
        }
        this.dialog(ArchiveCostEvidence, { row: row.record, reference: this.header.reference });
    }

    openSource(version) {
        openCustomerBusinessDocument({ dialog: { add: this.dialog }, orm: this.orm, action: this.action },
            { id: version.order_id, customer_id: this.header.customer_id,
                ref: this.header.customer_code, customer: this.header.customer });
    }

    confirmQuote() {
        if (!this.header.copy_ready || !this.data.can_create) return;
        this.dialog(ProductUseDialog, { source: "history", entry: this.header });
    }

    openFlat(file) { this.dialog(ProductFlatPreview, { file }); }

    saveTemplate() {
        this.dialog(ConfigurationDraftDialog, {
            archiveId: this.header.id, name: this.header.name + " · " + this.header.customer,
            onSaved: (row) => this.dialog(ConfigurationDetail, { entryId: row.id }),
        });
    }
}

class ProductArchiveCatalog extends Component {
    static template = "nodo_product_archive.ProductArchiveCatalog";
    props = useProps({ ...standardActionServiceProps });
    root = signal.ref();
    filters = FILTERS;
    money = money;
    date = formatActivityTime;

    setup() {
        this.orm = useService("orm");
        this.dialog = useOwnedDialogs();
        const initial = this.props.state?.productArchive || {};
        this.state = proxy({
            query: initial.query || "", filters: { ...EMPTY_FILTERS, ...initial },
            data: null, loading: true, error: "", collapsed: {},
        });
        this.request = 0;
        useSetupAction({ rootRef: this.root, getLocalState: () => ({ productArchive: { ...this.state.filters } }) });
        onWillStart(() => this.load());
        onWillDestroy(() => this.request++);
    }

    get groups() { return groupRows(this.state.data?.rows || [], "series"); }
    get pages() { return Math.max(1, Math.ceil(this.state.data.total / this.state.data.page_size)); }
    get hasFilters() {
        const { query, customer, series, status } = this.state.filters;
        return Boolean(query || customer || series || status || this.state.query);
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
        } catch (error) {
            if (request === this.request) this.state.error = detailError(error, "产品档案加载失败，请重试。");
        } finally {
            if (request === this.request) this.state.loading = false;
        }
    }

    search(event) {
        event.preventDefault();
        this.state.query = this.state.query.trim();
        this.filter("query", this.state.query);
    }

    filter(key, value) {
        Object.assign(this.state.filters, { [key]: value, page: 1 });
        this.state.collapsed = {};
        this.load();
    }

    clearFilters() {
        const layout = this.state.filters.layout;
        Object.assign(this.state.filters, EMPTY_FILTERS, { layout });
        this.state.query = "";
        this.state.collapsed = {};
        this.load();
    }

    page(value) {
        this.state.filters.page = value;
        this.load();
    }

    open(row, tab = "configuration") {
        this.dialog(ProductArchiveDetail, { entryId: row.id, tab });
    }
}

registry.category("actions").add("nodo_product_archive.catalog", ProductArchiveCatalog);
