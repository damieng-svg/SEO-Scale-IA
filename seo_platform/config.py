"""Configuration lue depuis les variables d'environnement.

Aucune clé ni donnée client ne doit être écrite dans le code : tout passe par
l'environnement (fichier .env en local, secrets de l'hébergeur en production).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    """Charge un fichier .env simple (CLE=valeur) sans écraser l'environnement."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass
class Settings:
    site_url: str = "https://www.seo-avocat.fr/"
    public_url: str = "https://seo-scale-ia-production.up.railway.app"  # adresse du tableau de bord (retour OAuth)
    gsc_property: str = "https://www.seo-avocat.fr/"
    database_path: str = "data/seo_platform.db"

    # Claude
    anthropic_model: str = "claude-opus-5-5"
    anthropic_model_light: str = "claude-sonnet-5-5"  # tâches simples (relectures, veilles, schémas)
    max_heavy_tasks_per_run: int = 0  # 0 = toutes les tâches dues tournent (seule limite : plafond du mois)

    # Google Search Console (compte de service, JSON complet ou chemin du fichier)
    gsc_credentials_json: str = ""
    gsc_credentials_file: str = ""

    # Webflow
    webflow_token: str = ""
    webflow_site_id: str = "67703de676cc0636f9d582ca"  # seo-avocat.fr (identifiant public, pas un secret)
    webflow_blog_collection_id: str = ""
    # Correspondance champs internes -> slugs des champs de la collection Blog
    webflow_blog_fields: dict[str, str] = field(
        default_factory=lambda: {
            "name": "name",
            "slug": "slug",
            "body": "post-body",
            "summary": "post-summary",
            "meta_title": "meta-title",
            "meta_description": "meta-description",
        }
    )

    # Sources complémentaires (facultatives)
    bing_api_key: str = ""
    dataforseo_login: str = ""
    dataforseo_password: str = ""
    dataforseo_max_calls: int = 20  # appels par mois (~0,09 $ chacun) : plafond de dépense
    dataforseo_max_serp: int = 40  # pages Google par mois (~0,002 $ chacune)
    dataforseo_max_rank: int = 50  # suivi hebdomadaire des requêtes clés (~0,004 $ chacune)
    pagespeed_api_key: str = ""  # facultatif : PageSpeed Insights marche sans clé (quota réduit)
    calcom_api_key: str = ""
    ga4_property_id: str = ""
    clarity_api_token: str = ""  # Microsoft Clarity > Settings > Data Export
    clarity_project_id: str = ""  # facultatif : pour les liens directs vers les enregistrements

    # Tableau de bord et déclenchement
    dashboard_user: str = "damien"
    dashboard_password: str = ""
    run_token: str = ""

    # Cadence
    max_daily_proposals: int = 5
    strategist_weekday: int = 0  # 0 = lundi

    @property
    def gsc_enabled(self) -> bool:
        return bool(self.gsc_credentials_json or self.gsc_credentials_file)

    @property
    def webflow_enabled(self) -> bool:
        return bool(self.webflow_token)


def load_settings(env_file: str | Path = ".env") -> Settings:
    _load_dotenv(Path(env_file))
    s = Settings()
    env = os.environ
    s.site_url = env.get("SITE_URL", s.site_url)
    s.public_url = env.get("PUBLIC_URL", s.public_url).rstrip("/")
    s.gsc_property = env.get("GSC_PROPERTY", s.gsc_property)
    s.database_path = env.get("DATABASE_PATH", s.database_path)
    s.anthropic_model = env.get("ANTHROPIC_MODEL", s.anthropic_model)
    s.anthropic_model_light = env.get("ANTHROPIC_MODEL_LIGHT", s.anthropic_model_light)
    s.max_heavy_tasks_per_run = int(env.get("MAX_HEAVY_TASKS_PER_RUN", s.max_heavy_tasks_per_run))
    s.gsc_credentials_json = env.get("GSC_CREDENTIALS_JSON", "")
    s.gsc_credentials_file = env.get("GSC_CREDENTIALS_FILE", "")
    s.webflow_token = env.get("WEBFLOW_TOKEN", "")
    s.webflow_site_id = env.get("WEBFLOW_SITE_ID", s.webflow_site_id)
    s.webflow_blog_collection_id = env.get("WEBFLOW_BLOG_COLLECTION_ID", "")
    if env.get("WEBFLOW_BLOG_FIELDS"):
        s.webflow_blog_fields.update(json.loads(env["WEBFLOW_BLOG_FIELDS"]))
    s.bing_api_key = env.get("BING_WEBMASTER_API_KEY", "")
    s.pagespeed_api_key = env.get("PAGESPEED_API_KEY", "")
    s.dataforseo_login = env.get("DATAFORSEO_LOGIN", "")
    s.dataforseo_password = env.get("DATAFORSEO_PASSWORD", "")
    s.dataforseo_max_calls = int(env.get("DATAFORSEO_MAX_CALLS_PER_MONTH", s.dataforseo_max_calls))
    s.dataforseo_max_serp = int(env.get("DATAFORSEO_MAX_SERP_PER_MONTH", s.dataforseo_max_serp))
    s.dataforseo_max_rank = int(env.get("DATAFORSEO_MAX_RANK_PER_MONTH", s.dataforseo_max_rank))
    s.calcom_api_key = env.get("CALCOM_API_KEY", "")
    s.ga4_property_id = env.get("GA4_PROPERTY_ID", "")
    s.clarity_api_token = env.get("CLARITY_API_TOKEN", "")
    s.clarity_project_id = env.get("CLARITY_PROJECT_ID", "")
    s.dashboard_user = env.get("DASHBOARD_USER", s.dashboard_user)
    s.dashboard_password = env.get("DASHBOARD_PASSWORD", "")
    s.run_token = env.get("RUN_TOKEN", "")
    s.max_daily_proposals = int(env.get("MAX_DAILY_PROPOSALS", s.max_daily_proposals))
    s.strategist_weekday = int(env.get("STRATEGIST_WEEKDAY", s.strategist_weekday))
    return s
