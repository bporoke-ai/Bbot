"""Match observed standard tutorial dialogues, without guessing interface IDs."""
import re
from story_live import Action, norm


def _rows(dialog):
    rows = str(dialog.get('dialog_info') or '').replace('\r\n', '\n').splitlines()
    return rows[1:] if dialog.get('dialog_style') == 5 else rows


def _item_name(row):
    row = re.sub(r'^\s*\d+[.)]\s*', '', norm(row.split('\t', 1)[0]))
    return re.sub(r'\s+\d[\d ]*\s*(?:руб\.?|₽|р\.?)$', '', row).strip()


def choose(task, dialog, *, answered=None):
    if answered is not None and dialog == answered:
        return None
    if not isinstance(dialog, dict) or dialog.get('dialog_id') in (None, -1, 65535):
        return None
    task = norm(task)
    title = norm(dialog.get('dialog_title'))
    b1 = norm(dialog.get('dialog_button1'))
    b2 = norm(dialog.get('dialog_button2'))
    style = dialog.get('dialog_style')
    products = {'купить аптечку': ('аптечка', 'shop_medkit'),
                'купить ремонтный набор': ('ремонтный набор', 'shop_repair')}
    if task in products and title == 'магазин 24/7' and b1 == 'купить' and style in (2, 4, 5):
        item, kind = products[task]
        matches = [i for i, row in enumerate(_rows(dialog)) if _item_name(row) == item]
        return Action(kind, matches[0]) if len(matches) == 1 else None
    if style != 0:
        return None
    body = norm(dialog.get('dialog_info')).rstrip('?!.')
    if (task == 'купить канистру с бензином' and title == 'покупка канистры'
            and b1 == 'да' and b2 == 'нет'
            and body == 'канистра на этой заправке стоит 500 руб вы хотите купить ее'):
        return Action('fuel_canister', 0)
    if (task == 'переодеться в рабочую форму' and title == 'работа шахтера'
            and b1 == 'да' and b2 == 'нет' and body == 'вы хотите устроиться на работу шахтера'):
        return Action('mine_job', 0)
    if (task in ('сдать руду на пункт', 'сдайте руду на пункт', 'сдайте руду на ленту', 'уволиться с работы и сдать форму')
            and title in ('рабочий день - завершен', 'рабочий день – завершен')
            and b1 == 'хорошо' and not b2 and 'рабочий день был завершен' in body):
        return Action('mine_end', 0)
    return None


def execute(api, action):
    if not api.is_connected():
        return False
    if action.kind in ('shop_medkit', 'shop_repair'):
        return bool(api.SendDialogResponse(r=1, l=action.value))
    if action.kind in ('fuel_canister', 'mine_job', 'mine_end'):
        return bool(api.SendDialogResponse(r=1, i=''))
    return False
