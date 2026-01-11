# python -m PyInstaller \
#   --windowed \
#   --name "WeatherAlert" \
#   --collect-all pystray \
#   --collect-all Pillow \
#   --collect-all pandas \
#   --collect-all pyxlsb \
#   --collect-all tkinterdnd2 \
#   --add-data "icon.png:." \
#   --add-data "config.yaml:." \
#   weater_app.py
import time
import json
import hashlib
import subprocess
import platform
import requests
import yaml
import pystray
import threading
import sys
from pathlib import Path
from datetime import datetime
from pystray import MenuItem as item
from PIL import Image

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
CONFIG_FILE = "config.yaml"

_stop_event = threading.Event()


def on_quit(icon, _item):
    _stop_event.set()
    icon.stop()
    # Évite sys.exit(0) ici : sur macOS, ça peut être brutal.
    # On laisse le process se terminer proprement.


def resource_path(rel: str) -> str:
    """
    Permet de retrouver les fichiers packagés par PyInstaller (--add-data)
    """
    base = getattr(sys, "_MEIPASS", Path(__file__).parent)
    return str(Path(base) / rel)


def load_config():
    with open(resource_path(CONFIG_FILE), "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_state(state_path: Path) -> dict:
    if state_path.exists():
        try:
            return json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_state(state_path: Path, state: dict) -> None:
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def get_alerts(lat: float, lon: float) -> list:
    params = {"latitude": lat, "longitude": lon, "alerts": "true", "timezone": "auto"}
    r = requests.get(OPEN_METEO_URL, params=params, timeout=15)
    r.raise_for_status()
    return r.json().get("alerts", [])


def stable_alert_id(alert: dict) -> str:
    core = {
        "event": alert.get("event", ""),
        "start": alert.get("start", ""),
        "end": alert.get("end", ""),
        "sender_name": alert.get("sender_name", ""),
        "severity": alert.get("severity", ""),
    }
    desc = (alert.get("description", "") or "").strip()
    desc_sig = hashlib.sha256(desc[:300].encode("utf-8")).hexdigest()
    payload = json.dumps(core, sort_keys=True, ensure_ascii=False) + "|" + desc_sig
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def format_alert(alert: dict) -> str:
    event = alert.get("event", "Alerte météo")
    start = alert.get("start", "")
    end = alert.get("end", "")
    severity = alert.get("severity", "N/A")
    sender = alert.get("sender_name", "")
    desc = (alert.get("description", "") or "").strip()
    desc_short = (desc[:350] + "…") if len(desc) > 350 else desc

    lines = [f"{event} (niveau: {severity})", f"{start} → {end}"]
    if sender:
        lines.append(f"Source: {sender}")
    if desc_short:
        lines.append(desc_short)
    return "\n".join(lines)


def notify_macos(title: str, message: str) -> bool:
    try:
        title = title.replace('"', '\\"')
        message = message.replace('"', '\\"')
        script = f'display notification "{message}" with title "{title}"'
        subprocess.run(["osascript", "-e", script], check=False)
        return True
    except Exception:
        return False


def notify_windows(title: str, message: str) -> bool:
    try:
        from winotify import Notification, audio
        toast = Notification(app_id="WeatherAlerts", title=title, msg=message)
        toast.set_audio(audio.Default, loop=False)
        toast.show()
        return True
    except Exception:
        return False


def notify(title: str, message: str) -> None:
    os_name = platform.system().lower()

    ok = False
    if "darwin" in os_name:
        ok = notify_macos(title, message)
    elif "windows" in os_name:
        ok = notify_windows(title, message)

    if not ok:
        print(f"\n[NOTIF] {title}\n{message}\n")


def check_once(config: dict, state: dict, state_path: Path) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"\n=== Check alertes {ts} ===")

    for city in config["cities"]:
        name = city["name"]
        lat = float(city["latitude"])
        lon = float(city["longitude"])

        try:
            alerts = get_alerts(lat, lon)
        except Exception as e:
            print(f"❌ {name} : erreur API -> {e}")
            continue

        current_ids = [stable_alert_id(a) for a in alerts]
        known = set(state.get(name, []))
        new_alerts = [(aid, a) for a, aid in zip(alerts, current_ids) if aid not in known]

        if not alerts:
            print(f"✔ {name} : aucune alerte")
        else:
            print(f"⚠ {name} : {len(alerts)} alerte(s) (nouvelles: {len(new_alerts)})")

        for aid, alert in new_alerts:
            title = f"Alerte météo — {name}"
            message = format_alert(alert)
            notify(title, message)
            known.add(aid)

        state[name] = sorted(known)

    save_state(state_path, state)


def monitor_worker():
    print("🌦 Monitoring alertes météo (Open-Meteo / MeteoAlarm)")
    print(f"🖥 OS: {platform.system()}")

    while not _stop_event.is_set():
        try:
            config = load_config()
            interval_sec = int(config.get("interval_minutes", 30)) * 60
            state_path = Path(config.get("state_file", "alerts_state.json"))
            state = load_state(state_path)

            print(f"⏱ Intervalle: {interval_sec // 60} min")
            print(f"💾 State: {state_path.resolve()}")
            check_once(config, state, state_path)
        except Exception as e:
            print(f"❌ Erreur monitoring: {e}")

        # Sleep "interruptible"
        for _ in range(1, 60):
            if _stop_event.is_set():
                break
            time.sleep(max(1, interval_sec // 60))  # simple (ou remplace par un vrai sleep interruptible)
        # plus simple et correct :
        # _stop_event.wait(interval_sec)


def main():
    # 1) Démarre le monitoring en arrière-plan
    threading.Thread(target=monitor_worker, daemon=True).start()

    # 2) Démarre le tray sur le thread principal (OBLIGATOIRE macOS)
    image = Image.open(resource_path("icon.png"))
    menu = (item("Quitter", on_quit),)
    icon = pystray.Icon("weather_alert", image, "WeatherAlert", menu)
    icon.run()


if __name__ == "__main__":
    main()
