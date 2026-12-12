"""LINE official-account two-way human chat demo (Flask + SQLite)."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import quote

from dotenv import load_dotenv
from reservation_structures import index as get_index, lock, invalidate
load_dotenv()
import qrcode
import requests
from qrcode.image.svg import SvgPathImage
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from flask import Flask, Response, abort, jsonify, redirect, render_template, request, session, url_for

from reservation_service import (
    DINING_MINUTES,
    MAX_ADVANCE_DAYS,
    OPENING_WINDOWS,
    SLOT_MINUTES,
    TABLES,
    allocate_tables,
    available_tables,
    booking_code,
    cancel_reservation,
    claim_due_reminders,
    create_intent,
    create_reminder,
    current_time,
    expire_waitlist_offers,
    finish_pending_action,
    finish_reminder,
    lookup_reservations,
    normalize_phone,
    parse_slot,
    promotion_applies,
    promote_waitlist,
    reservation_schema,
    reservation_status,
    set_simulated_time,
    submit_line_intent,
)

app = Flask(__name__)
app.secret_key = os.environ.get('FLASK_SECRET_KEY', '')
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=os.environ.get('SESSION_COOKIE_SECURE', 'true').lower() == 'true',
    SESSION_COOKIE_SAMESITE='Lax',
)
LINE_SECRET = os.environ.get('LINE_CHANNEL_SECRET', '')
LINE_TOKEN = os.environ.get('LINE_CHANNEL_ACCESS_TOKEN', '')
LINE_BASIC_ID = os.environ.get('LINE_BASIC_ID', '@960lcwig').strip()
ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD', '')
DB_PATH = os.environ.get('DB_PATH', str(Path(__file__).with_name('line_chat.sqlite3')))
RESERVATION_CODE_PATTERN = re.compile(r'^夜雀訂位確認[:： ]*([A-Z0-9_-]{32})$', re.IGNORECASE)
BOOKING_CODE_PATTERN = re.compile(r'^NS-\d{1,12}$', re.IGNORECASE)
ENABLE_TIME_SIMULATION = os.environ.get('ENABLE_TIME_SIMULATION', '').lower() == 'true'
SCHEDULER_ENABLED = os.environ.get('SCHEDULER_ENABLED', 'true').lower() == 'true'
SCHEDULER = None
SCHEDULER_LOCK = threading.Lock()


@contextmanager
def db():
    with lock:
        try:
            with connection() as conn:
                yield conn
        except Exception:
            invalidate()
            raise


@contextmanager
def connection():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout=15000')
    try:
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
        reservation_schema(conn)
        conn.execute("""CREATE TABLE IF NOT EXISTS delivery_log(
            id INTEGER PRIMARY KEY, at TEXT, body TEXT, sent INTEGER)""")
        get_index(conn)
        yield conn
        get_index(conn)
        conn.commit()
    finally:
        conn.close()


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
    token = request.headers.get('X-CSRF-Token', '') or request.form.get('csrf', '')
    return hmac.compare_digest(token, session.get('csrf', 'missing'))


@app.get('/')
def index():
    return redirect(url_for('dashboard'))


@app.get('/reservation')
def reservation_page():
    with db() as conn:
        return render_template('reservation.html', today=current_time(conn).date().isoformat())


@app.get('/api/reservation-slots')
def reservation_slots():
    date_value = request.args.get('date', '')
    party_value = request.args.get('party_size', '')
    try:
        selected_day = datetime.strptime(date_value, '%Y-%m-%d').date()
        party_size = int(party_value)
        if not 1 <= party_size <= sum(TABLES.values()):
            raise ValueError('人數需介於 1 至 36 人。')
    except ValueError as error:
        return jsonify(error=str(error) or '請提供有效日期與人數。'), 400

    slots = []
    with db() as conn:
        now = current_time(conn)
        if selected_day < now.date() or selected_day > now.date() + timedelta(days=MAX_ADVANCE_DAYS):
            return jsonify(error=f'日期需在今天至未來 {MAX_ADVANCE_DAYS} 天內。'), 400
        now_time = now.time().replace(tzinfo=None)
        active_window = next(
            ((opening, closing) for opening, closing in OPENING_WINDOWS if opening <= now_time < closing),
            None,
        )
        if active_window:
            business_status = f'目前營業中（至 {active_window[1].strftime("%H:%M")}）。'
        else:
            upcoming = next((opening for opening, _ in OPENING_WINDOWS if opening > now_time), None)
            if upcoming:
                business_status = f'目前非營業時段；今日下一時段 {upcoming.strftime("%H:%M")} 開始。'
            else:
                business_status = '目前非營業時段；今日營業時段已結束。'
        for opening, closing in OPENING_WINDOWS:
            candidate = datetime.combine(selected_day, opening)
            final_slot = datetime.combine(selected_day, closing) - timedelta(minutes=DINING_MINUTES)
            while candidate <= final_slot:
                try:
                    start, end, _ = parse_slot(
                        candidate.strftime('%Y-%m-%d'),
                        candidate.strftime('%H:%M'),
                        party_size,
                        now,
                    )
                except ValueError:
                    candidate += timedelta(minutes=SLOT_MINUTES)
                    continue
                tables = allocate_tables(conn, start, end, party_size)
                slots.append({
                    'time': candidate.strftime('%H:%M'),
                    'available': tables is not None,
                    'remaining_seats': sum(TABLES[table_id] for table_id in available_tables(conn, start, end)),
                    'promotion': promotion_applies(start),
                })
                candidate += timedelta(minutes=SLOT_MINUTES)
    return jsonify({
        'slots': slots,
        'business_status': business_status,
        'simulation_enabled': ENABLE_TIME_SIMULATION,
        'current_time': now.isoformat(timespec='minutes'),
    })


def reservation_line_url(token):
    line_id = quote(LINE_BASIC_ID, safe='')
    message = quote(f'夜雀訂位確認:{token}', safe='')
    return f'https://line.me/R/oaMessage/{line_id}/?{message}'


@app.post('/api/reservation-intents')
def reservation_intent():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(error='請提供有效的訂位資料。'), 400
    try:
        with db() as conn:
            token, _, expires_at = create_intent(conn, payload)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    return jsonify({
        'token': token,
        'line_url': reservation_line_url(token),
        'expires_at': expires_at.isoformat(timespec='seconds'),
        'status': 'awaiting_line',
    }), 201


@app.get('/api/reservation-status/<token>')
def reservation_public_status(token):
    if not re.fullmatch(r'[A-Z0-9_-]{32}', token, re.IGNORECASE):
        return jsonify(error='找不到訂位資料。'), 404
    with db() as conn:
        status_data = reservation_status(conn, token)
    if not status_data:
        return jsonify(error='找不到訂位資料。'), 404
    return jsonify(status_data)


@app.get('/api/reservation-qr/<token>')
def reservation_qr(token):
    if not re.fullmatch(r'[A-Z0-9_-]{32}', token, re.IGNORECASE):
        abort(404)
    with db() as conn:
        status_data = reservation_status(conn, token)
    if not status_data or status_data['status'] != 'awaiting_line':
        abort(404)

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=6,
        border=2,
    )
    qr.add_data(reservation_line_url(token))
    qr.make(fit=True)
    image = qr.make_image(image_factory=SvgPathImage)
    response = Response(image.to_string(), mimetype='image/svg+xml')
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.route('/login', methods=['GET', 'POST'])
def login():
    if not ready():
        return 'Server environment variables missing. Check deployment environment.', 503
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


@app.get('/reservations')
@admin_required
def reservation_dashboard():
    with db() as conn:
        today = current_time(conn).date().isoformat()
    return render_template(
        'reservations.html', today=today,
        csrf=session['csrf'],
        simulation_enabled=ENABLE_TIME_SIMULATION,
    )


@app.get('/api/reservations')
@admin_required
def reservation_list():
    query = request.args.get("query", "").strip()
    day = request.args.get("date", "")
    with db() as conn:
        state = get_index(conn)
        rows = lookup_reservations(conn,query) if query else state.by_id.values()
        result = []
        for row in rows:
            if day and row["starts_at"][:10] != day:
                continue
            item = dict(row)
            item.pop("line_user_id",None)
            item["rank"] = state.rank(row)
            item["table_ids"] = json.loads(item["table_ids"])
            result.append(item)
        return jsonify(sorted(result,key=lambda x:(x["starts_at"],x["id"])))


@app.get("/api/deliveries")
@admin_required
def deliveries():
    with db() as conn:
        return jsonify([dict(r) for r in conn.execute(
            "SELECT * FROM delivery_log ORDER BY id DESC LIMIT 40")])


def log_delivery(conn,message,sent):
    conn.execute("INSERT INTO delivery_log(at,body,sent) VALUES(?,?,?)",
                 (current_time(conn).isoformat(timespec="seconds"),message,int(sent)))


@app.get('/api/simulation-time')
@admin_required
def simulation_time_status():
    with db() as conn:
        simulated = conn.execute(
            "SELECT value FROM runtime_settings WHERE key='simulated_now'"
        ).fetchone()
        now = current_time(conn)
    return jsonify({
        'enabled': ENABLE_TIME_SIMULATION,
        'simulated': simulated['value'] if simulated else None,
        'now': now.isoformat(timespec='minutes'),
    })


@app.post('/api/simulation-time')
@admin_required
def update_simulation_time():
    if not csrf_ok():
        return jsonify(error='CSRF check failed'), 403
    if not ENABLE_TIME_SIMULATION:
        return jsonify(error='模擬時間功能未啟用。'), 403
    payload = request.get_json(silent=True)
    value = payload.get('simulated_at') if isinstance(payload, dict) else None
    if value is not None and not isinstance(value, str):
        return jsonify(error='模擬時間格式不正確。'), 400
    try:
        with db() as conn:
            simulated = set_simulated_time(conn, value)
        job_result = run_scheduled_jobs()
    except ValueError as error:
        return jsonify(error=str(error)), 400
    return jsonify({
        'ok': True,
        'simulated': simulated.isoformat(timespec='minutes') if simulated else None,
        **job_result,
    })


def push_reservation_update(user_id, message):
    sent = send_line_push(user_id, message)
    with db() as conn:
        log_delivery(conn,message,sent)
        if sent:
            record_line_push(conn, user_id, message)
    return sent


def send_line_push(user_id, message):
    try:
        response = requests.post(
            'https://api.line.me/v2/bot/message/push',
            headers={'Authorization': f'Bearer {LINE_TOKEN}', 'Content-Type': 'application/json'},
            json={'to': user_id, 'messages': [{'type': 'text', 'text': message}]},
            timeout=12,
        )
        response.raise_for_status()
    except requests.RequestException:
        app.logger.exception('LINE reservation status push failed')
        return False
    return True


def record_line_push(conn, user_id, message):
    conn.execute(
        'INSERT INTO messages(event_id,user_id,direction,content,created_at) VALUES(NULL,?,?,?,?)',
        (user_id, 'out', message, ts()),
    )


def notify_waitlist_offers(offers):
    results = []
    for offer in offers:
        table_names = ', '.join(offer['table_ids'])
        message = (
            f'夜雀食堂候補座位已為你保留 10 分鐘！\n'
            f'訂位編號：{booking_code(offer["reservation_id"])}\n'
            f'日期：{offer["starts_at"][:10]}\n時間：{offer["starts_at"][11:16]}\n'
            f'人數：{offer["party_size"]} 位\n桌位：{table_names}\n'
            f'保留至 {offer["expires_at"][11:19]}，請回覆「確認」或「放棄」。' 
        )
        results.append({
            'reservation_id': offer['reservation_id'],
            'sent': push_reservation_update(offer['line_user_id'], message),
        })
    return results


def run_scheduled_jobs():
    with db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        now = current_time(conn)
        expired_ids, offers = expire_waitlist_offers(conn, now)
        conn.commit()
        reminders = claim_due_reminders(conn, now)
        conn.commit()
        expired = [get_index(conn).by_id[rid] for rid in expired_ids]
    for row in expired:
        push_reservation_update(row["line_user_id"],f"夜雀食堂 {booking_code(row['id'])} 已逾時，候補保留已取消。")
    offer_results = notify_waitlist_offers(offers)
    reminder_results = []
    for reminder in reminders:
        message = (
            f'夜雀食堂用餐提醒：請依下方時間準時入座。\n'
            f'訂位編號：{booking_code(reminder["reservation_id"])}\n'
            f'日期：{reminder["starts_at"][:10]}\n時間：{reminder["starts_at"][11:16]}\n'
            f'人數：{reminder["party_size"]} 位'
        )
        with db() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current = conn.execute(
                """SELECT r.status AS reminder_status, b.status AS reservation_status
                   FROM reminders r JOIN reservations b ON b.id=r.reservation_id
                   WHERE r.reservation_id=?""",
                (reminder['reservation_id'],),
            ).fetchone()
            if not current or current['reminder_status'] != 'sending' or current['reservation_status'] != 'confirmed':
                finish_reminder(
                    conn,
                    reminder['reservation_id'],
                    False,
                    '訂位已取消或提醒已失效',
                    current_time(conn),
                )
                conn.commit()
                reminder_results.append({
                    'reservation_id': reminder['reservation_id'],
                    'sent': False,
                })
                continue
            sent = send_line_push(reminder['line_user_id'], message)
            log_delivery(conn,message,sent)
            if sent:
                record_line_push(conn, reminder['line_user_id'], message)
            finish_reminder(
                conn,
                reminder['reservation_id'],
                sent,
                None if sent else "LINE reminder push failed",
                current_time(conn),
            )
            conn.commit()
        reminder_results.append({
            'reservation_id': reminder['reservation_id'],
            'sent': sent,
        })
    return {
        'expired_waitlist_offers': expired_ids,
        'waitlist_notifications': offer_results,
        'reminders': reminder_results,
    }


def start_scheduler():
    global SCHEDULER
    if not SCHEDULER_ENABLED or app.testing:
        return
    with SCHEDULER_LOCK:
        if SCHEDULER and SCHEDULER.running:
            return
        SCHEDULER = BackgroundScheduler(timezone='Asia/Taipei')
        SCHEDULER.add_job(
            run_scheduled_jobs,
            IntervalTrigger(seconds=15),
            id='reservation-reminders-and-waitlist',
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        SCHEDULER.start()


@app.post('/api/reservations/<int:reservation_id>/status')
@admin_required
def update_reservation_status(reservation_id):
    if not csrf_ok():
        return jsonify(error='CSRF check failed'), 403
    payload = request.get_json(silent=True)
    new_status = payload.get('status') if isinstance(payload, dict) else None
    if new_status not in ('confirmed', 'waitlist', 'cancelled'):
        return jsonify(error='不支援的訂位狀態。'), 400
    offers = []
    with db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        booking = conn.execute('SELECT * FROM reservations WHERE id=?', (reservation_id,)).fetchone()
        if not booking:
            conn.rollback()
            return jsonify(error='找不到訂位。'), 404
        changed = booking['status'] != new_status
        now = current_time(conn)
        if changed and new_status != 'cancelled':
            return jsonify(error='請由顧客透過 LINE 確認保留，已失效的訂位請重新申請。'), 409
        if new_status == 'cancelled':
            _, _, offers = cancel_reservation(conn, reservation_id)
        conn.commit()

    notification_sent = None
    if changed:
        date_text = booking['starts_at'][:10]
        time_text = booking['starts_at'][11:16]
        status_text = {'confirmed': '訂位已確認', 'waitlist': '已列入候補', 'cancelled': '訂位已取消'}[new_status]
        notification_sent = push_reservation_update(
            booking['line_user_id'],
            f'夜雀食堂訂位更新：{status_text}\n日期：{date_text}\n時間：{time_text}\n人數：{booking["party_size"]} 位',
        )
    offer_notifications = notify_waitlist_offers(offers)
    return jsonify({
        'ok': True,
        'status': new_status,
        'notification_sent': notification_sent,
        'waitlist_notifications': offer_notifications,
    })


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
        return jsonify(error='LINE 送訊失敗，請查看服務日誌及帳號訊息額度'), 502
    with db() as conn:
        conn.execute('INSERT INTO messages(event_id,user_id,direction,content,created_at) VALUES(NULL,?,?,?,?)', (user_id,'out',content,ts()))
        conn.commit()
    return jsonify(ok=True)


def booking_confirmation_message(booking):
    table_names = ', '.join(json.loads(booking['table_ids']))
    return (
        f'夜雀食堂訂位成功！\n訂位編號：{booking_code(booking["id"])}\n'
        f'日期：{booking["starts_at"][:10]}\n時間：{booking["starts_at"][11:16]}\n'
        f'人數：{booking["party_size"]} 位\n桌位：{table_names}'
    )


def booking_waitlist_message(booking):
    return (
        f'該時段目前客滿，已加入候補佇列。\n候補編號：{booking_code(booking["id"])}\n'
        f'日期：{booking["starts_at"][:10]}\n時間：{booking["starts_at"][11:16]}\n'
        f'人數：{booking["party_size"]} 位\n'
        f'候補桌型：{booking["table_queue"]} 人桌；目前第 {booking["rank"]} 位。'
    )


def queue_question(row):
    size = row["party_size"]
    kind = "2 人桌" if size <= 2 else "4 人桌" if size <= 4 else "併桌"
    return f"{row['starts_at'][5:10]} {row['starts_at'][11:16]} 的{kind}已客滿，要登記候補嗎？請在 10 分鐘內回覆「候補」或「取消」。"


def process_line_message(conn, line_user_id, content):
    message = content.strip()
    if message in ('確認', '取消', '放棄', '候補'):
        result, error = finish_pending_action(
            conn,
            line_user_id,
            confirmed=message in ('確認','候補'), join=message == '候補',
        )
        if error:
            return error, (result or {}).get('offers', [])
        if result['action'] == 'join_queue':
            return queue_question(result), []
        if result['action'] == 'reservation_created':
            booking = result['reservation']
            reply = (
                booking_confirmation_message(booking)
                if booking['status'] == 'confirmed'
                else booking_waitlist_message(booking)
            )
            return reply, []
        if result['action'] == 'expired':
            return '確認期限已過，此候補座位已讓給下一位。', result.get('offers', [])
        if result['action'] == 'declined':
            return '已取消待確認事項。', result.get('offers', [])

    intent_match = RESERVATION_CODE_PATTERN.fullmatch(message)
    if intent_match:
        booking, error = submit_line_intent(conn, intent_match.group(1), line_user_id)
        if error:
            return error, []
        if booking.get('action') == 'join_queue':
            return queue_question(booking), []
        if booking.get('action') == 'duplicate_confirmation':
            duplicate = booking['duplicates'][0]
            return (
                f'發現同一電話已有時間重疊的訂位 {booking_code(duplicate["id"])} '
                f'（{duplicate["starts_at"][:10]} {duplicate["starts_at"][11:16]}，{duplicate["party_size"]} 人），是重複訂位嗎？\n'
                '若仍要新增，請在 10 分鐘內回覆「確認」；回覆「取消」放棄本次訂位。',
                [],
            )
        if booking['status'] == 'confirmed':
            return booking_confirmation_message(booking), []
        if booking["status"] != "waitlist":
            return f"此連結已使用，請輸入「查詢 {booking_code(booking['id'])}」查看最新狀態。", []
        booking["rank"] = get_index(conn).rank(booking)
        return booking_waitlist_message(booking), []

    cancel_match = re.fullmatch(r'(?:取消|取消訂位)\s+(NS-\d{1,12})', message, re.IGNORECASE)
    if cancel_match:
        reservation_id = int(cancel_match.group(1)[3:])
        booking, reply, offers = cancel_reservation(
            conn,
            reservation_id,
            line_user_id=line_user_id,
        )
        if not booking:
            return reply, offers
        if booking['status'] == 'cancelled':
            reply = f'訂位 {booking_code(reservation_id)} 已取消，已同步釋出座位。'
        return reply, offers

    query = None
    query_match = re.fullmatch(r'(?:查詢|查訂位|訂位查詢)\s+(.+)', message)
    if query_match:
        query = query_match.group(1).strip()
    elif BOOKING_CODE_PATTERN.fullmatch(message) or len(normalize_phone(message)) >= 8:
        query = message
    if query:
        reservations = lookup_reservations(conn, query, line_user_id=line_user_id)
        if not reservations:
            return '找不到你名下符合的訂位。可傳送「查詢 NS-000001」或「查詢 你的電話」。', []
        lines = ['查詢到以下訂位：']
        for booking in reservations[:10]:
            labels = {
                'confirmed': '已確認',
                'waitlist': f'候補排隊中（{booking["table_queue"]} 人桌），第 {get_index(conn).rank(booking)} 位',
                'waitlist_offered': '候補座位保留中，請回覆「確認」',
                'cancelled': '已取消',
                'waitlist_expired': '候補確認逾時',
            }
            lines.append(
                f'{booking_code(booking["id"])}｜{booking["starts_at"][:10]} '
                f'{booking["starts_at"][11:16]}｜{booking["party_size"]} 位｜'
                f'{labels.get(booking["status"], booking["status"])}'
            )
            if booking['status'] in ('confirmed', 'waitlist', 'waitlist_offered'):
                lines.append(f'取消請傳送「取消 {booking_code(booking["id"])}」。')
        return '\n'.join(lines), []

    return None, []


def reply_to_line(reply_token, message):
    if not reply_token:
        return
    try:
        response = requests.post(
            'https://api.line.me/v2/bot/message/reply',
            headers={'Authorization': f'Bearer {LINE_TOKEN}', 'Content-Type': 'application/json'},
            json={'replyToken': reply_token, 'messages': [{'type': 'text', 'text': message}]},
            timeout=12,
        )
        response.raise_for_status()
    except requests.RequestException:
        app.logger.exception('LINE webhook reply failed')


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
    replies = []
    offers = []
    with db() as conn:
        for event in payload.get('events', []):
            source = event.get('source', {})
            uid = source.get('userId')
            if source.get('type') != 'user' or not uid:
                continue
            conn.execute('BEGIN IMMEDIATE')
            kind = event.get('type')
            if kind not in ('message', 'follow'):
                conn.commit()
                continue
            msg = event.get('message', {})
            if kind == 'message':
                content = msg.get('text', '') if msg.get('type') == 'text' else '[非文字訊息：暫不支援顯示]'
            else:
                content = '[新增好友]'
            when = ts()
            conn.execute('INSERT INTO users(user_id,display_name,last_seen) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET last_seen=excluded.last_seen', (uid,uid,when))
            inserted = conn.execute('INSERT OR IGNORE INTO messages(event_id,user_id,direction,content,created_at) VALUES(?,?,?,?,?)',
                (event.get('webhookEventId'),uid,'in',content[:5000],when))
            if event.get('webhookEventId') and inserted.rowcount == 0:
                conn.commit()
                continue
            reply_text = None
            if kind == 'message' and isinstance(content, str):
                reply_text, generated_offers = process_line_message(conn, uid, content)
                offers.extend(generated_offers)
            conn.commit()
            reply_token = event.get('replyToken')
            if reply_text and reply_token:
                replies.append((reply_token, reply_text))
    for reply_token, reply_text in replies:
        reply_to_line(reply_token, reply_text)
    notify_waitlist_offers(offers)
    # Human replies only: no auto-response.
    return 'OK', 200


if __name__ == '__main__':
    start_scheduler()
    app.run(port=int(os.environ.get('PORT','5000')))
else:
    start_scheduler()
