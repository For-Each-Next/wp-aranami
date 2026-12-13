# Runtime orchestration

Define timing and dependencies in [refresh](../../docs/refresh.md)
before adjusting workers. Keep the grouped Toolforge launcher in
`services` and the programmatic report monitor in `scheduling`.
Coordinate source calls through tasks and shared adapters, persisted
changes through data owners and publication through reporting.

- Pin each pass to its UTC cycle and carry actual observation times.
  Preserve the service, collection and shared article writer leases.
  Account for process launch, checkpoint time and shutdown in budgets.
- Keep independent stages runnable after a peer fails. Record completion
  only after the corresponding commit or confirmation. Surface partial
  coverage, conflicts and retries in bounded operational records.
- Use [service fixtures](../../tests/unit/services/) to cover startup,
  overlap, restart, midnight, exhausted budgets and restricted evidence.
  Test commands and activation with local process doubles only.
