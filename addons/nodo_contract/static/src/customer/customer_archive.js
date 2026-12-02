import { Component, proxy, signal, t, useOnChange, useProps, useSubEnv } from "@odoo/owl";
import { KeepLast } from "@web/core/utils/concurrency";
import { deserializeDateTime } from "@web/core/l10n/dates";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { FormCompiler } from "@web/views/form/form_compiler";
import { FormController } from "@web/views/form/form_controller";
import { formView } from "@web/views/form/form_view";
import { toStringExpression } from "@web/views/utils";
import { formatSalesAmount } from "./customer_sales";
import { CustomerArchiveDocument, formatActivityTime, orderUrl } from "./customer_archive_history";

const widgetProps = { record: t.object(), readonly: t.boolean() };

class CustomerArchiveController extends FormController {
    setup() {
        super.setup();
        const navigation = proxy({
            page: null, jumpToBusiness: false, kind: "",
            restorePage: this.props.state?.resId === this.props.resId,
        });
        const onPageChange = this.onNotebookPageChange;
        this.onNotebookPageChange = (notebookId, page) => {
            onPageChange(notebookId, page);
            navigation.page = page;
            navigation.jumpToBusiness = false;
        };
        useSubEnv({
            nodoArchive: {
                navigation,
                switchToBusiness: (kind = "") => {
                    navigation.kind = kind;
                    navigation.jumpToBusiness = true;
                },
                canEdit: this.canEdit && !this.props.readonly,
                edit: () => this.model.root.switchMode("edit"),
                backToCustomers: () => this.env.config.breadcrumbs.length > 1
                    ? this.env.config.historyBack()
                    : this.actionService.doAction("nodo_contract.action_nodo_customer_management"),
            },
        });
    }

    get modelParams() {
        const params = super.modelParams;
        if (this.props.resId) params.config.mode = "readonly";
        return params;
    }

    async save(params) {
        const saved = await super.save(params);
        if (saved && !this.env.inDialog) await this.model.root.switchMode("readonly");
        return saved;
    }

    async discard() {
        const existing = !this.model.root.isNew;
        await super.discard();
        if (existing && !this.env.inDialog) await this.model.root.switchMode("readonly");
    }
}

class CustomerArchiveCompiler extends FormCompiler {
    compileNotebook(el, params) {
        const isArchive = el.classList.contains("o_nodo_archive_tabs");
        const notebook = super.compileNotebook(el, params);
        if (isArchive) {
            // Keep the normal notebook's tab state and activate its business tab from the overview.
            const businessPage = Array.from(notebook.children).find((slot) =>
                slot.getAttribute("name") === toStringExpression("customer_business"));
            const navigation = "__comp__.env.nodoArchive.navigation";
            const defaultPage = notebook.getAttribute("defaultPage");
            notebook.setAttribute("defaultPage", `${navigation}.jumpToBusiness ? ${
                toStringExpression(businessPage.getAttribute("t-set-slot"))
            } : (${navigation}.page || (${navigation}.restorePage ? (${defaultPage}) : undefined))`);
        }
        return notebook;
    }
}

class CustomerArchiveIdentity extends Component {
    static template = "nodo_contract.CustomerArchiveIdentity";
    props = useProps(widgetProps);

    get data() {
        return this.props.record.data;
    }

    get identity() {
        const { ref, state_id, city, user_id } = this.data;
        const region = [state_id?.display_name, city].filter(Boolean).join(" ");
        return [ref || `档案 ${this.props.record.resId}`, region, user_id?.display_name].filter(Boolean).join(" · ");
    }
}

class CustomerArchiveActions extends Component {
    static template = "nodo_contract.CustomerArchiveActions";
    props = useProps(widgetProps);
}

const documentTypes = [
    { id: "", label: "全部" }, { id: "quote", label: "报价" }, { id: "contract", label: "合同" },
    { id: "order", label: "订单" },
];

class CustomerArchivePanel extends Component {
    static template = "nodo_contract.CustomerArchivePanel";
    props = useProps({ ...widgetProps, business: t.boolean() });
    formatSalesAmount = formatSalesAmount;
    formatActivityTime = formatActivityTime;
    orderUrl = orderUrl;

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        this.action = useService("action");
        this.request = new KeepLast();
        const kind = this.props.business ? this.env.nodoArchive.navigation.kind : "";
        this.state = proxy({ kind, data: null, loading: true, error: false, offset: 0 });
        this.filters = { keyword: signal(""), status: signal(""), start: signal(""), end: signal("") };
        this.appliedFilters = {};
        useOnChange(() => [this.props.record.resId, this.props.record.isInEdition], () => {
            this.state.data = null;
            this.load();
        });
    }

    get types() {
        return this.state.kind === "followup" ? [...documentTypes, { id: "followup", label: "待跟进报价" }] : documentTypes;
    }

    get data() {
        return this.props.record.data;
    }

    get followupTone() {
        const at = this.state.data?.followup?.next_at;
        if (!at) return { label: "未安排", style: "neutral" };
        const date = deserializeDateTime(at);
        if (date.toMillis() < Date.now()) return { label: "已逾期", style: "overdue" };
        return date.toISODate() === date.constructor.now().toISODate()
            ? { label: "今天到期", style: "pending" } : { label: "已安排", style: "positive" };
    }

    async load() {
        const { record, business } = this.props;
        if (!record.resId || record.isInEdition) return;
        this.state.loading = true;
        this.state.error = false;
        const args = [[record.resId]];
        if (business) args.push({ ...this.appliedFilters, kind: this.state.kind }, this.state.offset);
        try {
            this.state.data = await this.request.add(this.orm.call("res.partner", "get_nodo_customer_archive", args,
                { context: record.context }));
        } catch {
            this.state.error = true;
        } finally {
            this.state.loading = false;
        }
    }

    apply() {
        this.appliedFilters = Object.fromEntries(Object.entries(this.filters).map(([key, value]) => [key, value()]));
        this.state.offset = 0;
        return this.load();
    }

    reset() {
        for (const filter of Object.values(this.filters)) filter.set("");
        return this.apply();
    }

    filterType(kind) {
        this.state.kind = kind;
        this.env.nodoArchive.navigation.kind = kind;
        this.state.offset = 0;
        return this.load();
    }

    paginate(pages) {
        this.state.offset += pages * this.state.data.page_size;
        return this.load();
    }

    showBusiness() {
        this.env.nodoArchive.switchToBusiness();
    }

    registerFollowup() {
        this.env.nodoArchive.switchToBusiness("followup");
    }

    showDocument(document) {
        this.dialog.add(CustomerArchiveDocument, { record: this.props.record, document,
            onFollowup: (id) => this.openFollowup(id) });
    }

    async openFollowup(id) {
        const { record } = this.props;
        const action = await this.orm.call("sale.order", "action_nodo_open_followup", [[id]], { context: record.context });
        return this.action.doAction(action, { onClose: () => this.load() });
    }
}

registry.category("views").add("nodo_customer_archive", {
    ...formView, Controller: CustomerArchiveController, Compiler: CustomerArchiveCompiler,
});
const widgets = registry.category("view_widgets");
widgets.add("nodo_customer_archive_identity", { component: CustomerArchiveIdentity });
widgets.add("nodo_customer_archive_actions", { component: CustomerArchiveActions });
widgets.add("nodo_customer_archive_panel", {
    component: CustomerArchivePanel, extractProps: ({ options }) => ({ business: Boolean(options.business) }),
});
