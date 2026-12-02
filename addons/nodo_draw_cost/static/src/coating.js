import {Component, onMounted, onWillUnmount, signal, t, useEffect, useOnChange, useProps} from "@odoo/owl";
import {Dialog} from "@web/core/dialog/dialog";
import {RPCError} from "@web/core/network/rpc";
import {useOwnedDialogs, useService} from "@web/core/utils/hooks";
import {saveCoatingVersion} from "./coating_version_save";
import {unitPrice, useLiveSheetPrices} from "./live_sheet_prices";

const MODEL = "nodo.draw.design";
const SIDES = ["outer", "inner", "other"];
const SIDE_NAMES = {outer: "外侧", inner: "内侧", other: "其他面"};
const VIEW_BY_FACE = {door: "front", back: "rear"};
const FINISHES = {gloss: "平光", orange: "橘纹"};
const SWATCHES = {RAL7035: 0xcbd0ce, RAL5015: 0x308abe, RAL7032: 0xbaba9f, RAL9002: 0xe3e1d5,
    RAL9003: 0xefefee, RAL9005: 0x242729, RAL9010: 0xf2eee3, RAL9016: 0xf4f4ef};
const meters = new Intl.NumberFormat("zh-CN", {minimumFractionDigits: 3, maximumFractionDigits: 6});
const areaLabel = value => meters.format(value);
const moneyLabel = value => value == null ? "—" : value.toFixed(2);
const versionLabel = number => "V" + String(number).padStart(2, "0");

function rateLabel(rate, key) {
    if (rate) return [rate.code, rate.name, rate.finish].join(" · ");
    if (!key) return "待选色";
    const [code, finish] = key.split("|");
    return code + " · " + FINISHES[finish];
}

function messageOf(error) {
    return error.data?.message || error.message;
}

function sameFaces(left, right) {
    return left === right || Boolean(left && right &&
        Object.keys(left).length === Object.keys(right).length &&
        Object.keys(left).every(face => Object.hasOwn(right, face) && left[face] === right[face]));
}

function describeScope(faces, part) {
    if (!faces) return "待选面";
    const ids = Object.keys(faces);
    if (!ids.length) return "免喷";
    return SIDES.filter(side => part.faces.some(face => face.side === side && Object.hasOwn(faces, face.id)))
        .map(side => sideName(part, side)).join("、") + " · " + ids.length + " 面";
}

function sideName(part, side) {
    if (part.id === "mount" && side !== "other") return side === "outer" ? "正面" : "背面";
    return SIDE_NAMES[side];
}

function changeKind(before, after) {
    if (!after) return "清除选面";
    if (!Object.keys(after).length) return "改为免喷";
    if (!before || !Object.keys(before).length) return "新增喷涂";
    return Object.keys(before).length === Object.keys(after).length &&
        Object.keys(before).every(face => Object.hasOwn(after, face)) ? "换色" : "范围变化";
}

function compareParts(parts, before, candidate, issues, considered) {
    return parts.flatMap(part => {
        const id = part.id;
        const current = before.parts[id];
        const proposed = candidate.parts[id];
        if (!considered.includes(id)) return issues[id] ? [{id, reason: issues[id]}] : [];
        if (sameFaces(current, proposed)) return [];
        return [{id, current, proposed, kind: changeKind(current, proposed)}];
    });
}

function mergeReview(review, selected) {
    const parts = {...review.before.parts};
    for (const id of selected) {
        const proposed = review.candidate.parts[id];
        if (proposed === undefined) delete parts[id];
        else parts[id] = proposed;
    }
    return {default_rate: review.before.default_rate || review.candidate.default_rate, parts};
}

class CoatingTemplateSave extends Component {
    static template = "nodo_draw_cost.CoatingTemplateSave";
    static components = {Dialog};
    props = useProps({parts: t.number(), submit: t.function(), close: t.function()});
    name = signal("");
    note = signal("");
    saving = signal(false);
    error = signal("");

    async save() {
        if (this.saving() || !this.name().trim()) return;
        this.saving.set(true);
        this.error.set("");
        try {
            await this.props.submit(this.name().trim(), this.note().trim());
            this.props.close();
        } catch (error) {
            this.error.set(messageOf(error));
        } finally {
            this.saving.set(false);
        }
    }
}

class CoatingTemplatePicker extends Component {
    static template = "nodo_draw_cost.CoatingTemplatePicker";
    static components = {Dialog};
    props = useProps({templates: t.array(t.object()), choose: t.function(), start: t.function(), close: t.function()});
    selected = signal(0);

    setup() { this.selected.set(this.props.templates[0]?.id ?? 0); }
    template() { return this.props.templates.find(item => item.id === this.selected()); }
    select(value) { this.selected.set(Number(value)); }
    choose() {
        const id = this.selected();
        this.props.close();
        if (id) this.props.choose(id);
        else this.props.start();
    }
}

class CoatingColorDialog extends Component {
    static template = "nodo_draw_cost.CoatingColorDialog";
    static components = {Dialog};
    props = useProps({title: t.string(), initial: t.string(), rates: t.object(), apply: t.function(), close: t.function()});
    code = signal("");
    finish = signal("gloss");
    error = signal("");
    rateLabel = rateLabel;
    unitPrice = unitPrice;

    setup() { this.choose(this.props.initial); }
    normalized() { return this.code().trim().toUpperCase().replace(/^RAL\s+(?=\d)/, "RAL"); }
    key() { return this.normalized() + "|" + this.finish(); }
    rate() { return this.props.rates[this.key()]; }
    options() { return Object.values(this.props.rates).sort((a, b) => a.key.localeCompare(b.key)); }
    choose(key) {
        const [code, finish] = key.split("|");
        this.code.set(code);
        this.finish.set(finish || "gloss");
    }
    apply() {
        if (!/^[A-Z0-9][A-Z0-9 ./_-]{0,39}$/.test(this.normalized())) {
            this.error.set("请填写有效色号，如 RAL7035。");
            return;
        }
        this.props.apply(this.key());
        this.props.close();
    }
}

class CoatingPriceDetails extends Component {
    static template = "nodo_draw_cost.CoatingPriceDetails";
    static components = {Dialog};
    props = useProps({report: t.object(), close: t.function()});
    rateLabel = rateLabel;
    areaLabel = areaLabel;
    moneyLabel = moneyLabel;
    unitPrice = unitPrice;
}

class CoatingHistory extends Component {
    static template = "nodo_draw_cost.CoatingHistory";
    static components = {Dialog};
    props = useProps({versions: t.array(t.object()), read: t.function(), close: t.function()});
    version = signal(null);
    selected = signal(0);
    error = signal("");
    moneyLabel = moneyLabel;
    areaLabel = areaLabel;
    rateLabel = rateLabel;
    unitPrice = unitPrice;

    setup() { onMounted(() => this.load(this.props.versions[0].id)); }
    label(version) { return versionLabel(version.number) + " · " + moneyLabel(version.total) + " 元/台"; }
    async load(value) {
        const id = Number(value);
        this.selected.set(id);
        this.version.set(null);
        this.error.set("");
        try {
            const result = await this.props.read(id);
            if (id === this.selected()) this.version.set(result);
        } catch (error) {
            if (id === this.selected()) this.error.set(messageOf(error));
        }
    }
}

export class CoatingWorkbench extends Component {
    static template = "nodo_draw_cost.CoatingWorkbench";
    props = useProps({designId: t.number(), edit: t.number(), meshId: t.number(), session: t.object()});
    geometryId = signal(0);
    refresh = signal(0);
    phase = signal("");
    error = signal("");
    message = signal("");
    saving = signal(false);
    choosing = signal(false);
    editing = signal(false);
    filter = signal("all");
    draft = signal(null);
    review = signal(null);
    accepted = signal([]);
    bulk = signal("");
    estimate = signal(null);
    active = signal("");
    side = signal("");
    focused = signal("");
    hovered = signal("");
    isolated = signal(false);
    doorOpen = signal(false);
    exploded = signal(false);
    paint = signal(false);
    orientation = signal("iso");
    reset = signal(0);
    host = signal.ref();
    viewer = signal(null);
    mesh = signal(null);
    areaLabel = areaLabel;
    moneyLabel = moneyLabel;
    rateLabel = rateLabel;
    versionLabel = versionLabel;
    sideName = sideName;
    describeScope = describeScope;

    setup() {
        this.orm = useService("orm");
        this.addDialog = useOwnedDialogs();
        this.result = useLiveSheetPrices(() => {
            const id = this.geometryId();
            return id && {id, refresh: this.refresh()};
        }, (_orm, key) => this.call("read_coating", key.id), "nodo.cost/coating_prices_changed", true);
        this.draft.set(this.props.session.draft ?? null);
        this.editing.set(Boolean(this.draft()));
        const focus = this.props.session.focus;
        if (focus) {
            this.active.set(focus.part);
            this.side.set(focus.side);
            this.focused.set(focus.face);
            this.isolated.set(focus.isolated);
            this.orientation.set(focus.view);
        }
        onMounted(() => this.load());
        onWillUnmount(() => {
            this.request?.abort();
            this.props.session.focus = {part: this.active(), side: this.side(), face: this.focused(),
                isolated: this.isolated(), view: this.orientation()};
        });
        useOnChange(() => [this.data()], data => { if (data) this.geometryChanged(data); });
        useEffect(() => this.measureDraft());
        useEffect(() => {
            const host = this.host();
            if (!host) return;
            const viewer = window.nodoDrawAE0573.mount(host);
            this.viewer.set(viewer);
            return () => {
                this.viewer.set(null);
                viewer.dispose();
            };
        });
        useEffect(() => this.updateViewer());
    }

    call(method, ...args) {
        return this.orm.call(MODEL, method, [[this.props.designId], ...args]);
    }
    data() {
        const result = this.result();
        return result.key?.id === this.geometryId() ? result.value : null;
    }
    async load() {
        this.request?.abort();
        const request = this.request = new AbortController();
        this.geometryId.set(0);
        this.mesh.set(null);
        this.error.set("");
        this.phase.set("正在读取喷涂面…");
        try {
            const id = await this.call("request_coating_geometry", this.props.edit, this.props.meshId);
            while (!request.signal.aborted) {
                const job = await this.call("cabinet_preview_status", id);
                if (request.signal.aborted) return;
                if (job.state === "failed") throw Error(job.error || "喷涂面积计算失败");
                if (job.state === "done") {
                    this.phase.set("正在加载三维…");
                    const response = await fetch("/nodo/draw/file/" + id + "/mesh", {signal: request.signal});
                    if (!response.ok) throw Error("喷涂面三维读取失败");
                    const mesh = await response.json();
                    if (request.signal.aborted) return;
                    this.mesh.set(mesh);
                    this.geometryId.set(id);
                    return;
                }
                await new Promise(resolve => setTimeout(resolve, 650));
            }
        } catch (error) {
            if (!request.signal.aborted) this.error.set(messageOf(error));
        }
    }

    signatures(data) {
        return Object.fromEntries(data.geometry.parts.map(part => [part.id, part.signature]));
    }
    setDraft(draft) {
        this.draft.set(draft);
        this.props.session.draft = draft;
    }
    geometryChanged(data) {
        const signature = data.geometry.signature;
        if (this.indexedGeometry !== signature) {
            this.indexedGeometry = signature;
            this.faceIndex = new Map(data.geometry.parts.flatMap(part => part.faces.map(face => [face.id, {part, face}])));
            const part = data.geometry.parts.find(item => item.id === this.active());
            if (!part) this.showCabinet();
            else if (this.focused() && !part.faces.some(face => face.id === this.focused())) {
                this.focused.set("");
            }
        }
        const draft = this.draft();
        if (!draft || draft.geometry === signature) return;
        const parts = {...data.plan.parts};
        const reasons = {...data.review};
        const previous = draft.plan.parts;
        for (const part of data.geometry.parts) {
            if (sameFaces(previous[part.id], draft.base.parts[part.id])) continue;
            if (draft.signatures[part.id] === part.signature) {
                if (previous[part.id] === undefined) delete parts[part.id];
                else parts[part.id] = previous[part.id];
            } else if (!Object.hasOwn(parts, part.id)) {
                reasons[part.id] = "模型有变化，请重新核对本件喷涂面。";
            }
        }
        this.review.set(null);
        this.bulk.set("");
        this.setDraft({...draft, geometry: signature, signatures: this.signatures(data), base: data.plan,
            plan: {...draft.plan, parts}, selection: null, reasons});
        this.message.set("模型已更新，请核对变化的板件");
    }
    plan() {
        return this.draft()?.plan ?? this.data()?.plan;
    }
    currentPlan() {
        const review = this.review();
        return review ? mergeReview(review, this.accepted()) : this.plan();
    }
    measureDraft() {
        const data = this.data();
        const draft = this.draft();
        const plan = this.currentPlan();
        const geometry = this.geometryId();
        if (!data || (!draft && !this.review()) || (draft && draft.geometry !== data.geometry.signature)) return;
        let cancelled = false;
        const timer = setTimeout(async () => {
            try {
                const report = await this.call("preview_coating_plan", geometry, plan);
                if (!cancelled) this.estimate.set({data, plan, report});
            } catch (error) {
                if (!cancelled) this.error.set(messageOf(error));
            }
        }, 90);
        return () => {
            cancelled = true;
            clearTimeout(timer);
        };
    }
    liveReport() {
        if (!this.draft() && !this.review()) return this.data()?.report;
        const estimate = this.estimate();
        const plan = this.currentPlan();
        if (estimate?.data === this.data() && Object.keys(estimate.plan.parts).length === Object.keys(plan.parts).length &&
            Object.keys(plan.parts).every(id => sameFaces(estimate.plan.parts[id], plan.parts[id]))) return estimate.report;
        return null;
    }
    totalLabel(report) {
        if (!report) return "重算中";
        if (report.total !== null) return moneyLabel(report.total);
        if (report.colors.some(color => color.amount !== null)) return moneyLabel(report.subtotal);
        if (this.missingColors()) return "待补价";
        return report.colors.length ? "待选色" : "待设置";
    }
    colorSummary(assignments) {
        const rates = this.data().rates;
        return [...new Set(Object.values(assignments))].map(key => rateLabel(rates[key], key)).join(" / ");
    }
    dismissError() {
        this.error.set("");
        if (this.result().error) this.refresh.set(this.refresh() + 1);
    }
    selectedFaces(plan = this.currentPlan()) {
        return Object.values(plan?.parts ?? {}).flatMap(Object.keys);
    }
    selectedArea() {
        const ids = this.selectedFaces();
        return ids.reduce((area, id) => area + (this.faceIndex?.get(id)?.face.area_mm2 ?? 0), 0) / 1e6;
    }
    focusedFace() {
        return this.faceIndex?.get(this.focused()) ?? null;
    }
    updateViewer() {
        const mesh = this.mesh();
        const viewer = this.viewer();
        if (!viewer || !mesh || !this.data()) return;
        const active = this.active();
        const hidden = this.isolated() ? mesh.parts.filter(part => part.id !== active).map(part => part.id) : [];
        const colors = {};
        if (this.paint()) {
            for (const assignments of Object.values(this.currentPlan().parts)) {
                for (const [id, key] of Object.entries(assignments)) {
                    const swatch = SWATCHES[key.split("|")[0]];
                    if (swatch !== undefined) colors[id] = swatch;
                }
            }
        }
        viewer.update(mesh, this.doorOpen(), false, this.reset(), {
            parts: {selected: [], hidden}, orientation: {view: this.orientation()}, explode: this.exploded() ? 1 : 0,
            coating: {faces: this.selectedFaces(), focus: this.hovered() || this.focused(), colors,
                candidates: this.bulk() ? this.bulkTargets().map(face => face.id) : [],
                pick: id => this.canvasPick(id), hover: id => this.hovered.set(id)},
        });
    }
    canvasPick(id) {
        const hit = this.faceIndex?.get(id);
        if (!hit) return;
        if (this.editing() && !this.review() && !this.bulk()) {
            this.active.set(hit.part.id);
            this.side.set(hit.face.side);
            this.focused.set(id);
            this.toggleFace();
        } else {
            this.locateFace(id);
        }
    }
    currentPart() {
        return this.data()?.geometry.parts.find(part => part.id === this.active());
    }
    faceOptions() {
        return this.currentPart()?.faces.filter(face => !this.side() || face.side === this.side()) ?? [];
    }
    locatePart(part, side = "") {
        const faces = part.faces.filter(face => !side || face.side === side);
        if (!faces.length) return;
        if (side) {
            const picked = this.currentPlan().parts[part.id] ?? {};
            this.locateFace((faces.find(face => Object.hasOwn(picked, face.id)) ?? faces[0]).id);
        } else {
            this.active.set(part.id);
            this.side.set("");
            this.focused.set("");
            this.hovered.set("");
            this.isolated.set(true);
            this.doorOpen.set(false);
            this.exploded.set(false);
            this.orientation.set("iso");
            this.reset.set(this.reset() + 1);
        }
    }
    locateFace(id) {
        const hit = this.faceIndex?.get(id);
        if (!hit) return;
        this.active.set(hit.part.id);
        this.side.set(hit.face.side);
        this.focused.set(id);
        this.hovered.set("");
        this.isolated.set(true);
        this.doorOpen.set(false);
        this.exploded.set(false);
        this.orientation.set(VIEW_BY_FACE[hit.face.view] ?? hit.face.view);
        this.reset.set(this.reset() + 1);
    }
    showCabinet() {
        this.isolated.set(false);
        this.focused.set("");
        this.hovered.set("");
        this.orientation.set("iso");
        this.reset.set(this.reset() + 1);
    }
    togglePose(state) {
        if (this.isolated()) this.showCabinet();
        state.set(!state());
        this.reset.set(this.reset() + 1);
    }
    resetView() {
        const view = this.focusedFace()?.face.view ?? "iso";
        this.orientation.set(VIEW_BY_FACE[view] ?? view);
        this.reset.set(this.reset() + 1);
    }

    reasons() {
        return {...this.data()?.review, ...this.draft()?.reasons, ...this.review()?.issues};
    }
    cell(part, faces, side) {
        const sideFaces = part.faces.filter(face => face.side === side);
        const selected = sideFaces.filter(face => faces && Object.hasOwn(faces, face.id));
        const keys = [...new Set(selected.map(face => faces[face.id]))];
        const enabled = sideFaces.length > 0;
        let label = "—";
        if (enabled && selected.length) {
            label = side === "other" ? selected.length + "/" + sideFaces.length :
                keys.length > 1 ? "多色" : keys[0]?.split("|")[0] || "待选色";
        }
        return {side, enabled, selected: selected.length, label,
            detail: keys.map(key => rateLabel(this.data().rates[key], key)).join(" / ")};
    }
    boardRows() {
        const plan = this.currentPlan();
        const {rates, geometry} = this.data();
        const reasons = this.reasons();
        const changes = this.review()?.changes ?? [];
        return geometry.parts.map(part => {
            const faces = plan.parts[part.id];
            const keys = Object.values(faces ?? {});
            const missingPrice = keys.some(key => key && !rates[key]);
            let state = "ready";
            let label = "已设";
            if (!faces) {
                state = reasons[part.id] ? "review" : "pending";
                label = reasons[part.id] ? "待复核" : "待选面";
            } else if (!keys.length) {
                state = "exempt";
                label = "免喷";
            } else if (keys.includes("")) {
                state = "pending";
                label = "待选色";
            } else if (missingPrice) {
                state = "price";
                label = "缺价";
            }
            return {part, state, label, missingPrice, reason: reasons[part.id] ?? "", change: changes.find(change => change.id === part.id),
                cells: SIDES.map(side => this.cell(part, faces, side))};
        });
    }
    rowsForFilter(rows) {
        const filter = this.filter();
        if (filter === "all") return rows;
        if (filter === "changes") return rows.filter(row => row.change);
        return rows.filter(row => this.matchesIssue(row, filter));
    }
    matchesIssue(row, state) {
        return state === "price" ? row.missingPrice : row.state === "pending" || row.state === "review";
    }
    issueCount(rows, state) {
        return rows.filter(row => this.matchesIssue(row, state)).length;
    }
    missingColors() {
        const rates = this.data()?.rates ?? {};
        return new Set(Object.values(this.currentPlan()?.parts ?? {}).flatMap(Object.values)
            .filter(key => key && !rates[key])).size;
    }
    selectedKey() {
        return this.plan()?.parts[this.active()]?.[this.focused()];
    }
    startEditing() {
        this.message.set("");
        this.editing.set(true);
        if (!this.currentPart()) {
            const row = this.boardRows().find(item => item.state === "pending" || item.state === "review");
            if (row) this.locatePart(row.part);
        }
    }
    writeDraft(plan, fields = {}) {
        const data = this.data();
        const draft = this.draft() ?? {
            revision: data.revision, geometry: data.geometry.signature, signatures: this.signatures(data),
            base: data.plan, selection: null, reasons: {...data.review},
        };
        this.setDraft({...draft, plan, ...fields});
        this.message.set("");
    }
    updatePart(id, assignments, color = this.plan().default_rate) {
        const parts = {...this.plan().parts};
        if (assignments === undefined) delete parts[id];
        else parts[id] = assignments;
        this.writeDraft({default_rate: color, parts});
    }
    toggleFace() {
        const id = this.focused();
        const part = this.currentPart();
        if (!id || !part || this.saving()) return;
        const assignments = {...this.plan().parts[part.id]};
        if (Object.hasOwn(assignments, id)) {
            delete assignments[id];
            this.updatePart(part.id, Object.keys(assignments).length ? assignments : undefined);
        } else {
            assignments[id] = this.plan().default_rate;
            this.updatePart(part.id, assignments);
        }
    }
    exemptPart() {
        if (!this.currentPart()) return;
        this.updatePart(this.active(), {});
    }
    setColor(title, apply, initial = this.plan().default_rate) {
        this.addDialog(CoatingColorDialog, {title, apply, initial, rates: this.data().rates});
    }
    pickColor() {
        const hit = this.focusedFace();
        if (!hit) return;
        const {part, face} = hit;
        this.setColor("设置" + part.name + sideName(part, face.side) + "色号", key => {
            this.updatePart(part.id, {...this.plan().parts[part.id], [face.id]: key}, key);
        }, this.selectedKey() || this.plan().default_rate);
    }
    sprayPart() {
        const part = this.currentPart();
        if (!part) return;
        this.setColor(part.name + "全喷同色", key => {
            this.updatePart(part.id, Object.fromEntries(part.faces.map(face => [face.id, key])), key);
        });
    }
    bulkTargets() {
        return this.data().geometry.parts.filter(part => !part.internal)
            .flatMap(part => part.faces.filter(face => face.side === this.bulk() ||
                (this.bulk() === "both" && face.side !== "other")).map(face => ({...face, part: part.id})));
    }
    bulkCount() { return new Set(this.bulkTargets().map(face => face.part)).size; }
    beginBulk(side) {
        this.message.set("");
        this.bulk.set(side);
        if (side) this.showCabinet();
    }
    applyBulk() {
        const targets = this.bulkTargets();
        this.setColor("批量设置外壳色号", key => {
            const parts = {...this.plan().parts};
            for (const face of targets) parts[face.part] = {...parts[face.part], [face.id]: key};
            this.writeDraft({default_rate: key, parts});
            this.bulk.set("");
        });
    }

    chooseTemplate() {
        const templates = this.data().templates;
        this.addDialog(CoatingTemplatePicker, {templates, choose: id => this.previewTemplate(id),
            start: () => this.startEditing()});
    }
    async previewTemplate(id) {
        this.error.set("");
        this.choosing.set(true);
        const geometryId = this.geometryId();
        try {
            const preview = await this.call("preview_coating_template", geometryId, id);
            if (this.geometryId() !== geometryId || !this.data()) return;
            this.beginReview({kind: "template", name: preview.template.name, before: this.plan(),
                candidate: preview.plan, issues: preview.issues, considered: Object.keys(preview.plan.parts),
                selection: {id, token: preview.token, name: preview.template.name}});
        } catch (error) {
            this.error.set(messageOf(error));
        } finally {
            this.choosing.set(false);
        }
    }
    beginReview(review) {
        const data = this.data();
        const changes = compareParts(data.geometry.parts, review.before, review.candidate, review.issues, review.considered);
        this.bulk.set("");
        this.message.set("");
        this.accepted.set(changes.filter(item => item.kind && item.current === undefined).map(item => item.id));
        this.review.set({...review, changes, revision: data.revision, geometry: data.geometry.signature});
        this.filter.set(changes.length ? "changes" : "all");
    }
    markChange(id, chosen) {
        const accepted = this.accepted().filter(item => item !== id);
        if (chosen) accepted.push(id);
        this.accepted.set(accepted);
    }
    staleReview() {
        const review = this.review();
        const data = this.data();
        return Boolean(review && data && (review.revision !== data.revision || review.geometry !== data.geometry.signature));
    }
    keepDraft() {
        const review = this.review();
        const data = this.data();
        if (this.staleReview()) {
            this.closeReview();
            if (review.kind === "revision") this.reviewLatest();
            else this.previewTemplate(review.selection.id);
            return;
        }
        const plan = mergeReview(review, this.accepted());
        const reasons = {...this.reasons()};
        if (review.kind === "revision") {
            this.writeDraft(plan, {revision: data.revision, base: data.plan, reasons, selection: null});
        } else if (this.accepted().length) {
            this.writeDraft(plan, {selection: review.selection, reasons});
        }
        this.closeReview();
        this.editing.set(true);
    }
    closeReview() {
        this.review.set(null);
        this.accepted.set([]);
        this.filter.set("all");
    }
    conflict() {
        return Boolean(this.draft() && this.data() && this.draft().revision !== this.data().revision);
    }
    reviewLatest() {
        const draft = this.draft();
        const data = this.data();
        const considered = data.geometry.parts.map(part => part.id).filter(id =>
            !sameFaces(draft.base.parts[id], draft.plan.parts[id]));
        this.beginReview({kind: "revision", name: "核对当前版本", before: data.plan, candidate: draft.plan,
            issues: {}, considered});
        this.error.set("");
    }
    discardDraft() {
        this.setDraft(null);
        this.bulk.set("");
        this.editing.set(false);
        this.error.set("");
        this.message.set("已恢复已保存方案");
    }
    async savePlan() {
        const data = this.data();
        const draft = this.draft();
        if (!data || this.saving() || this.review() || this.bulk() || this.conflict()) return;
        const args = [this.props.edit, this.geometryId(), draft?.revision ?? data.revision, this.plan()];
        if (draft?.selection) args.push(draft.selection.id, draft.selection.token);
        this.saving.set(true);
        this.error.set("");
        try {
            const updated = await this.call("save_coating", ...args);
            this.result.set({...this.result(), value: updated});
            this.setDraft(null);
            this.editing.set(false);
            this.refresh.set(this.refresh() + 1);
            this.message.set("喷涂方案已保存");
        } catch (error) {
            this.error.set(messageOf(error));
            this.refresh.set(this.refresh() + 1);
        } finally {
            this.saving.set(false);
        }
    }
    canSaveTemplate() {
        const data = this.data();
        return data && !this.draft() && !this.review() && !data.stale && !data.report.pending &&
            data.report.rows.every(row => row.issue !== "待选颜色");
    }
    saveTemplate() {
        const data = this.data();
        if (!this.canSaveTemplate() || !data.templates) return;
        this.addDialog(CoatingTemplateSave, {parts: data.geometry.parts.length, submit: async (name, note) => {
            await this.call("save_coating_template", this.props.edit, this.geometryId(), data.revision, name, note);
            this.refresh.set(this.refresh() + 1);
            this.message.set("已保存为喷涂模板");
        }});
    }
    canSaveVersion() {
        const data = this.data();
        return Boolean(data && !this.draft() && !this.review() && !data.stale && data.report.total != null &&
            !this.result().loading && !this.saving());
    }
    async saveVersion() {
        if (!this.canSaveVersion()) return;
        const {fingerprint} = this.data();
        this.saving.set(true);
        this.error.set("");
        this.message.set("");
        try {
            const saved = await saveCoatingVersion(this.props.designId, this.props.edit, this.geometryId(), fingerprint);
            const current = this.data();
            if (!current) return;
            const versions = [saved, ...current.versions.filter(version => version.id !== saved.id)]
                .sort((left, right) => right.number - left.number);
            const currentVersion = versions[0].id === saved.id ? current.fingerprint === fingerprint : current.current_version;
            this.result.set({...this.result(), value: {...current, versions, current_version: currentVersion}});
            this.message.set("已保存喷涂核算 " + versionLabel(saved.number));
        } catch (error) {
            this.error.set(messageOf(error));
            if (error instanceof RPCError) this.refresh.set(this.refresh() + 1);
        } finally {
            this.saving.set(false);
        }
    }
    openHistory() {
        const versions = this.data().versions;
        if (versions.length) this.addDialog(CoatingHistory, {versions, read: id => this.call("read_coating_version", id)});
    }
    openPrices() {
        const report = this.liveReport();
        if (report) this.addDialog(CoatingPriceDetails, {report});
    }
}
