import { Component, proxy, useProps } from "@odoo/owl";
import { formatDateTime } from "@web/core/l10n/dates";
import { usePopover } from "@web/core/popover/popover_hook";
import { registry } from "@web/core/registry";
import { Many2OneField, buildM2OFieldDescription } from "@web/views/fields/many2one/many2one_field";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { ListController } from "@web/views/list/list_controller";
import { listView } from "@web/views/list/list_view";
import { CUSTOMER_QUICK_FILTERS, CUSTOMER_STATUS_FILTERS, CustomerDirectorySearchModel, CustomerMoreFilters } from "./customer_filters";
import { CustomerDirectoryModel, CustomerSalesDialog, formatSalesAmount } from "./customer_sales";

const fields = registry.category("fields");

class CustomerDirectory extends ListController {
    static template = "nodo_contract.CustomerDirectory";
    formatSalesAmount = formatSalesAmount;

    setup() {
        super.setup();
        this.directoryState = proxy({ moreOpen: false });
        this.moreFilters = usePopover(CustomerMoreFilters, {
            position: "bottom-start", role: "dialog", popoverClass: "o_nodo_customer_filters_popover",
            onClose: () => { this.directoryState.moreOpen = false; },
        });
    }

    get actionMenuItems() {
        const items = super.actionMenuItems;
        if (this.props.context.nodo_customer_sales_report) {
            return { action: items.action.filter((item) => item.key === "export"), print: [] };
        }
        return items;
    }

    get salesTotals() {
        return this.model.root.config.nodoCustomerTotals;
    }

    openFilteredSales(metric) {
        const { domain, context } = this.model.root.config;
        this.dialogService.add(CustomerSalesDialog, { ids: [], metric, domain, context });
    }

    get quickFilters() {
        return this.env.searchModel.directoryItems(CUSTOMER_QUICK_FILTERS);
    }

    get statusFilters() {
        const filters = this.env.searchModel.directoryItems(CUSTOMER_STATUS_FILTERS);
        return [{ name: "all", description: "全部", isActive: !filters.some((item) => item.isActive) }, ...filters];
    }

    selectAllCustomerStatuses() {
        const active = this.statusFilters.find((item) => item.id && item.isActive);
        if (active) this.env.searchModel.deactivateGroup(active.groupId);
    }

    toggleMoreCustomerFilters(event) {
        if (this.moreFilters.isOpen) {
            this.moreFilters.close();
        } else {
            this.moreFilters.open(event.currentTarget, { search: this.env.searchModel, close: this.moreFilters.close });
            this.directoryState.moreOpen = true;
        }
    }

    toggleCustomerFilter(id) {
        this.env.searchModel.toggleSearchItem(id);
    }
}

registry.category("views").add("nodo_customer_directory", {
    ...listView,
    Controller: CustomerDirectory,
    Model: CustomerDirectoryModel,
    SearchModel: CustomerDirectorySearchModel,
    buttonTemplate: "nodo_contract.CustomerDirectoryButtons",
});

class QuoteCustomer extends Many2OneField {
    static template = "nodo_contract.QuoteCustomer";

    get m2oProps() {
        return { ...super.m2oProps, searchMoreLabel: "选择客户…" };
    }

    get customerUrl() {
        const { nodo_customer_entity_id } = this.props.record.data;
        const id = nodo_customer_entity_id?.id || this.props.record.data[this.props.name]?.id;
        return id ? "/odoo/customer-management/" + id : "";
    }
}

fields.add("nodo_quote_customer", buildM2OFieldDescription(QuoteCustomer));

class CustomerIdentity extends Component {
    static template = "nodo_contract.CustomerIdentity";
    props = useProps(standardFieldProps);

    get data() {
        return this.props.record.data;
    }

    get detail() {
        const { ref, nodo_customer_alias, city, state_id } = this.data;
        const identifier = ref || (this.props.record.resId ? `档案 ${this.props.record.resId}` : "");
        return [identifier, nodo_customer_alias, city || state_id?.display_name].filter(Boolean).join(" · ");
    }

    get cooperationLabel() {
        return { following: "跟进中", cooperating: "合作中" }[this.data.nodo_customer_status];
    }
}

class CustomerContact extends Component {
    static template = "nodo_contract.CustomerContact";
    props = useProps(standardFieldProps);

    get data() {
        return this.props.record.data;
    }
}

class CustomerFollowup extends Component {
    static template = "nodo_contract.CustomerFollowup";
    props = useProps(standardFieldProps);

    get value() {
        return this.props.record.data[this.props.name];
    }

    get label() {
        return this.value ? formatDateTime(this.value, { format: "yyyy-MM-dd HH:mm" }) : "";
    }

    get overdue() {
        return this.value && this.value.toMillis() < Date.now();
    }

    get orderUrl() {
        const id = this.props.record.data.nodo_customer_next_order_id?.id;
        return id ? "/odoo/sales/" + id : "";
    }
}

class CustomerOrderLink extends Component {
    static template = "nodo_contract.CustomerOrderLink";
    props = useProps(standardFieldProps);

    get order() {
        return this.props.record.data[this.props.name];
    }

    get orderUrl() {
        return this.order?.id ? "/odoo/sales/" + this.order.id : "";
    }
}

fields.add("nodo_customer_identity", { component: CustomerIdentity, supportedTypes: ["char"] });
fields.add("nodo_customer_contact", { component: CustomerContact, supportedTypes: ["many2one"] });
fields.add("nodo_customer_followup", { component: CustomerFollowup, supportedTypes: ["datetime"] });
fields.add("nodo_customer_order_link", { component: CustomerOrderLink, supportedTypes: ["many2one"] });
