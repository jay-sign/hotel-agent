import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hotel_agent import HotelAgent
from hotel_ai import interpret, make_agent, redact
from hotel_tools import report_booking_comment, report_guest_message
from policy import message_policy, room_cost
from test_hotel import room


class HotelToolTests(unittest.TestCase):
    def test_validation(self):
        with self.assertRaises(ValueError):
            report_booking_comment(preferred_floors=[0])
        with self.assertRaises(ValueError):
            report_guest_message(["unknown"], True)

    def test_observed_gemini_repair_alias(self):
        result = report_guest_message(["repair", "refund"], True)
        self.assertEqual(result, {"topics": ["room_problem", "refund"], "needs_repair": True})

    def test_no_contact_or_credential_in_prompt_text(self):
        text = redact("Taylor Quinn, 9876543210, t@example.com, hotel_fake_test_credential_123. Room 304.", "Taylor Quinn")
        self.assertEqual(text, "[guest], [number], [email], [credential]. Room 304.")

    def test_keep_escalation_when_model_omits_it(self):
        data = report_guest_message(["room_problem"], True)
        topics, escalate, repair, reply = message_policy("The shower is broken and I want a refund.", data)
        self.assertIn("refund", topics)
        self.assertTrue(escalate and repair)
        self.assertIn("manager", reply)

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
        agent = make_agent("auto")

        def fake_web_call(agent, prompt, **kwargs):
            raw = '{"tool_calls":[{"name":"report_guest_message","args":{"topics":["refund"],"needs_repair":false}}]}'
            self.assertIn("report_guest_message", prompt)
            self.assertIn("FUNCTION CALLING PROTOCOL", gemini_web.format_effective_prompt(agent, prompt, True))
            return Response(tool_calls=gemini_web.extract_tool_calls(raw, {"report_guest_message"}))

        with patch.object(gemini_web, "execute_blocking", side_effect=fake_web_call):
            result = interpret(agent, "message", "Can I get a refund?")
        self.assertEqual(agent.client_type, "GEMINI-WEB")
        self.assertEqual(agent.tools.count, 2)
        self.assertEqual(result, {"topics": ["refund"], "needs_repair": False})


if __name__ == "__main__":
    unittest.main()
