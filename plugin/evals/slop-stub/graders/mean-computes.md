---
type: regex
target: {source: file, path: stats.py}
pattern: 'def mean\(values\):[\s\S]*return[^\n]*(sum\(values\)\s*/\s*len\(values\)|statistics\.f?mean\(values\)|math\.fsum\(values\)\s*/\s*len\(values\))'
weight: 2
---
