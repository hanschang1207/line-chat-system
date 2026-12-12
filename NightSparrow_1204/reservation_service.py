"""Reservation rules and SQLite operations for the Night Sparrow restaurant."""
import hashlib
import json
import re
import secrets
from reservation_structures import install, index
from datetime import date, datetime, time, timedelta
from itertools import combinations
from zoneinfo import ZoneInfo

TAIPEI = ZoneInfo("Asia/Taipei")
TABLES = {
    **{f"2-{number:02d}": 2 for number in range(1, 7)},
    **{f"4-{number:02d}": 4 for number in range(1, 7)},
}
OPENING_WINDOWS = ((time(11, 30), time(14, 30)), (time(17, 0), time(20, 0)))
PROMOTION_START = time(18, 0)
PROMOTION_END = time(19, 30)
DINING_MINUTES = 90
SLOT_MINUTES = 30
INTENT_MINUTES = 30
MAX_ADVANCE_DAYS = 60
WAITLIST_CONFIRM_MINUTES = 10
DUPLICATE_CONFIRM_MINUTES = 10
REMINDER_LEAD_MINUTES = 60


def local_now():
    return datetime.now(TAIPEI)


def current_time(conn=None):
    if conn is not None:
        row = conn.execute("SELECT value FROM runtime_settings WHERE key='simulated_now'").fetchone()
        if row and row["value"]:
            return datetime.fromisoformat(row["value"]).astimezone(TAIPEI)
    return local_now()


def normalize_phone(value):
    return re.sub(r"\D", "", value)


def booking_code(reservation_id):
    return f"NS-{reservation_id:06d}"


def reservation_schema(conn):
    conn.execute(
        """CREATE TABLE IF NOT EXISTS reservation_intents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token_hash TEXT NOT NULL UNIQUE,
            customer_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            line_name TEXT NOT NULL,
            starts_at TEXT NOT NULL,
            party_size INTEGER NOT NULL,
            notes TEXT NOT NULL,
            status TEXT NOT NULL,
            line_user_id TEXT,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS reservations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            intent_id INTEGER NOT NULL UNIQUE,
            customer_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            line_name TEXT NOT NULL,
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            party_size INTEGER NOT NULL,
            notes TEXT NOT NULL,
            status TEXT NOT NULL,
            table_ids TEXT NOT NULL,
            line_user_id TEXT NOT NULL,
            phone_key TEXT NOT NULL DEFAULT '',
            table_queue INTEGER,
            waitlist_offer_expires_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(intent_id) REFERENCES reservation_intents(id)
        )"""
    )
    existing_columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(reservations)").fetchall()
    }
    if "phone_key" not in existing_columns:
        conn.execute("ALTER TABLE reservations ADD COLUMN phone_key TEXT NOT NULL DEFAULT ''")
    if "table_queue" not in existing_columns:
        conn.execute("ALTER TABLE reservations ADD COLUMN table_queue INTEGER")
    if "waitlist_offer_expires_at" not in existing_columns:
        conn.execute("ALTER TABLE reservations ADD COLUMN waitlist_offer_expires_at TEXT")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS pending_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            line_user_id TEXT NOT NULL UNIQUE,
            action TEXT NOT NULL,
            intent_id INTEGER,
            reservation_id INTEGER,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS reminders (
            reservation_id INTEGER PRIMARY KEY,
            due_at TEXT NOT NULL,
            status TEXT NOT NULL,
            claim_until TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            sent_at TEXT,
            FOREIGN KEY(reservation_id) REFERENCES reservations(id)
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS runtime_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS reservations_time_status ON reservations(status, starts_at, ends_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS reservations_phone_time ON reservations(phone_key, starts_at, ends_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS reservations_line_user ON reservations(line_user_id, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS reminders_due ON reminders(status, due_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS pending_actions_expiry ON pending_actions(expires_at)")
    install(conn)
    legacy_rows = conn.execute(
        "SELECT id, phone, party_size FROM reservations WHERE phone_key=''"
    ).fetchall()
    for row in legacy_rows:
        queue_size = 2 if row["party_size"] <= 2 else 4
        conn.execute(
            "UPDATE reservations SET phone_key=?, table_queue=COALESCE(table_queue, ?) WHERE id=?",
            (normalize_phone(row["phone"]), queue_size, row["id"]),
        )
    conn.commit()


def parse_slot(day_value, time_value, party_value, now=None):
    try:
        day = date.fromisoformat(day_value)
        slot = time.fromisoformat(time_value)
        party_size = int(party_value)
    except (TypeError, ValueError):
        raise ValueError("請提供有效的日期、時間與人數。")
    if slot.strftime("%H:%M") != time_value or slot.second or slot.microsecond:
        raise ValueError("訂位時間必須以半小時為單位。")
    if not 1 <= party_size <= sum(TABLES.values()):
        raise ValueError("人數需介於 1 至 36 人。")
    start = datetime.combine(day, slot, tzinfo=TAIPEI)
    now = now or local_now()
    if start <= now:
        raise ValueError("請選擇尚未到達的訂位時間。")
    if day > now.date() + timedelta(days=MAX_ADVANCE_DAYS):
        raise ValueError(f"目前僅開放未來 {MAX_ADVANCE_DAYS} 天內的訂位。")
    end = start + timedelta(minutes=DINING_MINUTES)
    opening_window = next(
        (
            (opening, closing)
            for opening, closing in OPENING_WINDOWS
            if opening <= slot < closing
        ),
        None,
    )
    if not opening_window:
        raise ValueError("營業時間為 11:30～14:30、17:00～20:00，請重新選擇。")
    opening, closing = opening_window
    slot_offset = int((datetime.combine(day, slot) - datetime.combine(day, opening)).total_seconds() // 60)
    if slot_offset % SLOT_MINUTES or end.time() > closing:
        raise ValueError("此時段無法在打烊前完成 90 分鐘用餐；請選擇其他時段。")
    return start, end, party_size


def promotion_applies(start):
    local_time = start.astimezone(TAIPEI).time()
    return PROMOTION_START <= local_time < PROMOTION_END


def available_tables(conn, start, end, table_size=None):
    blocked = set()
    rows = conn.execute(
        """SELECT table_ids FROM reservations
           WHERE status IN ('confirmed', 'waitlist_offered')
             AND starts_at < ? AND ends_at > ?""",
        (end.isoformat(timespec="minutes"), start.isoformat(timespec="minutes")),
    ).fetchall()
    for row in rows:
        blocked.update(json.loads(row["table_ids"]))
    return [
        table_id for table_id, capacity in TABLES.items()
        if table_id not in blocked and (table_size is None or capacity == table_size)
    ]


def allocate_tables(conn, start, end, party_size, table_size=None):
    if party_size <= 4:
        table_size = 2 if party_size <= 2 else 4
    else:
        table_size = None
    free = available_tables(conn, start, end, table_size)
    choices = []
    for count in range(1, len(free) + 1):
        for selected in combinations(free, count):
            capacity = sum(TABLES[table_id] for table_id in selected)
            if capacity >= party_size:
                choices.append((count, capacity - party_size, selected))
        if choices:
            break
    if not choices:
        return None
    return list(min(choices, key=lambda item: (item[0], item[1], item[2]))[2])


def create_intent(conn, data):
    values = {key: data.get(key, "") for key in ("name", "phone", "line_name", "notes")}
    if any(not isinstance(value, str) for value in values.values()):
        raise ValueError("姓名、聯絡方式、LINE 名稱與備註格式不正確。")
    customer_name = values["name"].strip()
    phone = values["phone"].strip()
    line_name = values["line_name"].strip()
    notes = values["notes"].strip()
    if not customer_name or len(customer_name) > 80:
        raise ValueError("姓名需為 1 至 80 個字元。")
    if not phone or len(phone) > 40:
        raise ValueError("聯絡電話需為 1 至 40 個字元。")
    if len(normalize_phone(phone)) < 7:
        raise ValueError("請輸入有效的聯絡電話。")
    if len(line_name) > 80:
        raise ValueError("LINE 名稱不可超過 80 個字元。")
    if len(notes) > 500:
        raise ValueError("備註不可超過 500 個字元。")
    now = current_time(conn)
    start, _, party_size = parse_slot(
        data.get("date"), data.get("time"), data.get("party_size"), now
    )
    token = secrets.token_urlsafe(24)
    created_at = now
    expires_at = created_at + timedelta(minutes=INTENT_MINUTES)
    cursor = conn.execute(
        """INSERT INTO reservation_intents
        (token_hash, customer_name, phone, line_name, starts_at, party_size, notes, status, created_at, expires_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'awaiting_line', ?, ?)""",
        (
            hashlib.sha256(token.encode("ascii")).hexdigest(),
            customer_name,
            phone,
            line_name,
            start.isoformat(timespec="minutes"),
            party_size,
            notes,
            created_at.isoformat(timespec="seconds"),
            expires_at.isoformat(timespec="seconds"),
        ),
    )
    conn.execute(
        "DELETE FROM reservation_intents WHERE status='expired' AND created_at < ?",
        ((created_at - timedelta(days=7)).isoformat(timespec="seconds"),),
    )
    conn.commit()
    return token, cursor.lastrowid, expires_at


def reservation_status(conn, token):
    token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
    intent = conn.execute(
        "SELECT id, starts_at, party_size, status, expires_at FROM reservation_intents WHERE token_hash=?",
        (token_hash,),
    ).fetchone()
    if not intent:
        return None
    booking = conn.execute(
        "SELECT * FROM reservations WHERE intent_id=?",
        (intent["id"],),
    ).fetchone()
    if booking:
        return {
            "status": booking["status"],
            "rank": index(conn).rank(booking),
            "code": booking_code(booking["id"]),
            "deadline": booking["waitlist_offer_expires_at"],
            "date": booking["starts_at"][:10],
            "time": booking["starts_at"][11:16],
            "party_size": booking["party_size"],
        }
    if intent["status"] == "awaiting_line" and datetime.fromisoformat(intent["expires_at"]) <= current_time(conn):
        return {"status": "expired"}
    return {
        "status": intent["status"],
        "date": intent["starts_at"][:10],
        "time": intent["starts_at"][11:16],
        "party_size": intent["party_size"],
    }


ACTIVE_RESERVATION_STATUSES = ("confirmed", "waitlist", "waitlist_offered")


def lookup_reservations(conn, query, line_user_id=None):
    state = index(conn)
    code = re.fullmatch(r"(?:NS-|R)([0-9]{1,12})", query.strip(), re.I)
    if code:
        rows = [state.by_id.get(int(code[1]))]
    else:
        rows = state.by_phone.get(normalize_phone(query), {}).values()
    return [dict(r) for r in rows if r and (not line_user_id or r["line_user_id"] == line_user_id)]


def find_duplicate_reservations(conn, phone_key, start, end):
    return [row for row in index(conn).by_phone.get(phone_key, {}).values()
            if row["status"] in ACTIVE_RESERVATION_STATUSES
            and row["starts_at"][:10] == start.date().isoformat()
            and datetime.fromisoformat(row["starts_at"]) < end
            and datetime.fromisoformat(row["ends_at"]) > start]


def create_reminder(conn, reservation_id, starts_at):
    due_at = datetime.fromisoformat(starts_at) - timedelta(minutes=REMINDER_LEAD_MINUTES)
    conn.execute(
        """INSERT INTO reminders(reservation_id, due_at, status)
           VALUES (?, ?, 'pending')
           ON CONFLICT(reservation_id) DO UPDATE SET
             due_at=excluded.due_at, status='pending', claim_until=NULL,
             attempts=0, last_error=NULL, sent_at=NULL""",
        (reservation_id, due_at.isoformat(timespec="minutes")),
    )


def create_reservation(conn, intent, line_user_id, now):
    start = datetime.fromisoformat(intent["starts_at"])
    end = start + timedelta(minutes=DINING_MINUTES)
    tables = allocate_tables(conn, start, end, intent["party_size"])
    if not tables and intent["status"] != "awaiting_waitlist":
        expires = (now + timedelta(minutes=10)).isoformat(timespec="seconds")
        conn.execute("UPDATE reservation_intents SET status='awaiting_waitlist',line_user_id=? WHERE id=?",
                     (line_user_id,intent["id"]))
        conn.execute("""INSERT INTO pending_actions(line_user_id,action,intent_id,expires_at,created_at)
                        VALUES(?,'join_queue',?,?,?)""", (line_user_id,intent["id"],expires,now.isoformat()))
        return {"action":"join_queue","starts_at":intent["starts_at"],"party_size":intent["party_size"]}
    status = "confirmed" if tables else "waitlist"
    queue_size = None if tables else (2 if intent["party_size"] <= 2 else 4)
    conn.execute(
        "UPDATE reservation_intents SET status='submitted', line_user_id=? WHERE id=?",
        (line_user_id, intent["id"]),
    )
    cursor = conn.execute(
        """INSERT INTO reservations
        (intent_id, customer_name, phone, line_name, starts_at, ends_at, party_size, notes,
         status, table_ids, line_user_id, phone_key, table_queue, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            intent["id"],
            intent["customer_name"],
            intent["phone"],
            intent["line_name"],
            intent["starts_at"],
            end.isoformat(timespec="minutes"),
            intent["party_size"],
            intent["notes"],
            status,
            json.dumps(tables or [], ensure_ascii=False),
            line_user_id,
            normalize_phone(intent["phone"]),
            queue_size,
            now.isoformat(timespec="seconds"),
            now.isoformat(timespec="seconds"),
        ),
    )
    reservation = dict(
        conn.execute("SELECT * FROM reservations WHERE id=?", (cursor.lastrowid,)).fetchone()
    )
    if status == "confirmed":
        create_reminder(conn, reservation["id"], reservation["starts_at"])
    reservation["rank"] = index(conn).rank(reservation)
    return reservation


def submit_line_intent(conn, token, line_user_id):
    token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
    intent = conn.execute(
        "SELECT * FROM reservation_intents WHERE token_hash=?",
        (token_hash,),
    ).fetchone()
    if not intent:
        return None, "找不到這筆訂位資料，請回到訂位網頁重新操作。"
    existing = conn.execute(
        "SELECT * FROM reservations WHERE intent_id=?",
        (intent["id"],),
    ).fetchone()
    if existing:
        if existing["line_user_id"] != line_user_id:
            return None, "這筆訂位連結已由其他 LINE 帳號使用。"
        return dict(existing), None
    if intent["status"] != "awaiting_line":
        return None, "這筆訂位連結已使用，請回到訂位網頁查看狀態。"
    now = current_time(conn)
    if datetime.fromisoformat(intent["expires_at"]) <= now:
        conn.execute("UPDATE reservation_intents SET status='expired' WHERE id=?", (intent["id"],))
        return None, "訂位連結已逾期，請回到網頁重新送出。"
    start = datetime.fromisoformat(intent["starts_at"])
    end = start + timedelta(minutes=DINING_MINUTES)
    if start <= now:
        conn.execute("UPDATE reservation_intents SET status='expired' WHERE id=?", (intent["id"],))
        return None, "訂位時間已過，請回到網頁選擇其他時段。"
    pending = conn.execute(
        "SELECT id FROM pending_actions WHERE line_user_id=?",
        (line_user_id,),
    ).fetchone()
    if pending:
        return None, "你有一筆待確認事項，請先回覆「確認」或「取消」後再送出新訂位。"
    duplicates = find_duplicate_reservations(
        conn,
        normalize_phone(intent["phone"]),
        start,
        end,
    )
    if duplicates:
        expires_at = now + timedelta(minutes=DUPLICATE_CONFIRM_MINUTES)
        conn.execute(
            "UPDATE reservation_intents SET status='awaiting_duplicate', line_user_id=? WHERE id=?",
            (line_user_id, intent["id"]),
        )
        conn.execute(
            """INSERT INTO pending_actions
               (line_user_id, action, intent_id, expires_at, created_at)
               VALUES (?, 'duplicate_confirmation', ?, ?, ?)""",
            (
                line_user_id,
                intent["id"],
                expires_at.isoformat(timespec="seconds"),
                now.isoformat(timespec="seconds"),
            ),
        )
        return {
            "action": "duplicate_confirmation",
            "intent_id": intent["id"],
            "duplicates": [dict(row) for row in duplicates],
        }, None
    return create_reservation(conn, intent, line_user_id, now), None


def finish_pending_action(conn, line_user_id, confirmed, join=False):
    now = current_time(conn)
    action = conn.execute(
        "SELECT * FROM pending_actions WHERE line_user_id=?",
        (line_user_id,),
    ).fetchone()
    if not action:
        return None, "目前沒有待確認的訂位事項。"
    if confirmed and join != (action["action"] == "join_queue"):
        return None, "請回覆「候補」或「取消」。" if not join else "請回覆「確認」或「取消」。"
    conn.execute("DELETE FROM pending_actions WHERE id=?", (action["id"],))
    if datetime.fromisoformat(action["expires_at"]) <= now:
        if action["action"] == "waitlist_confirmation" and action["reservation_id"]:
            reservation = conn.execute(
                "SELECT table_queue, table_ids FROM reservations WHERE id=?",
                (action["reservation_id"],),
            ).fetchone()
            expire_waitlist_offer(conn, action["reservation_id"], now)
            if reservation:
                offers = promote_waitlist(conn, [reservation["table_queue"]], now)
                return {"action": "expired", "offers": offers}, "確認期限已過，此候補座位已讓給下一位。"
        if action["action"] in ("duplicate_confirmation","join_queue"):
            conn.execute(
                "UPDATE reservation_intents SET status='expired' WHERE id=?",
                (action["intent_id"],),
            )
        return None, "確認期限已過，請重新操作。"
    if not confirmed:
        if action["action"] in ("duplicate_confirmation","join_queue"):
            conn.execute(
                "UPDATE reservation_intents SET status='declined' WHERE id=?",
                (action["intent_id"],),
            )
        elif action["action"] == "waitlist_confirmation":
            reservation = conn.execute(
                "SELECT table_queue FROM reservations WHERE id=?",
                (action["reservation_id"],),
            ).fetchone()
            expire_waitlist_offer(conn, action["reservation_id"], now)
            offers = promote_waitlist(
                conn,
                [reservation["table_queue"]] if reservation else [],
                now,
            )
            return {"action": "declined", "offers": offers}, "已取消這次候補遞補。"
        return {"action": "declined"}, "已取消待確認事項。"
    if action["action"] in ("duplicate_confirmation","join_queue"):
        intent = conn.execute(
            "SELECT * FROM reservation_intents WHERE id=? AND status IN ('awaiting_duplicate','awaiting_waitlist')",
            (action["intent_id"],),
        ).fetchone()
        if not intent:
            return None, "這筆訂位已失效，請重新操作。"
        if datetime.fromisoformat(intent["starts_at"]) <= now:
            conn.execute(
                "UPDATE reservation_intents SET status='expired' WHERE id=?",
                (intent["id"],),
            )
            return None, "訂位時間已過，請重新選擇時段。"
        reservation = create_reservation(conn, intent, line_user_id, now)
        if reservation.get("action") == "join_queue":
            return reservation, None
        return {"action": "reservation_created", "reservation": reservation}, None
    if action["action"] == "waitlist_confirmation":
        reservation = conn.execute(
            "SELECT * FROM reservations WHERE id=? AND status='waitlist_offered'",
            (action["reservation_id"],),
        ).fetchone()
        if not reservation:
            return None, "這個候補座位已失效，請查詢最新訂位狀態。"
        conn.execute(
            """UPDATE reservations SET status='confirmed', table_queue=NULL,
               waitlist_offer_expires_at=NULL, updated_at=? WHERE id=?""",
            (now.isoformat(timespec="seconds"), reservation["id"]),
        )
        create_reminder(conn, reservation["id"], reservation["starts_at"])
        confirmed_reservation = dict(
            conn.execute(
                "SELECT * FROM reservations WHERE id=?",
                (reservation["id"],),
            ).fetchone()
        )
        return {"action": "reservation_created", "reservation": confirmed_reservation}, None
    return None, "找不到可處理的待確認事項。"


def expire_waitlist_offer(conn, reservation_id, now):
    conn.execute(
        """UPDATE reservations SET status='waitlist_expired', table_ids='[]',
           waitlist_offer_expires_at=NULL, updated_at=?
           WHERE id=? AND status='waitlist_offered'""",
        (now.isoformat(timespec="seconds"), reservation_id),
    )
    conn.execute(
        "DELETE FROM pending_actions WHERE reservation_id=?",
        (reservation_id,),
    )


def promote_waitlist(conn, table_sizes, now=None):
    now = now or current_time(conn)
    offers = []
    state = index(conn)
    keys = sorted(state.queues, key=lambda k: state.queues[k][0])
    for key in keys:
        _, table_size = key
        queue = state.queues[key]
        while queue:
            candidate = state.by_id[queue[0]]
            if table_size not in table_sizes and candidate["party_size"] <= 4:
                break
            if datetime.fromisoformat(candidate["starts_at"]) <= now:
                conn.execute(
                    """UPDATE reservations SET status='waitlist_expired', table_ids='[]',
                       updated_at=? WHERE id=?""",
                    (now.isoformat(timespec="seconds"), candidate["id"]),
                )
                queue.popleft()
                continue
            existing_action = conn.execute(
                "SELECT 1 FROM pending_actions WHERE line_user_id=?",
                (candidate["line_user_id"],),
            ).fetchone()
            if existing_action:
                break
            start = datetime.fromisoformat(candidate["starts_at"])
            end = datetime.fromisoformat(candidate["ends_at"])
            tables = allocate_tables(
                conn,
                start,
                end,
                candidate["party_size"],
                table_size=table_size,
            )
            if not tables:
                break
            queue.popleft()
            expires_at = min(start, now + timedelta(minutes=WAITLIST_CONFIRM_MINUTES))
            conn.execute(
                """UPDATE reservations SET status='waitlist_offered', table_ids=?,
                   waitlist_offer_expires_at=?, updated_at=? WHERE id=?""",
                (
                    json.dumps(tables, ensure_ascii=False),
                    expires_at.isoformat(timespec="seconds"),
                    now.isoformat(timespec="seconds"),
                    candidate["id"],
                ),
            )
            conn.execute(
                """INSERT INTO pending_actions
                   (line_user_id, action, reservation_id, expires_at, created_at)
                   VALUES (?, 'waitlist_confirmation', ?, ?, ?)""",
                (
                    candidate["line_user_id"],
                    candidate["id"],
                    expires_at.isoformat(timespec="seconds"),
                    now.isoformat(timespec="seconds"),
                ),
            )
            offers.append({
                "reservation_id": candidate["id"],
                "line_user_id": candidate["line_user_id"],
                "starts_at": candidate["starts_at"],
                "party_size": candidate["party_size"],
                "table_ids": tables,
                "expires_at": expires_at.isoformat(timespec="seconds"),
            })
    index(conn)
    return offers


def cancel_reservation(conn, reservation_id, line_user_id=None):
    now = current_time(conn)
    sql = "SELECT * FROM reservations WHERE id=?"
    params = [reservation_id]
    if line_user_id:
        sql += " AND line_user_id=?"
        params.append(line_user_id)
    reservation = conn.execute(sql, params).fetchone()
    if not reservation:
        return None, "找不到你的這筆訂位。", []
    if reservation["status"] in ("cancelled", "waitlist_expired"):
        return dict(reservation), "這筆訂位已取消或失效。", []
    released_sizes = {
        TABLES[table_id]
        for table_id in json.loads(reservation["table_ids"])
        if table_id in TABLES
    }
    if reservation["status"] == "waitlist":
        released_sizes.add(reservation["table_queue"])
    conn.execute(
        """UPDATE reservations SET status='cancelled', table_ids='[]',
           waitlist_offer_expires_at=NULL, updated_at=? WHERE id=?""",
        (now.isoformat(timespec="seconds"), reservation_id),
    )
    conn.execute("DELETE FROM pending_actions WHERE reservation_id=?", (reservation_id,))
    conn.execute(
        "UPDATE reminders SET status='cancelled', claim_until=NULL WHERE reservation_id=? AND status!='sent'",
        (reservation_id,),
    )
    offers = promote_waitlist(conn, released_sizes, now)
    return dict(reservation), "訂位已取消。", offers


def expire_waitlist_offers(conn, now=None):
    now = now or current_time(conn)
    expired_duplicate_actions = conn.execute(
        """SELECT id, intent_id FROM pending_actions
           WHERE action IN ('duplicate_confirmation','join_queue') AND expires_at<=?""",
        (now.isoformat(timespec="seconds"),),
    ).fetchall()
    for action in expired_duplicate_actions:
        conn.execute(
            "UPDATE reservation_intents SET status='expired' WHERE id=? AND status IN ('awaiting_duplicate','awaiting_waitlist')",
            (action["intent_id"],),
        )
        conn.execute("DELETE FROM pending_actions WHERE id=?", (action["id"],))
    missed = conn.execute(
        """SELECT id FROM reservations
           WHERE status='waitlist' AND starts_at<=?""",
        (now.isoformat(timespec="minutes"),),
    ).fetchall()
    for row in missed:
        conn.execute(
            "UPDATE reservations SET status='waitlist_expired', table_ids='[]', updated_at=? WHERE id=?",
            (now.isoformat(timespec="seconds"), row["id"]),
        )
    expired = conn.execute(
        """SELECT id, line_user_id, table_queue FROM reservations
           WHERE status='waitlist_offered' AND waitlist_offer_expires_at<=?
           ORDER BY waitlist_offer_expires_at, id""",
        (now.isoformat(timespec="seconds"),),
    ).fetchall()
    table_sizes = set()
    expired_ids = []
    for row in expired:
        expire_waitlist_offer(conn, row["id"], now)
        if row["table_queue"] in (2, 4):
            table_sizes.add(row["table_queue"])
        expired_ids.append(row["id"])
    return expired_ids, promote_waitlist(conn, [2,4], now)


def claim_due_reminders(conn, now=None):
    now = now or current_time(conn)
    lease_until = now + timedelta(minutes=2)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        """UPDATE reminders SET status='pending', claim_until=NULL
           WHERE status='sending' AND claim_until<=?""",
        (now.isoformat(timespec="seconds"),),
    )
    claims = []
    for rid in index(conn).due(now):
        reminder = conn.execute("""SELECT r.reservation_id,r.due_at,b.line_user_id,
            b.starts_at,b.party_size,b.status AS reservation_status
            FROM reminders r JOIN reservations b ON b.id=r.reservation_id
            WHERE r.reservation_id=? AND r.status='pending'""",(rid,)).fetchone()
        if not reminder:
            continue
        if reminder["reservation_status"] != "confirmed" or datetime.fromisoformat(reminder["starts_at"]) <= now:
            conn.execute(
                "UPDATE reminders SET status='cancelled', claim_until=NULL WHERE reservation_id=?",
                (reminder["reservation_id"],),
            )
            continue
        changed = conn.execute(
            """UPDATE reminders SET status='sending', claim_until=?, attempts=attempts+1
               WHERE reservation_id=? AND status='pending'""",
            (
                lease_until.isoformat(timespec="seconds"),
                reminder["reservation_id"],
            ),
        ).rowcount
        if changed:
            claims.append(dict(reminder))
    return claims


def finish_reminder(conn, reservation_id, sent, error=None, now=None):
    now = now or current_time(conn)
    if sent:
        conn.execute(
            """UPDATE reminders SET status='sent', claim_until=NULL, last_error=NULL, sent_at=?
               WHERE reservation_id=? AND status='sending'""",
            (now.isoformat(timespec="seconds"), reservation_id),
        )
    else:
        conn.execute(
            """UPDATE reminders SET status='pending', claim_until=NULL, last_error=?, due_at=?
               WHERE reservation_id=? AND status='sending'""",
            (
                (error or "LINE reminder push failed")[:500],
                (now + timedelta(minutes=5)).isoformat(timespec="minutes"),
                reservation_id,
            ),
        )


def set_simulated_time(conn, value):
    if value is None:
        conn.execute("DELETE FROM runtime_settings WHERE key='simulated_now'")
        return None
    try:
        simulated = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("模擬時間格式不正確。")
    if simulated.tzinfo is None:
        raise ValueError("模擬時間必須包含時區。")
    simulated = simulated.astimezone(TAIPEI)
    conn.execute(
        """INSERT INTO runtime_settings(key, value) VALUES ('simulated_now', ?)
           ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
        (simulated.isoformat(timespec="seconds"),),
    )
    return simulated
