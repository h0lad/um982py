"""Read public GPS RINEX observations and broadcast orbits for offline examples."""

import importlib
import math
import warnings
from collections import defaultdict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

from um982py.experimental.orbit import KeplerElements
from um982py.gnss import GPS_EPOCH, WEEK_SECONDS

GPST_ORIGIN = GPS_EPOCH.replace(tzinfo=None)
_GPS_ELEMENTS = {
    "eccentricity": "Eccentricity",
    "mean_anomaly": "M0",
    "argument_of_perigee": "omega",
    "inclination": "Io",
    "right_ascension": "Omega0",
    "delta_n": "DeltaN",
    "idot": "IDOT",
    "omega_dot": "OmegaDot",
    "cuc": "Cuc",
    "cus": "Cus",
    "crc": "Crc",
    "crs": "Crs",
    "cic": "Cic",
    "cis": "Cis",
    "toe": "Toe",
    "af0": "SVclockBias",
    "af1": "SVclockDrift",
    "af2": "SVclockDriftRate",
    "tgd": "TGD",
}


@contextmanager
def rinex_parser() -> Iterator[ModuleType]:
    """Load GeoRinex only for workflows that read archived RINEX."""
    try:
        reader = importlib.import_module("georinex")
    except ImportError as error:
        raise ValueError(
            "this replay requires GeoRinex with Hatanaka support"
        ) from error
    with warnings.catch_warnings():
        # GeoRinex 1.16.2 uses the current xarray join defaults for each merge.
        warnings.filterwarnings(
            "ignore",
            message="In a future version of xarray",
            category=FutureWarning,
            module=r"georinex\.(nav3|obs2|obs3)",
        )
        yield reader


def gps_navigation(
    rinex: ModuleType, paths: Sequence[Path]
) -> dict[str, list[tuple[float, KeplerElements]]]:
    """Index healthy GPS navigation records by absolute time of ephemeris."""
    satellites: dict[str, dict[float, KeplerElements]] = defaultdict(dict)
    for path in paths:
        data = rinex.load(path, use={"G"})
        for label in data.sv.values:
            frame = data.sel(sv=label).to_dataframe()
            for item in frame[frame["health"] == 0].itertuples():
                row = item._asdict()
                axis, week = row["sqrtA"], row["GPSWeek"]
                values = {element: row[code] for element, code in _GPS_ELEMENTS.items()}
                if axis <= 0 or not all(
                    math.isfinite(v) for v in (axis, week, *values.values())
                ):
                    continue
                epoch = week * WEEK_SECONDS + values["toe"]
                toc = (row["Index"] - GPST_ORIGIN).total_seconds() % WEEK_SECONDS
                satellites[str(label)].setdefault(
                    epoch, KeplerElements(semi_major_axis=axis**2, toc=toc, **values)
                )
    return {label: sorted(entries.items()) for label, entries in satellites.items()}
