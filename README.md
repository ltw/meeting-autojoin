# meeting-autojoin

Watches macOS Calendar.app. ~60 seconds before a meeting with a Zoom or Meet link, pops a notification. Click it to join. Skips if you're idle >3 min.

Reads events via EventKit, so whatever calendars you have in Calendar.app (Google, iCloud, Exchange) are visible. No OAuth, no GCP project.

## Setup

**1. Make sure your work Google calendar is in Calendar.app.** System Settings → Internet Accounts → Google → add account, toggle Calendars on.

**2. Python env.**

```
cd ~/projects/mine/meeting-autojoin
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

**3. First run (triggers Calendar permission prompt).**

```
.venv/bin/python meeting_autojoin.py
```

Approve the prompt. Ctrl-C when you see "started".

If you missed the prompt: System Settings → Privacy & Security → Calendars → enable Python.

**4. Install as launchd agent.**

```
cp com.lucas.meeting-autojoin.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.lucas.meeting-autojoin.plist
```

Logs at `~/Library/Logs/meeting-autojoin.log`.

## Knobs

Edit constants at the top of `meeting_autojoin.py`:

- `FIRE_WINDOW_SECONDS` (default 90): how early to prompt before start.
- `IDLE_THRESHOLD_SECONDS` (default 180): skip prompts if idle longer than this.
- `NOTIFIER_TIMEOUT_SECONDS` (default 60): how long the notification sits before auto-dismissing.
- `POLL_INTERVAL_SECONDS` (default 30): how often to check.

## Uninstall

```
launchctl unload ~/Library/LaunchAgents/com.lucas.meeting-autojoin.plist
rm ~/Library/LaunchAgents/com.lucas.meeting-autojoin.plist
```

## Caveat: launchd + TCC

macOS permission grants attach to the binary that asked. The first run (step 3) grants Calendar access to `.venv/bin/python`. launchd runs the same binary, so the grant carries over — but if you recreate the venv, you'll need to re-approve. If the agent stops working after a venv rebuild, check System Settings → Privacy & Security → Calendars.
