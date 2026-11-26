#!/bin/zsh
# macOS: install (or reinstall) a daily launchd job that runs the finder.
#   ./scripts/install_launchd.sh            # 08:00 every day
#   HOUR=7 MINUTE=30 ./scripts/install_launchd.sh
# Linux / other: see README.md (cron) or examples/github-actions.yml.
set -e

PROJECT_DIR="${0:A:h:h}"          # scripts/ -> project root
LABEL="${EVENTFINDER_LABEL:-local.eventfinder}"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
HOUR="${HOUR:-8}"
MINUTE="${MINUTE:-0}"

case "$PROJECT_DIR" in
  "$HOME/Desktop"/*|"$HOME/Documents"/*|"$HOME/Downloads"/*)
    echo "WARNING: $PROJECT_DIR is in a macOS privacy-protected folder."
    echo "launchd will not be able to read it. Move the project elsewhere"
    echo "(e.g. ~/eventfinder) and re-run this script."
    exit 1 ;;
esac

mkdir -p "$HOME/Library/LaunchAgents" "$PROJECT_DIR/logs"
chmod +x "$PROJECT_DIR/scripts/run.sh"

cat > "$PLIST" <<PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/zsh</string>
        <string>$PROJECT_DIR/scripts/run.sh</string>
    </array>
    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key><integer>$HOUR</integer>
        <key>Minute</key><integer>$MINUTE</integer>
    </dict>
    <key>WorkingDirectory</key>
    <string>$PROJECT_DIR</string>
    <key>StandardOutPath</key>
    <string>$PROJECT_DIR/logs/launchd.out.log</string>
    <key>StandardErrorPath</key>
    <string>$PROJECT_DIR/logs/launchd.err.log</string>
    <key>RunAtLoad</key>
    <false/>
</dict>
</plist>
PLIST_EOF

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
launchctl enable "gui/$(id -u)/$LABEL"

echo "Installed for: $PROJECT_DIR"
printf 'Runs daily at %02d:%02d local (or at next wake).\n\n' $HOUR $MINUTE
echo "Run now:      launchctl kickstart -k gui/$(id -u)/$LABEL"
echo "Logs:         tail -f $PROJECT_DIR/logs/run.log"
echo "Uninstall:    launchctl bootout gui/$(id -u)/$LABEL && rm '$PLIST'"
