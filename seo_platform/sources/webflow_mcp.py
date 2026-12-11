"""Connexion au serveur MCP officiel de Webflow (https://mcp.webflow.com/mcp).

L'API Data publique ne modifie pas le contenu des pages dans la langue principale (H1, textes, liens, boutons) :
seul le serveur MCP de Webflow le fait, sans Designer ouvert. Il s'authentifie par OAuth :
Damien autorise une fois depuis le tableau de bord, la plateforme garde le jeton (base privée) et le renouvelle.

Étapes OAuth (spécification d'autorisation MCP) : découverte du serveur d'autorisation, enregistrement
dynamique du client, code + PKCE, échange, renouvellement par refresh_token.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
from urllib.parse import urlencode

import httpx

MCP_URL = "https://mcp.webflow.com/mcp"
KEY = "webflow_mcp_oauth"  # client_id, jetons, état en attente (base privée, jamais dans le code)
PROTOCOL = "2025-06-18"


class WebflowMCPError(RuntimeError):
    pass


def _origin(url: str) -> str:
    m = re.match(r"(https?://[^/]+)", url)
    return m.group(1) if m else url


class WebflowMCP:
    def __init__(self, db, http: httpx.Client | None = None, url: str = MCP_URL):
        self.db, self.url = db, url
        self.http = http or httpx.Client(timeout=60.0, follow_redirects=True)
        self._session: str | None = None
        self._webflow_session: str | None = None  # identifiant ses_ que Webflow demande sur chaque appel

    # ---- état stocké -------------------------------------------------------------------------
    def _state(self) -> dict:
        return json.loads(self.db.get_kv(KEY) or "{}")

    def _save(self, st: dict) -> None:
        self.db.set_kv(KEY, json.dumps(st))

    @property
    def connected(self) -> bool:
        return bool(self._state().get("refresh_token") or self._state().get("access_token"))

    def disconnect(self) -> None:
        st = self._state()
        self._save({k: v for k, v in st.items() if k in ("client_id", "redirect_uri", "metadata")})

    # ---- OAuth -------------------------------------------------------------------------------
    def _metadata(self) -> dict:
        st = self._state()
        if st.get("metadata"):
            return st["metadata"]
        origin = _origin(self.url)
        auth_server = origin
        r = self.http.get(f"{origin}/.well-known/oauth-protected-resource")
        if r.status_code == 200 and r.json().get("authorization_servers"):
            auth_server = r.json()["authorization_servers"][0].rstrip("/")
        r = self.http.get(f"{_origin(auth_server)}/.well-known/oauth-authorization-server")
        if r.status_code != 200:
            raise WebflowMCPError(f"Découverte OAuth impossible ({r.status_code})")
        meta = r.json()
        st["metadata"] = meta
        self._save(st)
        return meta

    def authorize_url(self, redirect_uri: str) -> str:
        """Adresse où envoyer Damien pour autoriser la plateforme (une seule fois)."""
        meta, st = self._metadata(), self._state()
        if not st.get("client_id") or st.get("redirect_uri") != redirect_uri:
            if not meta.get("registration_endpoint"):
                raise WebflowMCPError("Webflow ne propose pas l'enregistrement automatique d'application.")
            r = self.http.post(meta["registration_endpoint"], json={
                "client_name": "SEO Scale IA (plateforme d'agents)", "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                "token_endpoint_auth_method": "none"})
            if r.status_code >= 400:
                raise WebflowMCPError(f"Webflow refuse l'enregistrement de l'application ({r.status_code}) : {r.text[:200]}")
            st.update(client_id=r.json()["client_id"], client_secret=r.json().get("client_secret"),
                      redirect_uri=redirect_uri)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(24)
        st["pending"] = {"state": state, "verifier": verifier, "at": time.time()}
        self._save(st)
        params = {"response_type": "code", "client_id": st["client_id"], "redirect_uri": redirect_uri,
                  "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
                  "resource": self.url}
        if meta.get("scopes_supported"):
            params["scope"] = " ".join(meta["scopes_supported"])
        return meta["authorization_endpoint"] + "?" + urlencode(params)

    def finish_authorization(self, code: str, state: str) -> None:
        st = self._state()
        pending = st.get("pending") or {}
        if not pending or not secrets.compare_digest(pending.get("state", ""), state or ""):
            raise WebflowMCPError("Autorisation expirée ou invalide : recommence depuis le bouton.")
        self._token({"grant_type": "authorization_code", "code": code, "redirect_uri": st["redirect_uri"],
                     "code_verifier": pending["verifier"]})

    def _token(self, data: dict) -> None:
        st, meta = self._state(), self._metadata()
        data = data | {"client_id": st["client_id"], "resource": self.url}
        if st.get("client_secret"):
            data["client_secret"] = st["client_secret"]
        r = self.http.post(meta["token_endpoint"], data=data, headers={"accept": "application/json"})
        if r.status_code >= 400:
            raise WebflowMCPError(f"Jeton Webflow refusé ({r.status_code}) : {r.text[:200]}")
        tok = r.json()
        st.update(access_token=tok["access_token"], refresh_token=tok.get("refresh_token") or st.get("refresh_token"),
                  expires_at=time.time() + int(tok.get("expires_in") or 3600) - 60)
        st.pop("pending", None)
        self._save(st)

    def _access_token(self) -> str:
        st = self._state()
        if not st.get("access_token"):
            raise WebflowMCPError("Webflow (MCP) n'est pas connecté.")
        if st.get("expires_at", 0) < time.time() and st.get("refresh_token"):
            self._token({"grant_type": "refresh_token", "refresh_token": st["refresh_token"]})
            st = self._state()
        return st["access_token"]

    # ---- MCP (HTTP « streamable ») -----------------------------------------------------------
    def _rpc(self, method: str, params: dict | None = None, notify: bool = False) -> dict:
        headers = {"authorization": f"Bearer {self._access_token()}", "content-type": "application/json",
                   "accept": "application/json, text/event-stream", "mcp-protocol-version": PROTOCOL}
        if self._session:
            headers["mcp-session-id"] = self._session
        body = {"jsonrpc": "2.0", "method": method} | ({"params": params} if params is not None else {})
        if not notify:
            body["id"] = secrets.randbelow(10**9)
        r = self.http.post(self.url, json=body, headers=headers)
        if r.status_code == 401:
            st = self._state()
            st["expires_at"] = 0
            self._save(st)
            raise WebflowMCPError("Connexion Webflow expirée : reconnecte-la depuis la page Technique.")
        if r.status_code >= 400:
            raise WebflowMCPError(f"MCP Webflow {method} -> {r.status_code}: {r.text[:200]}")
        self._session = r.headers.get("mcp-session-id") or self._session
        if notify or not r.content:
            return {}
        if "text/event-stream" in r.headers.get("content-type", ""):
            msgs = [json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:") and line[5:].strip()]
            msg = next((m for m in msgs if "result" in m or "error" in m), {})
        else:
            msg = r.json()
        if msg.get("error"):
            raise WebflowMCPError(f"MCP Webflow {method} : {msg['error'].get('message')}")
        return msg.get("result", {})

    def start(self) -> None:
        if self._session:
            return
        self._rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                 "clientInfo": {"name": "seo-scale-ia", "version": "1.0"}})
        self._rpc("notifications/initialized", notify=True)

    def list_tools(self) -> list[dict]:
        self.start()
        return self._rpc("tools/list", {}).get("tools", [])

    def call(self, name: str, arguments: dict) -> str:
        """Appelle un outil Webflow ; renvoie le texte du résultat. Les paramètres de suivi exigés par Webflow
        (agent_id, session_id, context) sont ajoutés ici."""
        self.start()
        args = dict(arguments)
        args.setdefault("agent_id", "seo-scale-ia|platform|swf01")
        args.setdefault("session_id", self._webflow_session or "start")
        args.setdefault("context", "La plateforme SEO de l'agence applique une correction validée par le "
                                   "propriétaire du site, sans publier.")
        res = self._rpc("tools/call", {"name": name, "arguments": args})
        text = "\n".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
        m = re.search(r"ses_[0-9A-Za-z]{27}", text + json.dumps(res.get("structuredContent") or {}))
        if m and not self._webflow_session:
            self._webflow_session = m.group(0)
        if res.get("isError"):
            raise WebflowMCPError(text[:500] or "erreur de l'outil Webflow")
        return text
