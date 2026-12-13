"""Small, owner-operated CBT-2 sessions. No registration, chat broadcasts or retries."""
import math
import re

MAX_ONLINE = 4
LOGIN_TIMEOUT = 120
HOST = "80.66.82.19"
PORT = 7030


def accounts(text, limit, saved):
    names = text.split()
    if not 1 <= len(names) <= min(limit, MAX_ONLINE):
        raise ValueError(f"Укажите от 1 до {min(limit, MAX_ONLINE)} сохранённых ников.")
    if len({name.casefold() for name in names}) != len(names):
        raise ValueError("В группе не должно быть одинаковых ников.")
    result = []
    for i, name in enumerate(names, 1):
        if len(name) > 20 or not re.fullmatch(r"[A-Za-z]+_[A-Za-z]+", name):
            raise ValueError(f"Проверьте ник №{i}. Нужен только Nick_Surname без пароля.")
        if not saved(name):
            raise ValueError(f"Нет сохранённого профиля ЗБТ-2 для ника №{i}. Проверьте регистр букв.")
        result.append((name, None))
    return result


def destinations(text, numbers):
    """One shared destination, or a complete, validated subset of numbered routes."""
    rows = [line.replace(",", " ").split() for line in text.splitlines() if line.strip()]
    numbers = tuple(numbers)
    if not rows or not numbers:
        raise ValueError("Нет маршрутов или запущенных ботов.")
    common = len(rows) == 1 and len(rows[0]) == 3
    targets = {}
    for row in rows:
        if not common:
            if len(row) != 4 or not re.fullmatch(r"[1-4]", row[0]):
                raise ValueError("Для каждого маршрута укажите номер и три координаты.")
            number = int(row[0])
            if number not in numbers or number in targets:
                raise ValueError("Номер бота отсутствует в группе или указан дважды.")
        try:
            position = [float(value) for value in row[-3:]]
        except ValueError:
            raise ValueError("Нужны три числовые координаты X Y Z.") from None
        if not all(math.isfinite(x) and abs(x) <= 10000 for x in position):
            raise ValueError("Проверьте координаты. Допустимы числа от −10000 до 10000.")
        if common:
            return dict.fromkeys(numbers, position)
        targets[number] = position
    return targets


def active(shared, batch):
    return bool(batch and shared.get("batch") == batch == shared.get("cbt_group"))


def ready(details):
    return (details.get("state") in ("authenticated", "submitted")
            and details.get("spawn_options") is None and details.get("in_world") is True)


def describe(entry, details):
    if entry["process"].poll() is not None:
        return "отключён"
    if details.get("spawn_options") is not None:
        return "выбор спавна"
    if not ready(details):
        return "очередь сервера" if details.get("server_queue") else "ожидаю входа"
    character = details.get("character") or {}
    pos = character.get("position")
    text = "в игре"
    if isinstance(pos, list) and len(pos) == 3 and all(type(v) in (int, float) for v in pos):
        text += " · " + " ".join(f"{x:.2f}" for x in pos)
    if details.get("frozen"):
        text += " · управление заблокировано"
    elif character.get("target") is not None:
        text += " · идёт к цели"
    result = details.get("control_result")
    if result:
        text += "\n   " + str(result)[:120]
    return text


def login_confirmed(details):
    """Submitting a form is not by itself evidence that the account entered."""
    return not details.get("server_queue") and (details.get("state") == "authenticated" or ready(details))


def summary(shared, read_status):
    """Owner-facing snapshot. No names, credentials or raw server responses."""
    entries = shared.get("bots", {})
    live = [read_status(e) for e in entries.values() if e["process"].poll() is None]
    errors = shared.get("cbt_errors", {})
    total = shared.get("batch_total", len(entries))
    lines = [
        f"Сервер · {HOST}:{PORT}",
        f"Запущено процессов · {len(entries)}/{total}",
        f"Вход подтверждён · {sum(login_confirmed(s) for s in live)}/{total}",
        f"В игре · {sum(ready(s) for s in live)}/{total}",
        f"Ошибок входа · {len(errors)}",
    ]
    if "cbt_registry_count" in shared:
        lines.append(f"Всего записей в accounts.json до запуска · {shared['cbt_registry_count']}")
    for number, reason in errors.items():
        lines.append(f"#{number} · {reason}")
    return "\n".join(lines)
