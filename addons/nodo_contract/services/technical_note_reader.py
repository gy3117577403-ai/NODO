import json
import re
import subprocess
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep, time
from xml.etree import ElementTree

from PIL import Image

from .drawing_reader import rotate_rect


EXCHANGE = Path('/mnt/nodo-draw/clause-ocr')
NOTE_LIMIT = 2000


def _pdf_layout(content, page):
    parsed = subprocess.run(
        ['pdftotext', '-f', str(page), '-l', str(page), '-cropbox', '-bbox-layout', '-', '-'],
        input=content, capture_output=True, check=True, timeout=3,
    )
    return ElementTree.fromstring(parsed.stdout).find('.//{*}page')


def _pdf_text(content, page, rect):
    layout = _pdf_layout(content, page)
    if layout is None:
        return ''
    width, height = float(layout.get('width')), float(layout.get('height'))
    left, top, span_x, span_y = rect
    lines = []
    for line in layout.iterfind('.//{*}line'):
        words = []
        for word in line.iterfind('{*}word'):
            x = (float(word.get('xMin')) + float(word.get('xMax'))) / (2 * width)
            y = (float(word.get('yMin')) + float(word.get('yMax'))) / (2 * height)
            if left <= x <= left + span_x and top <= y <= top + span_y:
                words.append(''.join(word.itertext()))
        if words:
            lines.append(' '.join(words))
    text = '\n'.join(lines).strip()
    return text if re.search(r'[^\W\d_]', text) and '\ufffd' not in text else ''


def _render_crop(content, page, rect, rotation):
    rendered = subprocess.run(
        ['pdftoppm', '-f', str(page), '-l', str(page), '-singlefile',
         '-scale-to', '4600', '-cropbox', '-png', '-'],
        input=content, capture_output=True, check=True, timeout=5,
    )
    with Image.open(BytesIO(rendered.stdout)) as image:
        x, y, width, height = rect
        crop = image.crop((int(x * image.width), int(y * image.height),
                           round((x + width) * image.width), round((y + height) * image.height)))
    turns = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}
    return crop.transpose(turns[rotation]) if rotation else crop


def worker_ready():
    try:
        return time() - (EXCHANGE / 'worker.json').stat().st_mtime <= 15
    except OSError:
        return False


def paddle_request(image, filename, seconds, exchange=EXCHANGE, *, evidence=None):
    # Only rendered pixels enter the project-local exchange.
    with TemporaryDirectory(prefix='request-', dir=exchange) as folder:
        request = Path(folder)
        image.save(request / filename)
        if evidence is not None:
            (request / 'evidence.json').write_text(json.dumps(evidence), encoding='utf-8')
        (request / 'ready').touch()
        deadline = monotonic() + seconds
        result = request / 'result.json'
        while monotonic() < deadline:
            if result.is_file():
                return json.loads(result.read_text(encoding='utf-8'))
            sleep(0.08)
        partial = request / 'partial.json'
        if filename == 'page.png' and partial.is_file():
            return json.loads(partial.read_text(encoding='utf-8'))
    return None


def _paddle_text(crop, exchange=EXCHANGE):
    value = paddle_request(crop, 'crop.png', 8, exchange)
    if value is not None:
        return value['text'], value.get('notice', '')
    return '', '本机文字识别等待超时，可编辑这条内容或重新框取。'


def read_note_region(content, page, rect, rotation):
    baseline = tuple(round(value, 9) for value in rotate_rect(rect, (-rotation) % 360))
    try:
        text = _pdf_text(content, page, baseline)
    except (OSError, ValueError, subprocess.SubprocessError, ElementTree.ParseError):
        text = ''
    if text:
        return baseline, 'pdf', text[:NOTE_LIMIT], ''
    if not worker_ready():
        return baseline, 'manual', '', '本机文字识别服务未就绪，可先编辑这条内容，选区会保留。'
    try:
        crop = _render_crop(content, page, baseline, rotation)
        text, notice = _paddle_text(crop)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        text, notice = '', '本机文字识别未完成，可编辑这条内容或重新框取。'
    return baseline, 'paddle' if text else 'manual', text[:NOTE_LIMIT], notice
