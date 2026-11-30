import {Component, onWillStart, signal, t, useListener, useProps} from "@odoo/owl";
import {ConfirmationDialog} from "@web/core/confirmation_dialog/confirmation_dialog";
import {Dialog} from "@web/core/dialog/dialog";
import {deserializeDateTime, formatDateTime} from "@web/core/l10n/dates";
import {registry} from "@web/core/registry";
import {user} from "@web/core/user";
import {useOwnedDialogs, useService} from "@web/core/utils/hooks";
import {FormViewDialog} from "@web/views/view_dialogs/form_view_dialog";
import {standardActionServiceProps} from "@web/webclient/actions/action_plugin";
import {AccessoryMesh, accessoryFaceNames} from "@nodo_draw/accessory_library";
import {AuxiliaryModelPriceDialog, modelPriceLabel, modelVersion} from "./auxiliary_model_price";
import {unitPrice} from "./live_sheet_prices";

const priceModel = "nodo.cost.accessory.price";
const libraryAction = "nodo_draw_cost.action_accessory_price_library";
const filters = [["all", "全部规则"], ["standard", "标配"], ["nonstandard", "非标配"]];
const standardRoles = new Set(["fixed", "conditional"]);
const labelOrder = new Intl.Collator("zh-CN", {numeric:true});
const engineeringStates = {available:"可用于装配", pending:"待工程核对"};
const normalize = value => String(value || "").normalize("NFKC").trim().toLowerCase().replace(/[‐‑–—−]/g, "-");
const missingPrice = "待补价";
const unknown = "待核对";
const pendingFacts = new Set([missingPrice, unknown, engineeringStates.pending]);
const number = new Intl.NumberFormat("zh-CN", {useGrouping:false, maximumFractionDigits:3});
const dimensionLabel = values => values?.length ? values.map(value => number.format(value)).join(" × ") + " mm" : "";

function searchRank(row, search) {
    if (!search) return 0;
    const identifiers = [row.code, row.title, row.series, row.rate?.specification,
        ...row.versions.flatMap(model => [model.catalog_specification, modelVersion(model), ...model.aliases])].map(normalize);
    if (identifiers.includes(search)) return 0;
    if (identifiers.some(value => value.startsWith(search))) return 1;
    if ([...identifiers, normalize(row.name), normalize(row.familyName)].some(value => value.includes(search))) return 2;
    return Infinity;
}

function compareOrder(a, b) {
    return labelOrder.compare(a.title, b.title) || labelOrder.compare(a.rate?.specification || "", b.rate?.specification || "");
}

class AccessoryPriceDialog extends AuxiliaryModelPriceDialog {
    static template = "nodo_draw_cost.AccessoryPriceDialog";
    version = model => model.version ? modelVersion(model) : model.code;

    setup() {
        super.setup();
        this.form.set({...this.form(), specification:this.props.model.specification});
    }

    get saveDisabled() { return super.saveDisabled || !this.form().specification.trim(); }

    writePrice(model, data) {
        return this.orm.call(priceModel, "save_accessory_price", [model.id || false, model.rate?.id || false,
            model.rate?.revision ?? null, {...data, specification:this.form().specification}]);
    }
}

class AccessoryCompareDialog extends Component {
    static template = "nodo_draw_cost.AccessoryCompareDialog";
    static components = {Dialog};
    props = useProps({familyName:t.string(), current:t.object(), choices:t.array(), initial:t.array(),
        onChoose:t.function(), close:t.function()});
    alternatives = signal([]);

    setup() { this.alternatives.set(this.props.initial); }

    get columns() {
        return [this.props.current, ...this.alternatives().map(key => this.props.choices.find(choice => choice.key === key))];
    }

    available(currentKey) {
        return this.props.choices.filter(choice => choice.key === currentKey || !this.alternatives().includes(choice.key));
    }

    replace(index, key) {
        const previous = this.alternatives();
        if (!this.available(previous[index]).some(choice => choice.key === key)) return;
        this.alternatives.set(previous.map((choice, i) => i === index ? key : choice));
    }

    toggleThird() {
        const previous = this.alternatives();
        const next = this.available()[0];
        if (previous.length === 2) this.alternatives.set(previous.slice(0, 1));
        else if (next) this.alternatives.set([...previous, next.key]);
    }

    choose(key) {
        this.props.onChoose(key);
        this.props.close();
    }

    facts(columns) {
        const separateLength = columns.every(column => column.crossSection);
        const fields = [
            columns.some(column => column.length) && ["length", "模型长度", column => column.length ? number.format(column.length) + " mm" : unknown],
            ["specification", "采购规格", column => column.specification],
            columns.some(column => column.bounds) && ["bounds", separateLength ? "其余外廓尺寸" : "模型外廓（X × Y × Z）",
                column => separateLength ? column.crossSection : column.bounds || unknown],
            ["face", "安装面", column => column.face],
            ["state", "工程状态", column => column.state],
            ["price", "单价", column => column.price],
        ].filter(Boolean);
        return fields.map(([key, label, value]) => {
            const values = columns.map(value);
            const differs = new Set(values).size > 1;
            return {key, label, cells:values.map(text => ({text, pending:pendingFacts.has(text)})), differs,
                commonPending:!differs && pendingFacts.has(values[0]) ? `均${values[0]}` : ""};
        }).sort((a, b) => Number(b.differs) - Number(a.differs));
    }
}

class AccessoryPriceLibrary extends Component {
    static template = "nodo_draw_cost.AccessoryPriceLibrary";
    static components = {AccessoryMesh};
    props = useProps({...standardActionServiceProps});
    catalog = signal({models:[], rates:[], categories:[], roles:[]});
    selectedKey = signal(null);
    selectedVersionId = signal(null);
    query = signal("");
    filter = signal("all");
    categoryFilter = signal("");
    expanded = signal({});
    searchExpanded = signal({});
    seriesFilters = signal({});
    list = signal.ref();
    error = signal("");
    canEdit = signal(false);
    canManage = signal(false);
    menu = signal(null);
    menuRequest = 0;
    archiveBusy = signal(false);
    filters = filters;
    amount = unitPrice;
    faceNames = accessoryFaceNames;
    unitLabel = {piece:"件", set:"套", metre:"米"};

    setup() {
        this.orm = useService("orm");
        this.dialog = useOwnedDialogs();
        this.notification = useService("notification");
        useListener(window, "pointerdown", event => {
            if (this.menu() && !event.target.closest?.(".nd-al-material-menu")) this.menu.set(null);
        });
        useListener(window, "keydown", event => { if (event.key === "Escape") this.menu.set(null); });
        useListener(window, "resize", () => this.menu.set(null));
        onWillStart(async () => {
            const [admin, costing] = await Promise.all([
                user.hasGroup("base.group_system"), user.hasGroup("nodo_base.group_role_costing"), this.reload(),
            ]);
            this.canManage.set(admin);
            this.canEdit.set(admin || costing);
            const initial = Number(this.props.action.params?.modelId);
            if (initial && !this.error()) {
                const row = this.rows().find(item => item.versions.some(model => model.id === initial));
                if (row) {
                    this.selectedKey.set(row.key);
                    this.selectedVersionId.set(initial);
                } else {
                    this.error.set("当前公司无法查看所关联的附件型号版本。");
                }
            }
        });
    }

    async reload() {
        try {
            this.catalog.set(await this.orm.call(priceModel, "list_accessory_price_catalog", []));
            this.error.set("");
        } catch (error) {
            this.error.set(error.data?.message || "附件价格库暂时无法读取，请重试。");
        }
    }

    directoryRow(versions, rate) {
        const latest = versions[0];
        const code = rate?.code || latest.code;
        const name = rate?.name || latest.name;
        const familyName = latest?.name || name;
        const title = latest?.catalog_specification || code;
        const category = rate?.category || latest?.directory_category || "other";
        const alternateSpec = rate?.specification && rate.specification !== title ? rate.specification : "";
        const length = latest?.model_length_mm;
        return {
            key:rate ? `rate:${rate.id}` : `model:${code}`, name, code, versions, rate, category, familyName, title,
            familyKey:`${category}/${latest?.family_key || code}`, series:latest?.series || "", role:rate?.role || "pending",
            priceLabel:modelPriceLabel({rate}),
            secondary:alternateSpec || (length ? `模型长 ${number.format(length)} mm` : ""),
            reference:[title, alternateSpec].filter(Boolean).join(" · "),
        };
    }

    rows() {
        const {models, rates} = this.catalog();
        const byCode = new Map();
        for (const model of models) {
            const code = model.code.trim().toUpperCase();
            if (!byCode.has(code)) byCode.set(code, []);
            byCode.get(code).push(model);
        }
        const rows = rates.map(rate => this.directoryRow(byCode.get(rate.code) ?? [], rate));
        const pricedCodes = new Set(rates.map(rate => rate.code));
        for (const [code, versions] of byCode) {
            if (!pricedCodes.has(code)) rows.push(this.directoryRow(versions));
        }
        return rows;
    }

    directory(rows) {
        const category = this.categoryFilter();
        const role = this.filter();
        const search = normalize(this.query());
        const byFamily = new Map();
        for (const row of rows) {
            if (category && row.category !== category) continue;
            if (!byFamily.has(row.familyKey)) {
                byFamily.set(row.familyKey, {key:row.familyKey, name:row.familyName, category:row.category, entries:[]});
            }
            byFamily.get(row.familyKey).entries.push(row);
        }
        const byCategory = new Map();
        for (const family of byFamily.values()) {
            const eligible = family.entries.filter(row => role === "all" ||
                (role === "standard" ? standardRoles.has(row.role) : row.role === "nonstandard"));
            const matches = eligible.map(row => ({row, rank:searchRank(row, search)}))
                .filter(match => Number.isFinite(match.rank));
            if (!matches.length) continue;
            const series = [...new Set(family.entries.map(row => row.series).filter(Boolean))].sort(labelOrder.compare);
            const savedSeries = this.seriesFilters()[family.key] || "";
            const useSaved = !search || matches.some(match => match.row.series === savedSeries);
            const chosenSeries = useSaved ? savedSeries : "";
            const visible = matches.filter(match => !chosenSeries || match.row.series === chosenSeries)
                .sort((a, b) => a.rank - b.rank || compareOrder(a.row, b.row));
            if (!visible.length) continue;
            const modelCount = new Set(family.entries.map(row => row.code)).size;
            Object.assign(family, {series, chosenSeries, modelCount, isGrouped:family.entries.length > 1,
                rows:visible.map(match => match.row), rank:visible[0].rank,
                allMissing:family.entries.every(row => row.priceLabel === missingPrice)});
            if (!byCategory.has(family.category)) byCategory.set(family.category, []);
            byCategory.get(family.category).push(family);
        }
        const groups = this.catalog().categories.flatMap(([key, label]) => {
            const families = byCategory.get(key);
            if (!families) return [];
            families.sort((a, b) => a.rank - b.rank || labelOrder.compare(a.name, b.name));
            return [{key, label, families}];
        });
        return groups.sort((a, b) => a.families[0].rank - b.families[0].rank);
    }

    selected(groups) {
        const visible = groups.flatMap(group => group.families.flatMap(family => family.rows));
        return visible.find(row => row.key === this.selectedKey()) ?? visible[0];
    }

    familyFor(groups, row) {
        return groups.find(group => group.key === row?.category)?.families.find(family => family.key === row.familyKey);
    }

    categoryName(row) { return this.catalog().categories.find(([key]) => key === row.category)?.[1]; }

    setQuery(value) {
        this.query.set(value);
        this.searchExpanded.set({});
    }

    searchKey(event, groups) {
        const first = groups[0]?.families[0]?.rows[0];
        if (event.key === "Enter" && !event.isComposing && first) {
            event.preventDefault();
            this.reveal(first);
        }
    }

    resetFilters() {
        this.categoryFilter.set("");
        this.filter.set("all");
        this.seriesFilters.set({});
        this.setQuery("");
    }

    expandedState() { return normalize(this.query()) ? this.searchExpanded : this.expanded; }

    isExpanded(family, row) {
        return this.expandedState()()[family.key] ?? (Boolean(normalize(this.query())) || family.key === row?.familyKey);
    }

    toggleFamily(family, row) {
        const expanded = this.expandedState();
        expanded.set({...expanded(), [family.key]:!this.isExpanded(family, row)});
    }

    setSeries(family, value) {
        this.seriesFilters.set({...this.seriesFilters(), [family.key]:value});
    }

    openComparison(family, activeRow) {
        const rows = [...family.entries].sort(compareOrder);
        if (rows.length < 2) return;
        const related = activeRow.series ? rows.filter(row => row.series === activeRow.series) : rows;
        const nearby = related.length > 1 ? related : rows;
        const index = nearby.findIndex(row => row.key === activeRow.key);
        const initial = nearby.length <= 3 ? nearby.filter(row => row.key !== activeRow.key) : [nearby[index + 1] || nearby[index - 1]];
        const columnFor = row => {
            const model = this.version(row);
            return {key:row.key, title:model?.catalog_specification || row.title, label:row.reference,
                shared:model?.shared_reference, length:model?.model_length_mm, bounds:dimensionLabel(model?.model_bounds_mm),
                crossSection:model?.model_length_mm ? dimensionLabel(model.model_bounds_mm.slice(1)) : "",
                specification:row.rate?.specification || unknown, face:this.installationFace(model),
                state:this.stateLabel(model), price:row.priceLabel};
        };
        this.dialog(AccessoryCompareDialog, {familyName:family.name, current:columnFor(activeRow),
            choices:rows.filter(row => row.key !== activeRow.key).map(columnFor), initial:initial.map(row => row.key),
            onChoose:key => this.reveal(rows.find(row => row.key === key))});
    }

    reveal(row) {
        const groups = this.directory(this.rows());
        const visible = this.familyFor(groups, row);
        if (!visible?.rows.some(item => item.key === row.key)) {
            this.filter.set("all");
            if (this.categoryFilter()) this.categoryFilter.set(row.category);
            this.seriesFilters.set({...this.seriesFilters(), [row.familyKey]:row.series});
            this.setQuery(row.title);
        }
        const expanded = this.expandedState();
        expanded.set({...expanded(), [row.familyKey]:true});
        this.choose(row);
        requestAnimationFrame(() => this.list()?.querySelector('[data-accessory-code][aria-pressed="true"]')
            ?.scrollIntoView({block:"nearest"}));
    }

    version(row) { return row.versions.find(model => model.id === this.selectedVersionId()) ?? row.versions[0]; }
    versionLabel(model) { return `V${String(model.version).padStart(2, "0")}`; }
    ruleLabel(role) { return this.catalog().roles.find(([key]) => key === role)?.[1] || "标配待核"; }
    stateLabel(model) { return engineeringStates[model?.state] || "暂无三维"; }
    installationFace(model) { return model?.state === "available" ? this.faceNames(model) : unknown; }
    modelBounds(model) { return dimensionLabel(model?.model_bounds_mm); }
    formatTime(value) { return value ? formatDateTime(deserializeDateTime(value), {format:"yyyy-LL-dd HH:mm"}) : "—"; }

    kinds(model) {
        return model?.state === "available" ? model.kinds.map(kind => kind === "double" ? "双开门" : "单开门").join("、") : "待核对";
    }

    choose(row) {
        if (this.selectedKey() !== row.key) this.selectedVersionId.set(null);
        this.selectedKey.set(row.key);
    }

    async openMenu(event, row) {
        if (!this.canManage()) return;
        event.preventDefault();
        this.choose(row);
        const x = Math.max(8, Math.min(event.clientX, window.innerWidth - 318));
        const y = event.clientY;
        const below = window.innerHeight - y;
        const style = below < 260 && y > below
            ? `left:${x}px;bottom:${below}px;max-height:${y - 8}px`
            : `left:${x}px;top:${y}px;max-height:${below - 8}px`;
        const menu = {row, style, request:++this.menuRequest};
        this.menu.set(menu);
        if (!row.rate) return;
        try {
            const status = await this.orm.call(priceModel, "accessory_price_management", [[row.rate.id]]);
            if (this.menu()?.request === menu.request) this.menu.set({...menu, status});
        } catch (error) {
            if (this.menu()?.request === menu.request) {
                this.menu.set({...menu, error:error.data?.message || "引用核对失败，请重新打开菜单。"});
            }
        }
    }

    openPrice(row, model, another=false) {
        const rate = another ? null : row.rate;
        if (!this.canEdit() || rate?.active === false || (!model && !rate)) return;
        this.dialog(AccessoryPriceDialog, {
            model:{id:model?.id, version:model?.version, name:row.name, code:row.code, rate,
                sourceSpecification:model?.catalog_specification,
                specification:another ? "" :
                    rate?.specification || model?.catalog_specification || this.catalog().default_specification},
            onSaved:async (_code, id) => {
                this.selectedKey.set(`rate:${id}`);
                await this.reload();
                this.notification.add("附件单价已保存。", {type:"success"});
            },
        });
    }

    editArchive(row) {
        if (!this.canManage()) return;
        this.menu.set(null);
        this.dialog(FormViewDialog, {
            resModel:priceModel, resId:row.rate?.id, title:row.rate ? "编辑附件档案" : "建立附件档案",
            context:{form_view_ref:"nodo_cost.accessory_price_form", default_code:row.code, default_name:row.name,
                default_specification:this.version(row)?.catalog_specification || this.catalog().default_specification},
            canExpand:false, size:"lg",
            onRecordSaved:async record => {
                if (record.resId) this.selectedKey.set(`rate:${record.resId}`);
                await this.reload();
            },
        });
    }

    manageArchive(menu, action) {
        if (!this.canManage() || !menu.status || this.archiveBusy() ||
            (action !== "restore" && menu.status.references.length)) return;
        this.menu.set(null);
        if (action === "delete") {
            const {name, code, specification} = menu.row.rate;
            this.dialog(ConfirmationDialog, {
                title:"删除价格档案", size:"md", confirmLabel:"删除价格档案", confirmClass:"btn-danger", cancelLabel:"取消",
                body:`${name} · ${code} · ${specification}\n删除后无法恢复。`,
                confirm:() => this.changeArchive(menu.row, action),
                cancel:() => true,
            });
        } else {
            void this.changeArchive(menu.row, action);
        }
    }

    async changeArchive(row, action) {
        if (this.archiveBusy()) return false;
        this.archiveBusy.set(true);
        try {
            if (action === "delete") await this.orm.unlink(priceModel, [row.rate.id]);
            else await this.orm.write(priceModel, [row.rate.id], {active:action === "restore"});
            await this.reload();
            if (this.error()) {
                this.notification.add("价格档案操作已完成，请刷新附件价格库。", {type:"warning"});
                return true;
            }
            if (action === "delete") {
                const replacement = this.rows().find(item => item.code === row.code);
                if (replacement) this.reveal(replacement);
                else this.selectedKey.set(null);
            }
            const message = {archive:"附件价格已归档。", restore:"附件价格已恢复。", delete:"附件价格档案已删除。"};
            this.notification.add(message[action], {type:"success"});
            return true;
        } catch (error) {
            this.notification.add(error.data?.message || "附件价格档案操作失败。", {type:"danger"});
            return false;
        } finally {
            this.archiveBusy.set(false);
        }
    }
}

const actions = registry.category("actions");
actions.add("nodo_draw_cost.accessory_price_library", AccessoryPriceLibrary);
actions.add("nodo_draw.accessory_library", async (env, action) => ({
    ...await env.services.action.loadAction(libraryAction), params:action.params,
}), {force:true});
