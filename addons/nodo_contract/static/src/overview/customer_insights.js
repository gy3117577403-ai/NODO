import { Component, onWillDestroy, proxy, t, useOnChange, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { formatSalesAmount } from "../customer/customer_sales";
import { openCustomerBusinessDocument, OverviewEvidence } from "./overview";

const AXES = [
    { key: "quote", label: "首发报价", unit: "份" },
    { key: "sign", label: "新签合同", unit: "份" },
    { key: "order", label: "确认订单含税额", unit: "元" },
];
const viewProps = { record: t.object(), readonly: t.boolean() };
const amount = (value) => formatSalesAmount(value, "CNY");

class CustomerInsights extends Component {
    static template = "nodo_contract.CustomerInsights";
    props = useProps({ ...viewProps, compact: t.boolean() });
    axes = AXES;

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        this.action = useService("action");
        this.state = proxy({ year: 0, chart: true, axis: "quote", month: "", data: null, loading: true, error: "" });
        this.ticket = 0;
        useOnChange(() => [this.props.record.resId, this.state.year], (id, year) => this.load(id, year));
        onWillDestroy(() => { this.ticket++; });
    }

    async load(id = this.props.record.resId, year = this.state.year) {
        if (!id) return;
        const current = ++this.ticket;
        Object.assign(this.state, { loading: true, error: "", data: null });
        try {
            const data = await this.orm.call("res.partner", "get_nodo_customer_insights",
                [[id], year, this.props.compact], { context: this.props.record.context });
            if (current === this.ticket) this.state.data = data;
        } catch (error) {
            if (current === this.ticket) this.state.error = error.data?.message || "经营数据暂时无法读取。";
        } finally {
            if (current === this.ticket) this.state.loading = false;
        }
    }

    get data() { return this.state.data; }
    get axis() { return AXES.find((axis) => axis.key === this.state.axis); }
    get months() { return this.data?.months || []; }
    get selected() {
        const available = this.months.filter((month) => !month.future);
        return available.find((month) => month.month === this.state.month)
            || available.findLast((month) => month.facts[this.axis.key].length) || available.at(-1);
    }
    get maximum() {
        const key = this.axis.key;
        return Math.max(1, ...this.months.flatMap((m) => [m.current?.[key] || 0, m.previous?.[key] || 0]));
    }
    get peak() {
        const highest = Math.max(0, ...this.months.map((month) => month.current?.quote || 0));
        return highest ? this.months.filter((month) => month.current?.quote === highest).map((m) => m.month).join("、") : "";
    }
    get compactVisible() {
        return this.data && (this.data.products.length || this.data.latest_signature || this.data.opportunity);
    }
    value(value, unit) {
        if (value == null) return "待核对";
        if (unit === "元") return amount(value);
        if (unit === "%") return value.toFixed(1) + "%";
        return value.toLocaleString("zh-CN") + " " + unit;
    }
    chartLabel(month) {
        if (month.future) return month.month + " 尚未开始";
        const key = this.axis.key;
        return [month.month, this.axis.label, this.value(month.current[key], this.axis.unit),
            "去年同期 " + this.value(month.previous[key], this.axis.unit)].join(" · ");
    }
    monthLabel(month) { return Number(month.month.slice(5)) + "月"; }
    barHeight(value) { return 100 * (value || 0) / this.maximum + "%"; }
    selectYear(year) { Object.assign(this.state, { year: Number(year), month: "" }); }
    selectAxis(axis) { Object.assign(this.state, { axis, month: "" }); }
    openDoc(doc, initialView = {}) {
        openCustomerBusinessDocument(this, doc, initialView, this.props.record.context, () => this.load());
    }
    openSignature(signature) {
        return this.openDoc(signature.doc, { agreement: signature.id });
    }
    showMetric(metric) {
        this.dialog.add(OverviewEvidence, {
            title: metric.label, caption: metric.caption, facts: metric.facts, openDoc: (doc) => this.openDoc(doc),
        });
    }
}

class QuoteCustomerReference extends Component {
    static template = "nodo_contract.QuoteCustomerReference";
    props = useProps(viewProps);
    amount = formatSalesAmount;

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        this.action = useService("action");
        this.state = proxy({ data: null, loading: false, error: "" });
        this.ticket = 0;
        useOnChange(() => [this.customerId, this.companyId], (customer, company) => this.load(customer, company));
        onWillDestroy(() => { this.ticket++; });
    }

    get customerId() { return this.props.record.data.nodo_customer_entity_id?.id || this.props.record.data.partner_id?.id; }
    get companyId() { return this.props.record.data.company_id?.id || user.activeCompany?.id; }
    get terms() { return this.props.record.data.payment_term_id?.display_name || this.state.data?.payment_terms || ""; }

    async load(customer = this.customerId, company = this.companyId) {
        const current = ++this.ticket;
        Object.assign(this.state, { loading: Boolean(customer && company), error: "", data: null });
        if (!customer || !company) return;
        try {
            const data = await this.orm.call("res.partner", "get_nodo_customer_quote_reference", [[customer], company]);
            if (current === this.ticket) this.state.data = data;
        } catch (error) {
            if (current === this.ticket) this.state.error = error.data?.message || "历史参考暂时无法读取。";
        } finally {
            if (current === this.ticket) this.state.loading = false;
        }
    }
    openOrder(order) {
        openCustomerBusinessDocument(this, order, {}, { allowed_company_ids: [this.companyId] });
    }
}

registry.category("view_widgets").add("nodo_customer_insights", {
    component: CustomerInsights, extractProps: ({ options }) => ({ compact: Boolean(options.compact) }),
});
registry.category("view_widgets").add("nodo_quote_customer_reference", { component: QuoteCustomerReference });
