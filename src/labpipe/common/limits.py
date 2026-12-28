"""Physiologic limits: the lowest and highest value a living patient can have.

The limits live in interfaces/bridgelink/physiologic_limits.csv. The BridgeLink channel
reads that file when it is deployed and answers AE to any result outside it. This module
reads the same file, so tests and later tools (the mess injector, the quality scorecard)
use exactly the numbers the engine uses. The source is cited in SOURCES.md.

A limit applies only to its own LOINC code and its own unit. A result in another unit,
or with a code the file does not list, is not checked here: converting units is Hop 2's
job, and comparing across units would give a wrong answer.
"""

import csv
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

LIMITS_FILE = (
    Path(__file__).resolve().parents[3] / "interfaces" / "bridgelink" / "physiologic_limits.csv"
)
HEADER = ["loinc", "analyte", "unit", "low", "high"]


@dataclass(frozen=True)
class Limit:
    loinc: str
    analyte: str
    unit: str
    low: Decimal
    high: Decimal

    def contains(self, value: Decimal) -> bool:
        """True if value is inside the limits. The limits themselves count as inside."""
        return self.low <= value <= self.high


def limits_file() -> Path:
    """The limits CSV: LABPIPE_LIMITS_FILE if set, else the repo copy."""
    return Path(os.environ.get("LABPIPE_LIMITS_FILE", LIMITS_FILE))


def load_limits(path: Path | None = None) -> dict[str, Limit]:
    """Read the limits file into {LOINC code: Limit}. A malformed file is refused."""
    path = path or limits_file()
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != HEADER:
            raise ValueError(f"{path}: expected header {HEADER}, found {reader.fieldnames}")
        limits: dict[str, Limit] = {}
        for row in reader:
            limit = Limit(
                loinc=row["loinc"],
                analyte=row["analyte"],
                unit=row["unit"],
                low=Decimal(row["low"]),
                high=Decimal(row["high"]),
            )
            if limit.low > limit.high:
                raise ValueError(f"{path}: {limit.loinc} has low above high")
            if limit.loinc in limits:
                raise ValueError(f"{path}: {limit.loinc} is listed twice")
            limits[limit.loinc] = limit
    return limits


def outside_limits(limits: dict[str, Limit], loinc: str, unit: str, value: str) -> Limit | None:
    """Return the limit a result breaks, or None if it is inside or cannot be checked."""
    limit = limits.get(loinc)
    if limit is None or limit.unit != unit:
        return None
    return None if limit.contains(Decimal(value)) else limit
