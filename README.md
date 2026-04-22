# meeting-autojoin

For all the folks who love getting in the zone, and hate getting back out.

This is a background agent that keeps an eye on your Calendar.app and pops up a modal dialog before a Zoom or Google Meet call. You click Join, the meeting opens. It skips prompts if you're not currently active on your computer.

## Setup

```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python meeting_autojoin.py
```

Please make sure to approve the Calendar permission prompt, then Ctrl-C once you see `started`.

Then install the launchd agent:

```
./install.sh
```

`LABEL=com.github.you.meeting-autojoin ./install.sh` to customize the label.

Logs land at `~/Library/Logs/meeting-autojoin.log`.

## Config (optional)

By default every calendar Calendar.app has is watched — including (likely) meeting-less ones like Holidays and Birthdays. To restrict:

```
python meeting_autojoin.py --list-calendars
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

`source` is only needed to disambiguate duplicate calendar names.

## Uninstall

```
launchctl unload ~/Library/LaunchAgents/meeting-autojoin.plist
rm ~/Library/LaunchAgents/meeting-autojoin.plist
```
