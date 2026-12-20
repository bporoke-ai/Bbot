"""Run one pinned PyRakBR client as an independent child process."""
import json
import cbt_group
import math
import os
import re
import secrets
import signal
import subprocess
import sys
import time
from collections import deque
from threading import Lock
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile
from game_interaction import CONTEXT_INTERACTION, InteractionReply, nearby_interaction_points, sync_standing
from rpc_analysis import Analysis
from transport_diagnostics import TutorialTransportDiagnostics
from proxy_transport import ProxyError
from levelup import LevelUpWalker
from story_guard import StoryGuard, skip_label
from story_actions import StoryActions, foreman_answer, ITEM_TASKS, BUY_TASKS
from story_interfaces import StoryMenus
from story_styling import garage_marker
from story_transport import ENTER_CAR, StoryTransport
from story_routes import RecordedRoute
from story_shop import SHOP_EXITS, SHOP_STAGES, ShopVisit, parking_marker, shop_marker
from story_kiosk import (FOOD_GUIDE_ID, GUIDE_CLOSE_PACKET, KIOSK_GUIDE_INTERFACE, KioskRun,
                         START as KIOSK_START, decode_food_rows)
from story_gps import GPSFeed, DRIVE_TASKS, point as world_point
from story_mine_adapter import MineAdapter
from slava_routes import APPROACH_TASK, SpawnApproach
from tutorial import (SLAVA_TASKS, WALK_TASKS, normalize, npc_answer, walk_target,
                      slava_map_target, slava_interaction_ready, is_slava_label, KIOSK_TASK)

ROOT = Path(__file__).resolve().parent
DATA = ROOT / ".bbot"
REVISION = "2aa048da0219124e1c0c5b4cbb81805c45e28338"
ENGINE = DATA / ("PyRakBR-" + REVISION)


def prepare_engine():
    if (ENGINE / "bot.py").is_file():
        return ENGINE
    DATA.mkdir(mode=0o700, exist_ok=True)
    with TemporaryDirectory(dir=DATA) as directory:
        temp = Path(directory)
        archive = temp / "source.zip"
        url = f"https://codeload.github.com/Sahiro01/PyRakBR-fork/zip/{REVISION}"
        with urlopen(url, timeout=30) as response:
            archive.write_bytes(response.read(8 * 1024 * 1024 + 1))
        if archive.stat().st_size > 8 * 1024 * 1024:
            raise ValueError("Unexpected archive size")
        source = temp / "source"
        with ZipFile(archive) as z:
            for entry in z.infolist():
                parts = PurePosixPath(entry.filename).parts[1:]
                if entry.is_dir() or not parts or ".." in parts:
                    continue
                if parts[0] not in {"core", "logic", "samp", "bot.py", "LICENSE"}:
                    continue
                target = source.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(z.read(entry))
        if not (source / "bot.py").is_file():
            raise ValueError("PyRakBR source missing")
        source.rename(ENGINE)
    return ENGINE


def profile_path(ip, port, nick):
    return DATA / "profiles" / f"{ip}_{port}_{nick}" / "account.json"


def random_nick(ip, port, used):
    names = ("Alex", "Mark", "Daniel", "Roman", "Max", "Ivan", "Anton", "Artem", "Leon", "David")
    while True:
        surname = "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(8)).capitalize()
        nick = f"{secrets.choice(names)}_{surname}"
        if nick.casefold() not in used and not profile_path(ip, port, nick).exists():
            return nick


def read_account(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_account(path, data):
    path = Path(path)
    tmp = path.with_suffix(".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    tmp.replace(path)


STATS_REFRESH = 1800.0   # Level UP: как часто перечитывать /mm → «Статистика» (секунды)


def parse_stats(text):
    """«Ключ: значение» из диалога статистики → словарь (цвета {RRGGBB} убраны)."""
    fields = {}
    for line in str(text or "").splitlines():
        line = re.sub(r"\{[0-9A-Fa-f]{6,8}\}", "", line).strip()
        key, sep, value = line.partition(":")
        if sep and key.strip() and value.strip() and len(key) <= 60:
            fields[key.strip()] = value.strip()[:200]
    return fields


def get_profile(ip, port, nick, password=None):
    path = profile_path(ip, port, nick)
    folder = path.parent
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if password is not None or not path.exists():
        if password is None:
            password = str(100000 + secrets.randbelow(900000))
        data = read_account(path)
        data.update({"ip": ip, "port": port, "nick": nick, "password": password})
        write_account(path, data)
    return path


def saved_cbt_profile(nick):
    if not isinstance(nick, str) or len(nick) > 20 or not re.fullmatch(r"[A-Za-z]+_[A-Za-z]+", nick):
        return False
    account = read_account(profile_path(cbt_group.HOST, cbt_group.PORT, nick))
    return (account.get("nick") == nick and account.get("ip") == cbt_group.HOST
            and account.get("port") == cbt_group.PORT and isinstance(account.get("password"), str)
            and bool(account["password"]))


def launch(ip, port, nick, mode, password=None, proxy=None, tutorial=False, stats=False, levelup=False, cbt2=False):
    if cbt2 and (str(ip), int(port)) != (cbt_group.HOST, cbt_group.PORT):
        raise ValueError("CBT-2 разрешён только для 80.66.82.19:7030")
    if cbt2:
        proxy = None
    saved_only = cbt2 and mode == "existing"
    if saved_only and (password is not None or not saved_cbt_profile(nick)):
        raise ValueError("Профиль ЗБТ-2 недоступен")
    engine = prepare_engine()
    profile = profile_path(ip, port, nick) if saved_only else get_profile(ip, port, nick, password)
    status = profile.with_name("status.json")
    status.unlink(missing_ok=True)
    status.with_name("state.json").unlink(missing_ok=True)
    status.with_name("spawn_request.json").unlink(missing_ok=True)
    status.with_name("control_request.json").unlink(missing_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in {"BOT_TOKEN", "BOT_OWNER_ID", "BOT_PROXY", "_BBOT_WORKER_PROXY"}}
    if proxy:
        env["_BBOT_WORKER_PROXY"] = proxy
    process = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), str(profile), mode, "tutorial" if (mode == "auto" or levelup) and tutorial else "skip"]
        + (["mm"] if stats else []) + (["levelup"] if levelup else []) + (["cbt2"] if cbt2 else []),
        cwd=engine, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return process, status


def slava_dialog_allows_interaction(dialog):
    """Accept only the observed empty ID-0/style-0 snapshot for this task."""
    if dialog is None:
        return True
    if not isinstance(dialog, dict):
        return False
    if dialog.get("dialog_id") in (None, -1, 65535):
        return True
    return (dialog.get("dialog_id") == 0 and dialog.get("dialog_style") == 0
            and all(isinstance(dialog.get(field), str) and not dialog[field].strip()
                    for field in ("dialog_title", "dialog_info", "dialog_button1", "dialog_button2")))


def slava_interaction_diagnostics(task, character, icons, labels, frozen, stage, attempted, npc_pending,
                                  approach=None):
    """Report readiness from the latest snapshot without changing the action."""
    if normalize(task) != APPROACH_TASK or not character:
        return None
    dialog = character.get("dialog") or {}
    dialog_id = dialog.get("dialog_id")
    checks = {
        "npc_pending": not npc_pending,
        "stage": stage in ("waiting_checkpoint", "walk_started"),
        "frozen": frozen is False,
        "sync": character.get("sync") == "onfoot",
        "target": character.get("target") is None,
        "already_attempted": not attempted,
        "dialog_id": slava_dialog_allows_interaction(dialog),
        "route": not approach or approach.allow_fallback or approach.ready,
        "npc_distance_or_label": slava_interaction_ready(
            task, icons, labels, character.get("position"), approach.goal if approach else None),
    }
    return {
        "stage": stage,
        "attempted": attempted,
        "blocked_by": [key for key, passed in checks.items() if not passed],
        "saved_dialog": {
            "id": dialog_id,
            "style": dialog.get("dialog_style"),
            "has_title": bool(str(dialog.get("dialog_title") or "").strip()),
            "has_text": bool(str(dialog.get("dialog_info") or "").strip()),
            "has_button1": bool(str(dialog.get("dialog_button1") or "").strip()),
            "has_button2": bool(str(dialog.get("dialog_button2") or "").strip()),
            "actual_open": "unknown",
            "blocks_tutorial": not checks["dialog_id"],
        },
    }


def is_tutorial_confirmation(dialog):
    if not isinstance(dialog, dict) or dialog.get("dialog_id") in (None, -1, 65535):
        return False

    def normalize(value):
        return " ".join(re.sub(r"\{[0-9A-Fa-f]{6,8}\}", "", str(value or "")).casefold().split())

    return (
        normalize(dialog.get("dialog_title")) == "прекратить обучение?"
        and normalize(dialog.get("dialog_button1")) == "прекратить"
        and normalize(dialog.get("dialog_button2")) == "вернуться в обучение"
        and "прекратить обучение" in normalize(dialog.get("dialog_info"))
    )


def kiosk_delivery_confirmed(diagnostics, pickup):
    packets = diagnostics.snapshot()["packets"]
    return all(packets.get(name, {}).get("ack_at") for name in (
        f"kiosk_interact_{pickup}", f"kiosk_interact_{CONTEXT_INTERACTION}", "kiosk_guide_87"))


def configure_guide_delivery():
    """Only the guide close skips ordering. Keep the usual UI priority and channel."""
    from samp.constants import PacketReliability
    from samp.sender import PACKET_DELIVERY

    _, priority, channel = PACKET_DELIVERY["interface_sync"]
    PACKET_DELIVERY[GUIDE_CLOSE_PACKET] = (PacketReliability.RELIABLE, priority, channel)


def worker(profile, mode, tutorial=False, stats=False, levelup=False, cbt2=False):
    tutorial = (mode == "auto" or levelup) and tutorial
    story_mode = bool(levelup and tutorial)
    story_started = False
    story_guard = StoryGuard(allow_kiosk_start=mode == "existing") if story_mode else None
    story_actions = StoryActions.load(levelup_story=story_mode) if tutorial else None
    transport = StoryTransport() if story_mode else None
    recording = RecordedRoute() if story_mode else None
    shop_visit = None
    if tutorial:
        story_actions.order_file = profile.with_name("kiosk_order.pending")
    menus = StoryMenus() if story_mode else None
    kiosk_run = None
    last_kiosk_run = None
    slava_stand = None
    mine_adapter = MineAdapter(story_actions.config.get("mine_adapter")) if story_mode else None
    story_disconnected = False
    if story_mode:
        stats = False
    sys.path.insert(0, str(ENGINE))
    from bot import Bot
    from core import logger
    from logic.json_ui import JsonUIConfig
    from logic.registration import RegistrationConfig
    from logic.events import emitter
    from samp.interfaces import InterfaceID, build_json_packet
    from samp.packets import PacketBuilder
    from samp.parsers import RPC_PARSERS
    from samp.sync import PlayerSyncScheduler
    from worker_runtime import configure_worker

    fps, idle_options = configure_worker(RPC_PARSERS, tutorial=tutorial, levelup=levelup, cbt2=cbt2)

    # Console output is discarded by the parent; keep structured diagnostics instead.
    logger.configure(info=False, debug=False, packet=False, event=False,
                     chat=False, dialog=False, gametext=False)

    class HeadlessBot(Bot):
        def _start_window_title_updater(self):
            pass

    account = json.loads(profile.read_text())
    proxy = os.environ.pop("_BBOT_WORKER_PROXY", None)
    game_proxy = None
    direct_ping = None
    status = profile.with_name("status.json")
    stopping = False
    request = status.with_name("spawn_request.json")
    control_request = status.with_name("control_request.json")
    events = deque(maxlen=12)
    lock = Lock()
    spawn_options = None
    spawn_queued = False
    group_session = cbt2 and mode == "existing"
    group_spawn_sent = False
    spawn_number = 0
    last_task_key = None
    approach = SpawnApproach()
    approach_after_scene = False
    server_position = None
    auth_block = None
    server_queue = False
    server_queue_text = None
    network_failure = None
    last_failure = None
    screen = {}
    buttons = {}
    textdraws = {}
    recent_text = deque(maxlen=30)
    unknown_ui = deque(maxlen=15)
    interface_events = deque(maxlen=20)
    interaction_events = deque(maxlen=20)
    interaction_reply = InteractionReply()
    analysis = Analysis() if tutorial else None
    if analysis is not None:
        story_actions.analysis = analysis
    private_interfaces = {InterfaceID.AUTH, InterfaceID.SPAWN_SELECT, getattr(InterfaceID, "PASSWORD", 50)}
    background_interfaces = {InterfaceID.QUEST_TASK, InterfaceID.NOTIFICATION, InterfaceID.CALL_NOTIFICATION,
                             InterfaceID.CINEMATIC}
    tutorial_seen = False
    tutorial_quest_active = False
    tutorial_skip_attempted = False
    tutorial_skip_error = False
    tutorial_confirmation_attempted = False
    tutorial_confirmation_sent = False
    unknown_rpcs = {}
    tutorial_task = None
    world_seen = False
    tutorial_walk_attempted = False
    tutorial_interaction_attempted = False
    tutorial_walk_state = "waiting_checkpoint"
    tutorial_last_point = None
    tutorial_npc = None
    tutorial_npc_answered = None
    tutorial_trace = deque(maxlen=80)
    transport_diagnostics = TutorialTransportDiagnostics()
    kiosk_v4 = (getattr(KioskRun, "version", None) == 4
                and getattr(story_actions, "kiosk_version", None) == 4
                and callable(getattr(transport_diagnostics, "begin_kiosk", None)))
    if story_actions is not None:
        def trace_food_request(item_id):
            payload = build_json_packet(InterfaceID.SHOP_FOOD, {"t": 1, "r": item_id})
            transport_diagnostics.watch(payload, f"kiosk_food_{item_id}")

        story_actions.trace_food_request = trace_food_request
        if kiosk_v4:
            story_actions.kiosk_delivered = lambda pickup: kiosk_delivery_confirmed(transport_diagnostics, pickup)
    npc_keys = set()
    frozen = None
    checkpoint = None
    race_checkpoint = None
    map_icons = {}
    story_gps_feed = GPSFeed()
    nearby_labels = []
    nearby_pickups = []
    pickup_scan = None
    next_label_scan = 0.0
    inventory = None
    players_view = None
    control_result = None
    arrival_interaction = None
    character = None
    # Номер аккаунта: /mm -> «Меню игрока» -> «Статистика» -> строка «№ аккаунта: N»
    mm = {"enabled": stats, "ready_at": None, "sent_at": None, "sent": 0, "attempts": 0,
          "stage": None, "select_row": None, "account_id": None, "line": None,
          "stats_text": None, "stats_saved": None, "refresh_at": None}
    mm_command = "/mm"
    walker = LevelUpWalker() if levelup else None
    mm_max_attempts = 6
    mm_retry_after = 10.0
    color_re = re.compile(r"\{[0-9A-Fa-f]{6,8}\}")
    account_re = re.compile(r"аккаунт\w*[^0-9\n]{0,12}?([0-9]{1,12})", re.IGNORECASE)
    mm_trace = deque(maxlen=30)

    def mm_log(text):
        flat = " ⏎ ".join(color_re.sub("", str(text or "")).split("\n"))
        mm_trace.append(time.strftime("%H:%M:%S", time.gmtime()) + " " + flat[:220])

    def mm_scan(text):
        """Найти «№ аккаунта: N» в сыром тексте (до clean(), чтобы пароль не маскировал число)."""
        if not mm["enabled"] or mm["account_id"] is not None or not text:
            return
        plain = color_re.sub("", str(text))
        found = account_re.search(plain)
        if found:
            mm["account_id"] = int(found.group(1))
            mm["line"] = next((ln.strip()[:200] for ln in plain.splitlines() if found.group(0) in ln), found.group(0))
            mm["stage"] = "done"

    def mm_menu_row(style, info):
        """Индекс строки «Статистика» в списке «Меню игрока» (как её считает движок) или None."""
        rows = str(info or "").replace("\r\n", "\n").split("\n")
        while rows and rows[-1] == "":
            rows.pop()
        if style == 5:
            rows = rows[1:]
        for index, row in enumerate(rows):
            if "статистик" in color_re.sub("", row).casefold():
                return index
        return None

    def clean(value):
        value = str(value or "").replace(account["password"], "[скрыто]")
        if proxy:
            value = value.replace(proxy, "[прокси скрыт]")
        return value[:1800]

    def set_screen(key, text, choices=()):
        with lock:
            screen[key] = clean(text)
            buttons[key] = [clean(choice) for choice in choices if choice][:50]

    def strings(value, depth=0):
        if depth > 4:
            return []
        if isinstance(value, str):
            return [clean(value)] if value.strip() else []
        if isinstance(value, dict):
            result = []
            for key, item in list(value.items())[:30]:
                if str(key).lower() not in {"password", "pass", "token", "email", "secret", "auth"}:
                    result.extend(strings(item, depth + 1))
            return result[:20]
        if isinstance(value, list):
            return [text for item in value[:20] for text in strings(item, depth + 1)][:20]
        return []

    def looks_like_server_queue(message):
        plain = re.sub(r"\\{[0-9A-Fa-f]{6,8}\\}", "", str(message or "")).casefold()
        markers = (
            "queue", "in queue", "position in queue", "waiting queue",
            "очеред", "в очереди", "место в очереди", "ожидайте своей очереди",
            "сервер заполнен", "server is full", "server full", "please wait",
        )
        return any(marker in plain for marker in markers)

    @emitter.on("onShowChat", sync=True)
    def on_chat(api, message):
        nonlocal server_queue, server_queue_text
        with lock:
            if story_mode:
                menus.progress.message(message)
            mm_scan(message)
            if looks_like_server_queue(message):
                server_queue = True
                server_queue_text = clean(message)[:300]
                note("Сервер сообщил об очереди: " + server_queue_text)
            elif server_queue and any(token in str(message or "").casefold()
                                      for token in ("добро пожал", "welcome", "успеш", "вы вошли")):
                server_queue = False
                server_queue_text = None
                note("Ожидание очереди завершено")
            if mm["enabled"] and mm["sent"] and mm["account_id"] is None:
                mm_log("ЧАТ " + str(message))
            recent_text.append("Чат: " + clean(message))

    def observe_food_offer(text):
        if kiosk_run is not None:
            kiosk_run.receive_food_notice(text)
            if analysis is not None and kiosk_run.food_notice_at is not None:
                analysis.offer_seen()

    @emitter.on("OnGameText", sync=True)
    def on_game_text(api, style, duration, text):
        with lock:
            if story_mode:
                menus.progress.game_text(text)
            recent_text.append("GameText: " + clean(text))
            if text:
                interaction_reply.observe("game_text", style, "сообщение", clean(text)[:120], menu=False)
            observe_food_offer(text)

    @emitter.on("onShowDialog", sync=True)
    def on_dialog(api, dialog_id, style, title, info, button1, button2):
        if analysis is not None:
            analysis.dialog(dialog_id, style, title)
        set_screen("Диалог", f"{title or ''}\n{info or ''}", (button1, button2))
        with lock:
            if story_mode:
                menus.shown(dialog_id, style, title, info, button1, button2)
            if dialog_id not in (None, -1, 65535) and (title or info or button1 or button2):
                interaction_reply.observe("dialog", dialog_id, "открытие", clean(title or "Диалог")[:120])
            if mm["enabled"] and mm["account_id"] is None:
                mm_log(f"ДИАЛОГ id={dialog_id} style={style} [{title}] {info}")
                mm_scan(f"{title or ''}\n{info or ''}")
                if mm["account_id"] is not None and mm["stats_text"] is None:
                    mm["stats_text"] = color_re.sub("", f"{title or ''}\n{info or ''}")
                if mm["account_id"] is None and mm["sent"] and style in (2, 4, 5):
                    row = mm_menu_row(style, info)
                    if row is not None:
                        mm["select_row"] = row
                        note(f"Меню получено: выбираю «Статистика» (строка {row + 1})")

    @emitter.on("OnShowTextDraw", sync=True)
    def on_textdraw(api, textdraw_id, info):
        with lock:
            textdraws[textdraw_id] = (clean(info.get("text")), bool(info.get("selectable")))
            if story_mode:
                observe_food_offer(info.get("text"))
            if info.get("selectable"):
                interaction_reply.observe("textdraw", textdraw_id, "кнопка",
                                          clean(info.get("text") or "TextDraw")[:120])

    @emitter.on("OnTextDrawSetString", sync=True)
    def on_textdraw_update(api, textdraw_id, text):
        with lock:
            if textdraw_id in textdraws:
                textdraws[textdraw_id] = (clean(text), textdraws[textdraw_id][1])
                if story_mode:
                    observe_food_offer(text)

    @emitter.on("onHideTextDraw", sync=True)
    def on_textdraw_hide(api, textdraw_id):
        with lock:
            textdraws.pop(textdraw_id, None)

    @emitter.on("onNpcDialog", sync=True)
    def on_npc(api, name, text, model, choices):
        nonlocal tutorial_npc
        labels = [f"{item.get('text') or '(без названия)'} (ID {item.get('key')})"
                  for item in choices if isinstance(item, dict)]
        set_screen("NPC", f"{name}\n{text}", labels)
        with lock:
            interaction_reply.observe("npc", InterfaceID.NPC_DIALOG, "диалог", clean(name or "NPC")[:120])
            npc_keys.clear()
            npc_keys.update(item["key"] for item in choices if isinstance(item, dict) and type(item.get("key")) is int)
            tutorial_npc = (name, text, choices)
            if tutorial:
                tutorial_trace.append(clean("NPC: " + str(name) + " | " + " | ".join(labels))[:400])

    @emitter.on("onDialogNPC", sync=True)
    def on_npc_line(api, duration, text, origin):
        set_screen("Реплика NPC", text)

    @emitter.on("onNotification", sync=True)
    def on_notification(api, text, button, has_button):
        set_screen("Уведомление", text, (button,) if has_button else ())
        if (shop_visit and menus.stage == "drive_shop" and not shop_visit.inside
                and normalize(text).replace("ё", "е").rstrip(".") == "прогресс сохранен"):
            pos = world_point(api.getbotposition())
            if pos and math.dist(pos, shop_visit.door) <= 3:
                shop_visit.progress_saved = True
                menus.shop_progress = True

    @emitter.on("onCallNotification", sync=True)
    def on_call_notification(api, header, text, button, notification_type):
        set_screen("Боковое уведомление", f"{header}\n{text}", (button,))

    @emitter.on("OnFreeze", sync=True)
    def on_freeze(api, value):
        nonlocal frozen
        with lock:
            frozen = bool(value)

    @emitter.on("OnSetCheckpoint", sync=True)
    def on_checkpoint(api, x, y, z, radius):
        nonlocal checkpoint
        with lock:
            checkpoint = [x, y, z, radius]
            if story_mode:
                story_gps_feed.set_checkpoint(checkpoint)
            if tutorial:
                tutorial_trace.append(f"Checkpoint: {checkpoint}")

    @emitter.on("OnDisableCheckpoint", sync=True)
    def on_checkpoint_off(api):
        nonlocal checkpoint
        with lock:
            checkpoint = None
            if story_mode:
                story_gps_feed.set_checkpoint(None)

    @emitter.on("OnSetRaceCheckpoint", sync=True)
    def on_race_checkpoint(api, checkpoint_type, position, next_position, radius):
        nonlocal race_checkpoint
        with lock:
            race_checkpoint = {"type": checkpoint_type, "position": list(position),
                               "next": list(next_position), "radius": radius}
            if story_mode:
                story_gps_feed.set_race(race_checkpoint)
            if tutorial:
                tutorial_trace.append(f"RaceCheckpoint: {race_checkpoint}")

    @emitter.on("OnDisableRaceCheckpoint", sync=True)
    def on_race_checkpoint_off(api):
        nonlocal race_checkpoint
        with lock:
            race_checkpoint = None
            if story_mode:
                story_gps_feed.set_race(None)

    @emitter.on("onSetMapIcon", sync=True)
    def on_map_icon(api, icon_id, xyz, marker_type, style):
        with lock:
            marker = {"position": list(xyz), "type": marker_type, "style": style}
            if tutorial and map_icons.get(icon_id) != marker:
                tutorial_trace.append(f"MapIcon {icon_id}: {marker}")
            map_icons[icon_id] = marker
            if story_mode:
                story_gps_feed.set_icon(icon_id, marker)

    @emitter.on("onRemoveMapIcon", sync=True)
    def on_map_icon_off(api, icon_id):
        with lock:
            map_icons.pop(icon_id, None)
            if story_mode:
                story_gps_feed.set_icon(icon_id, None)

    @emitter.on("OnOpenInventory", sync=True)
    def on_inventory(api, items, skin):
        nonlocal inventory
        with lock:
            # Only the full onReceiveJSON event includes inventory type and close state.
            inventory = clean(json.dumps(items, ensure_ascii=False))

    @emitter.on("onRewardList", sync=True)
    def on_story_rewards(api, rewards):
        with lock:
            if story_mode and menus.stage == "gift":
                menus.rewards = list(rewards) if isinstance(rewards, list) else []

    @emitter.on("CaseMenuOpen", sync=True)
    def on_story_cases(api, available_cases):
        with lock:
            if story_mode and menus.stage == "gift":
                # PyRakBR emits the ownership counts just before the full menu.
                # Only the latter carries the title, price and currency.
                menus.cases = []
                if isinstance(available_cases, list):
                    menus.progress.case_menu(available_cases)
                menus.prizes = []

    @emitter.on("CaseRewardOpen", sync=True)
    def on_story_prizes(api, prize_ids):
        with lock:
            if story_mode and menus.stage == "gift":
                menus.prizes = list(prize_ids) if isinstance(prize_ids, list) else []
                menus.progress.case_result(menus.prizes)

    @emitter.on("OnCoordMoveEnd", sync=True)
    def on_move_end(api, movement, state):
        nonlocal arrival_interaction
        movement_id = movement.get("movement_id") if isinstance(movement, dict) else movement
        with lock:
            note("Движение завершено: " + clean(state))
            if arrival_interaction is not None and movement_id == arrival_interaction["movement"]:
                if state == "arrived":
                    arrival_interaction["ready"] = True
                else:
                    arrival_interaction = None
            if tutorial:
                tutorial_trace.append("Движение завершено: " + clean(state))

    def send_interaction(api, target, source, method="interact", nearby=()):
        with lock:
            request_record = interaction_reply.start(target, source, method, nearby)
            ticket = analysis.begin(source, method, target) if analysis is not None else None
        try:
            action = api.SendPickup if method == "pickup" else api.pickup_interact
            if action(target) is False:
                raise ValueError("Игровой движок отклонил нажатие")
            if analysis is not None:
                analysis.finish(ticket, True)
        except Exception:
            with lock:
                interaction_reply.fail(request_record, "Игровой движок не принял нажатие")
                if analysis is not None:
                    analysis.finish(ticket, False)
            raise

    def send_kiosk_request(api, action, pickup_id):
        method = "pickup" if action == "pickup" else "interact"
        if story_mode and method == "pickup":
            row = api.getallpickups().get(pickup_id)
            target = world_point([row.get(k) for k in "xyz"]) if isinstance(row, dict) else None
            if not target or not sync_standing(api, target, 1.5, inside=False):
                return False
            if api.getallpickups().get(pickup_id) != row:
                return False
        rpc = "picked_up_pickup" if method == "pickup" else "picked_up_interact"
        label = "repeat" if action == "interact_after_guide" else action
        transport_diagnostics.watch(PacketBuilder.rpc_build(rpc, pickup_id),
                                    f"kiosk_{label}_{pickup_id}")
        send_interaction(api, pickup_id, "Ларёк", method)

    def manual_interaction(api, target=None):
        with lock:
            in_game = spawn_options is None and (world_seen or spawn_queued or server_position is not None)
            blocked = frozen is True
        if not in_game or world_point(api.getbotposition()) is None:
            raise ValueError("Персонаж ещё не появился в игре")
        if blocked:
            raise ValueError("Игра сейчас блокирует управление персонажем")
        nearby = nearby_interaction_points(api)
        if target is not None and (type(target) is not int or not any(row["id"] == target for row in nearby)):
            raise ValueError("Эта точка больше не видна рядом с персонажем")
        send_interaction(api, CONTEXT_INTERACTION if target is None else target,
                         "Управление", nearby=nearby)

    @emitter.on("onQuestTask", sync=True)
    def on_quest(api, text):
        nonlocal tutorial_seen, tutorial_quest_active
        nonlocal approach_after_scene, tutorial_task, last_task_key, kiosk_run, tutorial_npc, slava_stand
        nonlocal tutorial_walk_attempted, tutorial_walk_state, next_label_scan
        nonlocal story_started, tutorial_interaction_attempted, tutorial_last_point, tutorial_npc_answered
        set_screen("Задание", text)
        with lock:
            task = clean(text)
            task_key = normalize(task)
            if story_mode and not task_key:
                tutorial_task = None
                tutorial_quest_active = False
                menus.hide()
                return
            if task_key:
                if tutorial and task_key != last_task_key:
                    if tutorial_npc and tutorial_npc[:2] == tutorial_npc_answered:
                        tutorial_npc = None
                        npc_keys.clear()
                    next_label_scan = 0.0
                    if (kiosk_run and kiosk_run.recorded and slava_stand is None
                            and task_key == "вернуться к дяде славе"):
                        slava_stand = KIOSK_START
                    kiosk_run = KioskRun(slava_stand, send_kiosk_request, story=story_mode) if task_key == KIOSK_TASK else None
                    if kiosk_run is not None and kiosk_v4:
                        transport_diagnostics.begin_kiosk()
                    analysis.quest(kiosk_run is not None)
                last_task_key = task_key
                if task_key != APPROACH_TASK:
                    approach_after_scene = False
            if task_key != normalize(tutorial_task) and not (
                    kiosk_run is not None and tutorial_walk_state == "manual_stage" and not tutorial_task):
                if tutorial:
                    tutorial_trace.append("Задание: " + task)
                if task_key == APPROACH_TASK:
                    next_label_scan = 0.0
                    nearby_labels.clear()
                tutorial_walk_attempted = False
                tutorial_walk_state = "waiting_checkpoint"
                tutorial_interaction_attempted = False
                tutorial_last_point = None
                tutorial_npc_answered = None
            if story_mode:
                story_guard.observe(task)
                stage = story_guard.snapshot()["stage_id"] if story_guard.allowed else None
                menus.enter(stage)
                story_gps_feed.enter(stage)
                mine_adapter.enter(story_started and story_guard.allowed and story_guard.snapshot()["stage_id"] == "uniform")
                if story_guard.blocked:
                    tutorial_trace.append(story_guard.blocked)
                    tutorial_walk_state = "story_order_blocked"
                elif story_guard.unmapped:
                    tutorial_walk_state = "story_unknown_task"
            if story_mode and not story_started:
                story_started = story_guard.allowed and menus.stage in ("approach", "kiosk")
                if story_started and menus.stage == "kiosk":
                    tutorial_trace.append("Сервер подтвердил этап киоска при входе существующим персонажем")
                if not story_started:
                    tutorial_walk_state = "start_required"
            tutorial_quest_active = " ".join(str(text).casefold().split()) == "подойти к дяде славе"
            if tutorial_quest_active:
                tutorial_seen = True

            tutorial_task = task

    def safe_interface_value(value, depth=0):
        if depth > 12:
            return "[ограничение вложенности]"
        if isinstance(value, dict):
            return {
                str(key).replace(account["password"], "[скрыто]"): (
                    "[скрыто]" if str(key).casefold() in
                    {"password", "pass", "token", "email", "secret", "auth", "authorization", "pwd", "p"}
                    else safe_interface_value(item, depth + 1)
                )
                for key, item in list(value.items())[:100]
            }
        if isinstance(value, list):
            return [safe_interface_value(item, depth + 1) for item in value[:100]]
        if isinstance(value, str):
            return value.replace(account["password"], "[скрыто]")[:1800]
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if str(value) == account["password"]:
                return "[скрыто]"
        return value

    @emitter.on("onReceiveRPC", sync=True)
    def on_unknown_rpc(api, rpc_id, payload):
        if analysis is not None and type(rpc_id) is int and isinstance(payload, (bytes, bytearray, memoryview)):
            analysis.rpc(rpc_id, len(payload), rpc_id in RPC_PARSERS)
        if not tutorial or type(rpc_id) is not int or rpc_id in RPC_PARSERS:
            return
        with lock:
            size = len(payload)
            key = (rpc_id, size)
            if key not in unknown_rpcs:
                if len(unknown_rpcs) >= 30:
                    unknown_rpcs.pop(next(iter(unknown_rpcs)))
                unknown_rpcs[key] = {"id": rpc_id, "bytes": size, "count": 0}
            item = unknown_rpcs[key]
            item["count"] += 1
            item["last"] = time.strftime("%H:%M:%S", time.gmtime())

    @emitter.on("onSendJSON", key=InterfaceID.CINEMATIC, sync=True)
    def on_cinematic_stop_queued(api, interface_id, data):
        if tutorial and data == {"t": 1}:
            transport_diagnostics.mark("cinematic_stop", "queued_at")

    @emitter.on("onSendJSON", key=KIOSK_GUIDE_INTERFACE, sync=True)
    def on_guide_queued(api, interface_id, data):
        if kiosk_run is not None and data == {"c": 1}:
            transport_diagnostics.mark("kiosk_guide_87", "queued_at")

    @emitter.on("onSendJSON", key=InterfaceID.SHOP_FOOD, sync=True)
    def on_food_queued(api, interface_id, data):
        if (kiosk_run is not None and isinstance(data, dict) and data.get("t") == 1
                and type(data.get("r")) is int):
            transport_diagnostics.mark(f"kiosk_food_{data['r']}", "queued_at")

    # PyRakBR calls onReceivePacket before attempting to decode the interface JSON.
    @emitter.on("onReceivePacket", key=0x1B, sync=True)
    def on_interface_packet(api, packet_id, payload):
        if len(payload) < 2:
            return
        interface_id = int.from_bytes(payload[:2], "little")
        if analysis is not None and interface_id not in private_interfaces:
            analysis.packet(interface_id, InterfaceID)
        with lock:
            tracking = interaction_reply.active()
            if tracking and interface_id not in private_interfaces:
                interaction_reply.observe_wire(interface_id, len(payload))
            current = kiosk_run
            if interface_id != InterfaceID.SHOP_FOOD or (not tracking and current is None):
                return
            if current is not None:
                current.menu_packets += 1
        rows = decode_food_rows(payload)
        if rows and current is kiosk_run:
            on_ui(api, InterfaceID.SHOP_FOOD, rows)

    @emitter.on("onReceiveJSON", sync=True)
    def on_ui(api, interface_id, data):
        nonlocal tutorial_quest_active, tutorial_task, tutorial_npc
        nonlocal tutorial_walk_attempted, tutorial_walk_state
        if interface_id == InterfaceID.SHOP_FOOD and isinstance(data, list):
            data = {"items": data}
        if interface_id == InterfaceID.AUTH or not isinstance(data, dict):
            return
        if story_mode:
            mine_adapter.receive(api, interface_id, data)
        if tutorial and interface_id == InterfaceID.CINEMATIC:
            transport_diagnostics.cinematic_update({"o": data.get("o"), "c": data.get("c"),
                                                    "ur": clean(data.get("ur"))})
        names = {InterfaceID.NPC_DIALOG: "NPC", InterfaceID.DIALOG_NPC: "Реплика NPC",
                 InterfaceID.NOTIFICATION: "Уведомление", InterfaceID.CALL_NOTIFICATION: "Боковое уведомление",
                 InterfaceID.QUEST_TASK: "Задание", InterfaceID.CINEMATIC: "Катсцена",
                 InterfaceID.DIALOG_MENU: "Диалог", InterfaceID.SHOP_FOOD: "Меню еды",
                 InterfaceID.REWARD: "Награды", InterfaceID.INVENTORY: "Инвентарь",
                 InterfaceID.CASES: "Кейсы", getattr(InterfaceID, "DONATE_MENU", 22): "Донат-меню"}
        if mm["enabled"] and mm["account_id"] is None and mm["sent"]:
            with lock:
                mm_scan(json.dumps(data, ensure_ascii=False))
        with lock:
            if story_mode:
                if menus.stage == "drive_style" and interface_id == InterfaceID.NOTIFICATION:
                    menus.garage.progress(data, api.getbotposition(), transport.driving_assigned(api))
                menus.receive(interface_id, data, InterfaceID)
                if interface_id == KIOSK_GUIDE_INTERFACE:
                    names[interface_id] = "Сюжетная подсказка"
            if kiosk_run is not None and interface_id == InterfaceID.NOTIFICATION:
                kiosk_run.receive_notification(data)
            if (kiosk_run is not None and interface_id == InterfaceID.CALL_NOTIFICATION
                    and data.get("o") == 1):
                observe_food_offer(data.get("s"))
            if (kiosk_run is not None and interface_id == KIOSK_GUIDE_INTERFACE
                    and (not story_mode or data.get("c") == 1 or str(data.get("id")) == str(FOOD_GUIDE_ID))):
                guide_event = kiosk_run.receive_guide(data)
                if guide_event:
                    tutorial_trace.append(clean(guide_event))
                if guide_event or (kiosk_run.guide_open and set(data) == {"o", "id"}
                                   and data["o"] == 1 and data["id"] == kiosk_run.guide_id):
                    names[interface_id] = "Подсказка у киоска"
            tracking = interaction_reply.active() and interface_id not in private_interfaces
            if tracking:
                interaction_reply.observe_json(interface_id, data, names.get(interface_id), clean,
                                               background=interface_id in background_interfaces)
            if kiosk_run is not None and interface_id == InterfaceID.SHOP_FOOD:
                kiosk_run.receive(data)
                if kiosk_run.open:
                    tutorial_walk_attempted = True
                    if tutorial_walk_state != "manual_stage":
                        tutorial_walk_state = "kiosk_menu_open"
                    rows = kiosk_run.rows
                    tutorial_trace.append("Киоск · " + (f"получено строк меню {len(rows)}" if rows is not None
                                           else "получено меню без списка блюд"))
                elif kiosk_run.closed:
                    tutorial_trace.append("Киоск · меню закрыто")
            if analysis is not None and interface_id not in private_interfaces:
                analysis.ui(interface_id, data, InterfaceID, kiosk_run)
            if tutorial and interface_id == InterfaceID.DIALOG_MENU and data.get("c") == 1 and data.get("o") != 1:
                last_dialog = api.GetDialog()
                if isinstance(last_dialog, dict):
                    story_actions.answered_dialog = dict(last_dialog)
            if ((interface_id == KIOSK_GUIDE_INTERFACE and interface_id in names)
                    or interface_id in (InterfaceID.QUEST_TASK, InterfaceID.CINEMATIC,
                                InterfaceID.DIALOG_MENU, InterfaceID.NPC_DIALOG,
                                InterfaceID.DIALOG_NPC)
                    or (tracking and interface_id in names)
                    or (tutorial and interface_id in (InterfaceID.SHOP_FOOD, InterfaceID.REWARD,
                                                      InterfaceID.NOTIFICATION, InterfaceID.CALL_NOTIFICATION,
                                                      InterfaceID.INVENTORY, InterfaceID.CASES,
                                                      getattr(InterfaceID, "DONATE_MENU", 22)))):
                payload = json.dumps(safe_interface_value(data), ensure_ascii=False, separators=(",", ":"))
                if len(payload) > 2400:
                    payload = payload[:2400] + " … [сокращено]"
                event = {"id": interface_id, "name": names[interface_id], "json": payload}
                if not interface_events or any(interface_events[-1][key] != value for key, value in event.items()):
                    event["time"] = time.strftime("%H:%M:%S", time.gmtime())
                    interface_events.append(event)
            # Preserve structural diagnostics for unrecognized interfaces separately.
            # Do not log arbitrary values: unknown payloads may contain private data.
            if tutorial and last_task_key and interface_id not in names:
                keys = [clean(key)[:40] for key in list(data)[:30]]
                flags = {key: data[key] for key in ("o", "c", "t")
                         if type(data.get(key)) in (int, bool) and data[key] in range(256)
                         and str(data[key]) != account["password"]}
                summary = {"stage": menus.stage if story_mode else None, "keys": keys, "flags": flags}
                event = {"id": interface_id, "name": "Неизвестный интерфейс (структура)",
                         "json": json.dumps(summary, ensure_ascii=False, separators=(",", ":"))}
                if not interaction_events or any(interaction_events[-1][key] != value for key, value in event.items()):
                    event["time"] = time.strftime("%H:%M:%S", time.gmtime())
                    interaction_events.append(event)
            closed = data.get("c") == 1 and data.get("o") != 1
            if story_mode and interface_id in (InterfaceID.QUEST_TASK, InterfaceID.NPC_DIALOG):
                closed = closed or data.get("o") == 0
            if closed and interface_id in names:
                if interface_id == InterfaceID.QUEST_TASK:
                    tutorial_quest_active = False
                    tutorial_task = None
                    if story_mode:
                        menus.hide()
                if interface_id == InterfaceID.NPC_DIALOG:
                    npc_keys.clear()
                    tutorial_npc = None
                screen.pop(names[interface_id], None)
                buttons.pop(names[interface_id], None)
            if interface_id not in names or interface_id in (InterfaceID.CINEMATIC, InterfaceID.DIALOG_MENU):
                values = strings(data)
                if values:
                    unknown_ui.append(f"Интерфейс {interface_id}: " + " | ".join(values)[:1800])

    def note(message):
        events.append(message)

    def record_failure(code, stage, reason):
        nonlocal network_failure, last_failure
        with lock:
            network_failure = code
            last_failure = {"code": code, "stage": clean(stage), "reason": clean(reason)}
            note(f"{code}: {last_failure['stage']} — {last_failure['reason']}")

    @emitter.on("onHandshakeFailed", sync=True)
    def on_handshake_failed(api, stage, reason, ip, port):
        if stage == "transport":
            code = "transport_error"
            if proxy:
                reason = "Ошибка транспорта при подключении через прокси"
        elif stage == "invalid_password":
            code = "connection_rejected"
        elif str(reason).lower().startswith("no "):
            code = "handshake_timeout"
            if game_proxy is not None and stage == "open_connection_reply":
                reason = "Сервер не подтвердил подключение через SOCKS5."
            elif direct_ping is not None and stage == "open_connection_reply":
                reason = f"Сервер не подтвердил прямое подключение. HTTP — {direct_ping.status}"
        else:
            code = "connection_failed"
        record_failure(code, stage, reason)

    @emitter.on("onKick", sync=True)
    def on_kick(api, reason_code):
        reasons = {1: "Несовместимая версия", 2: "Ник уже подключён",
                   3: "Несовместимая версия мода", 4: "Нет свободных слотов"}
        record_failure("connection_rejected", "CONNECTION_REJECTED",
                       f"{reason_code}: {reasons.get(reason_code, 'Неизвестный код отказа')}")

    @emitter.on("onServerTimeout", sync=True)
    def on_server_timeout(api, elapsed, timeout):
        record_failure("server_timeout", "receive", f"Нет пакетов {elapsed:.1f} с (лимит {timeout:.1f} с)")

    @emitter.on("onconnect", sync=True)
    def on_connected(api):
        nonlocal network_failure, last_failure, world_seen, arrival_interaction
        with lock:
            network_failure = last_failure = None
            world_seen = False
            arrival_interaction = None
            interaction_reply.reset()
            if analysis is not None:
                analysis.reconnect()
            note("INIT_GAME получен: сетевое соединение установлено")

    @emitter.on("onReceiveJSON", key=InterfaceID.SPAWN_SELECT, sync=True)
    def on_spawn_menu(api, interface_id, data):
        nonlocal spawn_options
        if not isinstance(data, dict):
            return
        with lock:
            if data.get("c") == 1:
                spawn_options = None
                note("Меню спавна закрыто сервером")
            elif isinstance(data.get("m"), list):
                spawn_options = data["m"]
                note("Получено меню выбора спавна")

    @emitter.on("onSpawn", sync=True)
    def on_spawn(api):
        nonlocal spawn_queued, spawn_options, spawn_number, nearby_labels, next_label_scan, approach_after_scene
        nonlocal tutorial_walk_attempted, tutorial_walk_state, tutorial_last_point, tutorial_interaction_attempted
        nonlocal arrival_interaction, frozen
        with lock:
            # Some servers never emit OnFreeze for an already unlocked spawn.
            if story_mode and frozen is None:
                players = getattr(getattr(api, "session", None), "players", None)
                state = getattr(getattr(players, "bot", None), "frozen", None)
                if type(state) is bool:
                    frozen = state
            # An intro can arrive before the first spawn. Never carry it over to a respawn.
            if spawn_queued:
                approach_after_scene = False
            spawn_number += 1
            spawn_queued = True
            spawn_options = None
            arrival_interaction = None
            nearby_labels = []
            next_label_scan = 0.0
            if normalize(tutorial_task) == APPROACH_TASK:
                tutorial_walk_attempted = tutorial_interaction_attempted = False
                tutorial_walk_state = "waiting_checkpoint"
                tutorial_last_point = None
            note("Движок отправил RPC_SPAWN и запустил синхронизацию")

    @emitter.on("OnSetPosition", sync=True)
    def on_position(api, x, y, z):
        nonlocal server_position
        with lock:
            server_position = [x, y, z]
            note("Сервер прислал координаты")
        # Stopping a route can synchronously call on_move_end, which takes lock.
        if story_mode:
            recording.on_transfer(api, position=world_point((x, y, z)))

    @emitter.on("OnSetInterior", sync=True)
    def on_interior(api, interior_id):
        if story_mode:
            recording.on_transfer(api, interior=interior_id)

    @emitter.on("onRegistrationState", sync=True)
    def on_registration(api, state):
        with lock:
            note("Авторизация: " + str(state))

    @emitter.on("onCinematic", sync=True)
    def on_cinematic(api, name):
        nonlocal approach_after_scene, tutorial_seen
        with lock:
            if str(name).casefold().startswith("cin_ftue"):
                tutorial_seen = True
            # A later story scene must never redirect an active task to the spawn.
            approach_after_scene = last_task_key in (None, APPROACH_TASK)
            screen["Катсцена"] = clean(name) or "(без названия)"
            note("Запрошено закрытие катсцены")
            if tutorial:
                tutorial_trace.append("Катсцена · " + screen["Катсцена"][:100])

    @emitter.on("disconnect", sync=True)
    def on_disconnect(api):
        nonlocal spawn_options, spawn_queued, server_position, network_failure, last_failure
        nonlocal tutorial_seen, tutorial_quest_active, tutorial_skip_attempted, tutorial_skip_error
        nonlocal tutorial_confirmation_attempted, tutorial_confirmation_sent
        nonlocal approach_after_scene
        nonlocal tutorial_task, tutorial_walk_attempted, tutorial_walk_state
        nonlocal tutorial_interaction_attempted
        nonlocal tutorial_last_point, tutorial_npc, tutorial_npc_answered
        nonlocal frozen, checkpoint, inventory, character, control_result, players_view
        nonlocal race_checkpoint, nearby_labels, nearby_pickups, pickup_scan, next_label_scan, world_seen
        nonlocal story_disconnected, last_task_key, kiosk_run, slava_stand, arrival_interaction
        with lock:
            kiosk_run = slava_stand = None
            if analysis is not None:
                analysis.reconnect()
            interaction_reply.reset()
            arrival_interaction = None
            if story_mode:
                menus.enter(None)
                story_disconnected = True
                story_actions.disconnect()
                mine_adapter.disconnect()
                story_gps_feed.enter(None)
            world_seen = False
            last_task_key = None
            if walker is not None:
                walker.reset()
            frozen = checkpoint = inventory = character = control_result = players_view = None
            race_checkpoint = None
            map_icons.clear()
            nearby_labels = []
            nearby_pickups = []
            pickup_scan = None
            next_label_scan = 0.0
            npc_keys.clear()
            approach_after_scene = False
            tutorial_seen = False
            tutorial_quest_active = False
            tutorial_skip_attempted = False
            tutorial_skip_error = False
            tutorial_confirmation_attempted = False
            tutorial_confirmation_sent = False
            tutorial_task = None
            tutorial_walk_attempted = False
            tutorial_interaction_attempted = False
            transport_diagnostics.clear()
            tutorial_walk_state = "waiting_checkpoint"
            tutorial_last_point = tutorial_npc = tutorial_npc_answered = None
            if network_failure is None:
                network_failure = "disconnected"
                last_failure = {"code": "disconnected", "stage": "receive",
                                "reason": "Получено уведомление сервера об отключении"}
            spawn_options = None
            spawn_queued = False
            server_position = None
            screen.clear()
            buttons.clear()
            textdraws.clear()
            recent_text.clear()
            unknown_ui.clear()
            note("Соединение закрыто")

    def stop(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    def manual_control_pending():
        if not control_request.exists():
            return False
        try:
            return json.loads(control_request.read_text()).get("action") != "scheduled_chat"
        except (OSError, ValueError, AttributeError):
            return True

    def update_approach(api, auth_state, manual):
        """Only a fresh spawn may move before a task. It cannot unlock story actions."""
        nonlocal tutorial_walk_attempted, tutorial_walk_state, next_label_scan
        with lock:
            generation = spawn_number
            task_at_start = normalize(tutorial_task)
            first = task_at_start == APPROACH_TASK
            # The quest HUD may be hidden during a movie. A known path can
            # resume without it, but interaction still requires the live task.
            intro = (spawn_queued and not task_at_start
                     and (approach_after_scene or (tutorial and last_task_key is None)))
            enabled = not story_disconnected and (first or intro)
            if story_mode and last_task_key is not None:
                enabled = enabled and story_started and story_guard.allowed
            pause = None
            if (auth_state not in ("authenticated", "submitted") or spawn_options is not None
                    or not (spawn_queued or server_position is not None)):
                pause = "Жду появления в игре"
            elif tutorial_npc or npc_keys:
                pause = "Открыт диалог NPC"
            elif tutorial_walk_state == "npc_answered":
                pause = "Ответ отправлен, жду новое задание"
            elif tutorial_interaction_attempted:
                pause = ("Ошибка взаимодействия" if tutorial_walk_state == "interaction_failed"
                         else "Взаимодействие отправлено, жду диалог")
            elif frozen is True:
                pause = "Управление заблокировано сервером"
            elif walker is not None and walker.walking:
                pause = "Жду окончания прогулки"
            manual = manual or tutorial_walk_state == "manual_stage"
        # A separate cinematic close event is optional. Actual server freezes
        # and dialogs still pause the route until control returns.
        if enabled and not pause and not slava_dialog_allows_interaction(api.GetDialog()):
            pause = "Открыт диалог"

        # MoveToCoord and StopMoveToCoord can call on_move_end synchronously.
        arrived = approach.arrived
        line = approach.tick(api, spawn=generation, enabled=enabled, manual=manual, pause=pause)
        with lock:
            if generation != spawn_number or task_at_start != normalize(tutorial_task):
                # The event thread has already reset the new stage's flags.
                return True
            if line:
                tutorial_trace.append(line)
            if approach.arrived and not arrived:
                nearby_labels.clear()
                next_label_scan = 0.0
            if (approach.route and tutorial_walk_state in
                    ("waiting_checkpoint", "walk_started", "walk_failed")):
                tutorial_walk_attempted = True
                if approach.failed:
                    tutorial_walk_state = "walk_failed"
                elif approach.manual:
                    tutorial_walk_state = "manual_stage"
                elif approach.move_id is not None or approach.arrived:
                    tutorial_walk_state = "walk_started"
        # A recorded route owns the entire approach, including gaps between
        # points. Otherwise keep the original checkpoint / map marker fallback.
        return enabled and not approach.allow_fallback

    def execute_control(api, auth_state):
        nonlocal control_result, players_view, arrival_interaction
        if not control_request.exists():
            return
        # Claim atomically so that a halt queued during processing survives.
        claimed = control_request.with_suffix(".processing")
        try:
            control_request.replace(claimed)
            job = json.loads(claimed.read_text())
        except (OSError, ValueError):
            return
        finally:
            claimed.unlink(missing_ok=True)
        try:
            if time.time() - job["time"] > 15:
                raise ValueError("Запрос устарел")
            if auth_state not in ("authenticated", "submitted"):
                raise ValueError("Авторизация ещё не завершена")
            action = job["action"]
            value = job.get("value")
            if action in ("chat", "scheduled_chat"):
                if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > 240:
                    raise ValueError("Некорректный текст")
                if levelup and value.strip().casefold().split()[0] == "/stopq":
                    raise ValueError("Level UP: пропуск обучения запрещён")
                if action == "scheduled_chat":
                    with lock:
                        confirmed = auth_state == "authenticated" or (auth_state == "submitted" and world_seen)
                    if not confirmed or value.lstrip().startswith("/"):
                        raise ValueError("Автотекст недоступен: нужен подтверждённый вход и обычный текст")
                api.sendchat(value)
                result = "Автотекст передан движку" if action == "scheduled_chat" else "Сообщение передано движку"
            elif action in ("walk", "walk_interact"):
                if group_session and (not world_seen or spawn_options is not None):
                    raise ValueError("Персонаж ещё не появился в игре")
                destination = world_point(value)
                if destination is None:
                    raise ValueError("Некорректные координаты")
                with lock:
                    blocked = frozen
                    arrival_interaction = None
                if blocked is True:
                    raise ValueError("Сервер заблокировал управление")
                if api.getbotsyncstate() != "onfoot":
                    raise ValueError("Персонаж не пешком")
                position = world_point(api.getbotposition())
                if action == "walk_interact" and position is not None and math.dist(position, destination) <= 0.5:
                    manual_interaction(api)
                    result = "Персонаж уже у точки, кнопка передана движку"
                else:
                    options = {"randomization": 0} if action == "walk_interact" else {}
                    movement_id = api.MoveToCoord(*destination, mode="walk", stop_on_dialog=True, **options)
                    if group_session and (type(movement_id) is not int or movement_id <= 0):
                        raise ValueError("Движок не принял маршрут")
                    result = f"Движение запущено: ID {movement_id}"
                    if action == "walk_interact":
                        if type(movement_id) is not int or movement_id <= 0:
                            raise ValueError("Движок не принял маршрут")
                        with lock:
                            arrival_interaction = {"movement": movement_id, "destination": destination, "ready": False}
                        result = "Движение запущено, после прибытия бот нажмёт взаимодействие"
            elif action == "halt":
                with lock:
                    arrival_interaction = None
                result = "Движение остановлено" if api.StopMoveToCoord() else "Нет активного движения"
            elif action in ("interact", "interact_pickup"):
                with lock:
                    arrival_interaction = None
                if action == "interact_pickup" and type(value) is not int:
                    raise ValueError("Нужен ID игровой точки")
                manual_interaction(api, value if action == "interact_pickup" else None)
                result = "Кнопка взаимодействия передана движку"
            elif action == "players":
                names = api.getallplayers()
                nearby = api.getplayers()
                with lock:
                    players_view = clean(f"Известно игроков: {len(names)}. В зоне стрима: {len(nearby)}.\n"
                                         + "\n".join(f"{pid}: {player.name}" for pid, player in list(nearby.items())[:30]))
                result = "Список игроков обновлён"
            elif action == "inventory":
                if not api.open_inventory():
                    raise ValueError("Инвентарь не запрошен")
                result = "Инвентарь запрошен; обновите просмотр"
            elif action == "npc":
                with lock:
                    offered = type(value) is int and value in npc_keys
                if not offered:
                    raise ValueError("NPC не предлагает эту кнопку")
                if story_mode:
                    with lock:
                        choices = tutorial_npc[2] if tutorial_npc else []
                        matches = [item for item in choices if isinstance(item, dict) and item.get("key") == value]
                    if len(matches) != 1 or not matches[0].get("text") or skip_label(matches[0]["text"]):
                        raise ValueError("Сюжет: запрещена кнопка пропуска или неподтверждённая кнопка")
                api.send_npc_dialog_response(value)
                result = "Ответ NPC передан движку"
            elif action == "textdraw":
                with lock:
                    offered = type(value) is int and value in textdraws and textdraws[value][1]
                if not offered:
                    raise ValueError("TextDraw не доступен для выбора")
                if story_mode:
                    with lock:
                        label = textdraws.get(value, ("", False))[0]
                    if not label or skip_label(label):
                        raise ValueError("Сюжет: запрещена кнопка пропуска или кнопка без текста")
                api.sendClickTextdraw(value)
                result = "Нажатие передано движку"
            elif action == "dialog":
                dialog = api.GetDialog()
                if not dialog or dialog.get("dialog_id") in (None, -1, 65535) or dialog.get("dialog_id") != job.get("dialog_id") or dialog.get("updated_at") != job.get("dialog_updated"):
                    raise ValueError("Диалог изменился или закрыт")
                style = dialog.get("dialog_style")
                if story_mode and any(skip_label(dialog.get(field)) for field in
                                      ("dialog_title", "dialog_button1", "dialog_button2", "dialog_info")):
                    raise ValueError("Сюжет: запрещён ответ на диалог пропуска")
                if value == -1:
                    sent = api.SendDialogResponse(r=0, i="")
                elif style in (2, 4, 5) and type(value) is int and value >= 0:
                    sent = api.SendDialogResponse(r=1, l=value)
                elif style == 0 and value == 0:
                    sent = api.SendDialogResponse(r=1, i="")
                else:
                    raise ValueError("Этот тип ответа не поддержан")
                if tutorial and sent:
                    story_actions.answered_dialog = dict(dialog)
                result = "Ответ диалогу передан движку" if sent else "Ответ не отправлен"
            else:
                raise ValueError("Неизвестное действие")
        except Exception as exc:
            result = "Действие не выполнено: " + (str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
        with lock:
            control_result = clean(result)
            note(control_result)

    def press_on_arrival(api, auth_state):
        nonlocal arrival_interaction, control_result
        with lock:
            arrival = arrival_interaction
            if arrival is None or not arrival["ready"]:
                return
            arrival_interaction = None
        try:
            position = world_point(api.getbotposition())
            if (auth_state not in ("authenticated", "submitted") or position is None
                    or api.getbotsyncstate() != "onfoot" or math.dist(position, arrival["destination"]) > 1):
                raise ValueError("Персонаж уже отошёл от указанной точки")
            manual_interaction(api)
            result = "Персонаж прибыл, кнопка передана движку"
        except Exception as exc:
            result = "Действие не выполнено: " + (str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
        with lock:
            control_result = clean(result)
            note(control_result)

    def save_and_refresh_stats(api):
        """Записать «Статистику игрока» в account.json и раз в STATS_REFRESH перечитать."""
        now = time.monotonic()
        with lock:
            text = mm["stats_text"] or (mm["line"] if mm["account_id"] is not None else None)
        if text is not None and not mm.get("stats_written"):
            fields = parse_stats(clean(text))
            saved = {"updated_at": time.strftime("%d.%m.%Y %H:%M:%S"), "account_number": mm["account_id"],
                     "fields": fields, "raw": clean(text)}
            try:
                data = read_account(profile)
                data["stats"] = saved
                data["account_number"] = mm["account_id"]
                write_account(profile, data)
                with lock:
                    mm["stats_written"] = True
                    mm["stats_saved"] = {"updated_at": saved["updated_at"], "fields": fields}
                    note("Статистика из /mm записана в account.json")
            except OSError as exc:
                with lock:
                    note("Ошибка записи account.json (" + type(exc).__name__ + ")")
            try:   # закрыть диалог статистики, чтобы он не мешал движению
                dialog = api.GetDialog()
                if dialog and dialog.get("dialog_id") not in (None, -1, 65535):
                    sent = api.SendDialogResponse(r=0, i="")
                    if tutorial and sent:
                        story_actions.answered_dialog = dict(dialog)
            except Exception:
                pass
        if mm["stage"] in ("done", "failed") and mm["refresh_at"] is None:
            mm["refresh_at"] = now + STATS_REFRESH
        elif mm["refresh_at"] is not None and now >= mm["refresh_at"]:
            with lock:
                mm.update(stage=None, ready_at=None, sent_at=None, attempts=0, select_row=None,
                          account_id=None, line=None, stats_text=None, stats_written=False,
                          refresh_at=None)
                note("Обновление статистики: повторный запрос /mm")

    last_report = None
    last_state = None
    last_progress = None
    last_snapshot_at = 0.0
    state_path = status.with_name("state.json")

    def report(state):
        nonlocal last_report, last_state, last_snapshot_at, world_seen, last_progress
        now = time.monotonic()
        approach_status = approach.status
        with lock:
            if approach.ready:
                prefix = f"Спавн {approach.route.number} · "
                if tutorial_npc:
                    approach_status = prefix + "Открыт диалог NPC"
                elif not tutorial:
                    approach_status = prefix + "У Дяди Славы · диалог вручную"
                elif tutorial_interaction_attempted:
                    approach_status = prefix + ("Ошибка взаимодействия" if tutorial_walk_state == "interaction_failed"
                                                else "Взаимодействие отправлено, жду диалог")
                elif not tutorial_task:
                    approach_status = prefix + "У точки Дяди Славы, жду задание"
                elif frozen is not False:
                    approach_status = prefix + "У точки Дяди Славы, жду разрешения на управление"
                elif not slava_interaction_ready(tutorial_task, map_icons, nearby_labels,
                                                  (character or {}).get("position"), approach.goal):
                    approach_status = prefix + "У точки Дяди Славы, жду именную надпись NPC"
            spawned_here = spawn_queued and (approach.route or
                (story_mode and world_point((character or {}).get("position")) is not None))
            if group_session:
                # A saved account may have no active tutorial. Require spawn and server position.
                world_seen = spawn_queued and spawn_options is None and world_point(server_position) is not None
            elif (state in ("authenticated", "submitted") and tutorial_task
                    and (server_position is not None or spawned_here)):
                world_seen = True
            in_world = state in ("authenticated", "submitted") and world_seen
            if last_task_key and last_task_key != APPROACH_TASK:
                approach_status = None
            action_status = ((approach_status or story_actions.status) if story_mode else
                             story_actions.status if kiosk_run is not None else None)
            if kiosk_run is not None and story_actions.stage != "kiosk":
                action_status = kiosk_run.status
            kiosk_summary = kiosk_run.describe() if kiosk_run is not None else None
            last_interaction = interaction_reply.snapshot()
            progress = (approach_status, action_status, tutorial_task, kiosk_summary, last_interaction,
                        (dict(menus.progress.receipts), dict(menus.progress.gift)) if story_mode else None,
                        control_result if group_session else None)
        summary = (state, in_world)
        changed = summary != last_state
        if changed:
            state_tmp = state_path.with_suffix(".tmp")
            state_tmp.write_text(json.dumps({"state": state, "in_world": in_world}, separators=(",", ":")))
            state_tmp.replace(state_path)
            last_state = summary
        elif progress == last_progress and now - last_snapshot_at < (5.0 if walker is not None else 3.0):
            return
        last_progress = progress
        last_snapshot_at = now
        tmp = status.with_suffix(".tmp")
        with lock:
            details = {"state": state, "in_world": in_world, "failure": last_failure, "spawn_options": spawn_options,
                       "tutorial_task": tutorial_task if tutorial or normalize(tutorial_task) == APPROACH_TASK else None,
                       "story_progress": story_guard.snapshot() if story_mode else None,
                       "story_hidden_task": story_guard.last_caption if story_mode and menus.hidden_at is not None else None,
                       "story_receipts": dict(menus.progress.receipts) if story_mode else None,
                       "story_gift": dict(menus.progress.gift) if story_mode else None,
                       "spawn_approach": approach_status,
                       "story_action_status": action_status,
                       "story_medkit": (story_actions.medkit.describe()
                                        if story_mode and story_actions.medkit else None),
                       "story_engine": (transport.engine_error or transport.engine_status) if story_mode else None,
                       "story_shop": shop_visit.snapshot() if shop_visit else None,
                       "story_kiosk": kiosk_summary,
                       "kiosk_version": 4 if kiosk_v4 else None,
                       "kiosk_target": kiosk_run.target_status if kiosk_run is not None else None,
                       "kiosk_guide": ({"id": kiosk_run.guide_id, "sent": kiosk_run.guide_close_sent,
                                        "mode": "Level UP" if story_mode else "Авто",
                                        "button": "food_hint_draw" in story_actions.sent,
                                        "bound": bool(kiosk_run.guide_position),
                                        "confirmed": kiosk_run.guide_close_confirmed}
                                       if kiosk_run is not None and kiosk_run.guide_id is not None else None),
                       "last_interaction": last_interaction,
                       "rpc_analysis": analysis.snapshot() if analysis is not None else None,
                       "previous_kiosk": analysis.previous() if analysis is not None else None,
                       "kiosk_menu_events": ([kiosk_run.menu_packets, kiosk_run.menu_events]
                                             if kiosk_run is not None else None),
                       "story_gps": story_gps_feed.snapshot() if story_mode else None,
                       "tutorial_trace": list(tutorial_trace) if tutorial else [],
                       "tutorial_transport": transport_diagnostics.snapshot() if tutorial else None,
                       "tutorial_interaction_check": slava_interaction_diagnostics(
                           tutorial_task, character, map_icons, nearby_labels, frozen, tutorial_walk_state,
                           tutorial_interaction_attempted, bool(npc_keys or tutorial_npc), approach
                       ) if tutorial else None,
                       "tutorial": ((tutorial_walk_state if tutorial_walk_attempted or (story_mode and not story_started and tutorial_task) else
                                     "waiting_checkpoint" if normalize(tutorial_task) in WALK_TASKS else
                                     "manual_stage" if tutorial_task else "waiting_quest") if tutorial else
                                    "skip_error" if tutorial_skip_error else
                                    "confirmation_sent" if tutorial_confirmation_sent else
                                    "confirmation_failed" if tutorial_confirmation_attempted else
                                    "skip_attempted" if tutorial_skip_attempted else "waiting_quest")
                                   if (mode == "auto" or levelup) and (tutorial or tutorial_seen) else None,
                       "levelup": walker.snapshot() if walker is not None else None,
                       "stats": mm["stats_saved"],
                       "mm_line": mm["line"], "mm_sent": mm["sent"], "mm_account_id": mm["account_id"],
                       "mm_stage": mm["stage"], "mm_attempts": mm["attempts"], "mm_trace": list(mm_trace),
                       "spawn_queued": spawn_queued, "position": server_position,
                       "events": list(events),
                       "character": character, "frozen": frozen, "checkpoint": checkpoint,
                       "race_checkpoint": race_checkpoint, "map_icons": dict(list(map_icons.items())[:30]),
                       "nearby_labels": nearby_labels, "nearby_pickups": nearby_pickups,
                       "pickup_scan": pickup_scan,
                       "inventory": inventory, "players_view": players_view, "control_result": control_result,
                       "interface_events": list(interface_events),
                       "interaction_events": list(interaction_events),
                       "unknown_rpcs": list(unknown_rpcs.values()),
                       "screen_text": [f"{key}: {value}" for key, value in screen.items() if value]
                           + [f"TextDraw {key}: {value[0]}" for key, value in list(textdraws.items())[:100] if value[0]]
                           + list(recent_text) + list(unknown_ui),
                       "screen_buttons": [f"{key}: {label}" for key, labels in buttons.items() for label in labels]
                           + [f"TextDraw {key}: {value[0] or '(без названия)'}" for key, value in list(textdraws.items())[:100] if value[1]]
                           + [f"Спавн: {item}" for item in (spawn_options or [])[:50] if type(item) is int]}
        if game_proxy is not None:
            details["proxy_status"] = game_proxy.snapshot()
        payload = json.dumps(details, ensure_ascii=False, separators=(",", ":"))
        if payload == last_report:
            return
        tmp.write_text(payload)
        tmp.replace(status)
        last_report = payload

    bot = None
    try:
        report("connecting")
        bot = HeadlessBot(
            account["ip"], account["port"], account["nick"],
            sync_scheduler=PlayerSyncScheduler(**idle_options), fps=fps,
            json_ui=JsonUIConfig(console_output=False, auto_close_cinematic=True),
            registration=RegistrationConfig(
                enabled=True, auto_login=(mode == "existing"), password=account["password"]
            ),
        )
        if proxy:
            from game_proxy import GameProxy
            game_proxy = GameProxy(bot, proxy)
            # Prepare the actual association once. Configuration failures must reach
            # the supervisor before PyRakBR can retry a rejected login.
            game_proxy.create_transport(account["ip"], account["port"]).connect()
            if game_proxy.transport.announce_port:
                report("connecting")
        elif not cbt2 and account["port"] == 5125:
            from game_proxy import DirectPrePing
            direct_ping = bot.session.http_pre_ping = DirectPrePing(bot.session)
        if cbt2:
            if (str(account["ip"]), int(account["port"])) != (cbt_group.HOST, cbt_group.PORT):
                raise ValueError("CBT-2 разрешён только для 80.66.82.19:7030")
            import brversion
            brversion.attach_session_join(bot.session, account["ip"], account["port"], note=note, force=True)
            brversion.configure_session(
                bot.session, account["ip"], account["port"], seed=account["nick"],
                engine_dir=ENGINE, emitter=emitter, log_fn=note, note_fn=note,
            )
            if not bot.session.http_pre_ping.ping(reason="CBT-2 startup"):
                record_failure("connection_failed", "http_whitelist", "CBT-2 HTTP pre-ping failed")
                report("connection_failed")
                return 1
        if tutorial:
            configure_guide_delivery()
            transport_diagnostics.attach(bot.session.protocol, {
                PacketBuilder.rpc_build("picked_up_interact", CONTEXT_INTERACTION): "interaction",
                build_json_packet(InterfaceID.CINEMATIC, {"t": 1}): "cinematic_stop",
                build_json_packet(KIOSK_GUIDE_INTERFACE, {"c": 1}): "kiosk_guide_87",
            })
        original_handle = bot.session.registration.handle

        def handle_auth(packet):
            nonlocal auth_block
            if packet.get("interface_id") == InterfaceID.AUTH:
                payload = packet.get("json")
                if isinstance(payload, dict):
                    if mode == "existing" and (
                        (payload.get("o") == 1 and payload.get("r") == 0)
                        or (payload.get("t") == 3 and bot.session.registration.status()["pending"] == "login")
                    ):
                        auth_block = "registration_required"
                        return
                    if mode == "auto" and payload.get("o") == 1 and payload.get("r") == 1:
                        auth_block = "nickname_taken"
                        return
            if auth_block is None:
                original_handle(packet)

        bot.session.registration.handle = handle_auth
        connected = bot.api.connect()
        # PyRakBR stops its receive loop and closes the failed transport before
        # onHandshakeFailed. Only retry a silent initial OPEN, never a login,
        # an established story or an explicit refusal from the proxy/server.
        if (not connected and not stopping and game_proxy is not None
                and network_failure == "handshake_timeout" and last_failure["stage"] == "open_connection_reply"
                and not game_proxy.transport.announce_port and game_proxy.transport.silent
                and not bot.session.is_reconnecting()):
            note("Повтор подключения к игре через SOCKS5")
            network_failure = last_failure = None
            game_proxy.announce_port = True
            game_proxy.create_transport(account["ip"], account["port"]).connect()
            report("connecting")
            if not stopping:
                connected = bot.api.connect()
        if not connected:
            if not (bot.session.is_reconnecting() or bot.session.is_handshake_recovery_pending()):
                if game_proxy is not None and network_failure is None:
                    record_failure("connection_failed", "handshake", "Соединение через SOCKS5 закрыто до INIT_GAME")
                report(network_failure or "connection_failed")
                return 1
        while not stopping:
            if story_disconnected:
                report("closed")
                return 1
            if auth_block is not None:
                report(auth_block)
                return 1
            if bot.session.is_reconnecting():
                if story_mode and story_started:
                    report("closed")
                    return 1
                report("connecting")
            elif network_failure is not None:
                report(network_failure)
                return 1
            elif bot.api.is_connected():
                if request.exists():
                    try:
                        spawn_id = json.loads(request.read_text())["id"]
                    finally:
                        request.unlink(missing_ok=True)
                    with lock:
                        offered = spawn_options is not None and any(
                            type(item) is int and item == spawn_id for item in spawn_options
                        )
                    if offered:
                        if group_session:
                            group_spawn_sent = True
                        sent = bot.api.select_spawn(spawn_id)
                        with lock:
                            note(f"Выбор спавна {spawn_id}: " + ("поставлен в очередь" if sent else "не отправлен"))
                    else:
                        with lock:
                            note("Выбор спавна отклонён: ID не подтверждён меню")
                auth_state = bot.session.registration.status()["state"]
                if auth_state in ("authenticated", "submitted") and world_seen:
                    with lock:
                        server_queue = False
                        server_queue_text = None
                if group_session and not group_spawn_sent and auth_state in ("authenticated", "submitted"):
                    with lock:
                        option = next((v for v in (spawn_options or []) if type(v) is int and v >= 0), None)
                    if option is not None:
                        group_spawn_sent = True
                        try:
                            bot.api.select_spawn(option)
                            note(f"ЗБТ-2 · запрошен спавн {option}")
                        except Exception as exc:
                            note("ЗБТ-2 · не удалось выбрать спавн " + type(exc).__name__)
                if mm["enabled"] and auth_state in ("authenticated", "submitted"):
                    with lock:
                        first_spawn = next((v for v in (spawn_options or []) if type(v) is int), None)
                        pick = first_spawn is not None and not mm.get("spawn_picked") and walker is None
                        if pick:
                            mm["spawn_picked"] = True
                    if pick:
                        try:
                            sent = bot.api.select_spawn(first_spawn)
                            with lock:
                                note(f"Авто-выбор спавна {first_spawn}: " + ("отправлен" if sent else "не отправлен"))
                                mm_log(f"АВТОСПАВН {first_spawn}")
                        except Exception as exc:
                            with lock:
                                note("Ошибка авто-выбора спавна (" + type(exc).__name__ + ")")
                with lock:
                    send_stopq = (mode == "auto" and not levelup and not tutorial and tutorial_quest_active
                                  and not tutorial_skip_attempted
                                  and auth_state in ("submitted", "authenticated"))
                    if send_stopq:
                        tutorial_skip_attempted = True
                if send_stopq:
                    try:
                        bot.api.sendchat("/stopq")
                        with lock:
                            note("Пролог: команда /stopq передана движку; результат не подтверждён")
                    except Exception as exc:
                        with lock:
                            tutorial_skip_error = True
                            note("Пролог: ошибка отправки /stopq (" + type(exc).__name__ + ")")
                if (mode == "auto" and not levelup and not tutorial and tutorial_skip_attempted and not tutorial_skip_error
                        and not tutorial_confirmation_attempted
                        and auth_state in ("submitted", "authenticated")):
                    dialog = bot.api.GetDialog()
                    if is_tutorial_confirmation(dialog):
                        tutorial_confirmation_attempted = True
                        try:
                            tutorial_confirmation_sent = bool(bot.api.SendDialogResponse(r=1, i=""))
                            with lock:
                                note("Пролог: подтверждение «Прекратить» передано движку"
                                     if tutorial_confirmation_sent else "Пролог: подтверждение не отправлено")
                        except Exception as exc:
                            with lock:
                                note("Пролог: ошибка подтверждения (" + type(exc).__name__ + ")")
                manual = manual_control_pending()
                # A guide may cover a dialog or freeze the player. Answer it before
                # the normal movement/dialog gates, without holding the callback lock.
                prompt = None
                if (story_mode and story_started and world_seen and story_guard.allowed
                        and not story_disconnected and bot.session.connected and not manual
                        and tutorial_walk_state != "manual_stage" and auth_state in ("authenticated", "submitted")):
                    with lock:
                        engine_ready = (transport.engine_sent_at is None and "engine" in menus.prompts
                                        and transport.driving_assigned(bot.api)
                                        and not (tutorial_npc or npc_keys or story_actions.pending_dialog(bot.api.GetDialog())))
                        prompt = menus.next_prompt(bot.api.getbotinterior(), allow_engine=engine_ready)
                        if prompt:
                            menus.reserve_prompt(prompt)
                    if prompt and menus.prompts.get(prompt.kind) is prompt:
                        try:
                            ok = (transport.answer_engine(bot.api, prompt) if prompt.kind == "engine"
                                  else prompt.send(bot.api) is not False)
                            if ok:
                                with lock:
                                    menus.sent_prompt(prompt)
                            line = prompt.label + (" · отправлено" if ok else " · отклонено")
                        except Exception as exc:
                            line = prompt.label + " · ошибка " + type(exc).__name__
                        with lock:
                            tutorial_trace.append(line)
                            story_actions.status = line
                modal = story_mode and (menus.waiting_guide or prompt is not None and prompt.kind in ("guide", "call", "engine"))
                routed = tutorial and not modal and update_approach(bot.api, auth_state, manual)
                video_busy = False
                trip_status = door_target = None
                if story_mode:
                    with lock:
                        video_stage = menus.stage if story_started and story_guard.allowed and world_seen else None
                        live_road = (story_gps_feed.race is not None or
                                     story_actions.gps.owned and story_actions.gps.stage == video_stage)
                        shop_goal = shop_marker(story_gps_feed) if video_stage == "drive_shop" else None
                        if story_guard.first_door and parking_marker(shop_goal):
                            shop_goal = None
                        vehicle_target = shop_goal if parking_marker(shop_goal) else None
                        if video_stage == "drive_style":
                            vehicle_target = garage_marker(story_gps_feed.icons)
                        video_ready = (video_stage is not None and not story_disconnected and not manual
                                       and not modal
                                       and tutorial_walk_state != "manual_stage" and frozen is False
                                       and not (tutorial_npc or npc_keys or menus.menu or spawn_options is not None)
                                       and auth_state in ("authenticated", "submitted"))
                    try:
                        # Both stop and start may emit callbacks. Never hold the worker lock here.
                        story_actions.gps.enter(bot.api, menus.stage)
                        video_ready = (video_ready and not story_actions.pending_dialog(bot.api.GetDialog())
                                       and not manual_control_pending() and video_stage == menus.stage)
                        if video_stage not in ("enter_style_car", "drive_style") or not video_ready:
                            transport.stop_return(bot.api)
                        route_stage = video_stage
                        if story_actions.medkit is not None:
                            medkit = story_actions.medkit
                            trip_status = medkit.observe(bot.api, video_stage, menus.medkit_notice)
                            if medkit.waiting_to_close(menus):
                                trip_status = "24/7 · жду закрытия инвентаря после лечения"
                        if video_stage == "drive_fuel" and menus.menu is not None:
                            trip_status = "АЗС · меню открылось, жду задания заправить автомобиль"
                        if video_ready and not trip_status:
                            trip_status = transport.first_engine(bot.api, video_stage)
                            if video_stage in SHOP_EXITS and bot.api.getbotinterior() == 0:
                                trip_status = "24/7 · вышел из интерьера, жду следующую цель"
                            if video_stage in SHOP_STAGES and bot.api.getbotsyncstate() == "onfoot" and not trip_status:
                                entrance = SHOP_STAGES[video_stage]
                                shop_pos = world_point(bot.api.getbotposition())
                                if shop_visit is None or shop_visit.entrance != entrance:
                                    shop_visit = ShopVisit(entrance)
                                trip_status = shop_visit.prepare(bot.api, video_stage, shop_pos,
                                                                 goal=shop_goal, route=recording)
                                if not shop_visit.inside:
                                    # The task may change to "buy" before the position update.
                                    route_stage = entrance
                                    door_target = shop_visit.door
                        if video_stage == "drive_style":
                            if menus.garage.arrived:
                                trip_status = "Стайлинг · жду меню гаража"
                            elif not transport.driving_assigned(bot.api) or bot.api.getbotinterior() != 0:
                                trip_status = "Стайлинг · жду водителя той же машины вне интерьера"
                            else:
                                transport.style_driving = True
                                transport.stop_return(bot.api)
                        if (live_road and video_ready and not trip_status and transport.driving_assigned(bot.api)
                                and bot.api.getbotinterior() == 0):
                            route_stage = None
                        else:
                            story_actions.gps.stop(bot.api)
                        if video_ready and video_stage == "uniform":
                            source = mine_adapter.bind(bot.api) if mine_adapter.matches(bot.api) else bot.api
                            get_state = getattr(source, "get_story_mine_state", None)
                            mine_state = get_state() if callable(get_state) else None
                            if isinstance(mine_state, dict) and mine_state.get("phase") in ("timing", "digging", "success", "failed"):
                                video_ready = False
                        if video_ready and video_stage == "drive_style":
                            get_style = getattr(bot.api, "get_story_styling_menu", None)
                            style = get_style() if callable(get_style) else None
                            if isinstance(style, dict) and style.get("open") is True:
                                video_ready = False
                        video_busy = recording.tick(
                            bot.api, route_stage, video_ready and not trip_status and video_stage == menus.stage,
                            transport.car, hired="dialog" in story_actions.sent_by_stage.get("uniform", set()),
                            door_target=door_target, vehicle_target=vehicle_target)
                        if door_target and not video_busy and not trip_status and video_ready:
                            pos = world_point(bot.api.getbotposition())
                            if pos:
                                trip_status = f"24/7 · вне пути ко входу, до двери {math.dist(pos, door_target):.1f} м"
                        video_busy = video_busy or bool(trip_status)
                    except Exception as exc:
                        video_busy = True
                        recording.fail(bot.api, "ошибка движения " + type(exc).__name__)
                if tutorial and manual:
                    # Manual control takes priority for this stage; no automatic retry.
                    with lock:
                        if tutorial_task or kiosk_run is not None:
                            tutorial_walk_attempted = True
                            tutorial_walk_state = "manual_stage"
                            if tutorial_npc is not None:
                                tutorial_npc_answered = (tutorial_npc[0], tutorial_npc[1])
                elif (tutorial and not modal
                      and (not story_mode or (story_started and world_seen and story_guard.allowed))
                      and auth_state in ("authenticated", "submitted")):
                    with lock:
                        npc = tutorial_npc
                        task = tutorial_task
                        signature = (npc[0], npc[1]) if npc else None
                        key = None
                        if npc and (not story_mode or menus.can_reply() and signature not in menus.npc_replies):
                            context = task
                            if story_mode and not context and menus.stage == "return_final":
                                context = story_guard.last_caption
                            key = npc_answer(context, npc[0], npc[2])
                            if key is None and story_mode:
                                key = foreman_answer(menus.stage, npc)
                        respond = (key is not None and key in npc_keys and signature != tutorial_npc_answered
                                   and tutorial_walk_state != "manual_stage")
                        if respond:
                            tutorial_npc_answered = signature
                            if story_mode:
                                menus.npc_replies.add(signature)
                            tutorial_walk_attempted = True
                            tutorial_walk_state = "npc_answered"
                        point = None
                        source = "Checkpoint"
                        next_walk = story_gps_feed.next_walk() if story_mode else None
                        walk_allowed = (not tutorial_walk_attempted or next_walk is not None
                                        and tutorial_walk_state == "walk_started")
                        if (not routed and not video_busy and kiosk_run is None and walk_allowed and not npc_keys and not npc
                                and (not tutorial or not story_actions.pending_dialog(bot.api.GetDialog()))
                                and not (story_mode and (menus.stage == "parking" or menus.stage in ITEM_TASKS))
                                and not (story_mode and menus.stage in BUY_TASKS
                                         and any("/buy" in l.get("text", "").lower() for l in nearby_labels))
                                and not (story_mode and story_guard.snapshot()["stage_id"] == "uniform"
                                         and "dialog" in story_actions.sent_by_stage.get("uniform", set()))):
                            position = bot.api.getbotposition()
                            sync = bot.api.getbotsyncstate()
                            use_checkpoint = tutorial and not (story_mode and normalize(task) in SLAVA_TASKS)
                            walk_checkpoint = story_gps_feed.checkpoint if story_mode else checkpoint
                            if use_checkpoint and walk_checkpoint is not None:
                                point = walk_target(story_guard.last_task if story_mode else task,
                                                    walk_checkpoint, position, sync, frozen)
                                if story_mode and (point in story_gps_feed.walked or frozen is not False):
                                    point = None
                            else:
                                point = slava_map_target(task, map_icons, nearby_labels, position, sync, frozen)
                                source = "MapIcon + 3D label"
                                if (point is None and normalize(task) == "вернуться к дяде славе"
                                        and slava_stand is not None):
                                    point = walk_target(task, slava_stand, position, sync, frozen)
                                    source = "Место первого разговора"
                        if point == tutorial_last_point:
                            point = None
                        interact = (tutorial and not video_busy and not respond and not npc_keys and not npc
                                    and tutorial_walk_state in ("waiting_checkpoint", "walk_started")
                                    and (not routed or approach.ready)
                                    and frozen is False
                                    and bot.api.getbotsyncstate() == "onfoot"
                                    and bot.api.getbottargetposition() is None
                                    and not tutorial_interaction_attempted
                                    and not story_actions.pending_dialog(bot.api.GetDialog())
                                    and slava_interaction_ready(task, map_icons, nearby_labels,
                                                                bot.api.getbotposition(), approach.goal,
                                                                slava_stand))
                        if interact:
                            tutorial_interaction_attempted = True
                            tutorial_walk_attempted = True
                            tutorial_walk_state = "interaction_requested"
                    if respond:
                        try:
                            if normalize(task) == APPROACH_TASK:
                                slava_stand = bot.api.getbotposition()
                            bot.api.send_npc_dialog_response(key)
                            with lock:
                                tutorial_trace.append("Ответ NPC передан движку; ждём новое задание")
                        except Exception as exc:
                            with lock:
                                tutorial_walk_state = "manual_stage"
                                tutorial_trace.append("Ошибка ответа NPC: " + type(exc).__name__)
                    elif interact:
                        try:
                            transport_diagnostics.mark("interaction", "requested_at")
                            transport_diagnostics.mark("interaction", "connected_at_request", bot.session.connected)
                            send_interaction(bot.api, CONTEXT_INTERACTION, "Дядя Слава")
                            transport_diagnostics.mark("interaction", "api_returned_at")
                            with lock:
                                tutorial_trace.append("Дядя Слава: взаимодействие передано движку; ждём NPC")
                        except Exception as exc:
                            with lock:
                                tutorial_walk_state = "interaction_failed"
                                tutorial_trace.append("Ошибка взаимодействия: " + type(exc).__name__)
                    elif point is not None and bot.api.getbottargetposition() is None:
                        with lock:
                            if story_mode and source == "Checkpoint":
                                if point != story_gps_feed.checkpoint or not story_guard.allowed:
                                    continue
                                story_gps_feed.walked.add(point)
                            tutorial_walk_attempted = True
                            tutorial_last_point = point
                        try:
                            movement = bot.api.MoveToCoord(*point, mode="walk", stop_on_dialog=True)
                            tutorial_walk_state = "walk_started"
                            with lock:
                                tutorial_trace.append(f"Движение к точке {point} ({source}) запрошено, ID {movement}")
                        except Exception as exc:
                            tutorial_walk_state = "walk_failed"
                            with lock:
                                tutorial_trace.append("Ошибка движения: " + type(exc).__name__)
                if tutorial:
                    with lock:
                        current = kiosk_run
                        enabled = (current is not None and not modal and not manual and tutorial_walk_state != "manual_stage"
                                   and auth_state in ("authenticated", "submitted") and bot.session.connected
                                   and not story_disconnected and not manual_control_pending()
                                   and (not story_mode or (story_started and world_seen and story_guard.allowed
                                                          and menus.stage == "kiosk")))
                        if enabled:
                            kiosk_draws = dict(textdraws) if textdraws else None
                            inputs = (dict(map_icons), list(nearby_labels), checkpoint, frozen is False,
                                      bool(npc_keys or tutorial_npc))
                    # Movement and menu calls may synchronously emit another event.
                    try:
                        if last_kiosk_run is not None and (not enabled or last_kiosk_run is not current):
                            last_kiosk_run.stop(bot.api)
                        if (not story_mode and story_actions.stage == "kiosk" and current is None
                                and last_task_key == "вернуться к дяде славе"):
                            story_actions.enter("return_first")
                        last_kiosk_run = current if enabled else None
                        if enabled and current is kiosk_run:
                            line = story_actions.tick_kiosk(bot.api, current, *inputs, draws=kiosk_draws,
                                current=lambda: current is kiosk_run and bot.session.connected
                                and not story_disconnected and tutorial_walk_state != "manual_stage"
                                and not manual_control_pending()
                                and (not story_mode or (story_guard.allowed and menus.stage == "kiosk")))
                            if line:
                                with lock:
                                    tutorial_trace.append(line)
                        elif current is not None and current is kiosk_run:
                            if manual or tutorial_walk_state == "manual_stage" or manual_control_pending():
                                story_actions.status = "Киоск · ручное управление"
                            elif not bot.session.connected or story_disconnected:
                                story_actions.status = "Киоск · нет соединения с игрой"
                            elif auth_state not in ("authenticated", "submitted"):
                                story_actions.status = "Киоск · жду входа в игру"
                            else:
                                story_actions.status = "Киоск · жду подтверждения этапа сюжета"
                    except Exception as exc:
                        story_actions.status = "Киоск · ошибка " + type(exc).__name__
                if story_mode and not story_disconnected:
                    with lock:
                        gps_stage = story_guard.snapshot()["stage_id"] if story_guard.allowed and story_started and world_seen else None
                        gps_blocked = frozen is not False or bool(npc_keys or tutorial_npc)
                    try:
                        if gps_stage is not None:
                            story_actions.gps.enter(bot.api, gps_stage)
                        if (gps_stage not in DRIVE_TASKS or gps_blocked or modal or manual_control_pending()
                                or auth_state not in ("authenticated", "submitted")
                                or bot.api.getbotsyncstate() not in ("vehicle", "driver", "invehicle")
                                or story_actions.pending_dialog(bot.api.GetDialog())):
                            story_actions.gps.stop(bot.api)
                    except Exception as exc:
                        story_actions.status = "GPS: ошибка остановки " + type(exc).__name__
                medkit_ticked = False
                if (story_mode and not modal and not story_disconnected and story_started and world_seen
                        and story_guard.allowed and auth_state in ("authenticated", "submitted")
                        and not manual and not manual_control_pending() and tutorial_walk_state != "manual_stage"
                        and menus.stage != "kiosk"):
                    with lock:
                        action_stage = story_guard.snapshot()["stage_id"]
                        action_labels = list(nearby_labels)
                        action_checkpoint = story_gps_feed.checkpoint
                        action_icons = dict(map_icons) if menus.stage in ENTER_CAR | {"parking"} else {}
                        action_inventory = menus.inventory
                        inventory_open = menus.inventory_open
                        personal_window = menus.personal_window
                        action_cases = menus.cases
                        action_prizes = menus.prizes
                        action_rewards = menus.rewards
                        live_menu = menus.menu
                        action_draws = dict(textdraws) if live_menu else {}
                        action_npc = bool(npc_keys or tutorial_npc)
                        action_frozen = frozen
                        action_gps = story_gps_feed.snapshot()
                    try:
                        story_actions.enter(action_stage)
                        action_api = bot.api
                        controls = menus.controls(action_api, live_menu, action_draws) if live_menu else action_api
                        action_dialog = action_api.GetDialog()
                        action_note = None
                        if action_stage != menus.stage or not story_guard.allowed:
                            action_note = None
                        elif story_actions.pending_dialog(action_dialog):
                            if not action_npc:
                                if action_stage == "parking":
                                    transport.remember(action_api)
                                if menus.dialog_ready(action_api, action_dialog) and menus.stage == action_stage:
                                    action_note = story_actions.tick_dialog(action_api, action_stage, action_dialog)
                                else:
                                    story_actions.status = "Жду актуальный диалог у точки задания"
                        elif action_npc:
                            if tutorial_walk_state == "npc_answered":
                                story_actions.status = "Ответ отправлен, жду новое задание"
                            else:
                                story_actions.status = "Открыт диалог NPC, проверьте доступные ответы"
                        else:
                            sync = action_api.getbotsyncstate()
                            can_walk = action_frozen is False and sync == "onfoot"
                            if (action_stage == "exit_shop" and story_actions.medkit is not None
                                    and story_actions.medkit.needs_close(menus)):
                                action_note = story_actions.medkit.close_inventory(
                                    action_api, menus, lambda: not manual_control_pending() and not story_disconnected
                                    and bot.session.connected and story_guard.allowed and menus.stage == "exit_shop"
                                    and not (tutorial_npc or npc_keys or story_actions.pending_dialog(action_api.GetDialog())))
                            elif (action_stage == "drive_style" and menus.garage.arrived
                                    and (live_menu is None or menus.garage.sent)
                                    and "style_buy" not in story_actions.sent):
                                garage = menus.garage
                                style_status = garage.tick(
                                    action_api, time.monotonic(),
                                    lambda: menus.garage is garage and story_guard.allowed
                                    and not story_disconnected and not manual_control_pending())
                                if style_status != story_actions.status:
                                    story_actions.status = action_note = style_status
                            elif ((action_stage in ENTER_CAR and not video_busy and (can_walk or action_stage == "enter_style_car"))
                                  or (action_stage == "drive_style" and video_ready and not menus.garage.arrived
                                      and transport.needs_style_boarding(action_api))):
                                action_note = transport.enter(
                                    story_actions, action_api, action_stage, action_checkpoint, action_icons,
                                    current=lambda: menus.stage == action_stage and story_guard.allowed
                                    and not menus.garage.arrived and bot.session.connected
                                    and frozen is False and not story_disconnected and not manual_control_pending()
                                    and not (tutorial_npc or npc_keys or story_actions.pending_dialog(action_api.GetDialog())))
                            elif (video_busy and action_stage == video_stage
                                  and not (action_stage == "drive_style" and live_menu is not None)):
                                if trip_status:
                                    story_actions.status = trip_status
                                elif recording.failed:
                                    story_actions.status = recording.status
                                elif recording.finish == "door" and action_stage in SHOP_STAGES:
                                    # Entering 24/7 is automatic, even when the transfer is delayed.
                                    story_actions.status = shop_visit.stand(action_api)
                                elif recording.finish == "door" and action_stage in SHOP_EXITS and can_walk:
                                    action_note = story_actions.tick_shop_exit(action_api, action_stage)
                                elif recording.finish == "exit" and action_frozen is False:
                                    if action_stage == "drive_shop":
                                        action_note = transport.exit_at_shop(story_actions, action_api, shop_goal)
                                    else:
                                        action_note = transport.exit(story_actions, action_api)
                                elif recording.finish in ("door", "interact") and can_walk:
                                    label = {"enter_mine": "Вход в шахту", "exit_mine": "Выход из шахты",
                                             "uniform": "Рабочая форма", "deliver_ore": "Лента сдачи руды",
                                             "quit_mine": "Прораб"}.get(action_stage, "Точка задания")
                                    if "route_interaction" not in story_actions.sent:
                                        if recording.sync_marker(action_api):
                                            action_note = story_actions._once("route_interaction",
                                                lambda: send_interaction(action_api, CONTEXT_INTERACTION, label), label)
                                        else:
                                            story_actions.status = f"{label} · жду остановки на метке"
                                    elapsed = int(recording.clock() - recording.arrived_at)
                                    if (elapsed >= 10 and action_note is None and "ошибка" not in story_actions.status
                                            and "отклонён" not in story_actions.status):
                                        story_actions.status = f"{label} · {elapsed} с без смены задания или позиции"
                                else:
                                    story_actions.status = recording.status
                            elif action_stage == "drive_shop" and (not video_ready or video_stage != action_stage):
                                story_actions.status = "24/7 · жду разрешения на движение"
                            elif action_stage == "parking" and can_walk:
                                action_note = transport.parking(story_actions, action_api, slava_stand,
                                    action_checkpoint, action_icons,
                                    lambda: send_interaction(action_api, CONTEXT_INTERACTION, "Парковка"))
                            elif (action_frozen is False and sync in ("vehicle", "driver", "invehicle") and
                                  (action_stage in ("medkit_buy", "canister", "enter_shop", "enter_mine")
                                   or (action_stage in ("drive_shop", "return_final") and not parking_marker(shop_goal)
                                       and transport.at_destination(action_api, action_gps,
                                           slava_stand if action_stage == "return_final" else None)))):
                                story_actions.gps.stop(action_api)
                                if action_stage == "drive_shop":
                                    action_note = transport.exit_at_shop(story_actions, action_api, shop_goal)
                                elif action_stage in ("canister", "enter_shop", "enter_mine"):
                                    action_note = transport.exit_for_walk(story_actions, action_api, action_checkpoint)
                                else:
                                    action_note = transport.exit(story_actions, action_api)
                            elif action_stage in ITEM_TASKS:
                                if action_stage == "medkit_use" and menus.medkit_notice and story_actions.medkit is None:
                                    story_actions.status = "Аптечка уже применена · жду смены задания"
                                elif (action_stage == "medkit_use" and (sync != "onfoot"
                                        or action_api.getbotinterior() != 1 or action_api.getbottargetposition() is not None)):
                                    story_actions.status = "Аптечка · жду остановки у прилавка в 24/7"
                                else:
                                    action_note = story_actions.tick_inventory(
                                        action_api, action_stage, action_inventory, inventory_open,
                                        personal_window=personal_window,
                                        current=lambda: not story_actions.pending_dialog(action_api.GetDialog())
                                        and not manual_control_pending() and not story_disconnected and bot.session.connected
                                        and story_guard.allowed and action_stage == menus.stage
                                        and not (action_stage == "medkit_use" and (menus.medkit_notice
                                                 or action_api.getbotsyncstate() != "onfoot"
                                                 or action_api.getbotinterior() != 1
                                                 or action_api.getbottargetposition() is not None))
                                        and menus.inventory is action_inventory and menus.inventory_open == inventory_open
                                        and menus.personal_window is personal_window
                                        and not (tutorial_npc or npc_keys or menus.next_prompt()))
                                    medkit_ticked = action_stage == "medkit_use"
                            elif action_stage in BUY_TASKS:
                                action_note = story_actions.tick_shop(action_api, action_stage, action_labels,
                                    action_api.getbotposition(), action_frozen is False and action_api.getbotsyncstate() == "onfoot")
                            elif action_stage == "drive_style":
                                get_style = getattr(action_api, "get_story_styling_menu", None)
                                style_menu = get_style() if callable(get_style) else live_menu
                                if isinstance(style_menu, dict) and style_menu.get("open") is True:
                                    story_actions.gps.stop(action_api)
                                    action_note = story_actions.tick_styling(
                                        action_api if callable(get_style) else controls, action_stage, style_menu,
                                        action_api.getbottargetposition() is None)
                                else:
                                    action_note = story_actions.tick_route(action_api, action_stage,
                                        action_api.getbotposition(), video_ready and action_stage == video_stage
                                        and transport.driving_assigned(action_api) and action_api.getbotinterior() == 0,
                                        live_gps=action_gps)
                            elif action_stage == "refuel":
                                get_quote = getattr(action_api, "get_story_fuel_quote", None)
                                quote = get_quote() if callable(get_quote) else live_menu
                                if not transport.driving_assigned(action_api) or action_api.getbottargetposition() is not None:
                                    story_actions.status = "АЗС · жду остановки за рулём сюжетной машины"
                                elif quote is None:
                                    story_actions.status = "АЗС · нет подтверждённого меню или адаптера оплаты"
                                elif (story_guard.allowed and menus.stage == action_stage and not story_disconnected
                                        and not manual_control_pending() and bot.session.connected):
                                    action_note = story_actions.tick_fuel(
                                        action_api if callable(get_quote) else controls, action_stage, quote, True)
                            elif action_stage == "gift":
                                if action_prizes or action_cases or story_actions.case_requested:
                                    action_note = story_actions.tick_case(action_api, action_stage, action_cases, action_prizes)
                                elif action_rewards:
                                    action_note = story_actions.tick_reward(action_api, action_stage, action_rewards)
                            elif action_stage == "uniform":
                                mine_api = (mine_adapter.bind(action_api) if mine_adapter.matches(action_api) else controls)
                                action_note = story_actions.tick_mine(mine_api, action_stage, action_labels,
                                    action_api.getbotposition(), action_frozen is False and action_api.getbotsyncstate()=="onfoot",
                                     checkpoint=action_checkpoint)
                            else:
                                action_note = story_actions.tick_route(action_api, action_stage, action_api.getbotposition(),
                                    video_ready and action_stage == video_stage and transport.driving_assigned(action_api)
                                    and action_api.getbotinterior() == 0, live_gps=action_gps)
                        if action_note:
                            with lock:
                                tutorial_trace.append(action_note)
                    except Exception as exc:
                        story_actions.status = "Ошибка действия: " + type(exc).__name__
                # A dialog, manual control or movement interrupts a long press.
                # Never count time spent outside the inventory handler.
                if story_mode and not medkit_ticked:
                    story_actions.cancel_medkit_press()
                execute_control(bot.api, auth_state)
                press_on_arrival(bot.api, auth_state)
                if walker is not None and auth_state in ("authenticated", "submitted"):
                    with lock:
                        in_world = server_position is not None or spawn_queued
                        options = spawn_options
                        blocked = frozen is True or bool(tutorial_npc or npc_keys)
                    ready = (not blocked and not routed and not manual and not manual_control_pending()
                             and mm["stage"] not in ("menu_requested", "stats_requested")
                             and bot.api.getbotsyncstate() == "onfoot"
                             and bot.api.getbottargetposition() is None)
                    try:
                        notes = walker.tick(bot.api, in_world, ready, options, allow_walk=not story_mode)
                    except Exception as exc:
                        notes = ["Level UP: ошибка шага (" + type(exc).__name__ + ")"]
                    if notes:
                        with lock:
                            for line in notes:
                                note(line)
                if mm["enabled"] and walker is not None:
                    save_and_refresh_stats(bot.api)
                if mm["enabled"] and kiosk_run is None and mm["stage"] not in ("done", "failed") \
                        and arrival_interaction is None and not interaction_reply.active() \
                        and auth_state in ("authenticated", "submitted") \
                        and (walker is None or walker.next_walk is not None):
                    now = time.monotonic()
                    with lock:
                        if mm["account_id"] is not None:
                            mm["stage"] = "done"
                            note(f"№ аккаунта получен: {mm['account_id']}")
                    if mm["stage"] == "done":
                        pass
                    elif mm["ready_at"] is None:
                        mm["ready_at"] = now + 8
                    elif now >= mm["ready_at"]:
                        with lock:
                            row, mm["select_row"] = mm["select_row"], None
                        if row is not None:
                            try:
                                bot.api.SendDialogResponse(r=1, l=row)
                                mm["stage"] = "stats_requested"
                                with lock:
                                    note("Выбрана строка «Статистика»; ждём «№ аккаунта»")
                            except Exception as exc:
                                with lock:
                                    note("Ошибка выбора «Статистика» (" + type(exc).__name__ + ")")
                        elif approach.move_id is None and (mm["sent_at"] is None or now - mm["sent_at"] > mm_retry_after):
                            if mm["attempts"] >= mm_max_attempts:
                                mm["stage"] = "failed"
                                with lock:
                                    note("№ аккаунта не получен: исчерпаны попытки")
                            else:
                                try:
                                    bot.api.sendchat(mm_command)
                                    mm["attempts"] += 1
                                    with lock:
                                        mm["sent_at"] = now
                                        mm["sent"] += 1
                                        mm["stage"] = "menu_requested"
                                        note(f"Команда {mm_command} передана движку (попытка {mm['attempts']})")
                                        mm_log(f"ОТПРАВЛЕНО {mm_command} (попытка {mm['attempts']}), спавн-меню: {spawn_options}, позиция: {server_position}")
                                except Exception as exc:
                                    mm["stage"] = "failed"
                                    with lock:
                                        note("Ошибка отправки " + mm_command + " (" + type(exc).__name__ + ")")
                api = bot.api
                dialog = api.GetDialog()
                character = {
                    "id": api.getbotid(), "position": api.getbotposition(),
                    "target": api.getbottargetposition(), "interior": api.getbotinterior(),
                    "health": api.getbothealth(), "armour": api.getbotarmour(),
                    "money": api.getbotmoney(), "skin": api.getbotskin(),
                    "sync": api.getbotsyncstate(),
                    "dialog": safe_interface_value(dialog) if dialog else None,
                }
                scan_due = time.monotonic() >= next_label_scan
                if tutorial and scan_due:
                    scanning_slava = normalize(tutorial_task) in SLAVA_TASKS
                    scanning_shop = story_mode and menus.stage in BUY_TASKS
                    frequent = scanning_shop or kiosk_run is not None or (scanning_slava and not tutorial_interaction_attempted)
                    next_label_scan = time.monotonic() + (1.0 if frequent else 5.0)
                    position = character["position"]
                    labels = []
                    try:
                        for label_id, label in api.getall3dtextlabels().items():
                            if label.get("attached_player_id") != 65535 or label.get("attached_vehicle_id") != 65535:
                                continue
                            point = (label["x"], label["y"], label["z"])
                            distance = math.dist(position, point)
                            if distance <= 100:
                                labels.append({"id": label_id, "text": clean(label.get("text"))[:120],
                                               "position": [round(v, 2) for v in point], "distance": round(distance, 1)})
                        labels.sort(key=lambda item: (scanning_slava and not is_slava_label(item["text"]),
                                                      scanning_shop and "/buy" not in item["text"].lower(),
                                                      item["distance"]))
                        labels = labels[:10]
                        with lock:
                            old = {item["id"] for item in nearby_labels}
                            for item in labels:
                                if item["id"] not in old:
                                    tutorial_trace.append(f"3D label {item['id']}: {item['text']} {item['position']}")
                            nearby_labels = labels
                    except (ValueError, TypeError, KeyError, RuntimeError):
                        if scanning_slava:
                            with lock:
                                nearby_labels = []
                if tutorial and scan_due and door_target is not None:
                    # Both 24/7 entrances transfer by proximity. Discard old pickup diagnostics.
                    with lock:
                        nearby_pickups = []
                        pickup_scan = None
                elif tutorial and scan_due:
                    try:
                        pickups = []
                        all_pickups = api.getallpickups()
                        for pickup_id, pickup in all_pickups.items():
                            point = (pickup["x"], pickup["y"], pickup["z"])
                            distance = math.dist(position, point)
                            if distance <= 25:
                                pickups.append({"id": pickup_id, "model": pickup["model_id"],
                                                "type": pickup["spawn_type"],
                                                "position": [round(v, 2) for v in point],
                                                "distance": round(distance, 2)})
                        with lock:
                            pickup_scan = {"state": "ok", "total": len(all_pickups), "within_25m": len(pickups)}
                            nearby_pickups = sorted(pickups, key=lambda item: item["distance"])[:15]
                    except (ValueError, TypeError, KeyError, RuntimeError) as exc:
                        with lock:
                            nearby_pickups = []
                            pickup_scan = {"state": "error", "error": type(exc).__name__}
                report(auth_state)
            elif bot.session.is_handshake_recovery_pending():
                report("connecting")
            else:
                report("disconnected")
                return 1
            mine_poll = (story_mode and not story_disconnected and story_guard.allowed
                         and story_guard.snapshot()["stage_id"] == "uniform"
                         and "dialog" in story_actions.sent_by_stage.get("uniform", set())
                         and (menus.menu is not None or mine_adapter.matches(bot.api)
                              or callable(getattr(bot.api, "get_story_mine_state", None))))
            moving = ((walker is not None and walker.walking) or approach.move_id is not None
                      or (kiosk_run is not None and kiosk_run.move_id is not None))
            if story_mode and (kiosk_run is not None or story_actions.gps.owned or recording.move_id is not None
                               or (menus.stage == "drive_shop" and recording.finish == "exit"
                                   and transport.shop_stop_at is not None)
                               or menus.waiting_guide or menus.next_prompt() is not None or
                               menus.stage in ENTER_CAR | {"parking", "approach", "return_first", "start_engine",
                                                           "medkit_buy", "medkit_use"}):
                moving = True
            time.sleep(0.05 if mine_poll else 0.1 if moving else 1)
        report("stopped")
        return 0
    except ProxyError as exc:
        record_failure("transport_error", exc.stage, exc.reason)
        report("transport_error")
        return 1
    except Exception as exc:
        record_failure("error", "worker", type(exc).__name__)
        report("error")
        return 1
    finally:
        if bot is not None:
            try:
                if recording is not None:
                    recording.stop(bot.api)
            finally:
                try:
                    bot.close()
                finally:
                    if game_proxy is not None:
                        game_proxy.close()


if __name__ == "__main__":
    sys.exit(worker(Path(sys.argv[1]), sys.argv[2], len(sys.argv) > 3 and sys.argv[3] == "tutorial",
                    "mm" in sys.argv[4:], "levelup" in sys.argv[4:], "cbt2" in sys.argv[4:]))
