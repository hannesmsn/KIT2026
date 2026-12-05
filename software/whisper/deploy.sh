#!/usr/bin/env bash
# Run on the laptop (Git Bash / macOS / Linux) with the Jetson reachable as `ssh jetson`.
# Copies the code (and, once, the whisper.cpp source and models from ./downloads), opens a
# SOCKS tunnel so the offline Jetson can apt-install the CUDA build tools through the
# laptop, then builds and starts everything via install_jetson.sh.
#   ./deploy.sh            full install / update
#   ./deploy.sh code       only copy transcriber.py + its service file and restart it
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
dl="$here/downloads"
ssh jetson 'mkdir -p ~/kit2026/whisper/models ~/kit2026/whisper/systemd'
scp -q "$here/transcriber.py" "$here/install_jetson.sh" jetson:kit2026/whisper/
scp -q "$here"/systemd/*.service jetson:kit2026/whisper/systemd/

if [ "${1:-}" = code ]; then
  ssh jetson 'sudo install -m 644 ~/kit2026/whisper/systemd/kit2026-transcriber.service /etc/systemd/system/ \
    && sudo systemctl daemon-reload && sudo systemctl restart kit2026-transcriber \
    && systemctl is-active kit2026-transcriber'
  exit 0
fi

# Source and models: fetch on the laptop if needed (the Jetson has no internet).
mkdir -p "$dl/models"
fetch() { [ -s "$2" ] || { echo "downloading $(basename "$2")"; curl -fL -o "$2" "$1"; }; }
fetch https://github.com/ggml-org/whisper.cpp/archive/refs/tags/v1.9.6.tar.gz "$dl/whisper.cpp-v1.9.6.tar.gz"
hf=https://huggingface.co
fetch $hf/ggerganov/whisper.cpp/resolve/main/ggml-small.bin "$dl/models/ggml-small.bin"
fetch $hf/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin "$dl/models/ggml-large-v3-turbo-q5_0.bin"
fetch $hf/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin "$dl/models/ggml-base.en.bin"
fetch $hf/ggml-org/whisper-vad/resolve/main/ggml-silero-v6.2.0.bin "$dl/models/ggml-silero-v6.2.0.bin"
for f in "$dl"/whisper.cpp-v1.9.6.tar.gz "$dl"/models/*.bin; do
  rel=${f#"$dl"/}
  size=$(wc -c < "$f" | tr -d ' ')
  if [ "$(ssh jetson "stat -c %s kit2026/whisper/$rel 2>/dev/null || echo 0")" != "$size" ]; then
    echo "copying $rel"; scp -q "$f" "jetson:kit2026/whisper/$rel"
  fi
done

# The Jetson's clock has no RTC/NTP; apt refuses repositories "from the future/past".
ssh jetson "sudo date -u -s @$(date -u +%s) >/dev/null"
ssh -o ExitOnForwardFailure=yes -N -R 127.0.0.1:1080 jetson &   # reverse SOCKS proxy
tunnel=$!
trap 'kill $tunnel 2>/dev/null' EXIT
sleep 2
ssh -t jetson 'APT_PROXY=socks5h://127.0.0.1:1080 bash ~/kit2026/whisper/install_jetson.sh'
echo "open http://192.168.55.1:8081/ and run: python3 laptop_mic.py"
