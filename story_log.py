"""Read-only view of existing LevelUP worker snapshots."""
import math
from story_gps import point
from transport_diagnostics import reliability_label


STORY_STATES = {
    "waiting_quest": "⏳ Ожидание задания",
    "waiting_checkpoint": "⏳ Поиск точки задания",
    "walk_started": "🚶 Движение запрошено",
    "interaction_requested": "⏳ Взаимодействие передано движку; ждём диалог NPC",
    "interaction_failed": "⚠️ Ошибка вызова взаимодействия",
    "npc_answered": "💬 Ответ NPC отправлен",
    "walk_failed": "⚠️ Ошибка запуска движения",
    "car_wait_assignment": "⏳ Поиск Ласточки Дяди Славы",
    "car_wait_npc": "⏳ Ожидание закрытия NPC",
    "car_wait_sync": "⏳ Ожидание пешей синхронизации",
    "car_wait_unfreeze": "⏳ Ожидание разморозки",
    "car_wait_dialog": "⏳ Ожидание закрытия диалога",
    "engine_wait_prompt": "⏳ Ожидание уведомления о запуске двигателя",
    "engine_wait_driver": "⏳ Ожидание состояния водителя",
    "engine_wait_npc": "⏳ Ожидание закрытия NPC",
    "engine_wait_match": "⏳ Формат уведомления о запуске не подтверждён",
    "engine_start_requested": "🔑 Команда /e отправлена; ждём следующее задание",
    "shop_drive_wait": "⏳ Ожидание начала поездки в 24/7",
    "shop_drive_moving": "🚗 Поездка в 24/7 по записанному маршруту",
    "shop_call_wait": "📞 Ожидание звонка Дяди Славы",
    "shop_call_answered": "📞 Ответ в очереди; ждём подтверждение доставки",
    "shop_call_ack": "📞 Ответ доставлен; ждём указание ехать дальше",
    "shop_call_failed": "⚠️ Ошибка обработки звонка",
    "shop_call_wait_quest": "📞 Звонок завершён; ждём повторное открытие задания",
    "shop_drive_arrived": "⏳ На парковке; ждём разрешение сервера на вход",
    "shop_drive_parking": "🚗 Подъезд к GPS-метке парковки",
    "shop_entry_wait": "⏳ Ожидание входа в магазин",
    "shop_entry_parked": "🚗 Машина остановлена; выход через 2 секунды",
    "shop_entry_exit": "🚶 Выход из автомобиля запрошен",
    "shop_entry_marker": "⏳ Поиск GPS-метки входа",
    "shop_entry_walk": "🚶 Подход к GPS-метке 24/7",
    "shop_entry_fallback": "🚶 Пеший маршрут до двери по PCAP",
    "shop_entry_door": "⏳ У двери; ждём переход в интерьер",
    "shop_entry_progress": "✅ Прогресс у входа сохранён; подтверждение отправлено",
    "shop_entry_inside": "✅ Интерьер магазина получен",
    "shop_entry_failed": "⚠️ Ошибка входа в магазин",
    "shop_med_wait": "⏳ Ожидание управления в магазине",
    "shop_med_walk": "🚶 Подход к списку товаров",
    "shop_med_buy": "🛒 Покупка аптечки",
    "shop_med_hint": "📖 Подсказка аптечки",
    "shop_med_inv": "🎒 Открытие инвентаря",
    "shop_med_use": "🩹 Применение аптечки",
    "shop_med_exit": "🚶 Выход из магазина",
    "shop_med_call": "📞 Второй звонок Дяди Славы",
    "shop_med_failed": "⚠️ Ошибка этапа аптечки",
    "shop_drive_failed": "⚠️ Маршрут до 24/7 остановлен",
    "styling_wait": "⏳ Ожидание поездки в стайлинг-центр",
    "styling_moving": "🚗 Поездка в стайлинг-центр по PCAP",
    "styling_line": "💬 Завершение реплики Дяди Славы",
    "styling_notice": "✅ Подтверждение уведомления",
    "styling_arrived": "⏳ У стайлинг-центра; ждём гараж",
    "styling_inside": "✅ Прибытие в стайлинг-центр",
    "styling_paint": "🎨 Бесплатная покраска автомобиля",
    "styling_exit": "🚗 Автоматический выезд из гаража",
    "styling_after_call": "📞 Звонок Дяди Славы после покраски",
    "styling_failed": "⚠️ Поездка в стайлинг-центр остановлена",
    "engine_start_failed": "⚠️ Ошибка подтверждения запуска двигателя",
    "car_hint_wait": "⏳ Закрытие обучения посадке в авто",
    "car_hint_failed": "⚠️ Не закрылась подсказка о посадке",
    "car_walk_started": "🚶 Подход к машине",
    "car_entry_requested": "🚗 Посадка запрошена; ждём новое задание",
    "car_entry_failed": "⚠️ Ошибка посадки в машину",
    "car_walk_failed": "⚠️ Ошибка подхода к машине",
    "manual_stage": "✋ Требуется ручное действие",
    "skip_attempted": "⏳ Запрошен пропуск обучения",
    "confirmation_sent": "💬 Подтверждение пропуска отправлено",
    "confirmation_failed": "⚠️ Ошибка подтверждения пропуска",
    "skip_error": "⚠️ Ошибка пропуска",
    "waiting_button": "⏳ Ожидание кнопки пропуска",
    "start_required": "⛔ Нужен первый этап: подход к Дяде Славе",
    "kiosk_pickup_requested": "⏳ Взаимодействие с киоском; ждём меню еды",
    "kiosk_pickup_failed": "⚠️ Ошибка взаимодействия с киоском",
    "kiosk_menu_open": "🍔 Получено меню еды",
    "parking_interaction_requested": "🅿️ Запрошен вызов транспорта",
    "parking_interaction_failed": "⚠️ Не удалось открыть меню парковки",
    "car_wait_exit": "⏳ Ожидается выход на улицу",
    "car_seated": "🚗 Посадка подтверждена, ждём задание",
    "route_wait_driver": "⏳ Ожидается посадка за руль",
    "route_wait_control": "⏳ Ожидается разблокировка управления",
    "route_wait_checkpoint": "⏳ Ждём однозначную точку маршрута",
    "route_wait_nearby": "⏳ Точка слишком далеко или на другой высоте",
    "route_wait_next": "⏳ Ждём следующую точку маршрута",
    "route_wait_park": "⏳ Ожидается остановка машины",
    "route_wait_exit": "⏳ Ожидается выход из машины",
    "route_wait_transfer": "⏳ Ожидается перенос на следующий участок",
    "route_transfer_timeout": "⚠️ Перенос на следующий участок не подтверждён",
    "route_skip_requested": "🚗 Запрошен предложенный игрой пропуск поездки",
    "route_moving": "🚗 Движение по маршруту",
    "route_dispatched": "📍 Запрошено движение к следующей точке",
    "route_failed": "⚠️ Движение по маршруту остановлено",
    "foot_wait_control": "⏳ Ожидается доступное управление персонажем",
    "foot_wait_checkpoint": "⏳ Ждём точку пешего маршрута",
    "foot_wait_nearby": "⏳ Пешая цель слишком далеко или на другой высоте",
    "foot_wait_next": "⏳ Ждём следующую пешую цель",
    "foot_wait_park": "⏳ Ожидается остановка машины",
    "foot_wait_exit": "⏳ Ожидается выход из машины",
    "foot_wait_quest": "⏳ Ответ отправлен, ждём новое задание",
    "foot_dispatched": "🚶 Пешее движение запрошено",
    "foot_failed": "⚠️ Ошибка на пешем участке",
    "shop_repair_menu_requested": "🛒 Запрошен список товаров для покупки ремкомплекта",
    "story_call_answered": "📞 Ответ на звонок отправлен",
    "story_call_failed": "⚠️ Не удалось ответить на звонок",
    "story_hint_wait": "📖 Открыта сюжетная подсказка",
    "story_hint_closed": "📖 Запрошено закрытие подсказки",
    "story_hint_failed": "⚠️ Не удалось закрыть подсказку",
    "mine_progress": "⛏ Началась добыча руды",
    "mine_wait_input": "✋ Шкала добычи требует ручного действия",
    "fuel_wait_input": "✋ На АЗС нужно вручную подтвердить заправку",
}


def story_action(state, character=None):
    if state == "walk_started":
        return ("🚶 Движется к цели" if (character or {}).get("target") is not None else
                "⏳ Движение остановилось, ждём игровое событие")
    return STORY_STATES.get(state, "⏳ Ожидание данных")


def story_observations(details):
    """Show the game's reported events. A case preview never proves inventory credit."""
    lines = []
    refs = details.get("story_reference") or []
    if refs:
        lines.append("Видео (возможные места): " + ", ".join(
            f"{row['at_seconds'] // 60}:{row['at_seconds'] % 60:02d} — {row['description']}"
            for row in refs[:3]))
    work = details.get("tutorial_work") or {}
    if "recommended_octane" in work:
        lines.append(f"Рекомендован бензин АИ-{work['recommended_octane']}")
    if "fuel_liters" in work and "fuel_cost" in work:
        lines.append(f"АЗС · {work['fuel_liters']} л за {work['fuel_cost']} руб.")
    if "ore_delivered_kg" in work:
        lines.append(f"Сдано руды · {work['ore_delivered_kg']} кг")
    if "shift_rubles" in work:
        lines.append(f"Заработок за смену · {work['shift_rubles']} руб.")
    gift = details.get("tutorial_gift") or {}
    evidence = {"prompt": "задание получено", "menu": "открыто меню",
                "preview": "показан результат, выдача не подтверждена",
                "notified": "получено уведомление о выдаче, инвентарь не проверен"}
    if gift.get("stage") in evidence:
        lines.append("Подарок · " + evidence[gift["stage"]])
    return lines


def location_lines(details):
    character = details.get("character") or {}
    pos = point(character.get("position"))
    target = point(character.get("target"))
    lines = []
    if details.get("frozen") is True:
        lines.append("Пауза · сервер заблокировал управление")
    if pos:
        lines.append(f"Позиция · {coordinates(pos)} · интерьер {character.get('interior', '?')}")
    if target:
        lines.append("Цель движения · " + coordinates(target, pos))
    return lines


def coordinates(xyz, origin=None):
    text = ", ".join(f"{v:.2f}" for v in xyz)
    return text if not origin else f"{text} · осталось {math.dist(origin, xyz):.2f} м"


def story_infos(shared):
    state = shared.get("levelup") or {}
    if not shared.get("batch") or state.get("batch") != shared["batch"]:
        return {}
    return {n: i for n, i in state.get("infos", {}).items() if i.get("story")}


def clean(value, limit=180):
    return " ".join(str(value).split())[:limit] if value is not None else ""


def format_story_log(number, info, details, alive, compact=False):
    details = details if isinstance(details, dict) else {}
    # A worker started before the migration may still supply the old snapshot.
    p = details.get("story_progress") or {}
    kiosk = bool(details.get("story_kiosk")) or p.get("stage_id") == "kiosk"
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
    visible = details.get("tutorial_task")
    task = clean(visible or details.get("last_tutorial_task"), 90 if compact else 250)
    prefix = "Задание: " if alive and (visible or not task) else "Последнее задание: "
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
        lines.extend(location_lines(details))
        lines.extend(story_observations(details))
        if details.get("story_medkit") and details["story_medkit"] != action:
            lines.append(clean(details["story_medkit"], 190))
        if kiosk:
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
        if alive and kiosk:
            lines.append("Киоск v4 · игровой процесс" if details.get("kiosk_version") == 4
                         else "⚠️ Версия киоска не совпадает. Обновите все файлы и перезапустите проект.")
        if not alive and details:
            lines.append("Данные последнего снимка; бот сейчас не выполняет задание.")
    return "\n".join(lines)
