"""Question results preserve actual text and explicitly report absent text."""

import ast
import importlib.util
import logging
import unittest
from pathlib import Path
from types import CodeType, FunctionType, SimpleNamespace


class QuestionResponseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = (
            Path(__file__).resolve().parents[1]
            / "custom_components/yandex_station/core/question.py"
        )
        spec = importlib.util.spec_from_file_location("question_helpers", source)
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)

    def packet(self, response):
        return {
            "requestId": "fixture",
            "status": "SUCCESS",
            "vinsResponse": {"response": response},
        }

    def test_status_ack_is_not_a_text_answer(self):
        result = self.module.parse_question(
            {"requestId": "fixture", "status": "SUCCESS"}
        )
        self.assertFalse(self.module.question_complete(result))
        self.assertNotIn("text", result)

    def test_supported_text_shapes_return_actual_answer(self):
        for response in (
            {"card": {"type": "simple_text", "text": "Actual answer"}},
            {
                "cards": [
                    {"type": "image"},
                    {"type": "simple_text", "text": "Actual answer"},
                ]
            },
            {"output_speech": {"text": "Actual answer"}},
            {"voice_response": {"output_speech": {"text": "Actual answer"}}},
        ):
            with self.subTest(response=response):
                result = self.module.parse_question(self.packet(response))
                self.assertTrue(self.module.question_complete(result))
                kind, event = self.module.response_event(result)
                self.assertEqual(kind, "response")
                self.assertEqual(event["text"], "Actual answer")

    def test_streaming_text_is_not_reported_as_a_complete_answer(self):
        result = self.module.parse_question(
            self.packet({"is_streaming": True, "output_speech": {"text": "partial"}})
        )
        self.assertFalse(self.module.question_complete(result))
        failure = self.module.question_failure(result, "text_unavailable")
        kind, event = self.module.response_event(failure)
        self.assertEqual(kind, "response_error")
        self.assertNotIn("text", event)
        self.assertEqual(event["error"], "text_unavailable")

    def test_voice_only_and_unknown_shapes_are_diagnosed_without_inventing_text(self):
        response = {
            "voice_response": {"has_voice_response": True, "should_listen": True}
        }
        result = self.module.parse_question(self.packet(response))
        self.assertFalse(self.module.question_complete(result))
        self.assertEqual(
            result["diagnostics"]["voice_response_keys"],
            ["has_voice_response", "should_listen"],
        )
        kind, event = self.module.response_event(
            self.module.question_failure(result, "text_unavailable")
        )
        self.assertEqual(kind, "response_error")
        self.assertNotIn("text", event)

    def test_protocol_and_transport_errors_do_not_become_answers(self):
        result = self.module.parse_question(
            {
                "status": "ERROR",
                "vinsResponse": {
                    "response": {"card": {"text": "not a successful answer"}}
                },
            }
        )
        self.assertTrue(self.module.question_complete(result))
        kind, event = self.module.response_event(result)
        self.assertEqual(kind, "response_error")
        self.assertEqual(event["error"], "station_error")
        for malformed in (
            None,
            {},
            {"status": "SUCCESS"},
            {"error": "TimeoutError()"},
            {"error": {}},
            {"error": ["invalid"]},
        ):
            with self.subTest(malformed=malformed):
                kind, event = self.module.response_event(malformed)
                self.assertEqual(kind, "response_error")
                self.assertNotIn("text", event)

    def test_diagnostics_never_include_credentials_or_raw_voice_payload(self):
        packet = self.packet(
            {
                "voice_response": {"has_voice_response": True},
                "private_payload": "secret-content",
            }
        )
        packet["conversationToken"] = "fixture-secret-token"
        result = self.module.parse_question(packet)
        self.assertNotIn("fixture-secret-token", repr(result))
        self.assertNotIn("secret-content", repr(result))

    def test_button_text_keeps_supported_open_uri_links(self):
        card = {
            "type": "text_with_button",
            "text": "Actual answer",
            "buttons": [
                {
                    "type": "action",
                    "title": "Details",
                    "directives": [
                        {
                            "name": "open_uri",
                            "payload": {"uri": "https://example.org/details"},
                        }
                    ],
                },
                {"type": "unknown"},
                None,
            ],
        }
        result = self.module.parse_question(self.packet({"card": card}))
        kind, event = self.module.response_event(result)
        self.assertEqual(kind, "response")
        self.assertEqual(
            event["text"], "Actual answer\n[Details](https://example.org/details)"
        )


class ActualStationResponseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        core = (
            Path(__file__).resolve().parents[1]
            / "custom_components/yandex_station/core"
        )
        tree = ast.parse((core / "yandex_station.py").read_text())
        station = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "YandexStationBase"
        )
        method = next(
            node
            for node in station.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "response"
        )
        scope = {
            "_LOGGER": logging.getLogger("question_response_test"),
            "DOMAIN": "yandex_station",
        }
        if (core / "question.py").exists():
            spec = importlib.util.spec_from_file_location(
                "actual_question_helpers", core / "question.py"
            )
            helper = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(helper)
            scope["response_event"] = helper.response_event
        compiled = compile(
            ast.Module(body=[method], type_ignores=[]),
            str(core / "yandex_station.py"),
            "exec",
        )
        method_code = next(
            code
            for code in compiled.co_consts
            if isinstance(code, CodeType) and code.co_name == "response"
        )
        self.method = FunctionType(method_code, scope)
        self.events = []
        self.station = SimpleNamespace(
            entity_id="media_player.fixture",
            name="Fixture",
            debug=lambda _text: None,
            hass=SimpleNamespace(
                bus=SimpleNamespace(
                    async_fire=lambda kind, payload: self.events.append((kind, payload))
                )
            ),
        )

    async def test_actual_status_only_response_does_not_raise_or_fake_an_answer(self):
        await self.method(self.station, {"status": "SUCCESS"}, "request-17")
        self.assertEqual(len(self.events), 1)
        kind, result = self.events[0]
        self.assertEqual(kind, "yandex_station_response_error")
        self.assertEqual(result["request_id"], "request-17")
        self.assertEqual(result["entity_id"], "media_player.fixture")
        self.assertNotIn("text", result)

    async def test_actual_supported_response_keeps_correlated_text(self):
        await self.method(
            self.station,
            {"status": "SUCCESS", "type": "simple_text", "text": "Actual answer"},
            "request-18",
        )
        kind, result = self.events[0]
        self.assertEqual(kind, "yandex_station_response")
        self.assertEqual(result["text"], "Actual answer")
        self.assertEqual(result["request_id"], "request-18")


if __name__ == "__main__":
    unittest.main()
