import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from hotel_agent import ApiError, HotelAgent, HotelApi, finished, format_notice_suggestions, minutes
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

    def test_last_floor1_room_protected_even_for_low_floor_guest(self):
        # Exact Practice Day #3 bug: B4059 (single, avoid [3,4], low floor) must pick 204 (double)
        # instead of stealing the LAST floor-1 room (102) needed by upcoming step_free B4062!
        b4059 = {
            "room_type": "single",
            "comment": "I am scared of heights, nothing above the second floor please.",
            "_ai_preferences": {"avoid_floors": [3, 4], "lower_floor": True},
        }
        chosen = dict(choose_assignments(
            [("B4059", b4059)],
            [room(102, "single"), room(204, "double")],
            preserve_access=True, preserve_family=0, preserve_double=1, step_free_needed=1,
        ))
        self.assertEqual(chosen["B4059"], 204)

    def test_prep_rooms_retries_after_503_assign(self):
        attempts = {"B1": 0}
        rooms_state = {105: room(105, "family", clean=True, occupant="B1"), 305: room(305, "family", clean=True)}

        class FlakyApi:
            hotel_time = "15:00"
            def get(self, ep):
                return {"rooms": [dict(r) for r in rooms_state.values()]}
            def post(self, ep, payload):
                if ep == "/assign":
                    attempts[payload["booking_id"]] += 1
                    if attempts[payload["booking_id"]] == 1:
                        raise ApiError(503)
                    rooms_state[105]["occupied_by"] = None
                    rooms_state[105]["clean"] = False
                    rooms_state[payload["room"]]["occupied_by"] = payload["booking_id"]
                return {"ok": True}

        agent = HotelAgent(FlakyApi())
        agent.clock()
        agent.bookings = {"B1": {"booking_id": "B1", "room_type": "family"}}
        agent.command("prep-rooms 105 --until 18:05")
        self.assertIn(105, agent.pending_evacuate_rooms)
        agent.cooldown.clear()
        agent.retry_pending_evacuations()
        self.assertNotIn(105, agent.pending_evacuate_rooms)
        self.assertEqual(rooms_state[305]["occupied_by"], "B1")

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

    def test_tightened_question_topic(self):
        t1, e1, r1, _ = message_policy("The shower head snapped off and water is leaking everywhere. Can someone fix it?")
        self.assertEqual(t1, ["room_problem"])
        self.assertFalse(e1)
        self.assertTrue(r1)
        t2, e2, _, _ = message_policy("My flight is delayed, arriving around 11pm. Will someone be there?")
        self.assertEqual(set(t2), {"late_arrival", "question"})
        self.assertFalse(e2)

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

    def test_clause_mixed_resolved_and_flood_and_early_checkin_and_bounds(self):
        # Resolved clause must NOT suppress an active complaint in the next clause.
        t, esc, rep, _ = message_policy("The sink is already fixed, thank you! Also, my AC is broken now.")
        self.assertIn("room_problem", t)
        self.assertTrue(rep)
        self.assertFalse(esc)
        # Flooding onto a power strip needs BOTH safety escalation and repair dispatch.
        t2, esc2, rep2, _ = message_policy("The hallway toilet flooded the whole carpet and reached the power strip!")
        self.assertTrue({"safety", "room_problem"} <= set(t2))
        self.assertTrue(esc2)
        self.assertTrue(rep2)
        # Reversed early check-in phrasing.
        t3, esc3, rep3, _ = message_policy("Any chance we can get into the room a couple of hours before check-in?")
        self.assertIn("early_checkin", t3)
        self.assertFalse(esc3)
        self.assertFalse(rep3)
        # Extended anti-promise guard.
        for bad in [
            "We're happy to refund your stay.",
            "You'll get a full refund shortly.",
            "Your refund has been processed.",
        ]:
            safe = enforce_no_refund_promise(bad)
            self.assertIn("manager", safe.lower())
            self.assertNotIn("processed", safe.lower())
        # Keep-below / keep-above bounds and multi-floor list.
        from policy import preference_details
        d_below = preference_details({"room_type": "single", "comment": "Please keep me below floor 3."})
        self.assertEqual(d_below["avoid_floors"], {3, 4})
        d_above = preference_details({"room_type": "single", "comment": "Please put us above floor 2."})
        self.assertEqual(d_above["avoid_floors"], {1, 2})
        d_list = preference_details({"room_type": "single", "comment": "Floors 1, 2, or 3 work for us."})
        self.assertEqual(d_list["floors"], {1, 2, 3})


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

    def test_prep_rooms_priority_clean_timed_hold_and_notice_suggestions(self):
        posted = []
        rooms_state = {
            202: room(202, "single", clean=True, occupant="G1"),
            305: room(305, "family", clean=True, occupant="G2"),
            301: room(301, "single", clean=True),
            405: room(405, "family", clean=True),
            201: room(201, "single", clean=False),
        }

        class FakeApi:
            hotel_time = "15:00"
            def get(self, ep):
                return {"rooms": [dict(r) for r in rooms_state.values()]}
            def post(self, ep, payload):
                posted.append((ep, payload))
                if ep == "/assign":
                    bid = payload["booking_id"]
                    new_r = payload["room"]
                    for r in rooms_state.values():
                        if r["occupied_by"] == bid:
                            r["occupied_by"] = None
                            r["clean"] = False
                    rooms_state[new_r]["occupied_by"] = bid
                elif ep == "/clean":
                    rooms_state[payload["room"]]["cleaner_inside"] = True
                return {"ok": True}

        agent = HotelAgent(FakeApi())
        agent.clock()
        agent.bookings = {
            "G1": {"booking_id": "G1", "room_type": "single"},
            "G2": {"booking_id": "G2", "room_type": "family"},
        }
        agent.dirty_since = {201: 600}
        agent.command("prep-rooms 202 305 --until 17:42")
        self.assertIn(202, agent.hold_rooms)
        self.assertIn(305, agent.hold_rooms)
        # Both occupants moved AND both held rooms immediately priority-cleaned ahead of 201!
        clean_rooms = [p["room"] for ep, p in posted if ep == "/clean"]
        self.assertEqual(clean_rooms, [202, 305])
        assigns = {p["booking_id"]: p["room"] for ep, p in posted if ep == "/assign"}
        self.assertEqual(assigns, {"G1": 301, "G2": 405})
        # Timed hold auto-releases at 17:42.
        agent.now = 17 * 60 + 42
        agent.check_timed_holds()
        self.assertNotIn(202, agent.hold_rooms)
        self.assertNotIn(305, agent.hold_rooms)
        # Notice suggestion produces exact one-line prep-rooms command with calculated --until.
        suggestions = format_notice_suggestions({
            "action_types": ["prep_rooms"],
            "affected_rooms": [202, 305],
            "deadline": "16:42",
            "duration_minutes": 60,
            "requires_clean": True,
        })
        self.assertEqual(suggestions, ["prep-rooms 202 305 --until 17:42"])

    def test_hold_assign_floor_and_waiting_for_day_and_partial_page_retry(self):
        calls = []

        class PartialPageApi:
            hotel_time = "09:00"
            def __init__(self):
                self.fail_p2_once = True
                self.status_409 = True
            def get(self, ep):
                calls.append(ep)
                if ep == "/status" and self.status_409:
                    raise ApiError(409)
                if ep == "/bookings":
                    return {"page": 1, "pages": 2, "bookings": [{"booking_id": "A", "room_type": "single"}]}
                if ep == "/bookings?page=2":
                    if self.fail_p2_once:
                        self.fail_p2_once = False
                        raise ApiError(503)
                    return {"page": 2, "pages": 2, "bookings": [{"booking_id": "B", "room_type": "double"}]}
                return {}
            def post(self, ep, payload):
                calls.append((ep, payload))
                return {"ok": True}

        api = PartialPageApi()
        agent = HotelAgent(api)
        agent.read("status", agent.refresh_status)
        self.assertTrue(agent.waiting_for_day)
        api.status_409 = False
        agent.read("status", agent.refresh_status)
        self.assertFalse(agent.waiting_for_day)
        # Page 2 fails once; retry must NOT re-fetch page 1!
        with self.assertRaises(ApiError):
            agent.refresh_bookings()
        agent.refresh_bookings()
        self.assertEqual(calls.count("/bookings"), 1)
        self.assertEqual(calls.count("/bookings?page=2"), 2)
        self.assertIn("B", agent.bookings)
        # hold-assign-floor blocks arrivals but NOT cleaning!
        agent.rooms = {301: room(301, "single", clean=False), 302: room(302, "single", clean=True)}
        agent.dirty_since = {301: 400}
        agent.bookings["W"] = {"booking_id": "W", "room_type": "single"}
        agent.waiting = {"W": 540}
        agent.command("hold-assign-floor 3")
        agent.allocate()
        agent.schedule_cleaning()
        self.assertNotIn("W", agent.staying)
        self.assertIn(("/clean", {"room": 301}), calls)

    def test_evacuate_floor_timed_release_and_booking_changed_from_to_and_429_reply(self):
        rooms_state = {
            301: room(301, "single", clean=True, occupant="G1"),
            304: room(304, "double", clean=True, occupant="G2"),
            201: room(201, "single", clean=True),
            203: room(203, "double", clean=True),
        }
        reply_statuses = [503, 429, 200]
        reply_attempts = []

        class EdgeApi:
            hotel_time = "13:00"
            def get(self, ep):
                return {"rooms": [dict(r) for r in rooms_state.values()]}
            def post(self, ep, payload):
                if ep == "/assign":
                    bid, nr = payload["booking_id"], payload["room"]
                    for r in rooms_state.values():
                        if r["occupied_by"] == bid:
                            r["occupied_by"] = None
                            r["clean"] = False
                    rooms_state[nr]["occupied_by"] = bid
                elif ep == "/reply":
                    reply_attempts.append(payload["message_id"])
                    code = reply_statuses.pop(0)
                    if code != 200:
                        raise ApiError(code)
                return {"ok": True}

        agent = HotelAgent(EdgeApi())
        agent.clock()
        agent.bookings = {
            "G1": {"booking_id": "G1", "room_type": "single"},
            "G2": {"booking_id": "G2", "room_type": "double"},
        }
        agent.command("evacuate-floor 3 --clean --until 18:00")
        self.assertIn(3, agent.hold_floors)
        self.assertNotIn(301, agent.hold_rooms)
        self.assertNotIn(304, agent.hold_rooms)
        agent.now = 18 * 60
        agent.check_timed_holds()
        self.assertNotIn(3, agent.hold_floors)
        self.assertFalse(agent._room_assign_blocked(301, 3))
        self.assertFalse(agent._room_assign_blocked(304, 3))

        # booking.changed with {"from": ..., "to": ...} field diffs.
        agent.event({
            "event_id": "BC1",
            "type": "booking.changed",
            "occurred_at": "18:05",
            "data": {"booking_id": "G1", "changes": {"room_type": {"from": "single", "to": "double"}, "step_free": {"from": False, "to": True}}},
        })
        self.assertEqual(agent.bookings["G1"]["room_type"], "double")
        self.assertTrue(agent.bookings["G1"]["step_free"])

        # 503 then 429 on /reply must NOT falsely mark message as replied!
        agent.event({
            "event_id": "MR1",
            "type": "message.received",
            "occurred_at": "18:06",
            "data": {"message_id": "M99", "booking_id": "G1", "text": "What time is checkout?"},
        })
        agent.reply()
        self.assertNotIn("M99", agent.replied)
        agent.cooldown.clear()
        agent.reply()  # hits 429
        self.assertNotIn("M99", agent.replied)
        agent.cooldown.clear()
        agent.reply()  # hits 200
        self.assertIn("M99", agent.replied)
        self.assertEqual(reply_attempts, ["M99", "M99", "M99"])

    def test_repair_503_retries_and_409_closes_cleanly(self):
        statuses = [503, 200, 503, 409]
        calls = []

        class RepairApi:
            hotel_time = "10:00"
            def post(self, ep, payload):
                calls.append(payload["room"])
                code = statuses.pop(0)
                if code != 200:
                    raise ApiError(code)
                return {"ok": True}

        agent = HotelAgent(RepairApi())
        agent.clock()
        agent.rooms = {205: room(205, "family"), 303: room(303, "double")}
        # Case 1: 503 did NOT start repair -> retry succeeds with 200.
        agent.repairs = {205: (600, True)}
        agent.schedule_repairs()
        self.assertIn(205, agent.repairs)
        self.assertIsNone(agent.repair_active)
        agent.cooldown.clear()
        agent.schedule_repairs()
        self.assertNotIn(205, agent.repairs)
        self.assertEqual(agent.repair_active[0], 205)
        # Case 2: 503 DID start repair -> retry gets 409 and marks repair active cleanly.
        agent.event({"event_id": "RF1", "type": "repair.finished", "occurred_at": "10:45", "data": {"room": 205}})
        agent.repairs = {303: (645, False)}
        agent.schedule_repairs()
        self.assertIn(303, agent.repairs)
        agent.cooldown.clear()
        agent.schedule_repairs()
        self.assertNotIn(303, agent.repairs)
        self.assertEqual(agent.repair_active[0], 303)
        self.assertEqual(calls, [205, 205, 303, 303])

    def test_clean_503_verifies_via_rooms_and_timed_crisis_controls(self):
        rm_state = {202: room(202, "single", clean=False), 203: room(203, "double", clean=False)}
        clean_posts = []
        fail_once = [True]

        class CleanApi:
            hotel_time = "12:00"
            def get(self, ep):
                return {"rooms": [dict(r) for r in rm_state.values()]}
            def post(self, ep, payload):
                clean_posts.append(payload["room"])
                if fail_once[0]:
                    fail_once[0] = False
                    raise ApiError(503)
                rm_state[payload["room"]]["cleaner_inside"] = True
                return {"ok": True}

        agent = HotelAgent(CleanApi())
        agent.clock()
        agent.refresh_rooms()
        agent.dirty_since = {202: 700, 203: 710}
        agent.max_cleaners = 1
        agent.schedule_cleaning()
        # 503 reserves slot briefly without assuming 30-min clean started!
        self.assertIn(202, agent.clean_pending_verify)
        self.assertNotIn(202, agent.cleaning)
        self.assertEqual(clean_posts, [202])
        # Refreshing /rooms shows cleaner_inside=False -> clears verify and retries 202 right away!
        agent.refresh_rooms()
        self.assertNotIn(202, agent.clean_pending_verify)
        agent.cooldown.clear()
        agent.schedule_cleaning()
        self.assertIn(202, agent.cleaning)
        self.assertEqual(clean_posts, [202, 202])

        # Timed auto-release for hold-clean-floor, hold-assign-floor, max-cleaners, and pause-repairs.
        agent.command("hold-assign-floor 2 --until 16:00")
        agent.command("hold-clean-floor 4 --until 17:00")
        agent.command("max-cleaners 1 --until 17:30")
        agent.command("pause-repairs --until 18:00")
        agent.now = 16 * 60
        agent.check_timed_holds()
        self.assertNotIn(2, agent.assign_hold_floors)
        self.assertIn(4, agent.clean_hold_floors)
        agent.now = 17 * 60
        agent.check_timed_holds()
        self.assertNotIn(4, agent.clean_hold_floors)
        self.assertEqual(agent.max_cleaners, 1)
        agent.now = 17 * 60 + 30
        agent.check_timed_holds()
        self.assertEqual(agent.max_cleaners, 2)
        self.assertTrue(agent.repair_paused)
        agent.now = 18 * 60
        agent.check_timed_holds()
        self.assertFalse(agent.repair_paused)

        # Notice formatter appends --until for timed crisis controls too.
        self.assertEqual(
            format_notice_suggestions({"action_types": ["cap_cleaners"], "max_cleaners": 1, "release_at": "17:30"}),
            ["max-cleaners 1 --until 17:30"],
        )
        self.assertEqual(
            format_notice_suggestions({"action_types": ["clean_floor_hold"], "affected_floors": [4], "release_at": "17:00"}),
            ["hold-clean-floor 4 --until 17:00"],
        )


if __name__ == "__main__":
    unittest.main()
