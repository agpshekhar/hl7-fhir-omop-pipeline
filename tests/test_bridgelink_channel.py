"""Checks on the committed BridgeLink channel, without running the engine.

The channel is an XML export. These tests pin the settings the rest of the pipeline
depends on, so an edit in the Administrator that changes one of them fails here first.
What the channel's scripts actually do with a message is tested end to end, against a
running engine, in CI's Compose job.
"""

import csv
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from labpipe.bridgelink.deploy import channel_id

ROOT = Path(__file__).resolve().parent.parent
BRIDGELINK = ROOT / "interfaces" / "bridgelink"
CHANNEL = BRIDGELINK / "lab-results-in.xml"
LIMITS = BRIDGELINK / "physiologic_limits.csv"
COMPOSE = ROOT / "docker-compose.yml"

# Where docker-compose.yml mounts interfaces/bridgelink/ inside the engine's container.
MOUNTED_LIMITS = "/opt/labpipe/bridgelink/physiologic_limits.csv"


@pytest.fixture(scope="module")
def channel():
    return ET.parse(CHANNEL).getroot()


@pytest.fixture(scope="module")
def script(channel):
    return channel.findtext("destinationConnectors/connector/properties/script")


def test_channel_has_a_fixed_id_and_name(channel):
    # A fixed id lets the deploy job overwrite the same channel on every run.
    assert channel_id(CHANNEL.read_text()) == "5d0c3f8e-7a1b-4c2d-9e4f-0a1b2c3d4e5f"
    assert channel.findtext("name") == "lab-results-in"


def test_source_is_an_mllp_listener_on_port_6661(channel):
    props = channel.find("sourceConnector/properties")
    assert channel.findtext("sourceConnector/transportName") == "TCP Listener"
    assert props.findtext("listenerConnectorProperties/port") == "6661"
    assert props.findtext("transmissionModeProperties/pluginPointName") == "MLLP"
    assert props.findtext("transmissionModeProperties/startOfMessageBytes") == "0B"
    assert props.findtext("transmissionModeProperties/endOfMessageBytes") == "1C0D"


def test_the_reply_is_the_ack_the_script_builds(channel, script):
    # The source answers with responseMap 'ack', after the destination has run, so the
    # sender's ACK or NAK always reflects what happened to the message.
    props = channel.find("sourceConnector/properties/sourceConnectorProperties")
    assert props.findtext("responseVariable") == "ack"
    assert props.findtext("respondAfterProcessing") == "true"
    assert "responseMap.put('ack'" in script


def test_messages_arrive_as_raw_text(channel):
    # Raw, not HL7V2: a message too broken for the engine's HL7 parser still reaches the
    # script, which answers with a NAK and a reason instead of a generic engine error.
    for tag in ("transformer", "responseTransformer"):
        for transformer in channel.iter(tag):
            assert transformer.findtext("inboundDataType") == "RAW"
            assert transformer.findtext("outboundDataType") == "RAW"


def test_one_destination_validates_and_stages(channel, script):
    destinations = channel.findall("destinationConnectors/connector")
    assert len(destinations) == 1
    dest = destinations[0]
    assert dest.findtext("transportName") == "JavaScript Writer"
    assert dest.findtext("enabled") == "true"
    # No queue: the ACK must wait for the write, never for a retry in the background.
    assert dest.findtext("properties/destinationConnectorProperties/queueEnabled") == "false"
    assert "INSERT INTO staging.raw_message" in script
    assert "ON CONFLICT (msh10) DO NOTHING" in script
    assert "INSERT INTO staging.error_queue" in script


def test_script_answers_with_each_acknowledgment_code(script):
    for code in ("'AA'", "'AE'", "'AR'"):
        assert code in script


def test_script_checks_the_required_segments(script):
    assert "var REQUIRED_SEGMENTS = ['PID', 'OBR', 'OBX'];" in script


def test_deploy_script_loads_the_mounted_limits_file(channel):
    deploy = channel.findtext("deployScript")
    assert MOUNTED_LIMITS in deploy
    assert "globalChannelMap.put('physiologicLimits'" in deploy
    # The mount the path depends on.
    assert "./interfaces/bridgelink:/opt/labpipe/bridgelink:ro" in COMPOSE.read_text()


def test_limits_file_has_one_valid_row_per_bmp_analyte():
    with LIMITS.open(newline="") as f:
        reader = csv.DictReader(f)
        # The deploy script expects exactly this header, so a change here is deliberate.
        assert reader.fieldnames == ["loinc", "analyte", "unit", "low", "high"]
        rows = list(reader)
    assert len(rows) == 8
    assert len({r["loinc"] for r in rows}) == 8
    for row in rows:
        assert "," not in row["analyte"]  # the deploy script splits on commas, no quoting
        assert float(row["low"]) <= float(row["high"])


def test_channel_file_holds_no_password(script):
    # Credentials come from the container's environment (.env), never from this file.
    assert "env.get('POSTGRES_PASSWORD')" in script


def test_engine_ports_are_published_on_localhost_only():
    compose = COMPOSE.read_text()
    assert '"127.0.0.1:${BRIDGELINK_ADMIN_PORT:-8443}:8443"' in compose
    assert '"127.0.0.1:${BRIDGELINK_MLLP_PORT:-6661}:6661"' in compose


def test_channel_starts_when_deployed(channel):
    assert channel.findtext("properties/initialState") == "STARTED"


def test_channel_version_matches_the_pinned_image(channel):
    pinned = re.search(r"innovarhealthcare/bridgelink:(\S+)", COMPOSE.read_text()).group(1)
    assert channel.get("version") == pinned
