import { Component, proxy, signal, t, useProps } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { useService } from "@web/core/utils/hooks";
import { usePopover } from "@web/core/popover/popover_hook";

export class DrawingTechnicalNoteMenu extends Component {
    static template = "nodo_contract.DrawingTechnicalNoteMenu";
    props = useProps({ frame: t.function(), edit: t.function().optional(), remove: t.function().optional(),
        frameLabel: t.string().optional() });
}

class DrawingTechnicalNoteEditor extends Component {
    static template = "nodo_contract.DrawingTechnicalNoteEditor";
    static components = { Dialog };
    props = useProps({ note: t.object(), apply: t.function(), close: t.function() });

    setup() {
        this.text = signal(this.props.note.text);
        this.state = proxy({ saving: false, error: "" });
    }

    async save() {
        if (this.state.saving) return;
        const text = this.text().trim();
        if (!text) {
            this.state.error = "请填写技术要求。";
            return;
        }
        this.state.saving = true;
        try {
            await this.props.apply(text);
            this.props.close();
        } catch (error) {
            this.state.error = error.data?.message || error.message || "编辑内容未应用，请重试。";
        } finally {
            this.state.saving = false;
        }
    }
}

export class DrawingTechnicalNotes extends Component {
    static template = "nodo_contract.DrawingTechnicalNotes";
    props = useProps({ assist: t.object(), showOriginal: t.function() });

    setup() {
        this.dialog = useService("dialog");
        this.menu = usePopover(DrawingTechnicalNoteMenu, { position: "bottom-end" });
        this.state = proxy({ historyOpen: false, history: [], loading: false, error: "", deletedOpen: false, undo: null });
    }

    get assist() { return this.props.assist; }
    get allNotes() { return this.assist.record.data.technical_notes || []; }
    get notes() { return this.allNotes.filter((note) => !note.deleted); }
    get deletedNotes() { return this.allNotes.filter((note) => note.deleted); }

    openMenu(event, note) {
        if (!this.assist.editable) return;
        event.preventDefault();
        event.stopPropagation();
        this.menu.close();
        this.menu.open(event.currentTarget, {
            frame: () => this.frame(),
            ...(note && { edit: () => this.edit(note), remove: () => this.setDeleted(note, true) }),
        });
    }

    frame() {
        this.menu.close();
        if (this.assist.activeTool !== "technical") this.assist.chooseTool("technical");
    }

    edit(note) {
        this.menu.close();
        this.dialog.add(DrawingTechnicalNoteEditor, {
            note,
            apply: (text) => this.updateNote(note, { text }),
        });
    }

    updateNote(note, changes) {
        return this.assist.updateSourceDraft(() => ({
            technical_notes: this.allNotes.map((entry) => entry.id === note.id ? { ...entry, ...changes } : entry),
        }));
    }

    async setDeleted(note, deleted) {
        if (!this.assist.editable) return;
        this.menu.close();
        try {
            await this.updateNote(note, { deleted });
            this.state.undo = deleted ? note : null;
            this.assist.state.noteNotice = "";
            if (deleted && this.focused(note)) {
                this.assist.vision.state.focus = null;
                this.assist.emit();
            }
        } catch (error) {
            this.assist.state.noteNotice = error.data?.message || error.message || "条款修改未完成，请重试。";
        }
    }

    focused(note) { return this.assist.vision.state.focus?.itemId === note.id; }

    source(note) {
        return { pdf: "PDF 文字层", paddle: "本机 PaddleOCR", manual: "手工录入" }[note.source];
    }

    status(note) {
        if (!note.text) return "待填写";
        if (note.text !== note.raw) return "已编辑";
        return note.source === "paddle" ? "待核对" : "已取文";
    }

    async toggleHistory() {
        this.state.historyOpen = !this.state.historyOpen;
        if (!this.state.historyOpen || this.state.loading) return;
        this.state.loading = true;
        this.state.error = "";
        try {
            const { orm, record } = this.assist;
            this.state.history = await orm.call(record.resModel, "get_technical_note_history", [[record.resId]]);
        } catch (error) {
            this.state.error = error.data?.message || "历史图纸未能加载，请重试。";
        } finally {
            this.state.loading = false;
        }
    }
}
