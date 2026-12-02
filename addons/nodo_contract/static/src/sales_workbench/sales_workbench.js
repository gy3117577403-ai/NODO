import { Component, onMounted, onWillDestroy, onWillStart, proxy, signal, useProps } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { useSetupAction } from "@web/search/action_hook";
import { session } from "@web/session";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { openCustomerBusinessDocument, OverviewEvidence } from "../overview/overview";

const GROUPS = [
    { key: "all", label: "全部" },
    { key: "quote", label: "报价" },
    { key: "feedback", label: "客户反馈" },
    { key: "contract", label: "合同与转单" },
    { key: "handoff", label: "履约" },
];
const DEADLINES = [
    { key: "all", label: "全部时间" }, { key: "overdue", label: "逾期" },
    { key: "today", label: "今天" }, { key: "soon", label: "未来 7 天" },
];
const SHORTCUTS = [
    { key: "quotes", label: "报价单", icon: "description" },
    { key: "agreements", label: "销售合同", icon: "edit_document" },
    { key: "orders", label: "销售订单", icon: "inventory_2" },
    { key: "customers", label: "客户档案", icon: "business" },
];
const number = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

class SalesWorkbench extends Component {
    static template = "nodo_contract.SalesWorkbench";
    props = useProps({ ...standardActionServiceProps });
    root = signal.ref();
    groups = GROUPS;
    deadlines = DEADLINES;

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        this.action = useService("action");
        this.notification = useService("notification");
        this.storeKey = ["nodo-sales-workbench", session.db, user.userId, user.activeCompany?.id].join("/");
        let saved = {};
        try { saved = JSON.parse(browser.sessionStorage.getItem(this.storeKey) || "{}") || {}; } catch {}
        const preferences = this.props.state?.filters || saved;
        this.filters = proxy({
            scope: preferences.scope === "team" ? "team" : "mine",
            group: GROUPS.some(({ key }) => key === preferences.group) ? preferences.group : "all",
            deadline: DEADLINES.some(({ key }) => key === preferences.deadline) ? preferences.deadline : "all",
            supplementOnly: preferences.supplementOnly === true,
            page: Number.isSafeInteger(preferences.page) && preferences.page >= 0 ? preferences.page : 0,
            period: /^\d{4}-\d{2}$/.test(preferences.period) ? preferences.period : "",
        });
        this.state = proxy({
            board: null, report: null, taskLoading: true, reportLoading: true,
            taskError: "", reportError: "", search: "", searching: false, opening: false,
            expandedTaskId: Number.isSafeInteger(preferences.expandedTaskId) ? preferences.expandedTaskId : null,
        });
        this.taskRequest = 0;
        this.reportRequest = 0;
        this.active = true;
        this.scrollTop = Number.isFinite(preferences.scrollTop) ? preferences.scrollTop : 0;
        useSetupAction({ getLocalState: () => ({ filters: this.preferences() }) });
        onMounted(() => {
            const scroller = this.scroller();
            if (scroller) scroller.scrollTop = this.scrollTop;
        });
        onWillStart(async () => {
            if (this.filters.scope === "team") {
                const groups = ["base.group_system", "nodo_base.group_role_approval", "sales_team.group_sale_manager"];
                if (!(await Promise.all(groups.map((group) => user.hasGroup(group)))).some(Boolean)) {
                    this.filters.scope = "mine";
                }
            }
            await Promise.all([this.loadTasks(), this.loadMetrics()]);
        });
        onWillDestroy(() => {
            this.active = false;
            this.taskRequest++;
            this.reportRequest++;
        });
    }

    get board() { return this.state.board; }
    get report() { return this.state.report; }
    get period() { return this.filters.period || this.report?.period || ""; }
    get tasksReady() { return this.board && !this.state.taskLoading && !this.state.taskError; }
    get overdueFocus() { return this.filters.group === "all" && this.filters.deadline === "overdue"; }
    get shortcuts() { return SHORTCUTS.filter(({ key }) => key !== "agreements" || this.board?.can_agreements); }
    get peak() { return Math.max(1, ...(this.report?.days || []).map(({ count }) => count)); }
    get pages() { return this.board ? Math.max(1, Math.ceil(this.board.total / this.board.page_size)) : 1; }

    scroller() {
        const root = this.root();
        const content = root?.querySelector(".nd-sw-scroll");
        return content && getComputedStyle(content).overflowY === "auto" ? content : root;
    }

    preferences() {
        return {
            ...this.filters,
            expandedTaskId: this.state.expandedTaskId,
            scrollTop: this.scroller()?.scrollTop ?? this.scrollTop,
        };
    }

    saveFilters() {
        try { browser.sessionStorage.setItem(this.storeKey, JSON.stringify(this.preferences())); } catch {}
    }

    async loadTasks() {
        const request = ++this.taskRequest;
        const { scope, group, deadline, page, supplementOnly } = this.filters;
        this.state.taskLoading = true;
        this.state.taskError = "";
        try {
            const board = await this.orm.call("sale.order", "get_nodo_sales_workbench", [scope, group, deadline, page], {
                supplement_only: supplementOnly,
            });
            if (this.taskRequest !== request) return;
            this.state.board = board;
            this.filters.page = board.page;
            if (!board.tasks.some((task) => task.id === this.state.expandedTaskId)) {
                this.state.expandedTaskId = null;
            }
            this.saveFilters();
        } catch {
            if (this.taskRequest === request) this.state.taskError = "读取待办失败，请重试。";
        } finally {
            if (this.taskRequest === request) this.state.taskLoading = false;
        }
    }

    async loadMetrics() {
        const request = ++this.reportRequest;
        this.state.reportLoading = true;
        this.state.reportError = "";
        try {
            const report = await this.orm.call("sale.order", "get_nodo_sales_workbench_metrics", [
                this.filters.scope, this.filters.period || false,
            ]);
            if (this.reportRequest === request) this.state.report = report;
        } catch {
            if (this.reportRequest === request) this.state.reportError = "读取经营数据失败，请重试。";
        } finally {
            if (this.reportRequest === request) this.state.reportLoading = false;
        }
    }

    changeScope(scope) {
        this.filters.scope = scope;
        this.filters.page = 0;
        this.state.expandedTaskId = null;
        this.state.report = null;
        this.saveFilters();
        return Promise.all([this.loadTasks(), this.loadMetrics()]);
    }

    changePeriod(period) {
        this.filters.period = period;
        this.saveFilters();
        return this.loadMetrics();
    }

    chooseTasks(values) {
        Object.assign(this.filters, { page: 0, ...values });
        this.state.expandedTaskId = null;
        this.saveFilters();
        return this.loadTasks();
    }

    toggleTaskDetail(taskId) {
        this.state.expandedTaskId = this.state.expandedTaskId === taskId ? null : taskId;
        this.saveFilters();
    }

    toggleSupplement() {
        return this.chooseTasks({ group: "handoff", deadline: "all", supplementOnly: !this.filters.supplementOnly });
    }

    toggleOverdue() {
        return this.chooseTasks({ group: "all", deadline: this.overdueFocus ? "all" : "overdue", supplementOnly: false });
    }

    amount(value, currency = "CNY") {
        if (value === null) return "待核对";
        return (currency === "CNY" ? "¥" : currency + " ") + number.format(value);
    }

    metricValue(metric) {
        const { value, unit } = metric;
        if (unit === "元") return this.amount(value);
        if (value === null) return "—";
        if (unit === "%") return value.toFixed(1) + "%";
        return value.toLocaleString("zh-CN") + " " + unit;
    }

    overdueLabel(row) {
        return row.late_days ? `逾期 ${row.late_days} 天` : "已逾期";
    }

    shortDate(date) {
        return date.slice(0, 4) === this.board.today.slice(0, 4) ? date.slice(5) : date;
    }

    openDoc(doc) {
        openCustomerBusinessDocument({ dialog: this.dialog, orm: this.orm, action: this.action }, doc, {}, {}, () => {
            if (this.active) this.loadTasks();
        });
    }

    evidence(title, caption, facts) {
        this.dialog.add(OverviewEvidence, { title, caption, facts, openDoc: (doc) => this.openDoc(doc) });
    }

    showMetric(metric) {
        const scope = this.filters.scope === "mine" ? "按我负责的单据统计" : "按当前公司可见单据统计";
        this.evidence(metric.label, [this.report.period, scope, metric.caption].join(" · "), metric.facts);
    }

    showDay(day) {
        this.evidence(day.date + " 首发报价", `共 ${day.count} 份，按原报价首次正式发出的日期统计。`, day.facts);
    }

    async search() {
        const term = this.state.search.trim();
        if (!term || this.state.searching) return;
        const scope = this.filters.scope;
        this.state.searching = true;
        try {
            const matches = await this.orm.call("sale.order", "get_nodo_sales_workbench_search", [term, scope]);
            if (!this.active || this.filters.scope !== scope) return;
            this.evidence("查找业务单据", matches.length ? `“${term}” · 显示最近 ${matches.length} 笔匹配` : `“${term}” · 没有匹配单据`,
                matches.map((doc) => ({
                    label: [doc.number, doc.version].filter(Boolean).join(" · "),
                    value: [doc.customer, doc.ref, doc.state, doc.reference].filter(Boolean).join(" · "),
                    doc,
                })));
        } catch {
            if (this.active) this.notification.add("搜索失败，请重试。", { type: "warning" });
        } finally {
            this.state.searching = false;
        }
    }

    async runAction(method, args) {
        if (this.state.opening) return;
        this.state.opening = true;
        try {
            const action = await this.orm.call("sale.order", method, args);
            if (!this.active) return;
            if (action.target !== "new") this.saveFilters();
            await this.action.doAction(action, {
                onClose: () => { if (this.active) this.loadTasks(); },
            });
        } catch (error) {
            if (this.active) this.notification.add(error.data?.message || "无法打开单据，请刷新工作台后再试。", { type: "warning" });
        } finally {
            this.state.opening = false;
        }
    }

    openLink(key) { return this.runAction("action_nodo_sales_workbench_link", [key, this.filters.scope]); }
    openAction(row, target = row.action) { return this.runAction("action_nodo_sales_workbench_open", [[row.id], target]); }
}

registry.category("actions").add("nodo_contract.sales_workbench", SalesWorkbench);
