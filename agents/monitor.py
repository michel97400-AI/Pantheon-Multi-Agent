"""
Agent de surveillance réseau pour Arès.

Fonctionnement :
- Scan les ports ouverts toutes les N minutes (défaut : 5 min)
- Au premier lancement, enregistre une baseline (état de référence)
- À chaque scan suivant, compare avec la baseline :
    * Nouveau port ouvert → anomalie
    * Port à risque connu apparu → anomalie critique
    * Port disparu → info (journalisé silencieusement)
- Si anomalie → envoie un rapport structuré à Arès via LM Studio
- Arès analyse et répond en langage naturel UNIQUEMENT s'il y a un vrai problème
- Si tout est normal → silence total

Lancement :
    python monitor.py                  # intervalle par défaut 5 min
    python monitor.py --interval 1     # toutes les 1 minute
    python monitor.py --reset          # réinitialise la baseline et quitte
    python monitor.py --once           # un seul scan puis quitte (test)
"""

import argparse
import json
import time
import sys
from datetime import datetime
from pathlib import Path

from security import list_open_ports

# ── Configuration ─────────────────────────────────────────────────────────────
BASELINE_FILE   = Path(__file__).parent.parent / "data" / "monitor_baseline.json"
ALERT_FILE      = Path(__file__).parent.parent / "data" / "monitor_alert.json"  # boîte aux lettres → Arès
LOG_FILE        = Path(__file__).parent.parent / "data" / "monitor_log.txt"
DEFAULT_INTERVAL = 5   # en minutes

# Ports dont l'apparition déclenche une alerte critique immédiate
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


# ── Helpers ───────────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _log(msg: str) -> None:
    """Journalise silencieusement dans le fichier log."""
    line = f"[{_now()}] {msg}"
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _parse_ports(raw_json: str) -> dict[int, dict]:
    """
    Parse le JSON retourné par list_open_ports() et retourne
    un dict {port: {adresse, processus, service_connu, exposition}}.
    """
    try:
        data = json.loads(raw_json)
        return {
            entry["port"]: {
                "adresse":      entry.get("adresse", ""),
                "processus":    entry.get("processus", ""),
                "service_connu": entry.get("service_connu", ""),
                "exposition":   entry.get("exposition", ""),
                "protocole":    entry.get("protocole", "TCP"),
            }
            for entry in data.get("detail", [])
        }
    except Exception:
        return {}


# ── Baseline ──────────────────────────────────────────────────────────────────

def load_baseline() -> dict[int, dict] | None:
    """Charge la baseline depuis le fichier. Retourne None si absente."""
    if not BASELINE_FILE.exists():
        return None
    try:
        with open(BASELINE_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        # Les clés JSON sont des strings, on les remet en int
        return {int(k): v for k, v in raw.items()}
    except Exception:
        return None


def save_baseline(ports: dict[int, dict]) -> None:
    """Sauvegarde l'état courant comme nouvelle baseline."""
    with open(BASELINE_FILE, "w", encoding="utf-8") as f:
        json.dump(ports, f, ensure_ascii=False, indent=2)
    _log(f"Baseline enregistrée ({len(ports)} ports).")


# ── Analyse des anomalies ─────────────────────────────────────────────────────

def detect_anomalies(baseline: dict[int, dict], current: dict[int, dict]) -> list[dict]:
    """
    Compare baseline et état courant.
    Retourne une liste d'anomalies pour Arès.
    """
    anomalies = []

    # Nouveaux ports ouverts
    new_ports = set(current.keys()) - set(baseline.keys())
    for port in new_ports:
        info = current[port]
        severite = "CRITIQUE" if port in CRITICAL_PORTS else "ATTENTION"
        anomalies.append({
            "type": "nouveau_port",
            "severite": severite,
            "port": port,
            "service": CRITICAL_PORTS.get(port, info.get("service_connu", "")),
            "processus": info.get("processus", "inconnu"),
            "adresse": info.get("adresse", ""),
            "exposition": info.get("exposition", ""),
        })

    # Ports fermés (info, non critique — journalisé seulement)
    closed_ports = set(baseline.keys()) - set(current.keys())
    for port in closed_ports:
        _log(f"Port {port} ({baseline[port].get('service_connu','')}) fermé — baseline sera mise à jour.")

    # Ports existants mais devenus exposés (ex: passé de 127.0.0.1 à 0.0.0.0)
    for port in set(current.keys()) & set(baseline.keys()):
        old_addr = baseline[port].get("adresse", "")
        new_addr = current[port].get("adresse", "")
        if old_addr not in ("0.0.0.0", "::") and new_addr in ("0.0.0.0", "::"):
            anomalies.append({
                "type": "exposition_elargie",
                "severite": "CRITIQUE" if port in CRITICAL_PORTS else "ATTENTION",
                "port": port,
                "service": current[port].get("service_connu", ""),
                "processus": current[port].get("processus", "inconnu"),
                "adresse_avant": old_addr,
                "adresse_apres": new_addr,
            })

    return anomalies


# ── Dépôt de l'alerte pour Arès ──────────────────────────────────────────────

def _send_to_ares(anomalies: list[dict]) -> None:
    """
    Écrit les anomalies dans monitor_alert.json — boîte aux lettres.
    Arès la lira dès son prochain tour de boucle et répondra avec son contexte complet.
    Si une alerte précédente n'a pas encore été lue, on fusionne.
    """
    payload = {
        "timestamp": _now(),
        "anomalies": anomalies,
    }
    # Si une alerte non lue existe déjà, on ajoute les nouvelles anomalies
    if ALERT_FILE.exists():
        try:
            existing = json.loads(ALERT_FILE.read_text(encoding="utf-8"))
            existing["anomalies"].extend(anomalies)
            existing["timestamp"] = _now()
            payload = existing
        except Exception:
            pass
    ALERT_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    _log(f"Alerte déposée pour Arès ({len(anomalies)} anomalie(s)) → {ALERT_FILE.name}")


# ── Cycle de surveillance ─────────────────────────────────────────────────────

def run_scan(model, force_report: bool = False) -> None:
    """Effectue un scan, compare à la baseline, et alerte si nécessaire."""
    raw = list_open_ports()
    current = _parse_ports(raw)

    baseline = load_baseline()

    # Premier lancement : on enregistre la baseline et on sort
    if baseline is None:
        print(f"[{_now()}] Arès Monitor — première exécution.")
        print(f"  Baseline enregistrée : {len(current)} ports en écoute.")
        save_baseline(current)
        _log(f"Initialisation — {len(current)} ports en écoute sauvegardés comme baseline.")
        return

    anomalies = detect_anomalies(baseline, current)

    if not anomalies and not force_report:
        _log(f"Scan OK — {len(current)} ports, aucune anomalie.")
        return

    if anomalies:
        _log(f"Anomalies détectées : {len(anomalies)} — dépôt dans la boîte aux lettres d'Arès.")
        _send_to_ares(anomalies)
        # Met à jour la baseline pour ne pas re-alerter sur la même anomalie
        save_baseline(current)


# ── Point d'entrée ────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Arès Monitor — surveillance réseau autonome"
    )
    parser.add_argument(
        "--interval", type=int, default=DEFAULT_INTERVAL,
        help=f"Intervalle en minutes entre chaque scan (défaut : {DEFAULT_INTERVAL})"
    )
    parser.add_argument(
        "--reset", action="store_true",
        help="Réinitialise la baseline et quitte"
    )
    parser.add_argument(
        "--once", action="store_true",
        help="Effectue un seul scan puis quitte (test)"
    )
    args = parser.parse_args()

    # Réinitialisation de la baseline
    if args.reset:
        if BASELINE_FILE.exists():
            BASELINE_FILE.unlink()
            print("Baseline supprimée. Au prochain lancement, elle sera recréée.")
        else:
            print("Pas de baseline existante.")
        sys.exit(0)

    model = None  # Le monitor n'a plus besoin du modèle
    print(f"[{_now()}] Arès Monitor démarré (intervalle: {args.interval} min)")
    print(f"  Baseline : {BASELINE_FILE}")
    print(f"  Log      : {LOG_FILE}")
    print("  Ctrl+C pour arrêter.\n")

    if args.once:
        run_scan(None)
        return

    # Boucle principale
    while True:
        try:
            run_scan(None)
            time.sleep(args.interval * 60)
        except KeyboardInterrupt:
            print(f"\n[{_now()}] Arès Monitor arrêté.")
            _log("Monitor arrêté par l'utilisateur.")
            break
        except Exception as e:
            _log(f"Erreur inattendue : {e}")
            time.sleep(60)  # Attente courte avant retry


if __name__ == "__main__":
    main()
