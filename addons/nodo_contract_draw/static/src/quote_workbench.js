import { Component, onMounted, useProps, xml } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";

class ReturnToQuote extends Component {
    static template = xml`<div class="o_view_nocontent">正在返回报价单…</div>`;
    props = useProps({ ...standardActionServiceProps });

    setup() {
        onMounted(() => {
            const previous = window.location.pathname.match(/\/sales\/(?:sale\.order\/)?(\d+)\/quote-workbench\/?$/);
            const orderId = Number(this.props.action.params?.order_id || previous?.[1]);
            window.location.replace(Number.isSafeInteger(orderId) && orderId > 0 ? `/odoo/sales/${orderId}` : "/odoo/sales");
        });
    }
}

registry.category("actions").add("nodo_contract_draw.quote_workbench", ReturnToQuote);
