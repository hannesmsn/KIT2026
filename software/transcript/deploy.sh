#!/usr/bin/env bash
# Run on the laptop with `ssh jetson` working. Installs transcript_log.py as kit2026-transcript
# (enabled at boot): every Whisper sentence with time + speaker -> ~/kit2026/transcripts.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
unit=kit2026-transcript.service

ssh jetson 'mkdir -p ~/kit2026/transcript ~/kit2026/transcripts'
scp -q "$here/transcript_log.py" "$here/README.md" "$here/systemd/$unit" jetson:kit2026/transcript/
# the files come from a Windows checkout: strip CR before installing the unit
ssh jetson "sed -i 's/\r\$//' ~/kit2026/transcript/$unit ~/kit2026/transcript/transcript_log.py \
  && python3 -m py_compile ~/kit2026/transcript/transcript_log.py \
  && sudo install -m 644 ~/kit2026/transcript/$unit /etc/systemd/system/$unit \
  && sudo systemctl daemon-reload && sudo systemctl enable -q $unit \
  && sudo systemctl restart $unit && sleep 2 && echo \"jetson $unit: \$(systemctl is-active $unit)\""
echo "transcripts: http://192.168.55.1:8085/   log: ssh jetson journalctl -u ${unit%.service} -f"
