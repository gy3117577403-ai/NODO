export const aeDoors = [
    { key: "single", label: "AE 单开门" },
    { key: "double", label: "AE 双开门" },
];

export const visionFields = new Set([
    "width_mm", "depth_mm", "height_mm", "cabinet_height_mm", "overall_height_mm", "base_height_mm",
    "material", "thickness_mm", "coating", "display_color",
]);

const definitions = {
    width_mm: { label: "宽度", unit: "mm", local: ["width_mm"], model: ["width_mm"], editor: "number" },
    depth_mm: { label: "深度", unit: "mm", local: ["depth_mm"], model: ["depth_mm"], editor: "number" },
    height_mm: { label: "柜体高", unit: "mm", local: ["cabinet_height", "height_mm", "total_height"],
        model: ["cabinet_height_mm", "height_mm", "overall_height_mm"], editor: "number" },
    quantity: { label: "台数", unit: "台", editor: "number" },
    material: { label: "箱体材质", model: ["material"], editor: "choice" },
    thickness_mm: { label: "箱体板厚", unit: "mm", model: ["thickness_mm"], editor: "number" },
    coating_type: { label: "表面处理", model: ["coating"], editor: "choice" },
    display_color: { label: "色号", model: ["display_color"], editor: "text" },
};

const coatingLabels = { orange: "橘纹", gloss: "平光", none: "不喷塑" };
const localLabels = { total_height: "外形总高", cabinet_height: "柜体标注", height_mm: "图示高度" };
const formatter = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 3 });

export function drawingFieldSources(data) {
    const saved = data.drawing_field_sources || {};
    return { fields: saved.fields || {}, accessories: saved.accessories || [] };
}

export function sameDrawingFieldValue(key, first, second) {
    if (key === "display_color") {
        const code = (value) => String(value).match(/RAL\s*-?\s*(\d{4})(?!\d)/i)?.[1];
        const reference = code(first);
        if (reference && code(second)) return reference === code(second);
    }
    return String(first ?? "").trim().toUpperCase() === String(second ?? "").trim().toUpperCase();
}

export function specificationValue(value) {
    return typeof value === "number" ? formatter.format(value) : value || "";
}

function localEvidence(assist, key, definition) {
    if (!definition.local) return [];
    const axis = assist.axes.find((entry) => entry.key === key);
    const options = [];
    for (const [role, box] of Object.entries(assist.state.boxes)) {
        for (const token of box.tokens || []) {
            const chosen = role === assist.role(axis) && token.id === assist.token(axis)?.id;
            if (!definition.local.includes(token.dimension_key) && !chosen) continue;
            options.push({
                key: 'local-' + role + '-' + token.id, role, token, chosen,
                label: localLabels[token.dimension_key] || definition.label,
                page: box.page, value: token.value, unit: definition.unit,
            });
        }
    }
    return options;
}

function modelEvidence(runs, fields) {
    const seen = new Set();
    const options = [];
    for (const run of runs) {
        for (const item of run.items) {
            if (!fields?.includes(item.field)) continue;
            if (run.mode === "page" && ["paddle", "pdf"].includes(item.reader) && item.decision !== "apply") continue;
            const key = JSON.stringify([item.field, item.value, item.unit, item.status, item.part, run.page]);
            if (seen.has(key)) continue;
            seen.add(key);
            const value = item.candidate ?? item.value;
            const displayValue = item.field === "coating" ? coatingLabels[value] || value : value;
            options.push({
                key: 'vision-' + run.id + '-' + item.id, run, item, page: run.page,
                label: item.label, value, displayValue, unit: item.unit,
                excerpt: item.text && item.text !== String(displayValue) ? item.text : "",
                pending: !item.decision, sourceLabel: { pdf: "PDF 文字层", paddle: "本机 PaddleOCR" }[item.reader] ||
                    (run.provider === "openai" || run.model ? "OpenAI" : undefined),
            });
        }
    }
    return options;
}

export function drawingSpecifications(assist, independentBase) {
    const { record, vision } = assist;
    const data = record.data;
    const reviewed = data.ae_selection_data?.reviewed || [];
    const sources = drawingFieldSources(data).fields;
    const entries = {};
    for (const [key, definition] of Object.entries(definitions)) {
        const current = data[key] || "";
        const local = localEvidence(assist, key, definition);
        const candidates = modelEvidence(vision.runs, definition.model);
        const capture = definition.model ? sources[key] : null;
        const chosen = local.find((option) => option.chosen) || candidates.find((option) =>
            option.item.decision === "apply" && sameDrawingFieldValue(key, option.item.reviewed_value ?? option.item.candidate, current));
        const read = candidates.find((option) => option.pending && option.item.status === "explicit") ??
            candidates.find((option) => option.pending) ?? local[0];
        const alreadyConfirmed = Boolean(current && (reviewed.includes(key) || data.state === "confirmed" || chosen ||
            capture?.accepted && sameDrawingFieldValue(key, capture.value, current) || key === "quantity"));
        const evidence = alreadyConfirmed ? chosen || read : read || chosen;
        const basis = evidence?.item?.field || evidence?.token?.dimension_key;
        const heightNeedsCheck = key === "height_mm" && Boolean(data.base_height_mm || independentBase ||
            evidence?.item?.text?.includes("含底座") || vision.hasBaseEvidence) &&
            !reviewed.includes(key) && !capture?.accepted && data.state !== "confirmed" &&
            (basis !== "cabinet_height_mm" && basis !== "cabinet_height");
        const choice = definition.editor === "choice";
        const suggestedChoice = choice && !alreadyConfirmed && read?.item?.candidate != null ? read.value : "";
        const value = choice ? suggestedChoice || current : current || read?.value || "";
        const conflict = heightNeedsCheck || (!alreadyConfirmed && current && read?.item?.status === "explicit" &&
            read.value && !sameDrawingFieldValue(key, current, read.value));
        const status = conflict ? "conflict" : value ? alreadyConfirmed ? "confirmed" : "pending" : "empty";
        entries[key] = {
            ...definition, key, editKey: key, editValue: current, editUnit: definition.unit,
            value: key === "coating_type" ? coatingLabels[value] || value : value,
            currentLabel: key === "coating_type" ? coatingLabels[current] || current : current,
            evidence, options: [...local, ...candidates], capture, status, heightNeedsCheck, conflict,
            statusLabel: { conflict: "需核对", confirmed: "已确认", pending: "待确认", empty: "待填写" }[status],
        };
    }
    return entries;
}
