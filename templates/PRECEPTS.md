# UI precepts

<!-- Fill every <placeholder>, delete what does not apply, keep it under 60 lines.
     IDs are stable: a slice brief cites them ("P1, P3") and a reviewer names them per finding.
     Never renumber; retire an ID by striking it through. -->

## Invariants (never traded)

- I1 <rule no priority may break, e.g. "text stays readable at <largest supported font size> with no clipping">
- I2 <e.g. "no element overlaps another at any supported window size">
- I3 <e.g. "text and controls meet <contrast ratio> against their background">

## Priorities (ranked; the higher one wins a conflict)

- P1 <X> over <Y>
- P2 <X> over <Y>
- P3 <X> over <Y>
- P4 <X> over <Y>
- P5 <X> over <Y>

<!-- Shape of a priority: "legibility at large fonts over information density",
     "one obvious action per screen over exposing every option". Both sides must be things
     someone would actually want; "good over bad" decides nothing. -->

## Anti-goals (what this UI deliberately does not try to be)

- <e.g. "not a dashboard: no screen shows more than <n> numbers at once">
- <...>

## Worked conflicts

- P<a> vs P<b>: <the situation> -> P<a> wins because <reason>; <what that looks like on screen>.
- P<a> vs P<b>: <...> -> <...>
- P<a> vs I<n>: <...> -> I<n> holds; <what gives way instead>.
