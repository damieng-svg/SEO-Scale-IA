"""Lecture des pages publiques du site (title, meta description, H1, sitemap)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import unescape
from typing import Protocol

import httpx

UA = "Mozilla/5.0 (compatible; SEOScaleIA/1.0)"


@dataclass
class PageInfo:
    url: str
    title: str
    meta_description: str
    h1: str
    word_count: int
    headings: list[str] = field(default_factory=list)
    text: str = ""


@dataclass
class Fetched:
    """Réponse brute, sans suivre les redirections (pour le contrôle technique)."""
    url: str
    status: int
    headers: dict[str, str]
    html: str
    ms: int


class SiteReader(Protocol):
    def page(self, url: str) -> PageInfo | None: ...
    def sitemap_urls(self) -> list[str]: ...


def _first(pattern: str, html: str) -> str:
    m = re.search(pattern, html, re.I | re.S)
    return unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""


def parse_page(url: str, html: str) -> PageInfo:
    title = _first(r"<title[^>]*>(.*?)</title>", html)
    meta = _first(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']*)', html) or _first(
        r'<meta[^>]+content=["\']([^"\']*)["\'][^>]+name=["\']description["\']', html
    )
    h1 = _first(r"<h1[^>]*>(.*?)</h1>", html)
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.I | re.S)
    headings = [
        f"{m.group(1).upper()} {unescape(re.sub(r'<[^>]+>', '', m.group(2))).strip()}"
        for m in re.finditer(r"<(h[23])[^>]*>(.*?)</\1>", body, re.I | re.S)
    ][:40]
    text = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", body))).strip()
    return PageInfo(url, title, meta, h1, len(text.split()), headings, text[:6000])


class HttpSiteReader:
    def __init__(self, site_url: str, timeout: float = 20.0):
        self.site_url = site_url.rstrip("/") + "/"
        self.http = httpx.Client(timeout=timeout, headers={"User-Agent": UA}, follow_redirects=True)

    def page(self, url: str) -> PageInfo | None:
        try:
            r = self.http.get(url)
            r.raise_for_status()
        except httpx.HTTPError:
            return None
        return parse_page(url, r.text)

    def sitemap_urls(self) -> list[str]:
        return self.sitemap_urls_from(self.site_url + "sitemap.xml")

    def sitemap_urls_from(self, sitemap_url: str) -> list[str]:
        try:
            r = self.http.get(sitemap_url)
            r.raise_for_status()
        except httpx.HTTPError:
            return []
        return re.findall(r"<loc>\s*(.*?)\s*</loc>", r.text)

    def fetch(self, url: str, user_agent: str | None = None) -> Fetched | None:
        import time

        t0 = time.monotonic()
        try:
            r = self.http.get(url, follow_redirects=False,
                              headers={"User-Agent": user_agent} if user_agent else None)
        except httpx.HTTPError:
            return None
        ctype = r.headers.get("content-type", "")
        return Fetched(url, r.status_code, {k.lower(): v for k, v in r.headers.items()},
                       r.text if "html" in ctype else "", int((time.monotonic() - t0) * 1000))

    def robots_txt(self) -> str:
        try:
            r = self.http.get(self.site_url + "robots.txt")
            return r.text if r.status_code == 200 else ""
        except httpx.HTTPError:
            return ""

    def for_site(self, site_url: str) -> "HttpSiteReader":
        """Lecteur pour un autre site (comparaison avec les concurrents)."""
        return HttpSiteReader(site_url)

    def head(self, url: str) -> dict | None:
        try:
            r = self.http.head(url)
        except httpx.HTTPError:
            return None
        return {k.lower(): v for k, v in r.headers.items()} if r.status_code == 200 else None
