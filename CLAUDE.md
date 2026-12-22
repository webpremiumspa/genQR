# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A small Flask HTTP API that generates print-ready vector SVGs of QR inspection cards (fall-protection / "anticaídas" systems). It is called from Power Automate / AppSheet with a JSON list of records and returns SVG strings in JSON. It does not read CSVs or write files; `listado_tarjetas_25.csv` is only sample data showing the expected columns.

Code comments, API messages, and commit messages are in Spanish.

## Commands

There is no test suite, linter, or build step.

```bash
pip install -r requirements.txt
flask --app app run                 # local dev server (entry object is `application`, not `app`)
gunicorn app:application            # production-style
```

Smoke test (add `-H "X-API-Key: ..."` if `SVG_API_KEY` is set):

```bash
curl http://127.0.0.1:5000/         # GET: health + template registry
curl -X POST http://127.0.0.1:5000/ -H "Content-Type: application/json" \
  -d '{"template":"siesa","formato":"redondo","rows":[{"CLIENTE":"Acme","CODPRY":"PRY-1","FECHA":"01-10-2025","TIPO_SISTEMA":"PUNTO ANCLAJE","NUMERO":"7"}]}'
```

## Architecture

- [app.py](app.py): the HTTP layer. Single route `/`. GET reports which templates exist. POST checks the optional `X-API-Key` (enforced only when the `SVG_API_KEY` env var is set), resolves the brand from `template` (accepts `siesa`, `template-siesa`, `template-siesa.svg`; defaults to `anticaidas`) and the card format from `formato` (`estandar` by default, `redondo`, `cuadrado`, `escala`, `escala-cross-over`, `poste-retractil`; it can also come glued to `template`, as in `siesa-redondo`), and calls `generate_svg_bundle_from_rows`. The `TEMPLATES` dict holds each brand's QR base URL and `FORMATS` the cards each record produces in each format, as `(part name, file suffix, NUM_QR column, fixed values)`: the file is `template-<brand><suffix>.svg` (`template-siesa.svg`, `template-siesa-puntoanclaje-redondo.svg`). Every format produces one card per record except `poste-retractil`, which produces two (a post always carries a retractable): `poste` and `retractil`, each with its own QR (`NUM_QR` and `NUM_QR_RETRACTIL`), the second with `TIPO_SISTEMA` fixed to "RETRACTIL". `escala` (alias `escala-fija`) and `escala-cross-over` (alias `escala-crossover`) share the `-escala` template and print `TIPO_SISTEMA` fixed to "ESCALA FIJA" and "ESCALA CROSS OVER". A fixed value replaces the record's on the card and in the response; the column is still required in `rows`, with any value. Adding a brand or a format means adding an entry here, one SVG file per brand and card, and a copy line for each in `.cpanel.yml`. Sheets of a non-default format are named `tarjetas_<brand>_<formato>_hoja_NN.svg` (`-` becomes `_`).
- [genQRSVG.py](genQRSVG.py): the rendering engine. Pipeline:
  1. `prepare_rows`: normalize column names through `COLUMN_ALIASES` (drops `@odata.*` keys), require `CLIENTE, CODPRY, FECHA, TIPO_SISTEMA`, skip blank rows, and keep the first rows that fit in 100 cards (`MAX_CARDS`: 100 records, 50 when each record produces two cards); the rest are counted in `ignored_rows`.
  2. `assign_qr_numbers_once`: give each row a random 30-digit QR number per card (`NUM_QR`, plus `NUM_QR_RETRACTIL` for the second card of `poste-retractil`) unless one was supplied. This runs **before** rendering so the sheet and the individual card SVGs share the same QR. Keep that ordering when refactoring.
  3. `extract_inner_from_template`: strip the `<svg>` wrapper and keep all root-level `<g>` groups, then remove Inkscape/sodipodi metadata.
  4. `render_card` (called once per card, that is, once per record and `CardPart`, with the record plus the part's fixed values and its own QR number; the sheet and the individual SVG reuse the same rendered content): replace placeholder elements by `id`, using regexes on the SVG string (no XML parser):
     - `<text id="TXT_CLIENTE|TXT_CODPRY|TXT_FECHA|TXT_TIPOSISTEMA|TXT_NUMERO|NUM_QR">` -> text converted to **outlined vector paths** through Qt (`QPainterPath.addText`), so output never depends on fonts installed at print time. Glyphs are requested at `GLYPH_EM` px and scaled to mm, and the final coordinates are written directly (no `scale()` group). Fallback sizes, horizontal condense, and nudge values live in the `FONT_MM`, `CONDENSE_X_MAP`, and `NUDGE_Y_MM`/`NUDGE_X_MM` dicts at the top of the file.
     - `<rect id="QR_BOX">` -> vector QR (`qrcode` SvgPathImage, error correction H) encoding `base_qr_url + NUM_QR`, scaled to fit the rect.
     - `<path id="MES_01">` ... `<path id="MES_12">` (group `meses`) -> the month label under "Proximas mantenciones". `month_from_fecha` reads the month from `FECHA` (`MM-AAAA` or `MM/AAAA` from AppSheet; also `DD-MM-AAAA`, `AAAA-MM(-DD)` and a written month) and `select_month_art` keeps only that path. If no month is recognized, none is drawn.
     - `<text id="TXT_ANIO_01">` ... `<text id="TXT_ANIO_10">` (group `anios`) -> the ten years of that block: slot NN gets `year_from_fecha(FECHA) + NN - 1`. `replace_year_placeholders` builds each year from the digit outlines in `<g id="digitos-anio" data-advance="...">` (`<path id="DIG_0">` ... `DIG_9`, each with its origin at 0,0 on the baseline), shifting the absolute `M` of every subpath to the slot's `x`/`y`, and removes that hidden group. Without a recognizable year the slots stay empty.
     - All `id` attributes are then stripped so the card copies on a sheet don't collide.
  5. Output, all in the JSON response (`files`, `qr_numbers`, `used_rows`, `ignored_rows`, `sheet_count`, `cards_per_sheet`): sheet SVGs (`tarjetas_<template>_hoja_NN.svg`) plus one SVG per card, the size of its template. Top-level `filename`/`svg` are sheet 1. In `poste-retractil` each card entry also carries `PARTE` (`poste` / `retractil`) and `row` (the record number), `qr_numbers` has one entry per card, and the card files are named `tarjeta_<row>_<parte>_...svg`; the other formats do not carry those keys. `generate_svg_from_rows` is a sheet-only variant.

The card size is read from each template's `viewBox` (`card_size_from_template`), and a sheet (`sheet_layout`) holds as many cells as fit in `SHEET_MAX_W_MM` x `SHEET_MAX_H_MM` (234 x 400, the laser table height), the cell being the largest card of the format: 1 column x 9 rows for the 234x44 mm card (sheet 234x396 mm), 2 x 2 for the 84x144 mm anchor-point cards (sheet 168x288 mm). When a record produces several cards the sheet holds a multiple of them, so a pair is never split between sheets: 8 cards (4 post + retractable pairs, sheet 234x352 mm), the 184 mm retractable card left-aligned in its cell. With 100 records of the standard card the JSON response is about 64 MB.

### SVG templates

Coordinates are in mm and every template is its cut outline (`#ff4500`) plus a 2 mm margin on each side, so neighbouring cut lines never touch on the sheet. Each brand has six templates: `template-<brand>.svg` (`estandar`, 234x44 mm: a 230x40 mm card), `template-<brand>-puntoanclaje-redondo.svg` / `-cuadrado.svg` (84x144 mm: an 80x140 mm vertical card with a second cut, a 40 mm circle or a 55x37 mm rectangle, that goes first in the `corte` group), `template-<brand>-escala.svg` and `-poste.svg` (234x44 mm) and `template-<brand>-retractil.svg` (184x44 mm: a 180x40 mm card); the last two are the pair of `poste-retractil`. Engraving art is `#400080` and the maintenance check circles are `#8873de`; these are the RDWorks layer colors of the source design, so keep them exact. The two brands share the same art and differ only in the `logo-*` and `web-*` groups (the anchor-point cards have no logo, only `web-*`). The month and years of "Proximas mantenciones" come from `FECHA` but are not Qt text placeholders: that block is set in Tahoma, which is not shipped in `fonts/`, so the template carries the outlines itself (the 12 month names, and the digits 0-9 that the engine assembles into years). The digit paths must keep the form the engine shifts: every subpath starts with an absolute `M x,y` and continues in relative commands.

To be filled, a template must contain the placeholder ids listed above. For each `<text>`, `x`/`y` is the baseline start in mm, and `font-size` (mm), `text-anchor`, `transform`, and `data-max-width` are read from the open tag. `data-max-width` (mm) makes a long value get condensed horizontally until it fits, instead of running into the QR. The `QR_BOX` rect must have `x/y/width/height` and must not carry a `stroke-width` attribute (the attribute regex would read it as `width`). Placeholders that are missing are skipped silently.

The standard templates were generated from `new-template.ai` (RDWorks AI7 export): sample values, QR and serial removed, and the three icons, which are bitmaps in the `.rld`, traced to vector outlines. The fixed "Diciembre:" and "2027"-"2036" of the design were replaced by the `MES_NN` paths and the `TXT_ANIO_NN` slots, on the same spots (a `12-2027` card reproduces the original design).

The anchor-point templates were generated from `template-puntocanclaje-redondo.ai` / `-cuadrado.ai`, which reuse the standard art in blocks that were moved and, for some, scaled ("Proximas mantenciones" to 70.09 %, "Nº:" to 118.76 %). Each placeholder, the month paths and the year digits (with their `data-advance`) carry the move and scale of their block, so they are not interchangeable with the ones of the standard template. New art: the "15kN" circle, in place of the "MAX 3" icon. The warning and manual icons are not in the `.ai` (they are bitmaps in RDWorks); they were placed with the block they sit next to in the standard card ("ESTE SISTEMA DEBE" and the NCh norms).

The `escala`, `poste` and `retractil` templates are the standard template with the changes drawn in `template-Tarjeta Escala.ai` and `template-Tarjeta Retractil y Postes.ai` (which hold a filled card each, icons included): no "MAX 3" icon and no NCh norms; in their place the fixed text "Cantidad de usuarios: 1 por tramo" (`escala`) or "Cantidad de usuarios: 1" (`poste`, `retractil`), part of the `arte` group, with the manual icon moved up. Everything else in `escala` and `poste` is byte-identical to the standard template, placeholders included. `retractil` is cut at 180 mm and has no "Proximas mantenciones" block (no `meses`, `digitos-anio`, `anios`, `marcas-mantencion` groups, so the engine draws no month or years); the rest of the art and the placeholders are shifted 2.64 mm to the left, as drawn, "Nº:" sits higher, and `TXT_NUMERO` is limited by the card edge. The `.ai` also had that card 1.45 mm lower; that was not kept, so it stays vertically centered like the others.

### Qt dependency

PySide6 is used only for font metrics and glyph outlines. `QT_QPA_PLATFORM=offscreen` is set before Qt is imported in both modules, so it runs headless. The font comes from `fonts/` (`SVG_FONT_DIR`, `SVG_FONT_FILES` separated by `;`) and falls back to system "Arial".

### Environment variables

`SVG_API_KEY`, `BASE_QR_URL_ANTICAIDAS`, `BASE_QR_URL_SIESA`, `BASE_QR_URL` (fallback when no base URL is passed), `SVG_QR_COLOR`, `SVG_TEXT_COLOR` (both default `#400080`), `SVG_FONT_DIR`, `SVG_FONT_FILES`.

## Deployment

Deployed to cPanel (CloudLinux Passenger, Python 3.11) through `.cpanel.yml`. [passenger_wsgi.py](passenger_wsgi.py) imports `application`. The deploy copies an **explicit list of files**, so any new module, template, or asset must be added to `.cpanel.yml` or it won't reach the server. `.htaccess` is copied only when the server doesn't already have one (it holds the Passenger config and env vars managed by cPanel), and the deploy touches `tmp/restart.txt` to restart the app.
