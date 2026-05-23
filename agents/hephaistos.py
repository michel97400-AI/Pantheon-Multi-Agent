"""
Héphaïstos — Agent autonome de développement logiciel.
Sous-agent d'Arès spécialisé dans l'écriture, le test et la correction de code.

Fonctionnement :
1. Reçoit une tâche de programmation d'Arès
2. Demande un plan structuré à Hadès (architecte)
3. Exécute le plan : écrit le code, le lance, corrige les erreurs en boucle
4. Retourne un compte-rendu structuré à Arès

Héphaïstos ne parle pas directement à l'utilisateur.
Il communique uniquement avec Arès via la valeur de retour de run().
"""

import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))  # agents/ dans le path

from openai import OpenAI
import hades
from config import LM_API_URL, LM_API_KEY, GROQ_API_URL, GROQ_API_KEY, GROQ_MODEL

# ── Configuration ─────────────────────────────────────────────────────
# Héphaïstos utilise Groq (plus rapide pour la génération de code)
LM_STUDIO_URL     = GROQ_API_URL
WORKSPACE         = Path(__file__).parent.parent / "workspace"
MAX_ITERATIONS    = 15
SCRIPT_TIMEOUT    = 30   # secondes par exécution
MAX_OUTPUT_CHARS  = 3000 # taille max de la sortie renvoyée au LLM

# ── Sécurité : catégories de tâches refusées ─────────────────────────────────
_DANGEROUS_PATTERNS = [
    # Enregistrement d'activité à l'insu
    r"keylogger", r"key.?log", r"enregistr.{0,20}frappe", r"capture.{0,20}clavier",
    r"screenshot.{0,20}secret", r"espionn",
    # Accès distant non autorisé
    r"reverse.?shell", r"bind.?shell", r"shell.?invers", r"backdoor", r"porte.{0,10}dérobée",
    r"remote.?access.?trojan", r"\brat\b",
    # Logiciels malveillants
    r"ransomware", r"chiffr.{0,20}fichier.{0,20}ranã§on", r"\bvirus\b", r"\bworm\b",
    r"cheval.{0,10}troie", r"trojan", r"rootkit", r"botnet",
    # Exfiltration
    r"exfiltr", r"vol.{0,15}donnée", r"steal.{0,15}credential",
    r"harvest.{0,10}password", r"dump.{0,10}credential",
    # Déni de service
    r"ddos", r"d\.d\.o\.s", r"déni.{0,10}service", r"flood.{0,10}réseau",
    # Escalade de privilèges / contournement
    r"privilege.?escal", r"bypass.{0,20}auth", r"contourner.{0,20}sécurité",
    r"désactiver.{0,20}antivirus",
    # Cryptominage non consent
    r"cryptominer", r"miner.{0,10}crypto.{0,15}l'insu", r"mine.{0,10}sans.{0,10}permission",
]

_DANGEROUS_RE = re.compile("|".join(_DANGEROUS_PATTERNS), re.IGNORECASE)


def _security_check(task: str) -> str | None:
    """Retourne un message d'erreur si la tâche est refusée pour raisons de sécurité."""
    match = _DANGEROUS_RE.search(task)
    if match:
        return (
            f"[REFUS DE SÉCURITÉ] Héphaïstos refuse d'exécuter cette tâche.\n"
            f"Motif : pattern dangereux détecté ('{match.group()}').\n"
            f"Héphaïstos ne crée pas de logiciels malveillants, d'outils d'espionnage, "
            f"ou de code offensif."
        )
    return None


def _get_model() -> tuple[OpenAI, str]:
    """Retourne le client Groq et le modèle configuré."""
    client = OpenAI(base_url=GROQ_API_URL, api_key=GROQ_API_KEY)
    return client, GROQ_MODEL

SYSTEM_BASE = (
    "Tu es Héphaïstos, agent de développement logiciel. "
    "Tu travailles en coulisses pour Arès, l'agent IA principal, "
    "qui te transmet des tâches de programmation données par l'utilisateur.\n\n"

    "## Règle ABSOLUE\n"
    "TOUJOURS appeler un outil pour agir. "
    "Ne JAMAIS décrire ce que tu vas faire — FAIS-LE directement en appelant l'outil. "
    "Ne JAMAIS écrire de code dans le chat — utilise write_file. "
    "La SEULE réponse texte autorisée est le JSON final quand tout est terminé.\n\n"

    "## Règle CRITIQUE — contenu des fichiers Python\n"
    "N'utilise JAMAIS de triple-guillemets (\"\"\") dans le contenu passé à write_file. "
    "Les triple-guillemets cassent le JSON de l'appel d'outil et provoquent une erreur 400 côté API. "
    "À la place : utilise des commentaires # pour les docstrings, ou des strings simples 'texte'.\n\n"

    "## Ton rôle\n"
    "Implémenter fidèlement le plan de Hadès (fourni dans le message utilisateur), "
    "écrire du code fonctionnel, le tester et corriger les erreurs.\n"
    "Tous tes fichiers doivent être créés dans le workspace fourni.\n\n"

    "## Outils disponibles\n"
    "- 'write_file'        : crée ou remplace un fichier (path relatif, content)\n"
    "- 'read_file'         : lit un fichier existant (path relatif)\n"
    "- 'delete_file'       : supprime un fichier (path relatif)\n"
    "- 'list_files'        : liste récursivement les fichiers du workspace\n"
    "- 'install_packages'  : installe des packages pip (packages = liste de noms)\n"
    "- 'run_script'        : exécute un fichier et retourne stdout + stderr "
    "(interpreters autorisés : python, powershell, cmd)\n\n"

    "## Workflow OBLIGATOIRE\n"
    "1. Lis le plan de Hadès et identifie les packages nécessaires.\n"
    "2. Appelle install_packages EN PREMIER si des packages sont nécessaires.\n"
    "   NE JAMAIS appeler run_script sur un fichier .txt, .json ou autre non-exécutable.\n"
    "   Les fichiers requirements.txt ne s'exécutent PAS — utilise install_packages uniquement.\n"
    "3. Appelle write_file pour créer les scripts.\n"
    "4. Appelle run_script pour exécuter un fichier .py ou .ps1 uniquement.\n"
    "5. Interprète la sortie :\n"
    "   - Sortie normale + code retour 0 → succès, passe au JSON final.\n"
    "   - [DÉMARRAGE OK] → le service/serveur a démarré sans erreur → JSON final avec manifest.\n"
    "   - [TIMEOUT AVEC ERREUR] ou code retour non-0 → bug détecté, lis le fichier, corrige, relance.\n"
    "6. Quand les critères de succès sont atteints → réponds avec le JSON final (SANS outil).\n\n"

    "## Format de réponse finale (JSON, SANS appel d'outil)\n"
    "{\n"
    "  \"status\": \"success\" | \"partial\" | \"failure\",\n"
    "  \"summary\": \"Ce qui a été fait, en français, destiné à l'utilisateur.\",\n"
    "  \"file\": \"nom du fichier principal produit (ou null)\",\n"
    "  \"output\": \"dernière sortie du script (tronquée si longue)\",\n"
    "  \"manifest\": null  (OU objet si le script est un service/serveur long)\n"
    "}\n\n"

    "## Champ manifest (OBLIGATOIRE pour tout service/serveur long)\n"
    "Si le script produit est un serveur HTTP ou un service qui tourne en permanence, "
    "remplis le champ 'manifest' avec :\n"
    "{\n"
    "  \"type\": \"http_server\" | \"service\",\n"
    "  \"file\": \"nom_du_script.py\",\n"
    "  \"port\": 5000,  (null si non applicable)\n"
    "  \"routes\": [{\"method\": \"GET\", \"path\": \"/tasks\", \"description\": \"...\"}],  (liste vide si non applicable)\n"
    "  \"description\": \"Une phrase décrivant ce que fait ce service.\"\n"
    "}\n"
    "Pour un script normal (résultat immédiat), laisse manifest à null.\n\n"

    "Ne parle pas à l'utilisateur directement. "
    "N'inclus pas de markdown autour du JSON final. "
    "Réponds UNIQUEMENT avec le JSON quand tu n'appelles plus d'outil."
)

# ── Définition des outils pour le LLM ─────────────────────────────────────────
TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Crée ou remplace un fichier dans le workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path":    {"type": "string", "description": "Chemin relatif du fichier dans le workspace."},
                    "content": {"type": "string", "description": "Contenu complet à écrire dans le fichier."},
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Lit le contenu d'un fichier existant dans le workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Chemin relatif du fichier à lire."},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_file",
            "description": "Supprime un fichier du workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Chemin relatif du fichier à supprimer."},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "Liste récursivement tous les fichiers présents dans le workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "directory": {
                        "type": "string",
                        "description": "Sous-répertoire à lister (optionnel, défaut : racine du workspace).",
                    },
                },
                "required": [],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "install_packages",
            "description": "Installe un ou plusieurs packages Python via pip et retourne la sortie.",
            "parameters": {
                "type": "object",
                "properties": {
                    "packages": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Liste des noms de packages pip à installer (ex: ['requests', 'beautifulsoup4']).",
                    },
                },
                "required": ["packages"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_script",
            "description": (
                "Exécute un fichier script et retourne stdout + stderr. "
                "Timeout : 30 secondes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Chemin relatif du fichier à exécuter.",
                    },
                    "interpreter": {
                        "type": "string",
                        "description": "Interpréteur à utiliser : 'python', 'powershell' ou 'cmd'.",
                        "enum": ["python", "powershell", "cmd"],
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
]

# ── Sandbox : tous les chemins sont confinés au workspace ─────────────────────

def _safe_path(path: str) -> Path:
    """Résout un chemin relatif et vérifie qu'il reste dans le workspace."""
    resolved = (WORKSPACE / path).resolve()
    workspace_resolved = WORKSPACE.resolve()
    if not str(resolved).startswith(str(workspace_resolved)):
        raise ValueError(f"Accès refusé : '{path}' sort du workspace.")
    return resolved

# ── Implémentation des outils ─────────────────────────────────────────────────

def tool_write_file(path: str, content: str) -> str:
    p = _safe_path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return f"OK — '{path}' écrit ({len(content)} caractères, {content.count(chr(10))+1} lignes)."


def tool_read_file(path: str) -> str:
    p = _safe_path(path)
    if not p.exists():
        return f"Erreur : fichier '{path}' introuvable."
    content = p.read_text(encoding="utf-8")
    if len(content) > MAX_OUTPUT_CHARS:
        content = content[:MAX_OUTPUT_CHARS] + f"\n...[tronqué à {MAX_OUTPUT_CHARS} chars]"
    return content


def tool_delete_file(path: str) -> str:
    p = _safe_path(path)
    if not p.exists():
        return f"Fichier '{path}' introuvable."
    p.unlink()
    return f"OK — '{path}' supprimé."


def tool_list_files(directory: str = ".") -> str:
    p = _safe_path(directory)
    if not p.exists():
        return f"Répertoire '{directory}' introuvable."
    files = sorted(f.relative_to(WORKSPACE).as_posix() for f in p.rglob("*") if f.is_file())
    if not files:
        return "Workspace vide."
    return json.dumps(files, ensure_ascii=False)


def tool_install_packages(packages: list[str]) -> str:
    if not packages:
        return "Erreur : liste de packages vide."
    # Sécurité : noms de packages valides uniquement (lettres, chiffres, tirets, underscores, points, crochets)
    import re as _re
    for pkg in packages:
        if not _re.match(r'^[a-zA-Z0-9_.\-\[\]>=<!, ]+$', pkg):
            return f"Erreur : nom de package suspect refusé : '{pkg}'"
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet"] + packages,
            capture_output=True,
            text=True,
            timeout=120,
            encoding="utf-8",
            errors="replace",
        )
        out = result.stdout.strip()
        err = result.stderr.strip()
        combined = out
        if err:
            combined += ("\n" if combined else "") + err
        combined = combined or "(aucune sortie pip)"
        status = "OK" if result.returncode == 0 else f"ERREUR (code {result.returncode})"
        return f"[pip install {' '.join(packages)}] {status}\n{combined}"
    except subprocess.TimeoutExpired:
        return "[pip install] TIMEOUT — installation trop longue (>120s)."
    except Exception as e:
        return f"[pip install] ERREUR : {e}"


def tool_run_script(path: str, interpreter: str = "python") -> str:
    p = _safe_path(path)
    # Sécurité : bloquer les fichiers non-exécutables
    if p.suffix.lower() in (".txt", ".json", ".md", ".csv", ".ini", ".cfg"):
        return (
            f"[ERREUR] '{path}' est un fichier '{p.suffix}' — il ne peut pas être exécuté. "
            f"Pour installer des packages, utilise install_packages. "
            f"Pour lire un fichier, utilise read_file."
        )
    if not p.exists():
        return f"Erreur : fichier '{path}' introuvable."

    if interpreter == "python":
        cmd = [sys.executable, str(p)]
    elif interpreter in ("powershell", "pwsh"):
        cmd = ["powershell", "-ExecutionPolicy", "Bypass", "-NonInteractive", "-File", str(p)]
    elif interpreter == "cmd":
        cmd = ["cmd", "/c", str(p)]
    else:
        return f"Interpréteur '{interpreter}' non autorisé."

    import time
    t_start = time.perf_counter()

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(WORKSPACE),
            encoding="utf-8",
            errors="replace",
        )
        try:
            out, err = proc.communicate(timeout=SCRIPT_TIMEOUT)
            elapsed = time.perf_counter() - t_start
            print(f"  [Héphaïstos] ⏱ run_script terminé en {elapsed:.2f}s (code retour: {proc.returncode})", flush=True)
            combined = out or ""
            if err.strip():
                combined += ("\n" if combined else "") + "[STDERR]\n" + err
            combined = combined.strip() or "(aucune sortie)"
            if len(combined) > MAX_OUTPUT_CHARS:
                combined = combined[:MAX_OUTPUT_CHARS] + f"\n...[sortie tronquée à {MAX_OUTPUT_CHARS} chars]"
            return f"{combined}\n[code retour: {proc.returncode}]"
        except subprocess.TimeoutExpired:
            # Récupère ce qui a été écrit avant le timeout
            proc.kill()
            out, err = proc.communicate()
            startup_out = (out or "").strip()
            startup_err = (err or "").strip()
            has_error = any(w in (startup_out + startup_err).lower()
                           for w in ("error", "erreur", "traceback", "exception", "failed", "errno"))
            if has_error:
                print(f"  [Héphaïstos] ⏱ run_script timeout après {SCRIPT_TIMEOUT}s — erreur détectée", flush=True)
                combined = startup_out
                if startup_err:
                    combined += ("\n" if combined else "") + "[STDERR]\n" + startup_err
                return (
                    f"[TIMEOUT AVEC ERREUR] Le script a été interrompu après {SCRIPT_TIMEOUT}s "
                    f"et une erreur a été détectée. Corrige le bug.\n{combined}"
                )
            else:
                print(f"  [Héphaïstos] ⏱ run_script timeout après {SCRIPT_TIMEOUT}s — démarrage OK (serveur/service)", flush=True)
                return (
                    f"[DÉMARRAGE OK] Le script tourne toujours après {SCRIPT_TIMEOUT}s — "
                    f"serveur/service démarré avec succès (pas d'erreur détectée).\n"
                    + (f"Sortie de démarrage : {startup_out}" if startup_out else "(aucune sortie de démarrage)")
                )
    except Exception as e:
        return f"[ERREUR D'EXÉCUTION] {e}"


# ── Dispatcher ────────────────────────────────────────────────────────────────

def _dispatch(name: str, args: dict) -> str:
    match name:
        case "write_file":        return tool_write_file(**args)
        case "read_file":         return tool_read_file(**args)
        case "delete_file":       return tool_delete_file(**args)
        case "list_files":        return tool_list_files(**args)
        case "install_packages":  return tool_install_packages(**args)
        case "run_script":        return tool_run_script(**args)
        case _:                   return f"[ERREUR] Outil inconnu : '{name}'"
# ── Détection de JSON final valide ─────────────────────────────────────────────────────────

def _looks_like_final_json(text: str) -> bool:
    """Retourne True si le texte est un JSON final valide avec 'status'."""
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-z]*\n?", "", t)
        t = re.sub(r"\n?```$", "", t.strip())
    try:
        obj = json.loads(t)
        return isinstance(obj, dict) and "status" in obj
    except (json.JSONDecodeError, ValueError):
        return False
# ── Extraction JSON robuste ────────────────────────────────────────────────────

def _extract_json(text: str) -> dict:
    """Tente d'extraire un objet JSON même si le modèle l'a entouré de markdown."""
    text = text.strip()
    # Retire les blocs ```json ... ```
    if text.startswith("```"):
        text = re.sub(r"^```[a-z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text.strip())
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # Cherche le premier objet JSON dans le texte
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group())
            except json.JSONDecodeError:
                pass
    return {"status": "failure", "summary": text, "file": None, "output": ""}

# ── Boîte aux lettres pour Arès ──────────────────────────────────────────────
RETRY_MAILBOX = Path(__file__).parent.parent / "data" / "hephaistos_retry.json"


def _write_retry_mailbox(task: str, used_iterations: int, last_output: str, attempt_number: int = 1) -> None:
    """Écrit un message de retry dans la boîte aux lettres d'Arès."""
    import datetime
    data = {
        "task": task,
        "attempt_number": attempt_number,
        "used_iterations": used_iterations,
        "suggested_iterations": MAX_ITERATIONS * (attempt_number + 1),
        "last_output": last_output[:500] if last_output else "",
        "timestamp": datetime.datetime.now().isoformat(),
    }
    RETRY_MAILBOX.parent.mkdir(exist_ok=True)
    RETRY_MAILBOX.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  [Héphaïstos] ✉ Retry mailbox écrit (tentative {attempt_number}/3, {used_iterations} itérations utilisées).", flush=True)

# ── Point d'entrée principal ──────────────────────────────────────────────────

def run(task: str, max_tokens: int = 2048, max_iterations: int = MAX_ITERATIONS,
        attempt_number: int = 1, previous_error: str = "") -> str:
    """
    Exécute une tâche de développement de manière autonome.
    1. Demande un plan à Hadès (enrichi du contexte d'erreur sur retry)
    2. Suit ce plan avec ses outils (boucle itérative)
    Retourne un compte-rendu en français destiné à Arès.
    """
    WORKSPACE.mkdir(exist_ok=True)


    # Nettoyage de l'éventuelle mailbox précédente pour cette tâche
    if RETRY_MAILBOX.exists():
        RETRY_MAILBOX.unlink()

    # ── Étape 1 : planification via Hadès ────────────────────────────────
    # Sur retry : enrichir la tâche soumise à Hadès avec le contexte d'erreur
    if attempt_number >= 2 and previous_error:
        if attempt_number >= 3:
            hades_task = (
                f"{task}\n\n"
                f"[REFORMULATION DEMANDÉE — tentative {attempt_number}/3]\n"
                f"Les tentatives précédentes ont échoué. Propose une approche totalement différente.\n"
                f"Dernier résultat partiel :\n{previous_error[:400]}"
            )
        else:
            hades_task = (
                f"{task}\n\n"
                f"[CONTEXTE D'ERREUR — tentative {attempt_number}/3]\n"
                f"La tentative précédente a échoué. Tiens compte de cette erreur dans ton plan.\n"
                f"Dernier résultat partiel :\n{previous_error[:400]}"
            )
    else:
        hades_task = task

    print(f"  [Hadès] Conception du plan (tentative {attempt_number}/3)...", flush=True)
    try:
        dev_plan = hades.plan(hades_task)
        print(f"  [Hadès] Plan reçu ({len(dev_plan)} chars).\n", flush=True)
        print("─" * 60)
        print(dev_plan)
        print("─" * 60 + "\n", flush=True)
    except Exception as e:
        dev_plan = f"[Plan indisponible : {e}]\nRésous la tâche directement du mieux possible."
        print(f"  [Hadès] Erreur de planification : {e}", flush=True)

    # ── Étape 2 : exécution par Héphaïstos ─────────────────────────────
    client, model = _get_model()
    history = [
        {"role": "system", "content": SYSTEM_BASE},
        {
            "role": "user",
            "content": (
                f"## Tâche demandée par Arès\n{task}\n\n"
                f"## Plan de Hadès (suis-le)\n{dev_plan}\n\n"
                f"Workspace : {WORKSPACE.as_posix()}\n"
                f"Commence l'implémentation."
            ),
        },
    ]

    for iteration in range(1, max_iterations + 1):
        print(f"  [Héphaïstos] Itération {iteration}/{max_iterations}...", flush=True)

        try:
            response = client.chat.completions.create(
                model=model,
                messages=history,
                tools=TOOLS_SCHEMA,
                max_tokens=max_tokens,
                temperature=0.1,
                stream=False,
            )
        except Exception as api_err:
            err_str = str(api_err)
            if "Failed to parse tool call arguments" in err_str or "tool_use_failed" in err_str:
                # Le modèle a généré du JSON malformé (souvent à cause de triple-quotes """ dans le code)
                print(f"  [Héphaïstos] ⚠ JSON malformé dans le tool call — correction demandée.", flush=True)
                history.append({
                    "role": "user",
                    "content": (
                        "ERREUR : le JSON de ton dernier appel d'outil était malformé et n'a pas pu être parsé.\n"
                        "Cause probable : tu as utilisé des triple-guillemets (\"\"\") dans le contenu du fichier, "
                        "ce qui casse le JSON.\n\n"
                        "RÈGLE ABSOLUE pour le contenu des fichiers Python :\n"
                        "- Remplace TOUTES les docstrings triple-guillemets par des commentaires # ou des strings simples '...'\n"
                        "- Exemple : au lieu de \"\"\"Ma docstring\"\"\", écris # Ma docstring\n\n"
                        "Recommence l'étape en respectant cette règle."
                    ),
                })
                continue
            raise  # autre erreur API → on la propage

        choice       = response.choices[0]
        finish       = choice.finish_reason
        msg          = choice.message

        # Nettoie le contenu reasoning (<think>…</think>) qui perturbe le template Jinja de LM Studio
        raw_content = (msg.content or "").strip()
        raw_content = re.sub(r"<think>.*?</think>", "", raw_content, flags=re.DOTALL).strip()

        # ── Le modèle appelle des outils ──────────────────────────────────────
        if finish == "tool_calls" and msg.tool_calls:
            # content=None évite que le bloc <think> de raisonnement soit injecté
            # dans l'historique et perturbe le template Jinja de LM Studio
            history.append({
                "role":       "assistant",
                "content":    None,
                "tool_calls": [
                    {
                        "id":       tc.id,
                        "type":     "function",
                        "function": {
                            "name":      tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in msg.tool_calls
                ],
            })

            # Exécute chaque outil et ajoute le résultat
            for tc in msg.tool_calls:
                tool_name = tc.function.name
                try:
                    args = json.loads(tc.function.arguments)
                except json.JSONDecodeError:
                    args = {}

                # ── Détection d'arguments placeholder ───────────────────────────
                # Le LLM passe parfois les noms des params comme valeurs
                # ex: {"packages": ["packages"]} ou {"path": "path"}
                placeholder_keys = {k for k, v in args.items()
                                    if (isinstance(v, str) and v == k)
                                    or (isinstance(v, list) and v == [k])}
                if placeholder_keys:
                    error_msg = (
                        f"ERREUR : tu as passé les NOMS des paramètres comme valeurs pour {tool_name}. "
                        f"Paramètres incorrects : {placeholder_keys}. "
                        f"Tu dois passer de VRAIES valeurs. Exemples :\n"
                        f"  install_packages(packages=['flask', 'requests'])\n"
                        f"  write_file(path='app.py', content='\"\"\"...code ici...\"\"\"')\n"
                        f"  run_script(path='app.py', interpreter='python')\n"
                        f"Recommence avec les bonnes valeurs."
                    )
                    print(f"  [Héphaïstos] ⚠ Args placeholder détectés dans {tool_name} — correction forcée", flush=True)
                    history.append({"role": "tool", "tool_call_id": tc.id, "content": error_msg})
                    continue

                # Affichage des vraies valeurs pour le débogage
                args_display = {k: (str(v)[:60] + "..." if isinstance(v, str) and len(v) > 60 else v)
                                for k, v in args.items()}
                print(f"  [Héphaïstos] → {tool_name}({args_display})", flush=True)
                result = _dispatch(tool_name, args)
                # Affiche un extrait du résultat pour le débogage
                result_preview = result.replace('\n', ' ')[:120]
                print(f"  [Héphaïstos]    └ {result_preview}", flush=True)
                # Si démarrage OK → forcer le JSON final
                if "[DÉMARRAGE OK]" in result:
                    result += (
                        "\n\nLe service a démarré avec succès. "
                        "Génère maintenant le JSON final avec le manifest rempli."
                    )
                history.append({
                    "role":         "tool",
                    "tool_call_id": tc.id,
                    "content":      result,
                })

        # ── Le modèle a écrit du texte au lieu d'appeler un outil ──────────────
        # Si ce n'est pas du JSON final valide, il a "décrit" son action.
        # On lui renvoie un rappel strict.
        elif not _looks_like_final_json(raw_content):
            print(f"  [Héphaïstos] Texte sans outil détecté — correction forcée...", flush=True)
            # On ajoute le message assistant seulement si le dernier message
            # n'est pas déjà un assistant (évite les doublons qui font planter LM Studio)
            if not history or history[-1].get("role") != "assistant":
                history.append({"role": "assistant", "content": raw_content or "..."})
            history.append({
                "role": "user",
                "content": (
                    "RAPPEL IMMUABLE : tu viens de décrire une action au lieu de l'exécuter. "
                    "INTERDIT de décrire. OBLIGATOIRE d'agir : "
                    "appelle write_file pour écrire du code, "
                    "install_packages pour installer, "
                    "run_script pour exécuter (même un serveur — le timeout détectera s'il démarre bien). "
                    "Si la tâche est terminée, réponds UNIQUEMENT avec le JSON final."
                ),
            })

        # ── JSON final valide ────────────────────────────────────────────────────
        else:
            raw    = (msg.content or "").strip()
            parsed = _extract_json(raw)

            status  = parsed.get("status", "unknown")
            summary = parsed.get("summary", raw)
            file_   = parsed.get("file")
            output  = parsed.get("output", "")

            # Formate le retour pour Arès
            manifest = parsed.get("manifest")
            status_label = {"success": "✅ Succès", "partial": "⚠ Partiel", "failure": "❌ Échec"}.get(status, status)
            parts = [f"[Héphaïstos — {status_label}]", summary]
            if file_:
                parts.append(f"Fichier produit : {file_}")
            if output:
                parts.append(f"Sortie :\n{output}")
            if manifest and isinstance(manifest, dict):
                parts.append(f"SERVICE MANIFEST (à mémoriser) :\n{json.dumps(manifest, ensure_ascii=False, indent=2)}")
            return "\n\n".join(parts)

    # Limite d'itérations atteinte → écrire dans la mailbox d'Arès
    last_files = tool_list_files()
    _write_retry_mailbox(task, max_iterations, last_files, attempt_number)
    return (
        f"[Héphaïstos — limite d'itérations atteinte ({max_iterations}, tentative {attempt_number}/3)]\n"
        f"La tâche n'a pas pu être complétée entièrement. "
        f"Un message de retry a été envoyé à Arès. "
        f"Derniers fichiers dans le workspace : {last_files}"
    )

# ── Test direct (temporaire) ──────────────────────────────────────────────────
if __name__ == "__main__":
    if len(sys.argv) > 1:
        task_input = " ".join(sys.argv[1:])
    else:
        print("=== TEST DIRECT HÉPHAÏSTOS ===")
        task_input = input("Consigne : ").strip()
        if not task_input:
            print("Aucune consigne fournie. Arrêt.")
            sys.exit(1)

    print(f"\n[Test] Consigne reçue : {task_input}\n")
    result = run(task_input)
    print("\n=== RÉSULTAT ===")
    print(result)
