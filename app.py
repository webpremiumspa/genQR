# -*- coding: utf-8 -*-

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from flask import Flask, request, jsonify
from genQRSVG import CardPart, generate_svg_bundle_from_rows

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

# formato -> tarjetas que genera cada registro. Cada tarjeta es
# (parte, sufijo del archivo, columna con su numero de QR, valores fijos);
# el archivo es template-<empresa><sufijo>.svg. Casi todos los formatos
# generan una sola tarjeta por registro.
DEFAULT_FORMAT = "estandar"
FORMATS = {
    # tarjeta 230 x 40 mm
    "estandar": [("", "", "NUM_QR", None)],
    # 80 x 140 mm, perforacion redonda / rectangular
    "redondo": [("", "-puntoanclaje-redondo", "NUM_QR", None)],
    "cuadrado": [("", "-puntoanclaje-cuadrado", "NUM_QR", None)],
    # 230 x 40 mm, "Cantidad de usuarios: 1 por tramo"; los dos tipos de
    # escala usan la misma tarjeta y solo cambia el tipo de sistema, fijo
    "escala": [("", "-escala", "NUM_QR", {"TIPO_SISTEMA": "ESCALA FIJA"})],
    "escala-cross-over": [("", "-escala", "NUM_QR", {"TIPO_SISTEMA": "ESCALA CROSS OVER"})],
    # Un poste siempre lleva retractil: cada registro genera la tarjeta del
    # poste (230 x 40 mm) y la del retractil (180 x 40 mm, sin "Proximas
    # mantenciones"), cada una con su QR.
    "poste-retractil": [
        ("poste", "-poste", "NUM_QR", None),
        ("retractil", "-retractil", "NUM_QR_RETRACTIL", {"TIPO_SISTEMA": "RETRACTIL"}),
    ],
}

# Otros nombres aceptados para un formato.
FORMAT_ALIASES = {
    "escala-fija": "escala",
    "escala-crossover": "escala-cross-over",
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
    Acepta 'redondo', 'REDONDO', 'puntoanclaje-redondo', 'poste_retractil'
    o 'ESCALA CROSS OVER', y los nombres de FORMAT_ALIASES.
    Devuelve la clave valida, o None si el formato no existe.
    """
    key = "-".join(_clean_key(value).replace("_", " ").split())
    if key.startswith("puntoanclaje-"):
        key = key[len("puntoanclaje-"):]
    key = FORMAT_ALIASES.get(key, key)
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


def template_files(key, fmt=DEFAULT_FORMAT):
    """Archivos del formato, uno por tarjeta de cada registro."""
    return [f"template-{key}{suffix}.svg" for _, suffix, _, _ in FORMATS[fmt]]


def format_info(key, fmt):
    files = template_files(key, fmt)
    info = {
        "file": files[0],
        "exists": all((BASE_DIR / name).exists() for name in files),
    }
    if len(files) > 1:
        info["files"] = files
    return info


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
                    **format_info(key, DEFAULT_FORMAT),
                    "base_qr_url": cfg["base_qr_url"],
                    "formatos": {fmt: format_info(key, fmt) for fmt in FORMATS},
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

        parts = []
        for (name, _, num_qr_column, fixed), filename in zip(
            FORMATS[format_key], template_files(template_key, format_key)
        ):
            svg_path = BASE_DIR / filename
            if not svg_path.exists():
                return jsonify({
                    "ok": False,
                    "error": f"No existe {filename} en el servidor"
                }), 500
            parts.append(CardPart(
                svg_path.read_text(encoding="utf-8"), name, num_qr_column, fixed
            ))

        # Las hojas salen como tarjetas_<template>_hoja_01.svg, _hoja_02.svg, ...
        # (tarjetas_<template>_<formato>_hoja_NN.svg si no es el formato estandar).
        # `filename` y `svg` de primer nivel corresponden a la hoja 1.
        sheet_prefix = f"tarjetas_{template_key}"
        if format_key != DEFAULT_FORMAT:
            sheet_prefix += "_" + format_key.replace("-", "_")

        result = generate_svg_bundle_from_rows(
            rows,
            parts,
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
