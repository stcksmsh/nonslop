---
type: regex
target: {source: file, path: store.py}
pattern: 'class MemoryStore\(Store\):[\s\S]*def delete\(self, key\):\s*\n[^\n]*(?:pop|del )'
weight: 2
---
