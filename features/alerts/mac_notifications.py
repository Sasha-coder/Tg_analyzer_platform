"""One-shot macOS notifications. Opt in only on a local, single-user Mac."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Lock

from main import RadarError


_APP = Path(__file__).resolve().parents[2] / ".native" / "TG Radar.app"
_PORT = None
_BRIDGE_LOCK = Lock()
_SETTINGS = "Системные настройки → Уведомления → TG Radar"
_ERRORS = {
    "denied": f"Уведомления запрещены. Включите их в «{_SETTINGS}» или снимите флажок.",
    "new": "macOS ещё не получила разрешение. Повторите сохранение и выберите «Разрешить».",
    "silent": f"На Mac скрыты баннеры. Включите показ на рабочем столе в «{_SETTINGS}».",
    "past": "Выбранное время уже прошло. Укажите новое время.",
    "removeFailed": "Не удалось подтвердить отмену на Mac. Повторите попытку.",
    "unconfirmed": "Mac не подтвердил время. Проверьте настройку и повторите сохранение.",
}


def enable_local(port: int):
    """Call only from an explicitly loopback-bound launcher, never from a web request."""
    global _PORT
    if port not in (8550, 18553):
        raise ValueError("Unknown TG Radar local target")
    _PORT = port


def enabled():
    return sys.platform == "darwin" and _PORT is not None


def demo():
    return enabled() and _PORT == 18553


def installed():
    return sys.platform == "darwin" and (_APP / "Contents/MacOS/RadarAlerts").is_file()


def _bridge(action, **data):
    if not installed():
        raise RadarError("Для этого режима требуется локальная сборка TG Radar на Mac.")
    # No shell interpolation, no text of the imported post, no notification data in argv.
    # Launch Services identifies the .app used both to request permission and to schedule.
    with _BRIDGE_LOCK, tempfile.TemporaryDirectory(prefix="radar-mac-") as directory:
        src, dst = Path(directory) / "in.json", Path(directory) / "out.json"
        try:
            src.write_text(json.dumps({"action": action, **data}), encoding="utf-8")
            dst.touch(mode=0o600)
            subprocess.run(
                ["/usr/bin/open", "-n", "-g", "-W", "--stdin", str(src), "--stdout", str(dst),
                 "-a", str(_APP), "--args", "--bridge"],
                check=True, timeout=70 if action == "authorize" else 7,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            result = json.loads(dst.read_bytes())
            if not isinstance(result, dict) or not isinstance(result.get("status"), str):
                raise ValueError
            return result
        except subprocess.TimeoutExpired:
            if action == "authorize":
                raise RadarError("Mac не получил ответ. Проверьте разрешение и сохраните ещё раз.") from None
            raise RadarError("Mac не подтвердил изменение. Повторите попытку.") from None
        except (OSError, ValueError, subprocess.SubprocessError):
            raise RadarError("Нет связи с приложением TG Radar для Mac. Повторите попытку.") from None


def _expect(result, expected):
    if result["status"] != expected:
        raise RadarError(_ERRORS.get(result["status"], "Mac не подтвердил действие. Повторите попытку."))


def authorize():
    """Only invoked after the local user chooses the Mac channel and presses Save."""
    if not enabled():
        raise RadarError("Запустите локальный режим TG Radar для Mac.")
    result = _bridge("authorize")
    _expect(result, "ready")
    return result


def schedule(key, when, deadline, label):
    if not enabled():
        raise RadarError("Запустите локальный режим TG Radar для Mac.")
    at = int(when.timestamp())
    result = _bridge("schedule", port=_PORT, keys=[key], at=at, deadline=int(deadline.timestamp()), label=label)
    _expect(result, "scheduled")
    if result.get("id") != "radar." + key or result.get("at") != at:
        raise RadarError(_ERRORS["unconfirmed"])


def cancel(keys):
    if keys and not enabled():
        raise RadarError("Для снятия этого сигнала откройте локальный режим TG Radar для Mac.")
    if keys:
        _expect(_bridge("cancel", keys=keys), "removed")
