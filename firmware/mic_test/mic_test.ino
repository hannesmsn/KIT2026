// 3-mic test for Adafruit Feather RP2350 HSTX + DFRobot SEN0487 analog MEMS mics.
//
// Wiring (each mic):  VCC -> 3V   GND -> GND   OUT -> A0 / A1 / A2
// Power the mics from 3V, not USB/5V: from 5V their output could exceed the
// ADC's 3.3 V limit.
//
// The ADC runs free in round-robin mode (A0, A1, A2, A0, ...) and DMA copies
// each block straight into RAM, so the three channels are sampled with fixed
// spacing (1 / (3 * SAMPLE_RATE) apart). This is the same capture we'll later
// use for time-difference-of-arrival localization.
//
// Serial commands (USB serial, any baud):
//   s  stream per-channel stats as text, ~20 lines/s (default)
//   w  send one raw waveform block (binary, see sendWave())
//   q  stop streaming
//   r<hz>\n  set per-channel sample rate, e.g. r16000
//   c<n>\n   sample the first n channels (1..4), e.g. c1 for A0 only, c4 for A0..A3
//   a  gapless audio stream (binary, see streamAudio()) until any byte arrives

#include <hardware/adc.h>
#include <hardware/dma.h>

constexpr int MAX_CH = 4;  // A0..A3
constexpr int FRAMES = 1024;  // samples per channel per block
constexpr int PRIME = 64;     // frames thrown away after each ADC start (settling)

static int NUM_CH = 3;
static uint32_t SAMPLE_RATE = 48000;  // per channel
static uint16_t raw[(FRAMES + PRIME) * MAX_CH];
static uint16_t *buf = raw;  // start of kept samples, set in captureBlock()
static int dmaCh;
static bool streaming = true;

// Ring buffer for gapless streaming. The DMA write address wraps inside it, so
// it must be aligned to its own size.
constexpr int RING_BITS = 15;                       // 32 KB, the DMA ring maximum
constexpr uint32_t RING_SAMPLES = (1u << RING_BITS) / 2;
static uint16_t ring[RING_SAMPLES] __attribute__((aligned(1 << RING_BITS)));

void configAdc() {
  adc_run(false);
  adc_set_round_robin((1u << NUM_CH) - 1);
  adc_set_clkdiv(48000000.0f / (SAMPLE_RATE * NUM_CH) - 1.0f);
}

void captureBlock() {
  adc_run(false);
  adc_fifo_drain();
  adc_select_input(0);  // round robin starts at A0, so buf[0] is always A0
  buf = raw + PRIME * NUM_CH;

  dma_channel_config c = dma_channel_get_default_config(dmaCh);
  channel_config_set_transfer_data_size(&c, DMA_SIZE_16);
  channel_config_set_read_increment(&c, false);
  channel_config_set_write_increment(&c, true);
  channel_config_set_dreq(&c, DREQ_ADC);
  dma_channel_configure(dmaCh, &c, raw, &adc_hw->fifo, (FRAMES + PRIME) * NUM_CH, true);

  adc_run(true);
  dma_channel_wait_for_finish_blocking(dmaCh);
  adc_run(false);
}

void sendStats() {
  // Per channel: DC level, AC RMS and peak-to-peak, in raw 12-bit counts.
  Serial.print("S");
  for (int ch = 0; ch < NUM_CH; ch++) {
    uint32_t sum = 0;
    uint16_t lo = 4095, hi = 0;
    for (int i = ch; i < FRAMES * NUM_CH; i += NUM_CH) {
      uint16_t v = buf[i] & 0x0fff;
      sum += v;
      if (v < lo) lo = v;
      if (v > hi) hi = v;
    }
    float mean = (float)sum / FRAMES;
    float acc = 0;
    for (int i = ch; i < FRAMES * NUM_CH; i += NUM_CH) {
      float d = (buf[i] & 0x0fff) - mean;
      acc += d * d;
    }
    Serial.printf(" %.1f %.2f %u", mean, sqrtf(acc / FRAMES), hi - lo);
  }
  Serial.print("\n");
}

void sendWave() {
  // Header line, then FRAMES*NUM_CH little-endian uint16, interleaved A0,A1,A2.
  Serial.printf("W %d %d %lu\n", NUM_CH, FRAMES, (unsigned long)SAMPLE_RATE);
  for (int i = 0; i < FRAMES * NUM_CH; i++) buf[i] &= 0x0fff;
  Serial.write((const uint8_t *)buf, FRAMES * NUM_CH * 2);
  Serial.flush();
}

// Gapless stream: header line "A <nch> <rate>\n", then chunks of
//   uint16 magic 0xA55A, uint16 n, uint32 index, n x uint16 samples (little-endian)
// "index" counts samples since the stream started (interleaved A0,A1,..), so
// channel = index % nch, and a jump in index means samples were dropped
// (the Mac didn't read fast enough). Stops when any byte arrives.
void streamAudio() {
  constexpr uint32_t TOTAL = 0x0FFFFFFF;  // max DMA count: ~30 min at 144 k samples/s
  constexpr uint32_t CHUNK = 504;         // samples per chunk (multiple of 1..4 channels)

  adc_run(false);
  adc_fifo_drain();
  adc_select_input(0);

  dma_channel_config c = dma_channel_get_default_config(dmaCh);
  channel_config_set_transfer_data_size(&c, DMA_SIZE_16);
  channel_config_set_read_increment(&c, false);
  channel_config_set_write_increment(&c, true);
  channel_config_set_ring(&c, true, RING_BITS);
  channel_config_set_dreq(&c, DREQ_ADC);
  dma_channel_configure(dmaCh, &c, ring, &adc_hw->fifo, TOTAL, true);

  Serial.printf("A %d %lu\n", NUM_CH, (unsigned long)SAMPLE_RATE);
  adc_run(true);

  uint32_t rd = PRIME * NUM_CH;  // skip the settling samples
  while (!Serial.available()) {
    uint32_t wr = TOTAL - (dma_hw->ch[dmaCh].transfer_count & 0x0FFFFFFF);
    if (wr - rd > RING_SAMPLES - CHUNK) {
      rd = wr - (wr % NUM_CH);  // overrun: jump ahead, keep channel alignment
      continue;
    }
    if (wr - rd < CHUNK) continue;

    uint16_t hdr[4] = {0xA55A, (uint16_t)CHUNK, (uint16_t)(rd & 0xffff), (uint16_t)(rd >> 16)};
    Serial.write((const uint8_t *)hdr, sizeof(hdr));
    uint32_t pos = rd % RING_SAMPLES;
    uint32_t first = min(CHUNK, RING_SAMPLES - pos);
    Serial.write((const uint8_t *)&ring[pos], first * 2);
    if (first < CHUNK) Serial.write((const uint8_t *)ring, (CHUNK - first) * 2);
    rd += CHUNK;
  }

  adc_run(false);
  dma_channel_abort(dmaCh);
  adc_fifo_drain();
  while (Serial.available()) Serial.read();
  streaming = false;
}

void setup() {
  Serial.begin(115200);
  pinMode(LED_BUILTIN, OUTPUT);

  adc_init();
  adc_gpio_init(A0);
  adc_gpio_init(A1);
  adc_gpio_init(A2);
  adc_gpio_init(A3);
  adc_fifo_setup(true, true, 1, false, false);
  configAdc();

  dmaCh = dma_claim_unused_channel(true);
}

void loop() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == 's') streaming = true;
    else if (c == 'q') streaming = false;
    else if (c == 'w') { captureBlock(); sendWave(); }
    else if (c == 'a') streamAudio();
    else if (c == 'r') {
      long hz = Serial.parseInt();
      if (hz >= 1000 && hz * NUM_CH <= 500000) { SAMPLE_RATE = hz; configAdc(); }
      Serial.printf("# rate %lu Hz x %d ch\n", (unsigned long)SAMPLE_RATE, NUM_CH);
    } else if (c == 'c') {
      long n = Serial.parseInt();
      if (n >= 1 && n <= MAX_CH && SAMPLE_RATE * n <= 500000) { NUM_CH = n; configAdc(); }
      Serial.printf("# rate %lu Hz x %d ch\n", (unsigned long)SAMPLE_RATE, NUM_CH);
    }
  }

  if (streaming) {
    captureBlock();  // ~21 ms of audio
    sendStats();
    digitalWrite(LED_BUILTIN, !digitalRead(LED_BUILTIN));  // heartbeat
    delay(30);
  }
}
