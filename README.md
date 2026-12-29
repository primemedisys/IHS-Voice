# Orthopedic-AI-Voice-Agent

An AI voice receptionist for Dr. Pushpak Samal's orthopedic clinic, built with Python, FastAPI, LangGraph and PostgreSQL. It answers real phone calls in Odia, Hindi and English (Plivo + Sarvam speech + OpenAI) across three care stages (OPD, Pre-Op, Post-Op), places appointment-reminder calls, and gives clinic staff a React dashboard to manage callbacks, reminders and confirmed appointments.

## Features

**Inbound calls (patients phone the clinic)**
- Look up the caller by phone number (existing vs new patient) and verify existing patients by name and age (within ±1 year) before sharing anything personal; the bot never asks for or speaks a date of birth
- New callers are greeted, asked for their name and age (read back once), then asked how the clinic can help. Age is stored with the date it was recorded; date of birth is optional and, when present, is authoritative (age is recalculated from it)
- Natural conversation in Odia, Hindi or English, using doctor-approved clinic information only
- Rule-based emergency detection (no LLM) with transfer to the doctor; if nobody answers within 30 seconds, the stream ends cleanly (`<Hangup/>`)
- Verified patients hear their next **staff-confirmed appointment** for their current stage (from `patient_bookings`, never from reminders)
- Collects the problem, symptoms and a preferred appointment day and time (a request, never a booking)
- If the caller gives a date/time detail again (date-repeat), the bot repeats it and re-asks attendance instead of assuming a reschedule
- Voicemail detection before identity is verified: the bot does not share appointment details, ends the call, and the attempt is recorded
- Offers to connect the receptionist; if nobody answers, the bot resumes and takes the request
- Saves callbacks, a per-call inquiry record, a summary and the recording link in PostgreSQL
- Alerts the doctor about urgent calls and new patients (currently logged; WhatsApp/SMS planned)

**Outbound reminder calls**
- Upload an Excel sheet of appointments; a scheduler calls each patient about 24 hours before the visit
- Every outbound script (OPD reminder, pre-op preparation, post-op check-in) verifies the patient with name and age only (age read back once, tolerance ±1 year, two mismatches end the call with a callback offer and no private details)
- The patient confirms, asks to reschedule, or cancels; the result is saved
- Calling window is configurable: `OUTBOUND_START_HOUR` / `OUTBOUND_END_HOUR` (now defaults to 0–24, i.e. all day IST; set both on the VM `.env` to change). Up to 3 attempts, retry after 30 minutes, scheduler polls every 5 minutes
- Consent is one checkbox — "Patient consented to reminder calls" (`patient_reminder_consent` / unified `reminder_consent`). Existing opt-outs (`call_opted_out`) stay blocked everywhere: scheduler, campaigns, create/update, Excel import and Call Now

**Appointment management (confirmed visits)**
- Separate from reminders: staff confirm a visit in a patient's profile or on the Calendar page; a confirmed booking is stored in `patient_bookings` with a history timeline in `patient_booking_events`
- A caller's pending appointment request (`appointment_request` callback) can be confirmed from the patient profile, Calendar or Callbacks; the booking is created and the request approved atomically
- Adding/editing/rescheduling/completing/cancelling is blocked while a matching active reminder (`pending` / `calling` / `expired`) exists
- Unique confirmed appointment time: the same exact timestamp cannot be booked twice (appointment duration is not modeled)
- A new patient added from the Calendar starts in OPD with no episode; the booking carries the chosen visit stage

**Staff dashboard** (React app — `IHS-Voice-Dashboard`, built and deployed separately)
- OPD / Pre-Op / Post-Op patient lists with profiles, instructions and Q&A, stage moves and surgery plans
- Follow-up callbacks, inbound call history, reminder-call results with a "Call now" button
- Patient profile appointment manager: add/reschedule/complete/cancel bookings, confirm pending requests, view history
- **Calendar** page (Tasks → Calendar): week view Mon–Sun, 10 AM–6 PM IST, confirmed/completed/cancelled bookings, booking details + history, add booking by name + phone, pending appointment requests
- OPD → **Doctor answers** and OPD → **Agent replies** editors: update approved answers and fixed reply text (English / Hindi / Odia) from the dashboard; saves validate first, write to `bot_config` and keep version history
- The legacy built-in page at `/dashboard/` on the API server is still served for fallback; the current UI is the separate dashboard image

> **Medical safety:** This agent is for receptionist and administrative tasks only. It must not diagnose conditions, prescribe medication, or say whether surgery is needed. Emergency rules and clinic answers must be approved by the doctor. Use synthetic patient data during development.

## How a call flows

```
START -> lookup_patient -> urgency_check -+-> escalate ---------> END    (emergency: callback + doctor alert + transfer)
                                          +-> verify_identity --> END    (existing patient, not verified yet)
                                          +-> assistant <-> tools -> END (normal conversation)
```

Phone path: `Plivo number -> POST /voice/plivo/answer -> WebSocket /voice/plivo/stream -> Sarvam speech-to-text -> LangGraph agent (OpenAI) -> Sarvam text-to-speech -> caller`.

## Requirements

- Python 3.11
- PostgreSQL 14+ (a local Docker Postgres, or the RDS database through an SSH tunnel)
- OpenAI API key
- Plivo account and number, Sarvam API key
- Docker (to build the image for deployment)
- A public HTTPS URL for Plivo's webhooks (ngrok locally, a domain in production)

## Local Setup (Windows PowerShell)

Run these commands from the project root:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

### 1. Database

Either start a temporary local PostgreSQL:

```powershell
docker run --name orthopedic-db -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=orthopedic_voice -p 5433:5432 -d postgres:16
```

or reach the RDS database through an SSH tunnel through the VM (keep the window open):

```powershell
ssh -N -L 5435:<rds-endpoint>:5432 prime-prod
```

Use the same local port in `DATABASE_URL`, and `127.0.0.1` (not `localhost`). A first start over the tunnel is slow (about 50 seconds); on the VM it takes a couple of seconds.

### 2. Configure `.env`

`.env.example` is a short template. The full list of settings, with defaults and comments, is in `app/config.py`. The important ones:

```dotenv
APP_ENV=development
DATABASE_URL=postgresql+psycopg://user:password@127.0.0.1:5433/orthopedic_voice
PUBLIC_BASE_URL=https://your-public-url        # no trailing slash

TELEPHONY_PROVIDER=plivo
PLIVO_AUTH_ID=
PLIVO_AUTH_TOKEN=
PLIVO_NUMBER=+91XXXXXXXXXX
PLIVO_VALIDATE_SIGNATURE=false                  # turn on after the first successful call

STT_PROVIDER=sarvam
TTS_PROVIDER=sarvam
SARVAM_API_KEY=
OPENAI_API_KEY=
OPENAI_MODEL=

DOCTOR_NAME=
ESCALATION_PHONE=+91XXXXXXXXXX                  # doctor, used for emergency transfer
RECEPTIONIST_PHONE=+91XXXXXXXXXX                # used for "connect me to the receptionist"
ADMIN_API_KEY=                                  # protects /appointments and /staff; empty = switched off

OUTBOUND_ENABLED=false                          # master switch for reminder calls
OUTBOUND_START_HOUR=0                           # calling window, IST (0–24 = all day)
OUTBOUND_END_HOUR=24
REMINDER_POLL_MINUTES=5                         # scheduler interval
```

Rules for the `.env` file:
- Never commit it, and never put API keys, database passwords or tokens in git.
- Put comments on their own line. Docker's `--env-file` does not strip a trailing `# comment`, so `PLIVO_NUMBER=+91... # note` breaks the value.
- Each variable must appear once.

### 3. Create or update the tables (Alembic)

Alembic is the only way the schema changes. Run this once per database, and again after pulling a release that contains a new migration:

```powershell
python -m alembic upgrade head
python -m alembic current        # shows the latest revision, marked (head)
```

A database that was created by the old `create_all` and has no `alembic_version` table must be stamped once before upgrading:

```powershell
python -m alembic stamp 0ea121cd49b5
python -m alembic upgrade head
```

Always take a database snapshot before changing a live schema, and never run `alembic downgrade` on production. More detail is in `docs/` and in the migration guides kept with the deployment notes.

Current head: **`a9c3e5f17b62`** (`add_age_verification`). The recent migrations add care episodes (stage 2), the unified reminder consent, the `patient_bookings` / `patient_booking_events` tables, and nullable `age` / `age_recorded_on` columns on `patients`, `callers`, `callbacks` and `inbound_inquiries`. `a9c3e5f17b62` also merges the new age-verification lines and greeting into `bot_config.fixed_replies` (keeping other keys and writing `bot_config_history`), so the code and migration must ship together: deploying the code without this migration can fail on the new reply keys.

The LangGraph checkpoint tables are created automatically on startup.

### 4. Doctor-approved data files

The `data/` folder holds the seed and fallback copies of the content the bot may use. With `BOT_CONFIG_SOURCE=db` (the default), the bot reads the four configs from the `bot_config` table at runtime. The JSON files are copied into it by `python -m app.scripts.seed_bot_config`, and later migrations may update rows (for example `a9c3e5f17b62` merges the new age replies into `fixed_replies`). In db mode, editing a JSON file directly does not change live replies; it is only the fallback.

| File | `bot_config` key | Purpose |
|---|---|---|
| `data/clinic_info.json` | `clinic_info` | Address, timings, fees, FAQs |
| `data/doctor_answers.json` | `doctor_answers` | Approved answers to common medical-adjacent questions (editable in **OPD → Doctor answers**) |
| `data/emergency_rules.json` | `emergency_rules` | Emergency and urgent phrases (must be approved by the doctor) |
| `data/fixed_replies.json` | `fixed_replies` | Fixed lines the bot says, in `en` / `hi` / `or` (editable in **OPD → Agent replies**) |

Saving from the dashboard (or `PUT /staff/config/{key}`) validates the new value first, bumps `version`, keeps the previous value in `bot_config_history` (rollback supported) and clears the in-process loader cache; other worker processes pick up the change within `BOT_CONFIG_TTL_SECONDS` (default 30). For `fixed_replies`, all 46 required keys must stay non-empty. The **OPD → Agent replies** editor supports alternative wording variants (the agent picks one at random), preserves single-string vs list shape, and validates placeholders — only `{age}`, `{name}`, `{slot}` and `{first_name}` are allowed where that reply uses them. Outbound reminder stage scripts and patient-specific instructions/Q&A are not in `fixed_replies`; those remain in code and the patient tables.

The app will not start if one of the JSON files is missing or invalid. Fixed lines are turned into audio once at startup and cached in `.cache/tts` (a volume in Docker).

## Run the API

```powershell
python -m uvicorn app.main:app --reload --port 8000
```

Startup should log `✅ Connected to PostgreSQL`, `✅ Data files loaded`, `✅ Agent graph ready`, `✅ Reminder graph ready` and `✅ Speech: STT=sarvam | TTS=sarvam`. The reminder scheduler logs `calls are ON` or `calls are OFF`.

- API root: `/`
- Health check: `/health` (returns 503 if the database is down)
- Interactive API docs: `/docs`
- Staff dashboard: `/dashboard/`

## Test with a real phone call (ngrok)

1. Start the app, then `ngrok http 8000`.
2. Put the ngrok URL in `PUBLIC_BASE_URL` (no trailing slash) and restart the app. The free ngrok URL changes every time ngrok restarts.
3. In the Plivo console, set the application's Answer URL to `<PUBLIC_BASE_URL>/voice/plivo/answer` (method POST) and attach your number to it.
4. Call the number and watch the log: `Incoming call`, `WebSocket ... [accepted]`, the greeting, then each caller and bot turn.

Outbound calls do not use the Plivo application. Their answer and hangup URLs are sent with each call by the code.

## Outbound reminder calls

1. Make a test sheet, or use your own. Required columns: `name`, `phone`, `age`, `date`, `time`, `call date`, `call time`, `reminder message`. Optional: `date of birth`, `injury`, `language`, `consent`. Each row needs an age or a date of birth; when a date of birth is given the age is derived from it (`dob` is still accepted as the date-of-birth column):

   ```powershell
   python app\scripts\make_demo_sheet.py
   ```

2. Upload it with the admin key:

   ```powershell
   $key = ((Select-String -Path .env -Pattern '^ADMIN_API_KEY=').Line -split '=',2)[1].Trim()
   curl.exe -X POST -H "X-API-Key: $key" -F "file=@demo_data\appointments_demo.xlsx" <PUBLIC_BASE_URL>/appointments/import
   ```

   Rows with an invalid phone, date or time, missing/invalid age and date of birth, a past appointment, `consent` set to no, or a row already imported are skipped, and the reply says why.

3. List the saved rows and note an `id`:

   ```powershell
   curl.exe -H "X-API-Key: $key" <PUBLIC_BASE_URL>/appointments
   ```

4. Trigger one call right now (ignores the calling hours, the 24-hour window and the scheduler switch):

   ```powershell
   curl.exe -X POST -H "X-API-Key: $key" <PUBLIC_BASE_URL>/appointments/<ID>/call-now
   ```

With `OUTBOUND_ENABLED=true` the scheduler runs every `REMINDER_POLL_MINUTES` (5 by default) and calls patients whose appointment is between 2 and 24 hours away, inside the configured calling window (`OUTBOUND_START_HOUR`–`OUTBOUND_END_HOUR`, default 0–24 = all day IST). A call never starts before its scheduled time. Status flow: `pending -> calling -> confirmed | reschedule | cancelled | unconfirmed`, or back to `pending` for a retry and finally `no_answer`.

**Warning:** every app that shares a database also shares its appointments. If two deployments both have `OUTBOUND_ENABLED=true`, either can place the call. Give each deployment its own database, or keep the switch on in only one.

## Staff dashboard

The current dashboard is the React app in the separate repository `IHS-Voice-Dashboard` (brand: "Clinic Desk"). Build it with `npm run build`; production serves the `dist/` folder (its Docker image is `primemedisysdocker/ihs:voice-dashboard`). Sign in with the `ADMIN_API_KEY`.

| Page | Shows |
|---|---|
| OPD / Pre-Op / Post-Op | Patient lists, profiles, instructions and Q&A, stage moves and surgery plans |
| OPD → Doctor answers | Add/edit approved injury guidance, procedures & cost, FAQs, restricted topics and the fallback line (`doctor_answers`) |
| OPD → Agent replies | Edit the fixed agent reply text in English / Hindi / Odia, add or remove wording variants, search all 46 keys, save live and reload (`fixed_replies`) |
| Callbacks | Follow-up requests, urgent first, with the caller's words, preferred slot, summary and recording link |
| Inbound / Outbound history | Recent calls and reminder-call results, with a "Call now" button |
| Patient profile → Appointments | Add, reschedule, complete or cancel confirmed bookings; confirm pending appointment requests; view history |
| Tasks → Calendar | Week view of confirmed bookings (sample data removed — reads live APIs), add booking by name + phone, booking detail + history, pending appointment requests |

Approve and Decline only change `callbacks.status` (`pending`, `approved`, `declined`). Nothing is deleted. A confirmed booking is separate from a reminder row.

Endpoints behind the dashboard (all need the header `X-API-Key`):

| Endpoint | Purpose |
|---|---|
| `GET /staff/overview` | Counts for the summary cards |
| `GET /staff/callbacks?status=` | The follow-up list |
| `POST /staff/callbacks/{id}/status` | Set `pending`, `approved` or `declined` |
| `GET /staff/inquiries` | Recent inbound calls |
| `GET /staff/callers`, `GET /staff/callers/{id}` | People and call detail |
| `POST /staff/callers/{id}/status` | Approve or decline a caller as a patient |
| `GET /staff/patients?q=&stage=` | Patient search / stage lists |
| `GET /staff/patients/{id}` | Patient profile |
| `POST /staff/patients/{id}/stage` | Move stage (OPD → Pre-Op → Post-Op) |
| `POST /staff/patients/{id}/surgery-completed` | Record surgery and move to Post-Op |
| `GET/PUT /staff/patients/{id}/surgery-plan` | Read/save the surgery plan |
| `POST /staff/patients/{id}/instructions`, `POST /staff/patients/{id}/questions` | Add instructions / Q&A |
| `POST /staff/patients/{id}/bookings` | Confirm a booking for a patient (optionally from a request via `source_callback_id`) |
| `GET /staff/patients/{id}/bookings` | A patient's bookings |
| `GET /staff/patients/{id}/booking-requests` | A patient's pending appointment requests |
| `GET /staff/bookings?start=&end=` | Bookings for the calendar range (timezone-aware ISO datetimes) |
| `POST /staff/bookings` | Add a booking by `name`, `phone`, `appointment_at`, `stage`; new phone creates the patient |
| `PATCH /staff/bookings/{id}` | `reschedule` / `complete` / `cancel` |
| `GET /staff/bookings/{id}/history` | Booking event timeline |
| `GET /staff/booking-requests` | All pending appointment requests |
| `GET /staff/config`, `GET /staff/config/{key}` | List / read `bot_config` rows (`clinic_info`, `doctor_answers`, `emergency_rules`, `fixed_replies`) |
| `PUT /staff/config/{key}` | Validate, save and version a config row; the loader cache is cleared |
| `GET /staff/config/{key}/history`, `POST /staff/config/{key}/rollback` | Previous saved versions and rollback (saved as a new version) |
| `POST /appointments/import` | Upload the Excel reminder sheet |
| `GET /appointments` | List reminder appointments |
| `POST /appointments/{id}/call-now` | Place a reminder call now |

## Test the agent in chat (no phone needed)

Use Swagger at `/docs`:

1. `POST /chat/start` with `{ "phone": "+919999900001" }`, then copy the `call_id`.
2. `POST /chat/message` with `call_id`, `phone` and `text`. Repeat for each caller message.
3. `POST /chat/end` with `call_id` to save the summary and alert the doctor if needed.

Scenarios to try:

| Scenario | What to send | Expected |
|---|---|---|
| Existing patient | Ask about your knee, then give name and age | Bot asks for name and age (reads age back once), then `verified: true` |
| Medical advice | "Do I need surgery?" | Bot declines and saves a callback |
| Emergency | "I fell down and I cant walk" | `action: transfer`, `urgency: emergency` |
| New patient | Use a number not in the database | Bot greets, asks name, asks age (confirms once), asks how it can help, then saves a callback |
| Wrong details | Wrong age twice | Bot stops verifying and offers a callback |

## Tests

Offline tests need no phone, database or API keys. Each prints one `PASS` or `FAIL` line per check. Run everything with:

```powershell
python tests\run_all.py
```

Or run individual suites with `python -m unittest tests.<name>` (or `python tests\<file>.py`), for example:

```powershell
python tests\test_patient_bookings_offline.py     # confirmed bookings, calendar APIs, requests
python tests\test_unified_reminder_consent.py     # consent single permission + opt-outs
python tests\test_voicemail_offline.py            # voicemail detection before verification
python tests\test_opd_inbound_offline.py          # inbound name + age verification, date-repeat / clarification loop
python tests\test_opd_outbound_offline.py         # outbound age verification (name + age, ±1 year)
python tests\test_preop_outbound_offline.py       # pre-op age gate + preparation script
python tests\test_postop_outbound_offline.py      # post-op age gate + check-in script
python tests\test_booking_flow_offline.py
python tests\test_session_ending_offline.py
python tests\test_dial_status_offline.py
python tests\test_doctor_answers_offline.py
python tests\test_filler_offline.py
```

The `tests\*_db.py` suites need the local test database and are skipped otherwise. Run the offline suites before every deployment. A real test call is still needed to check the audio.

## Deployment (Docker images on the VM)

The production VM is `linux/amd64`. Build and push the backend and dashboard images from the laptop:

```powershell
# backend
cd C:\Users\TUF\Freelance\Orthopedic-AI-Voice-Agent-v3
docker buildx build --platform linux/amd64 -t primemedisysdocker/ihs:voice-v3 --push .

# dashboard (separate repo)
cd C:\Users\TUF\Freelance\IHS-Voice-Dashboard
docker buildx build --platform linux/amd64 -t primemedisysdocker/ihs:voice-dashboard --push .
```

```bash
# VM: backend — pull, backup DB, migrate, recreate
docker pull primemedisysdocker/ihs:voice-v3
docker exec ihs-voice-db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > /ihs/voice/backup-$(date +%F-%H%M).dump
docker run --rm --network ihs-voice-net --env-file /ihs/voice/.env \
  primemedisysdocker/ihs:voice-v3 alembic upgrade head
docker run --rm --network ihs-voice-net --env-file /ihs/voice/.env \
  primemedisysdocker/ihs:voice-v3 alembic current     # expect a9c3e5f17b62 (head)
docker rm -f ihs-voice
docker run -d --name ihs-voice --restart unless-stopped \
  --network ihs-voice-net -p 127.0.0.1:8000:8000 \
  --env-file /ihs/voice/.env -v ihs-voice-cache:/app/.cache \
  primemedisysdocker/ihs:voice-v3
curl -sS http://127.0.0.1:8000/health
docker logs --tail 50 ihs-voice

# VM: dashboard
docker pull primemedisysdocker/ihs:voice-dashboard
docker rm -f ihs-voice-dashboard
docker run -d --name ihs-voice-dashboard --restart unless-stopped \
  -p 127.0.0.1:8080:80 \
  -e API_BASE=https://voice.indiahealthsystem.com \
  -e REFRESH_MS=20000 \
  primemedisysdocker/ihs:voice-dashboard
curl -sS http://127.0.0.1:8080/healthz
```

| Item | Value |
|---|---|
| Backend image / container | `primemedisysdocker/ihs:voice-v3` / `ihs-voice` |
| Dashboard image / container | `primemedisysdocker/ihs:voice-dashboard` / `ihs-voice-dashboard` |
| Backend env file | `/ihs/voice/.env` (read when the container is created, so recreate the container after editing it) |
| Dashboard runtime env | `API_BASE=https://voice.indiahealthsystem.com`, `REFRESH_MS=20000` (written to `/config.js` on container start) |
| Backend port | 8000, published on `127.0.0.1` only, network `ihs-voice-net` |
| Dashboard port | 80, published on `127.0.0.1:8080` |
| TTS cache | volume `ihs-voice-cache` at `/app/.cache` |
| nginx | HTTPS site for the voice API with WebSocket upgrade headers and `proxy_read_timeout 3600s`; dashboard site proxies `/` to `127.0.0.1:8080` |
| Rollback | Keep versioned tags (e.g. `voice-v3-YYYYMMDD`) and re-run `docker run` with the previous tag |

Checklist for this release:
- Migrate **before** recreating `ihs-voice`; confirm `alembic current` is at `a9c3e5f17b62`. `a9c3e5f17b62` also updates `bot_config.fixed_replies` (new greeting + age lines, old DOB lines removed, history row written).
- In `/ihs/voice/.env`, set `OUTBOUND_START_HOUR=0` and `OUTBOUND_END_HOUR=24`, then recreate the container (the `.env` is read only at container creation).
- Rotate any API keys / DB passwords / admin keys that were shared in chat.
- After deploying, check `/health` and `/healthz`, open the dashboard **Tasks → Calendar** (must show real bookings, not sample data), add/reschedule/cancel a test booking, edit a patient's age and date of birth (age recalculates), and do the live-call checks (new greeting, new-caller name + age flow, existing-patient name + age verification, outbound age read-back, date-repeat, voicemail, Plivo timeout fallback, scheduled outbound).

The `.env` is never baked into the image (`.dockerignore` excludes it). `docker-compose.yaml` in the project builds and runs the app locally (`docker compose up -d --build`); the VM uses `docker run` as shown above.

## Project Structure

```text
app/
├── agent/          # LangGraph graphs: identity, intake, booking, reminders, shared rules, prompts, tools
├── models/         # SQLAlchemy models (patients, care episodes, surgery plans, call logs, callbacks,
│                   #   call summaries, appointments, patient bookings, inbound inquiries)
├── routes/v1/      # chat.py (text testing), appointments.py (admin), staff.py (dashboard API incl. bookings),
│                   #   inbound/ and outbound/ (Plivo and Twilio webhooks)
├── services/       # inbound, outbound (scheduler, calls) and shared logic
│                   #   (patient_bookings, caller_decisions, patient_context, stages, instructions, ...)
├── speech/         # Speech-to-text and text-to-speech providers (Sarvam, Bodhan) and the audio cache
├── telephony/      # Phone provider adapters (Plivo, Twilio)
├── voice/          # Live call session: audio stream, barge-in, silence, transfer, hang-up, wrap-up
├── scripts/        # Development scripts (demo sheet, test patients, simulate a call, voice tests)
├── utils/          # Shared helpers
├── config.py       # Application settings (.env)
├── database.py     # asyncpg pool + SQLAlchemy session
└── main.py         # FastAPI entry point, startup checks, health check

dashboard/          # Legacy built-in dashboard HTML (served at /dashboard/); current UI is IHS-Voice-Dashboard
data/               # Doctor-approved JSON content (clinic info, doctor answers, emergency rules, fixed replies)
demo_data/          # Sample Excel sheet for reminder calls
docs/               # Project guides
migrations/         # Alembic migrations (the only way the schema changes; head a9c3e5f17b62)
tests/              # Offline tests + DB integration tests (run_all.py)
FUTURE_APPOINTMENT_MANAGEMENT.md notes kept with the project
.env                # Local secrets (do not commit)
.env.example        # Environment-variable template
alembic.ini         # Alembic config (the database URL comes from .env, not from this file)
requirements.txt    # Python dependencies
Dockerfile
docker-compose.yaml
```

## Development Notes

- Emergency detection is plain Python in `app/agent/shared/rules.py`. The LLM never decides emergencies alone.
- Spoken replies must not contain emojis. Emojis are used only in logs, doctor alerts and API messages.
- A database or LLM failure must never crash a live call. The caller hears an approved fallback line. If the appointment lookup fails, the bot says it cannot check and staff should be contacted — never "no appointment".
- Do not claim an appointment is booked unless a row exists in `patient_bookings` with `status='confirmed'` for that patient and stage. A preferred day and time from a caller is only a request, saved in `inbound_inquiries.preferred_*` and `callbacks.preferred_slot`. The `appointments` table is for reminder appointments only; reminders are never treated as confirmed bookings.
- The voice agent does not check availability or book appointments. Staff manage bookings manually in the dashboard (patient profile or Calendar); booking APIs are staff-only.
- If a caller repeats a date/time, repeat it back and re-ask attendance — never assume a reschedule from a repeat alone. Explicit reschedule phrases still win.
- Consent: `reminder_consent` is the single permission for reminder calls; legacy `call_opted_out` stays as a mirror. Any opted-out patient remains blocked everywhere.
- Age verification (all inbound/outbound stages): verify with name + age only; the bot never asks for or speaks date of birth. Tolerance is ±1 year, age is read back once, two mismatches end with a callback offer and no private details. Store `age` + `age_recorded_on` and optional `date_of_birth`; DOB is authoritative when present, and existing DOB-only patients get their age calculated from it. In the dashboard, adding/editing a DOB recalculates and stores the age; profile shows `Age: 22 (approx., recorded Dec 2026)` + `DOB: Not added` before DOB and `Age: 22` + `DOB: 05/12/2004` after.
- Voicemail before identity verification must never receive appointment details; the attempt is recorded and the call ends.
- The agent must not promise a receptionist transfer or a callback unless it has been saved.
- New database columns must be nullable or have a default, because production tables already hold rows.
- `LOG_TRANSCRIPTS=true` writes what callers say into the logs. Use it for testing only and switch it off in production.
- Test urgent-call routing and fallback behavior before connecting a real clinic phone number.

## Roadmap

- [x] Phase 1: text agent with verification, emergency rules, callbacks and summaries
- [x] Phase 2: Plivo inbound calls, receptionist transfer with fallback, call recording, per-call inquiry records
- [x] Phase 3: natural streaming voice (Sarvam speech-to-text and text-to-speech, LLM) in Odia, Hindi and English
- [x] Outbound appointment-reminder calls from an Excel sheet
- [x] Staff dashboard for follow-up (approve / decline)
- [x] Alembic migrations and Docker deployment on the VM behind nginx and HTTPS
- [x] Multi-stage clinic flow (OPD / Pre-Op / Post-Op) with care episodes and surgery plans
- [x] Outbound consent unify migration + single consent checkbox; opt-outs blocked everywhere
- [x] 24-hour calling window defaults, Plivo timeout hangup fallback, voicemail handling, date-repeat fix
- [x] Staff-confirmed appointment management (backend + patient profile UI) and React Calendar page wired to real APIs
- [x] Age-based verification (name + age, never DOB) across inbound and outbound flows, new greeting, separate age storage with optional DOB
- [ ] Doctor approval of `data/emergency_rules.json` and the clinic data files
- [ ] Plivo signature validation switched on
- [ ] Appointment duration/overlap handling; AI availability check and booking; convert existing reminders to bookings (if wanted)
- [ ] Per-user login for the dashboard (today it is a single shared admin key)
- [ ] WhatsApp/SMS doctor alerts, PDF summaries
- [ ] Data retention policy and recording storage

## Status

Running on an AWS VM with real phone calls (inbound and outbound). The latest changes (age-verification with name + age, new greeting, optional DOB with auto-recalculated age, confirmed appointments + Calendar page, consent unify, 24-hour calling defaults, voicemail handling, date-repeat fix, Plivo timeout fallback) are built and tested locally; deploying them requires the VM migration to **`a9c3e5f17b62`**, recreating `ihs-voice` after updating `/ihs/voice/.env`, and redeploying `ihs-voice-dashboard`. The items above marked open are still to do before a full clinic rollout.
