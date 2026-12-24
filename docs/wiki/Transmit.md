# Transmit

The kit is receive-first. Enable the Transmit tab in **Settings > Transmit** to use the HAM key, frame previews and setup guide.

The HAM key can open a transmit radio and stream samples while held. Frame previews build and validate data and log the intent without sending any RF.

<!-- Screenshot: Transmit tab with the HAM key, scope and safety checks. -->

## Compatible transmit radios

The backend uses the first SoapySDR device it finds with a transmit channel. It needs a driver that supports channel 0, complex float (CF32) streaming, the requested frequency and gain, and a sample rate of 1 MS/s for the HAM key and these frame builders.

- [LimeSDR Micro](https://limemicro.com/sdr/limesdr-micro/) is the M.2 PCIe radio the HAM backend was designed around. Its transmit range starts at 30 MHz.
- [LimeSDR Mini 2.0](https://limemicro.com/sdr/limesdr-mini-2-0/) is a compact USB option for portable VHF/UHF use, with the SoapyLMS driver.
- [LimeSDR USB](https://limemicro.com/sdr/limesdr-usb/) is a USB option for bench work, with the SoapyLMS driver.

These are candidates for the generic SoapySDR path. Actual RF operation has yet to be verified on this kit. Check the driver and sample rate support for your hardware before buying or transmitting. Receive-only SDRs cannot send.

## How to set it up

1. Fit the radio and install its firmware, host driver, SoapySDR Python bindings and NumPy. For the USB Lime radios see [Lime Suite NG](https://github.com/myriadrf/LimeSuiteNG). Use a suitable dummy load for initial bench tests. Stop other software holding the radio.
2. In **Settings > Transmit**, enable the Transmit tab and enter your station callsign (`tx_callsign`). You need a valid amateur licence for the band and mode you use. The callsign check validates the identifier format.
3. Open Transmit and check that the **TX radio** rail shows a radio. Reopen the tab after connecting hardware to refresh discovery (the device list is cached for ten seconds).
4. Pick the frequency and mode. The HAM key supports narrow FM (NFM), USB, LSB and CW on amateur bands from 30 MHz upwards. AM and WFM are receive-only choices. HF remains blocked by the HAM backend even with a radio that covers HF.
5. Once ready, turn on **Allow sending**. This starts off and resets when you leave the HAM page. The key enables only when the band, mode, callsign, transmitter lock and radio checks pass.
6. Hold the key to send and release it to stop. The desktop HAM key currently supplies no microphone input to the streaming backend, so its voice modes carry silence. CW uses the held key.

<!-- Screenshot: Setup and devices, with the hardware links. -->

## Safety checks

The HAM key uses `txstream.Stream` and the shared `txguard` transmitter lock. The backend rechecks the amateur band, 30 MHz floor, mode, callsign and gain before opening the stream. Only one transmission may hold the shared lock. Gain defaults to 0 dB and is capped at 40 dB by the guard. Output power depends on the radio.

The key is momentary. Releasing it, leaving the page, changing mode or losing window focus stops the stream. A heartbeat is sent while the key is held. The backend dead-man ends the stream if the heartbeat is missing for 1.5 seconds. Each press is capped at 180 seconds. The end of each over is logged.

## Frame preview

The **Frame preview** page builds APRS status, CCIR selective calling, DTMF, POCSAG pager messages, Security+ and KeeLoq remote frames, and RDS for bench testing. Select a mode, enter the frequency and target, and fill in any payload. **Preview (dry run)** runs the builder and `txguard.send(dry_run=True)`, showing the result and recent audit entries. The preview works without a TX radio.

`aiov2_ctl --transmit` does the same from a terminal, for FM, FSK, AFSK, RDS, signalling and remote frames. It is a dry run unless you add `--yes`, and `--dry-run` always wins. Sending from it has not been tried on the air. See `aiov2_ctl --transmit --help`.

<!-- Screenshot: Frame preview showing the three checks and audit log. -->

The bounded send path checks:

- Frequency and signal edges against the UK amateur allocations and ISM centre windows, with a separate FM bench guard for RDS.
- Callsign on amateur frequencies. The callsign is one to six letters or digits, with an optional SSID from 0 to 15.
- Single target. Broadcast or wildcard targets such as ALL, CQ or * are refused. RDS has an explicit FM-only broadcast exception.
- Gain, finite sample values, sample count and byte limits, and a maximum of 30 seconds per burst (up to 20 repeated frames).

The frequency determines whether the callsign gate applies. ISM centres such as 433.92 MHz are treated as ISM even where they fall inside an amateur allocation. APRS defaults to 144.800 MHz and signalling and remote frames default to 433.920 MHz. The RDS carrier guard allows 88.1 to 107.9 MHz for bench testing.

Dry runs log intent without opening the radio. Real bounded sends require a transmit radio and the shared lock. The audit file is `~/.local/state/aiov2/tx-audit.log`.

## Your licence

The frequency and callsign checks reduce mistakes. You are responsible for operating within your licence, regional regulations and permitted power levels.

## See also

- [SDR](SDR) for the receive side.
- [LoRa Mesh](LoRa-Mesh) for mesh radio and its own Allow sending control.
- [Troubleshooting](Troubleshooting) for device and driver problems.
