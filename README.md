# Clinic voice receptionist

A single-clinic pilot for incoming appointment calls. [Original browser assistant and licence notes](voice_agent-main/README.md) · [GPL licence](voice_agent-main/LICENSE)

The new FastAPI service uses the existing Ollama or Gemini adapter to match English and Hindi speech to published options. Twilio handles telephone audio. Short number choices work without an LLM. A caller selects a language, agrees to scheduling, picks a doctor and time, then presses 1 to confirm. Zero transfers to a configured reception number. No diagnosis, medical advice, patient lookup, or voice-only cancellation. Staff see a booking reference and caller ID, not a verified identity. Collect names through your approved registration process.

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

## Selling a managed pilot

Use a separate service, number, secrets and persistent CLINIC_DB file for each clinic. Run one worker per local SQLite database. The example charges ₹3,000 monthly plus ₹10 per confirmed booking. At 150 confirmations the estimate is ₹4,500 before expenses. Both prices default to zero. The desk counts confirmations by creation month in clinic time, including subsequent cancellations, using current rates even for historical months. Record agreed totals before changing rates. Invoice manually. No payment collection, taxes, refunds, automatic subscriptions, SMS or hospital system sync are included.

## Before handling patient calls

Use synthetic data until the clinic approves the workflow, emergency wording, consent, retention, providers and access controls. Twilio processes voice and caller metadata. Review provider logging and recording settings. This service stores no raw audio or speech transcripts. It stores phone numbers and appointment details in SQLite. Cancellation clears the booking phone field. Call state expires after 20 minutes and is purged on subsequent calls. Booking records otherwise persist. Implement a retention and deletion schedule including backups. Protect the database and backups with encrypted storage and restrictive permissions, outside the repository. Provide individual staff authentication, audit logs, rate limits, request size limits, monitoring, backup recovery and a staffed outage plan before production. The shared key is for a controlled trial. Verify identity independently before discussing or changing an appointment. Review applicable obligations and third-party terms before commercial rollout.

[Twilio Gather](https://www.twilio.com/docs/voice/twiml/gather) · [Webhook validation](https://www.twilio.com/docs/usage/security)
