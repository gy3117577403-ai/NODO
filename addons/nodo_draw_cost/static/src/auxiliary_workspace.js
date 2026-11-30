import {Component, onWillStart, onWillUnmount, signal, t, useListener, useOnChange, useProps} from "@odoo/owl";
import {ConfirmationDialog} from "@web/core/confirmation_dialog/confirmation_dialog";
import {Dialog} from "@web/core/dialog/dialog";
import {Domain} from "@web/core/domain";
import {deserializeDateTime, formatDateTime} from "@web/core/l10n/dates";
import {registry} from "@web/core/registry";
import {user} from "@web/core/user";
import {useOwnedDialogs, useService} from "@web/core/utils/hooks";
import {listView} from "@web/views/list/list_view";
import {ListRenderer, listRendererProps} from "@web/views/list/list_renderer";
import {FormViewDialog} from "@web/views/view_dialogs/form_view_dialog";
import {AccessoryMesh, accessoryFaceNames, accessoryPreviewExample} from "@nodo_draw/accessory_library";
import {AuxiliaryModelPriceDialog, modelPriceLabel, modelVersion} from "./auxiliary_model_price";
import {unitPrice} from "./live_sheet_prices";

function importTime(value) {
    return value ? formatDateTime(typeof value === "string" ? deserializeDateTime(value) : value,
        {format:"yyyy-LL-dd HH:mm"}) : "—";
}

const modelStatusMessages = {
    unlinked: ["待关联模型", "关联对应的型号和版次后，三维模型会显示在这里。"],
    unmatched: ["暂无三维", "采购档案中的单价可用于核算。"],
    loading: ["正在读取模型", ""],
    no_mesh: ["预览文件待生成", "三维预览文件准备好后即可查看。"],
    retired: ["模型已停用", "可在辅料档案中核对适用的型号版本。"],
    restricted: ["三维预览限技术岗位和管理员", ""],
    other_company: ["请切换到档案所属公司", "三维预览使用当前公司的附件模型。"],
    error: ["模型信息读取失败", "可以重新读取当前版本。"],
};

const roleFilters = [["all", "全部"], ["standard", "标配"], ["nonstandard", "非标配"]];
const roleLabels = {fixed:"固定标配", conditional:"条件标配", nonstandard:"非标配"};
const roleOrder = {fixed:0, conditional:1, nonstandard:2};
const directoryNameOrder = new Intl.Collator("zh-CN", {numeric:true});

class AuxiliaryModelDirectory extends Component {
    static template = "nodo_draw_cost.AuxiliaryModelDirectory";
    static components = {AccessoryMesh, Dialog};
    props = useProps({close:t.function(), models:t.array(t.object()), failed:t.boolean(), editPrice:t.function().optional()});
    selectedId = signal(null);
    version = modelVersion;
    importTime = importTime;
    priceLabel = modelPriceLabel;

    selected() {
        return this.props.models.find(model => model.id === this.selectedId()) ?? this.props.models[0];
    }

    editPrice(model) {
        this.props.close();
        this.props.editPrice(model);
    }
}

class AuxiliaryWorkspace extends Component {
    static template = "nodo_draw_cost.AuxiliaryWorkspace";
    static components = {AccessoryMesh, ListRenderer};
    props = useProps(listRendererProps);
    selection = signal(null);
    roleFilter = signal("all");
    preview = signal(null);
    example = signal(null);
    permissions = signal({});
    catalog = signal({models:[], failed:false});
    materialMenu = signal(null);
    materialBusy = signal(false);
    readRequest = 0;
    exampleRequest = 0;
    catalogRequest = 0;
    materialMenuRequest = 0;
    unitPrice = unitPrice;
    faceNames = accessoryFaceNames;
    roleFilters = roleFilters;
    roleLabels = roleLabels;

    setup() {
        this.orm = useService("orm");
        this.dialog = useOwnedDialogs();
        this.notification = useService("notification");
        useListener(window, "pointerdown", event => {
            if (this.materialMenu() && !event.target.closest?.(".nd-al-material-menu")) this.closeMaterialMenu();
        });
        useListener(window, "keydown", event => {
            if (this.materialMenu() && event.key === "Escape") this.closeMaterialMenu();
        });
        useListener(window, "resize", () => this.closeMaterialMenu());
        onWillStart(async () => {
            const [admin, engineering, costing] = await Promise.all([
                user.hasGroup("base.group_system"),
                user.hasGroup("nodo_base.group_role_engineering"),
                user.hasGroup("nodo_base.group_role_costing"),
            ]);
            this.permissions.set({preview:admin || engineering, edit:admin || costing, manage:admin});
            await this.loadCatalog();
        });
        useOnChange(() => {
            const record = this.record();
            return [record?.resId, record?.data.cad_model_status, record?.data.cad_model_label, this.canPreview];
        }, () => this.readModel());
        onWillUnmount(() => {
            this.readRequest++;
            this.exampleRequest++;
            this.catalogRequest++;
            this.materialMenuRequest++;
        });
    }

    get canPreview() { return this.permissions().preview; }
    get canEdit() { return this.permissions().edit; }
    get canManage() { return this.permissions().manage; }

    record() {
        const row = this.selectedRow(this.directory());
        return row?.model ? null : row?.record;
    }

    modelRows() {
        const models = new Map();
        for (const model of this.catalog().models) {
            if (!models.has(model.code) || model.rate?.model_id === model.id) models.set(model.code, model);
        }
        return Array.from(models.values());
    }

    directory() {
        if (this.props.list.isGrouped) return [];
        const records = new Map(this.props.list.records.map(record => [record.resId, record]));
        const domain = new Domain(this.props.list.domain || []);
        const rows = [];
        for (const model of this.modelRows()) {
            const record = records.get(model.rate?.id);
            if (!record && !this.matchesModel(domain, model)) continue;
            rows.push(this.directoryRow(record ?? this.modelRecord(model), model));
            records.delete(model.rate?.id);
        }
        for (const record of records.values()) rows.push(this.directoryRow(record));
        const filter = this.roleFilter();
        return rows.filter(row => filter === "all" || (filter === "standard" ? row.standard : !row.standard))
            .sort((a, b) => a.category.order - b.category.order || roleOrder[a.role] - roleOrder[b.role]
                || directoryNameOrder.compare(a.name, b.name) || directoryNameOrder.compare(a.reference, b.reference));
    }

    matchesModel(domain, model) {
        const rate = model.rate;
        if (rate?.active === false) return false;
        const fields = {
            id:rate?.id || false, code:model.code, name:model.name, variant:rate?.variant || "common",
            scope:rate?.scope || "any", unit:rate?.unit || false, active:true, selectable:rate?.selectable || false,
            price_per_unit:rate?.price || 0, basis:rate?.basis || false, source_note:rate?.note || false,
            cad_model_label:this.version(model), cad_model_status:rate?.model_status || model.state,
            company_id:rate?.company_id || false,
        };
        try {
            return domain.contains(fields);
        } catch {
            // The list model handles advanced filters on material records.
            return false;
        }
    }

    modelRecord(model) {
        const rate = model.rate;
        if (!rate) return null;
        return {resId:rate.id, resModel:"nodo.cost.auxiliary.price", context:this.props.list.context,
            data:{...rate, price_per_unit:rate.price, source_note:rate.note, cad_model_status:rate.model_status}};
    }

    directoryRow(record, model) {
        const item = record?.data;
        const {category, standard} = model?.directory_info || item.directory_info;
        const reference = model ? this.version(model) : [item.code,
            item.variant === "common" ? "" : this.label("variant", item.variant)].filter(Boolean).join(" · ");
        const price = item?.active === false ? null : item?.price_per_unit || null;
        const priceLabel = model ? modelPriceLabel(model) : item.active === false ? "价格已归档" :
            price ? `${unitPrice(price)} 元 / ${this.label("unit", item.unit)}` : "待补价";
        return {key:model ? `model:${model.code}` : `rate:${record.resId}`, name:model?.name || item.name, reference,
            record, model, category, standard, role:standard?.role || "nonstandard", price, priceLabel};
    }

    directoryGroups(rows) {
        const groups = new Map();
        for (const row of rows) {
            if (!groups.has(row.category.key)) groups.set(row.category.key, {category:row.category, rows:[]});
            groups.get(row.category.key).rows.push(row);
        }
        return Array.from(groups.values());
    }

    selectedRow(rows) {
        return rows.find(row => row.key === this.selection()) ?? rows.find(row => row.model && row.price)
            ?? rows.find(row => row.model) ?? rows[0];
    }

    setRoleFilter(key) {
        this.closeMaterialMenu();
        this.roleFilter.set(key);
    }

    async openMaterialMenu(event, row) {
        const record = row.record;
        if (!this.canManage || !record) return;
        event.preventDefault();
        this.selection.set(row.key);
        const x = Math.max(8, Math.min(event.clientX, window.innerWidth - 318));
        const y = event.clientY;
        const below = window.innerHeight - y;
        const style = below < 260 && y > below
            ? `left:${x}px;bottom:${below}px;max-height:${y - 8}px`
            : `left:${x}px;top:${y}px;max-height:${below - 8}px`;
        const request = ++this.materialMenuRequest;
        this.materialMenu.set({record, style});
        try {
            const status = await this.orm.call(record.resModel, "auxiliary_material_management", [[record.resId]]);
            if (request === this.materialMenuRequest) this.materialMenu.set({record, style, status});
        } catch (error) {
            if (request === this.materialMenuRequest) {
                this.materialMenu.set({record, style, error:error.data?.message || "引用核对失败，请重新打开菜单。"});
            }
        }
    }

    closeMaterialMenu() {
        this.materialMenuRequest++;
        this.materialMenu.set(null);
    }

    manageMaterial(action) {
        const menu = this.materialMenu();
        if (!menu?.status || !this.canManage || this.materialBusy()) return;
        this.closeMaterialMenu();
        const record = menu.record;
        if (action === "edit") {
            this.openRecord(record);
        } else if (action === "delete") {
            const {name, code, variant} = record.data;
            this.dialog(ConfirmationDialog, {
                title:"删除物料", size:"md", confirmLabel:"删除物料", confirmClass:"btn-danger", cancelLabel:"取消",
                body:`${name} · ${code} · ${this.label("variant", variant)}\n删除后无法恢复。`,
                confirm:() => this.changeMaterial(record, action),
                cancel:() => true,
            });
        } else {
            void this.changeMaterial(record, action);
        }
    }

    async changeMaterial(record, action) {
        if (this.materialBusy()) return false;
        this.materialBusy.set(true);
        try {
            if (action === "delete") await this.orm.unlink(record.resModel, [record.resId]);
            else await this.orm.write(record.resModel, [record.resId], {active:action === "restore"});
        } catch (error) {
            this.notification.add(error.data?.message || "物料操作失败。", {type:"danger"});
            this.materialBusy.set(false);
            return false;
        }
        try {
            await Promise.all([this.props.list.load(), this.loadCatalog()]);
            const message = {archive:"物料已归档。", restore:"物料已恢复。", delete:"物料已删除。"};
            this.notification.add(message[action], {type:"success"});
        } catch {
            this.notification.add("物料操作已完成，请刷新辅料库。", {type:"warning"});
        } finally {
            this.materialBusy.set(false);
        }
        return true;
    }

    label(field, value) {
        return this.props.list.fields[field]?.selection?.find(([key]) => key === value)?.[1] || "—";
    }

    version = modelVersion;
    importTime = importTime;

    async openModelDirectory() {
        if (!await this.loadCatalog()) return;
        const props = {...this.catalog()};
        if (this.canEdit) props.editPrice = model => this.openModelPrice(model);
        this.dialog(AuxiliaryModelDirectory, props);
    }

    canSetPrice(model) {
        return this.canEdit && !model.price_conflict && model.rate?.active !== false;
    }

    openModelPrice(model) {
        if (!this.canSetPrice(model)) return;
        this.dialog(AuxiliaryModelPriceDialog, {model, onSaved:code => this.onModelPriceSaved(code)});
    }

    async onModelPriceSaved(code) {
        this.selection.set(`model:${code}`);
        try {
            await Promise.all([this.props.list.load(), this.loadCatalog()]);
            this.notification.add("型号单价已保存。", {type:"success"});
        } catch {
            this.notification.add("型号单价已保存，请刷新辅料库查看。", {type:"warning"});
        }
    }

    async loadCatalog() {
        if (!this.canPreview && !this.canEdit) return false;
        const request = ++this.catalogRequest;
        let catalog;
        try {
            const models = await this.orm.call("nodo.cost.auxiliary.price", "list_auxiliary_model_prices", []);
            catalog = {models, failed:false};
        } catch {
            catalog = {models:[], failed:true};
        }
        if (request !== this.catalogRequest) return false;
        this.catalog.set(catalog);
        return true;
    }

    async readModel() {
        const request = ++this.readRequest;
        this.closeExample();
        this.preview.set(null);
        const record = this.record();
        if (!this.canPreview || !record || !["available", "pending"].includes(record.data.cad_model_status)) return;
        const id = record.resId;
        try {
            const result = await this.orm.call(record.resModel, "auxiliary_model_preview", [[id]]);
            if (request === this.readRequest) this.preview.set({id, ...result});
        } catch {
            if (request === this.readRequest) this.preview.set({id, status:"error"});
        }
    }

    async showExample() {
        const id = this.record()?.resId;
        if (!id || !this.canPreview || this.example()?.loading) return;
        const request = ++this.exampleRequest;
        this.example.set({id, loading:true});
        try {
            const model = await accessoryPreviewExample(this.orm);
            if (request !== this.exampleRequest) return;
            this.example.set({id, model, error:model ? "" : "附件库中暂时没有可预览的模型。"});
        } catch {
            if (request === this.exampleRequest) this.example.set({id, error:"示例模型读取失败，请重试。"});
        }
    }

    closeExample() {
        this.exampleRequest++;
        this.example.set(null);
    }

    viewport(record, sourceModel) {
        if (sourceModel) {
            const state = this.canPreview ? (sourceModel.mesh ? "ready" : "no_mesh") : "restricted";
            return {model:sourceModel, state, message:modelStatusMessages[state]};
        }
        const example = this.example()?.id === record.resId ? this.example() : null;
        const result = this.preview()?.id === record.resId ? this.preview() : null;
        const status = record.data.cad_model_status;
        const state = ["unlinked", "unmatched", "retired"].includes(status) ? status :
            !this.canPreview ? "restricted" : result?.status ?? "loading";
        return {state, model:example?.model || result?.model, example,
            message:modelStatusMessages[state] || modelStatusMessages.error};
    }

    openRecord(record, readOnly=false) {
        const edit = this.canEdit && !readOnly;
        this.dialog(FormViewDialog, {
            resModel:record.resModel, resId:record.resId,
            context:{...record.context, form_view_ref:"nodo_cost.auxiliary_library_form"},
            title:edit ? "编辑辅料档案" : "辅料档案",
            readonly:!edit, preventCreate:true, canExpand:false, size:"xl",
            onRecordSaved:() => Promise.all([this.props.list.load(), this.loadCatalog()]),
        });
    }
}

registry.category("views").add("nodo_auxiliary_library", {...listView, Renderer:AuxiliaryWorkspace});
