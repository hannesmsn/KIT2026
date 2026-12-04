#!/bin/zsh
# Compile a sketch and flash it to the Feather RP2350 via picotool.
#   tools/flash.sh firmware/mic_test
set -e
SKETCH=${1:-firmware/mic_test}
FQBN=rp2040:rp2040:adafruit_feather_rp2350_hstx:psram=8mb
PICOTOOL=$(find ~/Library/Arduino15/packages/rp2040/tools/pqt-picotool -name picotool -type f -perm +111 | head -1)
OUT=$(mktemp -d)

arduino-cli compile -b $FQBN --output-dir $OUT "$SKETCH" | tail -2
UF2=$(ls $OUT/*.uf2)

# Ask the running sketch to reboot into the bootloader (1200-baud touch).
PORT=$(echo /dev/cu.usbmodem*(N) | cut -d" " -f1)
if [[ -n $PORT ]]; then
  python3 -c "import serial,time; s=serial.Serial('$PORT',1200); time.sleep(0.2); s.close()" || true
fi
for i in {1..15}; do $PICOTOOL info >/dev/null 2>&1 && break; sleep 1; done
$PICOTOOL info >/dev/null 2>&1 || { echo "Board not in bootloader: hold BOOT, tap RESET, rerun."; exit 1; }

$PICOTOOL load -x "$UF2" 2>&1 | grep -v "\[" || true
for i in {1..30}; do [[ -n $(echo /dev/cu.usbmodem*(N)) ]] && break; sleep 1; done
echo "Running on $(echo /dev/cu.usbmodem*(N))"
