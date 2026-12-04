# Spin slowly: three microphones can map a room

Three microphones on a spinning wheel can map where sounds come from, but only if the team treats the wheel as a slowly turning direction-finder rather than a Doppler instrument. Spinning microphones is an established idea. An academic single-microphone prototype spun at 24 to 42 revolutions per second located wideband sources to **5.4° mean error** ([Frontiers 2024](https://www.frontiersin.org/journals/signal-processing/articles/10.3389/frsip.2024.1341087/full)). A robot with just **two microphones spinning at about 0.2 rev/s** found up to four simultaneous talkers in a reverberant room with **1.8° to 3.7° azimuth error** ([arXiv 1804.05111](https://arxiv.org/pdf/1804.05111)). A commercial handheld acoustic camera spins **5 MEMS microphones at 2 rev/s** to build full sound images ([Forum Acusticum 2025](https://dael.euracoustics.org/confs/fa2025/data/articles/000754.pdf)). The research turned up no hackathon or hobby build that spins microphones on a wheel to map sound, so the concept is novel at that level. The hobby projects that come closest teach a blunt lesson: they fail on synchronization, drivers and noise far more often than on the math. The winning recipe for a 24 to 48 hour event is therefore conservative, and the team's parts fit it well:
- Mount the platform **horizontally** on a lazy-Susan bearing.
- Let the **STS3215 bus servo** turn it **step-and-stop**, using its 0.088° absolute encoder as the angle sensor.
- Put the three SEN0487 microphones at 120° on a radius of roughly **10 to 15 cm**, all sampled by the **Feather RP2350's single ADC** so they share one clock.
- A Pi Zero W on the platform forwards the audio, plus one camera still per step, over Wi-Fi to the **Jetson Orin Nano Super**.
- The Jetson runs **GCC-PHAT/SRP-PHAT** on each still window, rotates each map by the servo angle and accumulates. On top of that it layers sound classification, object detection and speech transcription over a 360° camera panorama.

Expect roughly 5° to 15° error indoors on broadband sounds; that figure is our estimate, not a published number. The last main section gives the full build for this hardware.

A note on evidence: statements with a linked source are sourced facts. Statements marked *(our calculation)* are standard-physics arithmetic with c = 343 m/s and a 48 kHz sample rate. Statements marked *(inference)* are engineering judgement drawn from the sources but not tested by them.

## Five formulas set every limit on a three-mic wheel

**Time difference of arrival (TDOA).** A far-away sound reaches two microphones d metres apart at slightly different times. If θ is the angle from the pair's broadside (the direction perpendicular to the line joining the mics), the delay is τ = d·sin θ / c, or in samples τ·f_s = (f_s/c)·d·sin θ ([arXiv 1811.11787](https://ar5iv.labs.arxiv.org/html/1811.11787)). At 48 kHz, one sample corresponds to **7.1 mm of acoustic path**. For a pair 0.26 m apart, delays therefore span only about ±36 samples, and one sample of delay error equals about 1.6° near broadside *(our calculation)*. Rounding delays to whole samples noticeably hurts accuracy when spacing is small or the sample rate is low. Zero-padding the cross-spectrum before the inverse FFT, or fitting a parabola through the correlation peak and its two neighbours, recovers sub-sample precision; FFT plus quadratic interpolation matched the exact method at interpolation factors of 2 to 32 ([arXiv 1811.11787](https://ar5iv.labs.arxiv.org/html/1811.11787)).

**GCC-PHAT** is how you measure τ robustly. Take the FFTs X₁[k] and X₂[k] of the two microphone frames and form the whitened cross-spectrum X₁[k]·X₂*[k] / (|X₁[k]|·|X₂[k]|). Inverse-transform it and pick the lag with the largest value ([arXiv 1811.11787](https://ar5iv.labs.arxiv.org/html/1811.11787)). Dividing by the magnitudes (the "phase transform") throws away loudness and keeps only phase. Every frequency then votes equally on the delay, which sharpens the peak and makes it less sensitive to room colouration.

**SRP-PHAT** (steered response power with phase transform) turns pairwise delays into a direction map. For each candidate direction on a grid, compute the delay that direction would produce on every mic pair, read off each pair's GCC-PHAT value at that delay, and sum them ([arXiv 1811.11787](https://ar5iv.labs.arxiv.org/html/1811.11787)). Three microphones give three pairs, of which two are independent. That is enough for a unique azimuth over the full 360° within the plane of the mics, with none of the front/back ambiguity a single pair suffers *(inference, practical toolkit synthesis)*. SRP-PHAT is attractive for a rotating array because its output is a 360-bin vector that can simply be shifted by the wheel angle and added up.

**Spatial aliasing** is the acoustic version of sampling a signal too slowly. Phase differences are unambiguous only if mic spacing is below half a wavelength, d < λ/2, which means f < c/(2d). Half-wavelength spacing "prevents grating lobes in the visible region of the array," and grating lobes are the spatial equivalent of time-series aliasing ([Wikipedia: Standard linear array](https://en.wikipedia.org/wiki/Standard_linear_array)). Three mics at 120° on radius r sit d = r√3 apart, so a 15 cm radius aliases above about **660 Hz** and a 33 cm bicycle rim above about **300 Hz** *(our calculation)*. This sounds fatal, since speech energy sits well above 300 Hz, but it mainly affects narrowband signals. For broadband sounds such as speech, claps or noise, GCC-PHAT still finds a single dominant correlation peak because only the true delay lines up across all frequencies *(inference)*. A two-mic ESP32 project took the strict route instead, zeroing every frequency bin above its 1.7 kHz aliasing limit for 10 cm spacing ([GitHub sound-localization-esp32](https://github.com/EkinUgurr/sound-localization-esp32)).

**Doppler** is the frequency shift a moving microphone hears. With mic speed v, the received frequency is f′ ≈ f·(1 + v·cos θ / c) *(standard physics)*. On a circle, the instantaneous frequency "fluctuates around the source frequency in a sinusoidal manner": frequency modulation whose phase encodes the source azimuth and whose depth depends on elevation and frequency, **but not on rotation speed** ([Frontiers 2024](https://www.frontiersin.org/journals/signal-processing/articles/10.3389/frsip.2024.1341087/full)). The modulation index is β = 2π·f·r/c *(our calculation)*. The trouble is size. A 15 cm radius at 1 rev/s moves at 0.94 m/s, which shifts a 1 kHz tone by only about ±2.7 Hz. That is far smaller than one 23 Hz bin of a 2048-point FFT at 48 kHz *(our calculation)*. At hackathon speeds, Doppler is a rounding error.

The real enemy at hackathon speeds is not Doppler but **orientation smear**: the array turns while a frame is being recorded. Swept angle per frame is ΔΘ = Ω·T_frame. On a humanoid robot head turning at 180°/s, uncompensated direction estimates lagged by about **40°**, and the bias roughly equalled half the angle covered during acquisition ([arXiv 2401.02386](https://arxiv.org/pdf/2401.02386v1.pdf)). A 1024-sample frame at 48 kHz lasts 21.3 ms. At 0.25 rev/s the array turns only 1.9° in that time and a rim mic moves about 5 mm, less than one sample of path. At 1 rev/s the turn grows to 7.7°, and a 2048-sample frame at 5 rev/s turns 77° *(our calculation)*.

The table collects these numbers for candidate geometries. Every entry is *(our calculation)*.

| Mic radius r | Pair spacing d = r√3 | Aliasing limit c/2d | Max lag at 48 kHz | Angle per sample (broadside) | Doppler on 1 kHz at 1 rev/s | Far-field distance 2D²/λ at 1 kHz / 4 kHz |
|---|---|---|---|---|---|---|
| 5 cm (taped near hub) | 8.7 cm | 1.98 kHz | ±12 samples | 4.7° | ±0.9 Hz | 0.06 m / 0.23 m |
| 10 cm | 17.3 cm | 990 Hz | ±24 samples | 2.4° | ±1.8 Hz | 0.23 m / 0.93 m |
| 15 cm | 26 cm | 660 Hz | ±36 samples | 1.6° | ±2.7 Hz | 0.52 m / 2.1 m |
| 33 cm (bicycle rim) | 57 cm | 300 Hz | ±80 samples | 0.7° | ±6 Hz | 2.5 m / 10 m |

Two further formulas complete the picture. Beamwidth, the ability to separate two sources, is roughly λ/D for aperture D. A 30 cm wheel at 2 kHz gives about 33°, and spinning never enlarges D beyond the wheel's diameter *(our calculation)*. Locating a single peak, however, can be much finer than the beamwidth: the 0.3 m rotating pair described below reached 1° to 2° *(inference from [arXiv 1804.03372](https://arxiv.org/pdf/1804.03372))*.

## Rotating arrays already work, from 1 mic at 34 rev/s to 5 mics at 2 rev/s

Published work falls into five lines, and together they bracket the team's three-mic wheel closely.

**Single fast-spinning microphones exploit Doppler.** Schasse, Tendyck and Martin sampled the microphones of a circular array in round-robin order, which is equivalent to "a single microphone moving on a circular track," and read direction from the phase of the induced frequency wobble ([VDE Verlag IWAENC 2012](https://vde-verlag.de/proceedings-en/453451011.html)). Their method reportedly handled up to five simultaneous speech sources in 2D ([Frontiers 2024](https://www.frontiersin.org/journals/signal-processing/articles/10.3389/frsip.2024.1341087/full)). Hioka et al. built a physically rotating microphone verified up to about 17 rev/s, but it was accurate only above 500 Hz and only for known single-frequency signals ([Frontiers 2024](https://www.frontiersin.org/journals/signal-processing/articles/10.3389/frsip.2024.1341087/full); [Auckland ResearchSpace](https://researchspace.auckland.ac.nz/handle/2292/41423)). The most thorough modern version is the Rotating Equatorial Microphone (REM) from FAU Erlangen and AudioLabs. It is **one omnidirectional mic on a 4.5 cm radius, spun at 24 to 42 rev/s**, sampled at 48 kHz and tested in a small low-reverberation room with loudspeakers about 1.3 m away ([Frontiers 2024](https://www.frontiersin.org/journals/signal-processing/articles/10.3389/frsip.2024.1341087/full)). For each of 360 candidate azimuths it "unmodulates" the signal and keeps the direction whose result is most spectrally focused. It achieved **5.4° mean error on wideband sources but 23° on pure tones**, failed outright at 125 Hz and 500 Hz, and found the second of two sources with 38.5° error ([Frontiers 2024](https://www.frontiersin.org/journals/signal-processing/articles/10.3389/frsip.2024.1341087/full)). The rig could spin at "at least 200 rotations per second," but wind and motor noise made recordings unusable above about 40 rev/s. It carried a second, unused microphone purely to balance the rotor ([AudioLabs REM page](https://audiolabs-erlangen.com/fau/assistant/lawrence/REM); [Lawrence MSc thesis 2023](https://www.audiolabs-erlangen.com/content/05_fau/professor/00_peters/01_students/2023_Lawrence_MSc.pdf)). Speed fluctuations forced the authors to precompute several compensation matrices, which "significantly" slowed processing ([Frontiers 2024](https://www.frontiersin.org/articles/10.3389/frsip.2024.1341087)).

**A slowly spinning microphone pair is the closest academic analogue.** Gala, Lindsay, Sun et al. mounted two MEMS microphones on a stepper motor (0.9° per step, Arduino-driven) atop a ground robot, with 0.3 m spacing ([arXiv 1804.03372](https://arxiv.org/pdf/1804.03372)). They computed the inter-mic delay by generalized cross-correlation and tracked azimuth, elevation and range with an extended Kalman filter. Rotation removed the "cone of confusion," the ring of directions a fixed pair cannot tell apart. Real-robot azimuth errors were **0.33° to 1.80°**, but elevation near the rotation plane was poor: **15° error at 0° elevation** against 0.24° at 55° ([arXiv 1804.03372](https://arxiv.org/pdf/1804.03372)). The companion paper rotated the pair at 2π/5 rad/s, about **5 s per revolution**, on a TurtleBot in a room with a 670 ms reverberation time. Over one rotation each source's delay traces a sinusoid: its phase gives azimuth and its amplitude gives elevation. Counting distinct sinusoids by DBSCAN clustering or RANSAC fitting gave **1.8° to 3.7° azimuth error for one to four simultaneous sources** ([arXiv 1804.05111](https://arxiv.org/pdf/1804.05111)). Source counting degraded with more sources: in simulation RANSAC counted correctly in 750 of 1,000 runs at five sources ([arXiv 1804.05111](https://arxiv.org/pdf/1804.05111)).

**Robot heads prove that a little rotation kills phantom directions.** Ma, May, Wierstorf and Brown put a binaural dummy head on a rotary module in reverberant rooms. Turning the head 60° toward the likely source cut single-talker error from about **60° to between 1° and 11°**. Spreading the turn over twelve 5° steps with 2 s signals reduced three-talker error to 18° to 31° ([White Rose ePrints](https://eprints.whiterose.ac.uk/110110/1/MaMayWierstorfBrown_ICASSP2015.pdf)). The mechanism matters for the team: a true source peak moves opposite to the rotation, while front-back phantoms and reflections do not move consistently, so re-aligning and averaging suppresses them. Anderson and Handzel used the same idea on a two-mic spherical robot head, reaching about ±2° over 360° ([ICRA 2004](https://www.bu.edu/anderssonlab/files/2013/08/IEEE_International_Conference_on_Robotics_and_Automation_2004_Andersson.pdf)). Tourbabin and Rafaely rotated a 4-mic NAO head and stacked frames from different angles. Effective array rank rose from 4 to 19.6, but **only for periodic, constant-amplitude sources** ([arXiv 2401.02386](https://arxiv.org/pdf/2401.02386v1.pdf)).

**Commercial products spin a few microphones and pin them to a fixed reference.** Seven Bel's "Sound Scanner," also sold by Polytec, is a handheld acoustic camera built on a rotating linear array. Seven Bel says up to 7 microphones on concentric circles sample more than 400 positions over a disc more than 2.5 m across. A **stationary microphone at the centre serves as the reference because it experiences no Doppler shift**, and a magnetic rotary encoder reports the angle ([Seven Bel](https://www.sevenbel.com/what-is-coherence-scanning-holography/)). The 2025 configuration uses 5 MEMS mics (1 at the hub, 4 on circles spanning 66 cm), a 21.3 kHz sample rate and **2 rev/s**, with the image overlaid on an optical camera ([Forum Acusticum 2025](https://dael.euracoustics.org/confs/fa2025/data/articles/000754.pdf)). Its "Coherence Scanning Holography" back-propagates each moving mic's signal to every candidate source point using the time-varying distance, then compares it with the hub mic. Compensation is exact only at the true source, so coherence peaks there ([Forum Acusticum 2025](https://dael.euracoustics.org/confs/fa2025/data/articles/000754.pdf)). Seven Bel pitches this as cheaper than conventional acoustic cameras, which it quotes at "40k€+" ([Seven Bel news](https://www.sevenbel.com/en/news/novel-acoustic-camera-addresses-price-vs-performance-dilemma)). Its own analysis shows the aperture-resolution trade-off: a main lobe under about 7.6° at 2.5 kHz needed an array diameter of about 1.06 m ([Forum Acusticum 2025](https://dael.euracoustics.org/confs/fa2025/data/articles/000754.pdf)).

**Aeroacoustics runs the trick in reverse.** To image a spinning fan with a fixed array, Herold and Sarradj interpolate signals between neighbouring microphones of a circular array to "simulate a rotating array," which makes the beamforming problem time-invariant again. With 90 microphones on three rings, the method worked only up to about 3 kHz, beyond which artefacts from azimuthal mic spacing appeared ([Herold & Sarradj BeBeC 2016](https://www-docs.b-tu.de/fg-akustik/public/veroeffentlichungen/herold_rotatingsources_bebec2016.pdf)). The open-source Acoular library includes this "rotating virtual array" capability ([PyPI acoular](https://pypi.org/project/acoular)).

| System | Mics | Rotation | Method | Reported result |
|---|---|---|---|---|
| REM, FAU Erlangen | 1 on r = 4.5 cm | 24–42 rev/s | Doppler unmodulation, histogram | 5.4° wideband, 23° tones ([Frontiers](https://www.frontiersin.org/journals/signal-processing/articles/10.3389/frsip.2024.1341087/full)) |
| Gala et al. robot | 2, 0.3 m apart | ~0.2 rev/s | GCC delay sinusoid, EKF / DBSCAN | 0.3–1.8° single, 1.8–3.7° up to 4 sources ([arXiv](https://arxiv.org/pdf/1804.05111)) |
| Ma/Brown KEMAR head | 2 (binaural) | 60° turn | GMM + posterior re-alignment | 60° → 1–11° single talker ([White Rose](https://eprints.whiterose.ac.uk/110110/1/MaMayWierstorfBrown_ICASSP2015.pdf)) |
| Seven Bel / Polytec | 5 (1 hub reference) | 2 rev/s | Doppler-compensated coherence imaging | Full image; no angle error published ([FA 2025](https://dael.euracoustics.org/confs/fa2025/data/articles/000754.pdf)) |
| NAO head (Tourbabin) | 4 | 180°/s | Spherical-harmonic MUSIC + motion compensation | 40° lag uncompensated, fixed by compensation ([arXiv](https://arxiv.org/pdf/2401.02386v1.pdf)) |

The pattern is clear *(inference)*. Fast spinning pays off only for single-mic Doppler designs that need near-anechoic rooms and custom demodulation. Slow spinning of two to five microphones gives robust, few-degree bearings. A Seven Bel-style coherent image additionally needs a non-moving reference microphone and an accurate encoder.

## Hobby builds stall on clocks, drivers and noise, not on math

The DIY record contains no spinning-wheel mapper, but plenty of three-mic localizers whose failures preview the team's risks. The most directly comparable is Cornell ECE4760's 2025 "$20 acoustic camera." It used **3 MEMS mics on a Raspberry Pi Pico, sampled round-robin at 50 kHz by one ADC with DMA**, ran cross-correlation for delays, and drew a VGA heatmap ([Cornell project site](https://ece4760.github.io/Projects/Spring2025/alk246_er495_srb343/index.html); [Hackaday 2025](https://hackaday.com/2025/06/27/audio-localization-gear-built-on-the-cheap)). Its key failure was geometric. Full (x, y) position from three pairwise delays worked only for sources inside the mic triangle; outside it the hyperbolas intersected "behind the microphones or at infinity," so the team switched to angle-of-arrival. Heavy windowing also proved useless because 8-bit quantization noise dominated ([Cornell: things that didn't work](https://ece4760.github.io/Projects/Spring2025/alk246_er495_srb343/4-things-that-did-not-work.html)).

A 2018 Cornell PIC32 build put three electret mics 0.5 m apart. Mismatched op-amp gain-bandwidth gave each channel a different phase shift, which moved the correlation peaks. Noise from the microcontroller on the shared 3.3 V rail also contaminated the audio, and even a button press shook the board. The goal shrank from 10° resolution to "which mic is closest" ([Cornell 2018](https://people.ece.cornell.edu/land/courses/ece4760/FinalProjects/f2018/jc2554_ap924/jc2554_ap924/jc2554_ap924/)). Georgia Tech's 2022 senior design used an 8-mic Matrix Voice with GCC-PHAT and reached **about 7.6° mean indoor error at 16 kHz**, against 1.7° in simulation at 96 kHz. Higher sample rates were too slow for a Raspberry Pi 3, and ill-conditioned matrices crashed the solver ([GT final report](https://eceseniordesign2022spring.ece.gatech.edu/sd22p11/finalwrittenreport.pdf)). That 7.6° is the best quantified hobby-adjacent benchmark, and it came from a static array with more than twice the team's microphone count.

Hackathon entries reinforce the "glue" lesson. Hack Western 2015's Acoustic Compass lost about **8 hours** to an undocumented Qt audio-read quirk ([Devpost](https://devpost.com/software/acoustic-compass)). HackHarvard 2019's TRICONE skipped timing entirely, used loudness as a distance proxy, and spent most of its time on Bluetooth and app-build problems ([Devpost](https://devpost.com/software/tricone)). A writer building a 16-mic UMA-16 acoustic camera reported that standard tools would not even record 16 channels and that audio-video sync needed custom Python. The same author found a $25 ReSpeaker 4-mic board with GCC-PHAT on white noise "surprisingly good" ([navat.substack.com](https://navat.substack.com/p/diy-acoustic-camera-using-uma-16)). Benn Jordan's sub-$400 UMA-16, Raspberry Pi 5 and Acoular camera found a hawk in a tree but published no accuracy figures ([Hackaday 2024](https://hackaday.com/2024/10/10/building-a-sound-camera-for-under-400)).

Mechanical scanning has a cautionary precedent too. Artem's first "sound camera," a mechanically scanned pinhole design, produced only "an image or two per minute" and was abandoned for a static 1,024-mic FPGA array ([Hackaday 2016](https://hackaday.com/2016/07/01/1024-pixel-sound-camera-treats-eyes-to-real-time-audio)). The nearest student "rotation" projects sidestepped spinning hardware altogether. CMU rotated the *target* on a servo turntable in front of a fixed 8-mic array ([CMU team page](https://course.ece.cmu.edu/~ece549/spring17/team22/website)), and MIT simulated rotation electronically by switching mics in a pseudo-Doppler direction finder ([MIT 6.101](https://web.mit.edu/6.101/www/s2016/projects/jpmawd_Project_Design_Presentation.pdf)). The only maker "rotating microphone" found is a musical Leslie-effect toy that uses a 1/4-inch TRS jack as an improvised slip ring ([Make](https://makezine.com/article/craft/music/how-to-rotating-microphone)).

The synchronization lesson deserves its own number. Successful cheap builds sample every mic on one ADC or one I2S bus. Two independent recorders with a typical 50 ppm clock mismatch drift apart by **2.4 samples per second**, about 17 cm of apparent path after 10 seconds, which swamps any useful delay *(our calculation)*. "Three phones taped to a wheel" will not work without heavy resynchronization *(inference)*.

## Rotation buys ambiguity-killing, not a bigger telescope

What can a spinning wheel actually add to three microphones? The literature supports three gains and rules out a fourth *(inference unless linked)*.

The first gain is **rotational diversity**. In each frame, real sources sit at fixed room angles while aliasing lobes, reflections and estimation errors sit at angles tied to the array's orientation. Once each frame's map is rotated into room coordinates and accumulated, true sources reinforce and artefacts smear out. This is the same mechanism that suppressed phantoms in the Ma/Brown head-rotation study ([White Rose ePrints](https://eprints.whiterose.ac.uk/110110/1/MaMayWierstorfBrown_ICASSP2015.pdf)). The second gain is **uniform accuracy**. A mic pair is sharp at broadside and blurry toward endfire (the direction along the pair's own axis), where the angle per sample grows as 1/cos θ. Rotation guarantees every source spends time near broadside of every pair. The third gain is **a sinusoidal signature**. Each pair's delay plotted against wheel angle traces a sinusoid per source, which can be fitted and counted as Gala et al. did ([arXiv 1804.05111](https://arxiv.org/pdf/1804.05111)).

What rotation does not do, absent extra hardware, is turn three mics into one large coherent "virtual array." Combining snapshots taken at different times coherently requires a time reference that persists across them: either a stationary reference mic on the same clock, as in Seven Bel's hub mic ([Seven Bel](https://www.sevenbel.com/what-is-coherence-scanning-holography/)), or periodic, constant sources, as in Tourbabin and Rafaely's frame stacking ([arXiv 2401.02386](https://arxiv.org/pdf/2401.02386v1.pdf)). Every multi-angle method also assumes the scene holds still for at least a revolution: same sources, same places, similar sound. A dog barking once or a passing car will smear or vanish ([arXiv 1804.03372](https://arxiv.org/pdf/1804.03372) states the stationary-source assumption; the consequence is inference).

Orientation choice decides what kind of map is possible. Three coplanar microphones resolve 360° within their plane but cannot tell a source above the plane from its mirror image below it. Spinning about an axis perpendicular to that plane never moves a mic out of the plane, so it cannot break the mirror. A bicycle wheel standing on its axle therefore maps the *vertical* plane and confuses left of the bike with right of it. A wheel lying flat like a turntable maps room azimuth, with only the harmless up/down fold *(inference)*. Elevation is poorly observable near the rotation plane in every published rotating system, from Gala's 15° error at 0° elevation ([arXiv 1804.03372](https://arxiv.org/pdf/1804.03372)) to REM's inability to distinguish θ from π−θ ([Frontiers 2024](https://www.frontiersin.org/journals/signal-processing/articles/10.3389/frsip.2024.1341087/full)).

Strategy choice follows directly. Option (a) treats each 10 to 20 ms frame as a static three-mic snapshot at a known wheel angle α and accumulates rotated SRP-PHAT maps. Option (b) spins fast and exploits Doppler. Option (b) has a peer-reviewed proof of concept, but it needed tens of revolutions per second, per-direction demodulation matrices, spectral subtraction of motor and wind noise, and a near-anechoic room ([Frontiers 2024](https://www.frontiersin.org/journals/signal-processing/articles/10.3389/frsip.2024.1341087/full)). No open-source implementation of it was found. Option (a) is the hackathon path *(inference)*.

## The team's build: Feather samples, servo steps, Jetson thinks

This section replaces a generic plan with one for the team's actual parts:
- three DFRobot SEN0487 analog MEMS microphones;
- an Adafruit Feather RP2350;
- a Raspberry Pi Zero W (v1.1);
- two cameras: a Joy-IT RB-CAMERA-JT-V2-120 (Sony IMX219, 8 MP colour, 120° wide-angle) and an OV9281 (1280×800 monochrome, global shutter, 2.85 mm f/2 lens);
- a Feetech STS3215 bus servo with its USB bus-servo adapter;
- a Jetson Orin Nano Super;
- a Raspberry Pi 4B as a spare.

Everything here is *(inference)* built on the cited evidence, except where linked. Hardware figures without a link are standard spec-sheet values that this research did not re-check.

### Architecture

```
ROTATING PLATFORM (lazy-Susan bearing, power bank + Pi Zero W at the hub)
  3× SEN0487 ──analog──► Feather RP2350 (A0–A2) ──USB serial──┐
  Joy-IT IMX219-120 ──ribbon──────────────────────────────────┴─► Pi Zero W ──Wi-Fi──┐
                                                                                      ▼
STATIONARY BASE                                                       Jetson Orin Nano Super
  STS3215 servo ◄──── bus-servo adapter ◄──── USB ──────────────────── (hotspot, time server,
                                                                        servo control, DSP,
                                                                        map, ML layers, UI)
```

| Part | Where | Job |
|---|---|---|
| 3× SEN0487 | Platform, 120° apart, r ≈ 10–15 cm | Analog audio |
| Feather RP2350 | Platform | Samples all three mics on its one ADC (one shared clock), streams raw blocks over USB |
| Pi Zero W v1.1 + Joy-IT IMX219-120 camera | Platform hub | Timestamps audio blocks, takes colour stills for the panorama, forwards both over Wi-Fi |
| OV9281 global-shutter camera | Spare | Backup camera; stretch use for camera-based angle tracking during continuous spin |
| STS3215 + bus adapter | Base | Turns the platform; its encoder **is** the angle sensor |
| Jetson Orin Nano Super | Base | Wi-Fi hotspot, time server, servo scanner, all signal processing, map, ML layers, UI |
| Pi 4B | Spare | Drop-in replacement for the Zero W if it cannot keep up |

### Priority decisions

| Priority | Decision | Recommendation | Why |
|---|---|---|---|
| 1 | Synchronization | All 3 mics on the **Feather's single ADC** | One clock for all channels; separate recorders drift 2.4 samples/s |
| 2 | Orientation | **Horizontal** platform on a lazy-Susan bearing, turned by the servo | 360° room-azimuth map; the servo only turns, the bearing carries the load |
| 3 | Geometry | 3 mics at **120° on r ≈ 10–15 cm**, glued rigidly, positions measured to ±2 mm | Balanced; ±24–36 lags at 48 kHz; far-field beyond ~1–2 m |
| 4 | Motion | **Step-and-stop** in servo position mode, 10° steps over 0–110°, ~1 s per step | No motor noise or blur in recorded windows; timing needs only ~100 ms sync |
| 5 | Angle | **STS3215 magnetic encoder** (0.088°, absolute) | No drift, no extra sensor; replaces the hall sensor |
| 6 | Algorithm | GCC-PHAT → SRP-PHAT per still window, rotate by servo angle, accumulate | Robust on broadband sound; rotation is a plain shift |

### Microphones and the Feather: one ADC, one clock

The SEN0487 is a purely analog module. Per DFRobot's overview, it:
- has an amplifier gain of 66 and idles at about 0.66·VCC;
- covers 100 Hz to 8 kHz;
- has a 59 dBA signal-to-noise ratio and −42 dB sensitivity.

Sources: [Mouser/DFRobot overview](https://www.mouser.lt/pdfDocs/Productoverview-DFRobot-SEN0487.pdf); [DFRobot wiki](https://wiki.dfrobot.com/Fermion_MEMS_Microphone_Sensor_SKU_SEN0487).

The Feather RP2350 brings out four 12-bit ADC pins ([Adafruit](https://learn.adafruit.com/adafruit-feather-rp2350)). Behind them sits a single ADC that converts the selected channels one after another ([PicoMite manual](https://yamavu.github.io/PicoMite_User_Manual/command/adc.html); [arduino-pico ADCInput](https://arduino-pico.readthedocs.io/en/latest/adc.html)). That is exactly what the project needs, because every mic is then sampled on the same clock. It has two consequences:

- **Sample rate.** 3 channels × 48 kHz = 144 ksps total, well under the RP2350's 500 ksps ADC limit. The mics stop at 8 kHz, so 48 kHz per channel is plenty. Sub-sample peak interpolation, not a higher rate, gives the timing precision.
- **Channel skew.** In round-robin sampling, each channel lags the previous one by Δ = 1/144 kHz ≈ 6.9 µs, which is ⅓ of a sample. Left uncorrected, that is a fixed 1–2° bias that turns with the platform, so rotation averaging does not remove it.
  - Correct it by multiplying channel j's spectrum by e^(−i·2π·f·j·Δ), for j = 0, 1, 2, before forming the cross-spectra.
  - Confirm the sign with the clap test: a clap equidistant from all three mics must give zero lag on every pair after correction.

Analog-specific precautions:

- **Headroom.** On 3.3 V the mics idle near 2.2 V, which leaves only about 1.1 V of upward swing. Loud sounds close to a mic will clip, so test from at least 1 m away.
- **Pre-processing.** Subtract each channel's mean, then band-pass 300–6000 Hz.
- **ADC noise.** The on-chip ADC is noisier than an audio codec. Use loud broadband test sounds such as pink or white noise, chirps or claps, and avoid pure tones.
- **Pad configuration.** Initialise the pins with `adc_gpio_init()` or arduino-pico's `ADCInput` so the digital input buffer is off. The RP2350 has a known pad erratum (E9), and these mics idle near 2 V.
- **Supply noise.** Power the mics from the Feather's 3V3 regulator. Add 10 µF + 100 nF capacitors at each mic, keep the analog wires short, and route them away from the Pi Zero's Wi-Fi antenna.

**Firmware** is deliberately dumb. Use `ADCInput(A0, A1, A2)` at 48 kHz per channel; check whether the library's rate argument is per channel or total. Write framed blocks to USB serial: a magic word `0xA5A5`, a uint32 sequence number, then 256 × 3 uint16 samples. That is 288 kB/s ≈ 2.3 Mbit/s, comfortably inside the Feather's 12 Mbit/s USB. The sequence number lets the Jetson resync and detect drops.

### Pi Zero W v1.1: a thin bridge, and when to swap in the Pi 4B

The Zero W v1.1 is a single-core 1 GHz board with 512 MB of RAM and 2.4 GHz-only Wi-Fi. Step-and-stop keeps its job small:

- **Audio.** A short Python script reads the Feather's serial stream in large chunks, stamps each block with `time.monotonic_ns()`, and forwards it over TCP to the Jetson.
- **Camera.** It takes **one still per servo step**, not a video stream, using Picamera2 or `rpicam-still`. It stamps the still with the same clock and sends the JPEG. A video stream would be the heaviest load on this CPU, so avoid it.
- **Cables.** Connect the Feather through the Zero's micro-USB port labelled "USB" (not "PWR"), using a micro-USB OTG to USB-C cable. The camera needs the narrower 22-pin "Zero" ribbon cable.
- **Power.** A power bank at the hub feeds the Zero's PWR port, and the Zero powers the Feather over USB.
- **Network.** Make the Jetson a Wi-Fi hotspot, because hackathon networks often block device-to-device traffic. Run `chrony` with the Jetson as time server so all Pi timestamps map onto the Jetson's clock.

**Pi 4B or Zero W?** Weight is not really the issue. A Pi 4B board is roughly 46 g against about 9 g for the Zero W, and on a bearing-supported platform the servo hardly notices. Balance matters more: put either board at the hub.

The real trade-offs:

| | Pi Zero W v1.1 | Pi 4B |
|---|---|---|
| CPU | 1 core | 4 cores |
| Wi-Fi | 2.4 GHz only | Dual-band (5 GHz avoids crowded hackathon 2.4 GHz) |
| USB | Micro-USB OTG adapter needed | Full-size ports, plain cable to the Feather |
| Camera cable | 22-pin Zero ribbon | Standard 15-pin ribbon |
| Power draw | Low | Several times higher; needs a power bank that holds 5 V at about 3 A peaks |

**Rule:** start with the Zero W. Switch to the Pi 4B if the Jetson sees dropped sequence numbers, if stills take too long per step, or if 2.4 GHz is congested.

### STS3215: the servo is the angle sensor

The servo's specs settle the orientation question:
- It senses its output angle with a 12-bit magnetic encoder, giving absolute 360° positions at 0.088° per step ([DFRobot](https://www.dfrobot.com/product-2961.html)).
- It offers four modes: position (default, absolute 360° with acceleration), closed-loop speed, open-loop speed, and step ([Feetech datasheet](https://www.mantech.co.za/datasheets/products/sts3215-200620a-1.pdf)).
- It reports position, speed, load, voltage and temperature over a serial bus that defaults to 1 Mbps ([Waveshare](https://docs.waveshare.com/ST3215_Servo)).

The camera loses on every count that matters: it drifts, it blurs, it depends on lighting, and it needs much more code.

**Scan procedure (position mode):**
1. Command the next angle and wait until the servo reports it has stopped moving.
2. Record about 0.5–1 s of audio and trigger one camera still.
3. Log (Jetson time, encoder angle, still/moving) and step on.
4. Drop the first and last 150 ms of every still window. With a constant angle inside each window, timestamps only need about 100 ms accuracy, which chrony beats easily. Gaps in servo noise in the audio also mark the windows, which gives a free cross-check.

**The 120° shortcut.** With three mics at 120°, turning the platform by 120° puts the mics back in the same positions, just relabelled. The audio gains nothing new beyond 0–110°.
- Sweep 12 steps of 10° for a refined map in about 12 s.
- Each single still window already yields a full 360° map, so the display can update every second while the sweep sharpens it.
- Do one full 360° turn only at start-up, for the camera panorama.

**Practical notes:**
- **Mechanics.** Mount the platform on a lazy-Susan bearing and let the servo only turn it. Do not hang the load on the horn.
- **Servo power.** Give the servo its own 7.4 V or 12 V supply, depending on version. Stall current reaches 2.7 A on the 12 V model ([Waveshare](https://waveshare.com/st3215-servo.htm)).
- **Holding hum.** If the servo hums or jitters while holding position, disable torque during the listen window. Bearing friction holds the platform, and the encoder can still be read.
- **Software.** Drive the servo from the Jetson through the bus adapter, using Feetech's `scservo_sdk` or LeRobot's Feetech driver.
- **Offset calibration, once.** Place a phone playing pink noise at a known room bearing. The SRP peak in the platform frame, plus the encoder angle, minus the known bearing gives the fixed offset between the encoder's zero and mic 1.
- **Stretch: continuous spin.** Use closed-loop speed mode and poll the position at about 100 Hz. This needs tight clock sync and records servo noise, so attempt it only after step-and-stop works.

### Camera: panorama, not angle

**Which camera.** The team has two candidates.

The Joy-IT RB-CAMERA-JT-V2-120 ([Joy-IT](https://joy-it.net/en/products/RB-CAMERA-JT-V2-120)):
- the same Sony IMX219 sensor as the official Raspberry Pi Camera v2, 8 MP (3280×2464) in colour;
- a 1.79 mm f/2.0 lens with a 120° diagonal view;
- distortion specified below 13.6%.

The OV9281 is a 1280×800 monochrome global-shutter sensor behind a 2.85 mm f/2 lens. Its sensor is about 3.84 × 2.4 mm (3 µm pixels), so that lens sees roughly 68° × 46° *(our calculation, assuming a rectilinear lens)*.

| | Joy-IT IMX219-120 | OV9281 |
|---|---|---|
| Colour | Yes; YOLO and other detectors are trained on colour, and the panorama looks better | Monochrome; detectors work on grey replicated to 3 channels, but somewhat worse |
| Field of view | ~120° diagonal (roughly 100° horizontal, *our estimate*); full people and ceiling in view | ~68° × 46°; more stills needed, little vertical coverage |
| Shutter | Rolling, which is irrelevant in step-and-stop because the platform is still | Global, which only matters for continuous spinning |
| Low light | Small 1.12 µm pixels, but the platform is still, so long exposures are fine | Large 3 µm pixels, better in dim halls |
| Pi Zero W support | Standard Raspberry Pi sensor, works out of the box with libcamera | Needs the `ov9281` overlay and a monochrome pipeline; more setup risk on a Zero |
| Distortion | Up to 13.6%; calibrate once | Small at this focal length |

**Decision:** put the **Joy-IT IMX219-120 on the platform**. Step-and-stop removes the OV9281's one big advantage (no motion blur or skew while moving), while the Joy-IT is colour, wide and plug-and-play. Keep the **OV9281 as a backup**. Its best stretch use is continuous-spin mode, where global shutter and high frame rates make camera-based angle tracking much more reliable. It is not worth putting a second camera on the Jetson: a stationary camera sees only part of the room, and the panorama already covers all of it.

**Capture settings on the Zero W.** Use the IMX219's 2×2-binned full-field mode (1640×1232) rather than the 8 MP full readout. The JPEGs stay a few hundred kB and capture fast, and the resolution is still plenty for YOLO. Fix the exposure, gain and white balance after the first frame so stills stitch without brightness jumps. The Joy-IT ships with a standard 15-pin cable, so the Zero W needs a 22-pin "Zero" camera ribbon.

**Lens calibration (about 15 minutes, once).** Print a checkerboard and take about 20 stills at different poses. Run `cv2.calibrateCamera`; if straight lines still bend at the edges, use `cv2.fisheye.calibrate` instead. That gives the exact mapping from pixel column to angle and lets you undistort before stitching and running YOLO.

**Placement.** Mount the camera at the hub, as close to the rotation axis as possible, looking outward horizontally. Off-axis mounting adds parallax between stills.

**Stitching by encoder.** With the encoder angle known for every still, no feature matching is needed. Two options:
- **Few stills, more processing.** During the start-up 360° turn, take about 8 stills (one every ~45°). Undistort each and place it on a cylinder at its encoder angle.
- **Slit-scan, simplest and most robust.** Take a still at every 10° step (36 stills) and keep only the central 10° vertical strip of each, where distortion is negligible. Butt the strips together in encoder order.

Calibrate pixels per degree either from the lens calibration or by shifting the servo 10° and measuring the offset between two frames with `cv2.phaseCorrelate`.

Because the panorama and the sound map share the servo's angle axis, the overlay, YOLO boxes and sound peaks line up automatically.

**Backup angle sensor.** If servo feedback ever fails, the camera can estimate rotation instead; for this job the OV9281's global shutter is the better camera. Add up the phase-correlation shifts between frames, and correct drift by matching each frame against the panorama or against ArUco markers taped to the walls.

### Jetson pipeline

1. **Receive.** Parse the TCP audio blocks (resync on `0xA5A5`, flag sequence gaps) and the stamped JPEG stills.
2. **Segment.** Map Pi timestamps to Jetson time and cut the audio into still windows using the servo log.
3. **Process each window:**
   - remove the DC offset, apply the skew correction, band-pass 300–6000 Hz;
   - take 2048-sample frames, compute GCC-PHAT for the three pairs, then SRP-PHAT over 360 one-degree bins in the platform frame;
   - average over the window, rotate by the encoder angle (`np.roll`), and add the result to the room map with decay.
4. **Track.** Peak-pick, run a simple Kalman filter per source, and push the result to the UI.

None of this needs the GPU. The GPU is for the demo layers below.

### What the Jetson can reasonably run

The Orin Nano Super's 8 GB of memory is shared by the CPU and GPU, so pick two or three models, not all of them.

**Core (CPU):** stream handling, servo scanning, panorama stitching, SRP-PHAT mapping, tracking.

**Strong, realistic demo layers:**
1. **Acoustic-camera panorama.** A heat strip over the stitched 360° image. This is the main deliverable.
2. **What it is.** A sound-event classifier (PANNs or YAMNet) on mic 1's audio from each still window labels the dominant direction: "speech", "fan", "typing".
3. **Which object.** YOLO (n/s size, TensorRT) on the panorama attaches each sound peak to the nearest detected object's bearing. Matching "person" boxes to the speech peak gives "who is talking" for free.
4. **Speech bubbles.** Whisper (base or small, via faster-whisper or whisper.cpp) transcribes speech, and the text is placed at the speaker's direction.

**Stretch layers:**
- **Distance without a second rig position.** Combine the sound bearing, the matched object's box, and a monocular depth model (e.g. Depth Anything V2 small, metric-indoor variant) to estimate range. That turns bearings into a top-down floor map of sound sources. The panorama is processed once, so speed does not matter.
- **Open-vocabulary matching.** CLAP turns audio into text labels, and YOLO-World looks for that text in the image. A match on bearing gives a confident "it's the coffee machine".
- **Scene narration.** A small 4-bit language model (around 3B parameters, via llama.cpp or Ollama) reads out the map. It is a gimmick, but cheap if memory allows.

**Not worth it in 24 h:**
- training any model;
- neural direction-finding from 3 mics (classical SRP-PHAT will beat it);
- separating overlapping speakers;
- 3D reconstruction.

### Libraries

- **pyroomacoustics 0.10.1** (May 2026). Room simulation plus SRP, MUSIC, NormMUSIC and FRIDA for arbitrary mic positions ([PyPI](https://pypi.org/project/pyroomacoustics); [docs](https://pyroomacoustics.readthedocs.io/en/latest/pyroomacoustics.doa.html)). The attribute that exposes raw grid power was not verified, so check the source or write the roughly 40-line SRP-PHAT in numpy directly.
- **Acoular 26.8** offers beamforming and deconvolution if wanted later ([PyPI acoular](https://pypi.org/project/acoular)).
- **Glue:** `numpy`/`scipy.signal`, `opencv-python` (phase correlation, panorama, ArUco), `pyqtgraph` or a small web UI, `scservo_sdk` for the servo, and Picamera2 on the Pi.
- **ML:** Ultralytics YOLO with TensorRT export, PANNs or YAMNet, faster-whisper or whisper.cpp, and optionally Depth Anything V2 and CLAP.

### Testing

1. **Simulate first.** In pyroomacoustics, place the three-mic array at each servo step angle around a white-noise source, and run the window-rotate-accumulate pipeline to fix sign conventions.
2. **Bench, platform still:**
   - tap each mic to confirm channel order;
   - clap equidistant from all three mics to confirm the skew correction;
   - record a quiet room with Wi-Fi streaming and the servo holding, to see the noise floor.
3. **Bearings.** Play a phone with pink noise or 200 Hz–8 kHz chirps at 0° and 90° to confirm angle signs, then run the offset calibration.
4. **Accuracy claim.** Mark eight bearings on the floor at 2–3 m, scan each, and report the mean absolute error. 5–15° would be respectable against Georgia Tech's 7.6° with a static 8-mic array ([GT report](https://eceseniordesign2022spring.ece.gatech.edu/sd22p11/finalwrittenreport.pdf)).

### Timeline and fallback ladder

| Hours | Goal |
|---|---|
| 0–4 | Feather firmware streaming 3 channels over USB straight into the Jetson; static test recordings (clap, pink noise at known angles) |
| 4–10 | Offline Python DSP: skew correction, GCC-PHAT, SRP-PHAT; servo scanner stepping 0–110° with the USB cable still attached |
| 10–14 | Pi Zero W bridge, Jetson hotspot, chrony; check for dropped blocks and Wi-Fi noise; Joy-IT stills plus checkerboard lens calibration |
| 14–18 | Live step-and-stop map; encoder-based panorama stitch and overlay |
| 18–24 | Demo layers (classifier, YOLO, Whisper); accuracy at eight bearings; rehearse |

**Fallbacks:**
- **Zero W too slow** → Pi 4B.
- **Wi-Fi fails** → run a USB cable from the Feather straight to the Jetson. The audio sweep covers only 0–110°, so the cable barely moves and no slip ring is needed.
- **Servo feedback fails** → camera-based angle.
- **Joy-IT camera or its driver fails on the Zero W** → OV9281 (monochrome; expect somewhat weaker YOLO), or move the camera to the Pi 4B.
- **Real-time fails** → record a scan and replay it as an animation.

### Demo visualization

1. **Lead** with the 360° panorama and a live heat strip that fills in step by step, like a radar sweep.
2. **Layer** class labels on the peaks, highlight the speaking person's YOLO box, and float Whisper speech bubbles at their bearings.
3. **Finish** with a "find the hidden phone" challenge for the judges and, if the depth stretch works, a top-down floor map of the room's sound sources.

## Conclusion

The literature reframes the team's idea. A spinning wheel does not make three microphones see farther or sharper, because aperture stays fixed at the wheel's diameter and Doppler at walking-pace rim speeds is a fraction of a hertz. What spinning does is make three microphones *honest*. Every artefact tied to the array's orientation (aliasing lobes, endfire blur, reflections) drifts around the room while real sources stay put, so averaging over angle cleans the map. Published rotating systems that exploited this, from a two-mic robot to a five-mic commercial scanner, all spun slowly and tagged every sample with an angle. The systems that chased Doppler needed lab conditions.

The deciding risks are therefore mundane: one clock, one angle sensor, a flat platform, and broadband test sounds. The team's hardware already covers the first two. The Feather's single ADC is the shared clock, and the servo's encoder is the angle sensor. What remains is mechanical balance, a clean Wi-Fi link, and disciplined testing. A team that nails those can credibly claim something no documented hackathon project has shown: a rotating three-mic sound mapper with a measured error. The Jetson then turns bearings into a scene, labelling what each sound is and which object makes it.

The most valuable stretch is not faster spinning but distance. One route is a second rig position, which turns bearings into a real map. The other is pairing each sound's bearing with a detected object and a monocular depth estimate. The next most valuable is a hub reference microphone, the commercial route to a true acoustic image.
