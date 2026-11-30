const axis = (v, n) => [
    v[1] * n[2] - v[2] * n[1],
    v[2] * n[0] - v[0] * n[2],
    v[0] * n[1] - v[1] * n[0],
];

export function currentRightDoor(cabinet, spec) {
    if (cabinet?.parameters?.configuration?.templateId !== "AE-DOUBLE-02" ||
        !["width", "height", "depth"].every(key => cabinet.dimensions[key] === spec[key])) return null;
    return cabinet.faces.find(face => face.id === "door_right") ?? null;
}

// The Blender model's +Y is up and +Z faces the user. Right door U points
// towards the seam, so using it for source +X would reflect the lock.
export function withDoorLock(cabinet, face, source, mount) {
    const host = cabinet.parts.find(part => part.id === face.part && part.group === "door_right");
    if (!host || source.units !== "mm" || !Array.isArray(source.parts) || face.id !== mount.face) return null;
    const xAxis = axis(face.vAxis, face.normal);
    const u = face.width - mount.seam_inset;
    const v = face.height / 2;
    const origin = face.origin.map((value, i) => value + u * face.uAxis[i] + v * face.vAxis[i]);
    const parts = [];
    for (const part of source.parts) {
        if (mount.face_only && part.bounds[0][2] < -0.0001) continue;
        const low = [Infinity, Infinity, Infinity];
        const high = [-Infinity, -Infinity, -Infinity];
        const vertices = part.vertices.map(([x, y, z]) => origin.map((value, i) => {
            const coordinate = value + x * xAxis[i] + (y - mount.source_y) * face.vAxis[i] + z * face.normal[i];
            low[i] = Math.min(low[i], coordinate);
            high[i] = Math.max(high[i], coordinate);
            return coordinate;
        }));
        parts.push({...part, id:`aux-lock:${mount.code}:${part.id}`, group:host.group,
            vertices, bounds:[low, high], size:high.map((value, i) => value - low[i])});
    }
    return parts.length ? {...cabinet, parts:[...cabinet.parts, ...parts]} : null;
}
