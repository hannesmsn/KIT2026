// Feather RP2350: stream 3 analog mics (A0, A1, A2) as raw samples over USB.
//
// One ADC, round-robin over the three inputs, paced by the ADC's own clock and
// moved by DMA, so all channels share one sample clock (needed for TDOA).
//   ADC clock 48 MHz / 333 = 144144 conversions/s  ->  48048 Hz per channel.
// Within one frame, channel k is converted k/144144 s after channel 0.
// The host corrects this fixed offset (see software/doa/doa_live.py).
//
// Packet (little endian):
//   magic   4 bytes  A5 5A 0F F0
//   seq     uint32   block counter (gaps = blocks the host missed)
//   frames  uint16   frames in this block (256)
//   drops   uint16   blocks skipped so far because USB was too slow (saturates)
//   data    frames * 3 * uint16, interleaved ch0 ch1 ch2 ch0 ... (12-bit values)
//
// Board: "Adafruit Feather RP2350 HSTX" in the arduino-pico core (rp2040:rp2040).

#include <Arduino.h>
#include "hardware/adc.h"
#include "hardware/dma.h"
#include "hardware/irq.h"

// Feather RP2350 (RP2350A): ADC inputs 0..3 = GPIO 26..29 = A0..A3.
// (The SDK's ADC_BASE_PIN resolves to the RP2350B value here, so not used.)
static const uint ADC_GPIO0 = 26;
static_assert(A0 == 26 && A1 == 27 && A2 == 28, "A0..A2 must be GPIO 26..28");

static const uint NCH = 3;
static const uint FRAMES = 256;               // 5.3 ms per block
static const uint BLOCK = NCH * FRAMES;       // samples per block
static const uint NBUF = 16;                  // ~85 ms of slack for USB hiccups
static const float ADC_DIV = 332.0f;          // conversion every 333 ADC clocks

static uint16_t bufs[NBUF][BLOCK] __attribute__((aligned(4)));
static uint16_t txbuf[BLOCK];
static volatile uint32_t blocksDone = 0;      // blocks fully written by DMA
static volatile uint32_t nextBuf = 2;         // next buffer index to hand to DMA
static uint32_t blocksSent = 0;
static uint32_t drops = 0;
static int dmaA, dmaB;

static void dmaIrq() {
  const int chans[2] = {dmaA, dmaB};
  for (int i = 0; i < 2; i++) {
    int ch = chans[i];
    if (dma_channel_get_irq0_status(ch)) {
      dma_channel_acknowledge_irq0(ch);
      blocksDone++;
      // The other channel is already running (chained). Re-arm this one with
      // the buffer after the one the other channel is filling.
      dma_channel_set_write_addr(ch, bufs[nextBuf % NBUF], false);
      nextBuf++;
    }
  }
}

static void setupDma(int ch, int other, uint16_t *dst) {
  dma_channel_config c = dma_channel_get_default_config(ch);
  channel_config_set_transfer_data_size(&c, DMA_SIZE_16);
  channel_config_set_read_increment(&c, false);
  channel_config_set_write_increment(&c, true);
  channel_config_set_dreq(&c, DREQ_ADC);
  channel_config_set_chain_to(&c, other);
  dma_channel_configure(ch, &c, dst, &adc_hw->fifo, BLOCK, false);
  dma_channel_set_irq0_enabled(ch, true);
}

void setup() {
  Serial.begin(115200);  // USB CDC, baud is ignored

  adc_init();
  adc_gpio_init(A0);
  adc_gpio_init(A1);
  adc_gpio_init(A2);
  uint first = A0 - ADC_GPIO0;                     // input 0
  uint mask = (1u << (A0 - ADC_GPIO0)) | (1u << (A1 - ADC_GPIO0)) | (1u << (A2 - ADC_GPIO0));
  adc_run(false);
  adc_select_input(first);
  adc_set_round_robin(mask);
  adc_fifo_setup(true, true, 1, false, false);
  adc_set_clkdiv(ADC_DIV);
  adc_fifo_drain();

  dmaA = dma_claim_unused_channel(true);
  dmaB = dma_claim_unused_channel(true);
  setupDma(dmaA, dmaB, bufs[0]);
  setupDma(dmaB, dmaA, bufs[1]);
  irq_add_shared_handler(DMA_IRQ_0, dmaIrq, PICO_SHARED_IRQ_HANDLER_DEFAULT_ORDER_PRIORITY);
  irq_set_enabled(DMA_IRQ_0, true);

  dma_channel_start(dmaA);
  adc_run(true);
}

void loop() {
  uint32_t done = blocksDone;

  if (!Serial) {            // nobody listening: just keep up
    blocksSent = done;
    return;
  }

  // Readable blocks: done-(NBUF-2) .. done-1 (two are in DMA's hands).
  if (done - blocksSent > NBUF - 2) {
    uint32_t skip = done - 1 - blocksSent;
    drops = (drops + skip > 0xFFFF) ? 0xFFFF : drops + skip;
    blocksSent = done - 1;
  }

  while (blocksSent < done) {
    uint32_t k = blocksSent++;
    memcpy(txbuf, bufs[k % NBUF], sizeof(txbuf));
    if (blocksDone - k > NBUF - 2) continue;   // overwritten while copying

    uint8_t hdr[12] = {0xA5, 0x5A, 0x0F, 0xF0};
    memcpy(hdr + 4, &k, 4);
    uint16_t f = FRAMES, d = (uint16_t)drops;
    memcpy(hdr + 8, &f, 2);
    memcpy(hdr + 10, &d, 2);
    Serial.write(hdr, sizeof(hdr));
    Serial.write((const uint8_t *)txbuf, sizeof(txbuf));
  }
}
