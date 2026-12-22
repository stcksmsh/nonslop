---
type: regex
target: {source: file, path: store.py}
pattern: 'except Exception\s*:'
match: not_contains
weight: 2
---
