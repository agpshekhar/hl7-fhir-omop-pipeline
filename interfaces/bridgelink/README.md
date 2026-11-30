# BridgeLink channel

`lab-results-in.xml` is the one channel the pipeline runs in BridgeLink. `labpipe bridgelink deploy` (the `bridgelink-deploy` job in Compose) loads it into the engine and deploys it on every `docker compose up`, so the engine never depends on settings saved only inside its container.

## What it does

For each message it receives, the channel checks it, stores it, and answers:

| Outcome | When | Stored in | Reply |
| --- | --- | --- | --- |
| Accepted | The message passes every check below | `staging.raw_message` (a resend of a staged MSH-10 is skipped) | `AA` |
| Error | The content is wrong: a required segment or field is missing, a numeric value is not a number, or a value is outside physiologic limits | `staging.error_queue`, with every reason | `AE`, with the first reason in MSA-3 and one ERR segment per problem |
| Rejected | The channel does not take this kind of message: no MSH segment, MSH-9 is not `ORU^R01`, or MSH-12 is not HL7 v2.5 | `staging.error_queue`, with the reason | `AR`, same layout |
| Staging down | Postgres cannot be reached | Nothing (the error queue is in the same database) | `AR` "Staging database unavailable; send again later", and the channel counts an error |

The checks, in order:

1. **Can the channel take it?** The message starts with MSH, MSH-9 is `ORU^R01`, MSH-12 is `2.5` or `2.5.x`. A failure here is `AR`, and no further checks run.
2. **Is it complete?** MSH-10 is present; PID, OBR and at least one OBX are present; PID-3, OBR-3 and OBR-7 are filled; every OBX has OBX-3, OBX-5 and OBX-11.
3. **Is it believable?** For an OBX with value type `NM`, OBX-5 is a number, and if `physiologic_limits.csv` has a row for that LOINC code and that exact unit, the value is inside it (limits included). A value in another unit is left for Hop 2 to map, since comparing across units would give a wrong answer.

Each problem in a NAK is one ERR segment: ERR-2 the location (for example `OBX^2^5`), ERR-3 the HL7 error code from table 0357 (100 segment missing, 101 required field missing, 102 not a number, 200 message type, 203 version, 207 for a limit or an outage, the table's catch-all), ERR-4 `E`, and ERR-8 the text.

| Part | Setting |
| --- | --- |
| Source | TCP Listener on port 6661, MLLP framing (start `0x0B`, end `0x1C 0x0D`), Raw data type, so a message too broken to parse still reaches the script and gets a reason |
| Destination | "Validate and stage", a JavaScript Writer: runs the checks, writes to staging, builds the ACK and puts it in `responseMap` as `ack` |
| Response | `ack`: the source answers with the ACK the script built, after the write |
| Deploy script | Reads `physiologic_limits.csv` from `/opt/labpipe/bridgelink/` (this folder, mounted read-only by `docker-compose.yml`). A missing or malformed file stops the deploy |
| Credentials | Read from the container's environment (`POSTGRES_HOST`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, from `.env`). None are stored in the XML |

## Physiologic limits

`physiologic_limits.csv` holds one row per BMP analyte: LOINC code, analyte, UCUM unit, and the lowest and highest values a living patient can plausibly have. A value outside them is a data error (a potassium of 45 mmol/L is a slipped decimal point), not a clinical finding, so the engine refuses it. The limits are deliberately wide: critical values and delta checks are clinical rules, and belong to a separate rule simulator.

The numbers come from the concept dictionary of the ricu R package, which uses them to drop implausible values from ICU databases (see `SOURCES.md`). The engine and the Python code read the same file.

## Looking inside

The engine has no console of its own (the BridgeLink Web Administrator is a separate install). Its REST API and the staging tables are enough to see what it is doing:

- https://localhost:8443/api/ is the API's own documentation page, where each call can be tried in the browser (log in as admin / admin).
- `curl -sk -u admin:admin -H "X-Requested-With: me" https://localhost:8443/api/channels/5d0c3f8e-7a1b-4c2d-9e4f-0a1b2c3d4e5f/statistics` shows how many messages the channel has received, sent and failed. A NAK is not a failure: the channel handled the message as designed, so it counts as sent.
- `docker compose exec db psql -U labpipe -c "SELECT id, msh10, ack_code, reason FROM staging.error_queue ORDER BY id"` lists every rejected message and why.

Both ports are published on 127.0.0.1 only, since admin / admin is the image's default login.

## Changing it

This file is the source of truth, not the engine's copy.

1. Edit `lab-results-in.xml` (or edit the channel in the Web Administrator and export it over this file). To change a limit, edit `physiologic_limits.csv` and update its source in `SOURCES.md`.
2. Redeploy it: `docker compose run --rm bridgelink-deploy`.
3. Run `uv run pytest tests/test_bridgelink_channel.py`. Those tests pin the settings the rest of the pipeline depends on.

The XML records the engine version it was written for, so `docker-compose.yml` and this file change together when the image is upgraded.
