#!/usr/bin/env bash
# Run on the laptop with `ssh pi` and `ssh jetson` working. Installs:
#   Pi:     pi_forwarder.py (+ tools/doa_live.py, pyserial) as kit2026-mic-forwarder
#   Jetson: tools/doa_live.py as kit2026-doa (direction finding, mic A0 -> Whisper,
#           sound map -> the camera overlay on udp :5900)
# and updates the Whisper transcriber so it listens for the mics on :5701.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"

install_unit() {  # host unit
  ssh "$1" "sudo install -m 644 ~/kit2026/doa/$2 /etc/systemd/system/$2 \
    && sudo systemctl daemon-reload && sudo systemctl enable -q $2 \
    && sudo systemctl restart $2 && sleep 2 && echo \"$1 $2: \$(systemctl is-active $2)\""
}

echo "== jetson"
bash "$repo/software/whisper/deploy.sh" code
ssh jetson 'mkdir -p ~/kit2026/doa'
scp -q "$repo/tools/doa_live.py" "$here/systemd/kit2026-doa.service" jetson:kit2026/doa/
install_unit jetson kit2026-doa.service

echo "== pi"
ssh pi 'mkdir -p ~/kit2026/doa'
scp -q "$repo/tools/doa_live.py" "$here/pi_forwarder.py" "$here/systemd/kit2026-mic-forwarder.service" pi:kit2026/doa/
if ! ssh pi 'cd ~/kit2026/doa && python3 -c "import serial"' 2>/dev/null; then
  # The Pi has no internet and no pyserial: unpack the wheel next to the scripts.
  tmp=$(mktemp -d)
  curl -fsSL -o "$tmp/ps.whl" https://files.pythonhosted.org/packages/07/bc/587a445451b253b285629263eb51c2d8e9bcea4fc97826266d186f96f558/pyserial-3.5-py2.py3-none-any.whl
  python -m zipfile -e "$tmp/ps.whl" "$tmp/x" 2>/dev/null || python3 -m zipfile -e "$tmp/ps.whl" "$tmp/x"
  scp -qr "$tmp/x/serial" pi:kit2026/doa/
  rm -rf "$tmp"
fi
install_unit pi kit2026-mic-forwarder.service
echo "directions: ssh jetson journalctl -u kit2026-doa -f    speech: http://192.168.55.1:8081/"
