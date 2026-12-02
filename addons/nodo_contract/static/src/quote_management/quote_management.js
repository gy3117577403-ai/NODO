import { Component, onWillDestroy, onWillStart, proxy, signal, t, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { AlertDialog, ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { useService } from "@web/core/utils/hooks";
import { useSetupAction } from "@web/search/action_hook";
import { CustomerArchiveDocument } from "../customer/customer_archive_history";
import { formatSalesAmount } from "../customer/customer_sales";

class QuoteDeleteDialog extends ConfirmationDialog {
    static template = "nodo_contract.QuoteDeleteDialog";
}

class QuoteManagement extends Component {
    static template = "nodo_contract.QuoteManagement";
    props = useProps({
        className: t.string().optional(), state: t.object().optional(),
        context: t.object(), domain: t.array(), groupBy: t.array(t.string()),
        orderBy: t.array(t.object()), display: t.object().optional(),
    });
    root = signal.ref();
    formatSalesAmount = formatSalesAmount;
    tabs = [{ key: "active", label: "进行中" }, { key: "history", label: "历史报价" }];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        const saved = this.props.state?.quoteManagement || {};
        this.filters = proxy({ scope: "", tab: "active", stage: "all", query: "", page: 0, ...saved });
        this.state = proxy({ input: this.filters.query, board: null, loading: true, opening: false, error: "" });
        this.request = 0;
        this.active = true;
        useSetupAction({ rootRef: this.root, getLocalState: () => ({ quoteManagement: { ...this.filters } }) });
        onWillStart(() => this.load());
        onWillDestroy(() => { this.active = false; this.request++; });
    }

    get board() { return this.state.board; }
    get pages() { return Math.max(1, Math.ceil(this.board.total / this.board.page_size)); }

    async load() {
        const ticket = ++this.request;
        const { scope, tab, stage, query, page } = this.filters;
        this.state.loading = true;
        this.state.error = "";
        try {
            const board = await this.orm.call("sale.order", "get_nodo_quote_management", [scope, tab, stage, query, page]);
            if (ticket !== this.request) return;
            this.state.board = board;
            this.filters.scope = board.scope;
            this.filters.page = board.page;
        } catch (error) {
            if (ticket === this.request) this.state.error = error.data?.message || "暂时无法读取报价，请重试。";
        } finally {
            if (ticket === this.request) this.state.loading = false;
        }
    }

    choose(values) {
        Object.assign(this.filters, { page: 0, ...values });
        return this.load();
    }

    search() {
        return this.choose({ query: this.state.input.trim() });
    }

    clearSearch() {
        this.state.input = "";
        return this.search();
    }

    async enter(method, args) {
        if (this.state.opening) return;
        this.state.opening = true;
        try {
            const next = await this.orm.call("sale.order", method, args);
            if (this.active) await this.action.doAction(next, { onClose: () => { if (this.active) this.load(); } });
        } catch (error) {
            if (this.active) this.notification.add(error.data?.message || "无法打开报价。", { type: "warning" });
        } finally {
            this.state.opening = false;
        }
    }

    newQuote() {
        return this.enter("action_nodo_sales_workbench_link", ["new"]);
    }

    openRow(row) {
        if (row.action === "detail") return this.openDetails(row);
        return this.enter("action_nodo_sales_workbench_open", [[row.id], row.action]);
    }

    async confirmDelete(row) {
        if (!row.can_delete || this.state.opening) return;
        this.state.opening = true;
        try {
            const impact = await this.orm.call("sale.order", "get_nodo_quote_delete_impact", [[row.id]]);
            if (!this.active) return;
            if (impact.blocker) {
                this.dialog.add(AlertDialog, { title: `报价 ${impact.number}`, body: impact.blocker, confirmLabel: "关闭" });
                return;
            }
            const included = impact.items.map(({ label, count }) => `${label} ${count} 项`).join("、");
            this.dialog.add(QuoteDeleteDialog, {
                title: `永久删除报价 ${impact.number}？`,
                body: `客户 ${impact.customer}\n\n将一并删除${included ? `${included}及` : ""}此单专属附件。`,
                confirm: () => this.deleteQuote(row.id, impact),
            });
        } catch (error) {
            if (this.active) this.notification.add(error.data?.message || "无法核对报价的删除范围。", { type: "warning" });
        } finally {
            this.state.opening = false;
        }
    }

    async deleteQuote(id, impact) {
        try {
            await this.orm.call("sale.order", "action_nodo_permanently_delete_quote", [[id], impact.token]);
            if (this.active) {
                this.notification.add(`已永久删除报价 ${impact.number}。`, { type: "success" });
                await this.load();
            }
        } catch (error) {
            if (this.active) this.notification.add(error.data?.message || "报价删除失败，请重新核对。", { type: "warning" });
        }
    }

    openDetails(row) {
        this.dialog.add(CustomerArchiveDocument, {
            record: { resId: row.customer_id, data: { name: row.customer, ref: row.ref }, context: {} },
            document: { id: row.id },
            quote: row,
            onProcess: row.action === "detail" || !row.managed ? undefined : () => this.openRow(row),
            onFollowup: (id) => this.enter("action_nodo_sales_workbench_open", [[id], "followup"]),
        });
    }
}

registry.category("views").add("nodo_quote_management", {
    type: "list",
    Controller: QuoteManagement,
    props: ({ className, state }) => ({ className, state }),
});
