"""Accès à Claude : chaque agent obtient une réponse structurée (modèle Pydantic)."""
from __future__ import annotations

from typing import Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    pass


class LLM(Protocol):
    def structured(self, *, system: str, prompt: str, schema: type[T], effort: str = "high",
                   max_tokens: int = 32000) -> T: ...


class ClaudeLLM:
    """Client Claude (API Anthropic) avec sorties structurées.

    - Modèle par défaut : claude-opus-5-5 (configurable via ANTHROPIC_MODEL).
    - Réponses en streaming pour éviter les délais d'attente sur les articles longs.
    - Repli automatique côté serveur si une requête est refusée par les filtres de sécurité.
    """

    def __init__(self, model: str = "claude-opus-5-5"):
        import anthropic  # import tardif : les tests n'en ont pas besoin

        self._anthropic = anthropic
        self.client = anthropic.Anthropic()  # lit ANTHROPIC_API_KEY
        self.model = model

    def structured(self, *, system: str, prompt: str, schema: type[T], effort: str = "high",
                   max_tokens: int = 32000) -> T:
        try:
            with self.client.beta.messages.stream(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": prompt}],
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

        if message.stop_reason == "refusal":
            raise LLMError("Claude a refusé la demande.")
        if message.stop_reason == "max_tokens":
            raise LLMError("Réponse tronquée (max_tokens atteint).")
        text = "".join(b.text for b in message.content if b.type == "text")
        return schema.model_validate_json(text)
