"""
Module de mémoire persistante pour Arès.
- Lit/écrit memory.json
- Injecte la mémoire dans le system prompt
- Extrait les faits importants en fin de session (appel API séparé)
- Compresse la mémoire si elle devient trop longue (appel API séparé)
"""

import json
import os
from datetime import date
from pathlib import Path
from openai import OpenAI

MEMORY_FILE = Path(__file__).parent.parent / "data" / "memory.json"
MEMORY_MAX_CHARS = 2000   # seuil avant compression automatique

# ── Structure par défaut ──────────────────────────────────────────────────────
DEFAULT_MEMORY = {
    "summary": "",
    "about_user": {},
    "self": {},
    "self_dates": {},
    "facts": {},
    "facts_dates": {},
    "last_updated": ""
}

# ── Prompts internes ──────────────────────────────────────────────────────────
EXTRACT_PROMPT = """Tu es un système d'extraction de mémoire pour un agent IA nommé Arès.
À partir de la conversation fournie, extrais UNIQUEMENT les informations factuelles importantes et durables :
- Nom, préférences, habitudes de l'utilisateur
- Projets en cours, décisions prises
- Informations techniques récurrentes (ports, chemins, configs)
- Toute info utile pour les prochaines sessions

IGNORE : les questions générales, les salutations, le contenu éphémère.
Si rien d'important à retenir, retourne un objet facts vide."""

COMPRESS_PROMPT = """Tu es un système de compression de mémoire pour un agent IA nommé Arès.
La mémoire ci-dessous est devenue trop longue. Résume-la de façon concise en conservant
TOUS les faits importants. Supprime les doublons et les informations obsolètes.
Si aucun résumé narratif n'est nécessaire, laisse summary vide."""

# ── Schémas JSON stricts (Structured Output LM Studio) ────────────────────────
EXTRACT_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "extract_facts",
        "strict": "true",
        "schema": {
            "type": "object",
            "properties": {
                "facts": {
                    "type": "object",
                    "description": "Dictionnaire clé/valeur des faits importants. Vide si rien à retenir.",
                    "additionalProperties": {"type": "string"}
                }
            },
            "required": ["facts"]
        }
    }
}

COMPRESS_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "compress_memory",
        "strict": "true",
        "schema": {
            "type": "object",
            "properties": {
                "summary": {
                    "type": "string",
                    "description": "Résumé narratif court de l'historique (vide si inutile)."
                },
                "facts": {
                    "type": "object",
                    "description": "Dictionnaire clé/valeur compressé de tous les faits importants.",
                    "additionalProperties": {"type": "string"}
                }
            },
            "required": ["summary", "facts"]
        }
    }
}

# Schéma de réponse principale d'Arès (response + memory_update + self_update)
ARES_RESPONSE_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "ares_response",
        "strict": "true",
        "schema": {
            "type": "object",
            "properties": {
                "response": {
                    "type": "string",
                    "description": "Ta réponse complète à l'utilisateur."
                },
                "memory_update": {
                    "type": "object",
                    "description": "Faits importants sur l'utilisateur/ses projets à retenir. Vide {} si rien.",
                    "additionalProperties": {"type": "string"}
                },
                "self_update": {
                    "type": "object",
                    "description": "Ce que tu veux retenir sur toi-même : ton rôle, ton style, tes préférences de fonctionnement. Vide {} si rien.",
                    "additionalProperties": {"type": "string"}
                }
            },
            "required": ["response", "memory_update", "self_update"]
        }
    }
}


# ── I/O ───────────────────────────────────────────────────────────────────────

def load_memory() -> dict:
    """Charge memory.json. Retourne la structure par défaut si absent."""
    if not os.path.exists(MEMORY_FILE):
        return dict(DEFAULT_MEMORY)
    try:
        with open(MEMORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        # Assure que toutes les clés existent
        for k, v in DEFAULT_MEMORY.items():
            data.setdefault(k, v)
        return data
    except (json.JSONDecodeError, IOError):
        print("[Mémoire] ⚠ memory.json corrompu, réinitialisation.")
        return dict(DEFAULT_MEMORY)


def save_memory(data: dict) -> None:
    """Sauvegarde memory.json."""
    data["last_updated"] = str(date.today())
    with open(MEMORY_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def format_for_prompt(data: dict) -> str:
    """Formate la mémoire en texte lisible pour le system prompt."""
    parts = []

    # Informations fixées par l'utilisateur (Option A)
    about_user = data.get("about_user") or data.get("utilisateur", {})
    if isinstance(about_user, dict) and any(v for v in about_user.values()):
        lines = [f"- {k} : {v}" for k, v in about_user.items() if v]
        parts.append("### Profil utilisateur (défini par l'utilisateur)\n" + "\n".join(lines))
    elif isinstance(about_user, str) and about_user.strip():
        parts.append(f"### Profil utilisateur\n{about_user}")

    # Note manuelle sur Arès (clé libre dans le JSON)
    about_self_manual = data.get("Informations sur toi", "")
    if isinstance(about_self_manual, str) and about_self_manual.strip():
        parts.append(f"### Tes propres informations (définies par l'utilisateur)\n{about_self_manual}")

    # Ce qu'Arès a écrit sur lui-même (Option B)
    self_data  = data.get("self", {})
    self_dates = data.get("self_dates", {})
    if isinstance(self_data, dict) and self_data:
        lines = [
            f"- {k} : {v}" + (f" _(le {self_dates[k]})_" if k in self_dates else "")
            for k, v in self_data.items()
        ]
        parts.append("### Ce que tu sais sur toi-même\n" + "\n".join(lines))

    if data.get("summary"):
        parts.append(f"### Historique résumé\n{data['summary']}")

    if data.get("facts"):
        facts_dates = data.get("facts_dates", {})
        lines = [
            f"- {k} : {v}" + (f" _(le {facts_dates[k]})_" if k in facts_dates else "")
            for k, v in data["facts"].items()
        ]
        parts.append("### Faits mémorisés\n" + "\n".join(lines))

    if data.get("last_updated"):
        parts.append(f"_(dernière mise à jour : {data['last_updated']})_")

    return "\n\n".join(parts) if parts else ""


def memory_char_count(data: dict) -> int:
    """Retourne le nombre de caractères de la mémoire formatée."""
    return len(format_for_prompt(data))


# ── Appels API ────────────────────────────────────────────────────────────────

def extract_facts_from_conversation(
    client: OpenAI,
    model: str,
    history: list,
    current_memory: dict
) -> dict:
    """
    Appel API séparé : extrait les faits importants de la conversation
    et les fusionne avec la mémoire existante.
    Retourne la mémoire mise à jour.
    """
    # Formate la conversation (on exclut le system prompt)
    conv_text = "\n".join(
        f"{msg['role'].upper()} : {msg['content']}"
        for msg in history
        if msg["role"] != "system"
    )

    if not conv_text.strip():
        return current_memory

    print("[Mémoire] Extraction des faits...", flush=True)
    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": EXTRACT_PROMPT},
                {"role": "user", "content": f"Conversation :\n{conv_text}"}
            ],
            response_format=EXTRACT_SCHEMA,
            max_tokens=512,
            temperature=0.1,
            stream=False,
        )
        parsed = json.loads(response.choices[0].message.content)

        if parsed.get("facts"):
            # Fusionne avec les faits existants (les nouveaux écrasent les anciens)
            current_memory["facts"].update(parsed["facts"])
            print(f"[Mémoire] {len(parsed['facts'])} fait(s) mémorisé(s).")
        else:
            print("[Mémoire] Aucun nouveau fait à retenir.")

    except Exception as e:
        print(f"[Mémoire] ⚠ Erreur extraction : {e}")

    return current_memory


def compress_memory_if_needed(
    client: OpenAI,
    model: str,
    memory: dict
) -> dict:
    """
    Si la mémoire dépasse MEMORY_MAX_CHARS, fait un appel API séparé
    pour la compresser. Retourne la mémoire (compressée ou non).
    """
    if memory_char_count(memory) <= MEMORY_MAX_CHARS:
        return memory

    print(f"[Mémoire] Mémoire trop longue ({memory_char_count(memory)} chars), compression...", flush=True)
    current_text = format_for_prompt(memory)

    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": COMPRESS_PROMPT},
                {"role": "user", "content": f"Mémoire actuelle :\n{current_text}"}
            ],
            response_format=COMPRESS_SCHEMA,
            max_tokens=1024,
            temperature=0.1,
            stream=False,
        )
        parsed = json.loads(response.choices[0].message.content)

        memory["facts"] = parsed["facts"]
        memory["summary"] = parsed.get("summary", "")
        print(f"[Mémoire] Compression OK → {memory_char_count(memory)} chars.")

    except Exception as e:
        print(f"[Mémoire] ⚠ Erreur compression : {e}")

    return memory
