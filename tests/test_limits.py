"""Tests for the physiologic limits, the numbers the engine uses to refuse a result."""

import csv
from decimal import Decimal

import pytest

from labpipe.common.limits import Limit, load_limits, outside_limits
from labpipe.lis.sample import ANALYTES
from tests.conftest import ROOT

SAMPLE_RESULTS = ROOT / "data" / "sample" / "bmp_results.csv"


@pytest.fixture(scope="module")
def limits():
    return load_limits()


def test_every_bmp_analyte_has_a_limit(limits):
    assert set(limits) == set(ANALYTES)


def test_every_sample_value_is_inside_the_limits(limits):
    # The limits catch data errors, never a real result: not one of the 10,648
    # committed results may break them.
    with SAMPLE_RESULTS.open(newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 10648
    broken = [r for r in rows if outside_limits(limits, r["loinc"], r["unit"], r["value"])]
    assert broken == []


def test_a_decimal_slip_is_outside(limits):
    limit = outside_limits(limits, "2823-3", "mmol/L", "45")  # potassium 4.5 typed as 45
    assert limit is not None
    assert (limit.analyte, limit.low, limit.high) == ("Potassium", Decimal("0"), Decimal("10"))


def test_the_limits_themselves_are_inside(limits):
    assert outside_limits(limits, "2951-2", "mmol/L", "110") is None
    assert outside_limits(limits, "2951-2", "mmol/L", "165") is None
    assert outside_limits(limits, "2951-2", "mmol/L", "165.1") is not None
    assert outside_limits(limits, "2951-2", "mmol/L", "109.9") is not None


def test_another_unit_or_an_unknown_code_is_not_checked(limits):
    assert outside_limits(limits, "2823-3", "mEq/L", "45") is None
    assert outside_limits(limits, "K", "mmol/L", "45") is None


def test_a_malformed_file_is_refused(tmp_path):
    bad = tmp_path / "limits.csv"
    bad.write_text("loinc,low,high\n2823-3,0,10\n")
    with pytest.raises(ValueError, match="expected header"):
        load_limits(bad)
    bad.write_text("loinc,analyte,unit,low,high\n2823-3,Potassium,mmol/L,10,0\n")
    with pytest.raises(ValueError, match="low above high"):
        load_limits(bad)


def test_limit_contains_is_inclusive():
    limit = Limit("2823-3", "Potassium", "mmol/L", Decimal("0"), Decimal("10"))
    assert limit.contains(Decimal("0")) and limit.contains(Decimal("10"))
    assert not limit.contains(Decimal("10.01"))
