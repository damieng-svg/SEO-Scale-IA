"""Publication dans Webflow (API Data v2).

Rien n'est mis en ligne automatiquement :
- les articles sont créés en brouillon (isDraft) dans la collection Blog ;
- les titles / metas sont modifiés sur le site de travail, la publication du site
  reste un geste manuel de Damien dans Webflow.
"""
from __future__ import annotations

import httpx

API = "https://api.webflow.com/v2"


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

    def update_page_seo(self, page_id: str, title: str, description: str) -> dict:
        return self._req("PUT", f"/pages/{page_id}", json={"seo": {"title": title, "description": description}})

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
