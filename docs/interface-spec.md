# Interface specification: lab results in

How the mock laboratory information system (LIS) sends basic metabolic panel (BMP) results to the hospital side of the pipeline, and what the hospital side promises in return. This is the contract between the two: a real lab joining this interface would be handed this document.

Status: draft, v0.1. The channel that implements it is `interfaces/bridgelink/lab-results-in.xml`.

## Parties

| Role | System | Identified in MSH as |
| --- | --- | --- |
| Sender | Mock LIS (`labpipe lis --mllp`) | MSH-3 `LABPIPE_LIS`, MSH-4 `LABPIPE_LAB` |
| Receiver | BridgeLink channel `lab-results-in` | MSH-5 `LABPIPE`, MSH-6 `LABPIPE_HOSP` |
| Downstream | Postgres staging (`staging.raw_message`, `staging.error_queue`), read by Hop 1 | (not on the wire) |

## Transport

- TCP, with MLLP framing: each message is wrapped in a start byte `0x0B` and the end bytes `0x1C 0x0D`. The acknowledgment comes back in the same framing on the same connection.
- Port 6661 on the engine. In Compose the sender reaches it as `bridgelink:6661`; on the host it is published on `127.0.0.1:6661` only.
- One persistent connection. The sender sends one message, waits for its acknowledgment, and only then sends the next, so messages arrive in order.
- Encoding: UTF-8 (MSH-18 `UNICODE UTF-8`).
- No TLS and no authentication on the MLLP port: it is reachable only inside the Compose network and on localhost. A production interface would add TLS or a VPN.

## Message

HL7 v2.5.1 `ORU^R01` (unsolicited observation result), one message per BMP panel. It follows the conventions of the HL7 Laboratory Results Interface (LOINC test codes, UCUM units) without claiming full LRI conformance.

Segments, in order: `MSH`, `PID`, `PV1`, `ORC`, `OBR`, `OBX` (one per analyte, eight for a BMP), `SPM`. Each segment ends with a carriage return (`\r`). Delimiters are the standard `|^~\&`.

### Required fields

A message missing any of these is refused (see validation rules).

| Field | Meaning | Example |
| --- | --- | --- |
| MSH-9 | Message type: `ORU^R01` | `ORU^R01^ORU_R01` |
| MSH-10 | Message control ID, unique per message. A resend keeps the same ID; a correction gets a new one | `BMP000001-1` |
| MSH-12 | Version: `2.5` or `2.5.x` | `2.5.1` |
| PID-3 | Patient identifier (MRN) | `100001^^^LABPIPE_HOSP^MR` |
| OBR-3 | Filler order number (the accession) | `BMP000001^LABPIPE_LAB` |
| OBR-7 | Collection date and time, with UTC offset | `19841030024248-0600` |
| OBX-3 | Test code (LOINC) | `2823-3^Potassium [Moles/volume] in Serum or Plasma^LN` |
| OBX-5 | Result value | `3.9` |
| OBX-11 | Result status (`F` final, `C` corrected) | `F` |

Expected but not enforced by the engine: OBX-6 units (UCUM), OBX-7 reference range, OBX-8 abnormal flag, OBX-14 and OBX-19 times, SPM-4 specimen type. A missing unit or specimen is a quality flag raised later in the pipeline, not a reason to refuse the message.

## Validation rules

The receiver checks each message in this order.

1. **Message kind** (failure: `AR`, and no further checks). The message starts with MSH. MSH-9 is `ORU^R01`. MSH-12 is `2.5` or starts with `2.5.`.
2. **Completeness** (failure: `AE`). Every required field above is present; PID, OBR and at least one OBX are present.
3. **Plausibility** (failure: `AE`). For every OBX whose value type (OBX-2) is `NM`, OBX-5 is a decimal number, and if `interfaces/bridgelink/physiologic_limits.csv` has a row for that LOINC code and that exact unit, the value lies inside its limits (limits included). The limits and their source are listed in `SOURCES.md`. A result in another unit, or with a code the file does not list, is passed on unchecked.

All problems in a message are reported together, not only the first.

## Acknowledgment

The receiver answers every message with an HL7 `ACK^R01^ACK` (original acknowledgment mode). MSA-2 always echoes the MSH-10 it answers, which is how the sender matches an acknowledgment to a message.

| MSA-1 | Meaning | What the receiver did |
| --- | --- | --- |
| `AA` | Accepted | Wrote the message to `staging.raw_message`. A resend of an MSH-10 already staged is also `AA`, and is not staged twice |
| `AE` | Application error: the content is wrong | Wrote the message to `staging.error_queue` with every reason |
| `AR` | Application reject: the receiver does not take this kind of message | Wrote the message to `staging.error_queue` with the reason |
| `AR` | Staging unavailable (MSA-3 "Staging database unavailable; send again later") | Nothing: the message was neither staged nor queued |

A NAK (`AE` or `AR`) carries the first reason in MSA-3 and one ERR segment per problem:

| Field | Content |
| --- | --- |
| ERR-2 | Where: segment, sequence and field, for example `OBX^2^5` |
| ERR-3 | HL7 table 0357 code: `100` segment missing, `101` required field missing, `102` not a number, `200` unsupported message type, `203` unsupported version, `207` value outside physiologic limits or staging unavailable |
| ERR-4 | Severity: `E` |
| ERR-8 | The reason, in words |

Example, a potassium of 45 mmol/L (a slipped decimal point):

```
MSH|^~\&|LABPIPE|LABPIPE_HOSP|LABPIPE_LIS|LABPIPE_LAB|20261130002512+0000||ACK^R01^ACK|ACK-b10e3675-053c-41d1-a0b0-b667b0c58f75|P|2.5.1
MSA|AE|BMP000001-1|OBX 2: Potassium 45 mmol/L is outside physiologic limits 0-10 mmol/L
ERR||OBX^2^5|207^Application internal error^HL70357|E||||OBX 2: Potassium 45 mmol/L is outside physiologic limits 0-10 mmol/L
```

## Error handling

- Every refused message is kept, exactly as received, in `staging.error_queue` with its MSH-10 (empty if it had none), the code (`AE` or `AR`) and the reason. Nothing refused reaches Hop 1.
- A refused message is not fixed or retried by the receiver. The fix belongs at the source: correct the result and send it again, under a new MSH-10 if the content changed.
- If staging is down, the receiver answers `AR` and records an error in the channel's statistics. The message exists only at the sender until it is sent again.

## Retry policy (sender)

- The sender waits 10 seconds for each acknowledgment.
- No acknowledgment, a dropped connection, an unreadable reply, or an acknowledgment naming another MSH-10: the sender closes the connection, opens a new one and sends the same message again, up to 3 more times. A fresh connection means a late acknowledgment can never be mistaken for the answer to the next message.
- A resend is safe: the receiver stages by MSH-10 with `ON CONFLICT DO NOTHING`, so a message that arrives twice is staged once.
- After the last attempt the sender stops with an error naming the message. Nothing after it is sent, which keeps the order intact.
- `AE` and `AR` are final answers: the sender counts the message as rejected, prints the reason and moves on, and the run exits with code 1. It does not resend a NAK unchanged, since the same content would be refused again. (An `AR` for an outage is the exception a production sender would retry later; this sender leaves that to the next run.)

## Volumes and timing

The committed sample is 1,331 messages. The whole batch is acknowledged in 10 to 20 seconds on a laptop, one message at a time.
