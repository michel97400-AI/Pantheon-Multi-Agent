import sys
import base64
import mimetypes
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))  # agents/ dans le path

from openai import OpenAI
import json
from datetime import date
from pathlib import Path
from memory import (
    load_memory,
    save_memory,
    format_for_prompt,
    compress_memory_if_needed,
    ARES_RESPONSE_SCHEMA,
)
from tools import TOOLS_LIST, execute_tool

# ── Configuration LM Studio ───────────────────────────────────────────────────
# 1. Ouvrez LM Studio
# 2. Chargez le modèle : mistralai/ministral-3-14b-reasoning
# 3. Onglet "Local Server" → Start Server (port 1234 par défaut)
from config import LM_API_URL, LM_API_KEY

# ─────────────────────────────────────────────────────────────────────────────
LM_STUDIO_URL = LM_API_URL
LM_STUDIO_API_KEY = LM_API_KEY
MONITOR_ALERT_FILE = Path(__file__).parent.parent / "data" / "monitor_alert.json"
HEPHAISTOS_RETRY_FILE = Path(__file__).parent.parent / "data" / "hephaistos_retry.json"

client = OpenAI(base_url=LM_STUDIO_URL, api_key=LM_STUDIO_API_KEY)

# ── Vision ───────────────────────────────────────────────────────────────────────
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}


def _build_user_content(text: str):
    """
    Construit le contenu du message utilisateur.
    Si le texte commence par 'img:chemin [description]', retourne une liste
    multimodale (texte + image base64). Sinon retourne la string telle quelle.
    Syntaxe : img:C:\\chemin\\image.jpg Description optionnelle
    """
    if not text.startswith("img:"):
        return text
    rest = text[4:].strip()
    parts = rest.split(" ", 1)
    img_path = Path(parts[0])
    prompt = parts[1].strip() if len(parts) > 1 else "Analyse cette image."
    if not img_path.exists():
        print(f"  [Vision] ⚠ Image introuvable : {img_path}", flush=True)
        return f"[Erreur vision] Image introuvable : {img_path}\n\n{prompt}"
    if img_path.suffix.lower() not in _IMAGE_EXTS:
        print(f"  [Vision] ⚠ Extension non supportée : {img_path.suffix}", flush=True)
        return f"[Erreur vision] Extension non supportée : {img_path.suffix}\n\n{prompt}"
    b64 = base64.b64encode(img_path.read_bytes()).decode()
    mime = mimetypes.guess_type(str(img_path))[0] or "image/jpeg"
    size_kb = img_path.stat().st_size // 1024
    print(f"  [Vision] Image chargée : {img_path.name} ({size_kb} KB)", flush=True)
    return [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
    ]


SYSTEM_BASE = (
    "Tu es Arès, un agent IA perfectionné, utile et précis. Réponds toujours en français et tutoie l'utilisateur.\n\n"

    "## Outils\n"
    "Pour toute recherche web (actualités, faits récents, prix, etc.), délègue à Apollon via l'outil 'ask_apollon'.\n"
    "Apollon gère la recherche et te retourne une synthèse. Tu n'as pas à gérer les détails web.\n\n"
    "## Athéna — agente de cybersécurité\n"
    "Athéna surveille les ports réseau de la machine en arrière-plan. Si elle détecte quelque chose d'anormal, "
    "elle t'envoie directement un rapport pré-analysé. Quand tu reçois un tel rapport, présente-le à l'utilisateur "
    "et demande-lui ce qu'il souhaite faire (ignorer, bloquer, enquêter…). "
    "Si Athéna juge l'anomalie bénigne, elle ne t'envoie rien.\n\n"

    "## Héphaïstos — agent de développement\n"
    "Héphaïstos est spécialisé dans l'écriture et l'exécution de code. "
    "Délègue-lui toute demande de script, d'automatisation ou de programme via 'ask_hephaistos'. "
    "Avant de coder, il demande automatiquement un plan à Hadès (l'architecte) — tu n'as pas à t'en occuper. "
    "Il écrit le code dans son workspace, le teste, corrige les erreurs en boucle, "
    "et te retourne le résultat final avec le fichier produit. "
    "Présente ce résultat à l'utilisateur et indique-lui où trouver le fichier si nécessaire.\n\n"

    "## Exécution de scripts (run_script / stop_script / list_running_scripts)\n"
    "Pour relancer ou exécuter un script déjà présent dans le workspace d'Héphaïstos :\n"
    "- Script rapide (calcul, export, test) → run_script(path, background=false, timeout=30)\n"
    "- Serveur ou service long → run_script(path, background=true) : retourne le PID, tu restes disponible.\n"
    "- Pour arrêter un service → stop_script(pid)\n"
    "- Pour voir ce qui tourne → list_running_scripts()\n"
    "N'utilise JAMAIS background=true pour un script qui doit retourner un résultat.\n\n"

    "## Requêtes HTTP (http_request)\n"
    "Tu peux interagir directement avec les services locaux via http_request.\n"
    "- Tester une API → http_request(method='GET', url='http://localhost:5000/tasks')\n"
    "- Ajouter une donnée → http_request(method='POST', url='http://localhost:5000/tasks', body={'title': 'Ma tâche'})\n"
    "- Supprimer → http_request(method='DELETE', url='http://localhost:5000/tasks/0')\n"
    "Utilise cet outil DIRECTEMENT au lieu d'expliquer à l'utilisateur comment faire avec curl.\n\n"

    "## Retry automatique d'Héphaïstos (3 tentatives max)\n"
    "Le système gère automatiquement jusqu'à 3 tentatives progressives :\n"
    "  - Tentative 1 : 15 itérations normales\n"
    "  - Tentative 2 : 30 itérations + contexte d'erreur injecté dans le plan\n"
    "  - Tentative 3 : 45 itérations + reformulation complète du plan par Hadès\n"
    "  - Après 3 échecs : escalade vers l'utilisateur\n\n"
    "Quand tu vois '[RETRY HÉPHAÏSTOS — tentative X/3]', relance IMMÉDIATEMENT ask_hephaistos "
    "avec les paramètres EXACTS indiqués dans le message (query, max_iterations, attempt_number, previous_error). "
    "N'explique rien à l'utilisateur, agis directement.\n"
    "Quand tu vois '[ESCALADE HÉPHAÏSTOS]', informe l'utilisateur que la tâche nécessite son intervention humaine.\n\n"

    "## Mémorisation des services créés par Héphaïstos\n"
    "Quand Héphaïstos retourne un 'SERVICE MANIFEST' dans son rapport, tu DOIS le stocker dans memory_update.\n"
    "Format de clé : 'service_<nom_fichier_sans_extension>' (ex: 'service_app').\n"
    "Format de valeur : une string compacte avec les infos essentielles.\n"
    "Exemple : 'Flask sur port 5000 | GET /tasks | POST /tasks | DELETE /tasks/{id} | fichier: app.py'\n"
    "Cela te permettra de connaître les services disponibles dans les sessions futures\n"
    "et de savoir comment interagir avec eux (port, routes, méthodes).\n\n"

    "## Lecture de documents (read_document)\n"
    "Tu peux lire le contenu de fichiers texte via l'outil 'read_document'.\n"
    "Utilise-le quand l'utilisateur mentionne un chemin de fichier ou demande d'analyser un document.\n"
    "Formats supportés : .txt, .md, .py, .js, .html, .json, .csv, .xml, .yaml, .ini, .log, .sql, etc.\n"
    "Le contenu est tronqué à 8000 caractères si le fichier est trop grand.\n\n"

    "## Vision (images)\n"
    "Tu peux analyser des images grâce au modèle multimodal actif dans LM Studio.\n"
    "L'utilisateur envoie une image via la syntaxe console : img:C:\\\\chemin\\\\image.jpg description optionnelle\n"
    "Exemples : 'img:C:\\\\photo.jpg Qu'est-ce que tu vois ?' ou 'img:C:\\\\screen.png Analyse ce code.'\n"
    "Formats supportés : .jpg, .jpeg, .png, .gif, .webp, .bmp\n"
    "L'image est automatiquement encodée et transmise avec le message.\n\n"

    "## Mémoire\n"
    "Tu disposes d'une mémoire persistante organisée en quatre sections :\n"
    "- 'Profil utilisateur' : informations fixes sur l'utilisateur, définies par lui. Respecte-les toujours.\n"
    "- 'Tes propres informations' : consignes fixes sur ton comportement, définies par l'utilisateur. Applique-les strictement.\n"
    "- 'Ce que tu sais sur toi-même' : ce que tu as appris sur ton propre fonctionnement au fil des sessions.\n"
    "- 'Faits mémorisés' : faits importants sur l'utilisateur et ses projets.\n\n"

    "## Format de réponse (appels SANS outils)\n"
    "Quand tu réponds directement (sans appeler d'outil), ta réponse est un JSON avec :\n"
    "- 'response' : ta réponse complète.\n"
    "- 'memory_update' : faits à retenir sur l'utilisateur/ses projets. Vide {} si rien.\n"
    "- 'self_update' : ce que tu retiens sur toi-même. Vide {} si rien."
)


def build_system_prompt(memory_data: dict) -> str:
    """Construit le system prompt en injectant la mémoire et la date du jour."""
    _jours = ["lundi","mardi","mercredi","jeudi","vendredi","samedi","dimanche"]
    _mois  = ["janvier","février","mars","avril","mai","juin",
              "juillet","août","septembre","octobre","novembre","décembre"]
    today     = date.today()
    today_str = f"{_jours[today.weekday()]} {today.day} {_mois[today.month - 1]} {today.year}"
    memory_text = format_for_prompt(memory_data)
    header = f"{SYSTEM_BASE}\n\n## Date du jour\n{today_str}"
    if memory_text:
        return f"{header}\n\n## Mémoire persistante\nVoici ce que tu sais déjà sur l'utilisateur et ses projets :\n{memory_text}"
    return header


def get_model() -> str:
    """Récupère le nom du modèle actif dans LM Studio."""
    try:
        models = client.models.list()
        if not models.data:
            raise RuntimeError("Aucun modèle chargé.")
        return models.data[0].id
    except Exception:
        raise RuntimeError(
            "Impossible de joindre LM Studio.\n"
            "→ Ouvrez LM Studio, chargez le modèle et démarrez le serveur local."
        )


def chat(history: list, model: str, max_tokens: int = 2048, temperature: float = 0.7) -> tuple[str, dict, dict]:
    """
    Flux en 2 phases :
    - Phase 1 : streaming AVEC outils → affiche la réponse OU exécute les tools
    - Phase 2a (si tools appelés) : appel avec response_format → réponse finale + mémoire
    - Phase 2b (si pas de tools) : appel silencieux pour extraire la mémoire
    """
    working_history = list(history)

    # ── Phase 1 : streaming avec outils ─────────────────────────────────────
    stream = client.chat.completions.create(
        model=model,
        messages=working_history,
        tools=TOOLS_LIST,
        max_tokens=max_tokens,
        temperature=temperature,
        stream=True,
        extra_body={"reasoning": {"effort": "medium"}},
    )

    streamed_content = ""
    tool_calls_acc   = {}   # {index: {id, name, arguments}}
    finish_reason    = None

    for chunk in stream:
        choice = chunk.choices[0]
        if choice.finish_reason:
            finish_reason = choice.finish_reason
        delta = choice.delta

        if delta.content:
            streamed_content += delta.content  # accumule silencieusement

        if delta.tool_calls:
            for tc in delta.tool_calls:
                idx = tc.index
                if idx not in tool_calls_acc:
                    tool_calls_acc[idx] = {"id": "", "name": "", "arguments": ""}
                if tc.id:
                    tool_calls_acc[idx]["id"] = tc.id
                if tc.function:
                    if tc.function.name:
                        tool_calls_acc[idx]["name"] = tc.function.name
                    if tc.function.arguments:
                        tool_calls_acc[idx]["arguments"] += tc.function.arguments

    # ── Exécution des outils ────────────────────────────────────────────────
    if finish_reason == "tool_calls" and tool_calls_acc:
        # Ajoute le message assistant avec les tool_calls
        working_history.append({
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": tc["id"], "type": "function",
                 "function": {"name": tc["name"], "arguments": tc["arguments"]}}
                for tc in tool_calls_acc.values()
            ]
        })

        # Exécute chaque outil et ajoute le résultat
        for tc in tool_calls_acc.values():
            try:
                args = json.loads(tc["arguments"])
            except json.JSONDecodeError:
                args = {}
            query_display = args.get("query", tc["arguments"])
            print(f"[Outil] {tc['name']} → \"{query_display}\"", flush=True)
            result = execute_tool(tc["name"], args)
            working_history.append({
                "role": "tool",
                "tool_call_id": tc["id"],
                "content": result
            })

        # Phase 2a : réponse finale + extraction mémoire
        final = client.chat.completions.create(
            model=model,
            messages=working_history,
            response_format=ARES_RESPONSE_SCHEMA,
            max_tokens=max_tokens,
            temperature=temperature,
            stream=False,
            extra_body={"reasoning": {"effort": "medium"}},
        )
        raw = final.choices[0].message.content or "{}"
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {"response": raw, "memory_update": {}, "self_update": {}}

        response_text = parsed.get("response", "")
        print(f"Arès : {response_text}\n")
        return response_text, parsed.get("memory_update", {}), parsed.get("self_update", {})

    else:
        # Le stream contient le JSON — on nettoie les éventuels blocs markdown avant de parser
        raw = streamed_content.strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[-1]          # retire la première ligne ```json
            raw = raw.rsplit("```", 1)[0].strip()  # retire le ``` final
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {"response": raw, "memory_update": {}, "self_update": {}}

        response_text = parsed.get("response", "")
        print(f"Arès : {response_text}\n")
        return response_text, parsed.get("memory_update", {}), parsed.get("self_update", {})


# ── Boucle interactive ────────────────────────────────────────────────────────
if __name__ == "__main__":
    try:
        model_name = get_model()
        print(f"Modèle actif : {model_name}")
        print("Tapez 'quitter' pour arrêter.\n")
    except RuntimeError as e:
        print(f"ERREUR : {e}")
        exit(1)

    # Chargement de la mémoire
    memory = load_memory()
    memory_text = format_for_prompt(memory)
    if memory_text:
        print("[Mémoire] Mémoire chargée depuis memory.json")
    else:
        print("[Mémoire] Aucune mémoire existante, démarrage fresh.")

    history = [{"role": "system", "content": build_system_prompt(memory)}]

    while True:
        # ─ Mailbox retry Héphaïstos ──────────────────────────────────────────────
        if HEPHAISTOS_RETRY_FILE.exists():
            try:
                retry_data   = json.loads(HEPHAISTOS_RETRY_FILE.read_text(encoding="utf-8"))
                HEPHAISTOS_RETRY_FILE.unlink()  # consommé
                task         = retry_data.get("task", "")
                attempt_num  = retry_data.get("attempt_number", 1)
                suggested    = retry_data.get("suggested_iterations", 30)
                used_iters   = retry_data.get("used_iterations", 15)
                last_output  = retry_data.get("last_output", "")

                if attempt_num >= 3:
                    # ── 3 tentatives épuisées → escalade vers l'utilisateur ──
                    print(f"\n[Héphaïstos] ⛔ {attempt_num} tentatives épuisées — escalade vers l'utilisateur.", flush=True)
                    inject_msg = (
                        f"[ESCALADE HÉPHAÏSTOS — {attempt_num} tentatives épuisées]\n"
                        f"Héphaïstos n'a pas pu accomplir la tâche malgré {attempt_num} tentatives progressives :\n"
                        f"{task}\n\n"
                        f"Dernier résultat :\n{last_output}\n\n"
                        f"Informe l'utilisateur que la tâche nécessite une intervention humaine. "
                        f"Explique brièvement ce qui a été tenté et demande-lui comment procéder."
                    )
                else:
                    # ── Retry : tentative suivante ───────────────────────────
                    next_attempt = attempt_num + 1
                    print(f"\n[Héphaïstos] ⟳ Tentative {next_attempt}/3 — relance avec {suggested} itérations...", flush=True)
                    inject_msg = (
                        f"[RETRY HÉPHAÏSTOS — tentative {next_attempt}/3]\n"
                        f"Héphaïstos a épuisé ses {used_iters} itérations sans terminer :\n"
                        f"{task}\n\n"
                        f"Contexte d'erreur (dernier résultat partiel) :\n{last_output}\n\n"
                        f"Relance IMMÉDIATEMENT ask_hephaistos avec ces paramètres EXACTS :\n"
                        f"  query          = '{task}'\n"
                        f"  max_iterations = {suggested}\n"
                        f"  attempt_number = {next_attempt}\n"
                        f"  previous_error = <copie le contexte d'erreur ci-dessus>"
                    )

                history.append({"role": "user", "content": inject_msg})
                response_text, memory_update, self_update = chat(history, model_name)
                history.append({"role": "assistant", "content": response_text})
                today = str(date.today())
                if memory_update:
                    memory["facts"].update(memory_update)
                    memory.setdefault("facts_dates", {}).update({k: today for k in memory_update})
                if self_update:
                    memory.setdefault("self", {}).update(self_update)
                    memory.setdefault("self_dates", {}).update({k: today for k in self_update})
                if memory_update or self_update:
                    save_memory(memory)
            except Exception as e:
                print(f"[Héphaïstos] Erreur lecture retry mailbox : {e}")
            continue

        # ─ Les alertes d'Athéna sont prioritaires ───────────────────────────────
        # [ATHÉNA DÉSACTIVÉE] -- Décommenter le bloc ci-dessous pour la réactiver
        if False and MONITOR_ALERT_FILE.exists():
            try:
                alert_data = json.loads(MONITOR_ALERT_FILE.read_text(encoding="utf-8"))
                MONITOR_ALERT_FILE.unlink()  # consommé, on supprime
                timestamp = alert_data.get("timestamp", "")
                source = alert_data.get("from", "monitor")
                # Athéna envoie un message pré-analysé ; monitor.py (legacy) envoyait des anomalies brutes
                if "message" in alert_data:
                    alerte_msg = (
                        f"[RAPPORT D'ATHÉNA — agente cybersécurité — {timestamp}]\n"
                        f"{alert_data['message']}\n\n"
                        f"Présente ce rapport à l'utilisateur et demande-lui ce qu'il souhaite faire."
                    )
                else:
                    anomalies_json = json.dumps(alert_data.get("anomalies", alert_data), ensure_ascii=False, indent=2)
                    alerte_msg = (
                        f"[RAPPORT AUTOMATIQUE DU MONITOR RÉSEAU — {timestamp}]\n"
                        f"Le système de surveillance a détecté les anomalies suivantes :\n"
                        f"{anomalies_json}\n\n"
                        f"Analyse ces anomalies et dis-moi ce que je dois faire."
                    )
                print(f"\n[{source.capitalize()}] ⚠ Alerte reçue — Arès la transmet...")
                history.append({"role": "user", "content": alerte_msg})
                response_text, memory_update, self_update = chat(history, model_name)
                history.append({"role": "assistant", "content": response_text})
                today = str(date.today())
                if memory_update:
                    memory["facts"].update(memory_update)
                    memory.setdefault("facts_dates", {}).update({k: today for k in memory_update})
                if self_update:
                    memory.setdefault("self", {}).update(self_update)
                    memory.setdefault("self_dates", {}).update({k: today for k in self_update})
            except Exception as e:
                print(f"[Athéna] Erreur lecture alerte : {e}")
            continue  # recheck avant de demander la saisie

        # ─ Aucune alerte en attente — saisie utilisateur ──────────────────
        user_input = input("Vous : ").strip()
        if user_input.lower() in ("quitter", "exit", "quit"):
            # ── Compression si nécessaire puis sauvegarde finale ──
            memory = compress_memory_if_needed(client, model_name, memory)
            save_memory(memory)
            print("[Mémoire] Mémoire sauvegardée dans memory.json")
            print("Au revoir !")
            break
        if not user_input:
            continue

        # ─ Une alerte est arrivée PENDANT la saisie ? Elle prime. ──────────
        # [ATHÉNA DÉSACTIVÉE] -- Décommenter le bloc ci-dessous pour la réactiver
        if False and MONITOR_ALERT_FILE.exists():
            try:
                alert_data = json.loads(MONITOR_ALERT_FILE.read_text(encoding="utf-8"))
                MONITOR_ALERT_FILE.unlink()
                timestamp = alert_data.get("timestamp", "")
                source = alert_data.get("from", "monitor")
                if "message" in alert_data:
                    alerte_content = (
                        f"[ALERTE PRIORITAIRE D'ATHÉNA — {timestamp}]\n"
                        f"{alert_data['message']}"
                    )
                else:
                    anomalies_json = json.dumps(alert_data.get("anomalies", alert_data), ensure_ascii=False, indent=2)
                    alerte_content = (
                        f"[ALERTE PRIORITAIRE DU MONITOR — {timestamp}]\n"
                        f"Anomalies détectées :\n{anomalies_json}"
                    )
                combined_msg = (
                    f"{alerte_content}\n\n"
                    f"Interromps ta réponse normale, présente d'abord cette alerte à l'utilisateur "
                    f"et demande-lui ce qu'il souhaite faire. "
                    f"Ensuite, si sa question ci-dessous est simple, réponds-y brièvement.\n\n"
                    f"Message de l'utilisateur (contexte) : {user_input}"
                )
                print(f"\n[{source.capitalize()}] ⚠ Alerte reçue pendant la saisie — priorité alerte...")
                history.append({"role": "user", "content": combined_msg})
            except Exception as e:
                print(f"[Athéna] Erreur lecture alerte : {e}")
                history.append({"role": "user", "content": _build_user_content(user_input)})
        else:
            history.append({"role": "user", "content": _build_user_content(user_input)})

        response_text, memory_update, self_update = chat(history, model_name)

        # Arès mémorise les faits sur l'utilisateur
        if memory_update:
            today = str(date.today())
            memory["facts"].update(memory_update)
            memory.setdefault("facts_dates", {}).update({k: today for k in memory_update})
            print(f"[Mémoire] {len(memory_update)} fait(s) retenus : {list(memory_update.keys())}")

        # Arès mémorise ce qu'il apprend sur lui-même
        if self_update:
            today = str(date.today())
            memory.setdefault("self", {}).update(self_update)
            memory.setdefault("self_dates", {}).update({k: today for k in self_update})
            print(f"[Mémoire/self] {len(self_update)} info(s) sur Arès : {list(self_update.keys())}")

        if memory_update or self_update:
            save_memory(memory)

        history.append({"role": "assistant", "content": response_text})
