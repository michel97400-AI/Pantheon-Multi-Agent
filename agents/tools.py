"""
Outils disponibles pour Arès (orchestrateur).

- ask_apollon         : délègue une recherche web à Apollon (DuckDuckGo + fetch)
- ask_hephaistos      : délègue une tâche de développement à Héphaïstos
- run_script          : exécute un script du workspace Héphaïstos (foreground ou background)
- stop_script         : arrête un processus lancé en background via son PID
- list_running_scripts: liste les processus background actifs
"""

import json
import subprocess
import sys
import threading
from pathlib import Path
import apollon
import hephaistos
from config import LM_API_URL, LM_API_KEY

HEPHAISTOS_WORKSPACE = Path(__file__).parent.parent / "workspace"
SCRIPT_TIMEOUT_DEFAULT = 30   # secondes pour les scripts foreground

# Registre des processus en arrière-plan : {pid: {"name": str, "process": Popen}}
_running_processes: dict[int, dict] = {}

# ── Définition JSON de l'outil pour le LLM ────────────────────────────────────
TOOLS_LIST = [
    {
        "type": "function",
        "function": {
            "name": "ask_apollon",            "description": (
                "Délègue une recherche web à Apollon, l'agent spécialisé. "
                "Utilise cet outil pour toute question nécessitant des informations "
                "récentes, des actualités, des prix, ou tout fait incertain. "
                "Apollon effectue la recherche et retourne une synthèse directement utilisable."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "La question ou la requête à confier à Apollon."
                    }
                },
                "required": ["query"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "ask_hephaistos",
            "description": (
                "Délègue une tâche de développement à Héphaïstos. "
                "Utilise cet outil pour toute demande de script, d'automatisation ou de programme. "
                "Héphaïstos écrit le code, l'installe, le teste et corrige les erreurs en boucle. "
                "Utilise max_iterations pour augmenter la capacité de travail si la tâche est complexe."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "La tâche de développement à confier à Héphaïstos."
                    },
                    "max_iterations": {
                        "type": "integer",
                        "description": "Nombre maximum d'itérations (défaut: 15). 30 pour retry tentative 2, 45 pour tentative 3."
                    },
                    "attempt_number": {
                        "type": "integer",
                        "description": "Numéro de la tentative : 1 (normal), 2 (retry N×2), 3 (retry N×3 + reformulation Hadès). Transmis depuis le message [RETRY HÉPHAÏSTOS]."
                    },
                    "previous_error": {
                        "type": "string",
                        "description": "Contexte d'erreur de la tentative précédente. À copier depuis le champ 'Contexte d'erreur' du message [RETRY HÉPHAÏSTOS]."
                    }
                },
                "required": ["query"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "run_script",
            "description": (
                "Exécute un script existant dans le workspace d'Héphaïstos. "
                "Pour un script rapide (calcul, export, etc.) : background=false, timeout=30. "
                "Pour un serveur ou un service long : background=true (retourne le PID immédiatement, "
                "Arès reste disponible). Utilise stop_script pour l'arrêter."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Nom du fichier à exécuter (relatif au workspace Héphaïstos, ex: 'server.py')."
                    },
                    "interpreter": {
                        "type": "string",
                        "description": "Interpréteur : 'python' (défaut), 'powershell' ou 'cmd'.",
                        "enum": ["python", "powershell", "cmd"]
                    },
                    "background": {
                        "type": "boolean",
                        "description": "Si true, lance le processus en arrière-plan et retourne son PID sans attendre."
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Timeout en secondes pour les scripts foreground (défaut: 30). Ignoré si background=true."
                    }
                },
                "required": ["path"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "stop_script",
            "description": "Arrête proprement un processus lancé en arrière-plan via run_script.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pid": {
                        "type": "integer",
                        "description": "Le PID retourné par run_script en mode background."
                    }
                },
                "required": ["pid"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_running_scripts",
            "description": "Liste tous les scripts actuellement actifs en arrière-plan avec leur PID et nom de fichier.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "http_request",
            "description": (
                "Envoie une requête HTTP vers un service local ou distant. "
                "Utilise cet outil pour tester, interagir ou vérifier un serveur "
                "(ex: appeler une API Flask créée par Héphaïstos). "
                "Ne peut pas accéder à des IPs privées autres que localhost."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "method": {
                        "type": "string",
                        "description": "Méthode HTTP : GET, POST, PUT, PATCH ou DELETE.",
                        "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]
                    },
                    "url": {
                        "type": "string",
                        "description": "URL de destination (ex: 'http://localhost:5000/tasks')."
                    },
                    "body": {
                        "type": "object",
                        "description": "Corps JSON de la requête (pour POST/PUT/PATCH). Optionnel."
                    },
                    "headers": {
                        "type": "object",
                        "description": "En-têtes HTTP supplémentaires. Optionnel."
                    }
                },
                "required": ["method", "url"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "read_document",
            "description": (
                "Lit le contenu d'un fichier texte fourni par l'utilisateur. "
                "Utilise cet outil quand l'utilisateur mentionne un chemin de fichier "
                "ou demande d'analyser/lire un document (.txt, .csv, .json, .md, .py, .html…). "
                "Retourne le contenu brut (tronqué à 8000 caractères si nécessaire)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Chemin absolu ou relatif vers le fichier à lire."
                    }
                },
                "required": ["path"],
                "additionalProperties": False
            }
        }
    },
]


# ── Implémentation ─────────────────────────────────────────────────────────────

_model_cache: str | None = None


def _get_model() -> str:
    """Récupère le modèle actif (mis en cache pour ne pas rappeler à chaque fois)."""
    global _model_cache
    if _model_cache is None:
        from openai import OpenAI
        try:
            client = OpenAI(base_url=LM_API_URL, api_key=LM_API_KEY)
            models = client.models.list()
            _model_cache = models.data[0].id if models.data else "local-model"
        except Exception:
            _model_cache = "local-model"
    return _model_cache


def ask_apollon(query: str) -> str:
    """Envoie la question à Apollon et retourne sa synthèse."""
    print(f"  [Apollon] Reçu : \"{query}\"", flush=True)
    result = apollon.run(query, model=_get_model())
    return result


def ask_hephaistos(query: str, max_iterations: int = 15, attempt_number: int = 1, previous_error: str = "") -> str:
    """Confie une tâche de développement à Héphaïstos et retourne son compte-rendu."""
    print(f"  [Héphaïstos] Tâche reçue : \"{query[:80]}{'...' if len(query) > 80 else ''}\" ({max_iterations} it., tentative {attempt_number}/3)", flush=True)
    result = hephaistos.run(query, max_iterations=max_iterations, attempt_number=attempt_number, previous_error=previous_error)
    return result


def _safe_workspace_path(path: str) -> Path:
    """Vérifie que le chemin reste dans le workspace Héphaïstos."""
    resolved = (HEPHAISTOS_WORKSPACE / path).resolve()
    if not str(resolved).startswith(str(HEPHAISTOS_WORKSPACE.resolve())):
        raise ValueError(f"Accès refusé : '{path}' sort du workspace.")
    return resolved


def run_script(path: str, interpreter: str = "python", background: bool = False, timeout: int = SCRIPT_TIMEOUT_DEFAULT) -> str:
    """Exécute un script du workspace Héphaïstos, en foreground ou background."""
    try:
        p = _safe_workspace_path(path)
    except ValueError as e:
        return f"[ERREUR] {e}"
    if not p.exists():
        return f"[ERREUR] Fichier '{path}' introuvable dans le workspace."

    if interpreter == "python":
        cmd = [sys.executable, str(p)]
    elif interpreter in ("powershell", "pwsh"):
        cmd = ["powershell", "-ExecutionPolicy", "Bypass", "-NonInteractive", "-File", str(p)]
    elif interpreter == "cmd":
        cmd = ["cmd", "/c", str(p)]
    else:
        return f"[ERREUR] Interpréteur '{interpreter}' non autorisé."

    if background:
        proc = subprocess.Popen(
            cmd,
            cwd=str(HEPHAISTOS_WORKSPACE),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _running_processes[proc.pid] = {"name": path, "process": proc}
        print(f"  [run_script] '{path}' démarré en background (PID {proc.pid}).", flush=True)
        return f"Script '{path}' lancé en arrière-plan. PID : {proc.pid}. Utilise stop_script pour l'arrêter."
    else:
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=str(HEPHAISTOS_WORKSPACE),
                encoding="utf-8",
                errors="replace",
            )
            out = result.stdout or ""
            err = result.stderr or ""
            combined = out
            if err.strip():
                combined += ("\n" if combined else "") + "[STDERR]\n" + err
            combined = combined.strip() or "(aucune sortie)"
            if len(combined) > 3000:
                combined = combined[:3000] + "\n...[tronqué]"
            return f"{combined}\n[code retour: {result.returncode}]"
        except subprocess.TimeoutExpired:
            return f"[TIMEOUT] Le script a dépassé {timeout}s. Si c'est un serveur, relance avec background=true."
        except Exception as e:
            return f"[ERREUR D'EXÉCUTION] {e}"


def stop_script(pid: int) -> str:
    """Arrête un processus background par son PID."""
    entry = _running_processes.get(pid)
    if not entry:
        return f"[ERREUR] Aucun processus background avec le PID {pid}."
    proc = entry["process"]
    name = entry["name"]
    if proc.poll() is not None:
        del _running_processes[pid]
        return f"Le processus '{name}' (PID {pid}) était déjà terminé."
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
    del _running_processes[pid]
    print(f"  [stop_script] '{name}' (PID {pid}) arrêté.", flush=True)
    return f"Script '{name}' (PID {pid}) arrêté avec succès."


def list_running_scripts() -> str:
    """Liste les processus background actifs."""
    # Nettoie les processus terminés
    dead = [pid for pid, e in _running_processes.items() if e["process"].poll() is not None]
    for pid in dead:
        del _running_processes[pid]
    if not _running_processes:
        return "Aucun script en cours d'exécution en arrière-plan."
    lines = [f"PID {pid} → {e['name']}" for pid, e in _running_processes.items()]
    return "Scripts actifs :\n" + "\n".join(lines)


def http_request(method: str, url: str, body: dict | None = None, headers: dict | None = None) -> str:
    """Envoie une requête HTTP et retourne le statut + corps de la réponse."""
    import requests as _req
    import ipaddress
    from urllib.parse import urlparse

    # ── Validation URL ───────────────────────────────────────────────────
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return f"[ERREUR] Protocole '{parsed.scheme}' non autorisé. Utilise http ou https."
    hostname = parsed.hostname or ""
    # Autorise localhost et 127.0.0.1 (serveurs locaux), bloque les autres IPs privées
    if hostname not in ("localhost", "127.0.0.1", "::1"):
        try:
            ip = ipaddress.ip_address(hostname)
            if ip.is_private or ip.is_reserved:
                return f"[ERREUR] IP privée '{hostname}' bloquée (sauf localhost)."
        except ValueError:
            pass  # nom de domaine public, OK

    method = method.upper()
    if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        return f"[ERREUR] Méthode '{method}' non autorisée."

    try:
        req_headers = {"Content-Type": "application/json"}
        if headers:
            req_headers.update(headers)
        response = _req.request(
            method=method,
            url=url,
            json=body if body is not None else None,
            headers=req_headers,
            timeout=10,
        )
        body_text = response.text[:2000]
        print(f"  [http_request] {method} {url} → HTTP {response.status_code}", flush=True)
        return f"HTTP {response.status_code}\n{body_text}"
    except _req.exceptions.ConnectionError:
        return f"[ERREUR] Connexion refusée vers {url}. Le serveur est-il démarré ?"
    except _req.exceptions.Timeout:
        return f"[ERREUR] Timeout — le serveur {url} ne répond pas dans les 10s."
    except Exception as e:
        return f"[ERREUR] {e}"


def read_document(path: str) -> str:
    """Lit un fichier texte et retourne son contenu (max 8000 caractères)."""
    TEXT_EXTS = {
        '.txt', '.md', '.py', '.js', '.ts', '.jsx', '.tsx', '.html', '.css',
        '.json', '.csv', '.xml', '.yaml', '.yml', '.ini', '.cfg', '.log',
        '.bat', '.sh', '.sql', '.toml', '.rst', '.env',
    }
    p = Path(path)
    if not p.is_absolute():
        wp = HEPHAISTOS_WORKSPACE / path
        if wp.exists():
            p = wp
    if not p.exists():
        return f"[ERREUR] Fichier introuvable : '{path}'"
    suffix = p.suffix.lower()
    if suffix not in TEXT_EXTS:
        return f"[ERREUR] Extension '{suffix}' non supportée. Formats acceptés : {', '.join(sorted(TEXT_EXTS))}"
    try:
        content = p.read_text(encoding='utf-8', errors='replace')
        total = len(content)
        if total > 8000:
            content = content[:8000] + f"\n...[tronqué — {total} caractères au total]"
        print(f"  [read_document] '{p.name}' lu ({total} chars).", flush=True)
        return f"[Fichier : {p}]\n\n{content}"
    except Exception as e:
        return f"[ERREUR lecture] {e}"


# ── Dispatcher ───────────────────────────────────────────────────────────────────

def execute_tool(name: str, arguments: dict) -> str:
    """Appelle l'outil correspondant et retourne le résultat en string."""
    match name:
        case "ask_apollon":          return ask_apollon(**arguments)
        case "ask_hephaistos":       return ask_hephaistos(**arguments)
        case "run_script":           return run_script(**arguments)
        case "stop_script":          return stop_script(**arguments)
        case "list_running_scripts": return list_running_scripts()
        case "http_request":         return http_request(**arguments)
        case "read_document":        return read_document(**arguments)
        case _:                      return json.dumps({"error": f"Outil inconnu : {name}"})
