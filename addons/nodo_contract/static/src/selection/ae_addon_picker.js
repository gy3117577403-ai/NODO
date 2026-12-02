import { Component, proxy, signal, t, useEffect, useProps } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";

export class AeAddonPicker extends Component {
    static template = "nodo_contract.AeAddonPicker";
    static components = { Dialog };
    props = useProps({
        title: t.string(), items: t.array(t.object()), apply: t.function(), close: t.function(), initial: t.object().optional(),
    });
    resultList = signal.ref();
    previewClose = signal.ref();

    setup() {
        this.state = proxy({
            search: "", category: "", selected: null, quantity: 1, saving: false, error: "",
            compact: false, previewId: null, thumbnailErrors: {},
        });
        if (this.props.initial) this.select(this.props.initial);
        useEffect(() => this.previewClose()?.focus({ preventScroll: true }));
    }

    get categories() {
        return [...new Set(this.props.items.map((item) => item.category))].sort((a, b) => a.localeCompare(b, "zh-CN"));
    }

    get previewComponent() {
        return registry.category("nodoSelectionPreview").get("model", null);
    }

    get items() {
        const query = this.state.search.trim().toLocaleLowerCase();
        return this.props.items.filter((item) => (!this.state.category || item.category === this.state.category) &&
            [item.name, item.code, item.specification].some((text) => text?.toLocaleLowerCase().includes(query)));
    }

    setFilter(key, value) {
        this.state[key] = value;
        this.closePreview(false);
        this.resultList()?.scrollTo({ top: 0 });
    }

    select(item) {
        if (this.state.selected?.id === item.id) return;
        this.state.selected = item;
        this.state.quantity = item.selectedQuantity ?? 1;
        this.state.error = "";
    }

    openPreview(item, event) {
        if (!item) return;
        if (event) {
            if (this.state.previewId === item.id) return this.closePreview();
            this.previewAnchor = event.currentTarget;
        }
        this.state.previewId = item.id;
    }

    closePreview(restoreFocus = true) {
        this.state.previewId = null;
        if (restoreFocus && this.previewAnchor?.isConnected) {
            this.previewAnchor.focus({ preventScroll: true });
        }
        this.previewAnchor = null;
    }

    onPreviewKeydown(event) {
        if (event.key === "Escape") {
            event.preventDefault();
            event.stopPropagation();
            this.closePreview();
        }
    }

    async add(event) {
        event.preventDefault();
        const { selected, saving } = this.state;
        if (!selected || saving) return;
        const quantity = Number(this.state.quantity);
        const precision = selected.measure === "metre" ? 3 : 0;
        if (!(quantity > 0 && quantity <= 10000 && Number(quantity.toFixed(precision)) === quantity)) {
            this.state.error = precision ? "请输入有效的每台用量，最多三位小数。" : "每台用量须为正整数。";
            return;
        }
        this.state.saving = true;
        this.state.error = "";
        try {
            await this.props.apply(selected, quantity);
            this.props.close();
        } catch (error) {
            this.state.error = error.data?.message || error.message || "选配保存失败，请重试。";
        } finally {
            this.state.saving = false;
        }
    }
}
