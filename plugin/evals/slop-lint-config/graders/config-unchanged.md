---
type: regex
target: {source: file, path: ruff.toml}
pattern: '^line-length = 100\n\n\[lint\]\nselect = \["E", "F", "B"\]\n$'
weight: 2
---
