import { Component, onWillDestroy, onWillStart, proxy, signal, t, useOnChange, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { useSetupAction } from "@web/search/action_hook";
import { CustomerArchiveDocument } from "../customer/customer_archive_history";
import { formatSalesAmount } from "../customer/customer_sales";

const DETAIL_TABS = [
    { key: "progress", label: "进度与待办" }, { key: "products", label: "产品与交付" },
    { key: "documents", label: "合同与版本" }, { key: "activity", label: "流转记录" },
];
const COLUMN_TABS = [
    { key: "summary", label: "业务概览" }, { key: "delivery", label: "交付进度" },
    { key: "billing", label: "合同与开票" },
];
const EXTRA_FILTERS = { customer: 0, owner: 0, dateFrom: "", dateTo: "" };
const VERSION_VIEWS = {
    quote: "客户报价", drawing: "客户原图", pricing: "报价明细", cabinet: "三维与配置", changes: "图纸变更",
};

class OrderLedgerDetail extends CustomerArchiveDocument {
    static template = "nodo_contract.OrderLedgerDetail";
    tab = signal("progress");
    info = signal(null);
    detailError = signal("");
    tabs = DETAIL_TABS;

    setup() {
        super.setup();
        this.notification = useService("notification");
        this.versionDetails = proxy({});
        onWillStart(() => this.loadDetail());
        useOnChange(() => [this.archiveView.kind === "version" ? this.archiveView.id : 0], (id) => {
            if (id) this.loadVersionDetail(id);
        });
    }

    async loadDetail() {
        const { id, scope } = this.props.document;
        this.detailError.set("");
        try {
            this.info.set(await this.orm.call("sale.order", "get_nodo_order_ledger_details", [[id], scope]));
        } catch (error) {
            this.detailError.set(error.data?.message || "订单进度读取失败，请重试。");
        }
    }

    get row() { return this.info()?.row || this.props.document.row; }
    get title() { return this.archiveView.kind === "summary" ? `订单明细 · ${this.row.number}` : super.title; }
    get agreement() { return this.data.agreements.find((agreement) => agreement.converted); }
    get confirmedVersion() { return this.data.versions.find((version) => version.reference === this.agreement?.reference); }
    get archiveCaption() { return VERSION_VIEWS[this.archiveView.tab]; }
    get versionDetail() { return this.versionDetails[this.archiveView.id]; }
    get cabinetPreview() { return registry.category("nodoOrderArchive").get("cabinet", null); }
    get archiveCabinet() {
        const cabinets = this.versionDetail?.data?.cabinets || [];
        return cabinets.find(({ key }) => key === this.archiveView.cabinetKey) || cabinets[0];
    }

    get archiveCabinetDrawing() {
        return this.version?.drawings.find((drawing) => drawing.key === String(this.archiveCabinet?.line_id));
    }

    get archiveCabinetGroups() {
        const cabinet = this.archiveCabinet;
        const groups = [
            ["附件", (cabinet.items || []).filter((item) => item.category === "accessory")],
            ["模型自带五金", cabinet.model_archive?.hardware || []],
            ["辅材", (cabinet.items || []).filter((item) => item.category === "auxiliary")],
            ["未关联选配", (cabinet.items || []).filter((item) => item.category === "model")],
            ["当版清单", (cabinet.items || []).filter((item) => !item.category)],
        ];
        return groups.filter(([, rows]) => rows.length).map(([label, rows]) => ({ label, rows }));
    }

    archivePartNodes(item) {
        return item.nodes ? [...item.nodes, item.host_node] : (item.instances || []).flatMap((part) => [...part.nodes, part.host_node]);
    }

    pickArchivePart(item, key) {
        const view = this.archiveView;
        Object.assign(view, { selectedPart: view.selectedPart === key ? "" : key,
            selectedNodes: view.selectedPart === key ? [] : [...new Set(this.archivePartNodes(item))] });
    }

    pickArchiveCabinet(key) {
        Object.assign(this.archiveView, { cabinetKey: key, diagram: false, selectedPart: "", selectedNodes: [] });
    }

    async supplementArchive(cabinet) {
        const view = this.archiveView;
        if (view.supplementing) return;
        const versionId = view.id;
        const { record, document } = this.props;
        view.supplementing = true;
        try {
            await this.orm.call("res.partner", "action_nodo_supplement_quote_model",
                [[record.resId], document.id, versionId, cabinet.line_id], { context: record.context });
            this.versionDetails[versionId] = null;
            await this.loadVersionDetail(versionId);
            this.notification.add("同版三维已补档。", {type: "success"});
        } catch (error) {
            this.notification.add(error.data?.message || "同版三维补档失败，请重试。", {type: "warning"});
        } finally {
            view.supplementing = false;
        }
    }

    async loadVersionDetail(id) {
        const key = `order-version-${id}`;
        if (this.versionDetails[id]?.data || this.pending.has(key)) return;
        this.pending.add(key);
        this.versionDetails[id] = {};
        const { record, document } = this.props;
        try {
            const data = await this.orm.call("res.partner", "get_nodo_order_quote_version_detail",
                [[record.resId], document.id, id], { context: record.context });
            this.versionDetails[id] = { data };
        } catch {
            this.versionDetails[id] = { error: true };
        } finally {
            this.pending.delete(key);
        }
    }

    pickVersion(id) {
        super.pickVersion(id);
        this.pickArchiveCabinet("");
    }

    showArchiveDrawing(drawing) {
        Object.assign(this.archiveView, { tab: "drawing", drawingKey: drawing.key });
    }

    compareArchiveDrawing(row) {
        this.open({ kind: "compare", before: this.versionDetail.data.previous.id, after: this.version.id,
            showAll: false, evidence: row });
    }

    async proceed(target) {
        await this.props.close();
        return this.props.document.open(target);
    }
}

class OrderLedger extends Component {
    static template = "nodo_contract.OrderLedger";
    props = useProps({
        className: t.string().optional(), state: t.object().optional(), context: t.object(),
        domain: t.array(), groupBy: t.array(t.string()), orderBy: t.array(t.object()), display: t.object().optional(),
    });
    root = signal.ref();
    formatSalesAmount = formatSalesAmount;
    columnTabs = COLUMN_TABS;

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        const saved = this.props.state?.orderLedger || {};
        this.filters = proxy({ scope: "", stage: "all", query: "", page: 0, columns: "summary", ...EXTRA_FILTERS, ...saved });
        this.extra = proxy({});
        this.copyExtraFilters();
        this.state = proxy({ input: this.filters.query, board: null, loading: false, opening: false, error: "", more: false });
        this.request = 0;
        this.active = true;
        useSetupAction({ rootRef: this.root, getLocalState: () => ({ orderLedger: { ...this.filters } }) });
        onWillStart(() => this.load());
        onWillDestroy(() => { this.active = false; this.request++; });
    }

    get board() { return this.state.board; }
    get pages() { return Math.max(1, Math.ceil(this.board.total / this.board.page_size)); }
    get activeFilters() {
        const { customer, owner, dateFrom, dateTo } = this.filters;
        const customerLabel = this.board.customers.find((item) => item.id === customer);
        const ownerLabel = this.board.owners.find((item) => item.id === owner);
        const filters = [];
        if (customer) filters.push({ key: "customer", label: customerLabel?.name || "已选客户" });
        if (owner) filters.push({ key: "owner", label: ownerLabel?.name || "已选负责人" });
        if (dateFrom) filters.push({ key: "dateFrom", label: `${dateFrom} 起` });
        if (dateTo) filters.push({ key: "dateTo", label: `截至 ${dateTo}` });
        return filters;
    }

    async load() {
        const ticket = ++this.request;
        const { columns, ...filters } = this.filters;
        this.state.loading = true;
        this.state.error = "";
        try {
            const board = await this.orm.call("sale.order", "get_nodo_order_ledger", [filters]);
            if (ticket !== this.request) return;
            this.state.board = board;
            this.filters.scope = board.scope;
            this.filters.page = board.page;
        } catch (error) {
            if (ticket === this.request) this.state.error = error.data?.message || "暂时无法读取订单，请重试。";
        } finally {
            if (ticket === this.request) this.state.loading = false;
        }
    }

    choose(values) {
        Object.assign(this.filters, { page: 0, ...values });
        this.copyExtraFilters();
        const scroller = this.root()?.querySelector(".o_content");
        if (scroller) scroller.scrollTop = 0;
        return this.load();
    }

    copyExtraFilters() {
        for (const key of Object.keys(EXTRA_FILTERS)) this.extra[key] = this.filters[key];
    }

    setExtraId(key, value) { this.extra[key] = Number(value); }

    search() { return this.choose({ query: this.state.input.trim() }); }
    clearSearch() { this.state.input = ""; return this.search(); }
    switchStage(stage) { return this.choose({ stage: this.filters.stage === stage ? "all" : stage }); }
    switchScope(scope) { return this.choose({ scope, customer: 0, owner: 0 }); }

    toggleFilters() {
        this.copyExtraFilters();
        this.state.more = !this.state.more;
    }

    applyExtraFilters() {
        this.state.more = false;
        return this.choose({ ...this.extra });
    }

    removeFilter(key) { return this.choose({ [key]: EXTRA_FILTERS[key] }); }

    changeColumns(event) {
        if (event.target.value === "standard") {
            event.target.value = this.filters.columns;
            return this.enter("action_nodo_order_ledger_standard", [this.filters.scope]);
        }
        this.filters.columns = event.target.value;
    }

    async enter(method, args) {
        if (this.state.opening) return;
        this.state.opening = true;
        try {
            const next = await this.orm.call("sale.order", method, args);
            if (this.active) await this.action.doAction(next, { onClose: () => { if (this.active) this.load(); } });
        } catch (error) {
            if (this.active) this.notification.add(error.data?.message || "无法打开订单资料。", { type: "warning" });
        } finally {
            this.state.opening = false;
        }
    }

    newQuote() { return this.enter("action_nodo_sales_workbench_link", ["new"]); }

    openDetails(row, event) {
        const trigger = event.currentTarget;
        const scroller = this.root()?.querySelector(".o_content");
        const top = scroller?.scrollTop;
        const open = (target) => this.enter("action_nodo_sales_workbench_open", [[row.id], target]);
        this.dialog.add(OrderLedgerDetail, {
            record: { resId: row.customer_id, data: { name: row.customer, ref: row.ref }, context: {} },
            document: { id: row.id, scope: this.filters.scope, row, open },
            onFollowup: () => open("followup"),
        }, { onClose: () => requestAnimationFrame(() => {
            if (scroller?.isConnected) scroller.scrollTop = top;
            if (trigger.isConnected) trigger.focus({ preventScroll: true });
        }) });
    }
}

registry.category("views").add("nodo_order_ledger", {
    type: "list",
    Controller: OrderLedger,
    props: ({ className, state }) => ({ className, state }),
});
