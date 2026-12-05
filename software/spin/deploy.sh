#!/usr/bin/env bash
# Run on the laptop with `ssh jetson` working. Copies the spinning-deck program to
# ~/kit2026/spin on the Jetson. It installs no service: the deck must never start turning
# by itself, so spin_panorama.py is started by hand (see README.md next to this file).
# It needs the other parts already on the Jetson: ~/kit2026/sound_overlay.py
# (software/comms/deploy.sh jetson), ~/kit2026/servo (software/servo/deploy.sh) and
# ~/kit2026/doa/doa_live.py (software/mics/deploy.sh).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
ssh jetson 'mkdir -p ~/kit2026/spin'
# sim_room.py only for --selftest / --sim on the Jetson
scp -q "$here/spin_panorama.py" "$here/spin_sim.py" "$here/README.md" "$repo/tools/sim_room.py" jetson:kit2026/spin/
echo "copied to jetson:~/kit2026/spin. Start: ssh jetson 'cd ~/kit2026/spin && python3 spin_panorama.py --invert'"
