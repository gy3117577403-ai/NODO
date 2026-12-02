import { Component, onWillUnmount, signal, t, useOnChange, useProps } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { amount, COST_LABELS, QuoteSummary } from "./quote_summary";

const displayRecorded = value => typeof value === "string" ? value : amount(value);

class RecordedQuoteCost extends Component {
    static template = "nodo_contract_draw.RecordedQuoteCost";
    static components = { Dialog };
    props = useProps({ item: t.object(), version: t.string(), close: t.function() });
    display = displayRecorded;
}

class SaleQuoteCost extends Component {
    static template = "nodo_contract_draw.SaleQuoteCost";
    static components = { QuoteSummary };
    props = useProps({ record: t.object(), readonly: t.boolean() });
    data = signal(null);
    error = signal("");
    rowId = signal(null);
    orderView = signal(false);
    ticket = 0;
    amount = amount;
    display = displayRecorded;
    costItems = Object.entries(COST_LABELS);

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        const record = this.props.record;
        useOnChange(() => [record.resId, record.data.nodo_quote_stage, record.data.nodo_version_number], () => this.load());
        onWillUnmount(() => { this.ticket++; });
    }

    async load() {
        const ticket = ++this.ticket;
        this.error.set("");
        this.data.set(null);
        const id = this.props.record.resId;
        if (!id) return;
        try {
            const data = await this.orm.call("sale.order", "get_nodo_sales_quote_cost_lines", [[id]]);
            if (ticket !== this.ticket) return;
            if (!data.rows.some(row => row.id === this.rowId())) this.rowId.set(data.rows[0]?.id ?? null);
            if (data.rows.length < 2) this.orderView.set(false);
            this.data.set(data);
        } catch (error) {
            if (ticket === this.ticket) this.error.set(error.data?.message || error.message);
        }
    }

    get row() { return this.data()?.rows.find(row => row.id === this.rowId()); }

    openRecordedCost(item) {
        this.dialog.add(RecordedQuoteCost, { item, version: this.data().formal?.version || "" });
    }
}

registry.category("view_widgets").add("nodo_sale_quote_cost", { component: SaleQuoteCost });
