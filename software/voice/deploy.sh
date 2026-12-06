#!/usr/bin/env bash
# Run on the laptop with `ssh jetson` working. Copies the voice commands to ~/kit2026/voice on
# the Jetson and installs voice_commands.py as kit2026-voice (enabled at boot). Meeting
# transcripts go to ~/kit2026/meetings. Needs the camera receiver with /modes and turn
# requests (software/comms/deploy.sh jetson) and, for "turn", the follower with turn
# requests (software/servo/deploy.sh).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
unit=kit2026-voice.service

ssh jetson 'mkdir -p ~/kit2026/voice ~/kit2026/meetings'
scp -q "$here/voice_commands.py" "$here/README.md" "$here/systemd/$unit" jetson:kit2026/voice/
ssh jetson "sudo install -m 644 ~/kit2026/voice/$unit /etc/systemd/system/$unit \
  && sudo systemctl daemon-reload && sudo systemctl enable -q $unit \
  && sudo systemctl restart $unit && sleep 2 && echo \"jetson $unit: \$(systemctl is-active $unit)\""
echo "status page: http://192.168.55.1:8084/   log: ssh jetson journalctl -u ${unit%.service} -f"
