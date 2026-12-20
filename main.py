import asyncio
import io
from html import escape
import json
import logging
import math
import time
import os
import re
import secrets
from ipaddress import IPv4Address, AddressValueError
from subprocess import TimeoutExpired

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

import rakbot
import cbt_group
import registry
from resources import MIB, memory_budget, launch_headroom
from proxy_transport import parse_proxy
from game_interaction import format_interaction_reply
from rpc_analysis import format_analysis
from story_log import format_story_log, story_action, story_infos, story_observations


def allowed(update):
    return update.effective_user.id == int(os.environ["BOT_OWNER_ID"])


DEFAULT_MAX = 3000
CBT2_MAX = 900


def max_bots():
    limit = int(os.environ.get("BOT_MAX", str(DEFAULT_MAX)))
    if limit < 1:
        raise ValueError("BOT_MAX must be a positive integer")
    return limit


def bots(context):
    return context.bot_data.setdefault("bots", {})


def running(context):
    task = context.bot_data.get("launch_task")
    return (task is not None and not task.done()) or any(
        item["process"].poll() is None for item in bots(context).values()
    )


def process_rss_kib(pid):
    try:
        with open(f"/proc/{pid}/status", encoding="utf-8") as file:
            for line in file:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def resource_snapshot(data):
    budget = memory_budget()
    if budget is None:
        return None
    samples = [process_rss_kib(entry["process"].pid)
               for entry in data.get("bots", {}).values() if entry["process"].poll() is None]
    reserve, per_client, slots = launch_headroom(budget, [v for v in samples if v is not None])
    return (*budget, reserve, per_client, slots)


def resource_summary(data):
    snapshot = resource_snapshot(data)
    if snapshot is None:
        return "Лимит контейнера не обнаружен; защитный порог RAM недоступен."
    used, limit, reserve, per_client, slots = snapshot
    return (f"RAM контейнера: {used / MIB:.1f} / {limit / MIB:.1f} МиБ ({100 * used / limit:.1f}%)\n"
            f"Свободно: {max(0, limit - used) / MIB:.1f} МиБ\n"
            f"Резерв: {reserve / MIB:.1f} МиБ\n"
            f"Расчёт на новый процесс: {per_client / MIB:.1f} МиБ\n"
            f"Дополнительных процессов по RAM: примерно {slots} (без учёта CPU и BOT_MAX)")


def memory_summary(data):
    pids = [os.getpid()] + [entry["process"].pid for entry in data.get("bots", {}).values()
                            if entry["process"].poll() is None]
    readings = [process_rss_kib(pid) for pid in pids]
    available = [value for value in readings if value is not None]
    if not available:
        return ""
    return (f"\nRAM процессов (RSS): {sum(available) / 1024:.1f} МиБ"
            f" ({len(available)}/{len(pids)} измерено; общая память может учитываться повторно)")


def batch_summary(data):
    entries = data.get("bots", {})
    total = data.get("batch_total", len(entries))
    attempted = data.get("batch_attempted", len(entries))
    active = [entry for entry in entries.values() if entry["process"].poll() is None]
    snapshots = [read_state_info(entry) for entry in active]
    states = [item.get("state", "connecting") for item in snapshots]
    connected = sum(state in ("idle", "registering", "logging_in", "authenticated", "submitted") for state in states)
    in_world = sum(world_evidence(item) for item in snapshots)
    return (
        f"Запущено процессов: {len(active)}/{total}\n"
        f"Соединение установлено: {connected}\n"
        f"🟢 В игре (получены игровые данные): {in_world}\n"
        f"Вход подтверждён протоколом: {states.count('authenticated')}\n"
        f"Регистрация отправлена, ждём игровые данные: {sum(item.get('state') == 'submitted' and not world_evidence(item) for item in snapshots)}\n"
        f"Ожидают соединения: {states.count('connecting')}\n"
        f"В очереди: {max(0, total - attempted)}\n"
        f"Не работают: {max(0, attempted - len(active))}"
    )


def selected_bot(context, args):
    entries = bots(context)
    if not args and len(entries) == 1:
        return next(iter(entries.values()))
    if len(args) == 1 and re.fullmatch(r"[0-9]{1,9}", args[0]):
        return entries.get(int(args[0]))
    return None


def keyboard(rows):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(label, callback_data=action) for label, action in row]
        for row in rows
    ])


async def show_screen(update, text, **kwargs):
    """Edit a button's message; commands and text input start a new screen."""
    query = update.callback_query
    if query is not None and not getattr(query.message, "has_protected_content", False):
        try:
            return await query.edit_message_text(text, **kwargs)
        except BadRequest as exc:
            reason = str(exc).casefold()
            if "message is not modified" in reason:
                return
            if not any(item in reason for item in ("message to edit not found", "message can't be edited", "message cannot be edited")):
                raise
    return await update.effective_chat.send_message(text, **kwargs)


async def show_long_screen(update, title, body, markup):
    # Keep the current menu editable; preserve long diagnostics in separate pages.
    chunks = [body[i:i + 3000] for i in range(0, len(body), 3000)] or [""]
    await show_screen(update, title + "\n\n" + chunks[0], reply_markup=markup)
    for index, chunk in enumerate(chunks[1:], 2):
        await update.effective_message.reply_text(f"{title} ({index}/{len(chunks)})\n\n" + chunk)


def load_settings():
    try:
        data = json.loads((rakbot.DATA / "settings.json").read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(**changes):
    data = load_settings()
    data.update(changes)
    rakbot.DATA.mkdir(mode=0o700, exist_ok=True)
    path = rakbot.DATA / "settings.json"
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        os.fchmod(file.fileno(), 0o600)
        json.dump(data, file, ensure_ascii=False)
    tmp.replace(path)


def proxy_enabled():
    return load_settings().get("proxy") is True


def save_proxy(enabled):
    save_settings(proxy=enabled)


def message_running(shared):
    task = shared.get("message_task")
    return task is not None and not task.done()


def stop_messages(shared):
    task = shared.pop("message_task", None)
    if task is not None and not task.done():
        task.cancel()
    number = shared.pop("message_bot", None)
    entries = shared.get("bots", {})
    targets = entries.values() if number == "auto" else [entries.get(number)]
    for entry in targets:
        if entry is None:
            continue
        path = entry["status"].with_name("control_request.json")
        try:
            if json.loads(path.read_text()).get("action") == "scheduled_chat":
                path.unlink(missing_ok=True)
        except (OSError, ValueError, AttributeError):
            pass


def message_options():
    data = load_settings()
    texts = data.get("message_texts", [])
    interval = data.get("message_interval", 30)
    if not isinstance(texts, list) or not all(isinstance(t, str) and t.strip() and not t.lstrip().startswith("/") and len(t.encode("utf-8")) <= 240 for t in texts):
        texts = []
    if type(interval) is not int or not 30 <= interval <= 86400:
        interval = 30
    return texts, interval


def auto_messages_enabled():
    return load_settings().get("message_auto") is True


def message_settings_keyboard():
    auto_label = "🟢 Автозапуск: ВКЛ" if auto_messages_enabled() else "⚪ Автозапуск: ВЫКЛ"
    return keyboard([
        [(auto_label, "settings:text_auto")],
        [("📝 Список текстов", "settings:text_list")],
        [("⏱ Интервал", "settings:text_interval")],
        [("⏹ Остановить автотекст", "settings:text_stop")],
        [("↩ Назад", "settings")],
    ])


async def show_message_settings(update, context, action):
    context.user_data.clear()
    if action in ("settings:text_stop", "settings:text_auto"):
        enabled = action == "settings:text_auto" and not auto_messages_enabled()
        if enabled and not os.environ.get("BOT_AUTOTEXT_TEST_ENDPOINT"):
            await show_screen(update, "Укажите разрешённый тестовый сервер в BOT_AUTOTEXT_TEST_ENDPOINT (IP:порт).",
                              reply_markup=message_settings_keyboard())
            return
        try:
            save_settings(message_auto=enabled)
        except OSError:
            await show_screen(update, "Не удалось сохранить настройки.", reply_markup=message_settings_keyboard())
            return
        if not enabled and (action == "settings:text_stop" or context.bot_data.get("message_bot") == "auto"):
            stop_messages(context.bot_data)
    texts, interval = message_options()
    if action == "settings:text_list":
        context.user_data["step"] = "message_texts"
        body = "Пришлите тексты одним сообщением, каждый с новой строки (до 20, до 240 байт каждый). «Очистить» удалит список. Только обычные сообщения, не команды."
    elif action == "settings:text_interval":
        context.user_data["step"] = "message_interval"
        body = "Введите интервал в секундах от 30 до 86400."
    else:
        active = context.bot_data.get("message_bot") if message_running(context.bot_data) else None
        active_text = "автоочередь" if active == "auto" else active if active is not None else "нет"
        auto = "ВКЛ" if auto_messages_enabled() else "ВЫКЛ"
        body = f"📝 Тексты для автосообщений\nИнтервал: {interval} сек.\nАвтозапуск: {auto}\nАктивный бот: {active_text}\n\n"
        body += ("\n".join(f"{i}. {t}" for i, t in enumerate(texts, 1))[:2500] if texts else "Список пуст.")
        body += ("\n\nАвтозапуск применяется к следующей авторегистрации на указанном тестовом сервере."
                 "\nОдин общий интервал для всех аккаунтов. Ручной запуск: Статус → нужный бот → Автотекст."
                 "\nТолько на сервере, где разрешены автоматические сообщения.")
    await show_screen(update, body, reply_markup=message_settings_keyboard())


async def receive_message_settings(update, context, value):
    step = context.user_data.get("step")
    if step == "message_texts":
        texts = [] if value.casefold() == "очистить" else list(dict.fromkeys(t.strip() for t in value.splitlines() if t.strip()))
        if len(texts) > 20 or any(t.startswith("/") or len(t.encode("utf-8")) > 240 for t in texts):
            await show_screen(update, "До 20 обычных текстов, каждый до 240 байт. Повторите.")
            return
        changes = {"message_texts": texts}
    else:
        if not re.fullmatch(r"[0-9]{2,5}", value) or not 30 <= int(value) <= 86400:
            await show_screen(update, "Введите от 30 до 86400 секунд.")
            return
        changes = {"message_interval": int(value)}
    try:
        save_settings(**changes)
    except OSError:
        await show_screen(update, "Не удалось сохранить настройки.")
        return
    stop_messages(context.bot_data)
    await show_message_settings(update, context, "settings:texts")


def autotext_ready(entry):
    if entry["process"].poll() is not None:
        return False
    state = read_state_info(entry)
    return state.get("state") == "authenticated" or world_evidence(state)


def queue_scheduled_message(entry, texts):
    path = entry["status"].with_name("control_request.json")
    if path.exists():
        return False
    job = {"action": "scheduled_chat", "value": secrets.choice(texts), "time": time.time()}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(job, ensure_ascii=False))
    tmp.replace(path)
    return True


async def periodic_messages(shared, entry, texts, interval):
    try:
        while entry["process"].poll() is None:
            await asyncio.sleep(interval)
            if not autotext_ready(entry):
                return
            queue_scheduled_message(entry, texts)
    except OSError:
        logging.getLogger(__name__).warning("Autotext stopped: request write failed")


async def periodic_auto_messages(shared, texts, interval, endpoint):
    """Рассылка одного цикла всем активным ботам на разрешённом сервере."""
    try:
        while True:
            await asyncio.sleep(interval)
            entries = shared.get("bots", {})
            launch = shared.get("launch_task")
            active = [entry for entry in entries.values()
                      if entry.get("endpoint") == endpoint
                      and entry["process"].poll() is None]
            if (launch is None or launch.done()) and not active:
                return
            for entry in active:
                if autotext_ready(entry):
                    queue_scheduled_message(entry, texts)
    except OSError:
        logging.getLogger(__name__).warning("Autotext stopped: request write failed")


async def toggle_messages(update, context, number):
    entry = selected_bot(context, [number])
    shared = context.bot_data
    if entry is None:
        await show_screen(update, "Бот не найден.", reply_markup=menu())
        return
    if message_running(shared):
        if shared.get("message_bot") == int(number):
            stop_messages(shared)
            message = "Автотекст остановлен."
        elif shared.get("message_bot") == "auto":
            message = "Работает автоочередь. Отключите её в настройках текстов для ручного запуска."
        else:
            message = "Автотекст уже работает на другом боте. Сначала остановите его."
    else:
        texts, interval = message_options()
        if not texts:
            message = "Сначала заполните список текстов в настройках."
        elif not autotext_ready(entry):
            message = "Нужен работающий бот с подтверждённым входом."
        else:
            shared["message_bot"] = int(number)
            shared["message_task"] = asyncio.create_task(
                periodic_auto_messages(shared, texts, interval, entry["endpoint"]))
            message = f"Автотекст включён для всех активных ботов этого сервера. Интервал {interval} сек."
    await show_screen(update, message, reply_markup=bot_keyboard(context, int(number), entry))


def normalize_proxy(value):
    if not value.lower().startswith("socks5://"):
        value = "socks5://" + value
    ip = IPv4Address(parse_proxy(value).host)
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        raise ValueError("Invalid public SOCKS5 address")
    return value


def proxy_address():
    value = load_settings().get("proxy_address")
    if not isinstance(value, str) or not value:
        return None
    try:
        return normalize_proxy(value)
    except ValueError:
        return None


def proxy_configured():
    return proxy_address() is not None


async def receive_proxy(update, context, value):
    try:
        await update.effective_message.delete()
    except TelegramError:
        pass
    try:
        address = None if value.casefold() == "очистить" else normalize_proxy(value)
    except ValueError:
        await update.effective_chat.send_message("Введите публичный IPv4 и порт SOCKS5 либо «Очистить».")
        return
    try:
        save_settings(proxy=False, proxy_address=address)
    except OSError:
        await update.effective_chat.send_message("Не удалось сохранить прокси.")
        return
    context.user_data.clear()
    await update.effective_chat.send_message(
        "Адрес сохранён. Включите прокси вручную в настройках." if address else "Адрес удалён. Прокси выключен.",
        reply_markup=keyboard([[("↩ Настройки", "settings")]]),
    )


async def show_settings(update, context, toggle=False, tutorial_toggle=False):
    context.user_data.clear()
    enabled = proxy_enabled()
    message = "⚙️ Настройки"
    tutorial = load_settings().get("tutorial") is True
    if tutorial_toggle:
        try:
            save_settings(tutorial=not tutorial)
            tutorial = not tutorial
        except OSError:
            message += "\nНе удалось сохранить настройки."
    if toggle:
        if not enabled and not proxy_configured():
            message += "\nСначала укажите доверенный SOCKS5-прокси в настройках."
        else:
            try:
                save_proxy(not enabled)
                enabled = not enabled
            except OSError:
                message += "\nНе удалось сохранить настройки."
    message += "\nПрокси: " + ("включён" if enabled else "выключен")
    if enabled and not proxy_configured():
        message += "\nАдрес прокси отсутствует или имеет неверный формат."
    message += "\nАдрес: " + ("сохранён" if proxy_configured() else "не задан")
    message += "\nДядя Слава (только Авто): " + ("включён — сюжет с маршрутами, звонками и заданиями" if tutorial else "выключен — пропуск обучения")
    message += "\nИзменение применяется к следующему запуску, текущие подключения не меняются."
    markup = keyboard([
        [("Прокси: " + ("🟢 ВКЛ" if enabled else "⚪ ВЫКЛ"), "settings:proxy")],
        [("✏️ Адрес прокси", "settings:proxy_address")],
        [("Сюжет Дяди Славы · " + ("🟢 ВКЛ" if tutorial else "⚪ ВЫКЛ"), "settings:tutorial")],
        [("📝 Тексты", "settings:texts")],
        [("↩ Назад", "menu")],
    ])
    await show_screen(update, message, reply_markup=markup)


def menu():
    return keyboard([
        [("👤 Существующий аккаунт", "mode:existing")],
        [("🤖 Авто", "mode:auto"), ("🧪 CBT-2", "mode:cbt2")],
        [("📝 Регистрация в JSON", "mode:register"), ("📄 accounts.json", "reg:file")],
        [("⬆️ Level UP", "mode:levelup"), ("🧪 Тесты", "tests")],
        [("📊 Статус", "status"), ("⏹ Остановить всех", "stop")],
        [("📈 Ресурсы хостинга", "resources"), ("⚙️ Настройки", "settings")],
    ])


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allowed(update) or update.effective_chat is None or update.effective_chat.type != "private":
        return
    context.user_data.clear()
    await show_screen(update, "🤖 Bbot · Киоск v4 · Сеть v3\n\nВыберите раздел:\n👤 Существующий аккаунт — вход\n🤖 Авто — новые аккаунты\n⬆️ Level UP — с сюжетом или без него\n📊 Статус — управление и обучение", reply_markup=menu())


async def begin_mode(update, context, mode):
    shared = context.bot_data
    if mode == "cbt2" and running(context) and cbt_group.active(shared, shared.get("batch")):
        context.user_data.clear()
        return await cbt_group_panel(update, context, shared["batch"])
    if running(context):
        await show_screen(update, "Сначала остановите запущенные RakBot.", reply_markup=menu())
        return
    context.user_data.clear()
    if mode == "register":
        context.user_data.update(step="reg_endpoint", mode="auto", register=True, accounts=[])
        await show_screen(update, "Введите IP:Port сервера (например, 80.66.82.51:5125):", reply_markup=keyboard([[("↩ Отмена", "menu")]]))
        return
    if mode == "cbt2":
        await show_screen(update, "🧪 ЗБТ-2 · Выберите режим\n\n"
                          "Группа онлайн остаётся в игре для ваших заданий. При регистрации бот выходит после сохранения аккаунта.",
                          reply_markup=keyboard([[("🎮 Группа онлайн", "cbt:group")],
                                                 [("📝 Регистрация", "cbt:register")], [("↩ Назад", "menu")]]))
        return
    if mode == "cbt_group":
        context.user_data.update(step="cbt_accounts")
        limit = min(max_bots(), cbt_group.MAX_ONLINE)
        await show_screen(update, f"🎮 Группа онлайн · до {limit} ботов\n\n"
                          "Пришлите сохранённые ники ЗБТ-2 по одному в строке, без паролей.\n"
                          "Боты войдут по очереди и останутся в игре вместе.",
                          reply_markup=keyboard([[("↩ Назад", "mode:cbt2")]]))
        return
    if mode == "cbt_register":
        context.user_data.update(step="count", mode="auto", cbt2=True, register=True, accounts=[])
        await show_screen(update, "🧪 CBT-2\n\nСервер фиксирован: 80.66.82.19:7030\nНики и пароли новых аккаунтов будут сохранены в accounts.json.\n\nСколько ботов запустить? (1–900)", reply_markup=keyboard([[ ("↩ Отмена", "menu")]]))
        return
    if mode == "levelup":
        context.user_data.update(step="lvl_endpoint", mode="levelup")
        await show_screen(update, "⬆️ Level UP\n\nДо 10 аккаунтов. Выберите сюжет Дяди Славы или обычный Level UP.\n\nШаг 1/3. Введите IP:порт сервера (например, 80.66.82.51:5125):", reply_markup=keyboard([[("↩ Отмена", "menu")]]))
        return
    if mode == "existing":
        context.user_data.update(step="ip", mode=mode, count=1, accounts=[])
        await show_screen(update, "Введите IP-адрес игрового сервера:", reply_markup=keyboard([[("↩ Отмена", "menu")]]))
        return
    context.user_data.update(step="count", mode=mode)
    limit = max_bots()
    await show_screen(update, 
        f"Введите количество аккаунтов числом от 1 до {limit} обычным сообщением:",
        reply_markup=keyboard([[("↩ Назад", "menu")]]),
    )


async def set_count(update, context, value):
    data = context.user_data
    limit = CBT2_MAX if data.get("cbt2") else max_bots()
    if data.get("step") != "count" or data.get("mode") != "auto":
        return
    if not value.isascii() or not value.isdecimal() or len(value) > len(str(limit)) or not 1 <= int(value) <= limit:
        await show_screen(update, f"Введите целое число от 1 до {limit}:")
        return
    data.update(count=int(value), accounts=[])
    if data.get("cbt2"):
        data.update(ip=cbt_group.HOST, port=cbt_group.PORT)
        used = set()
        for _ in range(data["count"]):
            nick = rakbot.random_nick(data["ip"], data["port"], used)
            used.add(nick.casefold())
            data["accounts"].append((nick, None))
        await launch_accounts(update, context)
        return
    data["step"] = "ip"
    await show_screen(update, "Введите IP-адрес игрового сервера (например, 80.66.82.51):", reply_markup=keyboard([[ ("↩ Назад", "menu")]]))


async def receive_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allowed(update) or update.effective_chat is None or update.effective_chat.type != "private":
        return
    value = update.message.text.strip()
    data = context.user_data

    if data.get("step") in ("cbt_accounts", "cbt_walk"):
        await cbt_group_input(update, context, value)
    elif data.get("step") == "proxy_address":
        await receive_proxy(update, context, value)
    elif data.get("step") in ("message_texts", "message_interval"):
        await receive_message_settings(update, context, value)
    elif data.get("step") == "control_input":
        await receive_control(update, context, value)
    elif data.get("step") == "lvl_endpoint":
        await receive_levelup_endpoint(update, context, value)
    elif data.get("step") == "lvl_accounts":
        await receive_levelup_accounts(update, context)
    elif data.get("step") == "reg_endpoint":
        await receive_reg_endpoint(update, context, value)
    elif data.get("step") == "reg_count":
        await receive_reg_count(update, context, value)
    elif data.get("step") == "count":
        await set_count(update, context, value)
    elif data.get("step") == "ip":
        try:
            ip = IPv4Address(value)
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                raise AddressValueError()
        except AddressValueError:
            await show_screen(update, "Введите корректный публичный IPv4-адрес:")
            return
        data["ip"] = str(ip)
        data["step"] = "port"
        await show_screen(update, "Введите порт игрового сервера (например, 5125):")
    elif data.get("step") == "port":
        if not value.isascii() or not value.isdecimal() or len(value) > 5 or not 1 <= int(value) <= 65535:
            await show_screen(update, "Порт должен быть целым числом от 1 до 65535. Попробуйте ещё раз:")
            return
        data["port"] = int(value)
        if data["mode"] == "auto":
            used = set()
            for _ in range(data["count"]):
                nick = rakbot.random_nick(data["ip"], data["port"], used)
                used.add(nick.casefold())
                data["accounts"].append((nick, None))
            await launch_accounts(update, context)
        else:
            data["step"] = "nick"
            await show_screen(update, "Введите ник аккаунта (Name_Surname):")
    elif data.get("step") == "nick":
        if len(value) > 20 or not re.fullmatch(r"[A-Za-z]+_[A-Za-z]+", value):
            await show_screen(update, "Введите ник в формате Name_Surname, до 20 символов:")
            return
        if value.casefold() in {nick.casefold() for nick, _ in data["accounts"]}:
            await show_screen(update, "Этот ник уже выбран. Введите другой ник:")
            return
        data["pending_nick"] = value
        data["step"] = "password"
        rows = [[("↩ Отмена", "menu")]]
        if rakbot.profile_path(data["ip"], data["port"], value).is_file():
            rows.insert(0, [("Использовать сохранённый пароль", "saved")])
        await show_screen(update, "Введите пароль аккаунта. Сообщение будет удалено по возможности, но Telegram не является защищённым хранилищем паролей.", reply_markup=keyboard(rows))
    elif data.get("step") == "password":
        password = update.effective_message.text
        try:
            await update.effective_message.delete()
        except TelegramError:
            pass
        if not password or len(password) > 128:
            await update.effective_chat.send_message("Введите непустой пароль длиной не более 128 символов:")
            return
        await accept_password(update, context, password)
    else:
        await show_screen(update, "Выберите действие:", reply_markup=menu())


REG_MAX = 3000


async def receive_reg_endpoint(update, context, value):
    data = context.user_data
    host, _, port = value.partition(":")
    try:
        ip = IPv4Address(host.strip())
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise AddressValueError()
        if not port.isascii() or not port.isdecimal() or len(port) > 5 or not 1 <= int(port) <= 65535:
            raise ValueError()
    except (AddressValueError, ValueError):
        await show_screen(update, "Формат: публичный IPv4:порт, например 80.66.82.51:5125. Попробуйте ещё раз:")
        return
    data.update(ip=str(ip), port=int(port), step="reg_count")
    await show_screen(update, f"Сколько создать аккаунтов? (1–{REG_MAX})", reply_markup=keyboard([[("↩ Отмена", "menu")]]))


async def receive_reg_count(update, context, value):
    data = context.user_data
    if not value.isascii() or not value.isdecimal() or len(value) > len(str(REG_MAX)) or not 1 <= int(value) <= REG_MAX:
        await show_screen(update, f"Введите целое число от 1 до {REG_MAX}:")
        return
    data["count"] = int(value)
    used = set()
    for _ in range(data["count"]):
        nick = rakbot.random_nick(data["ip"], data["port"], used)
        used.add(nick.casefold())
        data["accounts"].append((nick, None))
    await launch_accounts(update, context)


async def accept_password(update, context, password):
    data = context.user_data
    data["accounts"].append((data.pop("pending_nick"), password))
    await launch_accounts(update, context)


async def launch_accounts(update, context):
    data = context.user_data
    register = data.get("register") is True
    group = data.get("cbt2") is True and not register
    count_limit = CBT2_MAX if data.get("cbt2") else (REG_MAX if register else max_bots())
    if group:
        count_limit = min(max_bots(), cbt_group.MAX_ONLINE)
        if data["mode"] != "existing" or data["count"] != len(data["accounts"]):
            data.clear()
            return await show_screen(update, "Некорректная группа.", reply_markup=menu())
    if running(context) or not 1 <= data["count"] <= count_limit:
        data.clear()
        await show_screen(update, "Запуск недоступен. Проверьте лимит и остановите текущие процессы.", reply_markup=menu())
        return
    cbt2 = data.get("cbt2") is True
    use_proxy = proxy_enabled() and not cbt2
    proxy = proxy_address() if use_proxy else None
    if use_proxy and not proxy:
        data.clear()
        await show_screen(update, "Прокси включён, но адрес не задан корректно. Проверьте настройки.", reply_markup=menu())
        return
    entries = bots(context)
    stop_messages(context.bot_data)
    entries.clear()
    context.bot_data["batch"] = secrets.token_hex(4)
    accounts = data.pop("accounts")
    count, ip, port, mode = data["count"], data["ip"], data["port"], data["mode"]
    tutorial = mode == "auto" and not register and load_settings().get("tutorial") is True
    data.clear()
    shared = context.bot_data
    shared.update(batch_total=count, batch_attempted=0, stop_launch=False,
                  cbt_group=shared["batch"] if group else None)
    shared["reg"] = ({"ip": ip, "port": port, "total": count, "created": 0, "with_id": 0, "failed": 0, "current": "—",
                      "started": time.strftime("%d.%m.%Y %H:%M:%S")} if register else None)
    if group:
        shared.update(cbt_errors={}, cbt_registry_count=registry.count())
        await cbt_group_panel(update, context, shared["batch"], "Запуск начат. Нажмите «Обновить» после входа.")
    else:
        await show_screen(update, "🚀 Запуск начат. Следите за отдельным сообщением очереди или откройте статус.", reply_markup=menu())
    progress = await update.effective_chat.send_message(
        "📝 Регистрация\n\nПодготовка запуска\n\n" + reg_summary(shared["reg"]) if register else
        "📡 Статус подключений\n\nПодготовка запуска\n\n" +
        (cbt_group.summary(shared, read_status) if group else batch_summary(shared)),
        reply_markup=keyboard([[("⏹ Стоп регистрации", "reg:stop")]]) if register else None,
    )
    shared["launch_task"] = asyncio.create_task(
        run_batch(shared, accounts, ip, port, mode, progress, proxy, tutorial, cbt2)
    )
    endpoint = os.environ.get("BOT_AUTOTEXT_TEST_ENDPOINT")
    texts, interval = message_options()
    if not group and auto_messages_enabled() and texts and endpoint == f"{ip}:{port}":
        shared["message_bot"] = "auto"
        shared["message_task"] = asyncio.create_task(periodic_auto_messages(shared, texts, interval, endpoint))


async def record_registration(shared, entry, reg, nick, password, ip, port, publish):
    """Дождаться, пока бот сам выполнит /mm → «Статистика» и получит «№ аккаунта»,
    записать аккаунт в JSON и отключить клиента."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 120
    details = {}
    while True:
        details = read_status(entry)
        if details.get("mm_account_id") is not None or details.get("mm_stage") in ("done", "failed") \
                or entry["process"].poll() is not None or loop.time() >= deadline \
                or shared["stop_launch"]:
            break
        await publish(f"Ждём № аккаунта для {nick} (/mm → Статистика, попытка {details.get('mm_attempts') or 0})")
        await asyncio.sleep(1)
    account_id = details.get("mm_account_id")
    mm_line = details.get("mm_line")
    source = "mm-статистика" if account_id is not None else None
    player_id = (details.get("character") or {}).get("id")
    if password is None:
        try:
            password = json.loads(rakbot.profile_path(ip, port, nick).read_text())["password"]
        except (OSError, ValueError, KeyError):
            return False
    registry.add(nick, password, account_id, ip, port, read_state(entry),
                 time.strftime("%d.%m.%Y %H:%M:%S"), mm_line, source, player_id,
                 details.get("mm_trace") or details.get("events"))
    reg["created"] += 1
    if account_id is not None:
        reg["with_id"] += 1
    await stop_process(entry)
    return True


def reg_summary(reg):
    return (
        f"Сервер: {reg['ip']}:{reg['port']}\n"
        f"Создано аккаунтов: {reg['created']}/{reg['total']}\n"
        f"С № аккаунта: {reg['with_id']}\n"
        f"Не удалось: {reg['failed']}\n"
        f"Сейчас регистрируется: {reg['current']}\n"
        f"Записей в JSON: {registry.count()}\n"
        f"Начало: {reg['started']}"
    )


async def run_batch(shared, accounts, ip, port, mode, progress, proxy=None, tutorial=False, cbt2=False):
    entries = shared["bots"]
    previous = progress.text
    group = cbt_group.active(shared, shared.get("batch"))
    if group and (not cbt2 or mode != "existing" or shared.get("reg") or proxy or tutorial
                  or len(accounts) > min(max_bots(), cbt_group.MAX_ONLINE)):
        raise ValueError("Некорректный режим группы ЗБТ-2")

    if group:
        shared.setdefault("cbt_errors", {})
        shared.setdefault("batch_total", len(accounts))

    async def publish(header="Поочерёдный запуск", final=False):
        nonlocal previous
        reg = shared.get("reg")
        prefix = "🧪 CBT-2\n\n" if cbt2 else ""
        if group:
            text = prefix + header + "\n\n" + cbt_group.summary(shared, read_status)
        elif reg:
            text = prefix + "📝 Регистрация\n\n" + header + "\n\n" + reg_summary(reg)
        else:
            text = prefix + "📡 Статус подключений\n\n" + header + "\n\n" + batch_summary(shared)
        if text != previous:
            try:
                markup = keyboard([[("⏹ Стоп регистрации", "reg:stop")]]) if shared.get("reg") and not final else None
                if group and final and not shared["stop_launch"]:
                    markup = keyboard([[("🎮 Задачи группы", f"cg:{shared['batch']}:view"),
                                        ("⏹ Отключить", f"cg:{shared['batch']}:stop")]])
                await progress.edit_text(text, reply_markup=markup)
                previous = text
            except TelegramError:
                pass

    try:
        for number, (nick, password) in enumerate(accounts, 1):
            if shared["stop_launch"]:
                break
            snapshot = resource_snapshot(shared)
            if snapshot is not None and snapshot[-1] == 0:
                await publish("Очередь остановлена: недостаточно свободной RAM с учётом резерва", final=True)
                return
            connecting = f"Подключение бота #{number} из {len(accounts)}" + (" через SOCKS5" if proxy else "")
            await publish(connecting)
            if shared["stop_launch"]:
                break
            shared["batch_attempted"] = number
            reg = shared.get("reg")
            saved = False
            entered = False
            if reg:
                reg["current"] = nick
                await publish(f"Регистрация #{number} из {len(accounts)}")
            try:
                process, status = await asyncio.to_thread(rakbot.launch, ip, port, nick, mode, password, proxy, tutorial, bool(reg), False, cbt2)
            except Exception as exc:
                logging.getLogger(__name__).error("RakBot launch failed: %s", type(exc).__name__)
                if proxy:
                    if reg:
                        reg["failed"] += 1
                    await publish(f"Очередь остановлена. Не удалось запустить процесс бота #{number} "
                                  f"({type(exc).__name__})", final=True)
                    return
                if group:
                    shared["cbt_errors"][number] = "не удалось запустить процесс"
            else:
                entry = {"process": process, "status": status, "nick": nick,
                         "endpoint": f"{ip}:{port}", "proxy": bool(proxy), "tutorial_enabled": tutorial,
                         "cbt_group": group}
                entries[number] = entry
                timeout = cbt_group.LOGIN_TIMEOUT if group else (90 if proxy else 60)
                deadline = asyncio.get_running_loop().time() + timeout
                while not shared["stop_launch"] and process.poll() is None:
                    state = read_state(entry)
                    details = read_status(entry)
                    if details.get("server_queue"):
                        if not group:
                            deadline = asyncio.get_running_loop().time() + 600
                        await publish(f"Бот #{number} ожидает очередь сервера")
                    else:
                        await publish(connecting)
                    if shared["stop_launch"]:
                        break
                    entered = (cbt_group.login_confirmed(dict(details, state=state)) if group
                               else state in ("authenticated", "submitted"))
                    if entered:
                        if reg:
                            saved = await record_registration(shared, entry, reg, nick, password, ip, port, publish)
                        break
                    if state in ("timeout", "closed", "error", "registration_required", "nickname_taken",
                                 "connection_failed", "disconnected", "stopped", "handshake_timeout",
                                 "connection_rejected", "transport_error", "server_timeout"):
                        await stop_process(entry)
                        break
                    if asyncio.get_running_loop().time() >= deadline:
                        entry["launch_timeout"] = True
                        await stop_process(entry)
                        break
                    await asyncio.sleep(1)
                if group and not shared["stop_launch"]:
                    if entered:
                        await publish(f"Бот #{number} вошёл. Соединение оставлено активным.")
                    else:
                        shared["cbt_errors"][number] = (
                            f"вход не подтверждён за {cbt_group.LOGIN_TIMEOUT} с"
                            if entry.get("launch_timeout") else "подключение завершилось до входа")
            if reg and not saved and not shared["stop_launch"]:
                reg["failed"] += 1
            if proxy and not shared["stop_launch"] and not entered:
                # A failed worker can exit between polls. Read its final snapshot too.
                details = read_status(entry)
                failure = details.get("failure") or {}
                reason = None
                if failure.get("code") in ("transport_error", "handshake_timeout", "connection_failed", "error"):
                    reason = f"{failure.get('stage')} — {failure.get('reason')}"
                elif entry.get("launch_timeout"):
                    reason = "Время ожидания входа истекло"
                elif not details or details.get("state") == "connecting":
                    reason = "Процесс завершился до получения ответа сервера"
                if reason:
                    await publish(f"Очередь остановлена. Бот #{number} · SOCKS5\n{reason}", final=True)
                    return
            if not shared["stop_launch"] and number < len(accounts):
                deadline = asyncio.get_running_loop().time() + 10
                while not shared["stop_launch"]:
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        break
                    await publish(f"Следующий бот #{number + 1} через {math.ceil(remaining)} сек.")
                    await asyncio.sleep(min(1, max(0, deadline - asyncio.get_running_loop().time())))
        await publish("Запуск остановлен" if shared["stop_launch"] else "Очередь запуска завершена", final=True)
    except Exception as exc:
        logging.getLogger(__name__).error("Batch launch failed: %s", type(exc).__name__)
        await publish("Ошибка очереди запуска", final=True)
    finally:
        accounts.clear()


# ---------------------------------------------------------------- Level UP

LEVELUP_MAX = 10
LEVELUP_ONLINE = ("authenticated", "submitted")
LEVELUP_FAILED = ("timeout", "closed", "error", "registration_required", "nickname_taken",
                  "connection_failed", "disconnected", "stopped", "handshake_timeout",
                  "connection_rejected", "transport_error", "server_timeout")
LEVELUP_DELAYS = (15, 30, 60, 120, 300)   # пауза перед переподключением, с
LEVELUP_FIRST_LOGIN_TRIES = 5             # сколько раз пробуем войти, если ни разу не удалось
LEVELUP_STAGGER = 10                      # пауза между запусками ботов, с
LEVELUP_BOARD_EVERY = 5                   # как часто обновлять общую «доску», с


def parse_endpoint(value):
    host, _, port = value.partition(":")
    try:
        ip = IPv4Address(host.strip())
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise AddressValueError()
        if not port.isascii() or not port.isdecimal() or len(port) > 5 or not 1 <= int(port) <= 65535:
            raise ValueError()
    except (AddressValueError, ValueError):
        return None
    return str(ip), int(port)


SLAVA_CASE_EVENTS = ("story_case_menu", "story_case_result", "story_reward_list")


def slava_diagnostics(current):
    """Keep the test report small and omit account, chat, raw UI and transport logs."""
    data = {k: current[k] for k in ("state", "in_world", "tutorial_task", "last_tutorial_task", "tutorial", "frozen",
                                    "checkpoint", "race_checkpoint") if k in current}
    gift = current.get("tutorial_gift")
    work = current.get("tutorial_work")
    if isinstance(work, dict) and work:
        counts = ("recommended_octane", "fuel_liters", "fuel_cost", "mine_start", "mine_target",
                  "mine_scale", "ore_delivered_kg", "shift_ore_kg", "shift_rubles")
        flags = ("fuel_next_task", "fuel_canister_requested", "canister_next_task", "shop_repair_requested",
                 "repair_next_task", "mine_job_requested", "mine_end_requested", "ore_task_seen")
        data["tutorial_work"] = {k: work[k] for k in counts
                                 if type(work.get(k)) is int and 0 <= work[k] < 10**8}
        data["tutorial_work"].update({k: True for k in flags if work.get(k) is True})
    if isinstance(gift, dict) and gift.get("stage") in ("prompt", "menu", "preview", "notified"):
        data["tutorial_gift"] = {"stage": gift["stage"]}
        if gift["stage"] == "notified":
            for field in ("rubles", "xp", "level"):
                if type(gift.get(field)) is int and 0 <= gift[field] < 10**10:
                    data["tutorial_gift"][field] = gift[field]
    failure = current.get("failure")
    if isinstance(failure, dict) and failure.get("code") in LEVELUP_FAILED + ("server_loading",):
        data["failure"] = {"code": failure["code"]}
        stage = failure.get("stage")
        if isinstance(stage, str) and re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,63}", stage):
            data["failure"]["stage"] = stage
    character = current.get("character")
    if isinstance(character, dict):
        data["character"] = {k: character[k] for k in ("position", "target", "sync", "interior")
                             if k in character}
    if current.get("test_timeline"):
        fields = ("unix_ms", "event", "state", "vehicle_id", "dispatched", "error", "sent",
                  "markers", "vehicles", "candidates", "count", "path", "index")
        story = [row for row in current["test_timeline"] if isinstance(row, dict)
                 and str(row.get("event", "")).startswith(("car_", "shop_", "styling_", "route_", "story_"))]
        data["case_events"] = sorted({row["event"] for row in story if row["event"] in SLAVA_CASE_EVENTS})
        data["test_timeline"] = [{k: row[k] for k in fields if k in row} for row in story[-12:]]
    return data


async def run_slava_test(shared, chat, ip, port, nick):
    snapshots = []
    last_task = last_stage = None
    entered_world = False
    last_failure = None
    observed = set()
    gift = {}
    work = {}
    result = "timeout"
    entry = None
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def capture():
        nonlocal last_task, last_stage, entered_world, last_failure, gift
        if entry is not None:
            current = slava_diagnostics(read_status(entry) or {})
            if current.get("in_world") is True:
                entered_world = True
                last_failure = None
            if current.get("failure"):
                last_failure = current["failure"]
            observed.update(current.get("case_events", ()))
            if current.get("tutorial_work"):
                work.clear()
                work.update(current["tutorial_work"])
            if current.get("tutorial_gift"):
                gift = current["tutorial_gift"]
            task = current.get("tutorial_task") or current.get("last_tutorial_task")
            if task:
                last_task = task
            if (last_task and current.get("tutorial") not in (None, "waiting_quest")):
                last_stage = current["tutorial"]
            if current and (not snapshots or snapshots[-1]["status"] != current):
                snapshots.append({"utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                  "status": current})
                if len(snapshots) > 180:
                    del snapshots[20]
            return current
        return {}

    try:
        snapshot = resource_snapshot(shared)
        if snapshot is not None and snapshot[-1] == 0:
            result = "insufficient_memory"
        elif shared["stop_launch"]:
            result = "cancelled"
        else:
            shared["batch_attempted"] = 1
            process, status = await asyncio.to_thread(rakbot.launch, ip, port, nick, "auto", None, None, True, tutorial_test=True)
            entry = {"process": process, "status": status, "nick": nick,
                     "endpoint": f"{ip}:{port}", "proxy": False,
                     "mode": "auto", "tutorial_enabled": True}
            shared["bots"][1] = entry
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 1200
            last_progress_at = loop.time()
            previous_progress = None
            while True:
                details = capture()
                if shared["stop_launch"]:
                    result = "cancelled"
                    break
                if process.poll() is not None:
                    result = "process_exited"
                    break
                stage = details.get("tutorial")
                if stage in ("walk_failed", "interaction_failed", "parking_interaction_failed",
                             "engine_start_failed", "shop_drive_failed", "shop_entry_failed", "shop_call_failed",
                             "shop_med_failed", "styling_failed", "route_failed", "foot_failed", "car_entry_failed",
                             "car_walk_failed", "car_hint_failed", "story_call_failed", "story_hint_failed",
                             "route_transfer_timeout"):
                    result = stage
                    break
                if (details.get("tutorial_gift", {}).get("stage") == "notified"
                        and {"rubles", "xp", "level"} <= gift.keys()):
                    result = "gift_notifications_seen"
                    break
                character = details.get("character") or {}
                position = character.get("position")
                rounded = tuple(round(v, 1) for v in position) if isinstance(position, (list, tuple)) and len(position) == 3 and all(type(v) in (int, float) and math.isfinite(v) for v in position) else None
                progress = (details.get("state"), details.get("tutorial_task"), stage,
                            rounded, character.get("sync"), character.get("interior"), details.get("tutorial_gift"))
                now = loop.time()
                if progress != previous_progress:
                    previous_progress = progress
                    last_progress_at = now
                if now >= deadline:
                    break
                idle_limit = 75 if details.get("tutorial_task") else 120
                if now - last_progress_at >= idle_limit:
                    result = (stage or "waiting_quest") + "_timeout"
                    break
                await asyncio.sleep(1)
    except Exception as exc:
        result = "error:" + type(exc).__name__
    finally:
        if entry is not None:
            capture()
            try:
                await stop_process(entry)
            except Exception as exc:
                result += ":stop_error:" + type(exc).__name__
            capture()
        if result == "process_exited":
            if last_failure:
                result = last_failure["code"]
            elif snapshots and snapshots[-1]["status"].get("state") in LEVELUP_FAILED:
                result = snapshots[-1]["status"]["state"]
        report = {"test": "slava", "last_task": last_task, "last_stage": last_stage,
                  "entered_world": entered_world, "failure": last_failure,
                  "case_menu_seen": "story_case_menu" in observed,
                  "case_result_seen": "story_case_result" in observed,
                  "reward_list_seen": "story_reward_list" in observed,
                  "tutorial_gift": gift,
                  "tutorial_work": work,
                  "reward_verified": False,
                  "started_at": started, "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                  "result": result, "snapshots": snapshots}
        document = io.BytesIO(json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8"))
        stage = (last_failure or {}).get("stage") or last_stage or "нет данных"
        world = "подтверждён" if entered_world else "не подтверждён"
        reward = "Начисление награды не подтверждено."
        if gift.get("stage") == "notified":
            notices = [f"{gift[key]} {label}" for key, label in
                       (("rubles", "руб."), ("level", "ур."), ("xp", "ед. опыта")) if key in gift]
            reward = "Сервер сообщил о выдаче в «Добычу»."
            if notices:
                reward += " Последующие уведомления — " + ", ".join(notices) + "."
            reward += " Изменение инвентаря не проверено."
        receipts = []
        if "fuel_liters" in work and "fuel_cost" in work:
            receipts.append(f"АЗС — {work['fuel_liters']} л за {work['fuel_cost']} руб.")
        if "ore_delivered_kg" in work:
            receipts.append(f"На ленту сдано {work['ore_delivered_kg']} кг")
        if "shift_rubles" in work:
            receipts.append(f"По сообщению о смене заработано {work['shift_rubles']} руб.")
        summary = "".join(line + "\n" for line in receipts)
        caption = (f"Тест Дяди Славы · {result}\nВход в мир {world}\n"
                   f"Задание — {str(last_task or 'не получено')[:240]}\n"
                   f"Этап — {stage}\n{summary}{reward}")
        await chat.send_document(document=document, filename="slava_test.json", caption=caption)


async def begin_slava_test(update, context):
    if running(context):
        await show_screen(update, "Сначала остановите запущенные RakBot.", reply_markup=menu())
        return
    endpoint = os.environ.get("BOT_TUTORIAL_TEST_ENDPOINT", "").strip()
    address = parse_endpoint(endpoint)
    if not address or endpoint != f"{address[0]}:{address[1]}":
        await show_screen(update, "Для разрешённого теста задайте BOT_TUTORIAL_TEST_ENDPOINT в формате IP:порт "
                          "в переменных хостинга.", reply_markup=menu())
        return
    ip, port = address
    context.user_data.clear()
    shared = context.bot_data
    stop_messages(shared)
    bots(context).clear()
    shared.update(batch=secrets.token_hex(4), batch_total=1, batch_attempted=0, stop_launch=False, reg=None, cbt_group=None)
    nick = rakbot.random_nick(ip, port, set())
    shared["launch_task"] = asyncio.create_task(run_slava_test(shared, update.effective_chat, ip, port, nick))
    await show_screen(update, f"Тест запущен: {ip}:{port}, один новый аккаунт, без прокси и автосообщений. "
                      "После остановки пришлю последнее задание, этап и slava_test.json.", reply_markup=menu())


def parse_levelup_accounts(text, limit, default_story=False):
    """Строки «Nick_Surname пароль [| сюжет / без сюжета]». Возвращает (список, ошибка)."""
    accounts, seen = [], set()
    for number, line in enumerate((ln.strip() for ln in text.splitlines()), 1):
        if not line:
            continue
        nick, _, password = line.partition(" ")
        password = password.strip()
        story = bool(default_story)
        match = re.search(r"\s+\|\s*(сюжет|без сюжета)\s*$", password, re.IGNORECASE)
        if match:
            story = match.group(1).casefold() == "сюжет"
            password = password[:match.start()].strip()
        if len(nick) > 20 or not re.fullmatch(r"[A-Za-z]+_[A-Za-z]+", nick):
            return None, f"Строка {number}: ник должен быть в формате Nick_Surname (латиница, до 20 символов)."
        if not password or len(password) > 128:
            return None, f"Строка {number}: после ника укажите пароль (до 128 символов) или «-», если аккаунта нет."
        if nick.casefold() in seen:
            return None, f"Строка {number}: ник {nick} указан дважды."
        seen.add(nick.casefold())
        accounts.append((nick, None if password == "-" else password, story))
    if not accounts:
        return None, "Не нашёл ни одного аккаунта."
    if len(accounts) > limit:
        return None, f"Можно не более {limit} аккаунтов за раз, а прислано {len(accounts)}."
    return accounts, None


async def receive_levelup_endpoint(update, context, value):
    endpoint = parse_endpoint(value)
    if endpoint is None:
        await show_screen(update, "Формат: публичный IPv4:порт, например 80.66.82.51:5125. Попробуйте ещё раз:")
        return
    context.user_data.update(ip=endpoint[0], port=endpoint[1], step="lvl_story")
    await show_screen(update, "Шаг 2/3. Нужен ли сюжет Дяди Славы? Выбор можно переопределить для каждого аккаунта.",
        reply_markup=keyboard([[("📚 С сюжетом", "lvl:story:on"), ("Без сюжета", "lvl:story:off")],
                               [("↩ Отмена", "menu")]]))


async def choose_levelup_story(update, context, enabled):
    if context.user_data.get("step") != "lvl_story":
        return
    limit = min(LEVELUP_MAX, max_bots())
    context.user_data.update(step="lvl_accounts", lvl_story=enabled)
    await show_screen(update,
        f"Шаг 3/3. Отправьте до {limit} аккаунтов одним сообщением, по одному в строке:\n\n"
        "Nick_Surname пароль | сюжет\nNick_Surname - | без сюжета\n\n"
        "Суффикс необязателен: без него применяется выбранный режим.\n"
        "С сюжетом доступны ЛОГ и анализ RPC. Без сюжета бот не идёт к Дяде Славе.\n"
        "«-» вместо пароля — аккаунта ещё нет, бот зарегистрирует его со случайным паролем.\n"
        "Сообщение с паролями будет удалено, но Telegram не является защищённым хранилищем паролей.",
        reply_markup=keyboard([[("↩ Отмена", "menu")]]))


async def receive_levelup_accounts(update, context):
    text = update.effective_message.text
    try:
        await update.effective_message.delete()
    except TelegramError:
        pass
    accounts, error = parse_levelup_accounts(text, min(LEVELUP_MAX, max_bots()), context.user_data.get("lvl_story", False))
    if error:
        await update.effective_chat.send_message(error + "\nОтправьте список ещё раз:")
        return
    await start_levelup(update, context, accounts)


def levelup_halted(shared, info):
    return shared["stop_launch"] or info.get("stop", False)


async def levelup_pause(shared, info, seconds):
    end = asyncio.get_running_loop().time() + seconds
    while not levelup_halted(shared, info) and asyncio.get_running_loop().time() < end:
        await asyncio.sleep(1)


def stat_level(details):
    fields = ((details.get("stats") or {}).get("fields")) or {}
    for key, value in fields.items():
        if "уровень" in key.casefold() or "level" in key.casefold():
            return value
    return None


async def start_levelup(update, context, accounts):
    data = context.user_data
    ip, port = data["ip"], data["port"]
    if running(context):
        data.clear()
        await update.effective_chat.send_message("Сначала остановите запущенные RakBot.", reply_markup=menu())
        return
    use_proxy = proxy_enabled()
    proxy = proxy_address() if use_proxy else None
    if use_proxy and not proxy:
        data.clear()
        await update.effective_chat.send_message("Прокси включён, но адрес не задан корректно. Проверьте настройки.", reply_markup=menu())
        return
    data.clear()
    shared = context.bot_data
    bots(context).clear()
    stop_messages(shared)
    shared["batch"] = secrets.token_hex(4)
    count = len(accounts)
    shared.update(batch_total=count, batch_attempted=count, stop_launch=False, reg=None)
    infos = {number: {"nick": nick, "restarts": 0, "started": time.time(), "online": False,
                      "event": "ожидает запуска", "stop": False, "fatal": False, "story": story}
             for number, (nick, _, story) in enumerate(accounts, 1)}
    shared["levelup"] = {"batch": shared["batch"], "ip": ip, "port": port, "infos": infos, "accounts": [nick for nick, _, _ in accounts]}
    rows = [[("📊 Статус ботов", "status"), ("📄 account.json", "lvl:file")]]
    if story_infos(shared):
        rows.append([("📋 ЛОГ", f"lvl:log:{shared['batch']}:open")])
    rows.append([("⏹ Остановить всех", "stop")])
    markup = keyboard(rows)
    progress = await update.effective_chat.send_message(
        f"⬆️ Level UP: запуск {count} бот(ов) на {ip}:{port}\n"
        f"Боты стартуют по очереди с паузой {LEVELUP_STAGGER} сек.", reply_markup=markup)
    shared["launch_task"] = asyncio.create_task(
        run_levelup_group(shared, update.effective_chat, progress, markup, ip, port, accounts, proxy, infos))
    endpoint = os.environ.get("BOT_AUTOTEXT_TEST_ENDPOINT")
    texts, interval = message_options()
    if auto_messages_enabled() and texts and endpoint == f"{ip}:{port}":
        shared["message_bot"] = "auto"
        shared["message_task"] = asyncio.create_task(
            periodic_auto_messages(shared, texts, interval, endpoint))


def levelup_board(shared, infos, ip, port):
    lines = ["⬆️ Level UP", f"Сервер: {ip}:{port}", ""]
    now = time.time()
    for number, info in infos.items():
        entry = shared["bots"].get(number)
        details = read_status(entry) if entry is not None and entry["process"].poll() is None else {}
        walker = details.get("levelup") or {}
        if info["fatal"]:
            icon, text = "🔴", info["event"]
        elif info.get("stop"):
            icon, text = "⏹", "остановлен"
        elif info.get("server_queue"):
            icon, text = "🟡", "ожидает в очереди сервера"
        elif info["online"]:
            icon = "🟢"
            if walker.get("walking"):
                nxt = "идёт"
            elif walker.get("next_walk_in") is not None:
                nxt = f"след. через {walker['next_walk_in'] // 60}м{walker['next_walk_in'] % 60:02d}с"
            else:
                nxt = "ждёт мир"
            level = stat_level(details)
            if info.get("story"):
                task = details.get("tutorial_task") or details.get("last_tutorial_task")
                text = "сюжет: " + str(task or "ожидает начало")[:100]
                text += " [" + str(details.get("story_action_status") or details.get("tutorial") or "ожидание")[:80] + "]"
            else:
                text = f"прогулок {walker.get('walks', 0)}, {nxt}" + (f", ур. {level}" if level else "")
        else:
            icon, text = "🟡", info["event"]
        extra = f" ↻{info['restarts']}" if info["restarts"] else ""
        lines.append(f"{icon} #{number} {info['nick']} — {text}{extra}")
    online = sum(1 for i in infos.values() if i["online"])
    lines.extend(["", f"В игре: {online}/{len(infos)}", "Обновлено: " + time.strftime("%H:%M:%S", time.localtime(now))])
    return "\n".join(lines)


async def run_levelup_group(shared, chat, progress, markup, ip, port, accounts, proxy, infos):
    previous = progress.text

    async def publish():
        nonlocal previous
        text = levelup_board(shared, infos, ip, port)
        body = text.rsplit("\nОбновлено:", 1)[0]
        if body != previous.rsplit("\nОбновлено:", 1)[0]:
            try:
                await progress.edit_text(text, reply_markup=markup)
                previous = text
            except TelegramError:
                pass

    async def board():
        while True:
            await asyncio.sleep(LEVELUP_BOARD_EVERY)
            await publish()

    async def one(number, nick, password):
        await levelup_pause(shared, infos[number], LEVELUP_STAGGER * (number - 1))
        if not levelup_halted(shared, infos[number]):
            await run_levelup(shared, chat, number, ip, port, nick, password, proxy, infos[number])

    board_task = asyncio.create_task(board())
    try:
        await asyncio.gather(*(one(n, nick, pw) for n, (nick, pw, _) in enumerate(accounts, 1)))
    finally:
        board_task.cancel()
        await publish()


def levelup_summary(entry, details):
    info = entry.get("levelup_info") or {}
    walker = details.get("levelup") or {}
    lines = ["⬆️ Level UP"]
    if info.get("story"):
        lines.append("Режим: сюжет Дяди Славы (без автопрогулок и переподключения)")
        lines.extend(tutorial_summary(details, True).splitlines())
        return "\n".join(lines)
    if walker.get("walking"):
        lines.append("Сейчас: 🚶 идёт (2 сек.)")
    elif walker.get("next_walk_in") is not None:
        left = walker["next_walk_in"]
        lines.append(f"Следующая прогулка через: {left // 60} мин {left % 60} сек")
    else:
        lines.append("Следующая прогулка: после входа в игру")
    lines.append(f"Прогулок за сессию: {walker.get('walks', 0)}")
    if walker.get("last_walk"):
        lines.append("Последняя: " + time.strftime("%H:%M:%S", time.localtime(walker["last_walk"])))
    lines.append(f"Переподключений: {info.get('restarts', 0)}")
    if info.get("started"):
        minutes = int(time.time() - info["started"]) // 60
        lines.append(f"Работает: {minutes // 60} ч {minutes % 60} мин")
    stats = details.get("stats") or {}
    if stats.get("fields"):
        lines.extend(["", "📋 /mm → Статистика (обновлено " + str(stats.get("updated_at")) + ")"])
        lines.extend(f"{key}: {value}" for key, value in list(stats["fields"].items())[:15])
    return "\n".join(lines)


def levelup_accounts_json(shared):
    state = shared.get("levelup") or {}
    result = []
    for nick in state.get("accounts", []):
        path = rakbot.profile_path(state["ip"], state["port"], nick)
        data = rakbot.read_account(path)
        if data:
            result.append(data)
    return result


async def run_levelup(shared, chat, number, ip, port, nick, password, proxy, info):
    """Держит одного бота в игре: при любом обрыве запускает его заново (с растущей паузой)."""
    entries = shared["bots"]
    loop = asyncio.get_running_loop()
    mode = "auto" if password is None and not rakbot.profile_path(ip, port, nick).is_file() else "existing"
    ever_online = False
    failures = 0

    async def fatal_stop(text):
        info.update(fatal=True, online=False, event=text[:120])
        try:
            await chat.send_message(f"⛔ #{number} {nick}: {text}")
        except TelegramError:
            pass

    try:
        while not levelup_halted(shared, info):
            snapshot = resource_snapshot(shared)
            while snapshot is not None and snapshot[-1] == 0 and not levelup_halted(shared, info):
                info["event"] = "ждёт свободную RAM"
                await levelup_pause(shared, info, 30)
                snapshot = resource_snapshot(shared)
            if levelup_halted(shared, info):
                break
            connecting = "подключение через SOCKS5" if proxy else "подключение"
            info["event"] = connecting
            try:
                process, status = await asyncio.to_thread(
                    rakbot.launch, ip, port, nick, mode, password, proxy, bool(info.get("story")), not info.get("story"), True)
            except Exception as exc:
                logging.getLogger(__name__).error("Level UP launch failed: %s", type(exc).__name__)
                if proxy:
                    await fatal_stop(f"Не удалось запустить процесс ({type(exc).__name__})")
                    return
                process = None
            password = None  # дальше пароль берётся из сохранённого профиля
            online_at = None
            state = "connecting"
            failure = {}
            if process is not None:
                entry = {"process": process, "status": status, "nick": nick, "endpoint": f"{ip}:{port}",
                         "proxy": bool(proxy), "tutorial_enabled": bool(info.get("story")), "levelup": True, "levelup_info": info}
                entries[number] = entry
                deadline = loop.time() + 90
                while not levelup_halted(shared, info) and process.poll() is None:
                    state = read_state(entry)
                    details = read_status(entry)
                    if details.get("server_queue"):
                        info.update(server_queue=True, event="ожидает в очереди сервера")
                        deadline = loop.time() + 600
                    else:
                        info["server_queue"] = False
                    if state in LEVELUP_ONLINE:
                        if online_at is None:
                            online_at = loop.time()
                            info.update(online=True, event="в игре")
                            if mode == "auto":
                                mode = "existing"  # аккаунт создан: следующие входы — по сохранённому паролю
                    elif state in LEVELUP_FAILED:
                        break
                    elif online_at is None:
                        retry = (details.get("proxy_status") or {}).get("announced_port")
                        info["event"] = "повтор подключения через SOCKS5" if retry else connecting
                        if loop.time() >= deadline:
                            entry["launch_timeout"] = True
                            break
                    else:
                        info.update(online=False, event="переподключение")
                    if online_at is not None and state in LEVELUP_ONLINE:
                        info["online"] = True
                    await asyncio.sleep(2)
                await stop_process(entry)
                details = read_status(entry)
                failure = details.get("failure") or {}
                if state == "connecting":
                    state = details.get("state", state)
            info["online"] = False
            if levelup_halted(shared, info):
                info["event"] = "остановлен"
                return
            reason = str(failure.get("reason") or state)[:200]
            if proxy and failure.get("code") == "transport_error":
                await fatal_stop(f"{failure.get('stage', 'SOCKS5')} — {reason}")
                return
            if info.get("story"):
                if failure.get("stage") == "open_connection_reply" and online_at is None:
                    await fatal_stop(f"Вход не состоялся. {reason}")
                    return
                await fatal_stop(f"Сюжет остановлен без переподключения. {reason}")
                return
            fatal = None
            if state == "registration_required":
                fatal = "аккаунт не зарегистрирован — запустите заново и вместо пароля укажите «-»"
            elif state == "nickname_taken":
                fatal = "ник занят другим аккаунтом — укажите его пароль или другой ник"
            elif failure.get("stage") == "invalid_password" or reason[:2] in ("1:", "3:"):
                fatal = "сервер отклонил подключение: " + reason
            if online_at is not None:
                ever_online = True
                failures = 0
            else:
                failures += 1
                if not ever_online and failures >= LEVELUP_FIRST_LOGIN_TRIES and fatal is None:
                    hint = ("проверьте доступ к игровому порту через SOCKS5"
                            if proxy and failure.get("code") == "handshake_timeout"
                            else "проверьте IP, порт, ник и пароль")
                    fatal = f"не удалось войти {failures} раз подряд ({reason}). {hint}"
            if fatal:
                await fatal_stop(fatal)
                return
            delay = LEVELUP_DELAYS[min(failures, len(LEVELUP_DELAYS)) - 1] if failures else LEVELUP_DELAYS[0]
            delay += 3 * (number - 1)  # разводим переподключения, чтобы боты не стучались разом
            info["restarts"] += 1
            info["event"] = f"обрыв ({reason}), повтор через {delay} с"
            await levelup_pause(shared, info, delay)
    except Exception as exc:
        logging.getLogger(__name__).error("Level UP supervisor failed: %s", type(exc).__name__)
        await fatal_stop("внутренняя ошибка")
    finally:
        info["online"] = False


async def cancel_launch(shared):
    shared["stop_launch"] = True
    task = shared.get("launch_task")
    if task is not None and not task.done():
        await task


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE, page=0) -> None:
    if not allowed(update) or update.effective_chat is None or update.effective_chat.type != "private":
        return
    entries = bots(context)
    if context.args:
        entry = selected_bot(context, context.args)
        if entry is None:
            await show_screen(update, "Укажите номер бота из /status.", reply_markup=menu())
            return
        number = next(number for number, item in entries.items() if item is entry)
        await show_screen(update, format_private_status(number, entry), parse_mode="HTML", reply_markup=bot_keyboard(context, number, entry))
        return
    shared = context.bot_data
    if not entries and not shared.get("batch_total"):
        await show_screen(update, "RakBot не запущен. /start — подключение.", reply_markup=menu())
        return
    items = list(entries.items())
    last_page = max(0, (len(items) - 1) // 20)
    page = min(max(0, page), last_page)
    rows = []
    for number, entry in items[page * 20:(page + 1) * 20]:
        snapshot = read_state_info(entry)
        icon = "🔴" if entry["process"].poll() is not None else "🟢" if world_evidence(snapshot) or snapshot.get("state") == "authenticated" else "🟡"
        rows.append([(f"{icon} #{number} — {entry['nick']}", f"b:{shared['batch']}:{number}:status")])
    navigation = []
    if page:
        navigation.append(("◀", f"status:page:{page - 1}"))
    if page < last_page:
        navigation.append(("▶", f"status:page:{page + 1}"))
    if navigation:
        rows.append(navigation)
    if cbt_group.active(shared, shared.get("batch")):
        rows.append([("🎮 Задачи группы ЗБТ-2", f"cg:{shared['batch']}:view")])
    if story_infos(shared):
        rows.append([("📋 ЛОГ", f"lvl:log:{shared['batch']}:open")])
    rows.append([("🔄 Обновить", f"status:page:{page}"), ("↩ Меню", "menu")])
    body = "📊 Статус ботов\n\n🌐 Подключения\n" + batch_summary(shared) + "\n\n📈 Ресурсы\n" + resource_summary(shared) + memory_summary(shared) + "\n\nВыберите бота для просмотра аккаунта и обучения."
    if last_page:
        body += f"\nСтраница {page + 1}/{last_page + 1}"
    await show_screen(update, body, reply_markup=keyboard(rows))


def bot_keyboard(context, number, entry):
    prefix = f"{context.bot_data['batch']}:{number}"
    rows = [[("🔄 Обновить", f"b:{prefix}:status"), ("📋 Логи", f"b:{prefix}:logs")],
            [("🎮 Управление", f"b:{prefix}:control")]]
    if entry.get("levelup") and (entry.get("levelup_info") or {}).get("story"):
        rows.append([("📋 ЛОГ", f"b:{prefix}:storylog")])
    if entry.get("tutorial_enabled"):
        rows.append([("📋 Этапы обучения", f"b:{prefix}:tutorial")])
    if entry["process"].poll() is None:
        active = context.bot_data.get("message_bot") == number and message_running(context.bot_data)
        rows.append([(("⏹ Стоп автотекста" if active else "▶ Автотекст"), f"b:{prefix}:autotext")])
        rows.append([("⏹ Остановить", f"b:{prefix}:stop")])
        options = read_status(entry).get("spawn_options")
        if isinstance(options, list):
            for item in options:
                if type(item) is int and 0 <= item <= 999999999:
                    rows.append([(f"Спавн {item}", f"b:{prefix}:spawn:{item}")])
    rows.append([("↩ Все боты", "status"), ("↩ Меню", "menu")])
    return keyboard(rows)


def format_private_status(number, entry):
    headings = ("🤖 Бот #", "🌐 Подключение", "📚 Дядя Слава", "👤 Персонаж", "⬆️ Level UP")
    text = "\n".join(f"<b>{escape(line)}</b>" if line.startswith(headings) else escape(line)
                     for line in format_status(number, entry).splitlines())
    try:
        account = json.loads(entry["status"].with_name("account.json").read_text())
        password = account.get("password")
        if account.get("nick") != entry["nick"] or not isinstance(password, str) or not password:
            raise ValueError()
    except (OSError, ValueError, AttributeError):
        password_line = "Пароль: недоступен"
    else:
        password_line = 'Пароль: "<tg-spoiler>' + escape(password) + '</tg-spoiler>"'
    return text.replace("\n<b>🌐 Подключение</b>", "\n" + password_line + "\n\n<b>🌐 Подключение</b>", 1)


def world_evidence(details):
    if details.get("state") not in ("authenticated", "submitted"):
        return False
    if "in_world" in details:
        return details["in_world"] is True
    # Compatibility with snapshots from workers started before this update.
    return details.get("position") is not None and (
        bool(details.get("tutorial_task")) or
        any(isinstance(line, str) and line.startswith("Задание: ") for line in (details.get("screen_text") or []))
    )


def tutorial_summary(details, enabled):
    task = details.get("tutorial_task")
    state = details.get("tutorial")
    action = details.get("story_action_status") or story_action(state, details.get("character"))
    lines = ["📚 Дядя Слава", "Автопрохождение: " + ("включено" if enabled else "выключено")]
    if task:
        lines.append("Задание: " + str(task)[:300])
    elif enabled and details.get("last_tutorial_task"):
        lines.append("Последнее задание: " + str(details["last_tutorial_task"])[:300])
    if enabled or state:
        lines.append("Этап: " + str(action)[:250])
    if enabled:
        lines.extend(story_observations(details))
    trace = details.get("tutorial_trace") or []
    if enabled and trace:
        lines.append("Последнее событие: " + " ".join(str(trace[-1]).split())[:250])
    return "\n".join(lines)


def format_status(number, entry):
    process = entry["process"]
    details = read_status(entry)
    state = details.get("state", "connecting")
    alive = process.poll() is None
    in_world = alive and world_evidence(details)
    labels = {
        "connecting": "Устанавливается соединение",
        "idle": "Ожидается авторизация",
        "registering": "Регистрация персонажа",
        "logging_in": "Авторизация",
        "authenticated": "Вход подтверждён протоколом",
        "submitted": "Регистрация отправлена",
        "closed": "Диалог авторизации закрыт",
        "timeout": "Тайм-аут авторизации",
        "connection_failed": "Не удалось подключиться",
        "handshake_timeout": "Тайм-аут рукопожатия",
        "connection_rejected": "Соединение отклонено",
        "transport_error": "Ошибка сетевого транспорта",
        "server_timeout": "Сервер перестал присылать пакеты",
        "disconnected": "Соединение потеряно",
        "stopped": "Остановлен",
        "error": "Ошибка движка",
        "registration_required": "Требуется регистрация",
        "nickname_taken": "Ник уже занят",
    }
    if not alive:
        heading = f"🔴 Процесс завершён (код {process.returncode})"
    elif in_world:
        heading = "🟢 В игре — получены координаты и игровые задания"
    elif state == "authenticated":
        heading = "🟢 Авторизован — ожидаются игровые данные"
    elif state in ("idle", "registering", "logging_in", "submitted"):
        heading = "🟡 Соединение установлено — ожидание игровых данных"
    elif state in ("connecting",):
        heading = "🟡 Подключение"
    else:
        heading = "🔴 " + labels.get(state, "Неизвестное состояние")
    route = "SOCKS5" if entry.get("proxy") else "напрямую"
    lines = [f"🤖 Бот #{number}", f"Ник: {entry['nick']}", f"Сервер: {entry['endpoint']}",
             "🌐 Подключение", heading, "Транспорт: " + route,
             "Авторизация: " + labels.get(state, "Неизвестное состояние")]
    if state == "submitted" and in_world:
        lines[-1] += " (игровые данные уже получены)"
    if details.get("spawn_queued") and not in_world:
        lines.append("Запрос спавна передан движку")
    if details.get("spawn_options") is not None:
        lines.append("Выбор спавна: " + json.dumps(details["spawn_options"], ensure_ascii=False)[:500])
    failure = details.get("failure")
    proxy_status = details.get("proxy_status")
    if entry.get("proxy") and proxy_status and proxy_status.get("http"):
        lines.append(f"HTTP через SOCKS5 — {proxy_status['http']}")
    if isinstance(failure, dict):
        lines.append(f"Ошибка: {failure.get('stage', '?')} — {failure.get('reason', '?')}"[:350])
    if entry.get("launch_timeout"):
        lines.append("Превышено время ожидания входа")
    if entry.get("levelup"):
        lines.extend(["", levelup_summary(entry, details)])
    else:
        lines.extend(["", tutorial_summary(details, entry.get("tutorial_enabled"))])
    character = details.get("character") or {}
    coords = character.get("position") or details.get("position")
    if character or coords is not None:
        lines.extend(["", "👤 Персонаж"])
        if isinstance(coords, list) and len(coords) == 3 and all(isinstance(v, (int, float)) for v in coords):
            lines.append("Позиция: " + ", ".join(f"{v:.2f}" for v in coords))
        if character.get("health") is not None:
            lines.append(f"Здоровье: {character['health']}")
        if character.get("money") is not None:
            lines.append(f"Баланс: {character['money']}")
    if alive:
        rss = process_rss_kib(process.pid)
        if rss is not None:
            lines.extend(["", f"📈 RAM (RSS): {rss / 1024:.1f} МиБ"])
    return "\n".join(lines)


def read_state_info(entry):
    path = entry["status"].with_name("state.json")
    if not path.is_file():
        path = entry["status"]
    try:
        info = path.stat()
        stamp = (path, info.st_ino, info.st_mtime_ns, info.st_size)
    except OSError:
        return {"state": "connecting"}
    cached = entry.get("state_cache")
    if cached is not None and cached[0] == stamp:
        return cached[1]
    try:
        state = json.loads(path.read_text())
        if not isinstance(state, dict):
            return {"state": "connecting"}
    except (OSError, ValueError, AttributeError):
        return {"state": "connecting"}
    if "in_world" not in state and path.name == "state.json" and state.get("state") in ("submitted", "authenticated"):
        details = read_status(entry)
        state["in_world"] = world_evidence(details)
        # Legacy worker snapshots can change without rewriting state.json.
        return state
    entry["state_cache"] = (stamp, state)
    return state


def read_state(entry):
    return read_state_info(entry).get("state", "connecting")


def read_status(entry):
    try:
        return json.loads(entry["status"].read_text())
    except (OSError, ValueError, KeyError):
        return {}


async def show_story_group_log(update, context, batch, refresh=False):
    shared = context.bot_data
    infos = story_infos(shared)
    if batch != shared.get("batch") or not infos:
        await update.effective_chat.send_message("ЛОГ недоступен: сюжетная группа не найдена или кнопка устарела.")
        return
    entries = shared.get("bots", {})
    lines = ["📋 ЛОГ — Дядя Слава", "Обновлено: " + time.strftime("%H:%M:%S")]
    rows = []
    for number, info in infos.items():
        entry = entries.get(number)
        details = read_status(entry) if entry is not None else {}
        alive = entry is not None and entry["process"].poll() is None
        lines.append(format_story_log(number, info, details, alive, compact=True))
        if entry is not None:
            rows.append([(f"#{number} — подробно", f"b:{batch}:{number}:storylog")])
    rows.append([("🔄 Обновить ЛОГ", f"lvl:log:{batch}:refresh"), ("↩ Все боты", "status")])
    text = "\n\n".join(lines)
    if refresh:
        await show_screen(update, text, reply_markup=keyboard(rows))
    else:
        await update.effective_chat.send_message(text, reply_markup=keyboard(rows))


async def show_story_bot_log(update, context, number, entry):
    info = entry.get("levelup_info") or {}
    if not entry.get("levelup") or not info.get("story"):
        await show_screen(update, "ЛОГ сюжета доступен только в LevelUP с Дядей Славой.",
                          reply_markup=bot_keyboard(context, number, entry))
        return
    details = read_status(entry)
    body = format_story_log(number, info, details, entry["process"].poll() is None)
    batch = context.bot_data["batch"]
    markup = keyboard([[("🔄 Обновить ЛОГ", f"b:{batch}:{number}:storylog")],
                       [("📋 Все сюжетные боты", f"lvl:log:{batch}:refresh")],
                       [("↩ К боту", f"b:{batch}:{number}:status")]])
    await show_long_screen(update, "📋 ЛОГ — Дядя Слава", body, markup)


async def logs_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allowed(update):
        return
    entry = selected_bot(context, context.args)
    if entry is None:
        await show_screen(update, "Укажите /logs НОМЕР_БОТА. Номера доступны в /status.")
        return
    events = read_status(entry).get("events", [])
    number = next(number for number, item in bots(context).items() if item is entry)
    await show_long_screen(update, f"📋 Логи — #{number} {entry['nick']}", "\n".join(events) if events else "Событий пока нет.", bot_keyboard(context, number, entry))


async def spawn_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allowed(update):
        return
    args = context.args
    entry = selected_bot(context, args[:-1]) if args else None
    if entry is None or entry["process"].poll() is not None:
        await show_screen(update, "Укажите /spawn НОМЕР_БОТА ID. Номера доступны в /status.")
        return
    options = read_status(entry).get("spawn_options")
    if not isinstance(options, list):
        await show_screen(update, "Сервер пока не прислал меню выбора спавна.")
        return
    ids = [item for item in options if type(item) is int]
    if not re.fullmatch(r"[0-9]{1,9}", args[-1]) or int(args[-1]) not in ids:
        await show_screen(update, "Используйте /spawn НОМЕР_БОТА ID из числовых вариантов меню. /status — посмотреть меню.")
        return
    path = entry["status"].with_name("spawn_request.json")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"id": int(args[-1])}))
    tmp.replace(path)
    number = next(number for number, item in bots(context).items() if item is entry)
    await show_screen(update, "Выбор передан движку.", reply_markup=bot_keyboard(context, number, entry))


async def stop_process(data):
    process = data.get("process")
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            await asyncio.to_thread(process.wait, 5)
        except TimeoutExpired:
            process.kill()
            await asyncio.to_thread(process.wait)


async def stop_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allowed(update):
        return
    entries = bots(context)
    if context.args:
        entry = selected_bot(context, context.args)
        if entry is None:
            await show_screen(update, "Укажите номер бота из /status.")
            return
        if context.bot_data.get("message_bot") in entries and entries[context.bot_data["message_bot"]] is entry:
            stop_messages(context.bot_data)
        if entry.get("levelup"):
            entry["levelup_info"]["stop"] = True
        await stop_process(entry)
        number = next(number for number, item in entries.items() if item is entry)
        await show_screen(update, f"⏹ Бот #{number} — {entry['nick']} остановлен.", reply_markup=bot_keyboard(context, number, entry))
        return
    stop_messages(context.bot_data)
    await cancel_launch(context.bot_data)
    await asyncio.gather(*(stop_process(entry) for entry in entries.values()))
    context.bot_data.pop("cbt_group", None)
    context.user_data.pop("step", None)
    await show_screen(update, "Все RakBot остановлены.", reply_markup=menu())


def control_keyboard(prefix):
    return keyboard([
        [("🤚 Взаимодействовать", f"b:{prefix}:interact"), ("🪟 Окна игры", f"b:{prefix}:gameui")],
        [("📍 Подойти и нажать", f"b:{prefix}:walk_interact")],
        [("📝 Текст", f"b:{prefix}:text"), ("🔘 Кнопки", f"b:{prefix}:buttons")],
        [("💬 Чат / команды", f"b:{prefix}:chat"), ("🚶 Ходьба", f"b:{prefix}:walk")],
        [("🛑 Стоп движения", f"b:{prefix}:halt"), ("📍 Координаты", f"b:{prefix}:coords")],
        [("📋 Диалоги", f"b:{prefix}:dialog"), ("👤 Персонаж", f"b:{prefix}:character")],
        [("👥 Игроки", f"b:{prefix}:players"), ("🎒 Инвентарь", f"b:{prefix}:inventory")],
        [("🔧 Интерфейсы", f"b:{prefix}:interfaces")],
        [("🔎 RPC и Interaction", f"b:{prefix}:analysis")],
        [("↩ К боту", f"b:{prefix}:status"), ("↩ Меню", "menu")],
    ])


def write_control(entry, action, value=None, dialog=None):
    if entry["process"].poll() is not None:
        return "Процесс не работает."
    path = entry["status"].with_name("control_request.json")
    if path.exists():
        # Stop can replace a queued walk. Leave all other manual requests intact.
        try:
            supersede = (entry.get("cbt_group") and action == "halt"
                         and json.loads(path.read_text()).get("action") in ("walk", "walk_interact"))
        except (OSError, ValueError, AttributeError):
            supersede = False
        if not supersede:
            return "Предыдущее действие ещё ожидает обработки."
    job = {"action": action, "value": value, "time": time.time()}
    if dialog:
        job.update(dialog_id=dialog.get("dialog_id"), dialog_updated=dialog.get("updated_at"))
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(job, ensure_ascii=False))
        tmp.replace(path)
    except OSError:
        return "Не удалось записать запрос движку."
    return None


async def cbt_group_panel(update, context, batch, note=""):
    shared = context.bot_data
    if not cbt_group.active(shared, batch):
        await show_screen(update, "Группа уже сменилась. Откройте «Статус».", reply_markup=menu())
        return
    entries = bots(context)
    lines = ["🧪 ЗБТ-2 · Группа онлайн", cbt_group.summary(shared, read_status), ""]
    rows = []
    for number, entry in entries.items():
        lines.append(f"#{number} {entry['nick']} · " + cbt_group.describe(entry, read_status(entry)))
        rows.append([(f"🎮 #{number} {entry['nick']}", f"b:{batch}:{number}:control")])
    if not entries:
        lines.append("Боты ещё не подключены.")
    if note:
        lines.extend(["", note])
    rows.extend([[("🚶 Задать маршрут", f"cg:{batch}:walk"), ("🛑 Стоп движения", f"cg:{batch}:halt")],
                 [("🔄 Обновить", f"cg:{batch}:view"), ("📊 Статус", "status")],
                 [("⏹ Отключить группу", f"cg:{batch}:stop"), ("↩ Меню", "menu")]])
    await show_screen(update, "\n".join(lines), reply_markup=keyboard(rows))


async def cbt_group_tasks(update, context, batch, routes=None):
    if not cbt_group.active(context.bot_data, batch):
        return await cbt_group_panel(update, context, batch)
    results = []
    for number, entry in bots(context).items():
        if routes is not None and number not in routes:
            continue
        if not entry.get("cbt_group") or entry["process"].poll() is not None:
            message = "отключён"
        elif routes is None:
            message = write_control(entry, "halt") or "остановка в очереди"
        else:
            details = read_status(entry)
            if not cbt_group.ready(details):
                message = "ещё не в игре"
            elif details.get("frozen") or (details.get("character") or {}).get("sync") != "onfoot":
                message = "ходьба недоступна"
            else:
                message = write_control(entry, "walk", routes[number]) or "маршрут в очереди"
        results.append(f"#{number} · {message}")
    await cbt_group_panel(update, context, batch, "\n".join(results))


async def cbt_group_action(update, context, batch, action):
    if not cbt_group.active(context.bot_data, batch):
        return await cbt_group_panel(update, context, batch)
    context.user_data.clear()
    if action == "stop":
        context.args = []
        return await stop_command(update, context)
    if action == "halt":
        return await cbt_group_tasks(update, context, batch)
    if action == "walk":
        context.user_data.update(step="cbt_walk", control_batch=batch)
        await show_screen(update, "🚶 Маршрут для ЗБТ-2\n\n"
                          "Общая цель для ботов в игре — три координаты X Y Z.\n"
                          "Для отдельных ботов укажите номер перед координатами, по одной строке на бота.\n\n"
                          "1 2744.26 -2428.93 21.82\n2 2748.46 -2442.06 21.81",
                          reply_markup=keyboard([[("↩ Отмена", f"cg:{batch}:view")]]))
        return
    await cbt_group_panel(update, context, batch)


async def cbt_group_input(update, context, value):
    data = context.user_data
    if data["step"] == "cbt_accounts":
        try:
            accounts = cbt_group.accounts(value, max_bots(), rakbot.saved_cbt_profile)
        except ValueError as exc:
            await show_screen(update, str(exc), reply_markup=keyboard([[("↩ Отмена", "menu")]]))
            return
        data.clear()
        data.update(mode="existing", cbt2=True, accounts=accounts, count=len(accounts),
                    ip=cbt_group.HOST, port=cbt_group.PORT)
        return await launch_accounts(update, context)
    batch = data.get("control_batch")
    if not cbt_group.active(context.bot_data, batch):
        data.clear()
        return await cbt_group_panel(update, context, batch)
    try:
        routes = cbt_group.destinations(value, bots(context))
    except ValueError as exc:
        await show_screen(update, str(exc), reply_markup=keyboard([[("↩ Отмена", f"cg:{batch}:view")]]))
        return
    data.clear()
    await cbt_group_tasks(update, context, batch, routes)


async def queue_control(update, context, entry, number, action, value=None, dialog=None, snapshot=None):
    prefix = f"{context.bot_data['batch']}:{number}"
    markup = control_keyboard(prefix)
    problem = write_control(entry, action, value, dialog)
    if problem:
        await show_screen(update, problem, reply_markup=markup)
        return
    if action == "walk_interact":
        body = "Маршрут поставлен в очередь. После прибытия бот нажмёт кнопку. Ответ появится в «Окнах игры»."
    elif action in ("interact", "interact_pickup"):
        body = "Нажатие поставлено в очередь. Ответ игры появится в разделе «Окна игры»."
    else:
        body = "Действие поставлено в очередь. Результат — в логах или разделе управления."
    if snapshot is not None:
        body += "\n\nПоследние полученные данные:\n" + str(snapshot)[:1800]
    await show_screen(update, body, reply_markup=markup)


async def receive_control(update, context, value):
    data = context.user_data
    number, action = data.get("control_number"), data.get("control_action")
    entry = selected_bot(context, [number]) if isinstance(number, str) else None
    if entry is None or data.get("control_batch") != context.bot_data.get("batch"):
        data.clear()
        await show_screen(update, "Выбор устарел.", reply_markup=menu())
        return
    dialog = data.get("control_dialog")
    try:
        if action in ("walk", "walk_interact"):
            parts = value.replace(",", " ").split()
            if len(parts) != 3:
                raise ValueError()
            value = [float(part) for part in parts]
            if not all(math.isfinite(part) for part in value):
                raise ValueError()
        elif action == "chat":
            if value.startswith(">"):
                value = value[1:].strip()
            if not value or len(value.encode("utf-8")) > 240:
                raise ValueError()
        elif action == "dialog":
            if value.casefold() == "закрыть":
                value = -1
            elif re.fullmatch(r"[1-9][0-9]{0,3}", value):
                value = int(value) - 1
            else:
                raise ValueError()
        elif action == "buttons":
            match = re.fullmatch(r"(npc|textdraw|pickup)\s+([0-9]{1,9})", value, re.IGNORECASE)
            if not match:
                raise ValueError()
            action, value = match[1].lower(), int(match[2])
            if action == "pickup":
                action = "interact_pickup"
        else:
            raise ValueError()
    except ValueError:
        await show_screen(update, "Некорректный ввод. Повторите или вернитесь в меню.")
        return
    data.clear()
    await queue_control(update, context, entry, number, action, value, dialog)


async def show_control(update, context, number, action):
    entry = selected_bot(context, [number])
    if entry is None:
        await show_screen(update, "Бот не найден.", reply_markup=menu())
        return
    prefix = f"{context.bot_data['batch']}:{number}"
    markup = control_keyboard(prefix)
    title = f"Бот #{number} — {entry['nick']}"
    if context.user_data.get("step") == "control_input":
        context.user_data.clear()
    details = read_status(entry)
    result = details.get("control_result")
    character = details.get("character") or {}
    if action == "control":
        await show_screen(update, title + "\nВыберите действие:" + (f"\nПоследний результат: {result}" if result else ""), reply_markup=markup)
        return
    if action in ("analysis", "lastkiosk"):
        buttons = [[("🔄 Обновить", f"b:{prefix}:analysis"), ("↩ Управление", f"b:{prefix}:control")]]
        if details.get("previous_kiosk") and action == "analysis":
            buttons.insert(0, [("🗂 Последний киоск", f"b:{prefix}:lastkiosk")])
        body = format_analysis(details, previous=action == "lastkiosk")
        await show_long_screen(update, title + " · RPC и Interaction", body, keyboard(buttons))
        return
    if action == "gameui":
        body = format_interaction_reply(details.get("last_interaction"))
        if isinstance(result, str) and result.startswith("Действие не выполнено"):
            body += "\n\n" + result
        await show_long_screen(update, title + " · Окна игры", body, markup)
        return
    if action in ("halt", "players", "inventory", "interact"):
        snapshot = details.get("inventory" if action == "inventory" else "players_view") if action != "halt" else None
        await queue_control(update, context, entry, number, action, snapshot=snapshot)
        return
    if action in ("coords", "character"):
        if action == "coords":
            values = {"Позиция движка": character.get("position"), "Позиция от сервера": details.get("position"),
                      "Цель движения": character.get("target"), "Контрольная точка (x,y,z,радиус)": details.get("checkpoint"),
                      "Race checkpoint": details.get("race_checkpoint"),
                      "Метки карты": details.get("map_icons"),
                      "Ближайшие 3D-надписи": details.get("nearby_labels"),
                      "Проверка pickup (ok/error, всего, до 25 м)": details.get("pickup_scan"),
                      "Ближайшие pickup (до 25 м)": details.get("nearby_pickups"),
                      "Режим синхронизации": character.get("sync"),
                      "Управление заблокировано": details.get("frozen"),
                      "Диагностика взаимодействия": details.get("tutorial_interaction_check"),
                      "Транспорт обучения (UTC)": details.get("tutorial_transport")}
        else:
            values = {"ID": character.get("id"), "Здоровье": character.get("health"),
                      "Броня": character.get("armour"), "Баланс": character.get("money"),
                      "Скин": character.get("skin"), "Интерьер": character.get("interior"),
                      "Состояние": character.get("sync"), "Управление заблокировано": details.get("frozen")}
        body = "\n".join(f"{key}: {value if value is not None else 'нет данных'}" for key, value in values.items())
        await show_long_screen(update, title, body, markup)
        return
    if action in ("chat", "walk", "walk_interact", "dialog", "buttons"):
        if entry["process"].poll() is not None:
            await show_screen(update, "Процесс не работает.", reply_markup=markup)
            return
        dialog = character.get("dialog") if action == "dialog" else None
        if action == "dialog":
            if not dialog or dialog.get("dialog_id") in (None, -1, 65535):
                await show_screen(update, "Движок не видит открытого диалога.", reply_markup=markup)
                return
            prompt = (f"{dialog.get('dialog_title', '')}\n{dialog.get('dialog_info', '')}\n"
                      f"Кнопки: {dialog.get('dialog_button1', '')} / {dialog.get('dialog_button2', '')}\n"
                      "Введите номер строки с 1 (для простого диалога — 1), или «закрыть».")
        elif action == "chat":
            prompt = "Введите сообщение. Для игровой команды поставьте > перед ней, например > /help. Команды Telegram без > не передаются в игру."
        elif action in ("walk", "walk_interact"):
            prompt = "Введите X Y Z через пробел, например 2742.06 -2445.18 21.81."
            if action == "walk_interact":
                prompt += " После прибытия бот нажмёт взаимодействие."
        else:
            offered = details.get("screen_buttons") or []
            prompt = ("\n".join(map(str, offered))[:2100]
                      + "\nВведи NPC ID, TextDraw ID или Pickup ID. "
                      "ID ближайших точек видны в «Окна игры» после нажатия взаимодействия.")
        context.user_data.clear()
        context.user_data.update(step="control_input", control_number=number,
                                 control_batch=context.bot_data["batch"], control_action=action,
                                 control_dialog=dialog)
        await show_screen(update, title + "\n" + prompt[:2700], reply_markup=markup)
        return
    key, heading = {
        "text": ("screen_text", "Последний полученный текст (включая историю)"),
        "buttons": ("screen_buttons", "Последние распознанные кнопки (актуальность не гарантирована)"),
        "interfaces": ("interface_events", "Последние входящие интерфейсы (UTC, известные события и структура неизвестных)"),
    }[action]
    values = details.get(key)
    if action == "interfaces" and isinstance(values, list):
        unknown = details.get("interaction_events") or []
        values = [
            f"{event['time']} UTC | ID {event['id']} | {event['name']}\n{event['json']}"
            for event in values
        ]
        values.append("Другие интерфейсы сюжета:\n" + ("\n\n".join(
            f"{event['time']} UTC | ID {event['id']}\n{event['json']}" for event in unknown
        ) if unknown else "не обнаружены"))
        rpc = details.get("unknown_rpcs")
        if rpc is not None:
            values.append("Нераспознанные входящие RPC (ID, размер, количество, последнее время UTC):\n" + ("\n".join(
                f"{item['id']} | {item['bytes']} байт | {item['count']} | {item['last']}" for item in rpc
            ) if rpc else "не обнаружены"))
    if values is None:
        body = "Данные пока не получены. Перезапустите игровой процесс после обновления."
    elif not values:
        body = "Движок пока не получил соответствующих элементов."
    else:
        body = "\n\n".join(str(value) for value in values)
    await show_long_screen(update, title + "\n" + heading, body, markup)


async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not allowed(update) or update.effective_chat is None or update.effective_chat.type != "private":
        await query.answer("Нет доступа.")
        return
    action = query.data
    if not isinstance(action, str):
        await query.answer("Кнопка устарела. Отправьте /start.", show_alert=True)
        return
    logging.getLogger(__name__).info("Telegram callback received")
    if action.startswith("count:") and context.user_data.get("step") != "count":
        await query.answer("Выбор устарел. Откройте /start.", show_alert=True)
        return
    if action == "saved" and context.user_data.get("step") != "password":
        await query.answer("Кнопка устарела. Откройте /start.", show_alert=True)
        return
    try:
        await query.answer()
    except TelegramError:
        logging.getLogger(__name__).warning("Could not acknowledge Telegram callback")
    context.args = []
    if action == "menu":
        await start(update, context)
    elif action == "tests":
        context.user_data.clear()
        await show_screen(update, "🧪 Тесты\n\nТест Дяди Славы запускает один новый аккаунт на сервере "
                          "из BOT_TUTORIAL_TEST_ENDPOINT без прокси. По окончании придёт отчёт slava_test.json.",
                          reply_markup=keyboard([[("👴 Тест Дяди Славы", "test:slava")],
                                                 [("↩ Назад", "menu")]]))
    elif action == "test:slava":
        await begin_slava_test(update, context)
    elif action == "reg:stop":
        shared = context.bot_data
        reg = shared.get("reg")
        task = shared.get("launch_task")
        if not reg or task is None or task.done():
            await update.effective_chat.send_message("Регистрация сейчас не запущена.", reply_markup=menu())
            return
        await cancel_launch(shared)
        await asyncio.gather(*(stop_process(entry) for entry in bots(context).values()))
        await update.effective_chat.send_message(
            f"⏹ Регистрация остановлена.\nСоздано: {reg['created']}/{reg['total']}\nЗаписей в JSON: {registry.count()}",
            reply_markup=menu())
    elif re.fullmatch(r"lvl:log:[0-9a-f]{8}:(open|refresh)", action):
        _, _, batch, operation = action.split(":")
        await show_story_group_log(update, context, batch, refresh=operation == "refresh")
    elif action == "lvl:file":
        data = levelup_accounts_json(context.bot_data)
        if data:
            payload = io.BytesIO(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))
            await update.effective_chat.send_document(payload, filename="levelup_accounts.json",
                                                      caption=f"Аккаунтов: {len(data)}. Файл содержит пароли: не публикуйте его.")
        else:
            await update.effective_chat.send_message("Данных аккаунтов пока нет.")
    elif action == "reg:file":
        if registry.PATH.is_file():
            with registry.PATH.open("rb") as f:
                await update.effective_chat.send_document(f, filename="accounts.json", caption=f"Записей: {registry.count()}")
        else:
            await update.effective_chat.send_message("accounts.json пока пуст.")
    elif action in ("cbt:group", "cbt:register"):
        await begin_mode(update, context, "cbt_group" if action == "cbt:group" else "cbt_register")
    elif re.fullmatch(r"cg:[0-9a-f]{8}:(view|walk|halt|stop)", action):
        _, batch, task = action.split(":")
        await cbt_group_action(update, context, batch, task)
    elif action in ("mode:existing", "mode:auto", "mode:register", "mode:levelup", "mode:cbt2"):
        await begin_mode(update, context, action.split(":")[1])
    elif action in ("lvl:story:on", "lvl:story:off"):
        await choose_levelup_story(update, context, action.endswith(":on"))
    elif action.startswith("count:"):
        await set_count(update, context, action.split(":", 1)[1])
    elif action == "saved":
        data = context.user_data
        if data.get("step") == "password" and rakbot.profile_path(data["ip"], data["port"], data["pending_nick"]).is_file():
            await accept_password(update, context, None)
    elif action in ("settings", "settings:proxy", "settings:tutorial"):
        await show_settings(update, context, toggle=(action == "settings:proxy"), tutorial_toggle=(action == "settings:tutorial"))
    elif action == "settings:proxy_address":
        context.user_data.clear()
        context.user_data["step"] = "proxy_address"
        await show_screen(update, "Введите адрес своего или доверенного SOCKS5-прокси: IP:порт либо socks5://логин:пароль@IP:порт. Для удаления — «Очистить». Telegram не является защищённым хранилищем паролей.", reply_markup=keyboard([[("↩ Назад", "settings")]]))
    elif action in ("settings:texts", "settings:text_list", "settings:text_interval", "settings:text_stop", "settings:text_auto"):
        await show_message_settings(update, context, action)
    elif action == "resources":
        await show_screen(update, "Ресурсы хостинга\n\n" + resource_summary(context.bot_data) + memory_summary(context.bot_data), reply_markup=menu())
    elif action == "status":
        await status_command(update, context)
    elif re.fullmatch(r"status:page:[0-9]{1,9}", action):
        await status_command(update, context, page=int(action.rsplit(":", 1)[1]))
    elif action == "stop":
        await stop_command(update, context)
    elif action.startswith("b:"):
        parts = action.split(":")
        if len(parts) not in (4, 5) or parts[1] != context.bot_data.get("batch"):
            await show_screen(update, "Эти кнопки устарели. Откройте статус заново.", reply_markup=menu())
            return
        context.args = [parts[2]]
        handler = {"status": status_command, "logs": logs_command, "stop": stop_command}.get(parts[3])
        if parts[3] in ("control", "text", "buttons", "interfaces", "chat", "walk", "walk_interact", "halt",
                        "coords", "character", "players", "inventory", "dialog", "interact", "gameui", "analysis", "lastkiosk") and len(parts) == 4:
            await show_control(update, context, parts[2], parts[3])
        elif parts[3] == "storylog" and len(parts) == 4:
            entry = selected_bot(context, context.args)
            if entry is None:
                await show_screen(update, "Бот не найден.", reply_markup=menu())
                return
            await show_story_bot_log(update, context, int(parts[2]), entry)
        elif parts[3] == "tutorial" and len(parts) == 4:
            entry = selected_bot(context, context.args)
            if entry is None:
                await show_screen(update, "Бот не найден.", reply_markup=menu())
                return
            trace = read_status(entry).get("tutorial_trace") or []
            body = "\n".join(str(line) for line in trace) or "Этапы пока не получены."
            await show_long_screen(update, "📋 Дядя Слава — этапы", body, bot_keyboard(context, int(parts[2]), entry))
        elif parts[3] == "autotext" and len(parts) == 4:
            await toggle_messages(update, context, parts[2])
        elif handler and len(parts) == 4:
            await handler(update, context)
        elif parts[3] == "spawn" and len(parts) == 5:
            context.args.append(parts[4])
            await spawn_command(update, context)


async def error_handler(update, context):
    # Do not log raw updates or exception messages: they may contain passwords or tokens.
    logging.getLogger(__name__).error("Telegram handler failed: %s", type(context.error).__name__)
    if isinstance(update, Update) and update.callback_query and update.effective_chat and allowed(update):
        try:
            await update.effective_chat.send_message("Не удалось выполнить действие. Откройте /start и попробуйте снова.")
        except TelegramError:
            pass


async def shutdown(app):
    stop_messages(app.bot_data)
    await cancel_launch(app.bot_data)
    await asyncio.gather(*(stop_process(entry) for entry in app.bot_data.get("bots", {}).values()))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    int(os.environ["BOT_OWNER_ID"])
    max_bots()
    app = Application.builder().token(os.environ["BOT_TOKEN"]).post_stop(shutdown).build()
    app.add_handler(CommandHandler("start", start, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("status", status_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("stop", stop_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("logs", logs_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("spawn", spawn_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, receive_text))
    app.add_error_handler(error_handler)
    app.run_polling(allowed_updates=["message", "callback_query"])


if __name__ == "__main__":
    main()
