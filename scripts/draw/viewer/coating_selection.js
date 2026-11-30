import {BufferAttribute, BufferGeometry, Color, EdgesGeometry, Float32BufferAttribute, LineBasicMaterial, LineSegments} from "three";

export function pickCoatingFace(ray, objects) {
    const visible = objects.filter(object => object.group.visible);
    const [hit] = ray.intersectObjects(visible.map(object => object.mesh), false);
    if (!hit || hit.faceIndex == null) return "";
    const owner = visible.find(object => object.mesh === hit.object);
    return owner.part.coatingFaces?.find(range => range.start <= hit.faceIndex && hit.faceIndex < range.end)?.id ?? "";
}

function outlineOf(geometry, range, material) {
    const face = new BufferGeometry();
    face.setAttribute("position", geometry.getAttribute("position"));
    face.setIndex(new BufferAttribute(geometry.index.array.slice(range.start * 3, range.end * 3), 1));
    const outline = new LineSegments(new EdgesGeometry(face, 180), material);
    face.dispose();
    outline.renderOrder = 4;
    return outline;
}

export function createCoatingColors(objects) {
    const materials = {
        selected: new LineBasicMaterial({color: 0x27846e, depthWrite: false}),
        focus: new LineBasicMaterial({color: 0xa67b37, depthWrite: false}),
        candidate: new LineBasicMaterial({color: 0x438ca8, depthWrite: false}),
    };
    const plates = objects.filter(object => object.part.coatingFaces?.length);
    const outlines = new Map();
    let previous;
    return {
        update(options) {
            if (!options || options === previous) return;
            previous = options;
            const selected = new Set(options.faces);
            const candidates = new Set(options.candidates);
            for (const {geo, mat, group, part} of plates) {
                mat.color.setHex(0xffffff);
                mat.polygonOffset = true;
                mat.polygonOffsetFactor = 1;
                mat.polygonOffsetUnits = 1;
                let colors = geo.getAttribute("color");
                if (!colors) {
                    colors = new Float32BufferAttribute(new Float32Array(geo.attributes.position.count * 3), 3);
                    geo.setAttribute("color", colors);
                    mat.vertexColors = true;
                    mat.needsUpdate = true;
                }
                const base = new Color(...part.color);
                for (const range of part.coatingFaces) {
                    const {id, start, end} = range;
                    const tone = options.colors?.[id] === undefined ? base : new Color(options.colors[id]);
                    for (let index = start * 3; index < end * 3; index++) {
                        colors.setXYZ(geo.index.array[index], tone.r, tone.g, tone.b);
                    }
                    const material = options.focus === id ? materials.focus :
                        candidates.has(id) ? materials.candidate : selected.has(id) ? materials.selected : null;
                    let line = outlines.get(id);
                    if (material && !line) {
                        line = outlineOf(geo, range, material);
                        group.add(line);
                        outlines.set(id, line);
                    }
                    if (line) {
                        line.visible = Boolean(material);
                        if (material) line.material = material;
                    }
                }
                colors.needsUpdate = true;
            }
        },
        dispose() {
            for (const line of outlines.values()) {
                line.removeFromParent();
                line.geometry.dispose();
            }
            for (const material of Object.values(materials)) material.dispose();
        },
    };
}
