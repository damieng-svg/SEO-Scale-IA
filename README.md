# SEO Scale IA

Une équipe d'agents IA (propulsée par Claude) qui pilote chaque jour le SEO de **www.seo-avocat.fr**.
Les agents analysent, proposent, rédigent et contrôlent. **Damien valide.** Rien n'est publié sans son accord.

## Comment ça marche au quotidien

```
06:00  GitHub Actions réveille l'application
       │
       ├─ 1. Corrections : les agents reprennent ce que tu as renvoyé avec un commentaire
       ├─ 2. SEO Analyst : Search Console (28 j vs 28 j précédents), opportunités, reculs, cannibalisation
       ├─ 3. Content Writer : rédige les articles des briefs que tu as validés
       ├─ 4. Technical SEO : nouveaux titles/metas pour les pages au CTR anormalement bas
       ├─ 5. Content Strategist (le lundi, ou si la file est vide) : briefs de contenus
       ├─ 6. Technical SEO (le lundi) : audit des pages du sitemap
       │     └─ Legal Reviewer contrôle chaque contenu (RIN, publicité des avocats, allégations)
       └─ 7. SEO Director : rapport du jour + décisions attendues
       
Matin  Tu ouvres le tableau de bord → Valider / Demander une correction / Refuser (+ commentaire)
       ├─ Title/meta validé → modifié dans Webflow (tu publies le site toi-même)
       ├─ Brief validé → rédigé le lendemain par le Content Writer
       └─ Article validé → créé en brouillon dans le CMS Webflow
```

Au maximum 5 nouvelles propositions par jour (réglable), pour que la validation prenne 10 minutes.

## L'équipe

| Agent | Rôle |
|---|---|
| SEO Director | Coordonne, priorise, rédige le rapport quotidien |
| SEO Analyst | Search Console : positions, CTR, reculs, opportunités |
| Technical SEO | Titles, metas, audit technique des pages |
| Content Strategist | Mots-clés, cocons, briefs de contenus |
| Content Writer | Rédaction des articles à partir des briefs validés |
| Legal Reviewer | Contrôle déontologique de chaque contenu |

Les consignes de chaque agent sont dans [`seo_platform/prompts/`](seo_platform/prompts/) (modifiables).
Le **guide éditorial** (modifiable dans le tableau de bord) et **tes derniers commentaires** sont
injectés dans chaque agent : c'est leur mémoire, ils s'améliorent avec tes retours.

## Essayer tout de suite (sans aucune clé)

```bash
pip install -r requirements.txt
python -m seo_platform demo
# → http://localhost:8000  (identifiant damien / mot de passe demo)
```

La démo utilise des données fictives (faux Claude, fausse Search Console).

## Mise en production

1. **Rendre ce dépôt privé** (GitHub → Settings → Danger zone). Ne jamais y mettre de clé : tout passe par
   les variables d'environnement (voir [`.env.example`](.env.example)).
2. **Clé API Claude** : console.anthropic.com → API Keys → `ANTHROPIC_API_KEY`.
3. **Search Console** : Google Cloud → créer un projet → activer « Google Search Console API » →
   créer un compte de service → clé JSON → `GSC_CREDENTIALS_JSON`. Puis dans Search Console →
   Paramètres → Utilisateurs → ajouter l'adresse du compte de service (droit « Restreint »).
4. **Webflow** (facultatif au début) : Site settings → Apps & integrations → API access → token avec
   les droits *Pages* et *CMS* en lecture/écriture → `WEBFLOW_TOKEN`, `WEBFLOW_SITE_ID`,
   `WEBFLOW_BLOG_COLLECTION_ID`. Sans Webflow, les validations sont à reporter à la main.
   Le blog actuel est en pages statiques : les titles/metas sont modifiés automatiquement, mais le corps
   d'un article validé est à coller à la main (bouton « HTML à copier »). Passer le blog en collection CMS
   permettrait aux agents de créer les articles en brouillon directement.
5. **Hébergement** : par exemple Railway (offre Hobby) avec le `Dockerfile` et un volume monté sur `/data`.
   Renseigner les variables, dont `DASHBOARD_PASSWORD` et `RUN_TOKEN` (deux longues chaînes aléatoires).
6. **Réveil quotidien** : dans GitHub → Settings → Secrets → Actions, ajouter `APP_URL`
   (ex. `https://seo-scale.up.railway.app`) et `RUN_TOKEN`. Le workflow `agents-quotidiens.yml` tourne à 05:00 UTC.

## Budget mensuel estimé

| Poste | Estimation |
|---|---|
| Hébergement (Railway Hobby + volume) | ~5 à 10 $ |
| API Claude (claude-opus-5-5, ~1 passage/jour, 2 articles/semaine) | ~20 à 35 $ |
| GitHub Actions, Search Console, Webflow API | 0 $ |
| **Total** | **~25 à 45 $/mois** |

À ajuster selon le volume réel ; la consommation est visible dans la console Anthropic.

## Développement

```bash
pip install -r requirements-dev.txt
python -m pytest
python -m seo_platform run     # un passage des agents (nécessite les clés)
python -m seo_platform serve   # le tableau de bord
```

Structure :

```
seo_platform/
  agents/        les 6 agents + formats de sortie (schemas.py)
  prompts/       consignes des agents (Markdown)
  sources/       Search Console, lecture du site, Webflow
  analysis.py    calculs GSC déterministes (sans IA)
  publisher.py   exécution des propositions validées
  web/           tableau de bord (FastAPI + Jinja2)
  db.py          SQLite : propositions, décisions, retours, historique
```

## Prochaines étapes prévues

- GA4 (prises de rendez-vous) pour relier le SEO aux dossiers.
- Google Business Profile (agent Local SEO).
- Veille concurrentielle et données de volumes (DataForSEO ou Semrush).
- Multi-sites : un espace par cabinet client.
