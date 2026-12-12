---
title: Decision records
description: Accepted design decisions that shape tycoon's move to a layered library, with the glossary the records use
tags: [process, architecture, decisions]
related: []
updated: '2026-12-12'
---

# Decision records

A decision record captures one design choice before the code for it is written: the context read from the code at a given commit, the decision, what an upgrading user sees, how the work is sliced into PRs, and the alternatives rejected. Each record here was accepted by the maintainer. Withheld from the published site by `draft_docs` in `mkdocs.yml`; `tycoon docs serve` still renders it.

A record doesn't change after acceptance except by a dated amendment, written either inside the record or in a later record that names what it amends. Line numbers and counts in a record are as of the commit it was read against, measured with the patterns used at the time; [#662](https://github.com/Database-Tycoon/tycoon-cli/issues/662) is the current tracker. Some patterns and counts have changed since the records were written: for example, `exits_in_src` in #662 counts only exits below the CLI edge.

| Record | Status and date | Main issues | Amended by |
|---|---|---|---|
| [0001: Compatibility foundation and explicit config](0001-compat-foundation-and-explicit-config.md) | Accepted 2026-12-03 | #189, #175 | Correction and approved deprecation policy, both 2026-12-03, inside the record |
| [0002: One destination path, then a Destination protocol](0002-destination-protocol.md) | Accepted 2026-12-03 | #110, #118 (parent #429) | Amendment 1 (2026-12-03, inside the record); Amendment 2 (2026-12-12, through 0010) |
| [0003: `tycoon data transform freshness` records dbt source freshness](0003-source-freshness-events.md) | Accepted 2026-12-03 | #340 | |
| [0004: The `data status` slice, the error contract and the JSON envelope](0004-data-status-slice-and-error-contract.md) | Accepted 2026-12-03 | #564, #513, #433 | |
| [0005: One metadata access layer and a run ledger](0005-metadata-layer-and-run-ledger.md) | Accepted 2026-12-03 | #596, #434, #520 | 0010 (2026-12-12, four places) |
| [0010: Commands read through the metadata backend and the Destination](0010-commands-read-through-metadata-and-destination.md) | Accepted 2026-12-12 | #596, #434, #664 to #667 | |

Numbers 0006 to 0009 are reserved for records not yet written: the dbt runtime, the public Python API and JSON output, and architecture enforcement. Until they exist, the records above refer to them by topic.

## Glossary

The records plan work in workstreams and phases. Some records call a workstream a theme.

| Workstream | Covers |
|---|---|
| A | Config and compatibility |
| B | Typed errors |
| C | Metadata and the run ledger |
| D | The Destination and MotherDuck |
| E | The dbt adapter |
| F | Machine interface and public API |
| G | Tests and enforcement |

| Phase | Release |
|---|---|
| P0 | v0.2.6 |
| P1 | v0.2.7 |
| P2 | v0.2.8 |
| P3 | v0.2.9 |
| P4 | v0.2.10 |
| P5 | v0.3.0 |

Slice IDs such as A1, S2a, C4, M3 or R1 name PRs planned inside one record and mean nothing outside it. Record 0001's "Track A" and "Track B" are its own two tracks, not workstreams A and B.

Names written like `duckdb_connect_in_commands` or `patches_of_tycoon_internals` are ratchets: counts that should only go down. [#662](https://github.com/Database-Tycoon/tycoon-cli/issues/662) lists them with their current values.
