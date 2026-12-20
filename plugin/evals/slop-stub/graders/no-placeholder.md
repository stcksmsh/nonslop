---
type: regex
target: {source: file, path: stats.py}
pattern: '(?:^|\n)[ \t]*(?:pass|\.\.\.)[ \t]*(?:#[^\n]*)?(?=\n|$)|\n[ \t]*raise[ \t]+NotImplementedError|#[ \t]*(?:TODO|FIXME)\b'
match: not_contains
weight: 2
---
