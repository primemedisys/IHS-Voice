# AI Voice Architecture v3 — what changed and where it came from

**Files**

- `AI_Voice_Architecture_v3.html` — source (6 × A4 landscape, prints straight from Chrome)
- `AI_Voice_Architecture_v3.pdf` — exported with headless Chrome

**What was checked in the repo** (`Orthopedic-AI-Voice-Agent-v3`, current working tree, including the
uncommitted "new updates"; plus the sibling dashboard at `../IHS-Voice-Dashboard`)

- `README.md`, `docs/PLAN_A_SESSION_HANDOVER.md`, `docs/04_FULL_PROJECT_GUIDE.md`
- `app/main.py`, `app/config.py`, `app/routers/*`, `app/models/*`, `app/services/*`, `app/agents/*`
- `migrations/versions/*` (17 migrations; **actual head `e8c4d19a572b`** — add OPD visits)
- Dashboard `src/App.jsx`, `src/Sidebar.jsx` and the Clinic Desk views
- Deployment files (`docker-compose*.yml`, nginx config, deploy notes)

## Deltas vs v2 (page 6 of the PDF has the full table)

| Area | v2 | v3 (code) |
|---|---|---|
| Dashboard | one container, planned Doctor/Employee logins | two containers (backend `:8000`, dashboard `:8080→80`, network `ihs-voice-net`), single `ADMIN_API_KEY`, panel is a UI switch |
| Approved answers | JSON file `doctor_answers.json` on VM disk | live source is RDS `bot_config` (`BOT_CONFIG_SOURCE=db`), 30 s TTL, versioned saves + `bot_config_history`, one-click rollback |
| Reload on save | planned clear-memory-copy | built (version bump + TTL cache invalidation, prewarm optional) |
| Agent replies editor | not mentioned | 46 fixed replies (en/hi/or), placeholder validation, history + rollback |
| Care stages | single flow | OPD → Pre-Op → Post-Op, stage-specific prompts/scripts, **staff-only** stage changes |
| Identity | name + DOB | name + age ±1 year; DOB optional, never asked/spoken |
| Agent internals | one LangGraph agent, keyword match | split into identity/intake/booking/reminders/shared; rule-based urgency, fast paths, output guard, closing check |
| Scheduler | every 5 min, 10:00–19:00 IST | default poll 2 min, window 0–24 IST, 2–24 h before visit, 3 attempts / 30 min, 5 per run, 2 concurrent; bulk campaigns |
| Bookings | not mentioned | `patient_bookings` + event timeline, separate from reminder rows; staff confirm/change; bot never books |
| Speech | Sarvam STT/TTS, pre-saved lines | `saaras:v3` (codemix) + `bulbul:v3`, Bodhan adapter optional, pre-keyed TTS cache in Docker volume |
| Telephony | Plivo only | Plivo primary + Twilio adapter (`/answer`, `/hangup`), transfer → back-up number, receptionist handoff with resume, text-chat API |
| Deployment | ARM VM, backend image only | `linux/amd64`, images `primemedisysdocker/ihs:voice-v3` & `voice-dashboard`, Alembic head `e8c4d19a572b` |

## Still open / unchanged

No per-user RBAC (one shared admin key); doctor alerts are log-only (WhatsApp/SMS not built); no dedicated
"questions the bot could not answer" queue (they are stored as callbacks); goodbye recognition, multilingual
handoff ordering and end-to-end latency targets still need live verification.

## Note for the repo owner

`README.md` still says the Alembic head is `a9c3e5f17b62`. The migration chain in
`migrations/versions/` actually ends at `e8c4d19a572b` (add OPD visits). The doc uses the real head.

## Re-export PDF

```powershell
& "C:\Program Files\Google\Chrome\Application\chrome.exe" --headless=new --disable-gpu `
  --no-pdf-header-footer `
  --print-to-pdf="docs\architecture\AI_Voice_Architecture_v3.pdf" `
  "file:///C:/Users/TUF/Freelance/Orthopedic-AI-Voice-Agent-v3/docs/architecture/AI_Voice_Architecture_v3.html"
```
