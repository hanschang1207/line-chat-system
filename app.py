"""LINE 官方帳號原生聊天室 MVP：菜單、問答、購物車、自取預訂。"""
import os
import json
import hmac
import base64
import hashlib
import logging
import sqlite3
from pathlib import Path
from threading import Lock

import requests
from flask import Flask, request, abort
from knowledge import MENU, answer, menu_text, cart_summary, current_time

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)
TOKEN = os.environ.get('LINE_CHANNEL_ACCESS_TOKEN', '')
SECRET = os.environ.get('LINE_CHANNEL_SECRET', '')
DB = os.environ.get('DB_PATH', 'sparrow.sqlite3')
DB_LOCK = Lock()


def connect():
    conn = sqlite3.connect(DB, timeout=15)
    conn.execute('PRAGMA busy_timeout=15000')
    conn.execute('CREATE TABLE IF NOT EXISTS cart (user_id TEXT NOT NULL, sku TEXT NOT NULL, qty INTEGER NOT NULL, PRIMARY KEY(user_id, sku))')
    conn.execute('CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, items TEXT NOT NULL, amount INTEGER NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL)')
    conn.execute('CREATE TABLE IF NOT EXISTS events (webhook_event_id TEXT PRIMARY KEY)')
    conn.commit()
    return conn


def unique_event(event):
    eid = event.get('webhookEventId')
    if not eid:
        return True
    with DB_LOCK, connect() as db:
        result = db.execute('INSERT OR IGNORE INTO events (webhook_event_id) VALUES (?)', (eid,))
        db.commit()
        return result.rowcount == 1


def cart_for(uid):
    with connect() as db:
        return dict(db.execute('SELECT sku, qty FROM cart WHERE user_id=?', (uid,)).fetchall())


def add_to_cart(uid, sku):
    with DB_LOCK, connect() as db:
        db.execute('INSERT INTO cart(user_id,sku,qty) VALUES(?,?,1) ON CONFLICT(user_id,sku) DO UPDATE SET qty=MIN(qty+1,99)', (uid, sku))
        db.commit()


def clear_cart(uid):
    with DB_LOCK, connect() as db:
        db.execute('DELETE FROM cart WHERE user_id=?', (uid,))
        db.commit()


def save_order(uid):
    with DB_LOCK, connect() as db:
        # 同一筆交易內讀取購物車、建立訂單並清空
        cart = dict(db.execute('SELECT sku,qty FROM cart WHERE user_id=?', (uid,)))
        if not cart:
            return None
        total = cart_summary(cart)[1]
        cur = db.execute('INSERT INTO orders(user_id,items,amount,created_at,status) VALUES(?,?,?,?,?)',
                         (uid, json.dumps(cart, ensure_ascii=False), total, current_time().isoformat(), '待店家確認'))
        db.execute('DELETE FROM cart WHERE user_id=?', (uid,))
        db.commit()
        return cur.lastrowid


def quick(text, choices=('菜單', '點餐', '購物車', '優惠', '營業時間')):
    return {
        'type': 'text', 'text': text[:5000],
        'quickReply': {'items': [
            {'type': 'action', 'action': {'type': 'message', 'label': c, 'text': c}}
            for c in choices
        ]}
    }


def order_buttons():
    # LINE Quick Reply 最多 13 個操作；8 項菜 + 購物車 + 清空 = 10 個
    return {'type': 'text', 'text': '🍴 點選餐點加入購物車（每次一份）\n' + '\n'.join(f'{v[0]} ${v[1]}' for v in MENU.values()),
            'quickReply': {'items': [
                {'type': 'action', 'action': {'type': 'postback', 'label': v[0][:20], 'data': f'add:{sku}', 'displayText': f'加入 {v[0]}'}}
                for sku, v in MENU.items()
            ] + [
                {'type': 'action', 'action': {'type': 'message', 'label': '🛒 購物車', 'text': '購物車'}},
                {'type': 'action', 'action': {'type': 'message', 'label': '清空購物車', 'text': '清空購物車'}}
            ]}}


def handle(event):
    source = event.get('source', {})
    uid = source.get('userId')
    # 防止把不同人的購物車混在一起；此版本僅支援一對一聊天。
    if source.get('type') != 'user' or not uid:
        return [quick('請先在與夜雀食堂官方帳號的一對一聊天室使用點餐功能。')]

    kind = event.get('type')
    if kind == 'follow':
        return [quick('歡迎來到夜雀食堂！🌙\n輸入「菜單」看餐點、「點餐」加入購物車，也可以直接問營業、優惠或過敏原資訊。')]
    if kind == 'postback':
        data = event.get('postback', {}).get('data', '')
        if data.startswith('add:'):
            sku = data[4:]
            if sku in MENU:
                add_to_cart(uid, sku)
                return [quick(f'✅ 已加入：{MENU[sku][0]}\n' + cart_summary(cart_for(uid))[0], ('繼續點餐', '購物車', '送出預訂', '清空購物車'))]
        return [quick('無效的操作，請重新選擇。')]
    if kind != 'message' or event.get('message', {}).get('type') != 'text':
        return [quick('目前僅支援文字訊息與點餐按鈕。')]

    message = event['message']['text'].strip()
    if message in ('開始', '幫助', 'help', '選單'):
        return [quick('歡迎光臨夜雀食堂！\n可用功能：菜單、點餐、購物車、送出預訂、清空購物車。\n也可以直接詢問營業時間、優惠、素食、過敏原等。')]
    if message == '菜單':
        return [quick(menu_text(), ('點餐', '購物車', '優惠', '營業時間'))]
    if message in ('點餐', '繼續點餐'):
        return [order_buttons()]
    if message == '購物車':
        return [quick(cart_summary(cart_for(uid))[0], ('繼續點餐', '送出預訂', '清空購物車'))]
    if message == '清空購物車':
        clear_cart(uid)
        return [quick('已清空購物車。')]
    if message == '送出預訂':
        order_id = save_order(uid)
        if order_id is None:
            return [quick('購物車是空的，請先點餐。')]
        return [quick(f'🧾 已建立自取預訂紀錄 #{order_id}（待店家確認）。\n這不是店家已接受訂單的通知；請等候店家確認取餐時間及付款方式。')]
    return [quick(answer(message))]


def reply(token, messages):
    response = requests.post(
        'https://api.line.me/v2/bot/message/reply',
        headers={'Authorization': f'Bearer {TOKEN}', 'Content-Type': 'application/json'},
        json={'replyToken': token, 'messages': messages[:5]}, timeout=8,
    )
    response.raise_for_status()


@app.get('/')
def home():
    return '夜雀食堂 LINE Bot 運作中', 200


@app.post('/webhook')
def webhook():
    if not TOKEN or not SECRET:
        app.logger.error('未設定 LINE_CHANNEL_ACCESS_TOKEN 或 LINE_CHANNEL_SECRET')
        abort(503)
    raw = request.get_data()
    expected = base64.b64encode(hmac.new(SECRET.encode('utf-8'), raw, hashlib.sha256).digest()).decode()
    if not hmac.compare_digest(request.headers.get('X-Line-Signature', ''), expected):
        abort(400)
    payload = request.get_json(silent=True) or {}
    for event in payload.get('events', []):
        if not unique_event(event):
            continue
        if not event.get('replyToken'):
            continue
        try:
            messages = handle(event)
            if messages:
                reply(event['replyToken'], messages)
        except Exception:
            app.logger.exception('處理 LINE webhook 發生錯誤')
            # 勿在日誌輸出 access token、secret 或完整顧客訊息
            return 'Server error', 500
    return 'OK', 200


if __name__ == '__main__':
    app.run(port=int(os.environ.get('PORT', '5000')))
