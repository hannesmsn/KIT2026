#!/usr/bin/env python3
"""Stream this laptop's microphone to the Jetson's transcriber (tcp :5700) for a demo.

Needs ffmpeg on the PATH. Then watch http://192.168.55.1:8081/.
    python laptop_mic.py                  # default / first microphone
    python laptop_mic.py --list           # show microphones
    python laptop_mic.py --device realtek     # (part of) a name from --list
    python laptop_mic.py --wav clip.wav   # a recording instead, in real time
"""
import argparse
import re
import shutil
import subprocess
import sys


def windows_mics(ffmpeg):
    """[(name, alternative name)] of DirectShow microphones. ffmpeg prints UTF-8; the
    alternative name (@device_cm_...) is plain ASCII, so it opens the device whatever
    the console's code page does to names like "Intel® ... für"."""
    r = subprocess.run([ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow",
                        "-i", "dummy"], capture_output=True)
    text = r.stderr.decode("utf-8", "replace")
    return re.findall(r'"([^"]+)" \(audio\)\s*\n[^\n]*Alternative name "([^"]+)"', text)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="192.168.55.1")
    ap.add_argument("--port", type=int, default=5700)
    ap.add_argument("--device", help="microphone name (Windows) or input spec (mac/Linux)")
    ap.add_argument("--list", action="store_true", help="list microphones and quit")
    ap.add_argument("--wav", help="stream this audio file (any format ffmpeg reads) instead")
    args = ap.parse_args()

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        sys.exit("ffmpeg not found (Windows: winget install Gyan.FFmpeg)")
    if args.wav:
        src = ["-re", "-i", args.wav]
    elif sys.platform == "win32":
        mics = windows_mics(ffmpeg)
        if args.list:
            print("\n".join(name for name, _ in mics) or "no microphones found")
            return
        if args.device:                                 # a name, part of one, or @device_...
            hits = [m for m in mics if args.device.lower() in m[0].lower()]
            mic = hits[0] if hits else (args.device, args.device)
        elif mics:
            mic = mics[0]
        else:
            sys.exit("no microphone found")
        name, device = mic
        src = ["-f", "dshow", "-audio_buffer_size", "20", "-i", "audio=" + device]
    elif sys.platform == "darwin":
        if args.list:
            subprocess.run([ffmpeg, "-hide_banner", "-f", "avfoundation", "-list_devices",
                            "true", "-i", ""])
            return
        src = ["-f", "avfoundation", "-i", args.device or ":0"]
    else:
        src = ["-f", "pulse", "-i", args.device or "default"]

    out = f"tcp://{args.host}:{args.port}?tcp_nodelay=1"
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", *src,
           "-ac", "1", "-ar", "16000", "-f", "s16le", "-flush_packets", "1", out]
    label = args.wav or (name if sys.platform == "win32" else src[-1])
    print(f"streaming {label} -> {args.host}:{args.port}  (Ctrl-C stops)", flush=True)
    try:
        subprocess.run(cmd)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
