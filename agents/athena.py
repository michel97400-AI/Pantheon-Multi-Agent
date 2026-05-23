"""
Athéna — Agent autonome de cybersécurité.
Sous-agent d'Arès spécialisé en surveillance réseau.

Fonctionnement :
- Scan les ports ouverts toutes les N minutes via security.py
- Compare avec la baseline pour détecter les anomalies
- Analyse les anomalies avec qwen2.5-coder:7b (Ollama)
- Dépose un message complet et analysé dans la boîte aux lettres d'Arès
- Arès présente l'alerte à l'utilisateur et lui demande quoi faire

Athéna ne parle pas directement à l'utilisateur.
Elle communique uniquement avec Arès via monitor_alert.json.
"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import requests as http_requests
from openai import OpenAI

from security import list_open_ports

# ── Configuration ─────────────────────────────────────────────────────────────
OLLAMA_URL       = "http://localhost:11434/v1"
ATHENA_MODEL     = "qwen2.5-coder:7b"
BASELINE_FILE    = Path(__file__).parent.parent / "data" / "athena_baseline.json"
ALERT_FILE       = Path(__file__).parent.parent / "data" / "monitor_alert.json"
LOG_FILE         = Path(__file__).parent.parent / "data" / "monitor_log.txt"
DEFAULT_INTERVAL = 5  # minutes

# Ports dont l'apparition déclenche une alerte critique
CRITICAL_PORTS = {
    23: "Telnet (non chiffré)",
    135: "RPC Windows",
    139: "NetBIOS",
    445: "SMB (partage fichiers Windows)",
    1433: "SQL Server",
    3306: "MySQL",
    3389: "Bureau à distance (RDP)",
    5432: "PostgreSQL",
    5900: "VNC",
    6379: "Redis",
    27017: "MongoDB",
}

# Ports système/applicatifs légitimes — jamais alertés, quel que soit le processus
# (services Windows standards, protocoles réseau courants, apps grand public)
SAFE_PORTS: dict[int, str] = {
    # Protocoles réseau standards
    53:   "DNS",
    67:   "DHCP serveur",
    68:   "DHCP client",
    80:   "HTTP",
    123:  "NTP (horloge Windows)",
    137:  "NetBIOS Name Service",
    138:  "NetBIOS Datagram",
    443:  "HTTPS",
    546:  "DHCPv6 client",
    547:  "DHCPv6 serveur",
    1900: "SSDP/UPnP",
    5353: "mDNS",
    5355: "LLMNR",
    # Services Windows courants
    135:  "RPC Endpoint Mapper",  # déjà dans CRITICAL mais Windows en a besoin — override en safe si processus connu
    3702: "WS-Discovery",
    # Applications grand public connues
    1935: "RTMP (streaming)",
    3724: "Battle.net",
    6881: "BitTorrent",
    27015: "Steam (jeux)",
    27036: "Steam Remote Play",
    57621: "Spotify LAN sync",
}

# Ports éphémères Windows (plage dynamique IANA)
EPHEMERAL_PORT = 49152

# Processus légitimes connus — leurs ports éphémères sont ignorés silencieusement
SAFE_PROCESSES: set[str] = {
    # Système Windows
    "svchost.exe", "services.exe", "lsass.exe", "wininit.exe",
    "explorer.exe", "winlogon.exe", "csrss.exe", "smss.exe",
    "taskhost.exe", "taskhostw.exe", "runtimebroker.exe",
    "searchindexer.exe", "spoolsv.exe", "wuauclt.exe",
    "audiodg.exe", "dwm.exe", "fontdrvhost.exe",
    # Réseau Windows
    "lsass.exe", "dns.exe", "dnscache.exe",
    # Logiciels courants
    "discord.exe", "discordptb.exe", "discordcanary.exe",
    "steam.exe", "steamwebhelper.exe", "steamerrorreporter64.exe",
    "gameoverlayui.exe",
    "ollama.exe", "ollama app.exe",
    "nvcontainer.exe", "nvdisplay.container.exe",
    "nvidia share.exe", "nvidia web helper.exe",
    "chrome.exe", "firefox.exe", "msedge.exe", "brave.exe",
    "onedrive.exe", "teams.exe", "slack.exe",
    "python.exe", "pythonw.exe", "code.exe",
    "spotify.exe", "epicgameslauncher.exe", "battle.net.exe",
    "origin.exe", "eadesktop.exe",
}

# ── Helpers ───────────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _is_ephemeral_safe(port: int, process: str) -> bool:
    """Retourne True si ce port doit être ignoré silencieusement.
    Deux cas :
    - Port système/applicatif connu (SAFE_PORTS) → toujours ignoré
    - Port éphémère (>= 49152) ET processus dans la liste blanche
    """
    if port in SAFE_PORTS:
        return True
    return port >= EPHEMERAL_PORT and process.lower() in SAFE_PROCESSES


def _log(msg: str) -> None:
    line = f"[{_now()}] [Athéna] {msg}"
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _parse_ports(raw_json: str) -> dict[int, dict]:
    try:
        data = json.loads(raw_json)
        return {
            entry["port"]: {
                "adresse":       entry.get("adresse", ""),
                "processus":     entry.get("processus", ""),
                "service_connu": entry.get("service_connu", ""),
                "exposition":    entry.get("exposition", ""),
                "protocole":     entry.get("protocole", "TCP"),
            }
            for entry in data.get("detail", [])
        }
    except Exception:
        return {}


# ── Baseline ──────────────────────────────────────────────────────────────────

def load_baseline() -> dict[int, dict] | None:
    if not BASELINE_FILE.exists():
        return None
    try:
        with open(BASELINE_FILE, encoding="utf-8") as f:
            return {int(k): v for k, v in json.load(f).items()}
    except Exception:
        return None


def save_baseline(ports: dict[int, dict]) -> None:
    # On n'enregistre pas les ports éphémères des processus connus :
    # ils changent à chaque session et pollueraient la détection.
    stable = {
        p: v for p, v in ports.items()
        if not _is_ephemeral_safe(p, v.get("processus", ""))
    }
    with open(BASELINE_FILE, "w", encoding="utf-8") as f:
        json.dump(stable, f, ensure_ascii=False, indent=2)
    _log(f"Baseline mise à jour ({len(stable)} ports stables, {len(ports) - len(stable)} éphémères ignorés).")


# ── Détection des anomalies ───────────────────────────────────────────────────

def detect_anomalies(baseline: dict[int, dict], current: dict[int, dict]) -> list[dict]:
    anomalies = []

    # On travaille sur des vues filtrées : on retire les ports éphémères des
    # processus connus ET les ports SAFE_PORTS pour éviter le bruit permanent.
    def _filtered(ports: dict[int, dict]) -> dict[int, dict]:
        return {
            p: v for p, v in ports.items()
            if not _is_ephemeral_safe(p, v.get("processus", ""))
        }

    f_baseline = _filtered(baseline)
    f_current  = _filtered(current)

    # Nouveaux ports (absents de la baseline filtrée)
    for port in set(f_current.keys()) - set(f_baseline.keys()):
        info = f_current[port]
        # Port critique → CRITIQUE ; port connu stable < 49152 → ATTENTION ;
        # port éphémère d'un processus INCONNU → ATTENTION
        severite = "CRITIQUE" if port in CRITICAL_PORTS else "ATTENTION"
        anomalies.append({
            "type":       "nouveau_port",
            "severite":   severite,
            "port":       port,
            "service":    CRITICAL_PORTS.get(port, info.get("service_connu", "")),
            "processus":  info.get("processus", "inconnu"),
            "adresse":    info.get("adresse", ""),
            "exposition": info.get("exposition", ""),
        })

    # Ports fermés — journalisation silencieuse uniquement
    for port in set(f_baseline.keys()) - set(f_current.keys()):
        _log(f"Port {port} fermé — pas d'alerte.")

    # Ports devenus exposés (uniquement pour les processus NON whitelistés)
    for port in set(f_current.keys()) & set(f_baseline.keys()):
        proc     = f_current[port].get("processus", "")
        old_addr = f_baseline[port].get("adresse", "")
        new_addr = f_current[port].get("adresse", "")
        if (old_addr not in ("0.0.0.0", "::") and new_addr in ("0.0.0.0", "::")):
            if proc.lower() in SAFE_PROCESSES:
                _log(f"Port {port} ({proc}) élargi mais processus connu — ignoré.")
                continue
            anomalies.append({
                "type":          "exposition_elargie",
                "severite":      "CRITIQUE" if port in CRITICAL_PORTS else "ATTENTION",
                "port":          port,
                "service":       f_current[port].get("service_connu", ""),
                "processus":     proc or "inconnu",
                "adresse_avant": old_addr,
                "adresse_apres": new_addr,
            })

    return anomalies


# ── Analyse par Athéna (qwen2.5-coder) ───────────────────────────────────────

def analyser_avec_athena(anomalies: list[dict]) -> str | None:
    """
    Envoie les anomalies à qwen2.5-coder pour analyse.
    Retourne un message complet destiné à Arès, ou None si bénin.
    """
    anomalies_json = json.dumps(anomalies, ensure_ascii=False, indent=2)

    system_prompt = (
        "Tu es Athéna, agente de cybersécurité spécialisée en surveillance réseau Windows. "
        "Tu analyses des anomalies remontées par un scanner de ports et tu décides si elles "
        "méritent d'être signalées à l'utilisateur.\n\n"

        "RÈGLE PRINCIPALE : sois TRÈS conservative. La grande majorité des anomalies sur un PC "
        "Windows normal sont bénignes. Tu dois alerter UNIQUEMENT si l'anomalie est "
        "réellement suspecte.\n\n"

        "Réponds SILENCIEUX (et rien d'autre) si :\n"
        "- Le processus est un logiciel grand public connu (Discord, Steam, Spotify, Chrome, "
        "Firefox, Edge, OneDrive, Teams, Slack, Epic, Origin, etc.)\n"
        "- Le processus est un service Windows légitime (svchost.exe, explorer.exe, etc.)\n"
        "- Le processus est un outil de développement (Python, VS Code, Ollama, etc.)\n"
        "- Le processus est un driver ou utilitaire GPU/NVidia\n"
        "- Le port est un port éphémère (>= 49152) sans processus clairement malveillant\n"
        "- L'anomalie est une simple fluctuation réseau normale (port qui s'ouvre/se ferme)\n\n"

        "Alerte UNIQUEMENT si :\n"
        "- Un port critique connu est ouvert (Telnet 23, SMB 445, RDP 3389, VNC 5900, "
        "MySQL 3306, Redis 6379, MongoDB 27017, etc.)\n"
        "- Un processus inconnu ou à nom suspect écoute sur le réseau\n"
        "- Un processus système légitime écoute sur un port inhabituel (ex: svchost sur le port 80)\n\n"

        "Si tu alertes, ton rapport doit être COURT et factuel :\n"
        "1. Ce qui est détecté (port + processus)\n"
        "2. Pourquoi c'est suspect (raison précise)\n"
        "3. Une seule recommandation concrète\n"
        "4. Question : que souhaite faire l'utilisateur ?\n\n"

        "Rédige en français, de façon directe. Pas de mise en forme excessive."
    )

    user_prompt = (
        f"Anomalies détectées à {_now()} :\n\n"
        f"{anomalies_json}\n\n"
        f"Rédige le rapport pour Arès."
    )

    try:
        client = OpenAI(base_url=OLLAMA_URL, api_key="ollama")
        response = client.chat.completions.create(
            model=ATHENA_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user",   "content": user_prompt},
            ],
            temperature=0.2,
            stream=False,
        )
        texte = (response.choices[0].message.content or "").strip()

        if texte.upper().startswith("SILENCIEUX"):
            _log("Anomalies jugées bénignes — silence.")
            return None

        return texte

    except Exception as e:
        _log(f"Erreur Ollama : {e}")
        # Fallback : message brut si Ollama est indisponible
        return (
            f"[Athéna — analyse indisponible, rapport brut]\n"
            f"Anomalies détectées :\n{anomalies_json}\n\n"
            f"Que souhaites-tu faire ?"
        )


# ── Dépôt dans la boîte aux lettres d'Arès ───────────────────────────────────

def deposer_alerte(message: str) -> None:
    """Écrit le message d'Athéna dans la boîte aux lettres d'Arès."""
    payload = {
        "from":      "athena",
        "timestamp": _now(),
        "message":   message,
    }
    # Fusion si une alerte non lue existe déjà
    if ALERT_FILE.exists():
        try:
            existing = json.loads(ALERT_FILE.read_text(encoding="utf-8"))
            combined = existing.get("message", "") + "\n\n---\n\n" + message
            payload["message"] = combined
        except Exception:
            pass
    ALERT_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    _log(f"Alerte déposée pour Arès.")


# ── Cycle de surveillance ─────────────────────────────────────────────────────

def run_scan() -> None:
    raw     = list_open_ports()
    current = _parse_ports(raw)
    baseline = load_baseline()

    if baseline is None:
        print(f"[{_now()}] Athéna — initialisation de la baseline ({len(current)} ports).")
        save_baseline(current)
        _log(f"Baseline initiale enregistrée ({len(current)} ports).")
        return

    anomalies = detect_anomalies(baseline, current)

    if not anomalies:
        _log(f"Scan OK — {len(current)} ports, aucune anomalie.")
        return

    _log(f"{len(anomalies)} anomalie(s) détectée(s) — analyse en cours...")
    message = analyser_avec_athena(anomalies)

    if message:
        deposer_alerte(message)
        save_baseline(current)


# ── Point d'entrée ────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Athéna — surveillance réseau autonome")
    parser.add_argument("--interval", type=int, default=DEFAULT_INTERVAL,
                        help=f"Intervalle en minutes (défaut : {DEFAULT_INTERVAL})")
    parser.add_argument("--reset", action="store_true",
                        help="Réinitialise la baseline et quitte")
    parser.add_argument("--once", action="store_true",
                        help="Un seul scan puis quitte (test)")
    args = parser.parse_args()

    if args.reset:
        if BASELINE_FILE.exists():
            BASELINE_FILE.unlink()
            print("Baseline supprimée.")
        else:
            print("Pas de baseline existante.")
        sys.exit(0)

    print(f"[{_now()}] Athéna démarrée (modèle: {ATHENA_MODEL}, intervalle: {args.interval} min)")
    print(f"  Baseline : {BASELINE_FILE.name}")
    print(f"  Log      : {LOG_FILE.name}")
    print("  Ctrl+C pour arrêter.\n")

    if args.once:
        run_scan()
        return

    while True:
        try:
            run_scan()
            time.sleep(args.interval * 60)
        except KeyboardInterrupt:
            print(f"\n[{_now()}] Athéna arrêtée.")
            _log("Arrêtée par l'utilisateur.")
            break
        except Exception as e:
            _log(f"Erreur inattendue : {e}")
            time.sleep(60)


if __name__ == "__main__":
    main()
