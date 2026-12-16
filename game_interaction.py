"""Track the game's replies to the existing in-world interaction button."""
from collections import deque
import math
import time

from story_gps import point

CONTEXT_INTERACTION = 18
REPLY_WINDOW = 12.0
NEARBY_RADIUS = 2.0
MAX_EVENTS = 12


def standing_at(api, target, radius, *, inside):
    """Check the current player, including the side of an interior transition."""
    session = api.session
    if (session.connected is not True or session.sync.enabled is not True
            or session.players.bot.frozen is True or api.getbotsyncstate() != "onfoot"
            or api.getbottargetposition() is not None):
        return False
    interior = api.getbotinterior()
    pos = point(api.getbotposition())
    return (type(interior) is int and interior >= 0 and (interior > 0) == inside
            and pos is not None and math.dist(pos, target) <= radius)


def sync_standing(api, target, radius, *, inside):
    """Flush the engine's real on-foot position once, without setting coordinates."""
    if not standing_at(api, target, radius, inside=inside):
        return False
    # send_player_sync also advances any active movement. Only call it at rest.
    try:
        delivered = api.session.sync.send_player_sync()
    except OSError:
        return False
    if delivered is False:
        return False
    return standing_at(api, target, radius, inside=inside)


def nearby_interaction_points(api):
    position = point(api.getbotposition())
    if position is None:
        return []
    nearby = []
    for pickup_id, data in api.getallpickups().items():
        if type(pickup_id) is not int or pickup_id < 0 or not isinstance(data, dict):
            continue
        location = point(tuple(data.get(axis) for axis in ("x", "y", "z")))
        if location is None:
            continue
        distance = math.dist(position, location)
        if distance <= NEARBY_RADIUS:
            nearby.append({"id": pickup_id, "distance": round(distance, 2)})
    return sorted(nearby, key=lambda row: (row["distance"], row["id"]))


class InteractionReply:
    """One bounded result per worker. Caller serializes reads and updates."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.request = None
        self.events = deque(maxlen=MAX_EVENTS)
        self.wire = {}
        self.error = None
        self.deadline = 0

    def start(self, target, source, method, nearby=()):
        self.reset()
        self.request = {
            "id": target, "source": source, "method": method, "nearby": list(nearby)[:5],
        }
        self.deadline = time.monotonic() + REPLY_WINDOW
        return self.request

    def active(self):
        return self.request is not None and self.error is None and time.monotonic() < self.deadline

    def fail(self, request, error):
        if self.request is request:
            self.error = error

    def observe_wire(self, interface, size):
        if self.active() and len(self.wire) < MAX_EVENTS:
            self.wire[interface] = size

    def observe(self, kind, identifier, state, title="", fields=(), menu=True):
        if not self.active():
            return
        item = {
            "kind": kind, "id": identifier, "state": state, "title": title,
            "fields": list(fields), "menu": menu,
        }
        if not self.events or self.events[-1] != item:
            self.events.append(item)
        if kind == "json":
            self.wire.pop(identifier, None)

    def observe_json(self, interface, data, name, clean, background=False):
        if not self.active():
            return
        if data.get("c") == 1 and data.get("o") != 1:
            state = "закрытие"
        elif data.get("o") == 1 or data.get("open") is True:
            state = "открытие"
        else:
            state = "данные"
        fields = [clean(key)[:24] for key in list(data)[:10]]
        caption = name or ""
        # An unfamiliar payload may also contain account fields. For it,
        # expose just the field names and the interface identifier.
        if name and isinstance(data.get("title"), str):
            title = clean(data["title"])[:120]
            if title:
                caption = title
        self.observe("json", interface, state, caption, fields,
                     menu=not background and state != "закрытие")

    def snapshot(self):
        if self.request is None:
            return None
        state = "waiting" if self.active() else "timeout"
        if any(event["menu"] for event in self.events):
            state = "received"
        if self.error is not None:
            state = "error"
        return {
            **self.request, "state": state, "error": self.error,
            "events": list(self.events),
            "unparsed": [{"id": key, "size": size} for key, size in self.wire.items()],
        }


def format_interaction_reply(reply):
    if not isinstance(reply, dict):
        return "Подойди к точке и нажми «Взаимодействовать». Здесь появятся ответы игры."
    status = {
        "waiting": "Жду ответа игры",
        "received": "Получены данные игровых окон",
        "timeout": "Окно за 12 секунд не получено",
        "error": reply.get("error") or "Не удалось отправить нажатие",
    }
    method = "Вход в точку" if reply.get("method") == "pickup" else "Нажатие взаимодействия"
    lines = [f"{reply.get('source', 'Управление')} · {method.lower()} · ID {reply.get('id')}",
             status.get(reply.get("state"), "Состояние неизвестно")]
    if reply.get("events"):
        lines.append("")
        for event in reply["events"]:
            title = event.get("title") or "Игровой интерфейс"
            fields = ", ".join(event.get("fields") or ())
            lines.append(f"• {title} · ID {event['id']} · {event['state']}")
            if fields:
                lines.append(f"  Поля · {fields}")
    for packet in reply.get("unparsed", ()):
        lines.append(f"• ID {packet['id']} · движок не разобрал данные ({packet['size']} байт)")
    if reply.get("nearby"):
        targets = ", ".join(f"{row['id']} ({row['distance']} м)" for row in reply["nearby"])
        lines.extend(("", f"Точки у персонажа при нажатии · {targets}",
                      "Чтобы нажать на конкретную точку, открой «Кнопки» и введи Pickup ID."))
    return "\n".join(lines)
