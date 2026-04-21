# meeting-autojoin

macOS menubar-less background agent that prompts you to join Zoom/Meet calls just before they start. Click Join, Zoom/Meet opens. Ignores you if you're idle.

Reads events via EventKit, so whatever calendars Calendar.app shows (Google, iCloud, Exchange) are visible. No OAuth, no GCP project.

## Setup

**1. Make sure your calendars are in Calendar.app.** System Settings → Internet Accounts → add your Google / iCloud / etc., toggle Calendars on.

**2. Python env.**

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

**3. First run (triggers Calendar permission prompt).**

```
.venv/bin/python meeting_autojoin.py
```

Approve the prompt. Ctrl-C when you see `started`.

If you missed the prompt: System Settings → Privacy & Security → Calendars → enable Python.

**4. (Optional) Filter to specific calendars.** By default it watches every calendar the system sees, which includes noisy ones like Birthdays and Holidays. To restrict:

```
.venv/bin/python meeting_autojoin.py --list-calendars
```

Copy the JSON lines for the calendars you want into `~/.config/meeting-autojoin/config.json`:

```json
{
  "allowed_calendars": [
    {"title": "Work"},
    {"title": "Personal", "source": "iCloud"}
  ]
}
```

`source` is only needed to disambiguate when multiple calendars share the same title.

**5. Install as launchd agent.**

```
./install.sh
```

By default the agent is labeled `meeting-autojoin`. Override with `LABEL=com.github.you.meeting-autojoin ./install.sh`.

Logs at `~/Library/Logs/meeting-autojoin.log`.

## Knobs

Timing, idle threshold, and notification behavior are tunable constants at the top of `meeting_autojoin.py`.

## Uninstall

```
launchctl unload ~/Library/LaunchAgents/meeting-autojoin.plist
rm ~/Library/LaunchAgents/meeting-autojoin.plist
```

## Caveat: launchd + TCC

macOS permission grants attach to the binary that asked. The first run (step 3) grants Calendar access to `.venv/bin/python`. launchd runs the same binary, so the grant carries over — but if you recreate the venv, you'll need to re-approve. If the agent stops working after a venv rebuild, check System Settings → Privacy & Security → Calendars.
