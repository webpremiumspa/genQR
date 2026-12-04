# -*- coding: utf-8 -*-

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from flask import Flask, request, jsonify
from genQRSVG import generate_svg_bundle_from_rows

BASE_DIR = Path(__file__).resolve().parent
API_KEY = os.getenv("SVG_API_KEY", "")

# Cada empresa (`template`) tiene un SVG por formato de tarjeta (`formato`).
DEFAULT_TEMPLATE = "anticaidas"
TEMPLATES = {
    "anticaidas": {
        "base_qr_url": os.getenv(
            "BASE_QR_URL_ANTICAIDAS",
            "https://www.anticaidas.cl/consultaRegistroQR.php?LlaveQR=",
        ),
    },
    "siesa": {
        "base_qr_url": os.getenv(
            "BASE_QR_URL_SIESA",
            "https://www.siesa.cl/consultaRegistroQR.php?LlaveQR=",
        ),
    },
}

# formato -> sufijo del archivo: template-<empresa><sufijo>.svg
DEFAULT_FORMAT = "estandar"
FORMATS = {
    "estandar": "",                        # tarjeta 230 x 40 mm
    "redondo": "-puntoanclaje-redondo",    # 80 x 140 mm, perforacion redonda
    "cuadrado": "-puntoanclaje-cuadrado",  # 80 x 140 mm, perforacion rectangular
}

application = Flask(__name__)


def _clean_key(value):
    key = ("" if value is None else str(value)).strip().lower()
    if key.endswith(".svg"):
        key = key[:-4]
    if key.startswith("template-"):
        key = key[len("template-"):]
    return key


def resolve_format_key(value):
    """
    Acepta 'redondo', 'REDONDO' o 'puntoanclaje-redondo'.
    Devuelve la clave valida, o None si el formato no existe.
    """
    key = _clean_key(value)
    if key.startswith("puntoanclaje-"):
        key = key[len("puntoanclaje-"):]
    return key if key in FORMATS else None


def resolve_template(template_value, format_value=None):
    """
    Devuelve (empresa, formato); el que no sea valido viene como None.
    `template` acepta 'siesa', 'SIESA', 'template-siesa' o 'template-siesa.svg',
    y tambien con el formato pegado ('siesa-redondo',
    'template-siesa-puntoanclaje-redondo.svg'). El campo `formato`, si viene,
    manda sobre el del nombre. Sin datos se usan los valores por defecto.
    """
    key = _clean_key(template_value)
    brand, _, rest = key.partition("-")
    brand = brand or DEFAULT_TEMPLATE

    if format_value is not None and str(format_value).strip():
        fmt = resolve_format_key(format_value)
    elif rest:
        fmt = resolve_format_key(rest)
    else:
        fmt = DEFAULT_FORMAT

    return (brand if brand in TEMPLATES else None), fmt


def template_file(key, fmt=DEFAULT_FORMAT):
    return f"template-{key}{FORMATS[fmt]}.svg"


def template_path(key, fmt=DEFAULT_FORMAT):
    return BASE_DIR / template_file(key, fmt)


@application.route("/", methods=["GET", "POST"])
def index():
    if request.method == "GET":
        return jsonify({
            "ok": True,
            "message": "API SVG funcionando",
            "default_template": DEFAULT_TEMPLATE,
            "default_formato": DEFAULT_FORMAT,
            "templates": {
                key: {
                    "file": template_file(key),
                    "exists": template_path(key).exists(),
                    "base_qr_url": cfg["base_qr_url"],
                    "formatos": {
                        fmt: {
                            "file": template_file(key, fmt),
                            "exists": template_path(key, fmt).exists(),
                        }
                        for fmt in FORMATS
                    },
                }
                for key, cfg in TEMPLATES.items()
            },
        })

    try:
        if API_KEY:
            received_key = request.headers.get("X-API-Key", "")
            if received_key != API_KEY:
                return jsonify({
                    "ok": False,
                    "error": "No autorizado"
                }), 401

        data = request.get_json(silent=True)

        if not data:
            return jsonify({
                "ok": False,
                "error": "No se recibio JSON valido"
            }), 400

        rows = data.get("rows")

        template_key, format_key = resolve_template(
            data.get("template"), data.get("formato")
        )
        if template_key is None:
            return jsonify({
                "ok": False,
                "error": "Template no valido. Opciones: " + ", ".join(sorted(TEMPLATES)),
            }), 400
        if format_key is None:
            return jsonify({
                "ok": False,
                "error": "Formato no valido. Opciones: " + ", ".join(FORMATS),
            }), 400

        svg_path = template_path(template_key, format_key)
        if not svg_path.exists():
            return jsonify({
                "ok": False,
                "error": f"No existe {svg_path.name} en el servidor"
            }), 500

        template_svg = svg_path.read_text(encoding="utf-8")

        # Las hojas salen como tarjetas_<template>_hoja_01.svg, _hoja_02.svg, ...
        # (tarjetas_<template>_<formato>_hoja_NN.svg si no es el formato estandar).
        # `filename` y `svg` de primer nivel corresponden a la hoja 1.
        sheet_prefix = f"tarjetas_{template_key}"
        if format_key != DEFAULT_FORMAT:
            sheet_prefix += f"_{format_key}"

        result = generate_svg_bundle_from_rows(
            rows,
            template_svg,
            base_qr_url=TEMPLATES[template_key]["base_qr_url"],
            sheet_prefix=sheet_prefix,
        )

        return jsonify({
            "ok": True,
            "template": template_key,
            "formato": format_key,
            **result,
        })

    except Exception as e:
        return jsonify({
            "ok": False,
            "error": str(e)
        }), 500
