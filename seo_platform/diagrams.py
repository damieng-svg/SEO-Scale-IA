"""Schémas d'article rendus en SVG, sans IA ni dépendance : étapes, comparaison, chiffres clés, liste.

L'IA décrit le schéma (titre, éléments, source) ; le code le dessine aux couleurs du site. Le SVG s'importe
tel quel dans Webflow (format d'image accepté par Google). Le texte alternatif vient du brief.
"""
from __future__ import annotations

import re
import unicodedata
from html import escape

W = 1200
NAVY, ACCENT, INK, MUTED, LIGHT, LINE = "#1f3a5f", "#c8962e", "#1d1d1f", "#5f6368", "#f4f1ea", "#d9d4c7"
FONT = "Inter, Helvetica, Arial, sans-serif"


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
    title_lines = wrap(title, 60)
    head = 60 + 44 * len(title_lines)
    total = head + height + 70
    foot = (f"Source : {source} · " if source else "") + "seo-avocat.fr"
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {total}" width="{W}" height="{total}" '
            f'font-family="{FONT}" role="img"><title>{escape(title)}</title>'
            f'<rect width="{W}" height="{total}" fill="#ffffff"/><rect width="{W}" height="8" fill="{NAVY}"/>'
            + _text(60, 78, title_lines, 34, NAVY, 700)
            + f'<g transform="translate(0,{head})">{body}</g>'
            + _text(60, total - 30, [foot], 18, MUTED) + "</svg>")


def _steps(items: list[dict]) -> tuple[str, int]:
    per_row = 3 if len(items) > 4 else max(1, len(items))
    gap, bw = 40, (W - 120 - 40 * (min(per_row, len(items)) - 1)) // min(per_row, len(items))
    rows = (len(items) + per_row - 1) // per_row
    bh = 230
    out = []
    for i, it in enumerate(items):
        r, c = divmod(i, per_row)
        x, y = 60 + c * (bw + gap), 20 + r * (bh + 40)
        out.append(f'<rect x="{x}" y="{y}" width="{bw}" height="{bh}" rx="14" fill="{LIGHT}" stroke="{LINE}"/>'
                   f'<circle cx="{x + 42}" cy="{y + 44}" r="24" fill="{NAVY}"/>'
                   + _text(x + 42, y + 53, [str(i + 1)], 24, "#fff", 700, "middle")
                   + _text(x + 80, y + 52, wrap(it["libelle"], max(10, bw // 15))[:2], 24, NAVY, 700)
                   + _text(x + 24, y + 110, wrap(it.get("detail", ""), max(14, bw // 11))[:4], 19, INK))
        if c < per_row - 1 and i < len(items) - 1:
            ax = x + bw + 6
            out.append(f'<path d="M{ax} {y + bh / 2} l{gap - 14} 0" stroke="{ACCENT}" stroke-width="4" '
                       f'marker-end="url(#fl)"/>')
    defs = (f'<defs><marker id="fl" markerWidth="10" markerHeight="10" refX="6" refY="5" orient="auto">'
            f'<path d="M0,0 L10,5 L0,10 z" fill="{ACCENT}"/></marker></defs>')
    return defs + "".join(out), 20 + rows * (bh + 40)


def _list(items: list[dict]) -> tuple[str, int]:
    out, y = [], 10
    for i, it in enumerate(items):
        det = wrap(it.get("detail", ""), 85)[:3]
        h = 70 + 26 * len(det)
        out.append(f'<rect x="60" y="{y}" width="{W - 120}" height="{h}" rx="12" fill="{LIGHT}"/>'
                   f'<rect x="60" y="{y}" width="8" height="{h}" rx="4" fill="{ACCENT}"/>'
                   + _text(92, y + 42, [it["libelle"] + (f"  ·  {it['valeur']}" if it.get("valeur") else "")],
                           24, NAVY, 700)
                   + _text(92, y + 76, det, 19, INK))
        y += h + 16
    return "".join(out), y


def _figures(items: list[dict]) -> tuple[str, int]:
    n = min(4, len(items)) or 1
    bw = (W - 120 - 30 * (n - 1)) // n
    out, rows = [], (len(items) + n - 1) // n
    for i, it in enumerate(items):
        r, c = divmod(i, n)
        x, y = 60 + c * (bw + 30), 10 + r * 250
        out.append(f'<rect x="{x}" y="{y}" width="{bw}" height="220" rx="14" fill="{LIGHT}"/>'
                   + _text(x + bw / 2, y + 92, [it.get("valeur") or "—"], 58, NAVY, 800, "middle")
                   + _text(x + bw / 2, y + 140, wrap(it["libelle"], max(12, bw // 13))[:3], 20, INK, 600,
                           "middle"))
    return "".join(out), 10 + rows * 250


def _compare(items: list[dict], cols: list[str]) -> tuple[str, int]:
    a, b = (cols + ["", ""])[:2]
    c1, c2, c3 = 60, 400, 800
    out = [f'<rect x="60" y="0" width="{W - 120}" height="60" rx="10" fill="{NAVY}"/>',
           _text(c2 + 16, 39, [a], 22, "#fff", 700), _text(c3 + 16, 39, [b], 22, "#fff", 700)]
    y = 60
    for i, it in enumerate(items):
        la, lb = wrap(it.get("detail", ""), 32)[:4], wrap(it.get("valeur", ""), 32)[:4]
        h = 34 + 26 * max(1, len(la), len(lb), len(wrap(it["libelle"], 24)[:3]))
        if i % 2 == 0:
            out.append(f'<rect x="60" y="{y}" width="{W - 120}" height="{h}" fill="{LIGHT}"/>')
        out.append(_text(c1 + 16, y + 34, wrap(it["libelle"], 24)[:3], 20, NAVY, 700)
                   + _text(c2 + 16, y + 34, la, 19, INK) + _text(c3 + 16, y + 34, lb, 19, INK))
        y += h
    out.append(f'<rect x="60" y="0" width="{W - 120}" height="{y}" rx="10" fill="none" stroke="{LINE}"/>')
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
