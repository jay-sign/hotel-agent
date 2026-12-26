# Hotel Agent

A Python hotel operations agent that runs a full simulated shift (`06:00–22:00`) against the Azzurro Hotels API. It combines **Gemini Web** (background NLP interpretation of guest messages, booking comments, and mid-day notices) with **deterministic Python rules and optimal matching** so hard constraints, SLAs, rate limits, and refund policies are never left to chance.

## Quick Start (Windows)

Requires Python 3.10 or newer.

```powershell
.\setup.cmd
```

`setup.cmd` finds a real Python 3.10+ install (skipping the Windows Store stub if needed), creates `.venv`, installs dependencies, and creates `.env` if missing. Open `.env` and paste your key after `HOTEL_API_KEY=`. Keep `.env` out of Git and screen recordings.

Test all three Gemini Web tools before starting a run:

```powershell
.\run.cmd --check-ai
```

Start a new hotel day (safe to start right before or after clicking Start on the assessment page — it waits quietly on `HTTP 409` until the day goes live):

```powershell
.\run.cmd --fresh
```

If you edit code and restart **in the middle of a running day**, run without `--fresh` so it resumes `.hotel_state.json` (preserving already-replied messages, waiting guests, repairs, and holds):

```powershell
.\run.cmd
```

Other flags:
- `--rules-only`: run strictly with local deterministic rules (no Gemini calls).
- `--gemini-model hydrogen`: override `HOTEL_GEMINI_MODEL` for a single run (faster warm calls on anonymous routing).

### macOS / Linux

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python hotel_agent.py --check-ai
.venv/bin/python hotel_agent.py --fresh
```

## Architecture

- **`hotel_agent.py`**: Rate-limited API client (`4 req / 1.03s`, well under `5 req/s`), paginated `/bookings?page=1..N` loader with per-page `503` retry, live `/events` cursor with deduplication, atomic `.hotel_state.json` checkpointing verified by day signature, full timestamped `run_*.log` X-ray logs, clean `HTTP 410` shutdown, and interactive crisis CLI.
- **`policy.py`**: Negation-aware two-tier message policy (unambiguous critical emergencies/refunds override AI; ambiguous traps like `"slippers"` and `"no refund needed"` defer to Gemini), strict anti-promise refund guard, booking comment parsing (`step_free`, `avoid_floors`, `avoid_rooms`, soft `"low floor"`, `children`/extra beds), scarcity-aware room costs protecting both floor 1 and scarce family rooms, and globally optimal SPFA min-cost max-flow assignment (`choose_assignments`).
- **`hotel_tools.py`**: Three strictly validated tool schemas — `report_guest_message`, `report_booking_comment`, and `report_hotel_notice`.
- **`hotel_ai.py`**: Background `GeminiAdvisor` using one dedicated single-tool `Agent` per task, persistent per-worker `WebSessionState` reuse (avoids re-bootstrapping `/app` on every call), hard timeout cancellation via `agent.cancel()`, priority queueing (`notice > urgent message > normal message > booking`), boilerplate comment skipping, PII/key redaction, and latency metrics.
- **`hotel_config.py`**: Loads `HOTEL_API_KEY` and `HOTEL_GEMINI_MODEL` from env vars or `.env` (key masked from `repr`).

## Mid-Day Notice Commands

When a `notice` arrives, the terminal rings, prints the notice, and runs `report_hotel_notice` in the background to suggest ready-to-paste commands:

| Command | What it does |
| --- | --- |
| `prep-rooms 202 305 [--no-clean] [--until 17:42]` | One-step hold + optimal guest relocation + priority-clean (bypasses holds immediately once vacant). |
| `evacuate-floor 3 [--clean] [--until 18:00]` | Hold floor 3, relocate all staying guests validly, optionally priority-clean. |
| `hold 304` / `release 304` | Block/resume arrivals & cleaning on room 304. |
| `hold-until 304 17:42` / `hold-floor-until 3 18:00` | Hold with automatic release at a hotel time. |
| `hold-assign 304` / `hold-assign-floor 3` | Block new arrivals only (keeps cleaners working). |
| `hold-clean 304` / `hold-clean-floor 3` | Block cleaning only. |
| `max-cleaners 0\|1\|2` | Cap concurrent cleaners if one is unavailable. |
| `pause-repairs` / `resume-repairs` | Pause/resume automatic repairs. |
| `assign BOOKING_ID 102` | Manually assign or move a booking if suitable. |
| `clean 304` / `repair 304` | Start an eligible cleaning job or queue a priority repair. |
| `reply MSG_ID --topics a,b --escalate true\|false "text"` | Send a custom validated reply (anti-promise guard enforced). |
| `status` / `rooms` / `bookings` / `notice` / `help` / `quit` | Inspect live state, holds, AI metrics, or stop cleanly. |

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest -v
```

Covers config loading, tool validation, prompt-injection defense, false-positive traps (`"slippers"`, `"no refund needed"`), scarcity-aware SPFA 20×20 matching, paginated `/bookings`, `am/pm` parsing, `HTTP 503` reply retry, `HTTP 410` shutdown, `prep-rooms` + priority-clean, timed holds, waiting-for-day startup, and checkpoint recovery.
