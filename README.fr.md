[English](README.md) | [Français](README.fr.md)

# 🔒 ami-local-runtime — Moteur financier local et souverain pour PME

**Preuve par l'exécution :** un moteur d'analyse financière 100 % local et souverain,
qui fait passer un classeur Excel de 100 000 lignes par un lecteur Rust et un moteur OLAP
en mémoire — **zéro sortie vers le cloud, zéro exposition au Cloud Act, zéro appel API
externe obligatoire** — tout en protégeant les classeurs Excel critiques de la corruption
de formules (le fichier source est ouvert **en lecture seule** et jamais modifié).

## Résumé exécutif

Les PME conservent leurs chiffres les plus sensibles (marges, coûts d'achat, salaires des
responsables) dans des classeurs Excel. Les outils SaaS les obligent à téléverser ces
fichiers vers des infrastructures cloud étrangères (exposition au Cloud Act, facturation
à la requête, dépendance fournisseur). **ami-local-runtime** prouve que l'alternative
est non seulement faisable, mais *plus rapide* :

- **python-calamine** (binding Rust) lit le `.xlsx` en lecture seule à vitesse native ;
- **DuckDB** (OLAP en mémoire) calcule avec une précision stricte `DECIMAL(18,4)` —
  aucune dérive en virgule flottante IEEE-754 — et une protection `NULLIF` sur chaque division ;
- **SQLite en mode WAL** sert de file OLTP de staging pour les corrections, consolidée
  sous un mutex de verrouillage de fichier exclusif en archives horodatées
  `Master_AAAAMMJJ_HHMM.xlsx` ;
- le **RBAC est physique** : trois vues SQL dans DuckDB (`v_commercial`, `v_manager`,
  `v_direction_daf`) masquent les colonnes sensibles au niveau du moteur — une tentative
  d'injection de prompt demandant les salaires en tant que *Commercial* est bloquée
  **mécaniquement**, et non par la formulation du prompt ;
- un **Ollama local** optionnel (GGUF Q4_K_M) traduit les questions métier en SQL ;
  un repli déterministe à base de règles maintient l'application **100 % fonctionnelle
hors ligne**.

## Architecture

```mermaid
flowchart LR
    subgraph GUI["Plan 1 — GUI Streamlit (src/app.py)"]
        U[Sélecteur de rôle<br/>Commercial / Manager / DAF] --> Q[Question en langage naturel]
    end
    subgraph LLM["Plan 2 — LLM local + métadonnées JSON (src/llm_translator.py)"]
        Q --> M[config/schema_metadata.json]
        Q --> O[Ollama local<br/>GGUF Q4_K_M — optionnel]
        Q --> F[Repli déterministe<br/>100 % hors ligne]
        M --> SQL[SQL généré, validé RBAC]
        O --> SQL
        F --> SQL
    end
    subgraph OLTP["Plan 3 — OLTP SQLite WAL + mutex (src/oltp_staging.py)"]
        C[Corrections / saisies] --> SQ[(staging_queue.db<br/>journal_mode=WAL)]
        SQ --> MX[Mutex à verrou de fichier exclusif]
        MX --> ARC[Master_AAAAMMJJ_HHMM.xlsx<br/>archive atomique]
    end
    subgraph OLAP["Plan 4 — Calamine Rust + DuckDB OLAP + vues RBAC"]
        X[(pme_financial_master.xlsx<br/>lecture seule)] --> CA[python-calamine<br/>lecture seule]
        CA --> SA[sanitizer.py<br/>Decimal exact]
        SA --> DB[(DuckDB<br/>DECIMAL 18,4)]
        DB --> V1[v_commercial]
        DB --> V2[v_manager]
        DB --> V3[v_direction_daf]
        SQL --> G[execute_safe_query<br/>SELECT seul, vue autorisée seule]
        G --> V1 & V2 & V3
    end
```

Quatre plans strictement séparés : **GUI Streamlit → LLM local + métadonnées JSON →
SQLite WAL OLTP / mutex → Calamine (Rust) + DuckDB OLAP avec vues RBAC.**

## Sécurité & modèle d'immunité au Cloud Act

| Menace | Mitigation (mécanique, pas basée sur le prompt) |
|---|---|
| Fuite de données vers le cloud | Aucun SDK cloud dans `requirements.txt` ; l'app tourne entièrement hors ligne ; Docker borné à `127.0.0.1` |
| Corruption de formules Excel | Classeur source ouvert **en lecture seule** via python-calamine (aucune API d'écriture) ; le runtime ne l'écrit jamais |
| Dérive flottante sur les montants | `DECIMAL(18,4)` dans DuckDB + `decimal.Decimal` en Python ; chaque division protégée par `NULLIF(x, 0)` |
| Escalade de privilèges / injection de prompt | `execute_safe_query` : SELECT seul, table mère `financial_ledger` interdite aux non-DAF, colonnes cachées (`salaire_resp_eur`, marges) rejetées au niveau SQL, vues physiques de masquage |
| Corruption concurrente des archives | SQLite WAL + mutex à verrou de fichier exclusif autour du dépilage ; archives écrites atomiquement (fichier temporaire + `os.replace`) |
| Secrets en dur | Aucun — tout est local ; configuration par variables d'environnement (`AMI_OLLAMA_URL`, `AMI_OLLAMA_MODEL`) |

## Résultats de benchmark vérifiés

Mesurés par `benchmarks/run_benchmark.py` sur cette machine contre le classeur de
100 000 lignes (`data/pme_financial_master.xlsx`, seed 42), même agrégation (chiffre
d'affaires par catégorie), temps mur via `time.perf_counter`, pic mémoire Python via
`tracemalloc`. Sortie complète : [`benchmarks/RESULTS.md`](benchmarks/RESULTS.md).

| Pipeline | Lecture + agrégation (s) | Pic mémoire (Mo) | Groupes | Clés & comptes identiques |
|---|---:|---:|---:|:---:|
| 1. Python classique (`openpyxl`/`pandas`) | **67,75** | **122,1** | 5 | ✅ |
| 2. Souverain (`python-calamine` Rust + DuckDB OLAP) | **23,26** | **61,2** | 5 | ✅ |

- **2,9× plus rapide et 2,0× moins de mémoire** avec le pipeline souverain.
- Fidélité des données : le classeur contient volontairement ~3 % de cellules « sales »
  (formats comptables français). Le pipeline classique les convertit silencieusement en
  `NaN` ; l'assainisseur souverain récupère **103 249 816,47 EUR** sur **499 778 cellules
  assainies** (222 anomalies tracées), en `DECIMAL(18,4)` exact — sans dérive flottante.

## Comparaison FinOps

| Option | Coût sur 36 mois | Confidentialité |
|---|---:|---|
| **Station de travail locale** (CPU AVX2, 16 Go RAM), amortie à ~95 EUR/mois × 36 | **≈ 3 420 EUR (fixe)** | **Totale — zéro sortie de données** |
| SaaS cloud / API à la requête | Variable (licences + requêtes + egress) | Exposition au Cloud Act, dépendance fournisseur |

```
FinOps = station locale amortie (36 mois × ~95 EUR)  vs  coûts variables API cloud + risque de confidentialité
```

## Démarrage rapide

### Python local

```bash
cd ami-local-runtime
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt   # Windows
# source .venv/bin/activate && pip install -r requirements.txt # Linux/macOS

python src/generate_synthetic_data.py --rows 100000            # régénère le jeu de données (seed=42)
python -m pytest -v                                            # doit être 100 % vert
python benchmarks/run_benchmark.py                             # écrit benchmarks/RESULTS.md
streamlit run src/app.py                                       # UI sur http://localhost:8501
```

### Docker Compose

```bash
docker compose up --build        # http://localhost:8501 (borné à 127.0.0.1 uniquement)
```

Le volume `./data` est monté en local ; aucun port n'est exposé au-delà de localhost.

## Prérequis système

- CPU avec **AVX2**, **16 Go de RAM**
- Python **3.11+**
- LLM local optionnel : **8–24 Go de VRAM** pour Ollama GGUF Q4_K_M
  (`AMI_OLLAMA_MODEL=qwen2.5-coder:7b-instruct-q4_K_M`) — l'app et les tests tournent
  100 % hors ligne sans lui grâce au repli déterministe
- Linux / Docker (`python:3.11-slim`) — **aucun COM Windows / xlwings / VBA**

## Arborescence du dépôt

```
ami-local-runtime/
├── AGENTS.md                      # règles normatives d'architecture/sécurité/code
├── README.md / README.fr.md       # ce document, EN/FR
├── docs/EXECUTIVE_BRIEF_EN.md     # fiche exécutive d'une page (MBA Executive / CAIO)
├── LICENSE                        # MIT
├── requirements.txt               # dépendances épinglées, sans cloud
├── Dockerfile                     # python:3.11-slim, Streamlit sur :8501
├── docker-compose.yml             # binding localhost uniquement, volume ./data
├── config/schema_metadata.json    # dictionnaire sémantique (injectable dans le LLM)
├── src/
│   ├── generate_synthetic_data.py # classeur « sale » déterministe de 100k lignes (seed=42)
│   ├── sanitizer.py               # cellules sales -> Decimal exact, rapport d'anomalies
│   ├── ingest_engine.py           # Calamine -> DuckDB DECIMAL(18,4) + rapports
│   ├── rbac_views.py              # 3 vues physiques + garde execute_safe_query
│   ├── oltp_staging.py            # file SQLite WAL + mutex + archives horodatées
│   ├── llm_translator.py          # Ollama local + repli déterministe hors ligne
│   └── app.py                     # UI COMEX Streamlit
├── benchmarks/run_benchmark.py    # pandas classique vs Calamine+DuckDB, écrit RESULTS.md
└── tests/                         # pytest : sanitizer, ingest/math, sécurité RBAC, mutex OLTP, LLM hors ligne
```

## Vérification obligatoire avant tout commit (voir AGENTS.md)

```bash
python -m pytest -v                 # doit être 100 % vert
python benchmarks/run_benchmark.py  # doit s'exécuter et régénérer benchmarks/RESULTS.md
```
