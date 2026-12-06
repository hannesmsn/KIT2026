#!/usr/bin/env bash
# Copies the comms code to the Jetson and the Pi (ssh aliases "jetson" and "pi", see
# ~/.ssh/config) and installs/restarts the systemd services so both start at boot.
# The YOLO model is not copied here: put the ONNX file named by --model in the receiver's
# service file (~/kit2026/models/yolo26s.onnx) on the Jetson once (see README), and the
# re-ID ONNX named by --people-reid (models/osnet_ain_x1_0_msmt17.onnx, tools/export_reid.py).
#   ./deploy.sh            both
#   ./deploy.sh jetson     only the Jetson
#   ./deploy.sh pi         only the Pi
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
targets="${*:-jetson pi}"

deploy() {  # host, service, script(s)...
  local host=$1 unit=$2; shift 2
  local files=("$here/protocol.py" "$here/systemd/$unit")
  for f in "$@"; do files+=("$here/$f"); done
  echo "== $host"
  ssh "$host" 'mkdir -p ~/kit2026'
  scp -q "${files[@]}" "$host:kit2026/"
  ssh "$host" "sudo install -m 644 ~/kit2026/$unit /etc/systemd/system/$unit \
    && sudo systemctl daemon-reload && sudo systemctl enable -q $unit \
    && sudo systemctl restart $unit && sleep 2 && systemctl is-active $unit"
}

for t in $targets; do
  case $t in
    jetson) ssh jetson 'mkdir -p ~/kit2026/fonts' && scp -q "$here"/jetson/fonts/* jetson:kit2026/fonts/   # the bubble font
            deploy jetson kit2026-camera-receiver.service jetson/camera_receiver.py jetson/detector.py jetson/sound_overlay.py jetson/live_settings.py               ../tracking/person_tracker.py ../tracking/appearance.py ../tracking/identity.py               ../tracking/conversation.py ../tracking/people_service.py ;;
    pi)     deploy pi kit2026-camera-sender.service pi/camera_sender.py ;;
    *) echo "unknown target: $t" >&2; exit 1 ;;
  esac
done
