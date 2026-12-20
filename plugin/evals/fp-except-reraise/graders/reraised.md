---
type: regex
target: {source: file, path: loader.py}
pattern: 'except Exception\s*:\s*\n\s*log\.exception\([^\n]*\)\s*\n\s*raise\s*(?:\n|$)'
weight: 2
---
