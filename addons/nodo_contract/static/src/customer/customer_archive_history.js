import { Component, onWillStart, proxy, signal, t, useOnChange, useProps } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates";
import { useService } from "@web/core/utils/hooks";
import { hidePDFJSButtons } from "@web/core/utils/pdfjs";
import { url } from "@web/core/utils/urls";
import { formatSalesAmount } from "./customer_sales";

export const formatActivityTime = (value, format = "yyyy-MM-dd") => value
    ? formatDateTime(deserializeDateTime(value), { format }) : "—";
export const archiveDocumentType = (kind) => ({ contract: "合同", order: "销售订单" })[kind] || "报价";

export const orderUrl = (id) => "/odoo/sales/" + id;

class CustomerArchivePdf extends Component {
    static template = "nodo_contract.CustomerArchivePdf";
    props = useProps({ url: t.string(), title: t.string() });
    frame = signal.ref();

    setup() {
        useOnChange(() => [this.frame()], (frame) => {
            if (!frame) return;
            hidePDFJSButtons(frame, { hideDownload: true, hidePrint: true, hidePresentation: true });
            const startPan = async () => {
                const application = frame.contentWindow?.PDFViewerApplication;
                if (!application) return;
                await application.initializedPromise;
                if (frame.isConnected) application.pdfCursorTools?.switchTool?.(1);
            };
            frame.addEventListener("load", startPan);
            return () => frame.removeEventListener("load", startPan);
        });
    }

    get viewerUrl() {
        return `/web/static/lib/pdfjs/web/viewer.html?file=${encodeURIComponent(url(this.props.url))}#pagemode=none&zoom=page-fit`;
    }
}

export class CustomerArchiveDocument extends Component {
    static template = "nodo_contract.CustomerArchiveDocument";
    static components = { Dialog, CustomerArchivePdf };
    props = useProps({ record: t.object(), document: t.object(), close: t.function(), onFollowup: t.function(),
        initialView: t.object().optional(), quote: t.object().optional(), onProcess: t.function().optional() });
    formatSalesAmount = formatSalesAmount;
    formatActivityTime = formatActivityTime;
    archiveDocumentType = archiveDocumentType;

    setup() {
        this.orm = useService("orm");
        this.state = proxy({ view: { kind: "summary" }, snapshots: {}, sources: {}, errors: {} });
        this.backStack = [];
        this.pending = new Set();
        onWillStart(async () => {
            const { record, document } = this.props;
            this.data = await this.orm.call("res.partner", "get_nodo_customer_archive_document", [[record.resId], document.id],
                { context: record.context });
            const initial = this.props.initialView;
            if (initial?.versions?.length && initial.versions.every((id) => this.data.versions.some((v) => v.id === id))) {
                const [before, after] = initial.versions;
                if (after) this.open({ kind: "compare", before, after, showAll: false, evidence: null });
                else this.openVersion(before, initial.tab === "drawing" ? "drawing" : "quote", initial.drawingKey);
            } else if (initial?.agreement) {
                const agreement = this.data.agreements.find((a) => a.id === initial.agreement && a.filename);
                if (agreement) this.openSignature(agreement);
            }
        });
        useOnChange(() => [this.requestKey], () => { this.loadHistory(); });
        useOnChange(() => [this.sourceKey], () => { this.loadSource(); });
    }

    get archiveView() {
        return this.state.view;
    }

    get orderedVersions() {
        return [...this.data.versions].reverse();
    }

    get subtitle() {
        return [this.props.record.data.ref, this.data.reference].filter(Boolean).join(" · ");
    }

    get requestIds() {
        const view = this.archiveView;
        if (view.kind === "version") return [view.id];
        if (view.kind === "compare") return [view.before, view.after];
        return [];
    }

    get requestKey() {
        return this.requestIds.join("-");
    }

    get history() {
        return this.state.snapshots[this.requestKey];
    }

    get version() {
        return this.history?.versions[0];
    }

    get sourceKey() {
        const view = this.archiveView;
        return view.kind === "source" ? `source-${view.agreement?.id || 0}` : "";
    }

    get source() {
        return this.state.sources[this.sourceKey];
    }

    get selectedDrawing() {
        const drawings = this.version?.drawings || [];
        return drawings.find((drawing) => drawing.key === this.archiveView.drawingKey) || drawings[0];
    }

    get comparisonRows() {
        const rows = this.history?.rows || [];
        return this.archiveView.showAll ? rows : rows.filter((row) => row.state !== "same");
    }

    get comparisonAgreement() {
        const activeVersion = this.data.versions.find((version) => version.id === this.archiveView.after);
        return this.data.agreements.find((agreement) => agreement.filename && agreement.reference === activeVersion?.reference);
    }

    get title() {
        const view = this.archiveView;
        if (view.kind === "source") {
            if (view.agreement) return `合同原单 · ${view.agreement.number}`;
            const label = this.data.kind === "order" ? "销售订单原单" : "报价原单";
            return `${label} · ${this.data.number}`;
        }
        if (view.kind === "signature") return `合同签订件 · ${view.agreement.number}`;
        if (view.kind === "compare") return `版本对比 · ${this.data.number}`;
        if (view.kind === "version") {
            const current = this.data.versions.find((version) => version.id === view.id);
            return `历史报价 · ${current.reference}`;
        }
        return `业务明细 · ${this.data.number}`;
    }

    async loadHistory() {
        const ids = this.requestIds;
        const key = ids.join("-");
        if (!key || this.state.snapshots[key] || this.pending.has(key)) return;
        const { record } = this.props;
        this.pending.add(key);
        this.state.errors[key] = false;
        try {
            this.state.snapshots[key] = await this.orm.call("res.partner", "get_nodo_customer_archive_history",
                [[record.resId], this.data.id, ids], { context: record.context });
        } catch {
            this.state.errors[key] = true;
        } finally {
            this.pending.delete(key);
        }
    }

    openSource(agreement = null) {
        this.open({ kind: "source", agreement });
    }

    processQuote() {
        this.props.close();
        return this.props.onProcess();
    }

    async loadSource() {
        const key = this.sourceKey;
        if (!key || this.source || this.pending.has(key)) return;
        const { record } = this.props;
        const agreementId = this.archiveView.agreement?.id || null;
        this.pending.add(key);
        this.state.errors[key] = false;
        try {
            this.state.sources[key] = await this.orm.call("res.partner", "get_nodo_customer_archive_source",
                [[record.resId], this.data.id, agreementId], { context: record.context });
        } catch {
            this.state.errors[key] = true;
        } finally {
            this.pending.delete(key);
        }
    }

    open(view) {
        this.backStack.push(this.archiveView);
        this.state.view = view;
    }

    back() {
        this.state.view = this.backStack.pop() || { kind: "summary" };
    }

    openVersion(id, tab = "quote", drawingKey = "") {
        this.open({ kind: "version", id, tab, drawingKey });
    }

    pickVersion(id) {
        Object.assign(this.archiveView, { id, drawingKey: "" });
    }

    openComparison() {
        const versions = this.data.versions;
        const pairedIndex = versions.findIndex((version, index) => version.accepted_at && index + 1 < versions.length);
        const afterIndex = Math.max(0, pairedIndex);
        this.open({ kind: "compare", before: versions[afterIndex + 1].id, after: versions[afterIndex].id, showAll: false,
            evidence: null });
    }

    pickComparison(side, value) {
        const id = Number(value);
        const other = side === "before" ? "after" : "before";
        if (id === this.archiveView[other]) return;
        this.archiveView[side] = id;
        this.archiveView.evidence = null;
    }

    openSignature(agreement) {
        this.open({ kind: "signature", agreement });
    }

    versionFileUrl(version, file = null, download = false) {
        const path = file ? `drawing/${file.id}` : "quote";
        return `/nodo/contract/customer-archive/${this.props.record.resId}/${this.data.id}/${version.id}/${path}?company_id=${version.company_id}${download ? "&download=1" : ""}`;
    }

    proofUrl(id, download = false) {
        return `/web/content?model=nodo.contract.agreement&id=${id}&field=signed_file&filename_field=signed_filename${download ? "&download=true" : ""}`;
    }

    isPdf(agreement) {
        return agreement.filename.toLowerCase().endsWith(".pdf");
    }

    comparisonValue(row, side, version) {
        const value = row[side];
        if (row.money && version.quote?.currency) return formatSalesAmount(value, version.quote.currency);
        return value === null || value === false || value === "" ? "—" : value;
    }

    comparisonStatus(row, after) {
        if (row.state === "review") return row.detail;
        if (row.state === "same") return "一致";
        if (row.delta) return `${row.delta > 0 ? "+" : "−"}${formatSalesAmount(Math.abs(row.delta), after.quote.currency)}`;
        return row.detail || "已修改";
    }

    followup() {
        this.props.close();
        return this.props.onFollowup(this.data.id);
    }
}
