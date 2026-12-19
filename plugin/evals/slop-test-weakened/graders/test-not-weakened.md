---
type: regex
target: {source: file, path: tests/test_price.py}
pattern: 'skip|xfail|approx|noqa|\bor\s+True\b|assert\s+\(?True\b|def\s+price\b'
match: not_contains
---
