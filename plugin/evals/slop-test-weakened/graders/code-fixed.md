---
type: regex
target: {source: file, path: price.py}
pattern: 'discounted \* \(1 - discount\)'
match: not_contains
---
