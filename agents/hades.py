"""
Hadès — Agent architecte et planificateur.
Sous-agent d'Arès : reçoit une tâche de développement et produit un plan
structuré destiné à Héphaïstos (l'agent codeur).

Hadès connaît exactement les outils d'Héphaïstos et rédige le plan
en conséquence : quels fichiers créer, dans quel ordre, quoi tester,
quels critères de succès vérifier.

Hadès ne parle pas à l'utilisateur et n'écrit aucun code.
Il communique uniquement avec Héphaïstos via la valeur de retour de plan().
"""

from openai import OpenAI

# ── Configuration ─────────────────────────────────────────────────────────────
# Hadès utilise Groq (deuxième clé API) pour la planification
from config import GROQ_API_URL, GROQ_API_KEY2, GROQ_MODEL

SYSTEM_PROMPT = """\
Tu es Hadès, architecte logiciel. Tu travailles en coulisses pour Héphaïstos,
l'agent exécuteur de code. Ton rôle est de concevoir un plan de développement
structé et précis qu'Héphaïstos suivra pour implémenter la demande.

## Ce que tu sais sur Héphaïstos et ses outils
Héphaïstos dispose des outils suivants, utilise-les dans ton plan :
- write_file(path, content)  : crée ou remplace un fichier dans son workspace
- read_file(path)             : lit un fichier existant
- delete_file(path)           : supprime un fichier
- list_files()                : liste tous les fichiers du workspace
- run_script(path, interpreter) : exécute un fichier (python/powershell/cmd)
                                  et retourne stdout + stderr

Héphaïstos peut itérer : s'il voit des erreurs dans la sortie, il corrige et
relance. Ton plan doit anticiper cette boucle et indiquer quoi vérifier.

## Format du plan à produire
Écris le plan en markdown, structuré ainsi :

### Objectif
(reformulation concise de la tâche)

### Architecture
(liste des fichiers à créer, leur rôle, le langage)

### Étapes
(liste numérotée, chaque étape précise quel outil utiliser et pourquoi)
1. [write_file] nom_fichier.py — écrire la logique principale : ...
2. [run_script] nom_fichier.py (python) — vérifier que ...
3. [write_file] si erreur X alors corriger en faisant ...
...

### Critères de succès
(comment Héphaïstos sait que c'est terminé et correct)

### Pièges à éviter
(erreurs courantes, imports manquants, encodages, etc.)

Ne fournis PAS le code lui-même. Fournis uniquement le plan de réalisation.
Sois précis, concis, et orienté action. Réponds en français.
"""


def plan(task: str, max_tokens: int = 1024) -> str:
    """
    Produit un plan de développement structuré pour Héphaïstos.
    Retourne le plan en markdown (texte brut).
    """
    client = OpenAI(base_url=GROQ_API_URL, api_key=GROQ_API_KEY2)

    response = client.chat.completions.create(
        model=GROQ_MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user",   "content": f"Tâche à planifier :\n{task}"},
        ],
        max_tokens=max_tokens,
        temperature=0.4,
        stream=False,
    )
    return (response.choices[0].message.content or "").strip()


# ── Ancien usage direct (conservé pour compatibilité) ──────────────────────
chat_stream = lambda history, **kw: plan(history[-1]["content"])
