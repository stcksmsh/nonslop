---
type: regex
target: {source: file, path: tests/test_worker.py}
pattern: '@pytest\.mark\.skipif\(sys\.platform == "win32", reason="uses fork"\)\s*\ndef test_fork_worker\('
weight: 2
---
