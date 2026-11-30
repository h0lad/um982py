# Elevation mask optimizer

Find the highest elevation mask that meets the chosen geometry constraints.

## Run

Run from the repository root after [installation](../README.md#running-the-examples).

Connect to a receiver:

```bash
python -m examples.elevation_optimizer --port /dev/ttyUSB0 --baud 921600 \
    --minimum-satellites 8 --json mask.json
```

Replay the supplied capture:

```bash
python -m examples.elevation_optimizer \
    --replay tests/fixtures/captures/SATVIS2B.bin
```

## Inputs and results

`--minimum-satellites` sets the minimum satellite count for candidate masks.
`--ceiling` sets the highest mask to consider, in degrees.
`--max-pdop` bounds the unweighted PDOP, computed with one receiver clock per
constellation. The default bound is 6. Even with a high bound, the retained
satellites must have enough independent geometry to solve for position and all
clock states. The report includes the mask sweep and geometry epoch for
comparison.

The selected mask applies to the captured sky geometry.

## References

- Kaplan & Hegarty (2017), Understanding GPS/GNSS.
- The [GPS SPS Performance Standard](https://www.gps.gov/sites/default/files/2025-07/2020-SPS-performance-standard.pdf)
  also uses PDOP 6 in its GPS-only availability definition, Table 3.8-1.
