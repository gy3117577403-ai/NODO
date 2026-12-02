import { Component, onMounted, onWillUnmount, signal, t, useOnChange, useProps } from "@odoo/owl";
import { loadBundle } from "@web/core/assets";
import { registry } from "@web/core/registry";
import { ExplosionControls } from "@nodo_draw/explosion_controls";

const boxTriangles = [
    [0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7],
    [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
    [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7],
];

function envelopeBox(id, name, lower, upper, color) {
    const [x, y, z] = lower;
    const [right, rear, top] = upper;
    return {
        id, name, group: "body", color, bounds: [lower, upper],
        size: upper.map((coordinate, axis) => coordinate - lower[axis]),
        vertices: [[x, y, z], [right, y, z], [right, rear, z], [x, rear, z],
            [x, y, top], [right, y, top], [right, rear, top], [x, rear, top]],
        triangles: boxTriangles,
    };
}

function cabinetEnvelope(dimensions, kind) {
    const { width, depth, height } = dimensions;
    // These proportions indicate the door seams visually. The only measured geometry is the overall envelope.
    const seam = Math.min(width, height, depth) * 0.015;
    const panelDepth = Math.min(depth / 4, seam * 2);
    const color = [0.72, 0.77, 0.81];
    const parts = [envelopeBox("shell", "柜体外形", [0, panelDepth + seam, 0], [width, depth, height], [0.62, 0.68, 0.72])];
    const doors = kind === "double" ? [[seam, width / 2 - seam / 2], [width / 2 + seam / 2, width - seam]]
        : [[seam, width - seam]];
    doors.forEach(([start, end], index) => {
        parts.push(envelopeBox(`front-${index}`, `门板 ${index + 1}`, [start, 0, seam], [end, panelDepth, height - seam], color));
    });
    return { model: "归档柜体外形参考", dimensions, parameters: { configuration: { kind } }, parts, faces: [], hinge: [0, 0, 0] };
}

class OrderArchiveCabinet extends Component {
    static template = "nodo_contract_draw.OrderArchiveCabinet";
    static components = { ExplosionControls };
    props = useProps({ dimensions: t.object().optional(), kind: t.string().optional(), archive: t.object().optional(),
        selected: t.array(t.string()).optional(), mounts: t.array(t.string()).optional() });
    host = signal.ref();
    status = signal("loading");
    opened = signal(false);
    explosion = signal(0);

    setup() {
        this.reset = 0;
        this.mounted = false;
        onMounted(() => {
            this.mounted = true;
            this.load();
        });
        onWillUnmount(() => {
            this.mounted = false;
            this.request?.abort();
            this.viewer?.dispose();
        });
        useOnChange(() => [this.props.selected?.join("|"), this.props.mounts?.join("|"), this.opened(), this.explosion()],
            () => this.updateView());
    }

    async load() {
        this.request?.abort();
        this.request = new AbortController();
        const { signal } = this.request;
        this.status.set("loading");
        try {
            const { archive, dimensions, kind } = this.props;
            const geometry = archive ? fetch(archive.src, { signal }).then((response) => {
                if (!response.ok) throw Error("归档文件不可用");
                return response.json();
            }) : cabinetEnvelope(dimensions, kind);
            const [, mesh] = await Promise.all([loadBundle("nodo_draw.assets_ae"), geometry]);
            if (!this.mounted || signal.aborted) return;
            this.mesh = mesh;
            this.viewer = window.nodoDrawAE0573.mount(this.host());
            this.updateView();
            this.status.set("ready");
        } catch {
            if (this.mounted && !signal.aborted) this.status.set("error");
        }
    }

    updateView() {
        const mounts = this.props.mounts || [];
        const selected = [...(this.props.selected || [])];
        if (mounts.length && this.mesh) {
            const hosts = this.mesh.parameters.accessories.filter(item => mounts.includes(item.id)).map(item => item.face);
            selected.push(...this.mesh.parts.filter(part => mounts.includes(part.accessoryId)).map(part => part.id),
                ...this.mesh.faces.filter(face => hosts.includes(face.id)).map(face => face.part));
        }
        this.viewer?.update(this.mesh, this.opened(), false, this.reset,
            { explode: this.explosion(), parts: this.props.archive ? { selected } : undefined });
    }

    resetView() {
        this.reset++;
        this.updateView();
    }
}

registry.category("nodoOrderArchive").add("cabinet", OrderArchiveCabinet);
