import { Component, onWillStart, proxy, t, useProps } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { RelationalModel } from "@web/model/relational_model/relational_model";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

const SALE_DATA = "nodo_customer_sales_data";
const METRIC_SORT = new Set([
    "nodo_customer_turnover", "nodo_customer_year_turnover", "nodo_customer_order_count",
    "nodo_customer_signing_rate", "nodo_customer_last_deal",
]);
const LABELS = { total: "累计成交", year: "本年成交", activity: "订单与报价", signing: "签约率" };
const formatters = new Map();

export function formatSalesAmount(value, currency) {
    if (value == null) return "待核对";
    if (!formatters.has(currency)) {
        formatters.set(currency, new Intl.NumberFormat("zh-CN", { style: "currency", currency, currencyDisplay: "narrowSymbol" }));
    }
    return formatters.get(currency).format(value);
}

function formatSigningRate(value, source) {
    if (source.signing_unavailable) return "待核对";
    return source.issued ? `${Number(value.toFixed(1))}%` : "—";
}

export class CustomerDirectoryModel extends RelationalModel {
    async _loadUngroupedList(config, cache) {
        if (!(SALE_DATA in config.activeFields)) {
            config.orderBy = config.orderBy.filter((column) => !METRIC_SORT.has(column.name));
        }
        const result = await super._loadUngroupedList(config, cache);
        config.nodoCustomerTotals = result.nodo_customer_totals;
        return result;
    }

    async _loadGroupedList(config, cache) {
        config.orderBy = config.orderBy.filter((column) => !METRIC_SORT.has(column.name));
        const [data, summary] = await Promise.all([
            super._loadGroupedList(config, cache),
            this.orm.webSearchRead(config.resModel, config.domain, {
                specification: SALE_DATA in config.activeFields ? { [SALE_DATA]: {} } : {},
                limit: 1, context: config.context,
            }),
        ]);
        config.nodoCustomerTotals = summary.nodo_customer_totals;
        return data;
    }
}

export class CustomerSalesDialog extends Component {
    static template = "nodo_contract.CustomerSalesDialog";
    static components = { Dialog };
    props = useProps({ ids: t.array(), metric: t.string(), context: t.object(), domain: t.any().optional(), close: t.function() });
    formatSalesAmount = formatSalesAmount;
    formatSigningRate = formatSigningRate;

    setup() {
        const orm = useService("orm");
        this.state = proxy({ tab: this.props.metric === "signing" ? "quotes" : "orders" });
        onWillStart(async () => {
            const { ids, domain, metric, context } = this.props;
            const args = domain === undefined ? [ids, metric] : [ids, metric, domain];
            this.detail = await orm.call("res.partner", "get_nodo_customer_sales_detail", args, { context });
        });
    }

    get title() {
        return `${LABELS[this.props.metric]}明细`;
    }

    get rows() {
        return this.detail[this.state.tab];
    }

    selectTab(tab) {
        this.state.tab = tab;
    }
}

class CustomerMetric extends Component {
    static template = "nodo_contract.CustomerMetric";
    props = useProps({ ...standardFieldProps, metric: t.string() });

    setup() {
        this.dialogService = useService("dialog");
    }

    get source() {
        return this.props.record.data[SALE_DATA];
    }

    get label() {
        const { record, name, metric } = this.props;
        const value = record.data[name];
        if (metric === "activity") return `${value} 单 / ${record.data.nodo_customer_quote_count} 份`;
        if (metric === "signing") return formatSigningRate(value, this.source);
        return formatSalesAmount(value, this.source.currency);
    }

    get note() {
        const { metric } = this.props;
        if ((metric === "total" && this.source.pending_rates) || (metric === "year" && this.source.year_pending_rates)) {
            return "部分待核对";
        }
        if (metric === "signing" && this.source.issued) {
            return this.source.signing_unavailable
                ? `${this.source.signing_unavailable} 份合同待核对`
                : `${this.source.signed} / ${this.source.issued} 份已签`;
        }
        return "";
    }

    open() {
        const { record, metric } = this.props;
        this.dialogService.add(CustomerSalesDialog, { ids: [record.resId], metric, context: record.context });
    }
}

class CustomerLastDeal extends Component {
    static template = "nodo_contract.CustomerLastDeal";
    props = useProps(standardFieldProps);

    get source() {
        return this.props.record.data[SALE_DATA];
    }

    get day() {
        const value = this.props.record.data[this.props.name];
        return value ? value.toFormat("yyyy-MM-dd") : "";
    }
}

registry.category("fields").add("nodo_customer_metric", {
    component: CustomerMetric, supportedTypes: ["float", "integer"],
    extractProps: ({ options }) => ({ metric: options.metric }),
});
registry.category("fields").add("nodo_customer_last_deal", {
    component: CustomerLastDeal, supportedTypes: ["date"],
});
