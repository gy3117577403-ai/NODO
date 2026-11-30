import {Component, signal, t, useProps} from "@odoo/owl";
import {Dialog} from "@web/core/dialog/dialog";
import {useService} from "@web/core/utils/hooks";
import {unitPrice} from "./live_sheet_prices";

const units = [["piece","件"], ["set","套"], ["metre","米"]];
const unitLabel = unit => units.find(([key]) => key === unit)?.[1] || "—";

export const modelVersion = model => model.code + " · V" + String(model.version).padStart(2, "0");

export function modelPriceLabel(model) {
    if (model.price_conflict) return "编码需核对";
    if (model.rate?.active === false) return "价格已归档";
    const rate = model.rate;
    return rate?.price ? unitPrice(rate.price) + " 元 / " + unitLabel(rate.unit) : "待补价";
}

export class AuxiliaryModelPriceDialog extends Component {
    static template = "nodo_draw_cost.AuxiliaryModelPriceDialog";
    static components = {Dialog};
    props = useProps({model:t.object(), onSaved:t.function(), close:t.function()});
    form = signal({});
    saving = signal(false);
    error = signal("");
    units = units;
    unitLabel = unitLabel;
    version = modelVersion;
    priceLabel = modelPriceLabel;

    setup() {
        this.orm = useService("orm");
        const rate = this.props.model.rate;
        this.form.set({unit:rate?.unit || "", amount:rate?.price ? String(rate.price) : "",
            basis:rate?.basis || "reference", note:rate?.note || ""});
    }

    updateField(event) {
        this.form.set({...this.form(), [event.target.name]:event.target.value});
    }

    get saveDisabled() { return !this.form().unit || this.saving(); }

    writePrice(model, data) {
        return this.orm.call("nodo.cost.auxiliary.price", "save_auxiliary_model_price",
            [model.id, model.rate?.revision ?? null, data]);
    }

    async save() {
        const {unit, amount, basis, note} = this.form();
        if (this.saveDisabled) return;
        const price = amount.trim() ? Number(amount) : 0;
        if (!Number.isFinite(price) || price < 0) {
            this.error.set("请填写有效的非负单价。");
            return;
        }
        const model = this.props.model;
        this.saving.set(true);
        this.error.set("");
        let id;
        try {
            id = await this.writePrice(model, {unit, price, basis, note});
        } catch (error) {
            this.error.set(error.data?.message || "单价保存失败，请重试。");
            this.saving.set(false);
            return;
        }
        this.props.close();
        await this.props.onSaved(model.code, id);
    }
}
