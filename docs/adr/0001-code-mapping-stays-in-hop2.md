# ADR 0001: Code mapping stays in Hop 2, not in the interface engine

- **Status:** Accepted
- **Date:** Phase 8

## Context

The pipeline has an interface engine (BridgeLink) in front of staging. Interface engines can do much more than receive and acknowledge: their channels can transform messages, look up codes in tables and rewrite them. Many hospitals map local lab codes to LOINC inside the engine, so that every system downstream gets standard codes.

This pipeline already maps codes in Hop 2: it reads FHIR, follows the OHDSI Athena vocabularies (LOINC for tests, UCUM for units, "Maps to" relationships) and lets each standard concept's domain decide the OMOP table. From Phase 9, local codes and unit variants arrive on purpose, and a code with no mapping goes to a review queue.

So the question is where mapping should happen: in the engine, in Hop 2, or in both.

## Decision

The engine validates and routes; it never changes what a message says. Code and unit mapping happens only in Hop 2.

The engine checks that a message is the right kind (ORU^R01, HL7 v2.5), is complete (required segments and fields), and is believable (numeric values inside physiologic limits). It stores accepted messages exactly as they arrived and answers with an ACK or a NAK with the reason. Hop 1 then changes only the shape of the data (HL7 v2 to FHIR), carrying codes as they came. Hop 2 is the one place that gives codes meaning.

## Reasons

- **One mapping, one place.** The vocabularies, the mapping cache and the unmapped-code queue all live with Hop 2. Mapping in the engine too would mean two tables that can disagree, and a result whose meaning depends on which path it took.
- **The raw message stays the evidence.** Staging keeps every message byte for byte. Lineage (`labpipe trace`) shows the original OBX next to the OMOP row; if the engine had rewritten the code, the stored message would no longer be what the lab sent.
- **Testable in code.** Hop 2's mapping is Python with unit tests and a round-trip test against Synthea. Mapping inside a channel is JavaScript in an XML file, testable only through a running engine.
- **Vocabulary updates.** A new Athena release changes mappings. Hop 2 reloads the vocabulary and rebuilds OMOP from the stored FHIR; nothing in the engine needs redeploying, and old messages are remapped by the same rules as new ones.
- **The FHIR layer stays honest.** Hop 1's FHIR output carries the source code as sent, so a FHIR consumer sees what the lab reported, not an interpretation.

## Consequences

- The engine accepts a message with a local code such as `K` instead of LOINC `2823-3`, as long as it is complete. Physiologic limits only apply to codes and units the limits file lists, so a local code is not range-checked at the engine; it is mapped, or queued for review, in Hop 2.
- An unmapped code is caught after staging, not at the door. That is deliberate: the message is valid HL7, and refusing it would push a vocabulary problem back to the lab as if it were a broken message.
- Downstream systems other than this pipeline would not get mapped codes from the engine. If one ever needed them, the right move is a second channel or a FHIR service fed from Hop 2's output, not mapping in the receiving channel.
