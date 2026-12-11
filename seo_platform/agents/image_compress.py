"""Compression des images lourdes en WebP, par la fonction de Webflow (serveur MCP, data_assets_tool >
compress_assets). Le fichier est remplacé sur place : même asset, donc toutes les pages qui l'utilisent suivent.

Irréversible (Webflow ne garde pas l'original) : seulement sur clic de Damien, après confirmation explicite,
et seulement sur les images relevées par le contrôle technique. Rien n'est publié : la mise en ligne passe par
« Publier dans Webflow » comme le reste. Pas d'IA ici : appels directs, donc aucun coût Anthropic.
"""
from __future__ import annotations

import json
import re
import threading
import time
from urllib.parse import urlparse

from ..db import now_iso

CODES = ("image_lourde", "image_format")
KEY = "compression_images"
PUBLISH_ID = "compression"
MAX_ASSETS = 100
_lock = threading.Lock()


def candidates(snap: dict | None) -> list[dict]:
    """Images relevées (lourdes ou JPG/PNG) servies par Webflow, une fois chacune, avec leur id d'asset."""
    from ..publisher import asset_id_from_url

    out: dict[str, dict] = {}
    for i in (snap or {}).get("issues", []):
        if i["code"] not in CODES:
            continue
        imgs = i.get("images") or [  # contrôles d'avant l'ajout des adresses : l'id est dans le nom du fichier
            {"src": "/" + m.group(1), "ko": int(m.group(2)), "type": ""}
            for m in re.finditer(r"([0-9a-f]{24}_[^\s,]+)\s*\((\d+) Ko\)", i.get("detail", ""))]
        for img in imgs:
            aid = asset_id_from_url(img["src"])
            if not aid:
                continue
            c = out.setdefault(aid, {"asset_id": aid, "nom": img["src"].rsplit("/", 1)[-1][25:][:60] or aid,
                                     "ko": img.get("ko"), "webp": img["src"].lower().endswith(".webp")
                                     or "webp" in (img.get("type") or ""), "pages": []})
            if i["url"] not in c["pages"]:
                c["pages"].append(i["url"])
    return sorted(out.values(), key=lambda c: -(c["ko"] or 0))[:MAX_ASSETS]


def state(db) -> dict:
    return json.loads(db.get_kv(KEY) or "{}")


def _save(db, st: dict) -> None:
    db.set_kv(KEY, json.dumps(st, ensure_ascii=False))


def _parse(text: str) -> dict:
    """Le résultat de l'outil est du JSON dans du texte ; on prend le premier objet qui a un taskId ou un status."""
    for m in re.finditer(r"\{", text):
        try:
            obj = json.JSONDecoder().raw_decode(text[m.start():])[0]
        except ValueError:
            continue
        stack = [obj]
        while stack:
            o = stack.pop()
            if isinstance(o, dict):
                if "taskId" in o or ("status" in o and ("result" in o or "skippedAssetIds" in o)):
                    return o
                stack.extend(o.values())
            elif isinstance(o, list):
                stack.extend(o)
        break
    tid = re.search(r'"taskId"\s*:\s*"([^"]+)"', text)
    return {"taskId": tid.group(1)} if tid else {}


def start(db, mcp, site_id: str, snap: dict | None) -> tuple[bool, str]:
    """Lance la compression des images relevées. Renvoie (lancé, message)."""
    imgs = [c for c in candidates(snap) if not c["webp"]]
    already_webp = [c for c in candidates(snap) if c["webp"]]
    if not imgs:
        msg = "Aucune image JPG/PNG à convertir."
        if already_webp:
            msg += (f" {len(already_webp)} image(s) déjà en WebP mais lourdes : il faut les renvoyer en plus petit "
                    "(1600 px de large au plus), Webflow ne peut pas les recompresser.")
        return False, msg
    st = state(db)
    if st.get("statut") == "en cours" and time.time() - st.get("t", 0) < 900:
        return False, "Une compression est déjà en cours."
    ids = [c["asset_id"] for c in imgs]
    try:
        res = _parse(mcp.call("data_assets_tool", {"actions": [{"label": "compresser", "compress_assets": {
            "site_id": site_id, "asset_ids": ids, "format": "webp"}}]}))
    except Exception as exc:
        msg = str(exc)[:300]
        if "404" in msg:
            msg = "Webflow refuse : la compression n'est pas ouverte sur ce site (ou une image n'existe plus). " + msg
        _save(db, {"statut": "échec", "erreur": msg, "le": now_iso()[:16], "images": imgs})
        return False, f"Compression refusée par Webflow : {msg}"
    _save(db, {"statut": "en cours", "task_id": res.get("taskId"), "t": time.time(), "le": now_iso()[:16],
               "images": imgs, "deja_webp": already_webp, "ignorees": res.get("skippedAssetIds") or []})
    if not res.get("taskId"):  # tout était déjà au bon format
        _finish(db, {"status": "completed", "result": {"assetsCompressed": 0}})
        return True, "Rien à compresser : Webflow les a toutes ignorées (déjà au bon format)."
    return True, f"Compression lancée sur {len(imgs)} image(s)."


def _finish(db, task: dict) -> None:
    from ..publisher import PUBLISH_KEY, pending_publish

    st = state(db)
    r = task.get("result") or {}
    done = r.get("assetsCompressed") or 0
    st |= {"statut": "terminé" if task.get("status") == "completed" else "échec", "fin": now_iso()[:16],
           "compressees": done, "echecs": r.get("assetsFailed") or 0,
           "avant_ko": (r.get("previousByteSize") or 0) // 1000, "apres_ko": (r.get("compressedByteSize") or 0) // 1000,
           "detail": [{"asset": a.get("assetId") or a.get("id"), "statut": a.get("status"), "raison": a.get("reason")}
                      for a in r.get("assets", []) if isinstance(a, dict)][:100]}
    _save(db, st)
    if done:
        pages = sorted({u for c in st.get("images", []) for u in c["pages"]})
        items = [i for i in pending_publish(db) if i["id"] != PUBLISH_ID]
        items.append({"id": PUBLISH_ID, "titre": f"{done} image(s) compressée(s) en WebP", "pages": pages,
                      "le": now_iso()[:16], "lien": "/technique#images"})
        db.set_kv(PUBLISH_KEY, json.dumps(items, ensure_ascii=False))


def poll(db, mcp, site_id: str, max_wait: float = 600, sleep=time.sleep) -> dict:
    """Suit la tâche Webflow (1 s, puis double jusqu'à 10 s, 10 min au plus)."""
    st = state(db)
    delay, waited = 1.0, 0.0
    while st.get("task_id") and waited <= max_wait:
        try:
            task = _parse(mcp.call("data_assets_tool", {"actions": [{"label": "suivi", "get_compression_task": {
                "site_id": site_id, "task_id": st["task_id"]}}]}))
        except Exception as exc:
            st |= {"statut": "échec", "erreur": str(exc)[:300]}
            _save(db, st)
            return st
        if task.get("status") in ("completed", "failed"):
            _finish(db, task)
            return state(db)
        sleep(delay)
        waited += delay
        delay = min(delay * 2, 10)
    if state(db).get("statut") == "en cours":
        st |= {"statut": "échec", "erreur": "Webflow n'a pas fini en 10 minutes ; relance plus tard."}
        _save(db, st)
    return state(db)


def poll_in_background(db, mcp, site_id: str) -> None:
    def run():
        with _lock:
            poll(db, mcp, site_id)
    threading.Thread(target=run, daemon=True).start()


# ---- Images déjà en WebP mais trop lourdes : redimensionnées puis remplacées sur les pages ------------------

RESIZE_KEY = "redimension_images"
MAX_WIDTH = 1600


def _shrink(data: bytes) -> tuple[bytes, tuple[int, int]] | None:
    """Ramène l'image à 1600 px de large au plus, en WebP qualité 80. None si le gain est trop faible."""
    import io

    from PIL import Image

    im = Image.open(io.BytesIO(data))
    im.load()
    if im.width > MAX_WIDTH:
        im = im.resize((MAX_WIDTH, round(im.height * MAX_WIDTH / im.width)), Image.LANCZOS)
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
    out = io.BytesIO()
    im.save(out, "WEBP", quality=80, method=6)
    new = out.getvalue()
    return (new, im.size) if len(new) < len(data) * 0.7 else None


def _find(nodes: list[dict], *keys: str):
    for n in nodes:
        for k in keys:
            if n.get(k):
                return n[k], n
    return None, None


def resize_and_replace(db, mcp, http, site_id: str, snap: dict | None) -> dict:
    """Pour chaque WebP trop lourd : version redimensionnée envoyée dans Webflow (nouvel asset, l'ancien est
    gardé), même texte alternatif, puis remplacement sur les images des pages concernées. Sans IA, sans publier."""
    import hashlib

    from ..publisher import PUBLISH_KEY, pending_publish
    from .link_inserter import _call, _json_objects, _page_id, _walk

    def nodes(text: str) -> list[dict]:
        return [n for o in _json_objects(text) for n in _walk(o)]

    todo = [c for c in candidates(snap) if c["webp"]]
    report = {"statut": "en cours", "le": now_iso()[:16], "images": []}
    db.set_kv(RESIZE_KEY, json.dumps(report, ensure_ascii=False))
    page_ids: dict[str, str | None] = {}
    for c in todo:
        line = {"nom": c["nom"], "avant_ko": c["ko"], "pages": c["pages"]}
        report["images"].append(line)
        try:
            src = next(img["src"] for i in snap["issues"] if i["code"] in CODES for img in i.get("images", [])
                       if f"/{c['asset_id']}_" in img["src"])
            r = http.get(src, timeout=60, follow_redirects=True)
            r.raise_for_status()
            shrunk = _shrink(r.content)
            if not shrunk:
                line["resultat"] = "déjà au plus léger possible sans perte visible : rien changé"
                continue
            data, (w, h) = shrunk
            name = re.sub(r"\.\w+$", "", c["nom"])[:80] + f"-{w}.webp"
            old = nodes(mcp.call("data_assets_tool", {"actions": [{"label": "ancien", "get_asset": {
                "asset_id": c["asset_id"]}}]}))
            alt, _ = _find(old, "altText")
            created = nodes(mcp.call("data_assets_tool", {"actions": [{"label": "nouveau", "create_asset": {
                "site_id": site_id, "file_name": name, "file_hash": hashlib.md5(data).hexdigest()}}]}))
            upload_url, _ = _find(created, "uploadUrl")
            details, _ = _find(created, "uploadDetails")
            new_id = next((n.get("id") or n.get("_id") for n in created
                           if (n.get("id") or n.get("_id")) and (n.get("uploadUrl") or n.get("hostedUrl"))), None)
            if not upload_url or not new_id:
                raise ValueError("Webflow n'a pas donné d'adresse d'envoi")
            up = http.post(upload_url, data=details or {}, files={"file": (name, data, "image/webp")}, timeout=120)
            if up.status_code >= 300:
                raise ValueError(f"envoi refusé ({up.status_code})")
            if alt:
                mcp.call("data_assets_tool", {"actions": [{"label": "alt", "update_asset": {
                    "asset_id": new_id, "alt_text": alt}}]})
            replaced, missing = 0, []
            for url in c["pages"]:
                path = urlparse(url).path or "/"
                if path not in page_ids:
                    page_ids[path] = _page_id(mcp, site_id, path)
                pid = page_ids[path]
                imgs = [n for n in _call(mcp, "data_element_tool", site_id, pid, [{"label": "images", "query_elements": {
                    "queries": [{"label": "i", "element_filter": {"type": "Image"}, "limit": 200}]}}])
                        if n.get("type") == "Image" and (n.get("settings") or {}).get("assetId") == c["asset_id"]] if pid else []
                for n in imgs:
                    _call(mcp, "data_element_tool", site_id, pid, [{"label": "remplacer", "set_image_asset": {
                        "id": n["id"], "image_asset_id": new_id}}])
                    replaced += 1
                if not imgs:
                    missing.append(path)
            line |= {"apres_ko": len(data) // 1000, "largeur": w, "nouvel_asset": new_id, "remplacees": replaced,
                     "resultat": f"{c['ko']} Ko → {len(data) // 1000} Ko ({w} px), remplacée {replaced} fois"
                     + (f" ; pas trouvée sur {', '.join(missing)} (composant ou CMS : à remplacer à la main)"
                        if missing else "")}
        except Exception as exc:
            line["resultat"] = f"échec : {str(exc)[:200]}"
        db.set_kv(RESIZE_KEY, json.dumps(report, ensure_ascii=False))
    report["statut"] = "terminé"
    report["fin"] = now_iso()[:16]
    db.set_kv(RESIZE_KEY, json.dumps(report, ensure_ascii=False))
    done = [x for x in report["images"] if x.get("remplacees")]
    if done:
        items = [i for i in pending_publish(db) if i["id"] != "redimension"]
        items.append({"id": "redimension", "titre": f"{len(done)} image(s) redimensionnée(s)",
                      "pages": sorted({u for x in done for u in x["pages"]}), "le": now_iso()[:16],
                      "lien": "/technique#images"})
        db.set_kv(PUBLISH_KEY, json.dumps(items, ensure_ascii=False))
    return report


def resize_in_background(db, mcp, http, site_id: str, snap: dict | None) -> None:
    def run():
        with _lock:
            try:
                resize_and_replace(db, mcp, http, site_id, snap)
            except Exception as exc:
                db.set_kv(RESIZE_KEY, json.dumps({"statut": "échec", "erreur": str(exc)[:300], "le": now_iso()[:16]}))
    threading.Thread(target=run, daemon=True).start()
