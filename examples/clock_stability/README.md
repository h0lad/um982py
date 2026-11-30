# Clock stability

Calculate Allan deviation from receiver clock offsets.

## Run

Run from the repository root after [installation](../README.md#running-the-examples).

Connect to a receiver:

```bash
python -m examples.clock_stability --port /dev/ttyUSB0 --baud 921600 \
    --json out.json
```

Replay the captured TIME data:

```bash
python -m examples.clock_stability --replay /tmp/time.bin
```

## Inputs and results

The analysis needs at least 128 valid TIME samples at regular intervals. The
default live duration allows 128 samples at the requested interval. Short or
invalid captures produce an `insufficient_data` report and exit status 1.

## Understanding the result

Allan deviation describes clock frequency variation over different averaging
times. `phase_deviation` is tau multiplied by frequency Allan deviation, in
seconds. Time deviation (TDEV) uses modified Allan deviation.

The overlapping results give the number of second differences used at each
averaging time. Confidence bounds require an estimate of the effective degrees
of freedom, which depend on the noise process and correlations between terms.
The fitted slope is a heuristic noise classification. White and flicker
phase modulation can have the same Allan deviation slope.

## References

[Riley (2008), NIST SP 1065](https://doi.org/10.6028/NIST.SP.1065),
sections 5.2.4 and 5.3, and Tables 29–30 for the numerical reference.
