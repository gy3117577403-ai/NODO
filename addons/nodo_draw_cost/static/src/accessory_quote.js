import {Component, onMounted, signal, t, useOnChange, useProps} from "@odoo/owl";
import {Dialog} from "@web/core/dialog/dialog";
import {useOwnedDialogs, useService} from "@web/core/utils/hooks";
import {AccessoryMesh} from "@nodo_draw/accessory_library";
import {unitPrice, useLiveSheetPrices} from "./live_sheet_prices";

const designModel = "nodo.draw.design";
const optionKey = item => JSON.stringify([item.code, item.specification.toLowerCase()]);
const validQuantity = (number, unit) => Number.isFinite(number) && number > 0 && number <= 10000 &&
    (unit === "metre" ? Number(number.toFixed(3)) === number : Number.isInteger(number));

class AccessoryQuotePicker extends Component {
    static template = "nodo_draw_cost.AccessoryQuotePicker";
    static components = {Dialog, AccessoryMesh};
    props = useProps({catalog:t.function(), row:t.any(), add:t.function(), close:t.function()});
    query = signal("");
    selectedKey = signal(null);
    quantity = signal(1);
    sourceIndex = signal(null);
    unit = signal("piece");
    specification = signal("");
    showModel = signal(false);
    error = signal("");
    search = signal.ref();
    optionKey = optionKey;
    unitPrice = unitPrice;

    setup() {
        const row = this.props.row;
        this.sourceIndex.set(row?.source_index ?? null);
        this.quantity.set(row?.quantity ?? 1);
        if (row?.specification) {
            const initial = this.props.catalog()?.offers.find(item => optionKey(item) === optionKey(row));
            if (initial) this.select(initial);
        }
        onMounted(() => this.search()?.focus());
    }

    offers() {
        const tokens = this.query().trim().toLowerCase().split(/\s+/);
        return (this.props.catalog()?.offers ?? []).filter(item => {
            const text = [item.name, item.code, item.specification].join(" ").toLowerCase();
            return tokens.every(token => text.includes(token));
        });
    }

    selected() {
        return this.props.catalog()?.offers.find(item => optionKey(item) === this.selectedKey());
    }

    sourceOptions() {
        const data = this.props.catalog();
        const used = new Set(data?.rows.filter(row => row.specification).map(row => row.source_index));
        return data?.sources.filter(row => !used.has(row.source_index)) ?? [];
    }

    selectSource(value) {
        const index = value === "" ? null : Number(value);
        this.sourceIndex.set(index);
        this.quantity.set(this.props.catalog()?.sources.find(row => row.source_index === index)?.quantity ?? 1);
        this.error.set("");
    }

    select(item) {
        this.selectedKey.set(optionKey(item));
        this.unit.set(item.unit);
        this.specification.set(item.specification);
        this.showModel.set(false);
        this.error.set("");
    }

    submit() {
        const item = this.selected();
        const specification = this.specification().trim().replace(/\s+/g, " ");
        const index = this.sourceIndex();
        if (!item || !specification || !validQuantity(this.quantity(), this.unit())) {
            this.error.set("请填写采购规格和有效的每台用量。");
            return;
        }
        if (index !== null && this.unit() !== "piece") {
            this.error.set("交接清单以件交接，请核对采购单位后再关联。");
            return;
        }
        const issue = this.props.add({model_id:item.model_id, code:item.code, specification,
            unit:this.unit(), quantity:this.quantity(), source_index:index});
        if (issue) this.error.set(issue);
        else this.props.close();
    }
}

class AccessoryQuotePreview extends Component {
    static template = "nodo_draw_cost.AccessoryQuotePreview";
    static components = {Dialog, AccessoryMesh};
    props = useProps({row:t.object(), close:t.function()});
}

export class AccessoryQuote extends Component {
    static template = "nodo_draw_cost.AccessoryQuote";
    props = useProps({designId:t.number(), edit:t.number(), active:t.boolean(), visible:t.boolean(),
        dirty:t.boolean(), onCosts:t.function(), onSaved:t.function(), onAssembly:t.function()});
    draft = signal(null);
    saving = signal(false);
    reload = signal(0);
    message = signal("");
    notice = signal("");
    unitPrice = unitPrice;

    setup() {
        this.orm = useService("orm");
        this.addDialog = useOwnedDialogs();
        this.costs = useLiveSheetPrices(() => {
            if (!this.props.active) return null;
            this.reload();
            return {designId:this.props.designId, edit:this.props.edit, draft:this.draft()};
        }, (orm, key) => orm.call(designModel, "accessory_quote", [[key.designId], key.draft]),
        "nodo.cost/accessory_prices_changed", true);
        const mounted = signal(false);
        onMounted(() => mounted.set(true));
        useOnChange(() => mounted() ? [this.props.designId, this.props.edit, this.current(), this.problem(),
            this.draft() !== null || this.saving()] : [],
        (...args) => { if (args.length) this.props.onCosts(...args); });
    }

    sameDesign(key) { return key?.designId === this.props.designId && key.edit === this.props.edit; }

    data() {
        const {key, value} = this.costs();
        return this.sameDesign(key) && value?.edit === this.props.edit ? value : null;
    }

    current() {
        const {key, error, loading} = this.costs();
        return !loading && !error && key?.draft === this.draft() ? this.data() : null;
    }

    problem() {
        const {key, error, failedKey, value} = this.costs();
        if (this.sameDesign(failedKey) && failedKey.draft === this.draft()) return error;
        if (this.sameDesign(key) && value?.edit !== this.props.edit) return "柜体版本已变化，请重新打开后核对。";
        return "";
    }

    choices() { return this.draft() ?? this.data()?.saved ?? []; }

    sameRow(item, row) {
        return row.source_index !== null ? item.source_index === row.source_index :
            item.source_index === null && optionKey(item) === optionKey(row);
    }

    change(picks) {
        this.message.set("");
        this.notice.set("");
        this.draft.set(picks);
    }

    openPicker(row = null) {
        if (!this.current() || this.saving()) return;
        this.addDialog(AccessoryQuotePicker, {
            catalog:() => this.data(), row,
            add:item => {
                const picks = this.choices();
                const replacement = row ? picks.findIndex(pick => this.sameRow(pick, row)) : -1;
                const others = picks.filter((pick, index) => index !== replacement);
                if (others.length >= 100) return "每台柜体最多保存 100 条附件。";
                if (others.some(pick => this.sameRow(pick, item))) return "该采购规格已加入，请核对原行用量。";
                if (item.source_index === null && this.data()?.sources.some(source => source.model_code === item.code)) {
                    return "交接清单已包含此型号，请选择对应交接行。";
                }
                this.change(replacement < 0 ? [...picks, item] : picks.map((pick, index) => index === replacement ? item : pick));
                return "";
            },
        });
    }

    setQuantity(row, input) {
        const quantity = input.valueAsNumber;
        if (!validQuantity(quantity, row.unit)) {
            input.value = row.quantity;
            this.notice.set("按件、套填写正整数，按米最多保留三位小数。");
            return;
        }
        if (quantity !== row.quantity) {
            this.change(this.choices().map(item => this.sameRow(item, row) ? {...item, quantity} : item));
        }
    }

    remove(row) { this.change(this.choices().filter(item => !this.sameRow(item, row))); }
    preview(row) { this.addDialog(AccessoryQuotePreview, {row}); }

    discard() {
        this.draft.set(null);
        this.notice.set("");
        this.message.set("");
        this.reload.set(this.reload() + 1);
    }

    async save() {
        if (this.draft() === null || !this.current() || this.props.dirty || this.saving()) return;
        this.saving.set(true);
        this.notice.set("");
        try {
            await this.orm.call(designModel, "save_accessory_quote", [[this.props.designId], this.props.edit, this.draft()]);
            this.draft.set(null);
            this.reload.set(this.reload() + 1);
            this.message.set("附件选配已保存并同步到装配");
            await this.props.onSaved(this.props.designId);
        } catch (error) {
            this.notice.set(error.data?.message || error.message);
        } finally {
            this.saving.set(false);
        }
    }
}
