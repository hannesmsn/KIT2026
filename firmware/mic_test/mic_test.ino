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
//   d<n>\n   oversampling for the audio stream: n conversions averaged per
//            output sample (1..16), 0 = as many as the 500 kS/s ADC allows (default)
//   t  reply "T <microseconds since boot>" (for clock sync with the host)
//   a  gapless audio stream (binary, see streamAudio()) until any byte arrives

#include <hardware/adc.h>
#include <hardware/clocks.h>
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
// Decimated samples waiting for USB: 128 KB = ~450 ms at 3 x 48 kHz, so a slow
// host read doesn't lose data.
constexpr uint32_t OUT_SAMPLES = 1u << 16;
static uint16_t outRing[OUT_SAMPLES];
static int OVERSAMPLE = 0;  // 0 = auto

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

// Gapless stream: header line
//   "A <nch> <rate> <adc_rate> <oversample> <t_first_us>\n"
// then chunks of
//   uint16 magic 0xA55A, uint16 n, uint32 index, n x uint16 samples (little-endian)
// "index" counts output samples since the stream started (interleaved A0,A1,..),
// so channel = index % nch, and a jump in index means samples were dropped
// (the host didn't read fast enough). Stops when any byte arrives.
//
// Timing: the ADC converts A0, A1, .. A(nch-1), A0, .. back to back at adc_rate
// (up to 500 kS/s, so neighbouring channels are 2-3 us apart instead of
// 1/(nch*rate)). Each output sample is the SUM of `oversample` consecutive
// conversions of its channel (range 0..4095*oversample), which lowers the ADC
// noise. Output sample k of channel c is centred at device time
//   t_first_us + k * 1e6/rate + c * 1e6/adc_rate      (microseconds since boot)
// adc_rate and rate are the real rates after the ADC divider's rounding.
// A chunk with magic 0xA5EE (n = 0) means the ADC FIFO overflowed: the channel
// order can't be trusted any more and the stream stops.
void streamAudio() {
  constexpr uint32_t CHUNK = 120;  // samples per USB chunk (~0.8 ms at 3 x 48 kHz)
                                   // header + data fit the 256-byte CDC buffer
  const uint32_t nch = NUM_CH;
  uint32_t os = OVERSAMPLE;
  if (os == 0) os = 500000 / (SAMPLE_RATE * nch);
  if (os > 16) os = 16;
  while (os > 1 && SAMPLE_RATE * nch * os > 500000) os--;
  if (os < 1) os = 1;
  const uint32_t step = os * nch;  // raw conversions per output frame

  adc_run(false);
  adc_fifo_drain();
  adc_hw->fcs |= ADC_FCS_OVER_BITS | ADC_FCS_UNDER_BITS;  // clear sticky flags
  adc_select_input(0);
  const float clk = (float)clock_get_hz(clk_adc);
  adc_set_clkdiv(clk / (float)(SAMPLE_RATE * step) - 1.0f);
  const uint32_t div = adc_hw->div;  // what the 16.8 fixed-point divider really got
  const double period = 1.0 + (div >> ADC_DIV_INT_LSB) + (div & 0xff) / 256.0;
  const double adcRate = clk / period;
  const double rate = adcRate / step;

  dma_channel_config c = dma_channel_get_default_config(dmaCh);
  channel_config_set_transfer_data_size(&c, DMA_SIZE_16);
  channel_config_set_read_increment(&c, false);
  channel_config_set_write_increment(&c, true);
  channel_config_set_ring(&c, true, RING_BITS);
  channel_config_set_dreq(&c, DREQ_ADC);
  dma_channel_configure(dmaCh, &c, ring, &adc_hw->fifo, dma_encode_endless_transfer_count(), true);

  uint32_t irq = save_and_disable_interrupts();
  const uint64_t tStart = time_us_64();
  adc_run(true);
  restore_interrupts(irq);

  // output frame 0 = raw frames PRIME .. PRIME+os-1; its centre for channel 0:
  const double tFirst = tStart + 1e6 / adcRate * ((PRIME + (os - 1) / 2.0) * nch);
  Serial.printf("A %lu %.4f %.3f %lu %.3f\n", (unsigned long)nch, rate, adcRate,
                (unsigned long)os, tFirst);

  const uint32_t base = (uint32_t)ring;
  uint32_t lastPos = 0, rawWr = 0, rawRd = PRIME * nch;  // absolute conversion counts
  uint32_t outWr = 0, outRd = 0;                          // absolute output sample counts
  uint8_t pkt[8 + CHUNK * 2];
  bool overflow = false;
  while (!Serial.available()) {
    uint32_t pos = ((uint32_t)dma_hw->ch[dmaCh].write_addr - base) / 2;
    rawWr += (pos - lastPos) & (RING_SAMPLES - 1);
    lastPos = pos;
    if (adc_hw->fcs & ADC_FCS_OVER_BITS) { overflow = true; break; }
    // signed: at the start rawRd is ahead of rawWr (the PRIME samples aren't in yet)
    int32_t avail = (int32_t)(rawWr - rawRd);
    if (avail > (int32_t)(RING_SAMPLES - 2 * step)) {  // can't happen unless the CPU stalls
      uint32_t skip = ((uint32_t)avail - RING_SAMPLES / 2) / step * step;
      rawRd += skip;
      outWr += skip / os;
    }
    while ((int32_t)(rawWr - rawRd) >= (int32_t)step) {  // average (sum) os conversions per channel
      for (uint32_t ch = 0; ch < nch; ch++) {
        uint32_t sum = 0;
        for (uint32_t j = 0; j < os; j++) sum += ring[(rawRd + j * nch + ch) & (RING_SAMPLES - 1)] & 0x0fff;
        outRing[(outWr + ch) & (OUT_SAMPLES - 1)] = sum;
      }
      outWr += nch;
      rawRd += step;
    }
    if (outWr - outRd > OUT_SAMPLES - CHUNK) {  // host too slow: drop the oldest
      outRd += (outWr - outRd - OUT_SAMPLES / 2) / nch * nch;
    }
    uint32_t n = (outWr - outRd) / nch * nch;
    if (n < CHUNK) continue;
    n = CHUNK / nch * nch;
    if (Serial.availableForWrite() < (int)(8 + 2 * n)) continue;  // never block
    uint16_t *h = (uint16_t *)pkt;
    h[0] = 0xA55A;
    h[1] = (uint16_t)n;
    h[2] = (uint16_t)(outRd & 0xffff);
    h[3] = (uint16_t)(outRd >> 16);
    for (uint32_t i = 0; i < n; i++) h[4 + i] = outRing[(outRd + i) & (OUT_SAMPLES - 1)];
    Serial.write(pkt, 8 + 2 * n);  // one write = one flush
    outRd += n;
  }

  adc_run(false);
  dma_channel_abort(dmaCh);
  adc_fifo_drain();
  if (overflow) {
    uint16_t h[4] = {0xA5EE, 0, (uint16_t)(outRd & 0xffff), (uint16_t)(outRd >> 16)};
    Serial.write((const uint8_t *)h, sizeof(h));
  }
  configAdc();  // back to the stats-mode rate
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
    else if (c == 't') Serial.printf("T %llu\n", (unsigned long long)time_us_64());
    else if (c == 'd') {
      long n = Serial.parseInt();
      if (n >= 0 && n <= 16) OVERSAMPLE = n;
      Serial.printf("# oversample %d\n", OVERSAMPLE);
    }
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
