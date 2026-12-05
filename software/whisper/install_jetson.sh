#!/usr/bin/env bash
# Runs ON THE JETSON, in ~/kit2026/whisper (deploy.sh copies everything there and calls it).
# 1. installs the build packages (cmake, nvcc, cuBLAS headers) if missing; the Jetson has
#    no internet, so deploy.sh opens a SOCKS tunnel through the laptop and sets APT_PROXY
# 2. builds whisper.cpp with CUDA for the Orin (sm_87) from the tarball next to this file
# 3. installs and (re)starts the two systemd services
set -euo pipefail
cd "$(dirname "$0")"
VERSION=1.9.6
SRC=whisper.cpp-$VERSION
PKGS="cmake build-essential cuda-nvcc-12-6 cuda-cudart-dev-12-6 libcublas-dev-12-6 cuda-cccl-12-6 cuda-driver-dev-12-6"

missing=$(for p in $PKGS; do dpkg -s "$p" >/dev/null 2>&1 || echo "$p"; done)
if [ -n "$missing" ]; then
  echo "== installing:" $missing
  opts=()
  if [ -n "${APT_PROXY:-}" ]; then
    opts=(-o "Acquire::http::Proxy=$APT_PROXY" -o "Acquire::https::Proxy=$APT_PROXY")
  fi
  sudo apt-get "${opts[@]}" update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get "${opts[@]}" install -y -qq --no-install-recommends $missing
fi

if [ ! -x whisper.cpp/build/bin/whisper-server ] || [ "$(cat whisper.cpp/VERSION 2>/dev/null)" != "$VERSION" ]; then
  echo "== building whisper.cpp $VERSION with CUDA (takes ~10-20 min on the Orin Nano)"
  rm -rf whisper.cpp "$SRC"
  tar -xzf "whisper.cpp-v$VERSION.tar.gz"
  mv "$SRC" whisper.cpp
  cd whisper.cpp
  cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=87 \
        -DCMAKE_CUDA_COMPILER=/usr/local/cuda/bin/nvcc -DWHISPER_BUILD_TESTS=OFF \
        -DWHISPER_SDL2=OFF > cmake.log 2>&1 || { tail -30 cmake.log; exit 1; }
  cmake --build build -j "$(nproc)" --target whisper-server whisper-cli > build.log 2>&1 \
    || { tail -30 build.log; exit 1; }
  echo "$VERSION" > VERSION
  cd ..
fi
ldd whisper.cpp/build/bin/whisper-server | grep -q -E "libggml-cuda|libcublas" \
  && echo "== whisper-server built with CUDA" || echo "!! whisper-server has no CUDA backend"

for unit in kit2026-whisper-server.service kit2026-transcriber.service; do
  sudo install -m 644 "systemd/$unit" "/etc/systemd/system/$unit"
done
sudo systemctl daemon-reload
sudo systemctl enable -q kit2026-whisper-server kit2026-transcriber
sudo systemctl restart kit2026-whisper-server kit2026-transcriber
sleep 2
systemctl is-active kit2026-whisper-server kit2026-transcriber
