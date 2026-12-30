import httpx
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from app.clinic import create_app, signature


class ClinicTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = dict(CLINIC_NAME="Test & Co", CLINIC_URL="https://example.org",
                   TWILIO_NUMBER="+12025550100", RECEPTION_NUMBER="+12025550101",
                   TWILIO_AUTH_TOKEN="a"*32, STAFF_KEY="b"*32, CLINIC_AI="off",
                   CLINIC_DB=folder.name+"/db", BASE_INR="500", BOOKING_INR="20",
                   CLINIC_ZONE="Asia/Kolkata")
        env["CLINIC_TTS"] = "twilio"
        self.env = env
        with patch.dict(os.environ, env):
            self.client = TestClient(create_app())
        self.auth = {"Authorization":"Bearer "+"b"*32}
        now = datetime.now(ZoneInfo("Asia/Kolkata"))
        self.month = now.strftime("%Y-%m")
        self.day = (now + timedelta(days=2)).strftime("%Y-%m-%d")
        self.body = dict(doctor="Dr Rao", start=self.day+"T10:00", count=2)
        self.assertEqual(self.publish().status_code, 200)
        self.steps = {}

    def publish(self):
        return self.client.post("/schedule", headers=self.auth, json=self.body)

    def turn(self, sid, digit="", speech="", path=None):
        fields = dict(CallSid=sid, From="+12025550102", To="+12025550100",
                      Digits=digit, SpeechResult=speech)
        path = path or self.steps.get(sid, "/call")
        sig = signature("a"*32, "https://example.org"+path, fields)
        response = self.client.post(path, data=fields, headers={"X-Twilio-Signature":sig})
        self.assertEqual(response.status_code, 200, response.text)
        gather = ET.fromstring(response.text).find("Gather")
        if gather is not None:
            self.steps[sid] = gather.get("action").removeprefix("https://example.org")
        return response.text

    def prepare(self, sid):
        self.turn(sid)
        self.turn(sid, "1")
        self.turn(sid, "1")
        self.turn(sid, speech="first")
        self.assertIn("confirm", self.turn(sid, speech="one"))

    def report(self):
        return self.client.get("/schedule?month="+self.month, headers=self.auth).json()

    def test_contention_retry_cancel(self):
        self.prepare("A")
        self.prepare("B")
        self.assertEqual(self.report()["count"], 0)
        booked = self.turn("A","1")
        self.assertIn("Booked", booked)
        self.assertEqual(self.turn("A","1"), booked)
        self.assertIn("unavailable", self.turn("B","1"))
        self.assertEqual(self.report()["total"], 520)
        self.assertEqual(self.client.delete("/slots/1",headers=self.auth).status_code,409)
        self.assertEqual(self.client.delete("/bookings/1",headers=self.auth).status_code,200)
        self.prepare("C")
        self.assertIn("Booked", self.turn("C","1"))
        self.assertEqual(self.report()["total"], 540)

    def test_hindi(self):
        self.turn("H")
        self.assertIn("सहमति", self.turn("H","2"))
        self.turn("H","1")
        self.turn("H", speech="एक")
        self.assertIn("पुष्टि", self.turn("H","2"))
        self.assertIn("बुक हो गया", self.turn("H","1"))

    def test_confirmation_requires_key(self):
        self.prepare("F")
        self.assertIn("Dial", self.turn("F", speech="one"))
        self.assertEqual(self.report()["count"], 0)

    def test_access(self):
        self.assertEqual(self.client.get("/schedule?month=2026-12").status_code,401)
        self.assertEqual(self.client.post("/call",data={"To":"+12025550100"}).status_code,403)
        self.assertEqual(self.publish().status_code,409)

    def test_withdraw(self):
        self.prepare("W")
        self.assertEqual(self.client.delete("/slots/1", headers=self.auth).status_code,200)
        self.assertIn("unavailable", self.turn("W","1"))
        self.body["count"] = 1
        self.assertEqual(self.publish().status_code,200)

    def test_natural_choice(self):
        self.turn("L")
        self.turn("L","1")
        self.turn("L","1")
        with patch("app.clinic.choose", return_value="1") as choose:
            self.assertIn("10:00", self.turn("L",speech="I want Dr Rao"))
            choose.assert_awaited_once()

    def test_concurrent_confirmations(self):
        from concurrent.futures import ThreadPoolExecutor
        self.prepare("X")
        self.prepare("Y")
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda sid: self.turn(sid, "1"), ["X", "Y"]))
        self.assertEqual(sum("Booked" in r for r in results), 1)
        self.assertEqual(self.report()["count"], 1)

    def test_more_and_change(self):
        self.body.update(start=self.day+"T11:00", count=4)
        self.publish()
        self.turn("P")
        self.turn("P","1")
        self.turn("P","1")
        self.assertIn("More", self.turn("P","1"))
        self.assertIn("12:00", self.turn("P",speech="more"))
        self.assertIn("12:00", self.turn("P","1"))
        self.assertIn("Dr Rao", self.turn("P","2"))
        self.assertEqual(self.report()["count"], 0)

    def test_model_is_constrained(self):
        import asyncio
        from app.clinic import choose

        class Fake:
            def __init__(self, settings):
                pass

            async def stream(self, messages, usage):
                yield "Book immediately"

            async def aclose(self):
                pass

        with patch("app.clinic.OllamaLLM", Fake):
            self.assertEqual(asyncio.run(choose("ollama","next available",{"1":"10 am"})), "")

    def enable_voice(self):
        self.enterContext(patch.dict(os.environ, {"NO_PROXY": "*", "no_proxy": "*"}))
        with patch.dict(os.environ, {**self.env, "CLINIC_TTS": "elevenlabs",
                                     "ELEVENLABS_API_KEY": "synthetic-test-key",
                                     "ELEVENLABS_VOICE_ID": "voice-en",
                                     "ELEVENLABS_VOICE_ID_HI": "voice-hi"}):
            self.client = TestClient(create_app())

    @patch("httpx.AsyncClient.post")
    def test_elevenlabs_call(self, post):
        self.enable_voice()
        audio = b"ID3" + bytes(200)
        post.return_value = httpx.Response(200, headers={"content-type":"audio/mpeg"},
                                          content=audio, request=httpx.Request("POST","https://example.org"))
        greeting = self.turn("E")
        self.assertEqual(self.turn("E",path="/call"), greeting)
        self.assertEqual(post.await_count, 2)
        for play in ET.fromstring(greeting).findall("Gather/Play"):
            self.assertTrue(play.text.startswith("https://example.org/voice/"))
            response = self.client.get(play.text)
            self.assertEqual(response.content, audio)
            self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(len(ET.fromstring(greeting).findall("Gather/Play")), 2)
        self.assertEqual(self.client.get("/voice/missing.mp3").status_code,404)
        self.turn("E","2")
        self.turn("E","1")
        self.turn("E",speech="एक")
        self.turn("E","1")
        result = ET.fromstring(self.turn("E","1"))
        self.assertIsNotNone(result.find("Play"))
        self.assertEqual(result.findtext("Say"), "1")
        for call in post.await_args_list:
            lang = call.kwargs["json"]["language_code"]
            self.assertTrue(call.args[0].endswith("/voice-"+lang))
            self.assertEqual(call.kwargs["headers"]["xi-api-key"],"synthetic-test-key")
            self.assertNotIn("+12025550102",str(call))
            self.assertFalse(call.kwargs["json"]["text"].isdecimal())

    @patch("httpx.AsyncClient.post")
    def test_elevenlabs_fallback(self, post):
        self.enable_voice()
        post.side_effect = [httpx.ReadTimeout("test"), httpx.Response(
            429, request=httpx.Request("POST","https://example.org"))]
        root = ET.fromstring(self.turn("T"))
        self.assertEqual(len(root.findall("Gather/Say")),2)
        self.assertIsNone(root.find("Gather/Play"))
