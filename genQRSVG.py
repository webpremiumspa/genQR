#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SVG card sheet generator for Power Automate + Azure Container Apps.

This module is intentionally API-oriented: it does not read a local CSV and it
does not write output files. The caller provides rows and an SVG template, and
receives the generated SVGs (sheets plus one per card) and the QR numbers
used on each card.
"""

from __future__ import annotations

import io
import os
import re
import secrets
from pathlib import Path
from typing import Any, NamedTuple

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import qrcode
from qrcode.image.svg import SvgPathImage
from PySide6.QtCore import QPointF
from PySide6.QtGui import (
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QGuiApplication,
    QPainterPath,
)


BASE_DIR = Path(__file__).resolve().parent

QR_COLOR = os.getenv("SVG_QR_COLOR", "#400080")
TEXT_COLOR = os.getenv("SVG_TEXT_COLOR", "#400080")
BASE_QR_URL = os.getenv(
    "BASE_QR_URL",
    "https://www.anticaidas.cl/consultaRegistroQR.php?LlaveQR=",
)

# Medidas en milimetros. Cada template mide lo que dice su viewBox: la tarjeta
# de corte mas 2 mm de margen por lado, para que las lineas de corte de
# tarjetas vecinas no se toquen en la hoja (234 x 44 la tarjeta de 230 x 40,
# 84 x 144 las de punto de anclaje de 80 x 140).
# La hoja lleva las tarjetas que caben en SHEET_MAX_W x SHEET_MAX_H:
# 1 x 9 de 234 x 44 (396 mm de alto, en la mesa de 400), 2 x 2 de 84 x 144.
CARD_W_MM, CARD_H_MM = 234.0, 44.0  # solo si el template no trae viewBox
SHEET_MAX_W_MM, SHEET_MAX_H_MM = 234.0, 400.0
# Tarjetas por llamada; se reparten en varias hojas. Es tambien el tope de
# registros, salvo en los formatos que generan mas de una tarjeta por registro
# (poste + retractil: 50 registros).
MAX_CARDS = 100

DEFAULT_SHEET_PREFIX = "tarjetas_anticaidas"

REQUIRED_COLUMNS = ("CLIENTE", "CODPRY", "FECHA", "TIPO_SISTEMA")
COLUMN_ALIASES = {
    "CLIENTE": "CLIENTE",
    "CODPRY": "CODPRY",
    "COD_PRY": "CODPRY",
    "FECHA": "FECHA",
    "TIPO_SISTEMA": "TIPO_SISTEMA",
    "TIPOSISTEMA": "TIPO_SISTEMA",
    "TIPO_DE_SISTEMA": "TIPO_SISTEMA",
    "NUM_QR": "NUM_QR",
    "NUMQR": "NUM_QR",
    "NUM_QR_RETRACTIL": "NUM_QR_RETRACTIL",
    "NUMQR_RETRACTIL": "NUM_QR_RETRACTIL",
    "NUMERO": "NUMERO",
    "NUM": "NUMERO",
    "N_TARJETA": "NUMERO",
    "NTARJETA": "NUMERO",
}

# Text to paths.
FONT_DIR = Path(os.getenv("SVG_FONT_DIR", str(BASE_DIR / "fonts")))
FONT_FILES = [
    name.strip()
    for name in os.getenv("SVG_FONT_FILES", "Arial CE Regular.ttf").split(";")
    if name.strip()
]
FONT_FAMILY: str | None = None
FONT_LOADED = False

# Los contornos se piden a Qt con este cuerpo (px) y luego se escalan a mm,
# para no depender del redondeo a pixeles enteros en textos de 2-3 mm.
GLYPH_EM = 1000

# Cuerpo de fuente (mm) si el <text> del template no trae font-size.
FONT_MM = {
    "TXT_CLIENTE": 2.74,
    "TXT_CODPRY": 2.74,
    "TXT_FECHA": 2.74,
    "TXT_TIPOSISTEMA": 2.74,
    "NUM_QR": 2.13,
    "TXT_NUMERO": 3.53,
}

FORCE_UPPERCASE = True
TEXT_OUTLINE_ONLY = True
TEXT_STROKE_MM = 0.1

# Factor de ancho por campo. Si el <text> trae data-max-width y el texto no
# cabe, se angosta mas hasta que quepa (asi un cliente largo no pisa el QR).
CONDENSE_X_MAP = {
    "TXT_CLIENTE": 1.0,
    "TXT_CODPRY": 1.0,
    "TXT_FECHA": 1.0,
    "TXT_TIPOSISTEMA": 1.0,
    "NUM_QR": 0.8,
    "TXT_NUMERO": 0.7,
}

# Ajuste fino opcional (mm) sobre la posicion del template.
NUDGE_Y_MM: dict[str, float] = {}
NUDGE_X_MM: dict[str, float] = {}

# Mes de "Proximas mantenciones": el template trae los 12 meses ya en contornos
# (<path id="MES_01"> ... <path id="MES_12">) y se deja solo el de FECHA.
# Los 10 anios parten en el de FECHA y se arman con los digitos del template.
# Prefijos de 3 letras para cuando FECHA trae el mes escrito ("DIC-2027").
MONTH_PREFIXES = {
    "ENE": 1, "FEB": 2, "MAR": 3, "ABR": 4, "MAY": 5, "JUN": 6, "JUL": 7,
    "AGO": 8, "SEP": 9, "SET": 9, "OCT": 10, "NOV": 11, "DIC": 12,
}


class CardPart(NamedTuple):
    """
    Una de las tarjetas que se generan por cada registro. Casi todos los
    formatos tienen una sola; "poste-retractil" tiene dos (poste y retractil),
    cada una con su template y su propio numero de QR.
    """

    template_svg: str
    name: str = ""  # nombre de la parte; vacio si el formato tiene una sola
    num_qr_column: str = "NUM_QR"  # columna del registro con el QR de esta parte
    fixed: dict[str, str] | None = None  # valores que no salen del registro


class RenderedCard(NamedTuple):
    """Una tarjeta ya dibujada: se reutiliza en la hoja y en el SVG individual."""

    row_index: int  # numero de registro, desde 1
    part: str
    values: dict[str, str]  # el registro mas los valores fijos de la parte
    content: str
    width: float
    height: float
    qr: dict[str, str]


class SheetLayout(NamedTuple):
    """Celda de la hoja (la tarjeta mas grande, con margen) y cuantas entran."""

    cell_w: float
    cell_h: float
    cols: int
    rows: int
    per_sheet: int

    @property
    def sheet_w(self) -> float:
        return self.cell_w * self.cols

    @property
    def sheet_h(self) -> float:
        return self.cell_h * self.rows


def card_size_from_template(template_svg: str) -> tuple[float, float]:
    """Medida de la tarjeta (con margen) segun el viewBox del template."""
    match = re.search(r'<svg[^>]*\sviewBox="([^"]+)"', template_svg)
    if match:
        values = [float(v) for v in re.findall(r"-?[\d.]+", match.group(1))]
        if len(values) == 4 and values[2] > 0 and values[3] > 0:
            return values[2], values[3]
    return CARD_W_MM, CARD_H_MM


def sheet_layout(sizes: list[tuple[float, float]]) -> SheetLayout:
    """
    Grilla de la hoja para las tarjetas de un registro (una medida por parte).
    Con mas de una parte, la hoja lleva un multiplo de ellas para que las
    tarjetas de un mismo registro no queden en hojas distintas.
    """
    cell_w = max(width for width, _ in sizes)
    cell_h = max(height for _, height in sizes)
    cols = max(1, int((SHEET_MAX_W_MM + 1e-6) // cell_w))
    rows = max(1, int((SHEET_MAX_H_MM + 1e-6) // cell_h))
    per_sheet = cols * rows

    parts = len(sizes)
    if parts > 1 and per_sheet > parts:
        per_sheet -= per_sheet % parts
        rows = -(-per_sheet // cols)
    return SheetLayout(cell_w, cell_h, cols, rows, per_sheet)


def gen_qr_number(n: int = 30) -> str:
    digits = "0123456789"
    return "".join(secrets.choice(digits) for _ in range(n))


def ensure_qt_app() -> QGuiApplication:
    app = QGuiApplication.instance()
    if app is None:
        app = QGuiApplication([])
    return app


def _load_embedded_fonts() -> None:
    global FONT_FAMILY, FONT_LOADED
    if FONT_LOADED and FONT_FAMILY:
        return

    families: list[str] = []
    if FONT_DIR.exists():
        for fname in FONT_FILES:
            font_path = FONT_DIR / fname
            if font_path.exists():
                font_id = QFontDatabase.addApplicationFont(str(font_path))
                if font_id != -1:
                    families.extend(QFontDatabase.applicationFontFamilies(font_id))

    FONT_FAMILY = families[0] if families else "Arial"
    FONT_LOADED = True


def _num(value: float) -> str:
    text = f"{value:.3f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _qt_path_to_svg_d(
    path: QPainterPath, sx: float, sy: float, dx: float, dy: float
) -> str:
    """Contorno de Qt a `d` de SVG, ya escalado y trasladado a mm del template."""

    def point(el) -> str:
        return f"{_num(dx + el.x * sx)},{_num(dy + el.y * sy)}"

    cmds: list[str] = []
    i, n = 0, path.elementCount()
    while i < n:
        el = path.elementAt(i)
        et = el.type
        if et == QPainterPath.ElementType.MoveToElement:
            cmds.append(f"M{point(el)}")
        elif et == QPainterPath.ElementType.LineToElement:
            cmds.append(f"L{point(el)}")
        elif et == QPainterPath.ElementType.CurveToElement and i + 2 < n:
            c2 = path.elementAt(i + 1)
            p = path.elementAt(i + 2)
            cmds.append(f"C{point(el)} {point(c2)} {point(p)}")
            i += 2
        i += 1
    return "".join(cmds)


def _parse_font_size_mm(open_tag: str, default_mm: float) -> float:
    """font-size del <text>. Sin unidad (o px) son unidades del template: mm."""
    match = re.search(r'font-size="([\d.]+)\s*(px|mm|pt)?"', open_tag)
    if not match:
        match = re.search(r"font-size\s*:\s*([\d.]+)\s*(px|mm|pt)?", open_tag)
    if not match:
        return default_mm

    value = float(match.group(1))
    if (match.group(2) or "").lower() == "pt":
        return value * 25.4 / 72.0
    return value


def _qt_text_path_group(open_tag: str, text: Any, text_id: str) -> str:
    """
    Texto a contornos. Del <text> se usan x / y (linea base, en mm),
    text-anchor, font-size, transform y data-max-width (ancho maximo en mm).
    """
    ax = re.search(r'\sx="([\d.\-]+)"', open_tag)
    ay = re.search(r'\sy="([\d.\-]+)"', open_tag)
    x_mm = float(ax.group(1)) if ax else 0.0
    y_mm = float(ay.group(1)) if ay else 0.0

    anch = re.search(r'text-anchor="(start|middle|end)"', open_tag)
    anchor = anch.group(1) if anch else "start"

    mtr = re.search(r'transform="([^"]+)"', open_tag)
    transform_outer = mtr.group(1) if mtr else None

    mmax = re.search(r'data-max-width="([\d.]+)"', open_tag)
    max_width_mm = float(mmax.group(1)) if mmax else 0.0

    ensure_qt_app()
    _load_embedded_fonts()

    text_value = "" if text is None else str(text)
    text_to_draw = text_value.upper() if FORCE_UPPERCASE else text_value

    size_mm = _parse_font_size_mm(open_tag, FONT_MM.get(text_id, 2.74))
    scale = size_mm / GLYPH_EM

    font = QFont(FONT_FAMILY)
    font.setPixelSize(GLYPH_EM)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    advance_mm = QFontMetricsF(font).horizontalAdvance(text_to_draw) * scale

    cond = CONDENSE_X_MAP.get(text_id, 1.0)
    if cond <= 0:
        cond = 1.0
    if max_width_mm > 0 and advance_mm * cond > max_width_mm:
        cond = max_width_mm / advance_mm

    width_mm = advance_mm * cond
    if anchor == "middle":
        x_mm -= width_mm / 2.0
    elif anchor == "end":
        x_mm -= width_mm

    x_mm += NUDGE_X_MM.get(text_id, 0.0)
    y_mm += NUDGE_Y_MM.get(text_id, 0.0)

    path = QPainterPath()
    path.addText(QPointF(0.0, 0.0), font, text_to_draw)
    # Coordenadas finales en mm, sin scale(): asi el grosor del trazo no se deforma.
    d = _qt_path_to_svg_d(path, scale * cond, scale, x_mm, y_mm)

    if TEXT_OUTLINE_ONLY:
        style = f'fill="none" stroke="{TEXT_COLOR}" stroke-width="{TEXT_STROKE_MM}"'
    else:
        style = f'fill="{TEXT_COLOR}" stroke="none"'

    inner = f'<path d="{d}" {style}/>'
    if transform_outer:
        return f'<g transform="{transform_outer}">{inner}</g>'
    return inner


def replace_text_id_with_path(svg_fragment: str, text_id: str, new_text: Any) -> str:
    match = re.search(
        rf'(<text[^>]*id="{re.escape(text_id)}"[^>]*>)(.*?)(</text>)',
        svg_fragment,
        flags=re.DOTALL,
    )
    if not match:
        return svg_fragment

    open_tag = match.group(1)
    group = _qt_text_path_group(open_tag, new_text, text_id)
    return svg_fragment[: match.start()] + group + svg_fragment[match.end() :]


def clean_inkscape_blocks(svg: str) -> str:
    svg = re.sub(r"<sodipodi:[^>]*>.*?</sodipodi:[^>]*>", "", svg, flags=re.DOTALL)
    svg = re.sub(r"<inkscape:[^>]*>.*?</inkscape:[^>]*>", "", svg, flags=re.DOTALL)
    svg = re.sub(r"<metadata[^>]*>.*?</metadata>", "", svg, flags=re.DOTALL)
    svg = re.sub(
        r'\s+(inkscape|sodipodi|xmlns:inkscape|xmlns:sodipodi):[a-zA-Z0-9_-]+="[^"]*"',
        "",
        svg,
    )
    return svg


def _root_level_groups(fragment: str) -> list[str]:
    """
    Devuelve los <g> de primer nivel del fragmento, respetando anidamiento.
    Se conservan todos, no solo el primero, para no perder grupos hermanos
    de la capa principal.
    """
    groups: list[str] = []
    depth = 0
    start: int | None = None

    for match in re.finditer(r"<g(?![\w-])[^>]*?(/?)>|</g\s*>", fragment):
        token = match.group(0)
        if token.startswith("</g"):
            if depth:
                depth -= 1
                if depth == 0 and start is not None:
                    groups.append(fragment[start : match.end()])
                    start = None
        elif match.group(1) == "/":
            if depth == 0:
                groups.append(token)
        else:
            if depth == 0:
                start = match.start()
            depth += 1

    return groups


def extract_inner_from_template(template_svg: str) -> str:
    body = re.sub(r"^.*?<svg[^>]*>\s*", "", template_svg, flags=re.DOTALL)
    body = re.sub(r"\s*</svg>\s*$", "", body, flags=re.DOTALL)

    # Todos los grupos de primer nivel (capa principal y hermanos).
    groups = _root_level_groups(body)
    inner = "".join(groups) if groups else body
    return clean_inkscape_blocks(inner)


def make_qr_svg_group(data: str, x: float, y: float, w: float, h: float) -> str:
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        border=1,
        box_size=10,
    )
    qr.add_data(str(data))
    qr.make(fit=True)

    img = qr.make_image(image_factory=SvgPathImage)
    bio = io.BytesIO()
    img.save(bio)
    qr_svg = bio.getvalue().decode("utf-8")

    match_vb = re.search(r'viewBox="([\d.\s\-]+)"', qr_svg)
    if match_vb:
        _, _, vb_w, vb_h = map(float, match_vb.group(1).split())
    else:
        vb_w = float(re.search(r'width="([\d.]+)"', qr_svg).group(1))
        vb_h = float(re.search(r'height="([\d.]+)"', qr_svg).group(1))

    qr_inner = re.sub(r"^.*?<svg[^>]*>\s*", "", qr_svg, flags=re.DOTALL)
    qr_inner = re.sub(r"\s*</svg>\s*$", "", qr_inner, flags=re.DOTALL)
    qr_inner = re.sub(r'fill="[^"]*"', f'fill="{QR_COLOR}"', qr_inner)
    qr_inner = re.sub(r'stroke="none"', f'stroke="{QR_COLOR}"', qr_inner)
    qr_inner = re.sub(r"fill:[#\w\d]+", f"fill:{QR_COLOR}", qr_inner)
    qr_inner = re.sub(r"stroke:[#\w\d]+", f"stroke:{QR_COLOR}", qr_inner)
    qr_inner = f'<g fill="{QR_COLOR}" stroke="{QR_COLOR}" stroke-width="0">{qr_inner}</g>'

    scale = min(float(w) / vb_w, float(h) / vb_h)
    dx = float(x) + (float(w) - vb_w * scale) / 2
    dy = float(y) + (float(h) - vb_h * scale) / 2
    return f'<g transform="translate({dx},{dy}) scale({scale})">{qr_inner}</g>'


def replace_qr_rect_with_vector(svg_fragment: str, qr_data: str) -> str:
    match = re.search(r'(<rect[^>]*id="QR_BOX"[^>]*>)', svg_fragment)
    if not match:
        return svg_fragment

    rect_tag = match.group(1)
    attrs = dict(re.findall(r'(\w+)=["\']([^"\']+)["\']', rect_tag))
    x = float(attrs.get("x", "0"))
    y = float(attrs.get("y", "0"))
    w = float(attrs.get("width", "40"))
    h = float(attrs.get("height", "40"))
    qr_group = make_qr_svg_group(qr_data, x, y, w, h)
    return svg_fragment.replace(rect_tag, qr_group)


def _canonical_column_name(key: Any) -> str:
    clean = str(key).strip().lstrip("\ufeff")
    normalized = re.sub(r"\s+", "_", clean.upper())
    return COLUMN_ALIASES.get(normalized, clean)


def normalize_row(row: dict[str, Any]) -> dict[str, str]:
    norm: dict[str, str] = {}
    for key, value in (row or {}).items():
        if key is None:
            continue
        if str(key).startswith("@odata."):
            continue
        canonical = _canonical_column_name(key)
        norm[canonical] = "" if value is None else str(value).strip()
    return norm


def normalize_rows(rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    if not isinstance(rows, list):
        raise ValueError("El campo 'rows' debe ser una lista de registros.")
    return [normalize_row(row) for row in rows if isinstance(row, dict)]


def validate_required_columns(rows: list[dict[str, str]]) -> None:
    present: set[str] = set()
    for row in rows:
        present.update(row.keys())

    missing = set(REQUIRED_COLUMNS) - present
    if missing:
        raise ValueError(f"Faltan columnas: {', '.join(sorted(missing))}.")


def is_blank_data_row(row: dict[str, str]) -> bool:
    return not any(str(row.get(col, "")).strip() for col in REQUIRED_COLUMNS)


def prepare_rows(
    rows: list[dict[str, Any]], limit: int = MAX_CARDS
) -> tuple[list[dict[str, str]], int]:
    """Filas con datos (maximo `limit`) y cuantas quedaron fuera por el tope."""
    normalized = normalize_rows(rows)
    validate_required_columns(normalized)

    data_rows = [row for row in normalized if not is_blank_data_row(row)]
    if not data_rows:
        raise ValueError("No hay filas con datos para generar tarjetas.")

    return data_rows[:limit], max(0, len(data_rows) - limit)


def month_from_fecha(value: Any) -> int | None:
    """
    Mes (1-12) de la fecha de proxima mantencion, o None si no se reconoce.
    Acepta MM-AAAA y MM/AAAA (lo que manda AppSheet), DD-MM-AAAA, AAAA-MM(-DD)
    y el mes escrito ("Diciembre 2027", "DIC-2027").
    """
    text = "" if value is None else str(value).strip().upper()
    numbers = re.findall(r"\d+", text)

    month: int | None = None
    if len(numbers) >= 3:
        month = int(numbers[1])
    elif len(numbers) == 2:
        month = int(numbers[1] if len(numbers[0]) == 4 else numbers[0])
    else:
        for word in re.findall(r"[A-Z]{3,}", text):
            if word[:3] in MONTH_PREFIXES:
                month = MONTH_PREFIXES[word[:3]]
                break

    return month if month is not None and 1 <= month <= 12 else None


def select_month_art(svg_fragment: str, month: int | None) -> str:
    """Deja solo el contorno MES_NN del mes pedido. Sin mes valido no queda ninguno."""
    keep = f"MES_{month:02d}" if month else ""

    def choose(match: re.Match[str]) -> str:
        return match.group(0) if match.group(1) == keep else ""

    return re.sub(r'<path\s+id="(MES_\d\d)"[^>]*/>\s*', choose, svg_fragment)


def year_from_fecha(value: Any) -> int | None:
    """
    Anio de la fecha de proxima mantencion, o None si no se reconoce.
    Toma el primer numero de 4 digitos; si no hay, un anio de 2 digitos al
    final ("12-27" es 2027).
    """
    numbers = re.findall(r"\d+", "" if value is None else str(value))
    for number in numbers:
        if len(number) == 4:
            return int(number)
    if len(numbers) >= 2 and len(numbers[-1]) == 2:
        return 2000 + int(numbers[-1])
    return None


def _shift_path_d(d: str, dx: float, dy: float) -> str:
    """
    Traslada un `d` cuyos subpaths parten con M absoluto y siguen en
    relativo (l, c, z), que es como vienen los digitos del template.
    """
    def move(match: re.Match[str]) -> str:
        x, y = float(match.group(1)), float(match.group(2))
        return f"M{_num(x + dx)},{_num(y + dy)}"

    return re.sub(r"M(-?[\d.]+),(-?[\d.]+)", move, d)


def replace_year_placeholders(svg_fragment: str, first_year: int | None) -> str:
    """
    Lista de anios de "Proximas mantenciones". El template trae los digitos
    0-9 en contornos (<g id="digitos-anio" data-advance="...">, con el origen
    de cada digito en 0,0) y un <text id="TXT_ANIO_NN" x y> por casilla.
    La casilla NN lleva first_year + NN - 1, armado con esos digitos.
    Sin anio valido las casillas quedan vacias.
    """
    block = re.search(
        r'<g\s+id="digitos-anio"[^>]*>.*?</g>\s*', svg_fragment, flags=re.DOTALL
    )
    digits: dict[str, str] = {}
    advance = 0.0
    if block:
        digits = dict(re.findall(r'<path\s+id="DIG_(\d)"\s+d="([^"]*)"', block.group(0)))
        adv = re.search(r'data-advance="([\d.]+)"', block.group(0))
        advance = float(adv.group(1)) if adv else 0.0
        svg_fragment = svg_fragment[: block.start()] + svg_fragment[block.end() :]

    def build(match: re.Match[str]) -> str:
        if first_year is None or len(digits) < 10 or advance <= 0:
            return ""
        open_tag = match.group(1)
        ax = re.search(r'\sx="([\d.\-]+)"', open_tag)
        ay = re.search(r'\sy="([\d.\-]+)"', open_tag)
        x_mm = float(ax.group(1)) if ax else 0.0
        y_mm = float(ay.group(1)) if ay else 0.0
        year = str(first_year + int(match.group(2)) - 1)
        d = "".join(
            _shift_path_d(digits[char], x_mm + i * advance, y_mm)
            for i, char in enumerate(year)
        )
        return f'<path d="{d}"/>'

    return re.sub(
        r'(<text[^>]*\sid="TXT_ANIO_(\d\d)"[^>]*>).*?</text>\s*',
        build,
        svg_fragment,
        flags=re.DOTALL,
    )


def strip_all_ids(svg_fragment: str) -> str:
    return re.sub(r'\s+id="[^"]*"', "", svg_fragment)


def render_card(
    inner_template: str,
    row: dict[str, str],
    base_qr_url: str | None = None,
) -> tuple[str, dict[str, str]]:
    svg = inner_template
    svg = replace_text_id_with_path(svg, "TXT_CLIENTE", row.get("CLIENTE", ""))
    svg = replace_text_id_with_path(svg, "TXT_CODPRY", row.get("CODPRY", ""))
    svg = replace_text_id_with_path(svg, "TXT_FECHA", row.get("FECHA", ""))
    svg = replace_text_id_with_path(svg, "TXT_TIPOSISTEMA", row.get("TIPO_SISTEMA", ""))
    svg = replace_text_id_with_path(svg, "TXT_NUMERO", row.get("NUMERO", ""))
    svg = select_month_art(svg, month_from_fecha(row.get("FECHA", "")))
    svg = replace_year_placeholders(svg, year_from_fecha(row.get("FECHA", "")))

    num_qr = row.get("NUM_QR") or gen_qr_number(30)
    url_qr = (base_qr_url or BASE_QR_URL) + num_qr
    svg = replace_text_id_with_path(svg, "NUM_QR", num_qr)
    svg = replace_qr_rect_with_vector(svg, url_qr)
    svg = strip_all_ids(svg)
    svg = clean_inkscape_blocks(svg)

    qr_entry = {
        "CLIENTE": row.get("CLIENTE", ""),
        "CODPRY": row.get("CODPRY", ""),
        "NUM_QR": num_qr,
        "URL_QR": url_qr,
    }
    return svg, qr_entry


def _svg_document(width_mm: float, height_mm: float, body: list[str]) -> str:
    return "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" '
            f'width="{width_mm}mm" height="{height_mm}mm" '
            f'viewBox="0 0 {width_mm} {height_mm}">'
        ),
        *body,
        "</svg>",
    ])


def build_sheet_svg(card_contents: list[str], layout: SheetLayout) -> str:
    """Una hoja con hasta layout.per_sheet tarjetas ya renderizadas."""
    body: list[str] = []
    for i, content in enumerate(card_contents[: layout.per_sheet]):
        x = (i % layout.cols) * layout.cell_w
        y = (i // layout.cols) * layout.cell_h
        body.append(f'<g transform="translate({x},{y})">{content}</g>')
    return _svg_document(layout.sheet_w, layout.sheet_h, body)


def build_card_svg(card_content: str, width_mm: float, height_mm: float) -> str:
    return _svg_document(width_mm, height_mm, [card_content])


def _safe_filename_part(value: Any, fallback: str = "SIN_DATO") -> str:
    text = "" if value is None else str(value).strip()
    if not text:
        text = fallback
    text = re.sub(r"[^A-Za-z0-9_-]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    return text or fallback


def assign_qr_numbers_once(
    rows: list[dict[str, str]], columns: tuple[str, ...] = ("NUM_QR",)
) -> None:
    """
    Asigna el numero de QR una sola vez por tarjeta (una columna por parte).
    Asi la hoja y la tarjeta individual usan el mismo QR.
    """
    for row in rows:
        for column in columns:
            if not row.get(column):
                row[column] = gen_qr_number(30)


def _as_parts(template: str | list[CardPart] | tuple[CardPart, ...]) -> list[CardPart]:
    parts = [CardPart(template)] if isinstance(template, str) else list(template)
    if not parts or any(
        not isinstance(part.template_svg, str) or not part.template_svg.strip()
        for part in parts
    ):
        raise ValueError("El campo 'template_svg' es obligatorio.")
    return parts


def _render_rows(
    rows: list[dict[str, Any]],
    template: str | list[CardPart] | tuple[CardPart, ...],
    base_qr_url: str | None,
) -> tuple[int, int, list[RenderedCard], SheetLayout]:
    """
    Devuelve (filas usadas, filas ignoradas, tarjetas, grilla de la hoja).
    Cada registro genera una tarjeta por parte, en el orden de las partes.
    Cada tarjeta se renderiza una sola vez; la hoja y el SVG individual
    reutilizan ese mismo contenido.
    """
    parts = _as_parts(template)

    used_rows, ignored_rows = prepare_rows(rows, max(1, MAX_CARDS // len(parts)))

    # Punto clave: QR asignado una sola vez antes de generar cualquier SVG.
    assign_qr_numbers_once(used_rows, tuple(part.num_qr_column for part in parts))

    sizes = [card_size_from_template(part.template_svg) for part in parts]
    inner_templates = [extract_inner_from_template(part.template_svg) for part in parts]
    layout = sheet_layout(sizes)

    cards: list[RenderedCard] = []
    for row_index, row in enumerate(used_rows, start=1):
        for part, inner_template, (width, height) in zip(parts, inner_templates, sizes):
            values = {**row, **(part.fixed or {}), "NUM_QR": row[part.num_qr_column]}
            content, qr_entry = render_card(inner_template, values, base_qr_url=base_qr_url)
            qr_entry["index"] = str(len(cards) + 1)
            if part.name:
                qr_entry["PARTE"] = part.name
            cards.append(
                RenderedCard(row_index, part.name, values, content, width, height, qr_entry)
            )

    return len(used_rows), ignored_rows, cards, layout


def _build_sheet_files(
    cards: list[RenderedCard], sheet_prefix: str, layout: SheetLayout
) -> list[dict[str, Any]]:
    sheets: list[dict[str, Any]] = []
    for start in range(0, len(cards), layout.per_sheet):
        chunk = cards[start : start + layout.per_sheet]
        number = len(sheets) + 1
        sheets.append({
            "type": "sheet",
            "index": number,
            "filename": f"{sheet_prefix}_hoja_{number:02d}.svg",
            "width_mm": layout.sheet_w,
            "height_mm": layout.sheet_h,
            "cards": len(chunk),
            "first_card": start + 1,
            "last_card": start + len(chunk),
            "svg": build_sheet_svg([card.content for card in chunk], layout),
        })
    return sheets


def generate_svg_bundle_from_rows(
    rows: list[dict[str, Any]],
    template_svg: str | list[CardPart] | tuple[CardPart, ...],
    base_qr_url: str | None = None,
    sheet_prefix: str | None = None,
) -> dict[str, Any]:
    """
    Genera (hasta MAX_CARDS tarjetas):
    - hojas SVG con las tarjetas que caben segun la medida del template
      (234x396 mm con 9 tarjetas de 234x44; 168x288 mm con 4 de 84x144).
    - 1 SVG individual por cada tarjeta, de la medida de su template.
    `template_svg` es un template, o una lista de CardPart cuando cada
    registro genera mas de una tarjeta (poste + retractil); en ese caso cada
    tarjeta trae `PARTE` y `row`, y las hojas llevan los pares completos.
    Los NUM_QR se asignan una sola vez y se reutilizan en ambos formatos.
    """
    used_rows, ignored_rows, rendered, layout = _render_rows(
        rows, template_svg, base_qr_url
    )

    sheets = _build_sheet_files(
        rendered, sheet_prefix or DEFAULT_SHEET_PREFIX, layout
    )

    cards: list[dict[str, Any]] = []
    for i, card in enumerate(rendered, start=1):
        row = card.values
        codpry = _safe_filename_part(
            row.get("CODPRY", ""), f"REGISTRO_{card.row_index:03d}"
        )
        num_qr = _safe_filename_part(card.qr["NUM_QR"], "QR")
        if card.part:
            filename = f"tarjeta_{card.row_index:03d}_{card.part}_{codpry}_{num_qr}.svg"
        else:
            filename = f"tarjeta_{i:03d}_{codpry}_{num_qr}.svg"

        entry = {
            "type": "card",
            "index": i,
            "sheet": (i - 1) // layout.per_sheet + 1,
            "filename": filename,
            "width_mm": card.width,
            "height_mm": card.height,

            # Identificadores recibidos desde AppSheet / Power Automate
            "ID_GEN_QR": row.get("ID_GEN_QR", ""),
            "IDITEM": row.get("IDITEM", ""),

            # Datos visibles de la tarjeta
            "CLIENTE": row.get("CLIENTE", ""),
            "CODPRY": row.get("CODPRY", ""),
            "FECHA": row.get("FECHA", ""),
            "TIPO_SISTEMA": row.get("TIPO_SISTEMA", ""),
            "NUMERO": row.get("NUMERO", ""),

            # Datos QR generados
            "NUM_QR": card.qr["NUM_QR"],
            "URL_QR": card.qr["URL_QR"],

            "svg": build_card_svg(card.content, card.width, card.height),
        }
        if card.part:
            # Mas de una tarjeta por registro: cual es y de que registro sale.
            entry["PARTE"] = card.part
            entry["row"] = card.row_index
        cards.append(entry)

    files = sheets + cards

    return {
        "mode": "sheet_and_individual",
        # `filename` y `svg` de primer nivel corresponden a la hoja 1.
        "filename": sheets[0]["filename"],
        "svg": sheets[0]["svg"],
        "qr_numbers": [card.qr for card in rendered],
        "files": files,
        "used_rows": used_rows,
        "ignored_rows": ignored_rows,
        "max_cards": MAX_CARDS,
        "cards_per_sheet": layout.per_sheet,
        "sheet_count": len(sheets),
        "file_count": len(files),
    }


def generate_svg_from_rows(
    rows: list[dict[str, Any]],
    template_svg: str | list[CardPart] | tuple[CardPart, ...],
    base_qr_url: str | None = None,
) -> dict[str, Any]:
    """Variante solo hojas: `sheets` trae todas y `svg` la primera."""
    used_rows, ignored_rows, rendered, layout = _render_rows(
        rows, template_svg, base_qr_url
    )
    contents = [card.content for card in rendered]
    sheets = [
        build_sheet_svg(contents[start : start + layout.per_sheet], layout)
        for start in range(0, len(contents), layout.per_sheet)
    ]

    return {
        "svg": sheets[0],
        "sheets": sheets,
        "qr_numbers": [card.qr for card in rendered],
        "used_rows": used_rows,
        "ignored_rows": ignored_rows,
        "max_cards": MAX_CARDS,
    }


__all__ = [
    "MAX_CARDS",
    "CardPart",
    "SheetLayout",
    "card_size_from_template",
    "sheet_layout",
    "REQUIRED_COLUMNS",
    "generate_svg_from_rows",
    "generate_svg_bundle_from_rows",
]
