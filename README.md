# Clinic voice receptionist

**AI voice-agent integration | Appointment scheduling pilot**

This repository demonstrates adapting an existing browser voice assistant into a clinic reception workflow. The focus is voice interaction, published appointment slots, confirmation and staff handoff, not medical triage.

| Layer | Technology / responsibility |
| --- | --- |
| Backend | FastAPI appointment service |
| Telephony | Twilio voice webhooks and speech recognition |
| Intent handling | Ollama or Gemini adapter; keypad fallback |
| Speech output | Twilio or optional ElevenLabs |
| Verification | Local unit tests and manual test-call checklist |

**Start here:** [application source](voice_agent-main/app/) · [tests](voice_agent-main/tests/) · [upstream assistant and credits](voice_agent-main/README.md) · [license](voice_agent-main/LICENSE).

Pilot only: live telephony requires configured provider accounts; use synthetic data for development and do not present this as an operational clinic service.


A single-clinic pilot for incoming appointment calls. [Original browser assistant and licence notes](voice_agent-main/README.md) · [GPL licence](voice_agent-main/LICENSE)

The new FastAPI service uses the existing Ollama or Gemini adapter to match English and Hindi speech to published options. Twilio handles calls and speech recognition. Optional ElevenLabs voices can read the prompts. Short number choices work without an LLM. A caller selects a language, agrees to scheduling, picks a doctor and time, then presses 1 to confirm. Zero transfers to a configured reception number. No diagnosis, medical advice, patient lookup, or voice-only cancellation. Staff see a booking reference and caller ID, not a verified identity. Collect names through your approved registration process.

## Local trial on Windows

Use Python 3.11+ and PowerShell. Run these from the repository root. The trial uses synthetic phone numbers and random local secrets. No model downloads or paid calls are needed for tests.

~~~powershell
Set-Location voice_agent-main
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r clinic-requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_clinic.py
$env:CLINIC_NAME = "Trial clinic"
$env:CLINIC_URL = "https://example.org"
$env:TWILIO_NUMBER = "+12025550100"
$env:RECEPTION_NUMBER = "+12025550101"
$env:TWILIO_AUTH_TOKEN = .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(16))"
$env:STAFF_KEY = .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
$env:STAFF_KEY | Set-Clipboard
$env:BASE_INR = "3000"
$env:BOOKING_INR = "10"
.\.venv\Scripts\python.exe -m uvicorn app.clinic:create_app --factory --host 127.0.0.1 --port 8010 --no-access-log
~~~

Open http://127.0.0.1:8010 and paste the staff key. Clear your clipboard afterwards. Publish future half-hour slots using a consistent unique doctor label. The calendar uses Asia/Kolkata by default. Refresh to see new calls. Use the same schedule for all bookings or reserve exclusive phone slots to avoid conflicts with external calendars. Cancelling reopens a time. Withdraw it separately to block it. Calls show four options per page, with 9 for more. Slots close ten minutes before start.

## Connect a test line

1. Provision a voice-capable Twilio number that can receive calls in your intended market. Verify local number availability, forwarding permissions, rates and language support first. Replace both numbers with distinct E.164 numbers. Avoid forwarding loops. Use the account auth token for the receiving number. Set an independent high-entropy STAFF_KEY. Supply clinic settings as process environment variables, never in source control.
2. Deploy only app.clinic:create_app behind HTTPS. Set CLINIC_URL to the exact external origin without a path. Route POST /call and /call/* unchanged to this service. Restrict the desk and management routes to a private network. Configure the number's incoming voice webhook as HTTP POST to https://YOUR-HOST/call. Configure a separate provider fallback to staffed reception if the application is down.
3. Set CLINIC_AI to ollama with an available OLLAMA_MODEL and OLLAMA_BASE_URL, or gemini with GEMINI_API_KEY and GEMINI_MODEL after data review. Default off supports number words and keypad. With AI enabled, unmatched doctor/time speech and menu options go to the model. The model can only suggest an option. Four-second timeout or unclear output leads to a retry or staff. Restart after configuration changes.
4. Publish two test slots. Call from a test phone with visible caller ID. Check English and Hindi prompts, speech, keypad, confirmation, duplicate prevention, 0 transfer and staff cancellation. Verify Polly.Aditi and Gather with en-IN and hi-IN on the actual account. Check the monthly estimate and test a provider outage. No live call or paid service is provisioned by this repository.

## Natural phone speech with ElevenLabs

Before starting the clinic server, run the following in the same PowerShell session. The prompt hides the key from terminal history. Use a restricted text-to-speech key. Do not commit the key or paste it into chat.

~~~powershell
$env:CLINIC_TTS = "elevenlabs"
$env:ELEVENLABS_API_KEY = [System.Net.NetworkCredential]::new("", (Read-Host "ElevenLabs API key" -AsSecureString)).Password
~~~

The default voice ID is JBFqnCBsd6RMkjVDRZzb. To change it, set ELEVENLABS_VOICE_ID to an accessible voice ID from your ElevenLabs account. Optionally set ELEVENLABS_VOICE_ID_HI for a separate Hindi speaker. Restart after changes. Set CLINIC_TTS to twilio to disable ElevenLabs. This setting affects the phone service only and works independently of CLINIC_AI.

- Forward HTTPS GET and HEAD /voice/*.mp3 to the **same single worker** as /call. No staff login on media URLs. Keep URLs out of proxy logs and disable CDN caching. Test by calling the number and listening to both languages. Check for fallback warnings in the server console.
- Eleven Flash v2.5 receives the scripted prompts, clinic name, doctor labels, available times and confirmation summary. Keep patient details out of schedule labels. The booking reference is read separately by Twilio. Review ElevenLabs data handling and costs before enabling it. The service never forwards caller audio or caller ID to ElevenLabs.
- Up to 128 generated clips are reused in memory for 20 minutes. A timeout, invalid audio, rate limit or full cache leaves the original Twilio speech in place. If Twilio cannot fetch a generated file after receiving its URL, check your HTTPS routing and provider fallback. Server restarts invalidate existing clip URLs.

[ElevenLabs speech API](https://elevenlabs.io/docs/api-reference/text-to-speech/convert) · [Twilio audio playback](https://www.twilio.com/docs/voice/twiml/play)

## Selling a managed pilot

Use a separate service, number, secrets and persistent CLINIC_DB file for each clinic. Run one worker per local SQLite database. The example charges ₹3,000 monthly plus ₹10 per confirmed booking. At 150 confirmations the estimate is ₹4,500 before expenses. Both prices default to zero. The desk counts confirmations by creation month in clinic time, including subsequent cancellations, using current rates even for historical months. Record agreed totals before changing rates. Invoice manually. No payment collection, taxes, refunds, automatic subscriptions, SMS or hospital system sync are included.

## Before handling patient calls

Use synthetic data until the clinic approves the workflow, emergency wording, consent, retention, providers and access controls. Twilio processes voice and caller metadata. Review provider logging and recording settings. This service stores no raw audio or speech transcripts. It stores phone numbers and appointment details in SQLite. Cancellation clears the booking phone field. Call state expires after 20 minutes and is purged on subsequent calls. Booking records otherwise persist. Implement a retention and deletion schedule including backups. Protect the database and backups with encrypted storage and restrictive permissions, outside the repository. Provide individual staff authentication, audit logs, rate limits, request size limits, monitoring, backup recovery and a staffed outage plan before production. The shared key is for a controlled trial. Verify identity independently before discussing or changing an appointment. Review applicable obligations and third-party terms before commercial rollout.

[Twilio Gather](https://www.twilio.com/docs/voice/twiml/gather) · [Webhook validation](https://www.twilio.com/docs/usage/security)
