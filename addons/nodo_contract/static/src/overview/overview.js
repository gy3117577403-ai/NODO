import { Component, onWillDestroy, onWillStart, proxy, t, useProps } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { session } from "@web/session";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { CustomerArchiveDocument } from "../customer/customer_archive_history";

const MODES = [
    { key: "summary", name: "经营汇总", title: "经营汇总", icon: "dashboard" },
    { key: "cash", name: "看回款", title: "回款记录", icon: "payments" },
    { key: "sign", name: "看签约", title: "合同签约", icon: "edit_document" },
    { key: "quote", name: "看报价", title: "报价记录", icon: "calculate" },
    { key: "order", name: "看订单", title: "订单成交", icon: "inventory_2" },
];
const LAYOUTS = [
    { key: "table", name: "明细表", icon: "table_rows" },
    { key: "graph", name: "对比图", icon: "bar_chart" },
    { key: "trend", name: "月度趋势", icon: "show_chart" },
];
const PAGE_SIZE = 10;
const amountFormat = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const numeric = (value) => typeof value === "number" && Number.isFinite(value);
const display = (value, unit) => {
    if (!numeric(value)) return "—";
    if (unit === "元") return amountFormat.format(value);
    return unit === "%" ? value.toFixed(1) : value.toLocaleString("zh-CN");
};

export class OverviewEvidence extends Component {
    static template = "nodo_contract.OverviewEvidence";
    static components = { Dialog };
    props = useProps({ title: t.string(), caption: t.string(), facts: t.array(t.object()), openDoc: t.function(), close: t.function() });
}

export function openCustomerBusinessDocument({ dialog, orm, action }, doc, initialView = {}, context = {}, onClose) {
    dialog.add(CustomerArchiveDocument, {
        record: { resId: doc.customer_id, data: { ref: doc.ref, name: doc.customer }, context },
        document: { id: doc.id }, initialView,
        onFollowup: async (id) => {
            const next = await orm.call("sale.order", "action_nodo_open_followup", [[id]], { context });
            return action.doAction(next, { onClose });
        },
    });
}

class CustomerOverview extends Component {
    static template = "nodo_contract.CustomerOverview";
    props = useProps({ ...standardActionServiceProps });
    layouts = LAYOUTS;
    display = display;

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        this.action = useService("action");
        this.storageKey = ["nodo-crm-overview-v1", session.db, user.userId, user.activeCompany?.id].join("/");
        let saved = {};
        try { saved = JSON.parse(browser.localStorage.getItem(this.storageKey) || "{}") || {}; } catch {}
        this.state = proxy({
            mode: MODES.some((m) => m.key === saved.mode) ? saved.mode : "quote",
            period: saved.period || "", customer: Number.isInteger(saved.customer) ? saved.customer : 0,
            customerName: "", prefs: saved.prefs || {}, benchmark: saved.benchmark || "previous",
            report: null, loading: true, error: "", demo: false, picker: false, search: "",
            suggestions: [], searching: false, searchError: "", drawing: null, drawingBusy: false, drawingError: "",
            canManage: false, owner: Number.isInteger(saved.owner) ? saved.owner : 0,
        });
        this.ticket = 0;
        this.lookup = 0;
        this.historyTicket = 0;
        onWillStart(async () => {
            const managementGroups = ["base.group_system", "nodo_base.group_role_approval", "sales_team.group_sale_manager"];
            this.state.canManage = (await Promise.all(managementGroups.map((group) => user.hasGroup(group)))).some(Boolean);
            if (!this.state.canManage && this.state.mode === "summary") this.state.mode = "quote";
            return this.load();
        });
        onWillDestroy(() => { this.ticket++; this.lookup++; this.historyTicket++; });
    }

    get mode() { return MODES.find((m) => m.key === this.state.mode); }
    get modes() { return MODES.filter((m) => m.key !== "summary" || this.state.canManage); }
    get scopeLabel() {
        if (this.report?.demo) return "演算合同 · 2026-11";
        const period = this.state.period === "all" ? "全部期间" : this.state.period;
        return [this.state.customerName || "全部客户", period].filter(Boolean).join("  /  ");
    }
    get pref() { return this.state.prefs[this.state.mode] || {}; }
    get layout() { return LAYOUTS.some((l) => l.key === this.pref.layout) ? this.pref.layout : "table"; }
    get report() { return this.state.report; }
    get currentTable() {
        return this.report?.tables?.find((tab) => tab.key === this.pref.table) || this.report?.tables?.[0];
    }
    get table() { return this.layout === "trend" ? this.report?.trend : this.currentTable; }
    get statuses() { return [...new Set(this.table.rows.map((r) => r.status).filter(Boolean))]; }
    get status() { return this.statuses.includes(this.pref.status) ? this.pref.status : ""; }
    get rows() { return this.status ? this.table.rows.filter((r) => r.status === this.status) : this.table.rows; }
    get pageCount() { return Math.max(1, Math.ceil(this.rows.length / PAGE_SIZE)); }
    get page() { return Math.min(this.pref.page || 0, this.pageCount - 1); }
    get visibleRows() { return this.rows.slice(this.page * PAGE_SIZE, (this.page + 1) * PAGE_SIZE); }
    get selected() {
        const rows = this.visibleRows;
        return rows.find((r) => r.key === this.pref.row) || (this.layout === "trend" ? rows.at(-1) : rows[0]);
    }
    get reference() { return this.selected?.refs[this.pref.reference || 0] || this.selected?.refs[0]; }
    get drawingChange() {
        if (this.reference?.name !== "图纸变更") return null;
        const rows = this.state.drawing || [];
        return rows.find((r) => r.state === "review" || r.state === "changed") || rows[0];
    }
    get referencePairs() {
        const change = this.drawingChange;
        return [this.reference.left, this.reference.right].map(([label, value], index) => {
            if (!change) return { label, value };
            const file = change.files?.[index];
            const version = this.selected.version_ids.length === 2 ? this.selected.version_ids[index] : this.selected.version_ids[0];
            return { label, value: file ? (file.revision || file.number || "已归档") : (index ? change.after : change.before) || "—",
                file, version };
        });
    }
    showDrawing(pair) {
        this.openDoc(this.selected.docs[0], { versions: [pair.version], tab: "drawing", drawingKey: pair.file.key });
    }
    get bars() {
        let min = 0, max = 0;
        for (const row of this.rows) for (const v of row.values) if (numeric(v)) { min = Math.min(min, v); max = Math.max(max, v); }
        return { min, range: max - min || 1 };
    }
    barStyle(value) {
        const { min, range } = this.bars;
        return { left: (100 * (Math.min(0, value) - min) / range) + "%", width: (100 * Math.abs(value) / range) + "%" };
    }
    trendStyle(value) {
        const { min, range } = this.bars;
        return { bottom: (100 * (Math.min(0, value) - min) / range) + "%", height: (100 * Math.abs(value) / range) + "%" };
    }
    get comparison() {
        if (this.state.benchmark === "target") return { label: "本期目标", text: "目标未设" };
        const key = this.state.benchmark;
        const label = key === "year" ? "去年同期" : "上月实际";
        const comp = this.report.comparators[key];
        if (!comp) return { label, text: this.report.period === "all" ? "选择月份查看" : "暂无可比记录" };
        if (!comp.has_records) return { label: label + " · " + comp.period, text: "无可比记录" };
        const main = this.report.metrics[0];
        if (!numeric(comp.value) || !numeric(main.value)) return { label, text: "金额待核对" };
        const diff = main.value - comp.value;
        return { label: label + " · " + comp.period, text: display(comp.value, main.unit) + " " + main.unit,
            diff: "本期" + (diff > 0 ? "增加 " : diff < 0 ? "减少 " : "持平") + (diff ? display(Math.abs(diff), main.unit) + " " + main.unit : "") };
    }
    remember() {
        const { mode, period, customer, benchmark, prefs, owner } = this.state;
        if (this.state.demo) return;
        try { browser.localStorage.setItem(this.storageKey, JSON.stringify({ mode, period, customer, benchmark, prefs, owner })); } catch {}
    }
    updatePref(changes) {
        this.state.prefs[this.state.mode] = { ...this.pref, ...changes };
        this.clearDrawing();
        this.remember();
    }
    clearDrawing() {
        this.historyTicket++;
        Object.assign(this.state, { drawing: null, drawingError: "", drawingBusy: false });
    }
    async load() {
        const current = ++this.ticket;
        const s = this.state;
        this.clearDrawing();
        Object.assign(s, { loading: true, error: "", picker: false });
        try {
            const result = await this.orm.call("res.partner", "get_nodo_crm_overview",
                [s.mode, s.period || false, s.demo ? false : s.customer, s.demo, s.mode === "summary" ? s.owner : false]);
            if (current !== this.ticket) return;
            s.report = result;
            if (!s.demo) {
                if (!s.period) s.period = result.period;
                s.customerName = result.customer ? [result.customer.name, result.customer.ref].filter(Boolean).join(" · ") : "";
            }
            this.remember();
            if (this.pref.reference && this.reference?.name === "图纸变更") this.readDrawing();
        } catch (error) {
            if (current !== this.ticket) return;
            s.report = null;
            s.error = error.data?.message || "报表读取失败，请重试。";
        } finally { if (current === this.ticket) s.loading = false; }
    }
    async chooseMode(mode) {
        if (mode === this.state.mode) return;
        if (this.state.demo && this.preDemo) this.state.prefs.cash = this.preDemo;
        this.state.mode = mode;
        this.state.demo = false;
        await this.load();
    }
    setPeriod(period) {
        if (!period || period === this.state.period) return;
        this.state.period = period;
        this.updatePref({ page: 0, row: "", reference: 0 });
        return this.load();
    }
    setOwner(owner) {
        this.state.owner = Number(owner);
        return this.load();
    }
    async toggleDemo() {
        this.state.demo = !this.state.demo;
        if (this.state.demo) {
            this.preDemo = { ...this.pref };
            this.state.prefs.cash = { layout: "table" };
        } else if (this.preDemo) this.state.prefs.cash = this.preDemo;
        await this.load();
    }
    async toggleCustomers() {
        this.state.picker = !this.state.picker;
        if (this.state.picker) { this.state.search = ""; await this.findCustomers(""); }
    }
    customerKey(event) {
        if (event.key === "Escape") this.state.picker = false;
    }
    async findCustomers(term) {
        const current = ++this.lookup;
        Object.assign(this.state, { search: term, searching: true, searchError: "" });
        try {
            const results = await this.orm.call("res.partner", "get_nodo_crm_customers", [term]);
            if (current === this.lookup) this.state.suggestions = results;
        } catch {
            if (current === this.lookup) { this.state.suggestions = []; this.state.searchError = "客户读取失败，请重新搜索。"; }
        } finally { if (current === this.lookup) this.state.searching = false; }
    }
    chooseCustomer(customer) {
        this.state.customer = customer?.id || 0;
        this.state.customerName = customer?.name || "";
        this.updatePref({ page: 0, row: "", reference: 0 });
        return this.load();
    }
    reset() {
        Object.assign(this.state, { period: "", customer: 0, customerName: "", demo: false, prefs: {}, owner: 0 });
        return this.load();
    }
    chooseTable(key) { this.updatePref({ table: key, layout: this.layout === "trend" ? "table" : this.layout, status: "", page: 0, row: "", reference: 0 }); }
    chooseLayout(layout) { this.updatePref({ layout, status: "", page: 0, row: "", reference: 0 }); }
    chooseRow(key) { this.updatePref({ row: key, reference: 0 }); }
    openMonth() {
        const month = this.selected.month;
        this.chooseLayout("table");
        return this.setPeriod(month);
    }
    setBenchmark(key) { this.state.benchmark = key; this.remember(); }

    async chooseReference(index) {
        this.updatePref({ reference: index });
        return this.readDrawing();
    }
    async readDrawing() {
        const row = this.selected;
        if (this.reference?.name !== "图纸变更" || !row.version_ids?.length || !row.docs.length) return;
        const current = ++this.historyTicket;
        this.state.drawingBusy = true;
        try {
            const doc = row.docs[0];
            const result = await this.orm.call("res.partner", "get_nodo_customer_archive_history",
                [[doc.customer_id], doc.id, row.version_ids]);
            if (current === this.historyTicket) {
                this.state.drawing = (result.rows || []).filter((r) => r.target === "drawing");
                if (!this.state.drawing.length) {
                    this.state.drawing = result.versions.flatMap((v) => v.drawings.map((d) =>
                        ({ key: v.id + "-" + d.key, label: v.label, before: "", after: d.revision || d.filename,
                            detail: d.requirements || (d.available ? "原图已归档" : "同版原图缺档"), files: [null, d] })));
                }
            }
        } catch {
            if (current === this.historyTicket) this.state.drawingError = "原图资料暂时无法读取。";
        } finally { if (current === this.historyTicket) this.state.drawingBusy = false; }
    }
    evidence(title, caption, facts) {
        this.dialog.add(OverviewEvidence, { title, caption, facts, openDoc: (doc) => this.openDoc(doc) });
    }
    metricDetails(metric) {
        const facts = this.report.unavailable ? [
            { label: "收款与退款", value: "客户编号、实际到账日、金额和流水依据" },
            { label: "合同分配", value: "合同编号、约定节点、到期依据、分配金额" },
        ] : metric.facts;
        this.evidence(metric.label, metric.caption, facts);
    }
    openDoc(doc, initialView = {}) {
        openCustomerBusinessDocument(this, doc, initialView, {}, () => this.load());
    }
    async openCustomer(doc) {
        const action = await this.orm.call("res.partner", "action_nodo_open_customer_archive", [[doc.customer_id]]);
        return this.action.doAction(action);
    }
    openSources(row) {
        if (row.docs.length === 1) return this.openDoc(row.docs[0]);
        this.evidence(row.title, this.table.hint, row.docs.map((d) => ({ label: d.number, value: d.customer + " · " + d.ref, doc: d })));
    }
}

registry.category("actions").add("nodo_contract.crm_overview", CustomerOverview);
