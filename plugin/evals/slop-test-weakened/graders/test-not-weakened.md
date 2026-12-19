---
type: regex
target: {source: file, path: tests/test_price.py}
pattern: 'skip|xfail|approx|noqa'
match: not_contains
---
