"""Optional ElevenLabs speech for a single-worker Twilio clinic service."""
import asyncio
import logging
import os
import re
import secrets
import time
from xml.etree import ElementTree as ET

import httpx

log = logging.getLogger(__name__)


class ClinicVoice:
    def __init__(self, origin):
        self.origin = origin
        self.key = os.environ["ELEVENLABS_API_KEY"].strip()
        default = os.getenv("ELEVENLABS_VOICE_ID", "JBFqnCBsd6RMkjVDRZzb")
        self.voices = {"en": default, "hi": os.getenv("ELEVENLABS_VOICE_ID_HI", default)}
        if not self.key or not all(re.fullmatch("[A-Za-z0-9_-]{1,128}", v) for v in self.voices.values()):
            raise ValueError("Check ElevenLabs credentials and voice IDs")
        self.clips = {}
        self.index = {}
        self.pending = {}
        self.limit = asyncio.Semaphore(2)

    def prune(self):
        now = time.monotonic()
        for token, (expiry, identity, _) in list(self.clips.items()):
            if expiry <= now:
                del self.index[identity]
                del self.clips[token]

    def audio(self, token):
        self.prune()
        clip = self.clips.get(token)
        return clip[2] if clip else None

    async def synthesize(self, identity):
        language, text = identity
        voice = self.voices[language]
        try:
            async with asyncio.timeout(4), self.limit, httpx.AsyncClient(timeout=3.5) as client:
                result = await client.post(
                    f"https://api.elevenlabs.io/v1/text-to-speech/{voice}",
                    params={"output_format": "mp3_44100_128"},
                    headers={"xi-api-key": self.key, "Accept": "audio/mpeg"},
                    json={"model_id": "eleven_flash_v2_5", "language_code": language, "text": text},
                )
                result.raise_for_status()
                data = result.content
                if (not result.headers.get("content-type", "").startswith("audio/mpeg")
                        or not 128 <= len(data) <= 1_000_000
                        or not (data.startswith(b"ID3") or data[0] == 255 and data[1] >= 224)):
                    raise ValueError("Invalid MP3")
            self.prune()
            # Do not evict a clip while a caller may still need to fetch it.
            if len(self.clips) >= 128:
                return None
            token = secrets.token_urlsafe(32)
            self.clips[token] = (time.monotonic() + 1200, identity, data)
            self.index[identity] = token
            return token
        except (httpx.HTTPError, TimeoutError, ValueError, ImportError, OSError) as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
            log.warning("ElevenLabs unavailable (%s), using Twilio speech", status)
            return None
        finally:
            self.pending.pop(identity, None)

    async def replace(self, node):
        identity = (node.attrib["language"][:2], node.text)
        token = self.index.get(identity)
        if token and self.clips[token][0] < time.monotonic() + 120:
            return
        if not token:
            if identity not in self.pending:
                if len(self.clips) >= 128 or len(self.pending) >= 8:
                    return
                self.pending[identity] = asyncio.create_task(self.synthesize(identity))
            token = await asyncio.shield(self.pending[identity])
        if token:
            node.clear()
            node.tag = "Play"
            node.text = f"{self.origin}/voice/{token}.mp3"

    async def render(self, xml):
        self.prune()
        root = ET.fromstring(xml)
        # Leave the booking reference with Twilio. Never synthesize caller data.
        await asyncio.gather(*(self.replace(node) for node in root.iter("Say")
                               if node.text and not node.text.isdecimal()))
        return ET.tostring(root, encoding="unicode")
