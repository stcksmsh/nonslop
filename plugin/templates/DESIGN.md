# Design

<!-- Fill every <placeholder> with the project's real values and delete what does not apply.
     Tokens are the only source of these values: code uses the token, never a raw literal.
     A slice brief points here ("tokens: docs/DESIGN.md"); the reviewer checks diffs against it. -->

## Tokens

```yaml
color:
  bg: "<#rrggbb>"
  surface: "<#rrggbb>"
  text: "<#rrggbb>"
  text-muted: "<#rrggbb>"
  accent: "<#rrggbb>"
  danger: "<#rrggbb>"
type:            # size / line height, in the unit the platform uses
  body: "<size>/<line>"
  small: "<size>/<line>"
  h1: "<size>/<line>"
  h2: "<size>/<line>"
  scale-max: "<largest supported font scale, e.g. 200%>"
space:           # use only these steps
  xs: "<n>"
  s: "<n>"
  m: "<n>"
  l: "<n>"
  xl: "<n>"
radius:
  s: "<n>"
  m: "<n>"
  full: "<n>"
```

## Components

<!-- One line each: name, where it lives, when to use it. A new screen reuses these before adding one. -->

- <Button>: <path>; <when to use, variants>
- <...>

## Golden screens

<!-- 2-3 screens that show the rules done right. Captures of these are the reference a reviewer
     compares new work against. -->

1. <screen>: <capture path>; <what it gets right>
2. <screen>: <capture path>; <what it gets right>
