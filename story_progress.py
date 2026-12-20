"""Late tutorial context and passive evidence from ordinary UI events."""
import re

from story_live import norm
from story_route import slava_call_type
from tutorial import normalize, npc_answer


GIFT = "нажми [получить], чтобы открыть свой подарок"
MINE_EXIT = "уволиться с работы и сдать форму"
CALL_TASKS = {"отъехать от заправки", "сесть в автомобиль",
              "отправиться в арзамас", "выйти из шахты"}
TOUR = (
    ("ну здарова! крепыши нам нужны, давай я тебе устрою экскурсию?", "да"),
    ("во-первых, тебе нужно переодеться.", "далее"),
    ("здесь тебе и предстоит попотеть.", "далее"),
    ("после того как выкопал руду, её нужно отнести на ленту сдачи.", "далее"),
    ("ладно... думаю я тебе все доходчиво объяснил,", "за работу!"),
)


def foreman_answer(task, name, text, buttons):
    if normalize(name) != "прораб - кириллыч" or not isinstance(buttons, (list, tuple)):
        return None
    line = normalize(re.sub(r"</?font\b[^>]*>", "", str(text), flags=re.I))
    if task == "войти в шахту":
        expected = next((label for prefix, label in TOUR if line.startswith(prefix)), None)
        if expected is None:
            return None
        labels = {expected}
    elif task == MINE_EXIT and line == "уже хочешь уволиться? быстро однако...":
        expected = "уволиться"
        labels = {expected, "остаться"}
    else:
        return None
    options = {normalize(b.get("text")): b["key"] for b in buttons
               if isinstance(b, dict) and type(b.get("key")) is int and b["key"] >= 0}
    if options.keys() == labels and len(set(options.values())) == len(buttons):
        return options[expected]
    return None


class StoryProgress:
    def __init__(self):
        self.task = ""
        self.hidden_at = None
        self.call = None
        self.answered = False
        self.replies = set()
        self.gift = None
        self.notices = {}

    def quest(self, text):
        task = normalize(text)
        self.hidden_at = None
        if task != self.task:
            self.task = task
            self.call = None
            self.answered = False
            self.replies.clear()
            self.gift = "prompt" if task == GIFT else None
            self.notices.clear()

    def hide(self, now):
        if self.hidden_at is None:
            self.hidden_at = now

    def context(self, now):
        # The HUD closes before the tour and farewell. Never reuse this for motion.
        if self.hidden_at is None or now - self.hidden_at <= 30:
            return self.task
        return ""

    def npc_key(self, npc, now):
        name, text, buttons = npc
        task = self.context(now)
        if not task or (name, text) in self.replies:
            return None
        key = npc_answer(task, name, buttons)
        return key if key is not None else foreman_answer(task, name, text, buttons)

    def observe_call(self, data, now):
        # A replacement notification invalidates the previously offered button.
        self.call = None
        if (data.get("c") != 1 and not self.answered and self.context(now) in CALL_TASKS
                and normalize(data.get("s")) == "нажмите 'ответить' для ответа на звонок дяди славы."):
            kind = slava_call_type(data)
            if kind is not None:
                self.call = (kind, now)

    def take_call(self, now):
        if self.call is not None:
            kind, received = self.call
            self.call = None
            if now - received <= 10 and self.context(now) in CALL_TASKS:
                self.answered = True
                return kind
        return None

    def case_menu(self, cases):
        if self.gift == "prompt" and cases:
            self.gift = "menu"

    def case_result(self, prizes):
        if self.gift == "menu" and prizes:
            self.gift = "preview"

    def notification(self, text):
        line = norm(text)
        if self.gift == "preview" and line == "награды получены в «добычу»":
            self.gift = "notified"
        elif self.gift == "notified":
            for key, pattern in (
                ("rubles", r"вы получили ([0-9]{1,10}) рублей"),
                ("level", r"получен ([0-9]{1,4}) уровень!"),
                ("xp", r"получено ([0-9]{1,10}) ед\. опыта"),
            ):
                match = re.fullmatch(pattern, line)
                if match:
                    self.notices.setdefault(key, int(match[1]))

    def snapshot(self):
        return {"stage": self.gift, **self.notices} if self.gift else {}
