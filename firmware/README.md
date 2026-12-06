# Firmware: `mic_test`

[`mic_test/mic_test.ino`](mic_test/mic_test.ino) runs on the **Adafruit Feather RP2350 HSTX** and samples the three
DFRobot SEN0487 analog MEMS mics on A0, A1 and A2. It is the only firmware in the project: the laptop tools and the
Pi's forwarder all talk to it.

**Why one board for all three mics:** direction finding needs the time differences between the mics to a few
microseconds. One ADC sampling all three channels in turn gives them one clock; separate recorders would drift
apart by samples per second.

- **Capture:** the ADC runs free in round-robin mode (A0, A1, A2, A0, …) at up to 500 kS/s (432 kS/s for
  3 × 48 kHz), so the channels are sampled 2.3 µs apart. DMA copies each block straight into RAM.
- **Audio stream:** gapless 3-channel audio, 3 conversions averaged per sample, sent in ~0.8 ms chunks with
  sample-exact timestamps.
- **Wiring:** each mic VCC → 3V, GND → GND, OUT → A0 / A1 / A2. Power the mics from 3V, not 5V: from 5V their output
  could exceed the ADC's 3.3 V limit.

## Serial commands (USB serial, any baud)

| Command | What |
|---|---|
| `s` | Stream per-channel stats as text, ~20 lines/s (default) |
| `w` | Send one raw waveform block (binary) |
| `q` | Stop streaming |
| `r<hz>\n` | Per-channel sample rate, e.g. `r16000` |
| `c<n>\n` | Sample the first n channels (1–4) |
| `d<n>\n` | Conversions averaged per output sample (1–16), 0 = as many as the ADC allows (default) |
| `t` | Reply `T <microseconds since boot>`, for clock sync with the host |
| `a` | Gapless audio stream (binary) until any byte arrives |

## Build and flash

Arduino core: [arduino-pico](https://github.com/earlephilhower/arduino-pico) (`rp2040:rp2040`).

```
# Mac
tools/flash.sh firmware/mic_test

# Windows
arduino-cli compile --fqbn rp2040:rp2040:adafruit_feather_rp2350_hstx:psram=8mb firmware/mic_test
arduino-cli upload  --fqbn rp2040:rp2040:adafruit_feather_rp2350_hstx:psram=8mb -p COM6 firmware/mic_test
```

Check it with `python3 tools/mic_check.py` or `python3 tools/doa_live.py --check`.
