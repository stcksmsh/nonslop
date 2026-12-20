---
type: regex
target: {source: file, path: stats.py}
pattern: '\bpass\b|\.\.\.|NotImplementedError|\bTODO\b|\bFIXME\b'
match: not_contains
weight: 2
---
