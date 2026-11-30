# User equivalent range error

Estimate user range error from position uncertainty and DOP.

## Run

Run from the repository root after [installation](../README.md#running-the-examples).

After verifying that PSRPOS and PSRDOP use the same unweighted geometry,
connect to a receiver:

```bash
python -m examples.uere_budget --port /dev/ttyUSB0 --baud 921600 \
    --assume-matched-geometry --json uere.json
```

Replay a capture:

```bash
python -m examples.uere_budget --replay /tmp/uere.bin --assume-matched-geometry
```

## Inputs and results

The calculation pairs computed SINGLE PSRPOS fixes with PSRDOP at the same
epoch. PSRPOS gives a count of satellites used, while PSRDOP carries a satellite
list. Equal counts can describe different sets, so the example requires
`--assume-matched-geometry`. The inversion also assumes unweighted geometry
and equal, independent range errors. Without the flag, the example reports
insufficient data.

## Understanding the result

The reported pseudorange sigma is a receiver measurement diagnostic, not total
UERE.

## References

- Kaplan & Hegarty (2017), Understanding GPS/GNSS.
- [ESA GNSS Data Processing, Volume I](https://gssc.esa.int/navipedia/GNSS_Book/ESA_GNSS-Book_TM-23_Vol_I.pdf),
  equation 6.45 for how geometry maps range errors into position errors.
