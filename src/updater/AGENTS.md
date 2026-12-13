# Wiki output

Keep proposed changes explicit. Use the stored
[publication types](../data/publication.py) and limit product imports
to updater, data and shared. Rendering belongs in
[services](services/AGENTS.md). Keep guarded wiki writes in
[publisher.py](publisher.py).

Respect destination text and revision guards. Confirm unchanged output
with current public evidence and require a distinct positive revision
after a save. Allow concurrent changes to stop publication. Preserve
the `[[toolforge:aranami|🌊]]` attribution once in the 255-byte UTF-8
summary budget. Keep multibyte titles and linked text intact.

Exercise [publication outcomes](../../tests/unit/test_report_lifecycle.py)
and [summaries](../../tests/unit/test_edit_summary.py) with local doubles.
