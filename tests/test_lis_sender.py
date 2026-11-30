"""Tests for the MLLP sender, against the fake engine in conftest.py."""

import pytest

from labpipe.cli import main
from labpipe.lis.sender import DeliveryError, MLLPSender, parse_address, send_messages
from tests.conftest import ROOT, ack_for

SAMPLE = ROOT / "data" / "sample"


def message(control_id: str) -> str:
    return f"MSH|^~\\&|LIS|LAB|EHR|HOSP|20260101||ORU^R01^ORU_R01|{control_id}|P|2.5.1\rPID|1\r"


BATCH = [(cid, message(cid)) for cid in ("BMP000001-1", "BMP000002-1", "BMP000003-1")]


def test_every_message_is_sent_in_order_and_counted(fake_engine):
    engine = fake_engine()
    with MLLPSender("127.0.0.1", engine.port, timeout=2) as sender:
        counts = send_messages(sender, BATCH)
    assert (counts.accepted, counts.rejected, counts.resent) == (3, 0, 0)
    assert engine.received == [m for _, m in BATCH]
    assert engine.connections == 1  # one connection for the whole batch


def test_a_missing_ack_makes_the_sender_resend_the_same_message(fake_engine):
    # Stay silent for the first message received, then answer normally.
    engine = fake_engine(lambda msg, n: None if n == 1 else ack_for(msg))
    with MLLPSender("127.0.0.1", engine.port, timeout=0.3) as sender:
        counts = send_messages(sender, BATCH)
    assert (counts.accepted, counts.resent) == (3, 1)
    assert engine.received[0] == engine.received[1] == BATCH[0][1]
    assert engine.connections == 2  # the resend went on a fresh connection


def test_an_ack_for_another_message_is_not_taken_as_delivery(fake_engine):
    wrong = ack_for(message("SOMETHING-ELSE"))
    engine = fake_engine(lambda msg, n: wrong if n == 1 else ack_for(msg))
    with MLLPSender("127.0.0.1", engine.port, timeout=2) as sender:
        counts = send_messages(sender, BATCH[:1])
    assert (counts.accepted, counts.resent) == (1, 1)


def test_an_ae_is_counted_as_rejected_not_resent(fake_engine):
    engine = fake_engine(
        lambda msg, n: ack_for(msg, "AE", "Database down") if n == 2 else ack_for(msg)
    )
    with MLLPSender("127.0.0.1", engine.port, timeout=2) as sender:
        counts = send_messages(sender, BATCH)
    assert (counts.accepted, counts.rejected, counts.resent) == (2, 1, 0)
    assert len(engine.received) == 3


def test_a_message_that_never_gets_an_ack_raises_after_every_retry(fake_engine):
    engine = fake_engine(lambda msg, n: None)
    with MLLPSender("127.0.0.1", engine.port, timeout=0.2, retries=2) as sender:
        with pytest.raises(DeliveryError, match="3 attempts"):
            sender.send(BATCH[0][1], BATCH[0][0])
    assert len(engine.received) == 3


def test_parse_address_needs_a_host_and_a_port():
    assert parse_address("bridgelink:6661") == ("bridgelink", 6661)
    for bad in ("bridgelink", ":6661", "bridgelink:port"):
        with pytest.raises(ValueError):
            parse_address(bad)


def test_lis_cli_sends_the_sample_over_mllp(fake_engine, capsys):
    engine = fake_engine()
    exit_code = main(["lis", "--dir", str(SAMPLE), "--mllp", f"127.0.0.1:{engine.port}"])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert "1331 accepted (AA), 0 rejected, 0 resent" in out
    assert len(engine.received) == 1331
    assert engine.received[0].split("\r")[0].split("|")[9] == "BMP000001-1"


def test_lis_cli_exits_1_when_the_engine_rejects_a_message(fake_engine, capsys):
    engine = fake_engine(lambda msg, n: ack_for(msg, "AE", "Database down"))
    exit_code = main(["lis", "--dir", str(SAMPLE), "--mllp", f"127.0.0.1:{engine.port}"])
    assert exit_code == 1
    assert "BMP000001-1: AE Database down" in capsys.readouterr().out
