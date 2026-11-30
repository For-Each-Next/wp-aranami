# Updater instructions

Updater projects prepared facts into wikitext and performs intentional
publication at explicit destinations. Runtime coordinates each report pass;
updater owns no scheduler or acquisition workflow.

- Consume typed data and caller-supplied settings. Do not fetch source pages or
  templates, analyze retained source formats, or manage datasets and caches.
- `services` contains output projections. `publisher` owns destination reads,
  precondition checks and high-level Pywikibot saves. Runtime jobs own the
  sequence from task preparation through retained proposal to confirmation.
- Preserve caller-provided baseline text and unambiguous paired managed ranges.
  Keep attributes, functional tags and text outside those ranges unchanged.
- Render the same complete facts retained for other consumers. Display limits
  must not discard stored observations or turn unknown values into zeroes.
- Use `edit_summary.py` for shared summary formatting. Start English summaries
  with the overall measured total or the primary action. Put a daily report's
  date after its action or totals, as in `Reassess 21 pages for Nov 2.` Use
  sentence case and a full stop for each complete action or detail group.
  Name the action precisely, such as `Add`, `Remove`, `Reassess` or `Backfill`.
  Join distinct overall totals with `and`, put class subtotals after their
  population total, and put article links and subsidiary actions in later
  sentences. Use compact assessment labels such as `GA`, `DGA` and `FFA` and
  write the previous class as `(from GA)` after a promotion's article link.
- Format counts and signed changes with `format_summary_number`, using U+202F
  narrow no-break spaces. Preserve date, title, URL and ID digits. Use
  `summary_change` to attach observed additions and removals to their count as
  `(+n)`, `(-n)` or `(+n/-n)`. For example, a quality comparison can begin
  `3 042 articles (+1): FA 301, FL 101, GA 2 640 (+1).` Leave unknown counts
  out and use the singular noun for a count of one.
- Reserve the exact suffix ` [[toolforge:aranami|🌊]]` in every Aranami-generated
  edit summary. The 255 UTF-8 byte limit includes that single ASCII space and
  the link. Keep the primary action, date and measured totals ahead of optional
  detail. Try complete shorter alternatives in order and use `n more` for
  omitted links in a group. Shorten the longest eligible group first when the
  groups have equal priority, using their written order to break ties. Drop
  complete optional groups when they cannot fit. For quality reports, shorten
  and omit GAN, FAC and FLC details before class changes. For pageviews, try
  progressively shorter coverage from yearly toward daily. Keep title links,
  delimiters and Unicode characters intact.
- `dry=True` never saves or requests delegated refreshes. Runtime/data retain
  the proposed edit and preview artifacts without advancing production state.
- Depend on data and shared contracts. Acquisition tasks, runtime lifecycle and
  scheduling must not be imported into output services.

See [Architecture](../../docs/architecture.md) and
[Projection instructions](services/AGENTS.md).
