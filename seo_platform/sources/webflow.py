"""Publication dans Webflow (API Data v2).

Rien n'est mis en ligne sans Damien :
- les articles sont créés en brouillon (isDraft) dans la collection Blog ;
- titles / metas, JSON-LD et textes alternatifs sont écrits sur le site de travail après sa validation ;
- la mise en ligne passe par le bouton « Publier dans Webflow » du tableau de bord (ou Webflow lui-même).

Jeton de site nécessaire (Webflow > Site settings > Apps & integrations > API access) avec les droits
pages, assets, sites et cms en lecture + écriture.
"""
from __future__ import annotations

import re

import httpx

API = "https://api.webflow.com/v2"
BETA = "https://api.webflow.com/beta"  # balisage JSON-LD des pages (API en bêta chez Webflow)


class WebflowError(RuntimeError):
    pass


class Webflow:
    def __init__(self, token: str, site_id: str, http: httpx.Client | None = None):
        self.site_id = site_id
        self.http = http or httpx.Client(
            base_url=API,
            timeout=30.0,
            headers={"Authorization": f"Bearer {token}", "accept": "application/json"},
        )

    def _req(self, method: str, path: str, **kw) -> dict:
        r = self.http.request(method, path, **kw)
        if r.status_code >= 400:
            raise WebflowError(f"Webflow {method} {path} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else {}

    def list_pages(self) -> list[dict]:
        pages, offset = [], 0
        while True:
            data = self._req("GET", f"/sites/{self.site_id}/pages", params={"limit": 100, "offset": offset})
            batch = data.get("pages", [])
            pages += batch
            total = data.get("pagination", {}).get("total", len(pages))
            if not batch or len(pages) >= total:
                return pages
            offset += len(batch)

    def find_page_id(self, url_path: str) -> str | None:
        """Retrouve l'ID d'une page statique à partir de son chemin (/ , /contact...)."""
        target = "/" + url_path.strip("/")
        for p in self.list_pages():
            path = p.get("publishedPath") or ("/" + (p.get("slug") or "")).rstrip("/") or "/"
            if (path.rstrip("/") or "/") == (target.rstrip("/") or "/"):
                return p["id"]
        return None

    def update_page_seo(self, page_id: str, title: str, description: str, open_graph: bool = False) -> dict:
        body: dict = {"seo": {"title": title, "description": description}}
        if open_graph:  # titre et description de partage (LinkedIn) = ceux de Google
            body["openGraph"] = {"title": title, "description": description, "titleCopied": True,
                                 "descriptionCopied": True}
        return self._req("PUT", f"/pages/{page_id}", json=body)

    def find_cms_item(self, collection_id: str, slug: str) -> dict | None:
        offset = 0
        while True:
            data = self._req("GET", f"/collections/{collection_id}/items", params={"limit": 100, "offset": offset})
            items = data.get("items", [])
            for item in items:
                if item.get("fieldData", {}).get("slug") == slug:
                    return item
            if len(items) < 100:
                return None
            offset += 100

    def update_cms_item_fields(self, collection_id: str, item_id: str, field_data: dict) -> dict:
        return self._req(
            "PATCH", f"/collections/{collection_id}/items/{item_id}", json={"fieldData": field_data}
        )

    def create_draft_item(self, collection_id: str, field_data: dict) -> dict:
        return self._req(
            "POST",
            f"/collections/{collection_id}/items",
            json={"isDraft": True, "isArchived": False, "fieldData": field_data},
        )

    # ---- Données structurées, textes alternatifs, publication ----------------------------

    def set_schema_markup(self, page_id: str, jsonld) -> dict:
        """Remplace le JSON-LD de la page (champ dédié de Webflow, pas le custom code)."""
        return self._req("PUT", f"{BETA}/pages/{page_id}/schema-markup", json={"jsonLdSchema": jsonld})

    def list_assets(self) -> list[dict]:
        assets, offset = [], 0
        while True:
            data = self._req("GET", f"/sites/{self.site_id}/assets", params={"limit": 100, "offset": offset})
            batch = data.get("assets", [])
            assets += batch
            total = data.get("pagination", {}).get("total", len(assets))
            if not batch or len(assets) >= total:
                return assets
            offset += len(batch)

    def find_asset(self, url: str, assets: list[dict] | None = None) -> dict | None:
        """Retrouve l'image de la médiathèque à partir de l'adresse vue sur le site."""
        from urllib.parse import unquote, urlparse

        def base(u: str) -> str:
            name = unquote(urlparse(u).path.rsplit("/", 1)[-1])
            return re.sub(r"-p-\d+(\.\w+)$", r"\1", name)  # variantes responsives -p-500, -p-800...

        assets = self.list_assets() if assets is None else assets
        exact = next((a for a in assets if a.get("hostedUrl") == url), None)
        return exact or next((a for a in assets if a.get("hostedUrl") and base(a["hostedUrl"]) == base(url)), None)

    def update_asset_alt(self, asset_id: str, alt: str) -> dict:
        return self._req("PATCH", f"/assets/{asset_id}", json={"altText": alt})

    def custom_domains(self) -> list[str]:
        data = self._req("GET", f"/sites/{self.site_id}/custom_domains")
        return [d["id"] for d in data.get("customDomains", []) if d.get("id")]

    def publish(self, page_id: str | None = None) -> dict:
        """Met en ligne le site (ou une seule page). Webflow n'accepte qu'une publication par minute."""
        body: dict = {"customDomains": self.custom_domains(), "publishToWebflowSubdomain": True}
        if page_id:
            body["pageId"] = page_id
        return self._req("POST", f"/sites/{self.site_id}/publish", json=body)
