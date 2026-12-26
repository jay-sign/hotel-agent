import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import unittest

from hotel_agent import HotelAgent, HotelApi, finished
from policy import choose_assignments, message_policy, room_cost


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

    def test_follow_booking_comment(self):
        guests = [("b1", {"room_type": "single", "comment": "Please put us on the third floor."})]
        self.assertEqual(choose_assignments(guests, [room(201), room(301)], False), [("b1", 301)])

    def test_multiple_message_topics_and_refund(self):
        topics, escalate, repair, reply = message_policy("The shower is broken. I slipped, and I want my money back.")
        self.assertEqual(set(topics), {"room_problem", "safety", "refund"})
        self.assertTrue(escalate)
        self.assertTrue(repair)
        self.assertIn("manager", reply)

    def test_routine_reply_does_not_escalate(self):
        self.assertEqual(message_policy("Our flight is delayed. We'll be arriving late.")[0:3],
                         (["late_arrival"], False, False))

    def test_finished_status_variants(self):
        self.assertTrue(finished({"day_finished": True}))
        self.assertTrue(finished({"status": "completed"}))
        self.assertFalse(finished({"status": "running", "done": False}))


class IntegrationTests(unittest.TestCase):
    def test_simulation_flow(self):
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

        with ThreadingHTTPServer(("127.0.0.1", 0), MockHotel) as server:
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                agent = HotelAgent(HotelApi("mock-key", f"http://127.0.0.1:{server.server_port}"))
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
                self.assertEqual(agent.cursor, 4)
            finally:
                server.shutdown()

        self.assertEqual([path for path, _ in applied], ["/reply", "/assign", "/repair", "/clean", "/clean"])
        replies = [body for path, body in applied if path == "/reply"]
        self.assertTrue(replies[0]["escalate"])
        self.assertIn(("/assign", {"booking_id": "new", "room": 101}), applied)
        self.assertIn(("/repair", {"room": 101}), applied)
        self.assertNotIn(("/clean", {"room": 201}), applied)


if __name__ == "__main__":
    unittest.main()
