"""Read-only view of existing LevelUP worker snapshots."""
import math
from story_gps import point
from transport_diagnostics import reliability_label


def location_lines(details, stage):
    character = details.get("character") or {}
    pos = point(character.get("position"))
    target = point(character.get("target"))
    shop = details.get("story_shop") or {}
    lines = []
    if details.get("frozen") is True:
        lines.append("Пауза · сервер заблокировал управление")
    if details.get("story_engine") and stage in ("enter_first", "start_engine", "drive_shop", "medkit_buy"):
        lines.append(clean(details["story_engine"]))
    if shop and stage in ("drive_shop", "medkit_buy", "enter_shop", "repair_buy"):
        if not shop.get("inside"):
            door = point(shop.get("target"))
            if door:
                lines.append("Вход в 24/7 · " + coordinates(door, pos))
        lines.extend("• " + clean(event, 140) for event in shop.get("events", [])[-5:])
    if pos:
        lines.append(f"Позиция · {coordinates(pos)} · интерьер {character.get('interior', '?')}")
    if target:
        lines.append("Цель движения · " + coordinates(target, pos))
    return lines


def coordinates(xyz, origin=None):
    text = ", ".join(f"{v:.2f}" for v in xyz)
    return text if not origin else f"{text} · осталось {math.dist(origin, xyz):.2f} м"


def receipt_lines(details, stage):
    facts = details.get("story_receipts") or {}
    if not isinstance(facts, dict):
        facts = {}
    if "recommended_octane" in facts and stage in ("drive_fuel", "refuel"):
        yield f"АЗС · игра рекомендует АИ-{facts['recommended_octane']}"
    if "fuel_liters" in facts and "fuel_cost" in facts:
        yield f"Чек АЗС · {facts['fuel_liters']} л за {facts['fuel_cost']} ₽"
    interval = facts.get("mine_range")
    if (stage == "uniform" and isinstance(interval, (tuple, list)) and len(interval) == 3
            and all(type(x) is int for x in interval)):
        start, end, size = interval
        yield f"Шахта · участок шкалы {start}–{end} из {size}"
    if "ore_delivered_kg" in facts:
        yield f"На ленту доставлено {facts['ore_delivered_kg']} кг руды"
    if "shift_ore_kg" in facts and "shift_rubles" in facts:
        yield f"Итог смены · {facts['shift_ore_kg']} кг, заработано {facts['shift_rubles']} ₽"
    gift = details.get("story_gift") or {}
    state = {"prompt": "жду список кейсов", "menu": "получен список кейсов",
             "preview": "показан результат", "notified": "получено уведомление о выдаче в «Добычу»"}
    if isinstance(gift, dict) and gift.get("stage") in state:
        yield "Подарок · " + state[gift["stage"]]
        formats = {"rubles": "{:,} ₽", "level": "уровень {}", "xp": "{} ед. опыта"}
        amounts = [fmt.format(gift[key]).replace(",", " ") for key, fmt in formats.items()
                   if type(gift.get(key)) is int]
        if amounts:
            yield "Сообщения игры · " + ", ".join(amounts)


def story_infos(shared):
    state = shared.get("levelup") or {}
    if not shared.get("batch") or state.get("batch") != shared["batch"]:
        return {}
    return {n: i for n, i in state.get("infos", {}).items() if i.get("story")}


def clean(value, limit=180):
    return " ".join(str(value).split())[:limit] if value is not None else ""


def format_story_log(number, info, details, alive, compact=False):
    details = details if isinstance(details, dict) else {}
    p = details.get("story_progress") or {}
    lines = [f"#{number} {clean(info.get('nick'), 48)}"]
    if info.get("fatal"):
        status = "Остановлен: " + clean(info.get("event"), 65 if compact else 120)
    elif info.get("stop"):
        status = "Остановлен"
    elif not alive:
        status = ("Процесс завершён" if details else clean(info.get("event"), 65 if compact else 120) or "Ожидает запуска")
    elif info.get("server_queue"):
        status = "Ожидает в очереди сервера"
    elif not info.get("online"):
        status = clean(info.get("event"), 65 if compact else 120) or "Подключение"
    elif p.get("blocked"):
        status = "Заблокирован"
    elif p.get("unmapped"):
        status = "Неизвестный этап"
    else:
        status = "В игре"
    lines.append("Статус: " + status)
    failure = details.get("failure") or {}
    if info.get("fatal") and not compact and failure.get("stage") == "open_connection_reply":
        lines[-1] = "Статус: вход не состоялся"
        lines.append("Подключение: " + clean(failure.get("reason"), 350))
    task = clean(details.get("tutorial_task"), 90 if compact else 250)
    prefix = "Задание: " if alive else "Последнее задание: "
    if not task and details.get("story_hidden_task"):
        task = clean(details["story_hidden_task"], 90 if compact else 250)
        prefix = "Панель скрыта · последнее задание · " if alive else prefix
    lines.append(prefix + (task or "ещё не получено"))
    stage, total = p.get("stage"), p.get("total")
    if type(stage) is int and type(total) is int and 0 <= stage <= total and total > 0:
        lines.append(f"Этап: {stage}/{total}")
    problem = p.get("blocked") or p.get("unmapped")
    action = problem or details.get("story_action_status") or details.get("tutorial")
    if action:
        lines.append(("Причина: " if problem else "Действие: " if alive else "Последнее действие: ")
                     + clean(action, 65 if compact else 250))
    if not compact:
        lines.extend(location_lines(details, p.get("stage_id")))
        lines.extend(receipt_lines(details, p.get("stage_id")))
        if details.get("story_medkit") and details["story_medkit"] != action:
            lines.append(clean(details["story_medkit"], 190))
        if p.get("stage_id") == "kiosk":
            if details.get("story_kiosk"):
                lines.append(clean(details["story_kiosk"], 190))
            if details.get("kiosk_target"):
                lines.append("Цель у киоска · " + clean(details["kiosk_target"], 120))
            counts = details.get("kiosk_menu_events")
            if isinstance(counts, list) and len(counts) == 2:
                lines.append(f"Пакетов меню от игры · {counts[0]}, передано обработчику · {counts[1]}")
            guide = details.get("kiosk_guide")
            if guide and guide.get("sent"):
                status = ("игра прислала закрытие" if guide.get("confirmed")
                          else "запрос закрытия отправлен, ответа игры нет")
                lines.append(f"Подсказка {clean(guide.get('id'), 48)} · {status}")
            transport = (details.get("tutorial_transport") or {}).get("packets") or {}
            for name, request in transport.items():
                if not name.startswith("kiosk_"):
                    continue
                _, method, pickup_id = name.split("_", 2)
                action = {"pickup": "Вход в точку", "guide": "Закрытие подсказки",
                          "repeat": "Нажатие после подсказки", "food": "Выбор блюда"}.get(method, "Взаимодействие")
                if request.get("ack_at"):
                    result = "доставка подтверждена"
                elif request.get("transport_at"):
                    result = "отправлено, жду подтверждения доставки"
                elif request.get("queued_at"):
                    result = "поставлено в очередь"
                else:
                    result = "передано движку, отправка не зафиксирована"
                if method == "guide":
                    delivery = reliability_label(request.get("reliability"))
                    if delivery:
                        result += " · " + delivery
                lines.append(f"• {action} ID {pickup_id} · {result}")
            scan = details.get("pickup_scan") or {}
            if scan.get("state") == "ok":
                lines.append(f"Игровых точек в 25 м · {scan['within_25m']}")
                for pickup in (details.get("nearby_pickups") or [])[:3]:
                    lines.append(f"• ID {pickup['id']}, модель {pickup['model']}, "
                                 f"тип {pickup['type']}, XYZ {pickup['position']}")
            elif scan.get("state") == "error":
                lines.append("Чтение игровых точек завершилось ошибкой " + clean(scan.get("error"), 50))
        if p.get("next_task"):
            lines.append("Следующее задание (по записи): " + clean(p["next_task"], 250))
        trace = details.get("tutorial_trace")
        if isinstance(trace, list) and trace:
            lines.append("Последние события:")
            lines.extend("• " + clean(x, 180) for x in trace[-8:])
        if alive and p.get("stage_id") == "kiosk":
            lines.append("Киоск v4 · игровой процесс" if details.get("kiosk_version") == 4
                         else "⚠️ Версия киоска не совпадает. Обновите все файлы и перезапустите проект.")
        if not alive and details:
            lines.append("Данные последнего снимка; бот сейчас не выполняет задание.")
    return "\n".join(lines)
