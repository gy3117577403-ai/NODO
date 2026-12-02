"""Read a height mark whose dimension line spans the front view's outer edges."""

import re
from collections import namedtuple

import cv2
import numpy as np


Line = namedtuple('Line', 'position start end')
MARK = re.compile(r'(\d{1,6}(?:\.\d{1,2})?)\s*(?:mm|毫米)?', re.IGNORECASE)


def _lines(ink, *, horizontal, length):
    kernel = np.ones((1, length) if horizontal else (length, 1), np.uint8)
    mask = cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel)
    contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        x, y, width, height = cv2.boundingRect(contour)
        if horizontal and width >= length and height <= length * .1:
            yield Line(y + height // 2, x, x + width)
        if not horizontal and height >= length and width <= length * .1:
            yield Line(x + width // 2, y, y + height)


def _cover(lines, edge, left, right, tolerance):
    return any(abs(line.position - edge) <= tolerance and line.start <= left + tolerance
               and line.end >= right - tolerance for line in lines)


def _height_strips(gray, width_rect):
    height, width = gray.shape
    x, y, w, h = width_rect
    mark_width, mark_height = round(w * width), round(h * height)
    center_x, center_y = round((x + w / 2) * width), round((y + h / 2) * height)
    minimum = max(16, mark_height * 3)
    ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    horizontal = list(_lines(ink, horizontal=True, length=minimum))
    width_lines = [line for line in horizontal if mark_height / 3 < abs(line.position - center_y) <= 2 * mark_height
                   and line.start + mark_width <= center_x <= line.end - mark_width
                   and line.end - line.start >= 4 * mark_width]
    if not width_lines:
        return []
    dimension = min(width_lines, key=lambda line: abs(line.position - center_y))
    left, right = dimension.start, dimension.end
    width_span = right - left
    tolerance = max(4, round(mark_height * .26))
    vertical = list(_lines(ink, horizontal=False, length=max(minimum, round(width_span * .19))))
    # The body lies on the other side of the width line from its printed number.
    below = dimension.position > center_y
    body_edges = [line for line in vertical if (
        0 < (line.start - dimension.position if below else dimension.position - line.end) <= width_span * .65
    )]
    pairs = {((a.start + b.start) // 2, (a.end + b.end) // 2)
             for a in body_edges if abs(a.position - left) <= tolerance
             for b in body_edges if abs(b.position - right) <= tolerance
             and abs(a.start - b.start) <= tolerance and abs(a.end - b.end) <= tolerance}
    strips = set()
    for top, bottom in sorted(pairs):
        if not all(_cover(horizontal, edge, left, right, tolerance) for edge in (top, bottom)):
            continue
        center = (top + bottom) // 2
        half = min(round((bottom - top) * .22), 2 * mark_width)
        for line in vertical:
            if not (abs(line.start - top) <= tolerance and abs(line.end - bottom) <= tolerance):
                continue
            edge = left if line.position < left else right
            distance = abs(line.position - edge)
            if not tolerance < distance < width_span * .42 or left <= line.position <= right:
                continue
            endpoints = sorted((edge, line.position))
            if not all(_cover(horizontal, end, *endpoints, tolerance) for end in (top, bottom)):
                continue
            # Read only the strips beside the linked line. An inner height such as
            # 220 has different endpoints even if its digits sit right beside 240.
            band = max(8, round(mark_height * 1.15))
            for start, end in ((line.position - band, line.position - 1), (line.position + 2, line.position + band)):
                strips.add((max(0, start), max(0, center - half), min(width, end), min(height, center + half)))
    return sorted(strips)


def _read_strips(ocr, image, strips):
    reads = []
    for left, top, right, bottom in strips:
        pixels = image[top:bottom, left:right]
        if min(pixels.shape[:2]) < 5:
            continue
        for clockwise in (True, False):
            turned = cv2.rotate(pixels, cv2.ROTATE_90_CLOCKWISE if clockwise else cv2.ROTATE_90_COUNTERCLOCKWISE)
            factor = max(1, min(3, 95 / turned.shape[0]))
            scaled = cv2.resize(turned, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
            prediction = next(iter(ocr.predict(scaled))).json['res']
            for text, score, (x0, y0, x1, y1) in zip(
                prediction['rec_texts'], prediction['rec_scores'], prediction['rec_boxes'], strict=True,
            ):
                mark = MARK.fullmatch(text.strip())
                if not mark or float(mark[1]) <= 0 or score < .88 or x1 - x0 < 1.2 * (y1 - y0):
                    continue
                if clockwise:
                    x, y = left + y0 / factor, bottom - x1 / factor
                else:
                    x, y = right - y1 / factor, top + x0 / factor
                reads.append((mark[1], float(score), (x, y, (y1 - y0) / factor, (x1 - x0) / factor)))
    return reads


def read_height_annotation(ocr, path, width_rect):
    image = cv2.imread(str(path))
    if image is None:
        return None
    x, y, w, h = width_rect
    sideways = w * image.shape[1] < h * image.shape[0]
    if sideways:
        image = cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)
        width_rect = (1 - y - h, x, h, w)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    strips = _height_strips(gray, width_rect)
    if not 1 <= len(strips) <= 4:
        return None
    readings = _read_strips(ocr, image, strips)
    if len({float(value) for value, _, _ in readings}) != 1:
        return None
    value, _score, (x, y, w, h) = max(readings, key=lambda row: row[1])
    height, width = gray.shape
    rect = [x / width, y / height, w / width, h / height]
    if sideways:
        x, y, w, h = rect
        rect = [y, 1 - x - w, h, w]
    return {'text': value, 'rect': rect}
