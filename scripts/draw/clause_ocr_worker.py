"""Read drawing text and its location with local PaddleOCR weights."""

import json
import os
import re
from pathlib import Path
from time import sleep, time

from clause_ocr_height import read_height_annotation


ROOT = Path(__file__).resolve().parents[2] / '.nodo-draw'
EXCHANGE = ROOT / 'exchange' / 'clause-ocr'
MODELS = ROOT / 'clause-ocr' / 'models'


def write_result(path, result):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    temporary.replace(path)


def tile_offsets(length, size, overlap):
    count = max(1, (length - overlap + size - overlap - 1) // (size - overlap))
    return [round(index * max(0, length - size) / max(1, count - 1)) for index in range(count)]


UNCERTAIN_CHARACTERS = (
    (re.compile(r'RAL\s*[0-9OIl]{4}(?![A-Z0-9])', re.I), re.compile(r'RAL\s*\d{4}(?![A-Z0-9])', re.I)),
    (re.compile(r'\d{1,2}[。，,]\s*\d{1,3}(?=\s*(?:mm|毫米))', re.I),
     re.compile(r'\d{1,2}\.\d{1,3}(?=\s*(?:mm|毫米))', re.I)),
)
SIMILAR_CHARACTERS = str.maketrans('0l1,，。', 'oii...')


def comparable_reading(value):
    return re.sub(r'\s+', '', value.casefold()).translate(SIMILAR_CHARACTERS)


def refine_line(ocr, original, label, box):
    # Re-read suspect characters from their original-resolution strip. Keep the
    # first read if the second pass still cannot resolve the literal characters.
    matches = [(match, valid) for pattern, valid in UNCERTAIN_CHARACTERS
               if (match := pattern.search(label)) and not valid.match(label, match.start())]
    if not matches:
        return label
    from PIL import Image
    import numpy as np

    left, top, right, bottom = box
    height = bottom - top
    region = original.crop((max(0, left - height // 4), max(0, top - height // 7),
                            min(original.width, right + height // 4), min(original.height, bottom + height // 7)))
    factor = min(1.6, 1550 / region.width)
    if factor > 1.05:
        region = region.resize((round(region.width * factor), round(region.height * factor)), Image.Resampling.BICUBIC)
    pixels = np.asarray(region.convert('RGB'))[:, :, ::-1].copy()
    prediction = next(iter(ocr.predict(pixels))).json['res']
    for match, valid in reversed(sorted(matches, key=lambda hit: hit[0].start())):
        replacement = next((value[0] for read, score in zip(prediction['rec_texts'], prediction['rec_scores'], strict=True)
                            if score >= .85 and (value := valid.search(read))
                            and comparable_reading(value[0]) == comparable_reading(match[0])), '')
        if replacement:
            label = label[:match.start()] + replacement + label[match.end():]
    return label


def page_lines(ocr, path, ready, deadline, heartbeat):
    from PIL import Image
    import numpy as np

    lines = []
    with Image.open(path) as original:
        width, height = original.size
        # Start at the bottom where drawing notes and title blocks are often printed.
        # All tiles are eligible, including text elsewhere on the sheet.
        for top in reversed(tile_offsets(height, 1800, 240)):
            for left in tile_offsets(width, 1800, 240):
                if not ready.exists() or time() >= deadline:
                    return {'lines': lines, 'complete': False}
                heartbeat.touch()
                crop = original.crop((left, top, min(left + 1800, width), min(top + 1800, height)))
                pixels = np.asarray(crop.convert('RGB'))[:, :, ::-1].copy()
                prediction = next(iter(ocr.predict(pixels))).json['res']
                for label, score, (x0, y0, x1, y1) in zip(
                    prediction['rec_texts'], prediction['rec_scores'], prediction['rec_boxes'], strict=True,
                ):
                    x0, y0 = max(0, x0 + left), max(0, y0 + top)
                    x1, y1 = min(width, x1 + left), min(height, y1 + top)
                    if label.strip() and x1 > x0 and y1 > y0:
                        text = refine_line(ocr, original, label.strip(), (x0, y0, x1, y1))
                        lines.append({'text': text, 'score': float(score),
                                      'rect': [x0 / width, y0 / height, (x1 - x0) / width, (y1 - y0) / height]})
                write_result(path.with_name('partial.json'), {'lines': lines, 'complete': False})
    return {'lines': lines, 'complete': True}


def main():
    os.environ['PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK'] = 'True'
    from paddleocr import PaddleOCR
    from PIL import Image

    detector = 'PP-OCRv5_mobile_det'
    recognizer = 'PP-OCRv5_mobile_rec'
    ocr = PaddleOCR(
        text_detection_model_name=detector, text_detection_model_dir=str(MODELS / (detector + '_infer')),
        text_recognition_model_name=recognizer, text_recognition_model_dir=str(MODELS / (recognizer + '_infer')),
        device='cpu', cpu_threads=2, enable_mkldnn=False,
        use_doc_orientation_classify=False, use_doc_unwarping=False, use_textline_orientation=False,
        text_det_limit_side_len=1600, text_det_limit_type='max', text_rec_score_thresh=0.50,
    )
    # Initialize native operators before telling the application that the worker is ready.
    import numpy as np
    list(ocr.predict(np.full((64, 128, 3), 255, dtype='uint8')))
    EXCHANGE.mkdir(parents=True, exist_ok=True)
    heartbeat = EXCHANGE / 'worker.json'
    print('PaddleOCR ready', flush=True)
    while True:
        heartbeat.touch()
        for request in EXCHANGE.glob('request-*'):
            ready = request / 'ready'
            result = request / 'result.json'
            try:
                if not ready.is_file() or result.exists():
                    continue
                height_page = request / 'height.png'
                if height_page.is_file():
                    if time() - ready.stat().st_mtime <= 8:
                        evidence = json.loads((request / 'evidence.json').read_text(encoding='utf-8'))
                        height = read_height_annotation(ocr, height_page, evidence['width_rect'])
                        write_result(result, {'height': height})
                    continue
                page = request / 'page.png'
                if page.is_file():
                    expires_at = ready.stat().st_mtime + 27
                    if time() < expires_at:
                        write_result(result, page_lines(ocr, page, ready, expires_at - 1, heartbeat))
                    continue
                if time() - ready.stat().st_mtime > 8:
                    continue
                crop = request / 'crop.png'
                prediction = next(iter(ocr.predict(str(crop)))).json['res']
                lines = [line.strip() for line in prediction['rec_texts'] if line.strip()]
                if not lines:
                    # Tall crops may be an unrotated sheet. Retry on the crop only.
                    with Image.open(crop) as raw_crop:
                        if raw_crop.height > 2 * raw_crop.width:
                            rotated = np.asarray(raw_crop.convert('RGB').transpose(Image.Transpose.ROTATE_90))[:, :, ::-1].copy()
                            prediction = next(iter(ocr.predict(rotated))).json['res']
                            lines = [line.strip() for line in prediction['rec_texts'] if line.strip()]
                scores = prediction['rec_scores']
                notice = ''
                if not lines:
                    notice = '框内未读到文字，可编辑这条内容或重新框取。'
                elif min(scores, default=1) < 0.8:
                    notice = '部分文字需要对照原图核对。'
                write_result(result, {'text': '\n'.join(lines), 'notice': notice})
            except FileNotFoundError:
                # The caller may have finished or timed out while the crop was processing.
                continue
            except Exception as error:
                print(type(error).__name__, str(error), flush=True)
                if ready.exists():
                    try:
                        write_result(result, {'text': '', 'notice': '本机文字识别未完成，可手工编辑或重新框取。'})
                    except FileNotFoundError:
                        pass
        sleep(0.15)


if __name__ == '__main__':
    main()
