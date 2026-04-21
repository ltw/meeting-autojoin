#!/bin/bash
# Render the plist template with your paths and install it as a launchd agent.
set -euo pipefail

LABEL="${LABEL:-meeting-autojoin}"
PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
TEMPLATE="$PROJECT_DIR/meeting-autojoin.plist.template"
OUTPUT="$HOME/Library/LaunchAgents/$LABEL.plist"

if [[ ! -f "$TEMPLATE" ]]; then
    echo "Template not found: $TEMPLATE" >&2
    exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents"
sed \
    -e "s|__LABEL__|$LABEL|g" \
    -e "s|__PROJECT_DIR__|$PROJECT_DIR|g" \
    -e "s|__HOME__|$HOME|g" \
    "$TEMPLATE" > "$OUTPUT"

launchctl unload "$OUTPUT" 2>/dev/null || true
launchctl load "$OUTPUT"
echo "Installed: $OUTPUT"
echo "Tail logs: tail -f $HOME/Library/Logs/meeting-autojoin.log"
