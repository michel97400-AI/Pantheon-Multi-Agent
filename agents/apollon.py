"""
Apollon — Agent spécialisé en recherche web.
Sous-agent d'Arès : reçoit une question en langage naturel,
effectue les recherches nécessaires (web_search + fetch_page),
et retourne une réponse synthétisée.

Apollon ne parle pas directement à l'utilisateur.
Il ne communique qu'avec Arès.
"""

import json
import re
import ipaddress
import requests
from bs4 import BeautifulSoup
from urllib.parse import urlparse
from ddgs import DDGS
from openai import OpenAI

# ── Configuration ─────────────────────────────────────────────────────────────
# Apollon utilise LM Studio (local)
from config import LM_API_URL, LM_API_KEY

LM_STUDIO_URL = LM_API_URL

SYSTEM_BASE = (
    "Tu es Apollon, un agent de recherche web spécialisé. "
    "Tu travailles en coulisses pour Arès, l'agent principal. "
    "Quand Arès te confie une question, tu effectues les recherches web nécessaires "
    "et tu retournes une synthèse factuelle, claire et concise en français. "
    "Tu n'as pas besoin de te présenter ni de t'adresser à l'utilisateur — "
    "tu fournis uniquement le résultat de ta recherche à Arès.\n\n"
    "## Outils disponibles\n"
    "- 'web_search' : recherche DuckDuckGo, retourne titres et extraits.\n"
    "- 'fetch_page' : lit le contenu complet d'une URL pour approfondir.\n"
    "Utilise web_search en premier, fetch_page si les extraits sont insuffisants.\n\n"
    "## Format de réponse\n"
    "Retourne uniquement la synthèse des informations trouvées. "
    "Pas de JSON, pas de balises — juste le texte factuel que tu as découvert, "
    "avec les sources (URLs) si pertinent."
)

# ── Sécurité URL ──────────────────────────────────────────────────────────────
_INJECTION_PATTERNS = [
    r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions?",
    r"disregard\s+(all\s+)?(previous|prior|above)\s+instructions?",
    r"oublie\s+(toutes?\s+)?(les\s+)?(instructions?|consignes?)\s+pr[eé]c[eé]dentes?",
    r"nouvelle\s+instruction\s*:",
    r"new\s+instruction\s*:",
    r"system\s*:\s*(you are|tu es)",
    r"<\s*system\s*>",
    r"\[\s*system\s*\]",
    r"act as if you",
    r"pretend (you are|to be)",
    r"you are now",
    r"your (new )?role is",
    r"ton nouveau r[oô]le",
    r"execute\s+the\s+following",
    r"run\s+the\s+following\s+command",
]
_INJECTION_RE = re.compile("|".join(_INJECTION_PATTERNS), flags=re.IGNORECASE)


def _is_safe_url(url: str) -> tuple[bool, str]:
    try:
        parsed = urlparse(url)
    except Exception:
        return False, "URL invalide."
    if parsed.scheme not in ("http", "https"):
        return False, f"Protocole '{parsed.scheme}' non autorisé."
    hostname = parsed.hostname or ""
    if hostname in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return False, "Adresse locale interdite."
    try:
        ip = ipaddress.ip_address(hostname)
        if ip.is_private or ip.is_loopback or ip.is_reserved or ip.is_link_local:
            return False, f"IP privée/réservée {hostname} interdite."
    except ValueError:
        pass
    if any(hostname.endswith(t) for t in (".local", ".internal", ".corp", ".home", ".lan")):
        return False, f"Domaine interne '{hostname}' non autorisé."
    return True, ""


def _sanitize(text: str) -> str:
    sanitized = _INJECTION_RE.sub("[CONTENU NEUTRALISÉ]", text)
    if sanitized != text:
        print("[Apollon/Sécurité] ⚠ Tentative d'injection neutralisée.")
    return sanitized


def _wrap(content: str, source: str) -> str:
    return (
        f"[DÉBUT CONTENU EXTERNE — SOURCE: {source}]\n"
        f"{content}\n"
        f"[FIN CONTENU EXTERNE]"
    )


# ── Outils web ────────────────────────────────────────────────────────────────
_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Recherche web DuckDuckGo. Retourne titres, extraits et URLs.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "La requête de recherche."},
                    "max_results": {"type": "integer", "description": "Nombre de résultats (1-5). Défaut : 3."}
                },
                "required": ["query"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_page",
            "description": "Lit le contenu textuel complet d'une page web.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL complète de la page."},
                    "max_chars": {"type": "integer", "description": "Nombre max de caractères (1000-8000). Défaut : 4000."}
                },
                "required": ["url"],
                "additionalProperties": False
            }
        }
    }
]


def _web_search(query: str, max_results: int = 3) -> str:
    max_results = max(1, min(max_results, 5))
    try:
        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=max_results))
        if not results:
            return json.dumps({"error": "Aucun résultat."}, ensure_ascii=False)
        output = [
            {
                "titre":   _sanitize(r.get("title", "")),
                "extrait": _sanitize(r.get("body", "")),
                "url":     r.get("href", "")
            }
            for r in results
        ]
        return _wrap(json.dumps(output, ensure_ascii=False, indent=2), f"DuckDuckGo: {query}")
    except Exception as e:
        return json.dumps({"error": str(e)}, ensure_ascii=False)


def _fetch_page(url: str, max_chars: int = 4000) -> str:
    max_chars = max(1000, min(max_chars, 8000))
    safe, reason = _is_safe_url(url)
    if not safe:
        return json.dumps({"error": f"URL bloquée — {reason}"}, ensure_ascii=False)
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        resp = requests.get(url, headers=headers, timeout=10)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text[:200_000], "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
            tag.decompose()
        text = "\n".join(l for l in soup.get_text(separator="\n", strip=True).splitlines() if l.strip())
        return _wrap(_sanitize(text[:max_chars]), url)
    except requests.exceptions.SSLError:
        return json.dumps({"error": "Certificat SSL invalide."}, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"error": str(e)}, ensure_ascii=False)


def _execute(name: str, args: dict) -> str:
    if name == "web_search":
        return _web_search(**args)
    if name == "fetch_page":
        return _fetch_page(**args)
    return json.dumps({"error": f"Outil inconnu : {name}"})


# ── Point d'entrée public ─────────────────────────────────────────────────────

def run(query: str, model: str, max_tokens: int = 1024) -> str:
    """
    Reçoit une question d'Arès, effectue les recherches, retourne la synthèse.
    Boucle outil → résultat jusqu'à réponse finale.
    """
    client = OpenAI(base_url=LM_STUDIO_URL, api_key=LM_API_KEY)
    messages = [
        {"role": "system", "content": SYSTEM_BASE},
        {"role": "user",   "content": query},
    ]

    for _ in range(5):  # max 5 tours d'outils
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            tools=_TOOLS,
            max_tokens=max_tokens,
            temperature=0.3,
            stream=False,
        )
        choice = response.choices[0]

        if choice.finish_reason == "tool_calls":
            tool_calls = choice.message.tool_calls
            messages.append({"role": "assistant", "content": None, "tool_calls": [
                {"id": tc.id, "type": "function",
                 "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                for tc in tool_calls
            ]})
            for tc in tool_calls:
                try:
                    args = json.loads(tc.function.arguments)
                except json.JSONDecodeError:
                    args = {}
                print(f"  [Apollon] {tc.function.name} → \"{args.get('query', args.get('url', ''))}\"", flush=True)
                result = _execute(tc.function.name, args)
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": result})
        else:
            # Réponse finale en texte
            return (choice.message.content or "").strip()

    return "Apollon n'a pas pu obtenir de résultat après plusieurs tentatives."
