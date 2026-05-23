# Context-v1 : Système d'Agents Autonomes Multi-Spécialisés

Un système intelligent d'agents autonomes basés sur des modèles de langage (LLM), conçu pour orchestrer des tâches complexes en cybersécurité, recherche, développement et monitoring en temps réel.

## 🎯 Architecture Générale

Le projet repose sur une architecture multi-agents inspirée de la mythologie grecque, où chaque agent remplit une fonction spécifique :

```
┌─────────────────────────────────────────────┐
│        ARÈS (Agent Principal)               │
│    Orchestrateur & Interface Utilisateur    │
├─────────────────────────────────────────────┤
│  ├─ Athéna   : Cybersécurité & Monitoring  │
│  ├─ Apollon  : Recherche Web                │
│  ├─ Héphaïstos : Développement & Code      │
│  ├─ Hades    : [Spécialisé]                │
│  └─ Mémoire Partagée & Outils Communs     │
└─────────────────────────────────────────────┘
```

## 🤖 Agents Disponibles

### **Arès** (Orchestrateur Principal)
- **Rôle** : Agent principal qui coordonne tous les autres agents
- **Capacités** : 
  - Reçoit les demandes de l'utilisateur
  - Alerte et escalade les problèmes de sécurité
  - Déploie les sous-agents appropriés
  - Gère la mémoire et le contexte global

### **Athéna** (Cybersécurité)
- **Rôle** : Agent autonome de surveillance réseau
- **Capacités** :
  - Scan des ports ouverts (détection automatique toutes les N minutes)
  - Comparaison avec une baseline de sécurité
  - Détection d'anomalies en temps réel
  - Analyse intelligente des vulnérabilités
  - Alerte d'Arès en cas de port critique détecté
- **Ports Critiques Surveillés** : Telnet, RPC, NetBIOS, SMB, SQL Server, MySQL, RDP, PostgreSQL, VNC, Redis, MongoDB

### **Apollon** (Recherche Web)
- **Rôle** : Agent spécialisé en recherche et synthèse d'informations
- **Capacités** :
  - Recherche web via DuckDuckGo
  - Extraction et synthèse de contenu de pages
  - Validation de sécurité des URLs (injection prevention)
  - Retour factuel d'informations à Arès

### **Héphaïstos** (Développement)
- **Rôle** : Agent spécialisé en développement et génération de code
- **Capacités** :
  - Génération et optimisation de code
  - Analyse de code existant
  - Support multi-langage

### **Hades** (Spécialisé)
- **Rôle** : Agent additif pour fonctionnalités futures

## 🛠 Stack Technologique

### Modèles de Langage (LLM)
- **LM Studio** (local) : `mistralai/ministral-3-14b-reasoning` ou modèles personnalisés
- **OpenAI API** : Support optionnel pour GPT
- **Groq API** : Modèles rapides (`llama-3.3-70b-versatile`, etc.)
- **Ollama** : Modèles locaux spécialisés (`qwen2.5-coder:7b` pour Athéna)

### Dépendances Principales
- `openai` : Client API LLM
- `requests` : Requêtes HTTP
- `beautifulsoup4` : Extraction de contenu web
- `ddgs` : Recherche DuckDuckGo
- Autres : détection de ports, sécurité réseau

## 📁 Structure du Projet

```
Context-v1/
├── agents/
│   ├── Ares_model.py        # Agent orchestrateur principal
│   ├── athena.py            # Agent cybersécurité
│   ├── apollon.py           # Agent recherche web
│   ├── hephaistos.py        # Agent développement
│   ├── hades.py             # Agent spécialisé
│   ├── config.py            # Configuration centralisée
│   ├── memory.py            # Système de mémoire partagée
│   ├── monitor.py           # Monitoring & orchestration
│   ├── security.py          # Outils de sécurité réseau
│   └── tools.py             # Outils & utilities communs
├── data/
│   ├── athena_baseline.json # Baseline de sécurité
│   ├── memory.json          # Mémoire persistante des agents
│   ├── monitor_baseline.json# Baseline de monitoring
│   └── monitor_log.txt      # Logs d'événements
├── workspace/               # Espace de travail temporaire
├── .venv310/                # Environnement virtuel Python 3.10
├── ares.bat                 # Script de lancement (Windows)
└── README.md               # Cette documentation
```

## 🚀 Installation & Configuration

### Prérequis
- Python 3.10+
- LM Studio (ou autre source d'API LLM)
- Ollama (pour modèles locaux spécialisés)
- Groq API Key (optionnel)

### Configuration
1. **Activez l'environnement virtuel** :
   ```powershell
   .venv310\Scripts\Activate.ps1
   ```

2. **Configurez `agents/config.py`** :
   ```python
   # API LLM
   LM_API_URL = "http://localhost:1234/v1"  # LM Studio local
   LM_API_KEY = "lm-studio"
   
   # Groq (optionnel)
   GROQ_API_KEY = "votre-clé-groq"
   GROQ_MODEL = "llama-3.3-70b-versatile"
   ```

3. **Lancez LM Studio** :
   - Ouvrez LM Studio
   - Chargez le modèle recommandé : `mistralai/ministral-3-14b-reasoning`
   - Activez le serveur local (port 1234)

### Lancement
```powershell
python agents/monitor.py           # Lancez le monitoring
# ou
ares.bat                           # Windows
```

## 📊 Système de Communication Inter-Agents

### Mémoire Partagée
- Tous les agents partagent une mémoire persistante (`memory.json`)
- Format structuré avec compression automatique
- Historique des interactions conservé

### Alertes & Événements
- Athéna dépose des alertes dans `monitor_alert.json`
- Arès lit et traite ces alertes
- Les utilisateurs reçoivent les notifications consolidées

## 🔒 Sécurité

### Contrôles Implémentés
- Validation des URLs contre les patterns d'injection
- Détection de ports critiques
- Baseline de sécurité customizable
- Logging complet des événements

### Configuration de Sécurité Athéna
Ports critiques surveillés dans `security.py` :
- Services non-chiffrés (Telnet)
- Accès distant non sécurisé (RDP, VNC)
- Bases de données exposées (SQL Server, PostgreSQL, MongoDB)
- Services d'administration (RPC, SMB)

## 📈 Monitoring & Logs

- **Logs centralisés** : `data/monitor_log.txt`
- **Baselines** : Créées à l'installation, comparées en temps réel
- **Alertes en temps réel** : Athéna scan toutes les N minutes (configurable)

## 🎓 Utilisation Typique

### Scénario 1 : Surveillance Réseau Continue
```
Utilisateur → Arès → Athéna (scan ports) → Détection d'anomalie 
→ Athéna analyse → Alerte à Arès → Notification utilisateur
```

### Scénario 2 : Recherche Contextuelle
```
Utilisateur → Arès (demande info) → Apollon (recherche web) 
→ Synthèse → Réponse Arès à l'utilisateur
```

### Scénario 3 : Développement Assisté
```
Utilisateur → Arès (demande code) → Héphaïstos (génération) 
→ Code optimisé → Validation Arès → Retour utilisateur
```

## 🔧 Maintenance & Dépannage

### Vérifier l'État du Système
```powershell
# Consultez les logs
Get-Content data/monitor_log.txt -Tail 50

# Vérifiez la mémoire des agents
Get-Content data/memory.json
```

### Réinitialiser les Baselines
1. Supprimez `data/athena_baseline.json` et `data/monitor_baseline.json`
2. Relancez le système (nouvelles baselines générées automatiquement)

### Erreurs Courantes
- **"LM API non accessible"** : Vérifiez que LM Studio est en cours d'exécution
- **"Port déjà utilisé"** : Changez le port dans `config.py`
- **"Mémoire saturée"** : La compression automatique s'active (voir `memory.py`)

## 📝 Fichiers de Configuration Clés

| Fichier | Description |
|---------|-------------|
| `config.py` | URLs d'API, clés, modèles |
| `memory.py` | Gestion mémoire inter-agents |
| `security.py` | Outils de scan réseau |
| `tools.py` | Utilities partagées |
| `monitor.py` | Boucle principale d'orchestration |

## 🌟 Cas d'Usage Idéaux

✅ Monitoring réseau continu et autonome  
✅ Alertes de sécurité en temps réel  
✅ Recherche web assistée par IA  
✅ Développement de code automatisé  
✅ Orchestration de tâches complexes  
✅ Analyse intelligente d'anomalies  

## 📄 Licence & Contribution

Ce projet est conçu pour une utilisation personnelle/professionnelle. Les contributions et améliorations sont bienvenues.

---

**Version** : 1.0 (Context-v1)  
**Dernière mise à jour** : Mai 2026  
**Auteur** : Système Multi-Agents Autonomes  
