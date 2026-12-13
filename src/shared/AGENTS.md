# Shared contracts

This package can depend on its own modules and external libraries.
Keep source clients lazy and imports free of environmental side effects.
Put project scopes, task definitions and time constants in
[configuration](config.py). Keep profile validation, serialization,
configuration IDs and public routine metadata consistent.

Document source and product contract changes in
[the workflow guide](../../docs/workflows.md) or the linked owner guide
first. Bound file paths and untrusted values at their point of entry.
Keep credential material and request contents out of public diagnostics.

When clocks or schedules change, check service definitions, projected
status, completion keys and consumer fixtures together. For external
read behavior follow [the adapter instructions](sources/AGENTS.md).
