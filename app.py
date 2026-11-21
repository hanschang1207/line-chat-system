"""LINE official-account two-way human chat demo (Flask + SQLite)."""
import base64
import hashlib
import hmac
import os
import secrets
import sqlite3
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path

import requests
from flask import Flask, abort, jsonify, redirect, render_template, request, session, url_for

app = Flask(__name__)
app.secret_key = os.environ.get('FLASK_SECRET_KEY', '')
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SECURE=True, SESSION_COOKIE_SAMESITE='Lax')
LINE_SECRET = os.environ.get('LINE_CHANNEL_SECRET', '')
LINE_TOKEN = os.environ.get('LINE_CHANNEL_ACCESS_TOKEN', '')
ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD', '')
DB_PATH = os.environ.get('DB_PATH', '/tmp/line_chat.sqlite3')


def db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout=15000')
    conn.execute('CREATE TABLE IF NOT EXISTS users (user_id TEXT PRIMARY KEY, display_name TEXT, last_seen TEXT)')
    conn.execute('''CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT UNIQUE,
        user_id TEXT NOT NULL,
        direction TEXT NOT NULL,
        content TEXT NOT NULL,
        created_at TEXT NOT NULL
    )''')
    conn.commit()
    return conn


def ts():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def ready():
    return all((app.secret_key, LINE_SECRET, LINE_TOKEN, ADMIN_PASSWORD))


def admin_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get('admin'):
            if request.path.startswith('/api/'):
                return jsonify(error='not authenticated'), 401
            return redirect(url_for('login'))
        return fn(*args, **kwargs)
    return wrapped


def csrf_ok():
    return hmac.compare_digest(request.headers.get('X-CSRF-Token', ''), session.get('csrf', 'missing'))


@app.get('/')
def index():
    return redirect(url_for('dashboard'))


@app.route('/login', methods=['GET', 'POST'])
def login():
    if not ready():
        return 'Server environment variables missing. Check Render Environment.', 503
    error = ''
    if request.method == 'POST':
        if hmac.compare_digest(request.form.get('password', ''), ADMIN_PASSWORD):
            session.clear()
            session['admin'] = True
            session['csrf'] = secrets.token_urlsafe(32)
            return redirect(url_for('dashboard'))
        error = '密碼錯誤'
    return render_template('login.html', error=error)


@app.post('/logout')
@admin_required
def logout():
    if not csrf_ok():
        abort(403)
    session.clear()
    return redirect(url_for('login'))


@app.get('/chat')
@admin_required
def dashboard():
    return render_template('chat.html', csrf=session['csrf'])


@app.get('/api/users')
@admin_required
def users():
    with db() as conn:
        rows = conn.execute('''SELECT u.user_id, COALESCE(u.display_name, u.user_id) AS display_name,
            u.last_seen, (SELECT content FROM messages m WHERE m.user_id = u.user_id ORDER BY m.id DESC LIMIT 1) AS last_message
            FROM users u ORDER BY last_seen DESC''').fetchall()
    return jsonify([dict(x) for x in rows])


@app.get('/api/messages/<user_id>')
@admin_required
def messages(user_id):
    with db() as conn:
        rows = conn.execute('SELECT id, direction, content, created_at FROM messages WHERE user_id=? ORDER BY id DESC LIMIT 100', (user_id,)).fetchall()
    return jsonify([dict(x) for x in reversed(rows)])


@app.post('/api/send')
@admin_required
def send():
    if not csrf_ok():
        return jsonify(error='CSRF check failed'), 403
    payload = request.get_json(silent=True) or {}
    user_id, content = payload.get('user_id', ''), payload.get('text', '').strip()
    if not isinstance(user_id, str) or not isinstance(content, str) or not 1 <= len(content) <= 5000:
        return jsonify(error='請輸入 1–5000 字訊息'), 400
    with db() as conn:
        exists = conn.execute('SELECT 1 FROM users WHERE user_id=?', (user_id,)).fetchone()
    if not exists:
        return jsonify(error='只能回覆已傳訊給官方帳號的使用者'), 400
    try:
        r = requests.post('https://api.line.me/v2/bot/message/push',
            headers={'Authorization': f'Bearer {LINE_TOKEN}', 'Content-Type':'application/json'},
            json={'to':user_id, 'messages':[{'type':'text','text':content}]}, timeout=12)
        r.raise_for_status()
    except requests.RequestException:
        app.logger.exception('LINE push API failure')
        return jsonify(error='LINE 送訊失敗，請查看 Render Logs 及帳號訊息額度'), 502
    with db() as conn:
        conn.execute('INSERT INTO messages(event_id,user_id,direction,content,created_at) VALUES(NULL,?,?,?,?)', (user_id,'out',content,ts()))
        conn.commit()
    return jsonify(ok=True)


@app.post('/webhook')
def webhook():
    if not LINE_SECRET or not LINE_TOKEN:
        abort(503)
    raw = request.get_data()
    actual = request.headers.get('X-Line-Signature', '')
    expected = base64.b64encode(hmac.new(LINE_SECRET.encode(), raw, hashlib.sha256).digest()).decode()
    if not hmac.compare_digest(actual, expected):
        abort(400)
    payload = request.get_json(silent=True) or {}
    with db() as conn:
        for event in payload.get('events', []):
            source = event.get('source', {})
            uid = source.get('userId')
            if source.get('type') != 'user' or not uid:
                continue
            kind = event.get('type')
            if kind not in ('message', 'follow'):
                continue
            msg = event.get('message', {})
            if kind == 'message':
                content = msg.get('text', '') if msg.get('type') == 'text' else '[非文字訊息：暫不支援顯示]'
            else:
                content = '[新增好友]'
            when = ts()
            conn.execute('INSERT INTO users(user_id,display_name,last_seen) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET last_seen=excluded.last_seen', (uid,uid,when))
            conn.execute('INSERT OR IGNORE INTO messages(event_id,user_id,direction,content,created_at) VALUES(?,?,?,?,?)',
                (event.get('webhookEventId'),uid,'in',content[:5000],when))
        conn.commit()
    # Human replies only: no auto-response.
    return 'OK', 200


if __name__ == '__main__':
    app.run(port=int(os.environ.get('PORT','5000')))
