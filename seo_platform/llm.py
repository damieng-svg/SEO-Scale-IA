"""Accès à Claude : chaque agent obtient une réponse structurée (modèle Pydantic)."""
from __future__ import annotations

from typing import Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    pass


# Tâches simples confiées à un modèle moins cher (ANTHROPIC_MODEL_LIGHT, Sonnet par défaut).
LIGHT_SCHEMAS = {"GuidelineWatch", "CompetitorReport", "DiagramSet", "VisualReview", "GoogleRecheck",
                 "ComplianceReport", "AltTexts"}
LIGHT_AGENTS = {"proposer_balises"}


class LLM(Protocol):
    def structured(self, *, system: str, prompt: str, schema: type[T], effort: str = "high",
                   max_tokens: int = 32000, images: list[tuple[str, str]] | None = None) -> T: ...

    def run_agent(self, *, system: str, prompt: str, tools: list[dict], handlers: dict, finish_tool: str,
                  max_turns: int = 25, effort: str = "high", web_search: bool = True) -> dict: ...


class ClaudeLLM:
    """Client Claude (API Anthropic) avec sorties structurées.

    - Modèle par défaut : claude-opus-5-5 (configurable via ANTHROPIC_MODEL).
    - Réponses en streaming pour éviter les délais d'attente sur les articles longs.
    - Repli automatique côté serveur si une requête est refusée par les filtres de sécurité.
    """

    def __init__(self, model: str = "claude-opus-5-5", light_model: str = "claude-sonnet-5-5"):
        import anthropic  # import tardif : les tests n'en ont pas besoin

        self._anthropic = anthropic
        self.client = anthropic.Anthropic()  # lit ANTHROPIC_API_KEY
        self.model = model
        self.light_model = light_model or model

    def model_for(self, task: str) -> str:
        return self.light_model if task in LIGHT_SCHEMAS or task in LIGHT_AGENTS else self.model

    def structured(self, *, system: str, prompt: str, schema: type[T], effort: str = "high",
                   max_tokens: int = 32000, images: list[tuple[str, str]] | None = None) -> T:
        _check_budget(schema.__name__)
        model = self.model_for(schema.__name__)
        content: str | list = prompt
        if images:  # captures d'écran (type MIME, base64) avant la consigne
            content = [{"type": "image", "source": {"type": "url", "url": b} if m == "url" else
                        {"type": "base64", "media_type": m, "data": b}} for m, b in images]
            content.append({"type": "text", "text": prompt})
        try:
            with self.client.beta.messages.stream(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": content}],
                output_format=schema,
                output_config={"effort": effort},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            ) as stream:
                message = stream.get_final_message()
        except self._anthropic.RateLimitError as exc:
            raise LLMError(f"Limite de débit Claude atteinte : {exc}") from exc
        except self._anthropic.APIStatusError as exc:
            raise LLMError(f"Erreur API Claude ({exc.status_code}) : {exc}") from exc
        except self._anthropic.APIConnectionError as exc:
            raise LLMError(f"Connexion à Claude impossible : {exc}") from exc

        _track(model, message, schema.__name__)
        if message.stop_reason == "refusal":
            raise LLMError("Claude a refusé la demande.")
        if message.stop_reason == "max_tokens":
            raise LLMError("Réponse tronquée (max_tokens atteint).")
        text = "".join(b.text for b in message.content if b.type == "text")
        return schema.model_validate_json(text)

    def run_agent(self, **kwargs) -> dict:
        """Agent avec outils : voir `_run_agent`."""
        return _run_agent(self, **kwargs)


# ---- Boucle d'agent avec outils (utilisée par le SEO Director) ----------------

WEB_SEARCH_TOOL = {
    "type": "web_search_20260318",
    "name": "web_search",
    "max_uses": 8,
    "user_location": {"type": "approximate", "country": "FR", "timezone": "Europe/Paris"},
}


def _run_agent(llm: "ClaudeLLM", *, system: str, prompt: str, tools: list[dict], handlers: dict,
               finish_tool: str, max_turns: int = 25, effort: str = "high", web_search: bool = True) -> dict:
    """Boucle manuelle : Claude appelle nos outils jusqu'à appeler `finish_tool`, dont on renvoie l'entrée.

    Les erreurs d'un outil sont renvoyées à Claude (is_error) au lieu d'arrêter la boucle.
    """
    import json as _json

    all_tools = list(tools) + ([WEB_SEARCH_TOOL] if web_search else [])
    messages: list[dict] = [{"role": "user", "content": prompt}]
    container_id = None
    model = llm.model_for(finish_tool) if hasattr(llm, "model_for") else llm.model
    for _ in range(max_turns):
        _check_budget(f"agent:{finish_tool}")
        kwargs = dict(
            model=model, max_tokens=16000, system=system, tools=all_tools, messages=messages,
            output_config={"effort": effort}, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            # Mise en cache automatique : à chaque tour, l'historique déjà envoyé est relu à 5 % du prix.
            cache_control={"type": "ephemeral"},
        )
        if container_id:
            kwargs["container"] = container_id
        try:
            response = llm.client.beta.messages.create(**kwargs)
        except llm._anthropic.APIStatusError as exc:
            raise LLMError(f"Erreur API Claude ({exc.status_code}) : {exc}") from exc
        except llm._anthropic.APIConnectionError as exc:
            raise LLMError(f"Connexion à Claude impossible : {exc}") from exc
        _track(model, response, f"agent:{finish_tool}")
        if getattr(response, "container", None):
            container_id = response.container.id
        if response.stop_reason == "refusal":
            raise LLMError("Claude a refusé la demande.")
        messages.append({"role": "assistant", "content": response.content})
        if response.stop_reason == "pause_turn":
            continue
        calls = [b for b in response.content if b.type == "tool_use"]
        if not calls:
            messages.append({"role": "user", "content": f"Continue ton travail et termine en appelant l'outil {finish_tool}."})
            continue
        results = []
        for call in calls:
            if call.name == finish_tool:
                return dict(call.input)
            handler = handlers.get(call.name)
            try:
                if handler is None:
                    raise ValueError(f"outil inconnu : {call.name}")
                output = handler(dict(call.input))
                results.append({"type": "tool_result", "tool_use_id": call.id,
                                "content": _json.dumps(output, ensure_ascii=False, default=str)[:30000]})
            except Exception as exc:  # renvoyé à Claude pour qu'il corrige son appel
                results.append({"type": "tool_result", "tool_use_id": call.id, "is_error": True,
                                "content": f"Erreur : {exc}"})
        messages.append({"role": "user", "content": results})
    raise LLMError(f"L'agent n'a pas terminé en {max_turns} tours.")



def _check_budget(usage: str) -> None:
    from . import costs

    try:
        costs.check(_usage_label(usage) if usage.startswith("agent:") else usage)
    except costs.BudgetExceeded as exc:
        raise LLMError(f"Appel Claude non lancé : {exc}. Réglable avec ANTHROPIC_MAX_USD_PER_RUN / "
                       "ANTHROPIC_MAX_USD_PER_MONTH dans Railway.") from exc


def _track(model: str, message, usage: str) -> None:
    """Note les jetons et recherches web d'une réponse Claude pour le compteur de coûts."""
    from . import costs

    u = getattr(message, "usage", None)
    if u is None:
        return
    stu = getattr(u, "server_tool_use", None)
    costs.track("anthropic", model,
                (getattr(u, "input_tokens", 0) or 0) + int((getattr(u, "cache_creation_input_tokens", 0) or 0) * 1.25)
                + int((getattr(u, "cache_read_input_tokens", 0) or 0) * 0.05),
                getattr(u, "output_tokens", 0) or 0,
                getattr(stu, "web_search_requests", 0) if stu else 0,
                usage=_usage_label(usage))


def _usage_label(raw: str) -> str:
    return {"agent:terminer_journee": "SEO Director (enquête)", "agent:rendre_analyse": "SEO Analyst",
            "DirectorDaily": "SEO Director (rapport)", "ComplianceReport": "Legal Reviewer", "LegalFixes": "Legal Reviewer",
            "MetaProposal": "Technical SEO", "TechAudit": "Technical SEO", "SchemaProposal": "Technical SEO", "LinkPlan": "Technical SEO",
            "agent:proposer_balises": "Technical SEO", "ContentPlan": "Content Strategist",
            "ArticleDraft": "Content Writer", "Corrections": "Content Writer", "DiagramSet": "Content Writer", "GoogleReview": "Relecteur Google", "GoogleRecheck": "Contre-vérification Google", "VisualReview": "Relecture de la page publiée", "CompetitorReport": "Veille concurrents", "AltTexts": "Technical SEO", "AuthorityPlan": "Autorité",
            "GuidelineWatch": "Veille Google", "ContentBrief": "Content Strategist", "AnalystReport": "SEO Analyst"}.get(raw, raw if not raw.startswith("agent:") else "Agents")
