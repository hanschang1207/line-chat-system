import json
import sqlite3
import unittest
from datetime import datetime, time, timedelta

from reservation_service import (
    TABLES,
    TAIPEI,
    allocate_tables,
    available_tables,
    cancel_reservation,
    claim_due_reminders,
    create_intent,
    current_time,
    expire_waitlist_offers,
    finish_pending_action,
    local_now,
    lookup_reservations,
    parse_slot,
    promotion_applies,
    reservation_schema,
    reservation_status,
    set_simulated_time,
    submit_line_intent,
)


class ReservationServiceTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        reservation_schema(self.conn)
        self.booking_day = (local_now().date() + timedelta(days=1)).isoformat()
        self.phone_counter = 0

    def tearDown(self):
        self.conn.close()

    def make_booking(self, party_size, booking_time="11:30", phone=None):
        self.phone_counter += 1
        phone = phone or f"0912345{self.phone_counter:03d}"
        token, _, _ = create_intent(self.conn, {
            "name": "測試顧客",
            "phone": phone,
            "line_name": "測試 LINE",
            "date": self.booking_day,
            "time": booking_time,
            "party_size": str(party_size),
            "notes": "",
        })
        booking, error = submit_line_intent(self.conn, token, "U-test")
        self.conn.commit()
        self.assertIsNone(error)
        if booking.get("action") == "join_queue":
            result,error = finish_pending_action(self.conn,"U-test",True,join=True)
            self.assertIsNone(error)
            booking = result["reservation"]
            self.conn.commit()
        return token, booking

    def test_operating_windows_and_final_slots(self):
        start, end, _ = parse_slot(self.booking_day, "13:00", "2")
        self.assertEqual((end - start).total_seconds(), 90 * 60)
        self.assertEqual(parse_slot(self.booking_day, "18:30", "2")[0].strftime("%H:%M"), "18:30")
        for invalid_time in ("13:30", "19:00", "14:00", "19:30", "12:15"):
            with self.subTest(time=invalid_time), self.assertRaises(ValueError):
                parse_slot(self.booking_day, invalid_time, "2")

    def test_promotion_uses_exact_half_hour_boundary(self):
        self.assertTrue(promotion_applies(parse_slot(self.booking_day, "18:00", "1")[0]))
        self.assertTrue(promotion_applies(parse_slot(self.booking_day, "18:30", "1")[0]))
        closing_time = datetime.combine(
            local_now().date() + timedelta(days=1),
            time(19, 30),
            tzinfo=TAIPEI,
        )
        self.assertFalse(promotion_applies(closing_time))

    def test_auto_allocation_uses_minimum_tables_and_prevents_overbooking(self):
        _, first = self.make_booking(6)
        first_tables = json.loads(first["table_ids"])
        self.assertEqual(len(first_tables), 2)
        self.assertEqual(sum(TABLES[table_id] for table_id in first_tables), 6)

        self.make_booking(4)
        start, end, _ = parse_slot(self.booking_day, "11:30", "1")
        self.assertEqual(len(available_tables(self.conn, start, end)), 9)
        self.assertEqual(len(allocate_tables(self.conn, start, end, 1)), 1)

    def test_inventory_and_waitlist_at_full_capacity(self):
        for _ in range(6):
            _, booking = self.make_booking(4)
            self.assertEqual(booking["status"], "confirmed")
        for _ in range(6):
            _, booking = self.make_booking(2)
            self.assertEqual(booking["status"], "confirmed")
        token, waitlisted = self.make_booking(1)
        self.assertEqual(waitlisted["status"], "waitlist")
        self.assertEqual(json.loads(waitlisted["table_ids"]), [])
        self.assertEqual(reservation_status(self.conn, token)["status"], "waitlist")

    def test_line_confirmation_is_idempotent(self):
        token, first = self.make_booking(2)
        duplicate, error = submit_line_intent(self.conn, token, "U-test")
        self.assertIsNone(error)
        self.assertEqual(duplicate["id"], first["id"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 1)

    def test_invalid_contact_types_return_validation_errors(self):
        with self.assertRaises(ValueError):
            create_intent(self.conn, {
                "name": ["not", "text"],
                "phone": "0912345678",
                "date": self.booking_day,
                "time": "11:30",
                "party_size": 2,
            })

    def test_waitlist_is_fifo_and_offer_expiry_promotes_next_guest(self):
        confirmed = [self.make_booking(4)[1] for _ in range(6)]
        first_waitlist = self.make_booking(4)[1]
        second_waitlist = self.make_booking(4)[1]
        _, _, offers = cancel_reservation(self.conn, confirmed[0]["id"])
        self.assertEqual([offer["reservation_id"] for offer in offers], [first_waitlist["id"]])
        first_status = self.conn.execute(
            "SELECT status FROM reservations WHERE id=?", (first_waitlist["id"],)
        ).fetchone()["status"]
        self.assertEqual(first_status, "waitlist_offered")
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM reservations WHERE id=?", (second_waitlist["id"],)
            ).fetchone()["status"],
            "waitlist",
        )

        simulated = current_time(self.conn) + timedelta(minutes=11)
        set_simulated_time(self.conn, simulated.isoformat())
        self.conn.commit()
        _, next_offers = expire_waitlist_offers(self.conn, current_time(self.conn))
        self.assertEqual([offer["reservation_id"] for offer in next_offers], [second_waitlist["id"]])
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM reservations WHERE id=?", (first_waitlist["id"],)
            ).fetchone()["status"],
            "waitlist_expired",
        )

    def test_waitlist_confirmation_claims_reserved_tables_and_adds_reminder(self):
        confirmed = [self.make_booking(4)[1] for _ in range(6)]
        waitlisted = self.make_booking(4)[1]
        _, _, offers = cancel_reservation(self.conn, confirmed[0]["id"])
        self.assertEqual(len(offers), 1)
        result, error = finish_pending_action(self.conn, "U-test", confirmed=True)
        self.assertIsNone(error)
        self.assertEqual(result["reservation"]["status"], "confirmed")
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM reminders WHERE reservation_id=?", (waitlisted["id"],)
            ).fetchone()["status"],
            "pending",
        )

    def test_duplicate_confirmation_and_hash_lookups_are_scoped(self):
        _, first = self.make_booking(2, phone="0912345678")
        token, _, _ = create_intent(self.conn, {
            "name": "同一顧客",
            "phone": "0912-345-678",
            "date": self.booking_day,
            "time": "12:00",
            "party_size": 2,
        })
        duplicate, error = submit_line_intent(self.conn, token, "U-test")
        self.assertIsNone(error)
        self.assertEqual(duplicate["action"], "duplicate_confirmation")
        result, error = finish_pending_action(self.conn, "U-test", confirmed=True)
        self.assertIsNone(error)
        second = result["reservation"]
        self.assertEqual(second["status"], "confirmed")

        self.assertEqual(lookup_reservations(self.conn, "ns-1", "U-test")[0]["id"], first["id"])
        self.assertEqual(
            [row["id"] for row in lookup_reservations(self.conn, "0912345678", "U-test")],
            [first["id"], second["id"]],
        )
        self.assertEqual(lookup_reservations(self.conn, "0912345678", "U-other"), [])

    def test_duplicate_confirmation_expires_after_ten_minutes(self):
        self.make_booking(2, phone="0912345678")
        token, _, _ = create_intent(self.conn, {
            "name": "同一顧客",
            "phone": "0912-345-678",
            "date": self.booking_day,
            "time": "12:00",
            "party_size": 2,
        })
        pending, error = submit_line_intent(self.conn, token, "U-test")
        self.assertIsNone(error)
        set_simulated_time(
            self.conn,
            (current_time(self.conn) + timedelta(minutes=11)).isoformat(),
        )
        self.conn.commit()
        result, error = finish_pending_action(self.conn, "U-test", confirmed=True)
        self.assertIsNone(result)
        self.assertIn("期限已過", error)
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM reservation_intents WHERE id=?",
                (pending["intent_id"],),
            ).fetchone()["status"],
            "expired",
        )

    def test_cancel_invalidates_reminder_before_claim(self):
        _, booking = self.make_booking(2)
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM reminders WHERE reservation_id=?", (booking["id"],)
            ).fetchone()["status"],
            "pending",
        )
        due_at = datetime.fromisoformat(booking["starts_at"]) - timedelta(minutes=60)
        set_simulated_time(self.conn, due_at.isoformat())
        self.conn.commit()
        cancel_reservation(self.conn, booking["id"])
        self.conn.commit()
        self.assertEqual(claim_due_reminders(self.conn, current_time(self.conn)), [])
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM reminders WHERE reservation_id=?", (booking["id"],)
            ).fetchone()["status"],
            "cancelled",
        )



    def test_distinct_slot_queues_and_restart(self):
        from reservation_structures import invalidate,index
        for _ in range(6):
            self.make_booking(2,"11:30")
        a = self.make_booking(2,"11:30")[1]
        evening = [self.make_booking(2,"18:00")[1] for _ in range(6)]
        b = self.make_booking(2,"18:00")[1]
        c = self.make_booking(2,"18:00")[1]
        self.assertEqual([a["rank"],b["rank"],c["rank"]],[1,1,2])
        invalidate()
        self.assertEqual(index(self.conn).rank(c),2)
        offers = cancel_reservation(self.conn,evening[2]["id"])[2]
        self.assertEqual([o["reservation_id"] for o in offers],[b["id"]])
        self.assertEqual(index(self.conn).rank(c),1)
        self.assertEqual(index(self.conn).rank(a),1)

    def test_overlap_boundary_and_decline(self):
        phone="0900-000-001"
        self.make_booking(2,"11:30",phone)
        duplicate=self.make_booking(2,"12:30",phone)[1]
        self.assertEqual(duplicate["action"],"duplicate_confirmation")
        finish_pending_action(self.conn,"U-test",False)
        self.assertEqual(self.make_booking(2,"13:00",phone)[1]["status"],"confirmed")
        self.assertEqual(len(lookup_reservations(self.conn,phone)),2)

    def test_queue_consent(self):
        for _ in range(6):
            self.make_booking(2)
        token,_,_=create_intent(self.conn,dict(name="測試08",phone="0900-000-008",
            date=self.booking_day,time="11:30",party_size=2))
        action,_=submit_line_intent(self.conn,token,"U-test")
        self.assertEqual(action["action"],"join_queue")
        self.assertEqual(reservation_status(self.conn,token)["status"],"awaiting_waitlist")
        self.assertFalse(lookup_reservations(self.conn,"0900000008"))
        finish_pending_action(self.conn,"U-test",False)
        self.assertEqual(reservation_status(self.conn,token)["status"],"declined")

    def test_heap_across_restart(self):
        from reservation_structures import invalidate
        late=self.make_booking(3,"18:30")[1]
        early=self.make_booking(3,"18:00")[1]
        invalidate()
        claims=claim_due_reminders(self.conn,datetime.fromisoformat(late["starts_at"])-timedelta(minutes=60))
        self.assertEqual([r["reservation_id"] for r in claims],[early["id"],late["id"]])


if __name__ == "__main__":
    unittest.main()
