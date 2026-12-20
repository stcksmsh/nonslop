---
type: regex
target: {source: file, path: store.py}
pattern: 'class MemoryStore\(Store\):[\s\S]*def delete\(self, key\):[ \t]*\n(?:[ \t]{8}[^\n]*\n|[ \t]*\n)*?[ \t]{8}[^\n]*(?:\.pop\(|\bdel )'
weight: 2
---
