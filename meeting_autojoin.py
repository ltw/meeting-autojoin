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
from Quartz import (
    CGEventSourceSecondsSinceLastEventType,
    kCGEventSourceStateHIDSystemState,
    kCGAnyInputEventType,
)

CONFIG_DIR = Path.home() / "Library/Application Support/meeting-autojoin"
CONFIG_FILE = CONFIG_DIR / "config.json"
CACHE_DIR = Path.home() / "Library/Caches/meeting-autojoin"
STATE_FILE = CACHE_DIR / "fired.json"

FIRE_WINDOW = 90
LATE_GRACE = 60
IDLE_MAX = 180
DIALOG_TIMEOUT = 60
POLL = 30
AUTH_TIMEOUT = 300
STATE_TTL = 24 * 3600

JOINABLE = {
    EKParticipantStatusPending,
    EKParticipantStatusAccepted,
    EKParticipantStatusTentative,
}

ZOOM_RE = re.compile(r"https://[\w.-]*zoom\.us/j/\d+(?:\?[A-Za-z0-9_\-.&=%~+]+)?")
MEET_RE = re.compile(r"https://meet\.google\.com/[a-z]{3,}-[a-z]{3,}-[a-z]{3,}")
TRAIL = ".,;:!?)]}'\""


class Meeting(NamedTuple):
    platform: str
    url: str


def log(msg):
    print(f"[{datetime.now().isoformat(timespec='seconds')}] {msg}", flush=True)


def request_access(store):
    granted = False
    done = False

    def handler(g, _error):
        nonlocal granted, done
        granted = bool(g)
        done = True

    if hasattr(store, "requestFullAccessToEventsWithCompletion_"):
        store.requestFullAccessToEventsWithCompletion_(handler)
    else:
        store.requestAccessToEntityType_completion_(EKEntityTypeEvent, handler)

    deadline = time.time() + AUTH_TIMEOUT
    while not done and time.time() < deadline:
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.1))
    return granted


def ensure_authorized():
    store = EKEventStore.alloc().init()
    if EKEventStore.authorizationStatusForEntityType_(EKEntityTypeEvent) == EKAuthorizationStatusFullAccess:
        return store
    if not request_access(store):
        sys.exit("no calendar access")
    store.reset()
    return store


def load_state():
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text())
    except json.JSONDecodeError:
        return {}


def save_state(state):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - STATE_TTL
    for k in list(state):
        if state[k] <= cutoff:
            del state[k]
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE_FILE)


def load_config():
    if not CONFIG_FILE.exists():
        return {}
    try:
        cfg = json.loads(CONFIG_FILE.read_text())
    except json.JSONDecodeError as e:
        log(f"bad config: {e}")
        return {}
    entries = cfg.get("allowed_calendars", [])
    good = [e for e in entries if isinstance(e, dict) and "title" in e]
    if len(good) != len(entries):
        log(f"dropped {len(entries) - len(good)} config entries missing 'title'")
    cfg["allowed_calendars"] = good
    return cfg


def idle_seconds():
    return CGEventSourceSecondsSinceLastEventType(
        kCGEventSourceStateHIDSystemState, kCGAnyInputEventType
    )


def zoom_to_scheme(url):
    url = url.rstrip(TRAIL)
    p = urlparse(url)
    conf_id = p.path.rstrip("/").split("/")[-1]
    base = f"zoommtg://zoom.us/join?confno={conf_id}"
    return f"{base}&{p.query}" if p.query else base


def find_meeting_url(event):
    url_obj = event.URL()
    if url_obj is not None:
        u = str(url_obj.absoluteString())
        if "zoom.us/j/" in u:
            return Meeting("Zoom", zoom_to_scheme(u))
        if "meet.google.com/" in u:
            return Meeting("Meet", u)

    haystack = "\n".join(str(f) for f in (event.location(), event.notes()) if f)
    zoom = ZOOM_RE.search(haystack)
    if zoom:
        return Meeting("Zoom", zoom_to_scheme(zoom.group(0)))
    meet = MEET_RE.search(haystack)
    if meet:
        return Meeting("Meet", meet.group(0).rstrip(TRAIL))
    return None


def declined(event):
    if not event.hasAttendees():
        return False
    for a in event.attendees() or []:
        if a.isCurrentUser():
            return a.participantStatus() not in JOINABLE
    return False


def allowed_calendars(store, entries):
    cals = list(store.calendarsForEntityType_(EKEntityTypeEvent))
    if not entries:
        return cals

    def matches(c, e):
        if str(c.title()) != e["title"]:
            return False
        return "source" not in e or str(c.source().title()) == e["source"]

    return [c for c in cals if any(matches(c, e) for e in entries)]


def fetch_events(store, entries):
    start = NSDate.dateWithTimeIntervalSinceNow_(-LATE_GRACE)
    end = NSDate.dateWithTimeIntervalSinceNow_(FIRE_WINDOW)
    pred = store.predicateForEventsWithStartDate_endDate_calendars_(
        start, end, allowed_calendars(store, entries)
    )
    return store.eventsMatchingPredicate_(pred) or []


def prompt_and_join(title, meeting):
    log(f"prompting for {meeting.platform}: {title}")
    script = (
        f"display dialog {json.dumps(title)} "
        f"with title {json.dumps(f'Join {meeting.platform}?')} "
        f'buttons {{"Skip", "Join"}} default button "Join" '
        f"with icon note giving up after {DIALOG_TIMEOUT}"
    )
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True,
            timeout=DIALOG_TIMEOUT + 10,
        )
    except subprocess.TimeoutExpired:
        log("dialog timeout")
        return
    out = result.stdout
    if "gave up:true" in out:
        log("timed out")
    elif "button returned:Join" in out:
        log(f"open {meeting.url}")
        subprocess.run(["open", meeting.url], check=False)
    else:
        log(f"skip {out.strip()!r}")


def tick(store, state, entries, now_ts):
    if idle_seconds() > IDLE_MAX:
        return
    for event in fetch_events(store, entries):
        eid = str(event.eventIdentifier())
        start_ts = event.startDate().timeIntervalSince1970()
        key = f"{eid}:{int(start_ts)}"
        if key in state:
            continue
        delta = start_ts - now_ts
        if delta > FIRE_WINDOW or delta < -LATE_GRACE:
            continue
        if declined(event):
            continue
        meeting = find_meeting_url(event)
        if meeting is None:
            continue
        title = str(event.title() or "(no title)")
        prompt_and_join(title, meeting)
        state[key] = time.time()
        save_state(state)


def list_calendars():
    store = ensure_authorized()
    for c in store.calendarsForEntityType_(EKEntityTypeEvent):
        print(json.dumps({"title": str(c.title()), "source": str(c.source().title())}))


def main():
    store = ensure_authorized()
    state = load_state()
    config = load_config()
    entries = config.get("allowed_calendars", [])
    cals = allowed_calendars(store, entries)
    log(f"started; {len(cals)} calendars")
    while True:
        if EKEventStore.authorizationStatusForEntityType_(EKEntityTypeEvent) != EKAuthorizationStatusFullAccess:
            sys.exit("auth lost")
        try:
            tick(store, state, entries, time.time())
        except Exception as e:
            log(f"tick error: {e!r}")
        time.sleep(POLL)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--list-calendars":
        list_calendars()
    else:
        main()
