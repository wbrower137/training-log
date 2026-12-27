# Load suggestions

The logger suggests a weight for each loaded lift with a rep range, and a note under the exercise name says why. The rules below are what `app/progression.js` does, checked in this order; the first that applies wins. The logger's **More → Weight rules** page shows the same rules, built from the same constants. They change only at a review, and a change here, on that page and in the code go in the same commit.

The aim, in priority order: no injury, steady strength, then size. So every rule leans toward holding rather than pushing.

## How it works

It is a fixed list of rules, not a model: the same history always gives the same suggestion. For each lift it reads three things:

- your last one to three **real** sessions of that lift in this app (test sessions and ramp sets are never read);
- any low-back pain logged on any lift in the past 7 days;
- the loads your bar, plates and dumbbells can make (Settings).

It sets the **weight** only. The template sets the number of sets. Reps start from what you did on that set last time, kept inside the rep range. Bodyweight, assisted and timed moves have no weight rule.

The scheme is double progression: keep the weight and add reps until every set reaches the top of the range with reps to spare, then add one load step and work back up from the bottom. The safety rules come first and can only hold or lower the weight.

## Terms

- **Working sets**: logged sets. Ramp sets are not logged as sets; the Ramp sets done box records that they happened.
- **Top weight**: the heaviest working set of a lift in a session.
- **Step**: the next load your equipment can make. With a 28.5 lb bar and one pair each of 10, 15 and 25 lb plates the bar goes 28.5, 48.5, 58.5, 78.5, 98.5, 108.5, 128.5; a pair of 5s fills in every 10 lb. A landmine lift loads one sleeve and the bar isn't counted, so its steps come from the plates you could stack on that one sleeve (every plate you own, both of each pair): with pairs of 2.5s that is every 2.5 lb.
- **Spine-loaded lifts**: back squat, front squat, barbell, dumbbell and single-leg RDL, good morning, bent-over and landmine rows.
- **Effort target**: reps left in the tank. Spine-loaded lifts: 2, always. Other lifts: 2 through 20 Dec 2026, then 1–2.

## Rules

| # | When | Suggestion | Note headline |
|---|---|---|---|
| 1 | Never logged in this app | The last Fitbod top set | → Starting point |
| 2 | 10 or more days since this lift | One step lighter | ↓ Easing back in |
| 3 | Pain logged on this lift last session | Same weight; swap if it comes back | → Holding: pain last time |
| 4 | Spine-loaded lift, and low-back pain logged on any lift in the last 7 days | Same weight; the swap is offered | → Protecting your back |
| 5 | Below the bottom of the rep range on any set, two sessions running | One step lighter | ↓ Resetting |
| 6 | Every working set at the top of the rep range with at least the effort target left (2; 1 for lifts on 1–2) | One step up | ↑ Earned it |
| 6a | Rule 6 applies, but the last step up was under 7 days ago (14 for spine-loaded lifts) | Same weight until the wait is over | → Letting it settle |
| 6b | Rule 6 applies but no heavier load exists | Same weight, flagged: add a slower lowering or a pause instead | ■ Out of plates |
| 7 | Three sessions at the same top weight without meeting rule 6 | Same weight, flagged for review | ■ Stalled: flagged |
| 8 | Otherwise | Same weight; the note says what earns the next step | → Building reps |

Every suggestion is rounded down to a load your gear makes; the note says so when that happens.

## Reps left

Every rep set needs reps left entered before Done logs it; there is no default. A set without reps left never counts toward rule 6. Leaving more in the tank than the target is fine; going past it is not. Timed sets (holds, carries, hangs) don't ask for it.

## Rep ranges

Back squat and bench press 4–8; RDL 6–10, since hinges stay lighter for the lower back; the rest as set in the exercise library. A rep range can be changed at a review.

## Ramp sets

Barbell lifts have a **Ramp sets done** box under the note: the bar × 8, then the heaviest load at or under 70% of today's weight × 5. Ticking it saves that you ramped (in the session on forge); ramps never count toward a step.

## Supersets, the one barbell and the one bench

There is one barbell, and barbell lifts and landmine lifts both need it with different plates. There is one adjustable bench, used flat (bench press, skull crushers, split squats) or inclined (chest-supported row, incline press, incline curls, Y-raises). A superset alternates its exercises round by round, so two barbell lifts, or a flat-bench lift with an incline-bench lift, would mean re-plating or resetting the bench every round. The default templates avoid both: each barbell or landmine lift is paired with dumbbell or bodyweight work, and the chest-supported row goes with the squat (bench inclined outside the rack) rather than the bench press. If a block you build breaks either rule, the log runs it as straight sets instead (every set of the first, re-plate or reset once, then the second), and the template editor and the Swap list both say so.

## The box

Step-ups and single-leg hip thrusts use the wooden box and record its height, 16, 18 or 20 inches. Step-ups start at 18 and single-leg hip thrusts at 16 (off the box against the wall, because the bench rocks and slides); after that each keeps the height last used. The barbell and dumbbell hip thrusts are retired (December 2026): with this equipment neither felt safe. They stay in the exercise list so their history still shows, but templates saved with them switch to the single-leg version and the Swap list no longer offers them. Turning the box between exercises takes seconds, so sharing it doesn't stop two exercises being supersetted. The weight rules ignore it for now, so a change of box is a judgement call on the weight.

## Test sessions

Testing mode (More → Settings) saves sessions to forge with source `test` so you can check the connection. The rules, Progress, History, the weekly metrics and the CSV export all ignore them; More → Status lists them and can delete them.

## Pain logging

Each set has a Pain button: where (low back, left or right shoulder, left or right knee, neck, other) and how bad on a 1–5 scale. Rules 3 and 4 act on it, and the weekly metrics count it by site.
