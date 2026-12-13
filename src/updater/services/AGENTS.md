# Renderers

Render supplied, validated data into wikitext, summaries or proposed
repairs. Keep these functions deterministic. They receive their facts,
dates, destination text and context from the caller. Leave file I/O,
API requests, wiki clients and publication to their owning layers.

Protect headings, managed boundaries, comments, multilingual template
names and editor-supplied text. A missing or ambiguous boundary should
withhold the unsafe proposal. Retain source references and visibly
incomplete fields for editorial review.

Use exact input and output fixtures for unchanged text, updates,
missing evidence and human edits. Check [report destinations](../../../docs/tasks/project-activity.md),
[newsletter layout](../../../docs/tasks/newsletter.md) and the
[import and side-effect tests](../../../tests/unit/deployment/test_source_deployment.py).
