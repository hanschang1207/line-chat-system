"""夜雀食堂：根據提供的 HTML 參考檔整理的菜單、規則及問答。"""
from datetime import datetime, time
from zoneinfo import ZoneInfo
import re

MENU = {
    'eel': ('烤八目鰻', 60, '串', 'food'),
    'rice': ('飯糰', 30, '個', 'food'),
    'ramen': ('豚骨拉麵', 80, '碗', 'food'),
    'cake': ('無意識蛋糕慕斯', 160, '份', 'food'),
    'dango': ('永源亭特製團子（10 個）', 80, '份', 'food'),
    'wellington': ('威靈頓牛排（今日特餐）', 520, '份', 'food'),
    'sake': ('雀酒', 60, '杯', 'drink'),
    'fourteen': ('十四夜（今日特調酒）', 800, '碗', 'drink'),
}

FAQ = [
    ('外送', '本食堂可提供外送，範圍為食堂 20 公里內。外送費：餐點原價 $500（含）以下 $30，超過 $500 免外送費。實際距離及訂單仍需店家確認。'),
    ('營業', '夜雀食堂營業時間為每日 11:30–14:30、17:00–20:00。'),
    ('時間', '夜雀食堂營業時間為每日 11:30–14:30、17:00–20:00。'),
    ('付款', '夜雀食堂可使用信用卡或現金付款。'),
    ('信用卡', '夜雀食堂可使用信用卡或現金付款。'),
    ('素食', '飯糰可做素食；若需純素請另外告知。原始設定中永源亭特製團子為純素，實際食材請再向店家確認。'),
    ('純素', '飯糰可做素食；若需純素請另外告知。原始設定中永源亭特製團子為純素，實際食材請再向店家確認。'),
    ('過敏', '無意識蛋糕慕斯含奶類、牛奶、洋蔥及蜂蜜；團子含米，醬汁含蜂蜜與醬油，醬油可能含大豆與小麥。若有過敏，務必向店家確認完整成分與交叉接觸。'),
    ('優惠', '每日 18:00–19:30，主餐搭配雀酒享主餐 9 折；飲品不折。外送時主餐與外送費合計 9 折（實際外送需店家確認）。'),
    ('折扣', '每日 18:00–19:30，主餐搭配雀酒享主餐 9 折；飲品不折。'),
    ('老闆娘', '老闆娘喜歡唱歌，心情好時可以點歌，但請勿在她忙碌時打擾；老闆娘不可食用。'),
    ('幽幽子', '食堂情境設定：幽幽子小姐因多次襲擊老闆娘未遂，被列為黑名單。'),
    ('八目鰻', '烤八目鰻是本食堂招牌，每串 $60。關於八目鰻與視力的傳聞只是故事設定，不能替代醫療建議。'),
    ('十四夜', '今日特調酒：十四夜，$800／碗。'),
    ('牛排', '今日特餐：威靈頓牛排，$520／份。'),
    ('團子', '永源亭特製團子，每 10 個 $80。'),
]


def current_time():
    return datetime.now(ZoneInfo('Asia/Taipei'))


def menu_text():
    return '🍽️ 夜雀食堂菜單\n' + '\n'.join(f'・{v[0]}　${v[1]}／{v[2]}' for v in MENU.values()) + '\n\n輸入「點餐」就可以按鈕加入購物車。'


def answer(question):
    q = re.sub(r'\s+', '', question).lower()
    if '視力' in q or '看不清' in q:
        return '八目鰻改善視力是食堂世界觀設定，並非醫療建議；視力異常請尋求專業協助。'
    if '菜單' in q or '價格' in q or '價錢' in q:
        return menu_text()
    for keyword, reply in FAQ:
        if keyword in q:
            return reply
    return '目前知識庫沒有足夠資料回答這個問題。可以輸入「菜單」、「營業時間」、「優惠」、「素食」、「外送」或「點餐」。'


def cart_summary(cart):
    subtotal = sum(MENU[k][1] * qty for k, qty in cart.items() if k in MENU and qty > 0)
    food = sum(MENU[k][1] * qty for k, qty in cart.items() if k in MENU and MENU[k][3] == 'food' and qty > 0)
    promo_time = time(18, 0) <= current_time().time() < time(19, 30)
    promo = promo_time and cart.get('sake', 0) > 0
    discount = round(food * .1) if promo else 0
    lines = [f'・{MENU[k][0]} × {qty}：${MENU[k][1] * qty}' for k, qty in cart.items() if k in MENU and qty > 0]
    if not lines:
        return '🛒 購物車目前是空的。', 0
    lines += [f'餐點小計：${subtotal}', f'優惠折抵：-${discount}', f'預計合計：${subtotal - discount}', '目前僅提供「自取預訂」示範；是否接單、付款及取餐時間均須店家另行確認。']
    return '🛒 購物車\n' + '\n'.join(lines), subtotal - discount
