"""Install the local add-on beside main.py. No remote lookups or bot launches."""
import argparse
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parent
FILES = ("main.py", "rakbot.py", "story_actions.py")


def patch(name, source):
    def replace(marker, updated):
        nonlocal source
        if source.count(marker) != 1:
            raise ValueError(f"{name} — несовместимая версия, проверьте строку {marker.strip()[:70]}")
        source = source.replace(marker, updated, 1)

    def after(marker, extra):
        replace(marker, marker + "\n" + extra)

    def before(marker, extra):
        replace(marker, extra + "\n" + marker)

    if name == "main.py":
        after("from game_interaction import format_interaction_reply",
              "from rpc_analysis import format_analysis")
        after('        [("🔧 Интерфейсы", f"b:{prefix}:interfaces")],',
              '        [("🔎 RPC и Interaction", f"b:{prefix}:analysis")],')
        before('    if action == "gameui":', '''    if action in ("analysis", "lastkiosk"):
        buttons = [[("🔄 Обновить", f"b:{prefix}:analysis"), ("↩ Управление", f"b:{prefix}:control")]]
        if details.get("previous_kiosk") and action == "analysis":
            buttons.insert(0, [("🗂 Последний киоск", f"b:{prefix}:lastkiosk")])
        body = format_analysis(details, previous=action == "lastkiosk")
        await show_long_screen(update, title + " · RPC и Interaction", body, keyboard(buttons))
        return''')
        replace('"interact", "gameui") and len(parts)', '"interact", "gameui", "analysis", "lastkiosk") and len(parts)')
    elif name == "rakbot.py":
        after("from game_interaction import CONTEXT_INTERACTION, InteractionReply, nearby_interaction_points",
              "from rpc_analysis import Analysis")
        after("    interaction_reply = InteractionReply()", '''    analysis = Analysis() if tutorial else None
    if analysis is not None:
        story_actions.analysis = analysis''')
        after("                kiosk_run.receive_food_notice(text)", '''                if analysis is not None and kiosk_run.food_notice_at is not None:
                    analysis.offer_seen()''')
        after("    def on_dialog(api, dialog_id, style, title, info, button1, button2):",
              '''        if analysis is not None:
            analysis.dialog(dialog_id, style, title)''')
        after("            request_record = interaction_reply.start(target, source, method, nearby)",
              "            ticket = analysis.begin(source, method, target) if analysis is not None else None")
        after('                raise ValueError("Игровой движок отклонил нажатие")',
              '''            if analysis is not None:
                analysis.finish(ticket, True)''')
        after('                interaction_reply.fail(request_record, "Игровой движок не принял нажатие")',
              '''                if analysis is not None:
                    analysis.finish(ticket, False)''')
        after("                    kiosk_run = KioskRun(slava_stand, send_kiosk_request) if task_key == KIOSK_TASK else None",
              "                    analysis.quest(kiosk_run is not None)")
        after("    def on_unknown_rpc(api, rpc_id, payload):",
              '''        if analysis is not None and type(rpc_id) is int and isinstance(payload, (bytes, bytearray, memoryview)):
            analysis.rpc(rpc_id, len(payload), rpc_id in RPC_PARSERS)''')
        after("        interface_id = int.from_bytes(payload[:2], \"little\")",
              '''        if analysis is not None and interface_id not in private_interfaces:
            analysis.packet(interface_id, InterfaceID)''')
        before('            if tutorial and interface_id == InterfaceID.DIALOG_MENU and data.get("c") == 1 and data.get("o") != 1:',
               '''            if analysis is not None and interface_id not in private_interfaces:
                analysis.ui(interface_id, data, InterfaceID, kiosk_run)''')
        before('            note("INIT_GAME получен: сетевое соединение установлено")',
               '''            if analysis is not None:
                analysis.reconnect()''')
        after('            kiosk_run = slava_stand = None',
              '''            if analysis is not None:
                analysis.reconnect()''')
        after('                       "last_interaction": last_interaction,',
              '                       "rpc_analysis": analysis.snapshot() if analysis is not None else None,\n                       "previous_kiosk": analysis.previous() if analysis is not None else None,')
    elif name == "story_actions.py":
        replace('    def _once(self, key, action, label):',
                '    def _once(self, key, action, label, *, dialog_hint=False):')
        replace('        return self._once(key, respond, label)',
                '        return self._once(key, respond, label, dialog_hint=(key == "food_hint"))')
        after('        self.sent.add(key) # no repeated purchase even if outcome is uncertain',
              '''        observer = getattr(self, "analysis", None) if key in ("food_hint", "kiosk_guide_close") else None
        channel = "food_hint_dialog" if dialog_hint else key
        if observer is not None:
            observer.action(channel, "start")''')
        after("            result = action()", '''            if observer is not None:
                observer.action(channel, "fail" if result is False else "ok")''')
        before('            self.status = label+" · ошибка "+type(exc).__name__+", повтор отключён"',
               '''            if observer is not None:
                observer.action(channel, "fail")''')
    else:
        raise ValueError(name)
    compile(source, name, "exec")
    return source


def write(path, content):
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        file.write(content)
    try:
        tmp.chmod(path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def install(root, check=False, undo=False):
    addon = root / "rpc_analysis.py"
    compile(addon.read_bytes(), str(addon), "exec")
    for filename in ("story_kiosk.py", "game_interaction.py", "tutorial.py"):
        if not (root / filename).is_file():
            raise ValueError("Поместите дополнение в корень RakBbot. Отсутствует " + filename)
    # A fresh checkout of Bbot ships with the hooks already in place.
    hooks = {"main.py": "from rpc_analysis import format_analysis",
             "rakbot.py": "from rpc_analysis import Analysis",
             "story_actions.py": "observer.action(channel,"}
    if all(not (root / (name + ".before_analysis")).exists() for name in FILES) and all(
            not (root / name).is_symlink() and marker in (root / name).read_text(encoding="utf-8")
            for name, marker in hooks.items()):
        if undo:
            raise ValueError("Анализатор встроен в проект. Локальных резервных копий нет.")
        for name in FILES:
            compile((root / name).read_bytes(), name, "exec")
        print("Анализатор уже подключён. Изменений нет.")
        return
    changes = {}
    for name in FILES:
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("Нет обычного файла " + name)
        backup = root / (name + ".before_analysis")
        if backup.is_symlink():
            raise ValueError("Проверьте путь " + backup.name)
        current = path.read_bytes()
        old = backup.read_bytes() if backup.exists() else current
        newline = "\r\n" if b"\r\n" in old else "\n"
        result = patch(name, old.decode("utf-8").replace("\r\n", "\n")).replace("\n", newline).encode()
        if current not in (old, result):
            raise ValueError(name + " изменён после установки. Существующие правки сохранены.")
        desired = old if undo else result
        if current != desired:
            changes[path] = (backup, current, desired)
    if check:
        print("Проверка пройдена. Изменений нет.")
        return
    for path, (backup, current, desired) in changes.items():
        if not backup.exists():
            with backup.open("xb") as stream:
                if hasattr(os, "fchmod"):
                    os.fchmod(stream.fileno(), 0o600)
                stream.write(current)
    completed = []
    try:
        for path, (_, current, desired) in changes.items():
            write(path, desired)
            completed.append((path, current))
    except BaseException:
        for path, current in reversed(completed):
            write(path, current)
        raise
    print("Исходные файлы восстановлены." if undo else "Анализатор установлен. Запустите main.py.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true")
    group.add_argument("--undo", action="store_true")
    args = parser.parse_args()
    try:
        install(ROOT, args.check, args.undo)
    except (OSError, ValueError, SyntaxError) as error:
        raise SystemExit(f"Установка остановлена. {error}")
