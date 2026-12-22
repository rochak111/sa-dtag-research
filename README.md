# SA-DTAG Research

## Project Overview

Safety-Aware Digital Twin and Adaptive Gamification Architecture (SA-DTAG).

This research investigates the architectural governance of digital
twin-informed adaptive gamification in healthcare through a configurable,
synthetic proof-of-concept implementation.

## Proposed Research Title

Digital Twin–Informed Adaptive Gamification in Healthcare:
A Safety-Aware Reference Architecture with Knowledge-Based Personalization

Status: Pending final author approval.

## Research Methodology

Design Science Research (DSR), supported by structured narrative
literature synthesis and controlled comparative experimentation.

## Primary Research Focus

- Bidirectional policy governance.
- Separation of engagement and authorized clinical-relevant state.
- Evidence-linked inbound state-transition governance.
- Decision binding and execution enforcement.
- Architectural traceability and configurability.

## Healthcare Use Cases

- UC01: Type 2 diabetes engagement support.
- UC02: Home-based post-stroke rehabilitation engagement support.

## Experimental Configurations

- B1: Safety-enabled baseline configuration.
- P1: Proposed enhanced inbound governance configuration.

## Research Boundaries

This project uses synthetic data exclusively.

It does not provide clinical diagnosis, treatment recommendations,
medication advice, clinical decision-making, or patient-specific medical
interventions.

The prototype is intended for technical research and is not approved
for clinical deployment.

## Current Status

The formative functional prototype is implemented and verified.

- 1024 passing automated tests.
- Eight successful formative demonstration runs.
- Two configurable healthcare contexts.
- Two controlled experimental variants.
- Deterministic closed-loop simulation.

Prototype research checkpoint: `v0.5.0-prototype`.

See [Prototype Baseline](docs/methodology/PROTOTYPE_BASELINE.md).

Independent summative experimental review, freeze, execution
and comparative research evaluation remain pending.

Run the formative demonstration with:

```bash
python scripts/run_prototype_demo.py
```

## Architecture Baseline

SA-DTAG v1.0-rc.1 (conditional technical freeze).
