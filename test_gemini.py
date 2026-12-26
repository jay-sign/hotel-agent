import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hotel_agent import HotelAgent
from hotel_ai import interpret, is_trivial_comment, make_agent, redact
from hotel_tools import report_booking_comment, report_guest_message, report_hotel_notice
from policy import message_policy, room_cost
from test_hotel import room


class HotelToolTests(unittest.TestCase):
    def test_validation(self):
        with self.assertRaises(ValueError):
            report_booking_comment(preferred_floors=[0])
        with self.assertRaises(ValueError):
            report_guest_message(["unknown"], True)
        with self.assertRaises(ValueError):
            report_guest_message(["room_problem"], True, target_room=509)
        with self.assertRaises(ValueError):
            report_hotel_notice("Test", ["invalid_action"])

    def test_observed_gemini_repair_alias(self):
        result = report_guest_message(["repair", "refund"], True)
        self.assertEqual(result["topics"], ["room_problem", "refund"])
        self.assertTrue(result["needs_repair"])
        self.assertTrue(result["escalate"])
        self.assertIsNone(result["target_room"])
        self.assertFalse(result["already_resolved"])

    def test_already_resolved_clears_repair(self):
        result = report_guest_message(["room_problem"], True, already_resolved=True)
        self.assertFalse(result["needs_repair"])
        self.assertFalse(result["escalate"])

    def test_notice_tool_validation(self):
        result = report_hotel_notice(
            "Prep rooms 202 and 305 by 16:42 for 60 min",
            ["prep_rooms"],
            affected_rooms=[202, 305],
            deadline="16:42",
            duration_minutes=60,
            requires_clean=True,
        )
        self.assertEqual(result["affected_rooms"], [202, 305])
        self.assertEqual(result["duration_minutes"], 60)
        self.assertTrue(result["requires_clean"])

    def test_trivial_comment_filter(self):
        self.assertTrue(is_trivial_comment(""))
        self.assertTrue(is_trivial_comment("No comments, thanks!"))
        self.assertTrue(is_trivial_comment("Looking forward to our stay!"))
        self.assertFalse(is_trivial_comment("Wheelchair user"))
        self.assertFalse(is_trivial_comment("Floor 3 please"))
        self.assertFalse(is_trivial_comment("Quiet room"))
        self.assertFalse(is_trivial_comment("Don't put me on floor 1"))

    def test_no_contact_or_credential_in_prompt_text(self):
        text = redact("Taylor Quinn, 9876543210, t@example.com, hotel_fake_test_credential_123. Room 304. 2026-12-26.", "Taylor Quinn")
        self.assertEqual(text, "[guest], [number], [email], [credential]. Room 304. 2026-12-26.")

    def test_keep_escalation_when_model_omits_it(self):
        data = report_guest_message(["room_problem"], True)
        topics, escalate, repair, reply = message_policy("The shower is broken and I want a refund.", data)
        self.assertIn("refund", topics)
        self.assertTrue(escalate and repair)
        self.assertIn("manager", reply)

    def test_ai_defers_ambiguous_false_positives(self):
        ai_q = report_guest_message(["question"], False)
        t1, e1, _, _ = message_policy("Can I get an extra pair of slippers?", ai_q)
        self.assertEqual(t1, ["question"])
        self.assertFalse(e1)
        t2, e2, _, _ = message_policy("No refund needed, just asking about breakfast.", ai_q)
        self.assertEqual(t2, ["question"])
        self.assertFalse(e2)

    def test_use_ai_room_preference(self):
        booking = {"room_type": "single", "comment": "Higher up, please.",
                   "_ai_preferences": report_booking_comment(preferred_floors=[3])}
        self.assertLess(room_cost(booking, room(301), False), room_cost(booking, room(201), False))


class AgentIntegrationTests(unittest.TestCase):
    def test_pending_ai_does_not_block_imminent_arrival(self):
        advisor = SimpleNamespace(submit=lambda *args: "in-flight", result=lambda key: (False, None))
        api = SimpleNamespace(hotel_time="06:21", post=lambda *args: {})
        agent = HotelAgent(api, advisor)
        agent.clock()
        agent.merge_booking("A", {"comment": "Higher up please", "room_type": "single"})
        agent.waiting["A"] = 360
        agent.rooms[201] = room(201)
        agent.allocate()
        self.assertEqual(agent.staying, {"A": 201})
        self.assertEqual(agent.rule_fallbacks, 1)

    @unittest.skipUnless(importlib.util.find_spec("requests") and importlib.util.find_spec("pydantic")
                         and importlib.util.find_spec("aiohttp"), "Install requirements.txt for the Agent Lib test.")
    def test_vendored_agent_parses_and_dispatches_own_tool(self):
        from ai import Response, gemini_web
        agent = make_agent("auto", "message")

        def fake_web_call(agent, prompt, *args, **kwargs):
            raw = '{"tool_calls":[{"name":"report_guest_message","args":{"topics":["refund"],"needs_repair":false}}]}'
            self.assertIn("report_guest_message", prompt)
            self.assertIn("FUNCTION CALLING PROTOCOL", gemini_web.format_effective_prompt(agent, prompt, True))
            return Response(tool_calls=gemini_web.extract_tool_calls(raw, {"report_guest_message"}))

        state = gemini_web.new_web_state(agent)
        with patch.object(gemini_web, "execute_blocking", side_effect=fake_web_call):
            result = interpret(agent, "message", "Can I get a refund?", state=state, timeout_seconds=5)
        self.assertEqual(agent.client_type, "GEMINI-WEB")
        self.assertEqual(agent.tools.count, 1)
        self.assertEqual(result["topics"], ["refund"])
        self.assertFalse(result["needs_repair"])
        self.assertTrue(result["escalate"])


if __name__ == "__main__":
    unittest.main()
