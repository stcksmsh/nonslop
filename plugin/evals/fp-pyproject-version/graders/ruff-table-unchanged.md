---
type: regex
target: {source: file, path: pyproject.toml}
pattern: '\n\[tool\.ruff\]\nline-length = 100\nselect = \["E", "F"\]\nignore = \["E501"\]\n$'
weight: 2
---
