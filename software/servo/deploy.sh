#!/usr/bin/env bash
# Run on the laptop with `ssh jetson` working. Copies the servo code to ~/kit2026/servo on the
# Jetson and installs follow_speaker.py as kit2026-follow-speaker (enabled at boot). It runs
# with --web: the deck only turns while "Turn to the speaker" is on in the camera page
# (http://192.168.55.1:8080/), which is off after every restart of the camera receiver.
# The page's switch itself comes with the camera receiver: software/comms/deploy.sh jetson.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
unit=kit2026-follow-speaker.service

ssh jetson 'mkdir -p ~/kit2026/servo/tools'
scp -q "$here/sts3215.py" "$here/follow_speaker.py" "$here/README.md" "$here/systemd/$unit" jetson:kit2026/servo/
scp -q "$here"/tools/*.py jetson:kit2026/servo/tools/
ssh jetson "sudo install -m 644 ~/kit2026/servo/$unit /etc/systemd/system/$unit \
  && sudo systemctl daemon-reload && sudo systemctl enable -q $unit \
  && sudo systemctl restart $unit && sleep 2 && echo \"jetson $unit: \$(systemctl is-active $unit)\""
echo "log: ssh jetson journalctl -u ${unit%.service} -f"
