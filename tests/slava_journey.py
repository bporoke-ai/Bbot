"""Second half of the worker replay. All responses are local synthetic events."""
import math
from unittest.mock import call

from story_kiosk import START
from story_routes import routes


def continue_to_gift(test, api, callbacks):
    """Advance the fake game only after the real worker issues the expected action."""
    api.get_story_fuel_quote = api.get_story_mine_state = None
    api.getallpickups.return_value = {}
    api.GetDialog.return_value = None
    api.send_npc_dialog_response.reset_mock(side_effect=True)
    api.SendDialogResponse.reset_mock(side_effect=True)
    api.SendPickup.reset_mock(side_effect=True)
    api.pickup_interact.reset_mock(side_effect=True)
    api.setbotvehicle.reset_mock(side_effect=True)
    api.sendchat.reset_mock(side_effect=True)
    api.send_call_notification_response.reset_mock()
    api.session.send_json.reset_mock(side_effect=True)
    api.getbothealth.return_value = 100

    def emit(name, *args):
        callbacks[name](api, *args)

    def ui(interface, **data):
        emit("on_ui", interface, data)

    def task(text):
        emit("on_quest", text)

    def at(key):
        return tuple(routes()[key]["points"][-1])

    def transfer(interior, xyz):
        api.getbotposition.return_value = xyz
        api.getbotinterior.return_value = interior
        emit("on_position", *xyz)
        emit("on_interior", interior)

    def move(*xyz, **kwargs):
        api.getbotposition.return_value = xyz
        return api.MoveToCoord.call_count

    def seat(key, seat_id=0):
        api.getbotsyncstate.return_value = "vehicle" if key else "onfoot"
        api.getbotvehicle.return_value = dict(vehicle_id=key, seat_id=seat_id)
        return True

    def park_at(xyz):
        car = dict(vehicle_id=17, model_id=1, **dict(zip("xyz", xyz)))
        api.getallvehicles.return_value = {17: car}
        api.getvehicle.return_value = car

    api.MoveToCoord.side_effect = move
    api.setbotvehicle.side_effect = seat
    draws = {10: "Оплатить", 20: "Ударить"}
    api.gettextdraw.side_effect = lambda i: dict(text=draws[i], selectable=True)
    for i in draws:
        emit("on_textdraw", i, api.gettextdraw(i))

    def wait(check, label, limit=80):
        for _ in range(limit):
            if check():
                return
            yield
        test.fail(f"{label} at {api.getbotposition()}, last calls {api.method_calls[-8:]}")

    def arrive(key):
        yield from wait(lambda: math.dist(api.getbotposition(), at(key)) < 1.1, key, 2 * len(routes()[key]["points"]) + 20)

    def dialog(title, text, first="Да", second="Нет", style=0, row=None):
        old = api.SendDialogResponse.call_count
        d = dict(dialog_id=0, dialog_style=style, dialog_title=title, dialog_info=text,
                 dialog_button1=first, dialog_button2=second)
        api.GetDialog.return_value = d
        emit("on_dialog", *d.values())
        yield from wait(lambda: api.SendDialogResponse.call_count > old, title)
        response = call(r=1, i="") if row is None else call(r=1, l=row)
        test.assertEqual(api.SendDialogResponse.call_args, response)
        # Keep the answered snapshot in GetDialog, just like PyRakBR.
        ui(10, c=1)

    def phone(*lines):
        old = api.send_call_notification_response.call_count
        ui(39, c=1)
        ring = dict(o=1, t=7, h="Дядя Слава", b="Ответить",
                    s="Нажмите 'Ответить' для ответа на звонок дяди Славы.")
        ui(65, **ring)
        yield from wait(lambda: api.send_call_notification_response.call_count > old, "Ответ на звонок")
        test.assertEqual(api.send_call_notification_response.call_args, call(notification_type=7, button=1))
        ui(65, c=1)
        ui(65, **ring)
        for line in lines:
            before = api.session.send_json.call_count
            ui(114, o=1, d=1.5, t="Дядя Слава: " + line)
            yield from wait(lambda: api.session.send_json.call_count > before, line)
            test.assertEqual(api.session.send_json.call_args, call(114, {"c": 1}, packet_name="interface_npc_dialog_response"))
            ui(114, c=1)
        test.assertEqual(api.send_call_notification_response.call_count, old + 1)

    def npc(name, text, label, *others):
        before = api.send_npc_dialog_response.call_count
        choices = [dict(text=other, key=i) for i, other in enumerate(others)]
        choices.append(dict(text=label, key=before + 7))
        emit("on_npc", name, text, 1, choices)
        yield from wait(lambda: api.send_npc_dialog_response.call_count > before, text)
        test.assertEqual(api.send_npc_dialog_response.call_args, call(before + 7))
        ui(63, c=1)

    def interact():
        yield from wait(lambda: api.pickup_interact.called, "Взаимодействие")
        api.pickup_interact.assert_called_once_with(18)
        api.pickup_interact.reset_mock()

    # The native header precedes the task. Only the subsequent adapter quote
    # and live button can authorize a payment.
    yield from arrive("drive_fuel.vehicle")
    ui(87, o=1, id=2)
    yield from wait(lambda: api.session.send_json.called, "Подсказка АЗС")
    test.assertEqual(api.session.send_json.call_args.args, (87, {"c": 1}))
    ui(87, c=1)
    ui(2, o=1, h="Рекомендуемый тип топлива: [color=#ffc700]95[/color]", m=112)
    yield
    task("Заправить автомобиль")
    yield
    api.sendClickTextdraw.assert_not_called()
    ui(2, selected=95, liters=107, unit_price=25, total=2675, currency="RUB_GAME", pay={"textdraw_id": 10})
    yield from wait(lambda: api.sendClickTextdraw.called, "Оплата АЗС")
    api.sendClickTextdraw.assert_called_once_with(10)
    ui(2, c=1)
    task("Отъехать от заправки")
    emit("on_game_text", 1, 3000, "~w~Сумма: ~g~~h~0 rub~n~~w~Литров: ~b~107")
    yield from arrive("leave_fuel.vehicle")
    park_at(at("leave_fuel.vehicle"))
    yield from phone("Алло! Ну что, на месте? И даже толкать не пришлось?",
                     "Тогда канистру прикупи.", "А, и ремонтный набор не забудь!")
    task("Купить канистру с бензином")
    yield from wait(lambda: api.getbotsyncstate() == "onfoot", "Выход у АЗС")
    yield from interact()
    yield from dialog("Покупка канистры", "Канистра на этой заправке стоит 500 руб\nВы хотите купить ее?")

    task("Войти в магазин 24/7")
    yield from arrive("enter_shop.walk")
    transfer(1, (1545.67, 416.50, 1001.04))
    task("Купить ремонтный набор")
    api.getall3dtextlabels.return_value = {1: dict(x=1547.13, y=414.24, z=1001.84, attached_player_id=65535,
        attached_vehicle_id=65535, text="Список\nтоваров\n{FFCD00}Введите /buy")}
    yield from wait(lambda: api.sendchat.called, "Второй прилавок")
    api.sendchat.assert_called_once_with("/buy")
    yield from dialog("Магазин 24/7", "1. Аптечка\t300 руб\n6. Ремонтный набор\t790 руб", "Купить", "", 4, 1)
    ui(87, o=1, id=24)
    task("Выйти из магазина")
    api.getallpickups.return_value = {627: dict(model_id=19132, spawn_type=23, x=1544.05, y=416.30, z=1001.04)}
    yield from wait(lambda: api.SendPickup.called, "Выход из второго 24/7")
    api.SendPickup.assert_called_once_with(627)
    test.assertEqual(api.session.send_json.call_args.args, (87, {"c": 1}))
    transfer(0, (2241.75, -1793.65, 21.76))
    task("Сядьте в автомобиль")
    yield from wait(lambda: api.getbotsyncstate() == "vehicle", "Посадка у второго 24/7")
    yield from phone("Алло! Слушай, а как у тебя с деньгами?", "Вот что, если хочешь заработать — езжай к шахте.")

    task("Отправиться в Арзамас")
    yield from arrive("drive_arzamas.vehicle")
    yield from phone("До шахты совсем немного.")
    task("Отправиться к шахте")
    yield from arrive("drive_mine.vehicle")
    park_at(at("drive_mine.vehicle"))
    task("Войти в шахту")
    yield from wait(lambda: api.getbotsyncstate() == "onfoot", "Выход у шахты")
    yield from interact()
    transfer(3, (522.62, 517.62, 1000.31))
    ui(39, c=1)
    foreman = "Прораб - Кириллыч"
    for line, label in (
        ("Ну здарова! Крепыши нам нужны, давай я тебе устрою экскурсию?", "Да"),
        ("Во-первых, тебе нужно переодеться. Тут у нас есть раздевалка.", "Далее"),
        ("Здесь тебе и предстоит попотеть.", "Далее"),
        ("После того как выкопал руду, её нужно отнести на ленту сдачи.", "Далее"),
        ("Ладно... Думаю я тебе все доходчиво объяснил, а там разберешься.", "За работу!"),
    ):
        yield from npc(foreman, line, label)
    task("Переодеться в рабочую форму")
    yield from interact()
    yield from dialog("Работа шахтёра", "Вы хотите устроиться на работу шахтера?")
    ui(39, c=1)
    yield from arrive("dig.walk")
    for index in (1, 2):
        ui(31, o=1, g=1, p_title="Раскопка руды", p_start=50*(index-1), p_max=50*index, p_max_bar=100)
        yield
        ui(31, o=1, g=2)
        yield
        test.assertEqual(api.sendClickTextdraw.call_count, index)
        ui(31, phase="timing", round_id=index, pointer=.5, green_start=.4, green_end=.6, press={"textdraw_id": 20})
        yield from wait(lambda: api.sendClickTextdraw.call_count == index + 1, "Шкала добычи")
    test.assertEqual(api.sendClickTextdraw.call_args_list, [call(10), call(20), call(20)])
    ui(31, c=1)
    task("Сдайте руду на пункт")
    yield from interact()
    emit("on_chat", "Вы доставили руду {FFFF00}17 кг")
    ui(39, c=1)
    yield from dialog("Рабочий день – Завершен", "Рабочий день был завершён.", "Хорошо", "")
    task("Уволиться с работы и сдать форму")
    yield from interact()
    yield from npc(foreman, "Уже хочешь <font color='#ff0000'>уволиться</font>? Быстро однако...", "Уволиться", "Остаться")
    emit("on_chat", "Ваш рабочий день завершен. Было добыто 17 кг. руды и заработано 250 рублей.")
    task("Выйти из шахты")
    yield from interact()
    transfer(0, (2379.09, 1668.93, 13.77))
    yield from phone("Как прошла смена?")
    task("Сесть в автомобиль")
    yield from wait(lambda: api.getbotsyncstate() == "vehicle", "Посадка у шахты")
    yield from phone("Возвращайся.")
    task("Вернуться к дяде Славе")
    api.getall3dtextlabels.return_value = {1: dict(text="Дядя Слава", attached_player_id=65535,
        attached_vehicle_id=65535, **dict(zip("xyz", START)))}
    yield from wait(lambda: api.getbotsyncstate() == "onfoot", "Возвращение к Славе", 1100)
    yield from interact()
    ui(39, c=1)
    yield from npc("Дядя Слава | Обучение", "Приезжай", "Хорошо")
    yield from dialog("Награда", "Вы получили награду за прохождение этапа обучения: Кейс «Бомжа»", "Отлично", "")
    task("Нажми [Получить], чтобы открыть свой подарок")
    emit("on_story_cases", [{"case_id": 13, "count": 1}])
    ui(73, t=1, cc=[dict(id=13, cot=1, n="Кейс Бомжа")])
    yield from wait(lambda: api.CaseOpen.called, "Открытие подарка")
    emit("on_story_prizes", [18])
    yield from wait(lambda: api.CaseCollectReward.called, "Получение приза")
    ui(13, o=1, t=3, i="Награды получены в «Добычу»")
    for text in ("Вы получили 20000 рублей", "Получен 2 уровень!", "Получено 8 ед. опыта"):
        ui(13, o=1, t=3, i=text)
    yield from dialog("Награда", "Вы получили награду за прохождение обучения: 20.000 рублей", "Отлично", "")
    yield
    api.CaseOpen.assert_called_once_with(13, skip_animation=False)
    api.CaseCollectReward.assert_called_once_with([18])
    test.assertEqual(api.setbotvehicle.call_args_list, [call(0), call(17, seat_id=0), call(0), call(17, seat_id=0), call(0)])
    test.assertEqual(api.send_call_notification_response.call_count, 5)
