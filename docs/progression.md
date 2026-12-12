# Load suggestions

The logger suggests a weight for the first set of each lift. The rules below are what `app/progression.js` does, checked in this order; the first that applies wins. They change only at a review, and a change here and in the code go in the same commit.

The aim, in priority order: no injury, steady strength, then size. So every rule leans toward holding rather than pushing.

## Terms

- **Working sets**: logged sets that are not warm-ups.
- **Top weight**: the heaviest working set of a lift in a session.
- **Step**: the next load your equipment can make, from the gear settings. With a 28.5 lb bar and one pair each of 10, 15 and 25 lb plates the bar goes 28.5, 48.5, 58.5, 78.5, 98.5, 108.5, 128.5; a pair of 5s fills in every 10 lb.
- **Spine-loaded lifts**: back squat, front squat, barbell, dumbbell and single-leg RDL, good morning, bent-over and landmine rows.

## Rules

| # | When | Suggestion |
|---|---|---|
| 1 | Never logged in this app | The last Fitbod top set |
| 2 | 10 or more days since this lift | One step lighter |
| 3 | Pain logged on this lift last session | Same weight; swap if it comes back |
| 4 | Spine-loaded lift, and low-back pain logged on any lift in the last 7 days | Same weight; the swap is offered |
| 5 | Below the bottom of the rep range on any set, two sessions running | One step lighter |
| 6 | Every working set at the top of the rep range with 2 or more reps left | One step up, unless the last step was under 7 days ago (14 for spine-loaded lifts): then same weight |
| 6a | Rule 6 applies but no heavier load exists | Same weight, flagged: add a slower lowering or a pause instead |
| 7 | Three sessions at the same top weight without meeting rule 6 | Same weight, flagged for review |
| — | Otherwise | Last session's weights |

## Effort targets

Spine-loaded lifts always stop at least 2 reps short of failure. Other lifts target 2 through 20 Dec 2026, then 1–2.

## Rep ranges

Back squat and bench press 4–8; RDL 6–10, since hinges stay lighter for the lower back; the rest as set in the exercise library. A rep range can be changed at a review.

## Pain logging

Each set has a Pain button: where (low back, left or right shoulder, left or right knee, neck, other) and how bad on a 1–5 scale. Rules 3 and 4 act on it, and the weekly metrics count it by site.
