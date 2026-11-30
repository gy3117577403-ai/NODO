import {signal} from "@odoo/owl";
import {patch} from "@web/core/utils/patch";
import {Workbench} from "@nodo_draw/workbench";

const hiddenForInspection = new Set(["door_right", "wrap", "mount"]);

function posedPart(part, released, angle, hinge) {
    const cam = released && part.cam_pivot;
    const lift = released ? part.retraction || 0 : 0;
    const swung = angle && part.group === "door_right";
    if (!cam && !lift && !swung) return part;
    const [px, py] = hinge;
    const cos = Math.cos(angle), sin = Math.sin(angle);
    const low = [Infinity, Infinity, Infinity], high = [-Infinity, -Infinity, -Infinity];
    const vertices = part.vertices.map(([x, y, z]) => {
        if (cam) [x, z] = [cam[0] + z - cam[1], cam[1] - x + cam[0]];
        if (swung) [x, y] = [px + (x - px) * cos - (y - py) * sin, py + (x - px) * sin + (y - py) * cos];
        const point = [x, y, z + lift];
        for (let i = 0; i < 3; i++) {
            low[i] = Math.min(low[i], point[i]);
            high[i] = Math.max(high[i], point[i]);
        }
        return point;
    });
    return {...part, vertices, bounds:[low, high], size:high.map((max, i) => max - low[i])};
}

export function lockTrialModel(mesh, released, angle, inspection) {
    if (!mesh) return null;
    let parts = mesh.parts;
    if (inspection === "hole") {
        parts = mesh.lockInspection.filter(part => part.id === "trial-section-door_right");
    } else if (inspection && mesh.lockInspection.length) {
        parts = [...mesh.lockInspection, ...parts.filter(part => part.id.startsWith("trial-"))];
    } else if (inspection) {
        parts = parts.filter(part => !hiddenForInspection.has(part.id));
    }
    const hinge = [mesh.dimensions.width - mesh.hinge[0], mesh.hinge[1]];
    const radians = angle * Math.PI / 180;
    return {...mesh, parts:parts.map(part => posedPart(part, released, radians, hinge))};
}

patch(Workbench.prototype, {
    setup() {
        super.setup(...arguments);
        this.trialPose = signal({released:false, angle:0, inspection:true});
    },
    lockTrial() {
        return this.doc()?.bom?.lock_trial;
    },
    async loadDesign(id) {
        const loaded = await super.loadDesign(id);
        if (loaded && this.lockTrial()) {
            this.trialPose.set({released:false, angle:0, inspection:true});
            this.fitView();
        }
        return loaded;
    },
    ensureDraftPreview() {
        if (!this.lockTrial()) return super.ensureDraftPreview(...arguments);
    },
    lockMountEnabled(form) {
        return !this.lockTrial() && super.lockMountEnabled(form);
    },
    setTrialPosition(released, angle) {
        const pose = this.trialPose();
        const inspection = this.lockTrial()?.work_offset && released && angle > 0 ? false : pose.inspection;
        this.trialPose.set({...pose, released, angle, inspection});
        if (inspection !== pose.inspection) this.fitView();
    },
    slideTrialDoor(value) {
        this.setTrialPosition(true, Number(value));
    },
    toggleTrialInspection() {
        this.trialPose.set({...this.trialPose(), inspection:!this.trialPose().inspection});
        this.fitView();
    },
    toggleTrialHole() {
        const pose = this.trialPose();
        this.trialPose.set({...pose, inspection:pose.inspection === "hole" ? true : "hole"});
        this.fitView();
    },
    threeDisplayModel(mesh) {
        if (!this.lockTrial()) return super.threeDisplayModel(mesh);
        const pose = this.trialPose();
        if (this.trialScene?.mesh !== mesh || this.trialScene.pose !== pose) {
            const {released, angle, inspection} = pose;
            this.trialScene = {mesh, pose, model:lockTrialModel(mesh, released, angle, inspection)};
        }
        return this.trialScene.model;
    },
    threeDisplayOrientation(orientation) {
        if (this.lockTrial()?.height === 800 && this.trialPose().inspection) {
            return {view:this.trialPose().inspection === "hole" ? "front" : "rear"};
        }
        return super.threeDisplayOrientation(orientation);
    },
    previewNote() {
        if (this.lockTrial()) {
            const view = this.trialPose().inspection;
            return view === "hole" ? "方孔观察 · 右门局部" : view ? "机构观察 · 隐去遮挡板件" : "锁具试装";
        }
        return super.previewNote(...arguments);
    },
});
