#!/usr/bin/env python3
import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlparse

from EventKit import (
    EKEventStore,
    EKEntityTypeEvent,
    EKAuthorizationStatusFullAccess,
    EKParticipantStatusPending,
    EKParticipantStatusAccepted,
    EKParticipantStatusTentative,
)
from Foundation import NSDate, NSRunLoop

CONFIG_DIR = Path.home() / ".config" / "meeting-autojoin"
CONFIG_FILE = CONFIG_DIR / "config.json"
CACHE_DIR = Path.home() / ".cache" / "meeting-autojoin"
STATE_FILE = CACHE_DIR / "fired.json"

FIRE_WINDOW_SECONDS = 90
QUERY_LOOKBACK_SECONDS = 30
QUERY_LOOKAHEAD_BUFFER_SECONDS = 60
MISSED_MEETING_GRACE_SECONDS = 60
IDLE_THRESHOLD_SECONDS = 180
NOTIFIER_TIMEOUT_SECONDS = 60
POLL_INTERVAL_SECONDS = 30
ACCESS_REQUEST_TIMEOUT_SECONDS = 300
STATE_TTL_SECONDS = 24 * 3600
LOG_EVERY_N_TICKS = 20

JOINABLE_STATUSES = {
    EKParticipantStatusPending,
    EKParticipantStatusAccepted,
    EKParticipantStatusTentative,
}


ZOOM_URL_RE = re.compile(
    r"https://[\w.-]*zoom\.us/j/\d+(?:\?[A-Za-z0-9_\-.&=%~+]+)?"
)
MEET_URL_RE = re.compile(r"https://meet\.google\.com/[a-z]{3,}-[a-z]{3,}-[a-z]{3,}")
TRAILING_PUNCTUATION = ".,;:!?)]}'\""


class Meeting(NamedTuple):
    platform: str
    url: str


def log(msg):
    print(f"[{datetime.now().isoformat(timespec='seconds')}] {msg}", flush=True)


def request_access(store):
    # Spins the current thread's run loop; assumes main thread. launchd runs
    # the script on the main thread, which is why this works.
    granted = False
    finished = False

    def handler(g, _error):
        nonlocal granted, finished
        granted = bool(g)
        finished = True

    if hasattr(store, "requestFullAccessToEventsWithCompletion_"):
        store.requestFullAccessToEventsWithCompletion_(handler)
    else:
        store.requestAccessToEntityType_completion_(EKEntityTypeEvent, handler)

    deadline = time.time() + ACCESS_REQUEST_TIMEOUT_SECONDS
    while not finished and time.time() < deadline:
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.1))
    return granted


def ensure_authorized():
    store = EKEventStore.alloc().init()
    if EKEventStore.authorizationStatusForEntityType_(EKEntityTypeEvent) == EKAuthorizationStatusFullAccess:
        return store
    if not request_access(store):
        sys.exit("Calendar access not granted. Approve in System Settings → Privacy & Security → Calendars.")
    # Refresh the store so event queries pick up the freshly granted permission.
    store.reset()
    return store


def load_state():
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text())
    except json.JSONDecodeError:
        return {}


def prune_state(state):
    cutoff = time.time() - STATE_TTL_SECONDS
    for k in list(state):
        if state[k] <= cutoff:
            del state[k]


def save_state(state):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    prune_state(state)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE_FILE)


def idle_seconds():
    out = subprocess.check_output(
        ["ioreg", "-c", "IOHIDSystem"], text=True, stderr=subprocess.DEVNULL
    )
    match = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', out)
    if not match:
        return 0.0
    return int(match.group(1)) / 1_000_000_000


def zoom_https_to_scheme(url):
    url = url.rstrip(TRAILING_PUNCTUATION)
    parsed = urlparse(url)
    conf_id = parsed.path.rstrip("/").split("/")[-1]
    base = f"zoommtg://zoom.us/join?confno={conf_id}"
    return f"{base}&{parsed.query}" if parsed.query else base


def find_meeting_url(event):
    candidates = []
    url_obj = event.URL()
    if url_obj is not None:
        candidates.append(str(url_obj.absoluteString()))
    for field in (event.location(), event.notes()):
        if field:
            candidates.append(str(field))
    haystack = "\n".join(candidates)

    zoom = ZOOM_URL_RE.search(haystack)
    if zoom:
        return Meeting("Zoom", zoom_https_to_scheme(zoom.group(0)))
    meet = MEET_URL_RE.search(haystack)
    if meet:
        return Meeting("Meet", meet.group(0).rstrip(TRAILING_PUNCTUATION))
    return None


def should_attend(event):
    if not event.hasAttendees():
        return True
    for a in event.attendees() or []:
        if a.isCurrentUser():
            return a.participantStatus() in JOINABLE_STATUSES
    return True


def meeting_for(event, now_ts):
    start_ts = event.startDate().timeIntervalSince1970()
    seconds_until = start_ts - now_ts
    if seconds_until > FIRE_WINDOW_SECONDS or seconds_until < -MISSED_MEETING_GRACE_SECONDS:
        return None
    if not should_attend(event):
        return None
    return find_meeting_url(event)


def prompt_and_join(title, meeting):
    log(f"prompting for {meeting.platform}: {title}")
    script = (
        f"display dialog {json.dumps(title)} "
        f"with title {json.dumps(f'Join {meeting.platform}?')} "
        f'buttons {{"Skip", "Join"}} default button "Join" '
        f"with icon note giving up after {NOTIFIER_TIMEOUT_SECONDS}"
    )
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True,
            timeout=NOTIFIER_TIMEOUT_SECONDS + 10,
        )
    except subprocess.TimeoutExpired:
        log("dialog hung past timeout, giving up on this meeting")
        return
    stdout = result.stdout
    if "gave up:true" in stdout:
        log("dialog timed out, skipped")
    elif "button returned:Join" in stdout:
        log(f"joining: {meeting.url}")
        subprocess.run(["open", meeting.url], check=False)
    else:
        log(f"skipped (output={stdout.strip()!r})")


def load_config():
    if not CONFIG_FILE.exists():
        return {}
    try:
        return json.loads(CONFIG_FILE.read_text())
    except json.JSONDecodeError as e:
        log(f"config parse error: {e}; ignoring config")
        return {}


def _calendar_matches(cal, entry):
    if str(cal.title()) != entry["title"]:
        return False
    if "source" in entry and str(cal.source().title()) != entry["source"]:
        return False
    return True


def allowed_calendars(store, config):
    """Return calendars matching config['allowed_calendars'], or all if unset."""
    all_cals = list(store.calendarsForEntityType_(EKEntityTypeEvent))
    allowlist = config.get("allowed_calendars")
    if not allowlist:
        return all_cals
    return [c for c in all_cals if any(_calendar_matches(c, e) for e in allowlist)]


def fetch_events_in_window(store, config):
    start = NSDate.dateWithTimeIntervalSinceNow_(-QUERY_LOOKBACK_SECONDS)
    end = NSDate.dateWithTimeIntervalSinceNow_(FIRE_WINDOW_SECONDS + QUERY_LOOKAHEAD_BUFFER_SECONDS)
    predicate = store.predicateForEventsWithStartDate_endDate_calendars_(
        start, end, allowed_calendars(store, config)
    )
    return store.eventsMatchingPredicate_(predicate) or []


def check_auth_or_exit():
    if EKEventStore.authorizationStatusForEntityType_(EKEntityTypeEvent) != EKAuthorizationStatusFullAccess:
        log("calendar access lost, exiting for launchd restart")
        sys.exit(1)


def tick(store, state, config, tick_count):
    idle = idle_seconds()
    if idle > IDLE_THRESHOLD_SECONDS:
        if tick_count % LOG_EVERY_N_TICKS == 0:
            log(f"idle {idle:.0f}s, not prompting")
        return

    events = fetch_events_in_window(store, config)
    if tick_count % LOG_EVERY_N_TICKS == 0:
        log(f"heartbeat: {len(events)} event(s) in query window")

    now_ts = time.time()
    for event in events:
        event_id = str(event.eventIdentifier())
        start_ts = event.startDate().timeIntervalSince1970()
        state_key = f"{event_id}:{int(start_ts)}"
        if state_key in state:
            continue
        meeting = meeting_for(event, now_ts)
        if meeting is None:
            continue
        title = str(event.title() or "(no title)")
        prompt_and_join(title, meeting)
        state[state_key] = time.time()
        save_state(state)


def main():
    store = ensure_authorized()
    state = load_state()
    config = load_config()
    cals = allowed_calendars(store, config)
    scope = "(all calendars)" if not config.get("allowed_calendars") else [str(c.title()) for c in cals]
    log(f"started; watching {len(cals)} calendar(s): {scope}")
    tick_count = 0
    while True:
        check_auth_or_exit()
        try:
            tick(store, state, config, tick_count)
        except Exception as e:
            log(f"tick error: {e!r}")
        tick_count += 1
        time.sleep(POLL_INTERVAL_SECONDS)


def list_calendars():
    store = ensure_authorized()
    for c in store.calendarsForEntityType_(EKEntityTypeEvent):
        print(f'{{"title": {json.dumps(str(c.title()))}, "source": {json.dumps(str(c.source().title()))}}}')


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--list-calendars":
        list_calendars()
    else:
        main()
