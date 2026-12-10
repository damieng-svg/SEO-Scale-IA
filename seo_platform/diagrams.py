"""Schémas d'article rendus en SVG, sans IA ni dépendance : étapes, comparaison, chiffres clés, liste.

L'IA décrit le schéma (titre, éléments, source) ; le code le dessine avec le design system Webflow de
seo-avocat.fr (collections « DS Primitives » / « DS Semantic ») : police Archivo intégrée au fichier (sous-ensemble
latin, licence OFL), neutres, vert lime d'accent, arrondis. Le SVG s'importe tel quel dans Webflow.
"""
from __future__ import annotations

import base64
import re
import unicodedata
from functools import lru_cache
from html import escape
from pathlib import Path

W = 1200
# Jetons du design system Webflow (relevés le 2026-12-10). Changer ici si le DS évolue.
DS = {
    "text_primary": "#1e2021",    # neutral-950
    "text_secondary": "#5c615d",  # neutral-700
    "text_tertiary": "#636763",   # neutral-650
    "text_accent": "#587219",     # lime-700
    "text_on_accent": "#1e2021",
    "bg": "#ffffff",              # neutral-0
    "bg_page": "#f5f5f3",         # neutral-50
    "bg_subtle": "#edede9",       # neutral-100
    "bg_inverse": "#1e2021",
    "accent": "#c8e56a",          # lime-300 (bg-accent, action-primary-bg)
    "accent_hover": "#bed74b",    # lime-400 (vert de marque)
    "accent_subtle": "#fbfdf4",   # lime-50
    "border": "#e4e4df",          # neutral-150
    "border_strong": "#ddddd7",   # neutral-200
    "radius_lg": 16, "radius_md": 10, "radius_full": 999,
}
INK, MUTED, ACCENT, LIGHT, LINE = DS["text_primary"], DS["text_secondary"], DS["accent"], DS["bg_page"], DS["border"]
FONT = "Archivo, 'Helvetica Neue', Arial, sans-serif"
FONT_DIR = Path(__file__).parent / "fonts"


@lru_cache(maxsize=1)
def font_css() -> str:
    """Archivo 400/600/700 en woff2 intégré : le schéma garde la police du site même affiché en <img>."""
    faces = []
    for w in (400, 600, 700):
        f = FONT_DIR / f"archivo-{w}.woff2"
        if f.exists():
            b64 = base64.b64encode(f.read_bytes()).decode()
            faces.append(f"@font-face{{font-family:Archivo;font-weight:{w};"
                         f"src:url(data:font/woff2;base64,{b64}) format('woff2')}}")
    return "".join(faces)


def slug(text: str) -> str:
    t = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")[:70] or "schema"


def wrap(text: str, width: int) -> list[str]:
    words, lines, cur = (text or "").split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > width and cur:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return lines


def _text(x, y, lines, size, color=INK, weight=400, anchor="start", lh=1.3) -> str:
    out = []
    for i, line in enumerate(lines):
        out.append(f'<text x="{x}" y="{y + i * size * lh:.0f}" font-size="{size}" font-weight="{weight}" '
                   f'fill="{color}" text-anchor="{anchor}">{escape(line)}</text>')
    return "".join(out)


def _frame(title: str, body: str, height: int, source: str) -> str:
    title_lines = wrap(title, 58)
    head = 112 + 46 * len(title_lines)
    total = head + height + 84
    foot = f"Source : {source}" if source else ""
    style = f"<style>{font_css()}</style>" if font_css() else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {total}" width="{W}" height="{total}" '
            f'font-family="{FONT}" role="img"><title>{escape(title)}</title>{style}'
            f'<rect width="{W}" height="{total}" rx="{DS["radius_lg"]}" fill="{DS["bg"]}"/>'
            f'<rect x="60" y="44" width="150" height="34" rx="17" fill="{DS["accent_subtle"]}" stroke="{ACCENT}"/>'
            + _text(135, 67, ["SEO SCALE"], 15, DS["text_accent"], 600, "middle")
            + _text(60, 130, title_lines, 38, INK, 600, lh=1.2)
            + f'<g transform="translate(0,{head})">{body}</g>'
            + f'<line x1="60" y1="{total - 62}" x2="{W - 60}" y2="{total - 62}" stroke="{LINE}"/>'
            + _text(60, total - 28, [foot], 17, DS["text_tertiary"])
            + _text(W - 60, total - 28, ["seo-avocat.fr"], 17, INK, 600, "end") + "</svg>")


def _badge(cx, cy, label) -> str:
    return (f'<circle cx="{cx}" cy="{cy}" r="24" fill="{ACCENT}"/>'
            + _text(cx, cy + 8, [label], 22, DS["text_on_accent"], 700, "middle"))


def _steps(items: list[dict]) -> tuple[str, int]:
    per_row = 3 if len(items) > 4 else max(1, len(items))
    gap, bw = 40, (W - 120 - 40 * (min(per_row, len(items)) - 1)) // min(per_row, len(items))
    rows = (len(items) + per_row - 1) // per_row
    bh = 230
    out = []
    for i, it in enumerate(items):
        r, c = divmod(i, per_row)
        x, y = 60 + c * (bw + gap), 20 + r * (bh + 40)
        out.append(f'<rect x="{x}" y="{y}" width="{bw}" height="{bh}" rx="{DS["radius_lg"]}" fill="{LIGHT}" '
                   f'stroke="{LINE}"/>' + _badge(x + 44, y + 46, str(i + 1))
                   + _text(x + 82, y + 54, wrap(it["libelle"], max(10, bw // 15))[:2], 23, INK, 600)
                   + _text(x + 26, y + 112, wrap(it.get("detail", ""), max(14, bw // 11))[:4], 18, MUTED))
        if c < per_row - 1 and i < len(items) - 1:
            ax = x + bw + 8
            out.append(f'<path d="M{ax} {y + bh / 2} l{gap - 18} 0" stroke="{INK}" stroke-width="2.5" '
                       f'marker-end="url(#fl)"/>')
    defs = (f'<defs><marker id="fl" markerWidth="10" markerHeight="10" refX="6" refY="5" orient="auto">'
            f'<path d="M0,0 L10,5 L0,10 z" fill="{INK}"/></marker></defs>')
    return defs + "".join(out), 20 + rows * (bh + 40)


def _list(items: list[dict]) -> tuple[str, int]:
    out, y = [], 10
    for i, it in enumerate(items):
        det = wrap(it.get("detail", ""), 85)[:3]
        h = 72 + 26 * len(det)
        val = f"  ·  {it['valeur']}" if it.get("valeur") else ""
        out.append(f'<rect x="60" y="{y}" width="{W - 120}" height="{h}" rx="{DS["radius_lg"]}" fill="{LIGHT}" '
                   f'stroke="{LINE}"/>' + _badge(106, y + 42, str(i + 1))
                   + _text(148, y + 50, [it["libelle"] + val], 23, INK, 600)
                   + _text(148, y + 82, det, 18, MUTED))
        y += h + 16
    return "".join(out), y


def _figures(items: list[dict]) -> tuple[str, int]:
    n = min(4, len(items)) or 1
    bw = (W - 120 - 30 * (n - 1)) // n
    out, rows = [], (len(items) + n - 1) // n
    for i, it in enumerate(items):
        r, c = divmod(i, n)
        x, y = 60 + c * (bw + 30), 10 + r * 250
        first = i == 0
        out.append(f'<rect x="{x}" y="{y}" width="{bw}" height="220" rx="{DS["radius_lg"]}" '
                   f'fill="{ACCENT if first else LIGHT}" stroke="{ACCENT if first else LINE}"/>'
                   + _text(x + 28, y + 92, [it.get("valeur") or "—"], 56, INK, 700)
                   + _text(x + 28, y + 140, wrap(it["libelle"], max(12, bw // 12))[:3], 18,
                           INK if first else MUTED, 600 if first else 400))
    return "".join(out), 10 + rows * 250


def _compare(items: list[dict], cols: list[str]) -> tuple[str, int]:
    a, b = (cols + ["", ""])[:2]
    c1, c2, c3 = 60, 400, 800
    rad = DS["radius_lg"]
    out = [f'<clipPath id="cp"><rect x="60" y="0" width="{W - 120}" height="100000" rx="{rad}"/></clipPath>'
           f'<g clip-path="url(#cp)"><rect x="60" y="0" width="{W - 120}" height="64" fill="{DS["bg_inverse"]}"/>'
           f'<rect x="{c3}" y="0" width="{W - 60 - c3}" height="64" fill="{ACCENT}"/>',
           _text(c2 + 18, 41, [a], 21, "#ffffff", 600), _text(c3 + 18, 41, [b], 21, DS["text_on_accent"], 700)]
    y = 64
    rows = []
    for i, it in enumerate(items):
        la, lb = wrap(it.get("detail", ""), 32)[:4], wrap(it.get("valeur", ""), 32)[:4]
        h = 36 + 26 * max(1, len(la), len(lb), len(wrap(it["libelle"], 24)[:3]))
        bg = LIGHT if i % 2 == 0 else DS["bg"]
        rows.append(f'<rect x="60" y="{y}" width="{W - 120}" height="{h}" fill="{bg}"/>'
                    f'<rect x="{c3}" y="{y}" width="{W - 60 - c3}" height="{h}" fill="{DS["accent_subtle"]}"/>'
                    + _text(c1 + 18, y + 36, wrap(it["libelle"], 24)[:3], 19, INK, 600)
                    + _text(c2 + 18, y + 36, la, 18, MUTED) + _text(c3 + 18, y + 36, lb, 18, INK))
        y += h
    out.append("".join(rows) + "</g>")
    out.append(f'<rect x="60" y="0" width="{W - 120}" height="{y}" rx="{rad}" fill="none" stroke="{LINE}"/>')
    # clip à la hauteur réelle
    out[0] = out[0].replace('height="100000"', f'height="{y}"')
    return "".join(out), y + 10


def render(spec: dict) -> str:
    items = [i for i in spec.get("elements", []) if (i.get("libelle") or "").strip()][:9]
    kind = spec.get("type")
    if kind == "etapes":
        body, h = _steps(items)
    elif kind == "chiffres":
        body, h = _figures(items)
    elif kind == "comparaison":
        body, h = _compare(items, spec.get("colonnes") or [])
    else:
        body, h = _list(items)
    return _frame(spec.get("titre", ""), body, h, spec.get("source", ""))
