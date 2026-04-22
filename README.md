# meeting-autojoin

Background agent that pops a modal dialog before Zoom/Meet calls start. Click Join, the meeting opens. Skips prompts when you're idle.

Reads events via EventKit, so it sees whatever Calendar.app sees (Google, iCloud, Exchange). No OAuth.

## Setup

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python meeting_autojoin.py
```

Approve the Calendar permission prompt. Ctrl-C once you see `started`.

Then install the launchd agent:

```
./install.sh
```

`LABEL=com.github.you.meeting-autojoin ./install.sh` to customize the label.

Logs land at `~/Library/Logs/meeting-autojoin.log`.

## Config (optional)

By default every calendar Calendar.app has is watched — including noisy ones like Holidays and Birthdays. To restrict:

```
.venv/bin/python meeting_autojoin.py --list-calendars
```

Drop the JSON lines you want into `~/Library/Application Support/meeting-autojoin/config.json`:

```json
{
  "allowed_calendars": [
    {"title": "Work"},
    {"title": "Personal", "source": "iCloud"}
  ]
}
```

`source` only needed to disambiguate duplicates.

## Uninstall

```
launchctl unload ~/Library/LaunchAgents/meeting-autojoin.plist
rm ~/Library/LaunchAgents/meeting-autojoin.plist
```
