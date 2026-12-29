# Plan A — session handover

## Scope and status

- Local backend: `C:\Users\TUF\Freelance\Orthopedic-AI-Voice-Agent-v3`
- Local dashboard: `C:\Users\TUF\Freelance\IHS-Voice-Dashboard`
- The user asked to work with these local folders and not to switch branches.
- This session made targeted Plan A changes to the backend. It did **not** implement the Plan B streaming architecture.
- Plan A is **not complete**: the latest intake change needs a real-call test, several conversation and safety issues remain, and sub-two-second replies are not guaranteed.
- Do not reset or delete local or VM databases. Local and deployed configuration, data and code can differ.
- Earlier handover provided by the user: `C:\Users\TUF\Downloads\PLAN_A_SESSION_NOTES.md`.

## Existing new-caller flow

1. Plivo connects; the cached greeting plays with greeting protection.
2. The agent collects name and age, confirms both, handles corrections and asks for an optional location.
3. For each utterance, VAD waits for speech to end, Sarvam transcribes, and the inbound graph checks urgency before routing.
4. The intake agent extracts and saves the injury, onset, severity and prior treatment. It asks for missing information.
5. Booking flow handles transfer, appointment requests, callback requests, questions and goodbye.
6. Callback time is a **staff task**, not an automatic outbound call or a confirmed appointment.
7. After call handling, the system generates a summary and doctor alert. Stream closure or an accepted hangup request alone does not confirm that the provider call ended.

## Changes made during this session

### Latest safety and flow fixes

- After the booking offer, the reported clear Odia “yes, I want to book an appointment now” phrase and selected clear English/Hindi booking or assistant requests route to the assistant when the clinic is open. Unavailability, refusals, questions and ambiguous wording retain their safeguards. Offline booking tests pass; a controlled Plivo call is still required.
- Patient/recovery concerns and callbacks now use English-first AI translation, including Romanized speech. Original text remains available, failures show the original with a warning, and staff must verify translations before clinical decisions. Deploy both dashboard and backend for the updated UI and prompt.
- The local Plivo handoff code has a separate `PLIVO_TRANSFER_API_TIMEOUT_SECONDS` setting (default **10 seconds**) and treats a timeout as unknown rather than automatically failed. It does not blindly retry the transfer POST; provider status can later update an unknown transfer. Pending silence/filler tasks are cancelled when a stream ends.
- Transfer API operation timing was added. Focused tests cover an accepted request, one POST on timeout, neutral fallback, confirmed rejection, delayed success, failed handoff, preservation of other callback tasks and stream-task cleanup.
- **Handoff ordering is not yet verified with Plivo:** the current code still awaits the transfer API response before closing the WebSocket. A timeout or a real transfer can race with stream closure or later callbacks. Do not claim the recurring timeout is fixed until controlled, consented Plivo calls and provider events confirm it.
- Fixed premature inbound goodbye matching: a sentence containing new treatment details and “nothing else” now goes through intake instead of matching a closing substring. A standalone ambiguous “nothing else” after a treatment question is also processed as an answer; an explicit goodbye can still end the call.
- Follow-up closing now recognizes the additional Odia goodbye variants seen in the user's logs. Closing-only recognition rejects mixed questions or new symptom details.
- These closing changes passed **68 focused tests**; the bundled-reply offline runner reported **193 passes across 14 files**. They are local changes and require a backend rebuild/redeploy and controlled real-call verification.
- For the reported saved-patient call, clearly recognized **single-purpose public clinic-address questions** now use the active clinic configuration directly instead of calling the model or creating an intake callback. Mixed or uncertain questions still follow the normal path; private appointment information still requires verification.
- The reported short Punjabi-script closing transcript is recognized, and a standalone `Hello`/`Hi` outside identity/booking routes to a fixed reply in the active call language rather than an AI-generated greeting.
- Immediately after successful inbound identity verification, multi-piece speech is prepared before the first piece is sent, reducing synthesis-related gaps in verified appointment replies. **Trade-off:** first audio may start later. This does not guarantee gap-free playback over the network. A failed preparation uses an approved fallback unless the caller has interrupted.
- After these changes, **78 focused offline tests passed** and the bundled-reply runner reported **193 passes across 14 files**. A new real call and recording are needed to verify audible continuity and latency.
- Added conservative fast parsing for the logged mixed-language age phrases and a clear Punjabi-script confirmation. The raw Sarvam transcription is unchanged; `hmm` alone is still ambiguous.
- Acknowledgements accompanying a clinic question or an unrelated mixed statement no longer automatically imply transfer; explicit transfer requests remain supported. Added the logged “Oh, thank you” goodbye variant.
- Expanded the narrow, validated onset-duration fast path for another observed phrase. Explicit model rejection, urgent turns, new details, failed saves and ambiguous replies still use the normal path.
- Latest run after these changes: **67 focused tests passed**, and the bundled-reply offline runner reported **193 passes across 14 files**. No real-call timings are available for these changes.
- Internal tool-call or JSON-like model output is now blocked before spoken-reply logging and TTS. Text pretending to be a tool call is not executed; a safe fallback is used. Genuine structured tool calls remain supported. This still needs a real-call test.
- `app/agent/shared/rules.py` now preserves Unicode letters and combining marks, ignores empty normalized rules, and matches configured whole phrases. Offline tests cover English, Hindi and Odia rules and emergency-first routing. **This does not supply or approve a clinical emergency phrase list**; active database rules and real-language coverage still require clinical review.
- Booking no longer treats the specific ambiguous “went outside” acknowledgement as transfer consent. A mixed appointment/callback time is clarified rather than silently treated as one or the other. A clear appointment request with a time can be preserved as a request; it is not a confirmed booking.
- Follow-up closing recognizes the reported Odia and Punjabi-script transcripts; simple negative phrases no longer automatically end the call when extra symptom details are present.
- A narrow routine-onset fast path accepts an unambiguous duration answer only after the matching question and successful save. Explicitly rejected, urgent, unclear or corrective turns retain normal routing. This optimization needs a real-call test.
- After these fixes, **69 focused offline tests passed**, and the bundled-reply runner reported **192 passes across 14 files**. The deliberate error and retry logs in the test output are from mocked failure-path tests.

### Speech cache, prewarming and timing

- `app/speech/factory.py`: concurrent requests for the same **fixed** audio use a per-key lock and recheck the cache before synthesis. Patient-specific replies are not added to the fixed cache.
- Cache keys include provider, voice/model settings, language and text. Sarvam temperature was added to the voice identifier. This key change can require previously cached audio to be generated again.
- `app/routes/v1/staff.py`: a fixed-reply save or rollback wakes the local prewarm worker. Other workers still depend on their normal refresh/polling.
- `app/speech/cache.py` and `app/speech/factory.py`: fixed intake, new-caller location, follow-up clarification and callback questions are eligible for caching/prewarming. Personalized name/age confirmations are not.
- Added separate Sarvam HTTP, speech-operation, VAD, graph, snapshot, first-reply and preparation logs. HTTP timing is included within the provider operation; graph timing is included within agent timing. **Do not add overlapping timings together.**
- First-reply timing is logged after VAD completion; add the separately logged VAD end-silence duration when estimating time from the caller finishing speech. The first-audio timestamp is taken at the send path, not proof of when audio was heard on the handset.
- Filler can play while processing is underway. It may improve perceived waiting, but does not make the substantive reply ready sooner.

### New-caller identity

- `app/agent/shared/age.py`: added fast recognition for some clear Odia age and yes/confirmation phrases. Bare `hmm` remains ambiguous and is not accepted as identity confirmation.
- `app/speech/audio_utils.py` and `app/voice/session.py`: accept shorter speech at the new-caller name/age confirmation step while the bot is not speaking. The normal threshold remains elsewhere. This needs noise and short-answer testing on real calls.
- `app/agent/identity/lookup.py` and `app/agent/identity/nodes.py`: explicit self-introductions with a clearly structured **two-to-four-part Latin-script name** can skip OpenAI. Single names, Odia-script names, uncertain text, combined name/age and corrections still use the existing extraction path. Confirmation/correction remains required.
- Identity extraction logs now show the OpenAI operation time separately. Logs do not include the extracted name in that timing line.
- Known limitation: transcripts such as `Amar age hela 23` and `ମୋ age ହେଲା 23` were not recognized by the existing fast age parser and still caused an OpenAI call in the observed tests.

### Goodbye and callback wording

- `app/agent/booking/extractors.py` and `app/agent/booking/nodes.py`: recognize certain explicit closing phrases even when the flow is waiting for more detail. New concerns, corrections and questions must not be dropped.
- This fixed specific repeated-question cases in offline tests, but subsequent live calls still exposed other unrecognized multilingual goodbye phrases. The general goodbye loop is **not fully resolved**.
- The callback prompt was made more natural in English, Hindi and Odia and refers to the caller's **request**, not a confirmed appointment. The revised prompt was added to the fixed-audio cache and prewarm list; it still needs real-call verification.

### Intake fast path

- Existing behavior already saved routine intake details and skipped the second AI call when `simple_intake_update=true` and safety checks allowed a fixed next question.
- `app/agent/intake/tools.py`, `app/agent/intake/prompts.py` and `app/agent/intake/fast_questions.py`: the first AI call can also suggest `next_intake_field`.
- The suggestion is accepted only after a successful save, when it agrees with the first missing field in the saved result and passes existing checks for routine urgency, requests, corrections, appointment intent and tool-call consistency. An explicitly false `simple_intake_update` is not overridden.
- If checks fail, the graph retains the normal second AI call. A successful route logs `fast path: saved record verified`.
- This is not a general removal of the second AI call. Urgent, uncertain or complex descriptions may still need it. The model must also actually return a valid suggestion.

## What the real-call logs showed

These are individual examples, not controlled before/after benchmarks. No new latency results exist for the latest suggested-field change.

- Greeting first audio: approximately **0.1–0.3 s** after stream start.
- Earlier VAD was **0.6 s**; later user-provided logs showed **0.4 s**. Confirm the effective settings of the process being tested after a restart.
- One name turn: OpenAI identity extraction **3.11 s**, graph **3.17 s**, and first reply **4.1 s after VAD completion**. The speech transcript was Odia script, so the Latin-name fast path did not apply.
- Another name turn: a single Latin name went to OpenAI because the fast path requires a more explicit multi-part name. OpenAI took **2.82 s**.
- One missed mixed-language age phrase used OpenAI for **3.46 s**, followed by **1.02 s** dynamic TTS.
- A clear confirmation used rules and cached audio: approximately **0.3 s after VAD completion**.
- A complex injury turn used AI **2.41 s + 1.66 s**, with graph **4.16 s** and first reply **5.3 s after VAD completion**. A later turn had a **5.22 s graph** and first reply **6.4 s after VAD completion**. These paths were not considered safe for the existing simple fast path.
- Observed snapshots were typically **0.02–0.04 s**. This is not a database query-plan audit.
- Some STT transcripts used unexpected scripts or missed spoken information; without the original audio, do not infer exactly what was said. Name confirmation and correction are important.
- An unavailable/outside phrase was once interpreted as agreement to transfer. Plivo attempted a transfer, but connection was not confirmed. Another call requested an appointment time and was routed to a callback question. Targeted code fixes now have offline coverage; both need another live test.
- A caller's clear goodbye was missed in a later multilingual call and the bot repeated a question. This remains open.
- Summary content must be checked against the source conversation; do not assume inferred medical details are correct.

## Tests run

- After the suggested-field change: **53 focused unittest tests passed**.
- The bundled-file offline runner reported **187 passes across 14 files**. Its own per-file count does not count unittest-style tests in every file; use the runner's output rather than interpreting `0 passed` as a failure.
- After the final fast-path logging addition, **18 fast-intake tests passed**.
- Earlier, with the local database-sourced replies, two offline files failed on reply-content assertions; they passed with `BOT_CONFIG_SOURCE=file`. This does not verify the content of the VM database.
- These are offline results. No live call has yet validated the latest suggested-field routing or the revised callback audio.

## Remaining work and safety checks

1. Restart the backend, wait for fixed-audio prewarming, and test the new callback prompt and suggested-field intake route. Check for the verified fast-path log and count actual AI calls.
2. Live-test the fixed unavailable-now/transfer and appointment-versus-callback intent cases, including mixed-language variants. Never treat a callback as a confirmed appointment.
3. Live-test the updated goodbye handling and continue checking that new questions, corrections and symptoms are not suppressed.
4. Improve name and mixed-language age handling while preserving identity confirmation, refusals and corrections. Benchmark any alternative model for both accuracy and latency before changing models globally.
5. Validate active database emergency phrases and emergency handling with a clinician. Unicode matching is fixed, but matches depend on the configured phrases and are not guaranteed to cover linguistic variants. Bundled rules are labelled placeholders requiring doctor review.
6. Check frequently used database queries and actual query plans before adding indexes. No index migration was added in this session.
7. Test genuine interruptions, background noise and short confirmations; preserve greeting protection.
8. Validate saved injury details, callback/team tasks, summaries, doctor alerts, transfer failure and actual Plivo call-end status.
9. Compare multiple real calls using the same timing boundaries. Redact names, phone numbers, transcripts, call IDs and secrets before sharing logs.

## Configuration and deployment cautions

- `VAD_END_SILENCE_MS=400` was observed in a later call. Shorter silence can reduce delay but can cut off callers who pause; test before retaining it.
- Keep `hmm` ambiguous; do not silently confirm identity from it.
- Fixed audio cannot eliminate OpenAI inference or personalized TTS. Do not cache patient-specific responses as fixed prompts.
- Changes to `.env` or Python code require restarting/recreating the relevant process or container. Local settings do not automatically update a VM.
- A faster model was discussed as a benchmark candidate, but this session did **not** establish that another model is faster or accurate enough for Odia names. Recent logs do not identify the active model.
- Never put credentials in this document. Rotate credentials previously shared in chat.
