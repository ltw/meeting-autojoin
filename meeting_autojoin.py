#!/usr/bin/env python3
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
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
RUNLOOP_POLL_SECONDS = 0.1
STATE_TTL_SECONDS = 24 * 3600
HEARTBEAT_TICKS = 20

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


def log(msg):
    print(f"[{datetime.now().isoformat(timespec='seconds')}] {msg}", flush=True)


def request_access(store):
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
        NSRunLoop.currentRunLoop().runUntilDate_(
            NSDate.dateWithTimeIntervalSinceNow_(RUNLOOP_POLL_SECONDS)
        )
    return granted


def ensure_authorized():
    store = EKEventStore.alloc().init()
    status = EKEventStore.authorizationStatusForEntityType_(EKEntityTypeEvent)
    if status == EKAuthorizationStatusFullAccess:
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
    for k in [k for k, v in state.items() if v <= cutoff]:
        del state[k]


def save_state(state):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    prune_state(state)
    STATE_FILE.write_text(json.dumps(state))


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
    if parsed.query:
        return f"{base}&{parsed.query}"
    return base


def find_meeting_url(event) -> tuple[str, str] | None:
    url_str = None
    url_obj = event.URL()
    if url_obj is not None:
        url_str = str(url_obj.absoluteString())
        if "zoom.us/j/" in url_str:
            return ("Zoom", zoom_https_to_scheme(url_str))
        if "meet.google.com/" in url_str:
            return ("Meet", url_str)

    text_fields = [str(f) for f in (url_str, event.location(), event.notes()) if f]
    haystack = "\n".join(text_fields)

    zoom = ZOOM_URL_RE.search(haystack)
    if zoom:
        return ("Zoom", zoom_https_to_scheme(zoom.group(0)))
    meet = MEET_URL_RE.search(haystack)
    if meet:
        return ("Meet", meet.group(0).rstrip(TRAILING_PUNCTUATION))
    return None


def should_attend(event):
    if not event.hasAttendees():
        return True
    for a in event.attendees() or []:
        if a.isCurrentUser():
            return a.participantStatus() in JOINABLE_STATUSES
    return True


def prompt_and_join(title, label, url):
    log(f"prompting for {label}: {title}")
    result = subprocess.run(
        [
            "terminal-notifier",
            "-title", f"Join {label}?",
            "-subtitle", title,
            "-message", f"Click to join. Ignoring in {NOTIFIER_TIMEOUT_SECONDS}s.",
            "-timeout", str(NOTIFIER_TIMEOUT_SECONDS),
            "-actions", "Join",
            "-closeLabel", "Skip",
            "-sound", "Ping",
        ],
        capture_output=True, text=True,
    )
    action = result.stdout.strip()
    if action in ("Join", "@CONTENTCLICKED"):
        log(f"joining: {url}")
        subprocess.run(["open", url], check=False)
    else:
        log(f"skipped (action={action!r})")


def meeting_to_fire(event, state, now_ts):
    event_id = str(event.eventIdentifier())
    start_ts = event.startDate().timeIntervalSince1970()
    state_key = f"{event_id}:{int(start_ts)}"
    if state_key in state:
        return None
    seconds_until = start_ts - now_ts
    if seconds_until > FIRE_WINDOW_SECONDS:
        return None
    if seconds_until < -MISSED_MEETING_GRACE_SECONDS:
        return None
    if not should_attend(event):
        return None
    meeting = find_meeting_url(event)
    if not meeting:
        return None
    return state_key, meeting


def fetch_events_in_window(store):
    start = NSDate.dateWithTimeIntervalSinceNow_(-QUERY_LOOKBACK_SECONDS)
    end = NSDate.dateWithTimeIntervalSinceNow_(
        FIRE_WINDOW_SECONDS + QUERY_LOOKAHEAD_BUFFER_SECONDS
    )
    predicate = store.predicateForEventsWithStartDate_endDate_calendars_(start, end, None)
    return store.eventsMatchingPredicate_(predicate) or []


def tick(store, state, tick_count):
    # Re-check auth each tick so revocation exits promptly and launchd restarts
    # us, rather than silently logging query errors forever.
    if EKEventStore.authorizationStatusForEntityType_(EKEntityTypeEvent) != EKAuthorizationStatusFullAccess:
        log("calendar access lost, exiting for launchd restart")
        sys.exit(1)

    idle = idle_seconds()
    if idle > IDLE_THRESHOLD_SECONDS:
        if tick_count % HEARTBEAT_TICKS == 0:
            log(f"idle {idle:.0f}s, not prompting")
        return

    events = fetch_events_in_window(store)
    if tick_count % HEARTBEAT_TICKS == 0:
        log(f"heartbeat: {len(events)} event(s) in query window")

    now_ts = time.time()
    for event in events:
        fired = meeting_to_fire(event, state, now_ts)
        if not fired:
            continue
        state_key, (label, url) = fired
        title = str(event.title() or "(no title)")
        prompt_and_join(title, label, url)
        state[state_key] = time.time()
        save_state(state)


def main():
    store = ensure_authorized()
    state = load_state()
    log("started")
    tick_count = 0
    while True:
        try:
            tick(store, state, tick_count)
        except Exception as e:
            log(f"tick error: {e!r}")
        tick_count += 1
        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
