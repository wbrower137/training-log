# Monthly review

The numbers come from code; the review interprets them. Anyone or anything doing the review (you, Claude, a local model) works from the same inputs and writes the same sections, so one month compares cleanly with the next.

## Inputs, all in the data repo

1. `metrics/weekly.csv`: the last 8 weeks and the same weeks a year earlier, where they exist.
2. `metrics/rides.csv`: rides in the period.
3. `strength/sets.csv`: only to explain a number, never to recompute one.
4. `settings/templates.json`: the plan in effect.
5. The previous review in `reviews/`.

## Sections

1. **Adherence**: minimum and full weeks out of the period; Big 3 sessions; gaps of 10 days or more.
2. **Strength**: estimated max per main lift, 4-week and 12-week change; `stalled_lifts`; lifts at an equipment ceiling.
3. **Cardio**: VO2 sessions per week, Zone 2 minutes, best 3- and 20-minute power, and whether the FTP setting still looks right.
4. **Pain**: counts by site and trend; any lift with repeated pain.
5. **Decisions**: proposed changes to templates, rep ranges, progression rules or metric definitions, each with the number that motivates it. Nothing changes until it's accepted.
6. **Follow-ups from last review**: what was decided, and whether it happened.

Save the review as `reviews/YYYY-MM.md`.
