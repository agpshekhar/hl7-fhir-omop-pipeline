"""End-to-end tests through a running BridgeLink engine.

Every other test writes straight to staging, which keeps them fast. These send real
messages over MLLP to the engine and check what it answers and where each message
lands. They need the Compose stack (db and bridgelink) running with the pipeline
already loaded, so they only run when LABPIPE_ENGINE_TEST=1. CI sets it in the Compose
job; on your machine:

    docker compose run --rm pipeline
    LABPIPE_ENGINE_TEST=1 DATABASE_URL=postgresql://labpipe:labpipe@localhost:5432/labpipe \
        uv run pytest tests/test_engine.py -v
"""

import dataclasses
import os
import socket
import uuid

import psycopg
import pytest

from labpipe.common.mllp import Ack, frame, parse_ack, read_frame
from labpipe.hop1.store import run_hop1
from labpipe.hop2.load import run_hop2
from labpipe.lis.oru import build_oru, message_control_id
from labpipe.lis.sample import load_panels, sample_dir

pytestmark = pytest.mark.skipif(
    os.environ.get("LABPIPE_ENGINE_TEST") != "1",
    reason="needs the Compose stack; set LABPIPE_ENGINE_TEST=1",
)

ENGINE = ("127.0.0.1", 6661)


@pytest.fixture(scope="module")
def panel():
    """A real panel under a new accession, so each run sends a message never seen before."""
    first = load_panels(sample_dir())[0]
    return dataclasses.replace(first, accession=f"E2E{uuid.uuid4().hex[:8].upper()}")


@pytest.fixture(scope="module")
def conn():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        yield conn


def send(message: str) -> tuple[Ack, str]:
    """Send one message on its own connection. Return the parsed ACK and the raw reply."""
    with socket.create_connection(ENGINE, timeout=10) as sock:
        sock.sendall(frame(message))
        reply = read_frame(sock, bytearray())
    return parse_ack(reply), reply


def staged(conn, msh10: str) -> int:
    return conn.execute(
        "SELECT count(*) FROM staging.raw_message WHERE msh10 = %s", [msh10]
    ).fetchone()[0]


def queued(conn, msh10: str) -> list[tuple[str, str]]:
    return conn.execute(
        "SELECT ack_code, reason FROM staging.error_queue WHERE msh10 = %s", [msh10]
    ).fetchall()


def broken(panel, suffix: str, old: str, new: str) -> tuple[str, str]:
    """The panel's message with one piece swapped, under its own MSH-10."""
    good = build_oru(panel)
    control_id = f"{message_control_id(panel)}-{suffix}"
    assert old in good
    return control_id, good.replace(message_control_id(panel), control_id, 1).replace(old, new, 1)


def test_a_valid_message_is_acked_staged_and_reaches_omop(conn, panel):
    control_id = message_control_id(panel)
    ack, _ = send(build_oru(panel))
    assert (ack.code, ack.control_id) == ("AA", control_id)
    assert staged(conn, control_id) == 1

    run_hop1(conn)
    run_hop2(conn)
    # The panel's eight results are in MEASUREMENT, traced back through the crosswalk
    # and the FHIR Observations to this message's MSH-10.
    loaded = conn.execute(
        """
        SELECT count(*)
        FROM cdm.measurement m
        JOIN staging.crosswalk x ON x.omop_table = 'measurement' AND x.omop_id = m.measurement_id
        JOIN staging.fhir_resource f ON f.resource_type = x.fhir_resource_type AND f.id = x.fhir_id
        WHERE f.source_msh10 = %s
        """,
        [control_id],
    ).fetchone()[0]
    assert loaded == 8


def test_a_value_outside_physiologic_limits_is_naked_with_the_reason(conn, panel):
    potassium = next(r for r in panel.results if r.loinc == "2823-3")
    control_id, message = broken(panel, "K45", f"|{potassium.value}|mmol/L", "|45|mmol/L")
    ack, reply = send(message)
    assert ack.code == "AE"
    assert "Potassium 45 mmol/L is outside physiologic limits 0-10 mmol/L" in ack.text
    assert "\rERR||OBX^2^5|207^" in reply  # where the problem is, as an ERR segment
    assert staged(conn, control_id) == 0
    assert queued(conn, control_id) == [("AE", ack.text)]


def test_a_message_missing_a_required_segment_is_naked(conn, panel):
    good = build_oru(panel)
    pid = next(s for s in good.split("\r") if s.startswith("PID"))
    control_id, message = broken(panel, "NOPID", pid + "\r", "")
    ack, _ = send(message)
    assert (ack.code, ack.text) == ("AE", "Required segment PID is missing")
    assert staged(conn, control_id) == 0
    assert queued(conn, control_id) == [("AE", "Required segment PID is missing")]


def test_a_message_of_another_type_is_rejected(conn, panel):
    control_id, message = broken(panel, "ADT", "ORU^R01^ORU_R01", "ADT^A01^ADT_A01")
    ack, _ = send(message)
    assert ack.code == "AR"
    assert ack.text == "MSH-9 is ADT^A01^ADT_A01; this channel takes ORU^R01 only"
    assert staged(conn, control_id) == 0
    assert [code for code, _ in queued(conn, control_id)] == ["AR"]


def test_text_that_is_not_hl7_is_rejected_and_queued(conn):
    marker = f"not an HL7 message {uuid.uuid4()}"
    ack, _ = send(marker)
    assert (ack.code, ack.text) == ("AR", "The message does not start with an MSH segment")
    rows = conn.execute(
        "SELECT ack_code, msh10 FROM staging.error_queue WHERE raw = %s", [marker]
    ).fetchall()
    assert rows == [("AR", None)]
