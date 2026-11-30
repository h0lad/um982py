# DSP tracking snapshot

Read per-channel DSP tracking data from UM982 receivers.
The console uses a dense engineering view: one receiver summary line, aligned
channel rows and aligned satellite-state rows. It shows Doppler, C/N₀, the raw
carrier tuning word, and the last stored pseudorange with its GPS time of
week. A second `DETAIL` block prints the remaining channel, observation,
receiver, ephemeris and GLONASS work fields in compact `key=value` rows. JSON
includes RF calibration, lock and status fields, six diagnostic words, the
normalized accumulator, and the raw record bytes.

## Capture

Run from the repository root with the serial port free.

```bash
PYTHONPATH=src python3 -m examples.dsp_tracking --port /dev/ttyUSB0 \
    --save-ram dsp-snapshot --json dsp.json
```

By default the reader enters the boot menu from the running application.
If the receiver already shows the boot prompt, use:

```bash
PYTHONPATH=src python3 -m examples.dsp_tracking --port /dev/ttyUSB0 --boot-menu
```

With `--boot-menu` the reader waits for the boot prompt before sending
anything. Inside the boot menu it loads the RAM helper and uses its memory
read protocol. The helper compresses each read into an LZ4 block, so all
windows of a `--receiver-state` capture (1.0 MiB) take about 3.5 s instead
of about 15 s at 921600 baud. Application commands such as `RANGE`,
`PTOBSINFO`, and `RAWBBPKG` need the running receiver application. The
helper resets the receiver after the snapshot, and the example reports
whether the application responds again. The tracking firmware does not run
while the helper is resident: two reads one and a half seconds apart
returned identical channel, time and RF windows. A snapshot therefore shows
the state at the moment of the reset and causes a break in live logging.
Use [raw DSP tracking](../raw_data_tracking/README.md) for application logs.

## Follow

`--follow N` repeats the snapshot every `--interval` seconds, measured from
one snapshot start to the next, and `--follow 0` runs until Ctrl-C:

```bash
PYTHONPATH=src python3 -m examples.dsp_tracking --port /dev/ttyUSB0 \
    --receiver-state --follow 0 --interval 60 --json follow.json
```

Each cycle enters the boot menu, reads the windows, restarts the application
and restores the runtime settings captured before the first snapshot. Until
the next snapshot the example polls `RANGE` once per second from the running
application, which leaves the log subscriptions unchanged. A `SNAP` block
summarizes each snapshot: start time, read time, whether the settings were
restored, the receiver line with the per-constellation clock offsets, and
the channel count with C/N₀ mean and maximum. `LIVE` lines show the RANGE
epoch, signal and satellite counts, C/N₀ and signals per system. The
receiver needs time to reacquire after each restart, so the first `LIVE`
lines of a cycle show fewer signals, and an interval shorter than about
60 s samples a receiver that has not settled.

The JSON holds one full report per snapshot under `snapshots`, with its
number, start time and read time, and the RANGE summaries under `live`.
With `--save-ram DIR` every snapshot is archived in `DIR/0001`, `DIR/0002`
and so on, each replayable with `--replay`. An interrupted run still writes
the completed snapshots.

## Replay

```bash
PYTHONPATH=src python3 -m examples.dsp_tracking --replay dsp-snapshot --json replay.json
```

`--save-ram` creates a new directory with `tracking.bin`, `channels.bin`
and `rf_calibration.bin`. Replay works without the RF window and reports
unavailable Doppler as JSON `null`. New captures cover all seven frequency
positions in DSP measurement bank zero. Older archives with 157 channel
pointers still replay with the available positions. Snapshots can include
channels still acquiring. Use `--follow` when you need RAM snapshots
together with a continuous `RANGE` time series.

The JSON `observation` object also carries the DSP carrier phase in cycles,
its separately stored reference, their difference, and the internal epoch
counter. Phase uses the DSP sign convention and is reported when the
tracker's phase flag is set. The integer GPS time tag is measured in
milliseconds of week; its week number is absent.

`native_time_s` is the observation's fractional time tag, and
`native_time_scale` labels its scale. GPS and Galileo values are
seconds-of-week in GPST and GST, BeiDou values are seconds-of-week in BDT,
and GLONASS values are seconds-of-day in GLOT. The BDT tag is about 14
seconds behind GPST. GLOT is UTC(SU)+3h; conversion to GPST also requires
the date's leap-second offset and day rollover handling. Keep the native
scale when comparing records. The tag helps detect per-channel epoch skew;
the RAM windows are read sequentially, not atomically, and retained channel
records can be stale.

Records include the constellation, band, carrier frequency and wavelength.
The additional positions recover GPS L2/L5, Galileo E5a/E5b/E6, BeiDou
B2a/B3 and GLONASS G2 from captured snapshots. For GLONASS, the RF channel
and the satellite identity are separate. A missing satellite identity
means the receiver has not assigned a PRN to that channel.

The `observation` object also contains the receiver's pseudorange and phase
standard deviations, its phase-lock counter in milliseconds and its stored
Doppler for that epoch. The outer `doppler_hz` is reconstructed from the
carrier tuning word. The two Dopplers can differ. Apply the receiver's
standard deviations as model inputs and validate them against the residuals
of the experiment.

## Receiver-wide state

```bash
PYTHONPATH=src python3 -m examples.dsp_tracking --port /dev/ttyUSB0 \
    --receiver-state --save-ram dsp-full --json dsp-full.json
```

The tracking window can supply eight RF AGC codes in DSP order. These are
gain register codes. The optional windows also provide the following data
in JSON under `receiver_state`.

| Output | Description |
| --- | --- |
| GPS week and time of week in milliseconds | Receiver time at capture |
| Raw sensor channel and two ADC values | Unscaled sensor readings |
| Retained diagnostic messages | Antenna status, RF gain state, and leap-second state |
| `clock_state`: receiver clock offset per constellation, system times and GLONASS N4/NT | Inter-system biases of the receiver's own solution |

### Inter-system biases

No receiver log reports the clock offset per constellation. The DSP keeps one
for GPS, BeiDou, Galileo and GLONASS, together with each system's time of week
(GLONASS: time of day in UTC(SU) + 3 h) and week. The decoder first checks a
layout signature in memory. If it does not match, `clock_state` is `null`.
The console prints them as
`CLK gps=… isb GLONASS=… BEIDOU=… GALILEO=…`.

`inter_system_bias_s()` is each constellation's offset minus the GPS offset.
`bias_vector_consistent` reports whether a separately stored bias vector
equals these differences. It did so exactly in every capture checked. The offsets have the sign of the RECTIME clock offset, so pseudoranges
follow P = ρ − c·offset. RTKLIB's receiver clock and its `GLO-GPS`, `GAL-GPS`
and `BDS-GPS` offsets have the opposite sign.

Verification:

| Check | Result |
| --- | --- |
| Time tags against the capture epoch | GPS TOW equals the last logged epoch. BDT is 14 s earlier. GLONASS equals UTC + 3 h. N4/NT matches the calendar date |
| GPS slot against RECTIME at the same epoch | 8.7 ns and 77 ns in two captures |
| Biases in three captures (GLO, BDS, GAL) | −50/−36/−44 ns, −15/−17/−18 ns, −6/+0.3/−7 ns |
| RTKLIB on 10 minutes of the same receiver's OBSVM, sign flipped | GLO −27 (free SPP) and −39 ± 2 ns (fixed position). BDS −18 and −23…−26 ± 5 ns. GAL +8 and −10 ± 4 ns |

The indoor test site has 30–100 ns of multipath per satellite. A single epoch,
or the 45 s before a capture, therefore cannot check the biases independently.
The 10-minute averages above are the meaningful comparison. Each capture
restarts the receiver, so these values describe the solution state just before
the restart.

Replay automatically reads the additional files when present. Cached messages
may predate the binary state. Buffer order does not establish chronology.
NAVPOS and NAVVEL notices are also parsed into typed position and velocity
records. Their ECEF values agree with `BESTNAVXYZ` to within normal solution
noise across capture epochs.

## Satellite positions

`--satellite-states` also reads four per-constellation state tables and writes
their valid entries under `satellite_positions` in JSON:

```bash
PYTHONPATH=src python3 -m examples.dsp_tracking --port /dev/ttyUSB0 \
    --satellite-states --save-ram dsp-orbits --json dsp-orbits.json
```

The output includes ECEF position (metres), velocity (metres per second),
state flags, and native-system time tags. ``state_time_ms`` stamps the ECEF
state; ``secondary_time_ms`` stamps the range and sky-geometry fields, which
can be older. The time-scale label is GPST, GST, BDT, or GLOT. Entries marked
unavailable or with non-finite position values are omitted. Other state values
remain undecoded. Captures are not atomic, and state tags can predate the
snapshot time. These are geometry states, not broadcast ephemeris parameters.

Live states from all four constellations were checked against same-issue
broadcast ephemerides propagated to each record's own state time. Position
residuals were at most 0.4 km and ECEF velocity differences at most 0.14 m/s.
Some residuals are near zero and others cluster around 0.3 km, following the
ephemeris issue time; this is broadcast-orbit accuracy, not an external
precise-orbit product. `SATECEF` is not a same-epoch reference: its positions
were 3.0–3.5 km from the same broadcast ephemerides at the `SATECEF` header
time, and its 10-second offset from the DSP state time adds about 30 km of
satellite motion. Older archives with shorter GPS or GLONASS windows replay
as record-aligned prefixes; only the captured entries are decoded.

GPS, Galileo and BeiDou records also retain satellite-clock-corrected range,
raw pseudorange and approach rate at `secondary_time_ms`, plus elevation and
azimuth in radians. Against the same broadcast ephemerides and a surveyed
receiver position, range residuals were at most 46 m, pseudorange residuals
at most 20 m except two outliers near 100 m, approach-rate residuals at most
0.5 m/s, elevation residuals at most 0.25 degrees and azimuth residuals at
most 1.3 degrees. Across eight RAM snapshots, using the secondary time reduced
the range disagreement from up to 17 km to below 600 m; the broadcast check
above tightens that to tens of metres. The age field equals the whole seconds
between the secondary time and the `t_oe` in the receiver's broadcast-ephemeris
RAM table, checked for all 92 GPS, Galileo and BeiDou states in one capture.
GLONASS records carry sky angles but no range triplet or age; their FDMA
channel is decoded from the high byte of the state flags and matched `GLOEPH`
`freqo` for every logged slot. Named flag properties expose the validity,
broadcast-path, ionosphere-path and diagnostic-status bits. Negative
elevations are retained: the DSP tracks satellites below the receiver horizon.

## Broadcast ephemerides

The library also decodes the receiver's broadcast-ephemeris copies from DSP
RAM. Every capture reads the `DSP_EPHEMERIS_MEMORY_WINDOWS` tables, and
`extract_dsp_ephemerides` returns GPS/BeiDou Kepler elements with clocks,
Galileo Kepler elements with both F/NAV and I/NAV clocks, GLONASS PZ-90
state vectors and BeiDou-3 B-CNAV ephemerides. GPS and BeiDou entries also
expose the native week and issue numbers, and each Kepler entry converts its
native week to GPS week. The GLONASS reference time is GLOT seconds of day.

B-CNAV entries (`DspCnavEphemeris`) carry ΔA and its rate instead of √A,
the Δn rate, the data prediction time t_op, the B1C and B2a group delays
(TGD_B1Cp, TGD_B2ap, ISC_B2ad), the four SISA indices, health, SISMAI and the
satellite type. `semi_major_axis_m` adds the reference axis of the satellite
type. On 2026-11-30 all ten `BD3EPH` log entries agreed field for field with
the retained records. RAM held one more satellite than the log reported.
t_op is the exception: the record keeps the latest broadcast value, while
the log can still report an earlier one for the same ephemeris issue. In two
captures 12 of 22 values were equal and the other 10 were 600 to 1800 s later
in RAM, never earlier.

A live check against `GPSEPH`, `GALEPH`, `BDSEPH` and `GLOEPH` found field-for-field
agreement for the 19 GPS, 16 BeiDou, 13 Galileo and 11 GLONASS log entries whose
issue was still the one retained in RAM. The two remaining GPS log entries had
already been refreshed when RAM was read. GPS IODC, BeiDou AODE fields, native
weeks and the derived GPS weeks also matched. Galileo group delays, both clock
sets and IODNAV matched exactly. GLONASS FT and flag nibbles also matched.
`extract_dsp_glonass_propagation` decodes the GLONASS propagated states, whose
reference times are the ephemeris issue times converted to GLOT seconds of day.

Observation records also expose the output-side clock correction at tracker
offset `0x90` when the optional `clock_reference` window is supplied. Against
uniquely matched `RANGE` observations, the correction is eight times
`clock_correction_s` with a median residual of about 5 m.

## Navigation parameters

Every capture also reads `DSP_NAVIGATION_MEMORY_WINDOWS`.
`extract_dsp_navigation_parameters` returns what a software receiver needs
besides the ephemerides:

| Output | Content |
| --- | --- |
| `gps_utc`, `galileo_utc`, `beidou_utc`, `beidou3_utc` | A0, A1 (A2 for B-CNAV), reference week and time, ΔtLS, ΔtLSF, WN_LSF and DN |
| `gps_klobuchar`, `beidou_klobuchar` | Klobuchar α and β with the satellite that broadcast them |
| `bdgim` | BeiDou-3 global ionosphere model, nine coefficients |
| `nequick` | Galileo ai0, ai1, ai2 and the five storm flags |
| `galileo_gps_offset` | GGTO A0G, A1G, t0G and WN0G |
| `glonass_time` | N4, NT, τ_GPS, τ_c, B1, B2 and KP |
| `gps_almanac`, `glonass_almanac` | Almanac orbits and clocks in radians, seconds and metres |

The console prints them as `NAV` lines and the JSON under
`navigation_parameters`. Reference times are in seconds of the native week.
BeiDou D1/D2 UTC parameters carry no reference time. Almanac inclinations are
full inclinations, so subtract 0.3 semicircles (GPS) or 63 degrees (GLONASS)
to compare with the broadcast correction.

On 2026-11-30 every value agreed with `GPSUTC`, `BDSUTC`, `BD3UTC`, `GALUTC`,
`GPSION`, `BDSION`, `BD3ION`, `GALION` and `GLOCLOCK`, all 32 `ALMANAC` and
all 24 `GLOALMANAC` records queried from the running application just before
the capture. Captures five days apart decoded consistently, for example GPS
reference week 2446 then 2447 and GLONASS day 1059 then 1065.

## References

- [DSP ephemeris layout and Python API](../../src/um982py/experimental/dsp_ephemeris.py)
- [Navigation parameters and Python API](../../src/um982py/experimental/dsp_navigation.py)
- [DSP tracking layout and Python API](../../src/um982py/experimental/dsp_tracking.py)
- [Receiver-wide memory layout](../../src/um982py/experimental/dsp_receiver.py)
- [RAM reader protocol](../../tools/boot-reader/um982_ram_reader.S)
