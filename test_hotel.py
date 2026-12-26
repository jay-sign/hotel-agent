import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from hotel_agent import HotelAgent, HotelApi, finished, minutes
from policy import choose_assignments, enforce_no_refund_promise, message_policy, room_cost


def room(number, kind="single", clean=True, occupant=None):
    return {"room": number, "floor": number // 100, "type": kind,
            "occupied_by": occupant, "clean": clean, "cleaner_inside": False}


class PolicyTests(unittest.TestCase):
    def test_access_and_room_sizes_are_constraints(self):
        booking = {"room_type": "double", "step_free": True}
        self.assertIsNone(room_cost(booking, room(101), False))
        self.assertIsNone(room_cost(booking, room(203, "double"), False))
        self.assertIsNotNone(room_cost(booking, room(105, "family"), False))

    def test_assignment_preserves_access_and_uses_matching_size(self):
        guests = [("general", {"room_type": "single"}), ("access", {"room_type": "single", "step_free": True})]
        rooms = [room(101), room(201), room(205, "family")]
        self.assertEqual(dict(choose_assignments(guests, rooms, True)), {"access": 101, "general": 201})

    def test_preserves_scarce_family_rooms(self):
        # Single non-step_free must prefer floor 1 single over scarce family room when family is preserved.
        b = {"room_type": "single"}
        c_f1_single = room_cost(b, room(101, "single"), preserve_access=True, preserve_family=1)
        c_f2_family = room_cost(b, room(205, "family"), preserve_access=True, preserve_family=1)
        self.assertLess(c_f1_single, c_f2_family)

    def test_optimal_matching_beats_greedy_on_large_burst(self):
        guests = [
            ("f_any", {"room_type": "family"}),
            ("s_f1_a", {"room_type": "single", "step_free": True}),
            ("s_f1_b", {"room_type": "single", "step_free": True}),
            ("s_any_1", {"room_type": "single"}),
            ("s_any_2", {"room_type": "single"}),
            ("s_any_3", {"room_type": "single"}),
            ("d_any", {"room_type": "double"}),
        ]
        rooms = [room(101), room(102), room(105, "family"), room(201), room(202), room(203, "double"), room(205, "family")]
        assigned = dict(choose_assignments(guests, rooms, True))
        self.assertEqual(len(assigned), 7)

    def test_follow_booking_comment(self):
        guests = [("b1", {"room_type": "single", "comment": "Please put us on the third floor."})]
        self.assertEqual(choose_assignments(guests, [room(201), room(301)], False), [("b1", 301)])

    def test_negation_and_soft_low_floor_and_children(self):
        self.assertLess(
            room_cost({"room_type": "single", "comment": "Don't put me on the ground floor."}, room(301), False),
            room_cost({"room_type": "single", "comment": "Don't put me on the ground floor."}, room(101), False),
        )
        self.assertIsNotNone(room_cost({"room_type": "single", "comment": "I need a low floor."}, room(201), False))
        self.assertLess(
            room_cost({"room_type": "single", "children": 2}, room(205, "family"), False),
            room_cost({"room_type": "single", "children": 2}, room(201, "single"), False),
        )

    def test_multiple_message_topics_and_refund(self):
        topics, escalate, repair, reply = message_policy("The shower is broken. I slipped and fell, and I want my money back.")
        self.assertEqual(set(topics), {"room_problem", "safety", "refund"})
        self.assertTrue(escalate)
        self.assertTrue(repair)
        self.assertIn("manager", reply)

    def test_slippers_and_negations_do_not_escalate(self):
        for msg in [
            "Can I get an extra pair of slippers?",
            "No refund needed, just asking about breakfast.",
            "Please don't put us near the fire exit.",
            "Is this a smoke-free floor?",
            "I heard it might flood outside tonight, do you have umbrellas?",
        ]:
            topics, escalate, repair, _ = message_policy(msg)
            self.assertFalse(escalate, f"False escalation for {msg!r}: topics={topics}")
            self.assertFalse(repair, f"False repair for {msg!r}: topics={topics}")

    def test_no_refund_promise_guard(self):
        safe = enforce_no_refund_promise("Sure, we will refund your stay tomorrow!")
        self.assertNotIn("will refund", safe.lower())
        self.assertIn("manager", safe.lower())

    def test_routine_reply_does_not_escalate(self):
        self.assertEqual(message_policy("Our flight is delayed. We'll be arriving late.")[0:3],
                         (["late_arrival"], False, False))

    def test_finished_status_variants(self):
        self.assertTrue(finished({"day_finished": True}))
        self.assertTrue(finished({"status": "completed"}))
        self.assertFalse(finished({"status": "running", "done": False}))

    def test_minutes_handles_12h_ampm(self):
        self.assertEqual(minutes("6:05pm"), 18 * 60 + 5)
        self.assertEqual(minutes("7:25PM"), 19 * 60 + 25)
        self.assertEqual(minutes("12:30am"), 30)
        self.assertEqual(minutes("12:00pm"), 12 * 60)
        self.assertEqual(minutes("09:45"), 9 * 60 + 45)


class IntegrationTests(unittest.TestCase):
    def test_hold_blocks_cleaning_and_repairs_block_allocation(self):
        posted = []
        api = type("A", (), {"hotel_time": "10:00", "post": lambda self, e, p: posted.append((e, p)) or {}})()
        agent = HotelAgent(api)
        agent.clock()
        agent.rooms = {201: room(201), 203: room(203, "double"), 301: room(301, clean=False)}
        agent.repairs = {201: (590, True)}
        agent.dirty_since = {301: 590}
        agent.bookings = {"G1": {"booking_id": "G1", "room_type": "single"}}
        agent.waiting = {"G1": 600}
        agent.command("hold-floor 3")
        agent.allocate()
        agent.schedule_cleaning()
        self.assertEqual(agent.staying.get("G1"), 203)
        self.assertNotIn(("/clean", {"room": 301}), posted)

    def test_simulation_flow_and_checkpoint_restart(self):
        inventory = [room(101), room(102, clean=False), room(201, clean=False, occupant="old"), room(202, clean=False)]
        applied = []
        events = [
            {"event_id": 1, "type": "booking.created", "occurred_at": "06:00",
             "data": {"booking": {"booking_id": "new", "room_type": "single", "step_free": True}}},
            {"event_id": 2, "type": "guest.arrived", "occurred_at": "06:01", "data": {"booking_id": "new"}},
            {"event_id": 3, "type": "message.received", "occurred_at": "06:01",
             "data": {"booking_id": "new", "message_id": 24, "text": "The shower is broken. May I get a refund?"}},
            {"event_id": 4, "type": "notice", "occurred_at": "06:01", "data": {"text": "Leave room 202 unused before 09:00."}},
        ]

        class MockHotel(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def respond(self, payload, status=200):
                raw = json.dumps({"hotel_time": "06:01", **payload}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.headers.get("Authorization") != "Bearer mock-key":
                    self.respond({}, 401)
                    return
                if self.path == "/status":
                    self.respond({"finished": False})
                elif self.path == "/bookings":
                    self.respond({"bookings": []})
                elif self.path == "/rooms":
                    self.respond({"rooms": inventory})
                elif self.path == "/events?after=0":
                    self.respond({"events": events, "next": 4})
                elif self.path == "/events?after=4":
                    self.respond({"events": [], "next": 4})
                else:
                    self.respond({}, 404)

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                applied.append((self.path, request))
                self.respond({"ok": True})

        with TemporaryDirectory() as tmpdir, ThreadingHTTPServer(("127.0.0.1", 0), MockHotel) as server:
            ckpt = Path(tmpdir) / ".hotel_state.json"
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                agent = HotelAgent(HotelApi("mock-key", f"http://127.0.0.1:{server.server_port}"), checkpoint_path=ckpt)
                agent.refresh_status()
                agent.refresh_bookings()
                with self.assertLogs("hotel", level="WARNING") as logs:
                    agent.poll_events()
                self.assertIn("Leave room 202 unused", logs.output[0])
                agent.command("hold 202")
                agent.refresh_rooms()
                agent.reply()
                agent.allocate()
                agent.reply()
                agent.schedule_repairs()
                agent.schedule_cleaning()
                agent.poll_events()
                agent.save_checkpoint(force=True)
                self.assertEqual(agent.cursor, 4)

                # Restart mid-day: must NOT re-POST /reply for message 24!
                agent2 = HotelAgent(HotelApi("mock-key", f"http://127.0.0.1:{server.server_port}"), checkpoint_path=ckpt)
                self.assertTrue(agent2.load_checkpoint())
                agent2.poll_events()
                agent2.reply()
            finally:
                server.shutdown()

        # Room 202 is held so cleaning must NOT enter 202 (only 102 is cleaned!).
        self.assertEqual([path for path, _ in applied], ["/reply", "/assign", "/repair", "/clean"])
        replies = [body for path, body in applied if path == "/reply"]
        self.assertEqual(len(replies), 1)
        self.assertTrue(replies[0]["escalate"])
        self.assertIn(("/assign", {"booking_id": "new", "room": 101}), applied)
        self.assertIn(("/repair", {"room": 101}), applied)
        self.assertIn(("/clean", {"room": 102}), applied)
        self.assertNotIn(("/clean", {"room": 201}), applied)
        self.assertNotIn(("/clean", {"room": 202}), applied)

    def test_paginated_bookings_waiting_checkpoint_and_reply_503_retry(self):
        reply_calls = []

        class PagedMock(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def respond(self, payload, status=200):
                raw = json.dumps({"hotel_time": "12:00", **payload}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path == "/bookings":
                    self.respond({"page": 1, "pages": 2, "bookings": [{"booking_id": "P1", "room_type": "single"}]})
                elif self.path == "/bookings?page=2":
                    self.respond({"page": 2, "pages": 2, "bookings": [{"booking_id": "P2", "room_type": "double"}]})
                elif self.path.startswith("/events"):
                    self.respond({"events": [
                        {"event_id": "E1", "type": "guest.arrived", "occurred_at": "11:55", "data": {"booking_id": "P2"}},
                        {"event_id": "E2", "type": "message.received", "occurred_at": "11:56",
                         "data": {"message_id": "M1", "booking_id": "P2", "text": "What time is breakfast?"}},
                    ], "next": 2})
                elif self.path == "/rooms":
                    self.respond({"rooms": [room(203, "double")]})
                else:
                    self.respond({}, 410)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/reply":
                    reply_calls.append(body["message_id"])
                    if len(reply_calls) == 1:
                        self.respond({"error": "temporary outage"}, 503)
                        return
                self.respond({"ok": True})

        with TemporaryDirectory() as tmpdir, ThreadingHTTPServer(("127.0.0.1", 0), PagedMock) as srv:
            ckpt = Path(tmpdir) / ".hotel_state.json"
            Thread(target=srv.serve_forever, daemon=True).start()
            try:
                api = HotelApi("k", f"http://127.0.0.1:{srv.server_port}")
                a1 = HotelAgent(api, checkpoint_path=ckpt)
                a1.refresh_bookings()
                self.assertIn("P1", a1.bookings)
                self.assertIn("P2", a1.bookings)
                a1.poll_events()
                # First /reply hits 503 -> must schedule retry, not permanently abandon.
                a1.reply()
                self.assertNotIn("M1", a1.replied)
                self.assertNotIn("M1", a1.uncertain_replies)
                a1.cooldown.clear()
                a1.reply()
                self.assertIn("M1", a1.replied)
                self.assertEqual(reply_calls, ["M1", "M1"])
                # Save checkpoint while P2 is waiting -> restart must restore waiting P2!
                a1.save_checkpoint(force=True)
                a2 = HotelAgent(api, checkpoint_path=ckpt)
                self.assertTrue(a2.load_checkpoint())
                self.assertIn("P2", a2.waiting)
                # HTTP 410 marks day finished cleanly instead of crashing.
                a2.read("status", a2.refresh_status)
                self.assertTrue(a2.last_status.get("finished"))
            finally:
                srv.shutdown()


if __name__ == "__main__":
    unittest.main()
