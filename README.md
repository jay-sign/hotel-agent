# Hotel Agent

A Python program that runs a shift in the hotel simulator. It checks guests into clean, suitable rooms, queues cleaning and repairs, and replies to guest messages. You can see what it’s doing in the terminal and step in when the simulator posts a notice.

## Set up on Windows

Use Python 3.10 or newer. Extract the ZIP, open PowerShell in the project folder, and run:

```powershell
.\setup.cmd
```

Setup creates a `.venv` and installs the dependencies. Open the included `.env` file and paste your key from the assessment page after `HOTEL_API_KEY=`. The default Gemini Web model is set to `auto`. Keep `.env` out of GitHub and out of your screen recording. If you leave the key blank, the agent prompts for it when you start a hotel run.

Check Gemini before starting the hotel timer:

```powershell
.\run.cmd --check-ai
```

This uses two fictional examples. It doesn’t need the hotel API key or start a simulation.

## Start a hotel day

Click **Start a practice day** on the assessment page, then immediately run:

```powershell
.\run.cmd
```

Leave the terminal open. At the end, compare the assessment score with the terminal output. Use the same command after starting your final day on the assessment page. If you need to run without Gemini, use `.\run.cmd --rules-only`.

### macOS or Linux

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python hotel_agent.py --check-ai
```

Fill in `.env`, start the day on the assessment page, then run `.venv/bin/python hotel_agent.py`. If you’re using a Git checkout that lacks `.env`, create it in the project folder with two lines, `HOTEL_API_KEY=` and `HOTEL_GEMINI_MODEL=auto`. A nonempty environment variable takes precedence over the file. You can also pass `--gemini-model` to change the model for a single run.

## When a notice comes in

The terminal prints the full notice. Read it before acting, since the simulator can give a different instruction in the final run. For example, if a notice takes the third floor out of use, `hold-floor 3` stops automatic assignments there. Any guests already on the floor stay where they are until you explicitly move them.

| Command | What it does |
| --- | --- |
| `help` | List the available commands. |
| `notice` | Show the latest notice again. |
| `status` / `rooms` | Check the hotel time, active work, Gemini usage, or room availability. |
| `hold 304` / `release 304` | Pause or resume automatic assignments to room 304. |
| `hold-floor 3` / `release-floor 3` | Do the same for a whole floor. |
| `assign BOOKING_ID 102` | Assign or move a booking to room 102 if the room is suitable. |
| `clean 304` / `repair 304` | Start an eligible cleaning job or queue a repair. |
| `quit` | Stop the local program. The simulator may keep running. |

Holds only last while the program is running. If you restart it, reapply any holds that still matter.

## How it makes decisions

The program follows the simulator’s event feed because the booking report can be an hour behind hotel time. It checks room size, cleanliness, and accessibility before assigning a room, and saves first-floor rooms for guests who need step-free access when possible. It tracks two cleaners and one repair person and uses the hotel clock for job timing and deadlines.

A message like “The shower is broken and I’d like my money back” has two parts. Gemini can flag both the room problem and the refund request. Python queues the repair, escalates the refund for a manager to review, and sends a reply without promising money back.

`hotel_tools.py` defines the two tools for booking comments and guest messages. `hotel_ai.py` registers them with Agent Lib and runs Gemini Web in the background. Gemini receives a short excerpt of the simulated guest text, with common contact details removed where possible. Room assignments and calls to the hotel API stay in `hotel_agent.py`.

If Gemini is slow or unavailable, the agent falls back to local rules so the shift can continue.

## Tests

Run these from the project folder with your virtual environment's Python.

```sh
python -m unittest -v
```

The local tests cover room matching, message handling, and a simulated day against a mock API. The live Gemini check has returned valid results for both custom tools. Run a practice day to verify behavior and scoring against the actual hotel API.
