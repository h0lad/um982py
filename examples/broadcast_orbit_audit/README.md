# Broadcast orbit audit

Compare GPS broadcast orbits with a precise SP3 product and export radial,
along-track and cross-track differences with `--differences-csv`. The optional
`--plot` argument saves a figure when `matplotlib` is installed. The
[notebook](orbit_comparison.ipynb) plots the radial component using the included
RTKLIB fixture.

## Run

Run from the repository root after [installation](../README.md#running-the-examples).

Connect to a receiver:

```bash
python -m examples.broadcast_orbit_audit --port /dev/ttyUSB0 --baud 921600 \
    --duration 60 --record captures/ephemerides.bin \
    --sp3 products/reference.sp3 --json orbit-audit.json
```

Replay a capture:

```bash
python -m examples.broadcast_orbit_audit --replay captures/ephemerides.bin \
    --sp3 products/reference.sp3 --json orbit-audit.json
```

## Inputs and results

Use `--sp3` to provide a matching SP3-c or SP3-d product that explicitly uses
GPS time. Predicted orbit epochs are excluded unless `--include-predicted` is
set. The audit uses the SP3 point prediction flags. For a product that omits
them, use `--predicted-from-gps-seconds` with the documented start of its
prediction interval.
Use `--start-gps-seconds` and `--end-gps-seconds` to restrict comparisons
to the intended interval. Use `--causal` to select only ephemerides received
by each comparison epoch. The report records actual epoch bounds, ephemeris
receipt times, reference prediction flags and the SP3 file's SHA-256.

## Understanding the result

The SP3 product must cover the satellites and epochs being compared. Differences
measure agreement with that product, not rover position accuracy.

At 16:00 GPST on 2026-10-22, the supplied `GPSEPHA.bin` fixture gives orbit
differences below 2 m for G10, G12 and G19 against the IGS rapid SP3 product.
G17 differs by about 4,000 km. Its `Cic` and right-ascension coefficients
disagree with the matching IGS broadcast ephemeris (issue 129), and the
receiver's binary `GPSEPHB.bin` capture repeats both values. The cause
remains unknown. [IGS rapid orbit archive](https://igs.bkg.bund.de/root_ftp/IGS/products/2441/)

The optional SISRE score uses the GPS global-average weights
`SISRE = sqrt((0.98 R - c dT)^2 + (A^2 + C^2)/49)`. Other constellations have
their own weight factors, so do not reuse this score for BeiDou or Galileo
products without changing them.

## References

- Hilla (2010), SP3-c.
- [IS-GPS-200N](https://www.gps.gov/sites/default/files/2025-07/IS-GPS-200N.pdf),
  Table 20-IV for GPS orbit propagation.
- [Montenbruck, Steigenberger & Hauschild (2018), Multi-GNSS signal-in-space range error assessment](https://doi.org/10.1016/j.asr.2018.03.041),
  Advances in Space Research 61(12), 3020–3038, for the GPS SISRE weights.
