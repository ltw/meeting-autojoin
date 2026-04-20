#!/usr/bin/env python3
"""Watch macOS Calendar and prompt to join Zoom/Meet meetings."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from EventKit import (
    EKEventStore,
    EKEntityTypeEvent,
    EKAuthorizationStatusAuthorized,
    EKAuthorizationStatusFullAccess,
    EKParticipantStatusDeclined,
)
from Foundation import NSDate, NSRunLoop

CACHE_DIR = Path.home() / ".cache" / "meeting-autojoin"
STATE_FILE = CACHE_DIR / "fired.json"

FIRE_WINDOW_SECONDS = 90
IDLE_THRESHOLD_SECONDS = 180
NOTIFIER_TIMEOUT_SECONDS = 60
POLL_INTERVAL_SECONDS = 30


def log(msg: str) -> None:
    print(f"[{datetime.now().isoformat(timespec='seconds')}] {msg}", flush=True)


def request_access(store: EKEventStore) -> bool:
    done = {"ok": False, "finished": False}

    def handler(granted, error):
        done["ok"] = bool(granted)
        done["finished"] = True

    if hasattr(store, "requestFullAccessToEventsWithCompletion_"):
        store.requestFullAccessToEventsWithCompletion_(handler)
    else:
        store.requestAccessToEntityType_completion_(EKEntityTypeEvent, handler)

    deadline = time.time() + 30
    while not done["finished"] and time.time() < deadline:
        NSRunLoop.currentRunLoop().runUntilDate_(
            NSDate.dateWithTimeIntervalSinceNow_(0.1)
        )
    return done["ok"]


def ensure_authorized() -> EKEventStore:
    store = EKEventStore.alloc().init()
    status = EKEventStore.authorizationStatusForEntityType_(EKEntityTypeEvent)
    authorized_statuses = {EKAuthorizationStatusAuthorized}
    try:
        authorized_statuses.add(EKAuthorizationStatusFullAccess)
    except NameError:
        pass
    if status in authorized_statuses:
        return store
    if not request_access(store):
        sys.exit("Calendar access not granted. Approve in System Settings → Privacy & Security → Calendars.")
    return store


def load_state() -> dict:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text())
    except json.JSONDecodeError:
        return {}


def save_state(state: dict) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - 86400
    pruned = {k: v for k, v in state.items() if v > cutoff}
    STATE_FILE.write_text(json.dumps(pruned))


def idle_seconds() -> float:
    out = subprocess.check_output(
        ["ioreg", "-c", "IOHIDSystem"], text=True, stderr=subprocess.DEVNULL
    )
    match = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', out)
    if not match:
        return 0.0
    return int(match.group(1)) / 1_000_000_000


def zoom_https_to_scheme(url: str) -> str:
    parsed = urlparse(url)
    conf_id = parsed.path.rstrip("/").split("/")[-1]
    qs = parse_qs(parsed.query)
    pwd = qs.get("pwd", [None])[0]
    result = f"zoommtg://zoom.us/join?confno={conf_id}"
    if pwd:
        result += f"&pwd={pwd}"
    return result


def find_meeting_url(event) -> tuple[str, str] | None:
    candidates: list[str] = []
    url_obj = event.URL()
    if url_obj is not None:
        candidates.append(str(url_obj.absoluteString()))
    for field in (event.location(), event.notes()):
        if field:
            candidates.append(str(field))

    haystack = "\n".join(candidates)

    zoom = re.search(r"https://[\w.-]*zoom\.us/j/\d+(?:\?[^\s<>\"]+)?", haystack)
    if zoom:
        return ("Zoom", zoom_https_to_scheme(zoom.group(0)))
    meet = re.search(r"https://meet\.google\.com/[a-z\-]+", haystack)
    if meet:
        return ("Meet", meet.group(0))
    return None


def am_i_accepted(event) -> bool:
    if not event.hasAttendees():
        return True
    attendees = event.attendees() or []
    for a in attendees:
        if a.isCurrentUser():
            return a.participantStatus() != EKParticipantStatusDeclined
    return True


def prompt_and_join(title: str, label: str, url: str) -> None:
    log(f"prompting for {label}: {title}")
    result = subprocess.run(
        [
            "terminal-notifier",
            "-title", f"Join {label}?",
            "-subtitle", title,
            "-message", "Click to join. Ignoring in 60s.",
            "-timeout", str(NOTIFIER_TIMEOUT_SECONDS),
            "-actions", "Join",
            "-closeLabel", "Skip",
            "-sound", "Ping",
        ],
        capture_output=True, text=True,
    )
    action = result.stdout.strip()
    if action in ("Join", "@ACTIONCLICKED", "@CONTENTCLICKED"):
        log(f"joining: {url}")
        subprocess.run(["open", url], check=False)
    else:
        log(f"skipped (action={action!r})")


def tick(store: EKEventStore, state: dict) -> None:
    idle = idle_seconds()
    if idle > IDLE_THRESHOLD_SECONDS:
        log(f"idle {idle:.0f}s, skipping tick")
        return

    start = NSDate.dateWithTimeIntervalSinceNow_(-30)
    end = NSDate.dateWithTimeIntervalSinceNow_(FIRE_WINDOW_SECONDS + 60)
    predicate = store.predicateForEventsWithStartDate_endDate_calendars_(start, end, None)
    events = store.eventsMatchingPredicate_(predicate) or []

    now_ts = time.time()
    for event in events:
        event_id = str(event.eventIdentifier())
        if event_id in state:
            continue
        start_ts = event.startDate().timeIntervalSince1970()
        seconds_until = start_ts - now_ts
        if seconds_until > FIRE_WINDOW_SECONDS or seconds_until < -60:
            continue
        if not am_i_accepted(event):
            continue
        meeting = find_meeting_url(event)
        if not meeting:
            continue
        label, url = meeting
        title = str(event.title() or "(no title)")
        state[event_id] = now_ts
        save_state(state)
        prompt_and_join(title, label, url)


def main() -> None:
    store = ensure_authorized()
    state = load_state()
    log("started")
    while True:
        try:
            tick(store, state)
        except Exception as e:
            log(f"tick error: {e!r}")
        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
