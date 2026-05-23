"""
Module de cybersécurité pour Arès.
Outils d'analyse réseau locale et de scan de ports.

Fonctions exposées aux outils LLM :
- list_open_ports()     : liste les ports en écoute sur la machine locale
- scan_ports(host, ports) : scan TCP sur un hôte cible
"""

import json
import socket
from concurrent.futures import ThreadPoolExecutor, as_completed

import psutil


# ── Ports bien connus pour l'aide à l'interprétation ──────────────────────────
KNOWN_PORTS = {
    21: "FTP", 22: "SSH", 23: "Telnet (⚠ non chiffré)", 25: "SMTP",
    53: "DNS", 80: "HTTP (⚠ non chiffré)", 110: "POP3", 135: "RPC Windows",
    139: "NetBIOS", 143: "IMAP", 443: "HTTPS", 445: "SMB (partage fichiers)",
    1433: "SQL Server", 1521: "Oracle DB", 3306: "MySQL", 3389: "RDP (Bureau à distance)",
    5432: "PostgreSQL", 5900: "VNC", 6379: "Redis", 8080: "HTTP alternatif",
    8443: "HTTPS alternatif", 27017: "MongoDB",
}

# Ports considérés comme à risque si exposés publiquement
RISKY_PORTS = {23, 135, 139, 445, 3389, 5900, 1433, 3306, 5432, 27017, 6379}


def list_open_ports() -> str:
    """
    Liste tous les ports TCP/UDP en écoute (LISTEN) sur la machine locale,
    avec le nom et PID du processus associé.
    Retourne une analyse avec niveau de risque.
    """
    try:
        connections = psutil.net_connections(kind="inet")
    except psutil.AccessDenied:
        return json.dumps({
            "error": "Accès refusé. Lance Arès en tant qu'administrateur pour voir tous les ports."
        }, ensure_ascii=False)

    listening = []
    for conn in connections:
        if conn.status != "LISTEN" and conn.type != socket.SOCK_DGRAM:
            continue
        if conn.laddr is None:
            continue

        port = conn.laddr.port
        addr = conn.laddr.ip

        # Récupère le nom du processus
        process_name = "Inconnu"
        pid = conn.pid
        if pid:
            try:
                proc = psutil.Process(pid)
                process_name = proc.name()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        service = KNOWN_PORTS.get(port, "")
        risque = "⚠ RISQUE" if port in RISKY_PORTS else ("⚡ Exposé" if addr in ("0.0.0.0", "::") else "local")

        listening.append({
            "port": port,
            "adresse": addr,
            "protocole": "TCP" if conn.type == socket.SOCK_STREAM else "UDP",
            "service_connu": service,
            "processus": process_name,
            "pid": pid,
            "exposition": risque,
        })

    # Tri par port
    listening.sort(key=lambda x: x["port"])

    risques = [p for p in listening if "RISQUE" in p["exposition"]]
    exposes = [p for p in listening if "Exposé" in p["exposition"]]

    result = {
        "total_ports_en_ecoute": len(listening),
        "ports_a_risque": len(risques),
        "ports_exposes_reseau": len(exposes),
        "detail": listening,
        "conseil": (
            "Des ports à risque sont ouverts — vérifie si ces services sont nécessaires."
            if risques else
            "Aucun port à risque majeur détecté parmi les ports bien connus."
        )
    }
    return json.dumps(result, ensure_ascii=False, indent=2)


def scan_ports(host: str, ports: str = "21,22,23,25,53,80,135,139,443,445,1433,3306,3389,5432,5900,8080,8443,27017") -> str:
    """
    Scan TCP rapide sur un hôte (IP ou domaine).
    `ports` : liste séparée par virgules et/ou plages (ex: "80,443,8000-8100").
    Retourne les ports ouverts avec leur service supposé.
    """
    # ── Validation hôte ───────────────────────────────────────────────────────
    # Résolution du hostname
    try:
        ip = socket.gethostbyname(host)
    except socket.gaierror:
        return json.dumps({"error": f"Impossible de résoudre '{host}'"}, ensure_ascii=False)

    # ── Parsing de la liste de ports ──────────────────────────────────────────
    port_list = []
    for part in ports.split(","):
        part = part.strip()
        if "-" in part:
            try:
                start, end = part.split("-")
                port_list.extend(range(int(start), int(end) + 1))
            except ValueError:
                pass
        else:
            try:
                port_list.append(int(part))
            except ValueError:
                pass

    port_list = [p for p in port_list if 1 <= p <= 65535]
    if not port_list:
        return json.dumps({"error": "Aucun port valide spécifié."}, ensure_ascii=False)

    if len(port_list) > 500:
        return json.dumps({"error": "Limite : 500 ports maximum par scan."}, ensure_ascii=False)

    # ── Scan TCP concurrent ───────────────────────────────────────────────────
    open_ports = []

    def check_port(port: int) -> tuple[int, bool]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(0.5)
        result = sock.connect_ex((ip, port))
        sock.close()
        return port, result == 0

    with ThreadPoolExecutor(max_workers=50) as executor:
        futures = {executor.submit(check_port, p): p for p in port_list}
        for future in as_completed(futures):
            port, is_open = future.result()
            if is_open:
                open_ports.append({
                    "port": port,
                    "service_connu": KNOWN_PORTS.get(port, ""),
                    "risque": "⚠ RISQUE" if port in RISKY_PORTS else "",
                })

    open_ports.sort(key=lambda x: x["port"])

    return json.dumps({
        "hote": host,
        "ip_resolue": ip,
        "ports_scannes": len(port_list),
        "ports_ouverts": len(open_ports),
        "detail": open_ports,
        "conseil": (
            f"{len(open_ports)} port(s) ouvert(s) détecté(s). "
            + ("Attention aux ports à risque signalés." if any(p["risque"] for p in open_ports) else "")
            if open_ports else "Aucun port ouvert détecté parmi ceux scannés."
        )
    }, ensure_ascii=False, indent=2)
