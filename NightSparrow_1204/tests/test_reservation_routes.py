import base64
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

TEST_DB = os.path.join(tempfile.gettempdir(), "night-sparrow-reservations-tests.sqlite3")
os.environ.update({
    "DB_PATH": TEST_DB,
    "FLASK_SECRET_KEY": "test-session-secret",
    "LINE_CHANNEL_SECRET": "test-channel-secret",
    "LINE_CHANNEL_ACCESS_TOKEN": "test-access-token",
    "LINE_BASIC_ID": "@960lcwig",
    "ADMIN_PASSWORD": "test-admin-password",
    "SESSION_COOKIE_SECURE": "false",
    "SCHEDULER_ENABLED": "false",
})

import app as app_module
from reservation_service import local_now, set_simulated_time


class ReservationRouteTests(unittest.TestCase):
    def setUp(self):
        if os.path.exists(TEST_DB):
            os.remove(TEST_DB)
        app_module.app.config.update(TESTING=True)
        self.client = app_module.app.test_client()
        self.booking_date = (local_now().date() + timedelta(days=1)).isoformat()

    def webhook_payload(self, token, event_id="reservation-test-event", user_id="U-reservation-test"):
        payload = {
            "events": [{
                "webhookEventId": event_id,
                "replyToken": "reply-token",
                "type": "message",
                "source": {"type": "user", "userId": user_id},
                "message": {"type": "text", "text": token},
            }]
        }
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        signature = base64.b64encode(
            hmac.new(b"test-channel-secret", raw, hashlib.sha256).digest()
        ).decode("ascii")
        return raw, signature

    def test_booking_webhook_confirmation_status_and_admin_cancel(self):
        self.assertEqual(self.client.get("/reservation").status_code, 200)
        slots_response = self.client.get(
            f"/api/reservation-slots?date={self.booking_date}&party_size=2"
        )
        self.assertEqual(slots_response.status_code, 200)
        slot_times = [slot["time"] for slot in slots_response.get_json()["slots"]]
        self.assertIn("13:00", slot_times)
        self.assertIn("18:30", slot_times)
        self.assertNotIn("14:00", slot_times)
        self.assertNotIn("19:30", slot_times)

        intent_response = self.client.post("/api/reservation-intents", json={
            "name": "測試顧客",
            "phone": "0912345678",
            "line_name": "測試 LINE",
            "date": self.booking_date,
            "time": "11:30",
            "party_size": "2",
            "notes": "",
        })
        self.assertEqual(intent_response.status_code, 201)
        intent = intent_response.get_json()
        self.assertIn("oaMessage/%40960lcwig", intent["line_url"])
        qr_response = self.client.get(f"/api/reservation-qr/{intent['token']}")
        self.assertEqual(qr_response.status_code, 200)
        self.assertEqual(qr_response.mimetype, "image/svg+xml")
        self.assertIn(b"<svg", qr_response.data)
        self.assertEqual(
            self.client.get(f"/api/reservation-status/{intent['token']}").get_json()["status"],
            "awaiting_line",
        )

        raw, signature = self.webhook_payload(
            f"夜雀訂位確認:{intent['token']}",
        )
        with patch.object(app_module.requests, "post") as line_post:
            line_post.return_value.raise_for_status.return_value = None
            webhook_response = self.client.post(
                "/webhook",
                data=raw,
                headers={"Content-Type": "application/json", "X-Line-Signature": signature},
            )
            self.assertEqual(webhook_response.status_code, 200)
            self.assertEqual(line_post.call_args.args[0], "https://api.line.me/v2/bot/message/reply")

            status_response = self.client.get(f"/api/reservation-status/{intent['token']}")
            self.assertEqual(status_response.get_json()["status"], "confirmed")
            self.assertEqual(self.client.get("/api/reservations").status_code, 401)

            login_response = self.client.post(
                "/login",
                data={"password": "test-admin-password"},
                follow_redirects=True,
            )
            self.assertEqual(login_response.status_code, 200)
            self.assertEqual(self.client.get("/reservations").status_code, 200)
            self.assertEqual(self.client.get("/chat").status_code, 200)
            admin_rows = self.client.get("/api/reservations").get_json()
            self.assertEqual(len(admin_rows), 1)
            self.assertEqual(admin_rows[0]["customer_name"], "測試顧客")

            with self.client.session_transaction() as session:
                csrf = session["csrf"]
            booking_id = admin_rows[0]["id"]
            rejected_update = self.client.post(
                f"/api/reservations/{booking_id}/status",
                json={"status": "cancelled"},
            )
            self.assertEqual(rejected_update.status_code, 403)
            cancelled = self.client.post(
                f"/api/reservations/{booking_id}/status",
                json={"status": "cancelled"},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(cancelled.status_code, 200)
            self.assertTrue(cancelled.get_json()["notification_sent"])
            self.assertEqual(
                self.client.get(f"/api/reservation-status/{intent['token']}").get_json()["status"],
                "cancelled",
            )

    def test_closed_hours_are_rejected_by_server(self):
        response = self.client.post("/api/reservation-intents", json={
            "name": "測試顧客",
            "phone": "0912345678",
            "date": self.booking_date,
            "time": "14:00",
            "party_size": "2",
        })
        self.assertEqual(response.status_code, 400)

    def test_line_duplicate_confirmation_query_and_cancel(self):
        created = []
        for booking_time in ("11:30", "12:00"):
            response = self.client.post("/api/reservation-intents", json={
                "name": "測試顧客",
                "phone": "0912345678",
                "date": self.booking_date,
                "time": booking_time,
                "party_size": 2,
            })
            self.assertEqual(response.status_code, 201)
            created.append(response.get_json())

        with patch.object(app_module.requests, "post") as line_post:
            line_post.return_value.raise_for_status.return_value = None
            for index, intent in enumerate(created):
                raw, signature = self.webhook_payload(
                    f"夜雀訂位確認:{intent['token']}",
                    event_id=f"intent-{index}",
                )
                self.assertEqual(self.client.post(
                    "/webhook",
                    data=raw,
                    headers={"Content-Type": "application/json", "X-Line-Signature": signature},
                ).status_code, 200)
            duplicate_reply = line_post.call_args_list[-1].kwargs["json"]["messages"][0]["text"]
            self.assertIn("同一電話已有時間重疊", duplicate_reply)

            raw, signature = self.webhook_payload("確認", event_id="duplicate-confirm")
            self.assertEqual(self.client.post(
                "/webhook",
                data=raw,
                headers={"Content-Type": "application/json", "X-Line-Signature": signature},
            ).status_code, 200)
            confirmed_reply = line_post.call_args_list[-1].kwargs["json"]["messages"][0]["text"]
            self.assertIn("訂位成功", confirmed_reply)

            raw, signature = self.webhook_payload("查詢 0912345678", event_id="phone-query")
            self.assertEqual(self.client.post(
                "/webhook",
                data=raw,
                headers={"Content-Type": "application/json", "X-Line-Signature": signature},
            ).status_code, 200)
            query_reply = line_post.call_args_list[-1].kwargs["json"]["messages"][0]["text"]
            self.assertIn("NS-000001", query_reply)
            self.assertIn("NS-000002", query_reply)

            raw, signature = self.webhook_payload("取消 NS-000001", event_id="booking-cancel")
            self.assertEqual(self.client.post(
                "/webhook",
                data=raw,
                headers={"Content-Type": "application/json", "X-Line-Signature": signature},
            ).status_code, 200)
            cancel_reply = line_post.call_args_list[-1].kwargs["json"]["messages"][0]["text"]
            self.assertIn("已取消", cancel_reply)

    def test_webhook_event_is_processed_only_once(self):
        intent_response = self.client.post("/api/reservation-intents", json={
            "name": "測試顧客",
            "phone": "0912345678",
            "date": self.booking_date,
            "time": "11:30",
            "party_size": 2,
        })
        intent = intent_response.get_json()
        raw, signature = self.webhook_payload(
            f"夜雀訂位確認:{intent['token']}",
            event_id="retry-event",
        )
        with patch.object(app_module.requests, "post") as line_post:
            line_post.return_value.raise_for_status.return_value = None
            for _ in range(2):
                self.assertEqual(self.client.post(
                    "/webhook",
                    data=raw,
                    headers={"Content-Type": "application/json", "X-Line-Signature": signature},
                ).status_code, 200)
        self.assertEqual(line_post.call_count, 1)

    def test_time_simulation_is_protected_and_runs_due_jobs(self):
        self.client.post("/login", data={"password": "test-admin-password"})
        with self.client.session_transaction() as session:
            csrf = session["csrf"]
        with patch.object(app_module, "ENABLE_TIME_SIMULATION", False):
            disabled = self.client.post(
                "/api/simulation-time",
                json={"simulated_at": "2030-01-01T10:00:00+08:00"},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(disabled.status_code, 403)
        with patch.object(app_module, "ENABLE_TIME_SIMULATION", True):
            page = self.client.get("/reservations")
            self.assertIn(b'id="simulated-at"', page.data)
            self.assertIn(b'id="clear-simulation"', page.data)
            enabled = self.client.post(
                "/api/simulation-time",
                json={"simulated_at": "2030-01-01T10:00:00+08:00"},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(enabled.status_code, 200)
            self.assertEqual(enabled.get_json()["simulated"], "2030-01-01T10:00+08:00")

    def test_simulated_clock_sends_due_reminder_once(self):
        response = self.client.post("/api/reservation-intents", json={
            "name": "測試顧客",
            "phone": "0912345678",
            "date": self.booking_date,
            "time": "11:30",
            "party_size": 2,
        })
        intent = response.get_json()
        raw, signature = self.webhook_payload(
            f"夜雀訂位確認:{intent['token']}",
            event_id="reminder-booking",
        )
        with patch.object(app_module.requests, "post") as line_post:
            line_post.return_value.raise_for_status.return_value = None
            self.client.post(
                "/webhook",
                data=raw,
                headers={"Content-Type": "application/json", "X-Line-Signature": signature},
            )
            with app_module.db() as conn:
                booking = conn.execute("SELECT id, starts_at FROM reservations").fetchone()
                due_at = datetime.fromisoformat(booking["starts_at"]) - timedelta(minutes=60)
                set_simulated_time(conn, due_at.isoformat())
                conn.commit()
            line_post.reset_mock()
            result = app_module.run_scheduled_jobs()
            self.assertEqual(len(result["reminders"]), 1)
            self.assertTrue(result["reminders"][0]["sent"])
            self.assertEqual(line_post.call_count, 1)
            self.assertEqual(
                line_post.call_args.kwargs["json"]["messages"][0]["text"].splitlines()[0],
                "夜雀食堂用餐提醒：請依下方時間準時入座。",
            )
            self.assertEqual(app_module.run_scheduled_jobs()["reminders"], [])
        with app_module.db() as conn:
            reminder = conn.execute(
                "SELECT status FROM reminders WHERE reservation_id=?",
                (booking["id"],),
            ).fetchone()
        self.assertEqual(reminder["status"], "sent")


if __name__ == "__main__":
    unittest.main()
