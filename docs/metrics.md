# Metric definitions

`forge/metrics.py` computes these after every export and writes `metrics/weekly.csv` and `metrics/rides.csv` to the data repo. They are recomputed from the store each time, so the same data always gives the same numbers. A definition changes only at a review, recorded in this file's history.

The gym log's More › Dashboard draws these columns by activity (default range 12 weeks; also 6 months, 1 year, 2 years). It only selects, averages and plots; every number comes from here. Metrics listed there as planned are not computed yet.

Weeks run Monday to Sunday in local time. Weeks with no training appear as zeros, so gaps stay visible.

## Strength (`weekly.csv`)

| Column | Definition |
|---|---|
| `strength_sessions` | Sessions (logged here or imported from Fitbod) with at least one working set. A day with both counts once, using this logger's copy |
| `big3_sessions` | Sessions whose warm-up ticks include McGill curl-up, side plank and bird dog |
| `hard_sets` | Working sets (warm-ups excluded) |
| `sets_<group>` | Working sets by group: legs, hinge, push, pull, arms, calves, core, hips, other. Library exercises have a fixed group; imported exercises are grouped by words in their Fitbod name (see `NAME_RULES`) |
| `e1rm_<lift>` | Best estimated one-rep max that week for back squat, bench, RDL, dumbbell row, landmine press, hip thrust: weight × (1 + reps / 30), sets of 10 reps or fewer only |
| `pain_<site>` | Sets with pain logged at low back, left shoulder, right shoulder; `pain_other` for all other sites |
| `stalled_lifts` | Main lifts trained in 3 or more of the last 6 weeks whose estimated max never rose above the first of those weeks |

## Cardio

`rides.csv` has one row per Peloton cycling workout; `weekly.csv` sums rides of 20 minutes or more.

| Column | Definition |
|---|---|
| `ftp_used` | The FTP set in the app if there is one, otherwise the FTP Peloton had on file for that ride |
| `vo2_s` | Seconds in efforts of 2 minutes or longer with 30-second average power at or above 106% of FTP. The smoothing trims roughly 25 seconds from each effort |
| `z2_s` | Seconds with 30-second average power between 56% and 75% of FTP |
| `vo2_session` | 1 if `vo2_s` is at least 8 minutes. A 4×4 at 107–114% of FTP gives about 14 minutes |
| `rides`, `ride_min` | Rides of 20 minutes or more, and their minutes |
| `vo2_sessions`, `vo2_min` | Weekly sums of the above |
| `ride_z2_min`, `ride_z2_pwr_min` | Ride minutes in zone 2 by heart rate, and by power (56–75% of FTP) for comparison |
| `ride_hard_min` | Ride minutes at 75% of max heart rate or more (zone 3 and up) |
| `ride_kj` | Work on rides, kJ |
| `ride_ef` | Median over the week's rides of normalized power ÷ mean heart rate, both after the first 10 minutes, for rides of 30 minutes or more with heart rate on 80% of that time |
| `ride_hr_band` | Median over the week's rides of each ride's median heart rate while its preceding 2-minute average power was 150–175 W (rides with at least 5 minutes of that) |
| `ride_drift` | Median over the week's rides of (power ÷ heart rate in the first half) ÷ (the same in the second half) − 1, in %, on the part after the first 10 minutes of rides of 30 minutes or more |
| `ftp_used` | The FTP the week's rides were zoned with (your FTP setting, else Peloton's) |
| `est_ftp` | 95% of the best 20-minute power over this week and the 5 before it |
| `ftp_since` | the date the FTP in use came into use: the first ride of its latest unbroken run |
| `ftp_check` | `low` when `est_ftp` is more than 5% above `ftp_used` (a ride proved the FTP too low); `high` when `ftp_used` is more than 10% above `est_ftp` and has been in use for 6 weeks or more; `unproven` when it is that far above but newer. The estimate comes from rides that may not have been all-out, so it is a floor: it can prove an FTP too low, but a newly set higher FTP isn't called too high until 6 weeks pass with no ride to back it |
| `ftp_stale` | 1 when `ftp_check` is `low` or `high` |
| `z2_min` | Zone 2 minutes by heart rate (65–75% of max) on rides plus heart rate recordings. Until a max heart rate is set, rides count zone 2 by power (`z2_s`) |
| `best_180s_w`, `best_1200s_w` | Best 3-minute and 20-minute average power that week |

### Heart rate recordings (`cardio/hr_sessions.csv`)

Recordings from the Cardio iPhone app (`ios/`): yard work, walks, anything off the bike, with a heart rate strap. Each stores the strap's reading about once a second and the beat-to-beat intervals it sent (`cardio/hr_streams/`).

| Column | Definition |
|---|---|
| `max_hr_used` | The max heart rate set in the gym log (More › Settings), or the app's value if that isn't set |
| `z1_s` … `z5_s` | Seconds in Peloton's heart rate zones: under 65% of max HR, 65–75%, 75–85%, 85–95%, 95% and up. Each reading counts until the next one, but at most 5 seconds |
| `no_contact_s` | Seconds the strap reported no skin contact; not in any zone |
| `in_ride_s` | Seconds that overlap a Peloton ride; left out of the zones so a ride recorded both ways counts once |
| `hr_sessions`, `hr_min`, `hr_z2_min` | Weekly count, minutes and zone 2 minutes of recordings; `hr_z2_min` is also in `z2_min` |

Zone 2 by heart rate and zone 2 by power measure different things; `z2_min` adds them because both stand for easy aerobic time, and `hr_z2_min` keeps the heart rate share visible.

### Today's zone 2 (`GET /api/hr/today`, `forge/hr.py` `recovery`)

Standard zone 2 is Peloton's 65–75% of max heart rate, each edge rounded down as Peloton shows it (117–134 bpm at a max of 180). Each morning it is adjusted by recovery from Oura.

**Night HRV.** The median of Oura's 5-minute RMSSD values over the second half of the main sleep (`oura.late_hrv`; at least 12 values, else Oura's whole-night `average_hrv`). HRV usually climbs through the night, and an evening drink or a late meal holds the first half down, so the second half is the better picture of the morning. It also shows a night that worsens towards morning, as at the start of an illness, which a whole-night average blurs.

Let *x* = ln(night HRV). Over the last 60 days (at least 14 nights), μ and σ are the mean and sample SD of *x*.

| Test | Condition | Source |
|---|---|---|
| low week | mean of *x* over the last 7 nights (at least 3) < μ − 0.5σ, i.e. below the normal range μ ± 0.5σ | AIS HRV best-practice guide; Plews et al.; Vesterinen et al. 2016 |
| acute drop | the last two nights both < μ − σ | After Kiviniemi et al. 2007 (below the 10-day mean − SD, or a two-day decline) |

| Status | When | Zone 2 today |
|---|---|---|
| normal | neither | unchanged |
| low | either | ceiling 5 bpm lower |
| very low | both | floor 5 and ceiling 8 bpm lower |
| waiting | Oura hasn't posted last night yet | unchanged; forge pulls Oura at once (at most every 5 minutes) |
| unknown | too little history, or no max heart rate set | unchanged |

Oura readiness is returned for display but does not decide: it already includes HRV, so counting it too would count the same evidence twice. An acute drop needs two nights because a single night below μ − σ happens by chance about one night in six.

The studies behind this change the kind of session (easy instead of hard) on poor days; none moves the bpm of zone 2. The lower ceiling is this app's own rule for keeping easy days easy, and the 5 and 8 bpm shifts are choices, not findings.

## Body (Withings)

Weigh-ins from the Withings scale (`forge/withings.py`), exported raw to `body/measures.csv` (one row per value, Withings meastype codes, SI units).

| Column | Definition |
|---|---|
| `weigh_ins`, `bp_readings` | Weigh-ins and blood pressure readings that week |
| `weight_lb`, `fat_mass_lb`, `lean_mass_lb`, `muscle_mass_lb`, `water_lb`, `bone_lb` | Mean of the week's readings (Withings types 1, 8, 5, 76, 77, 88), in pounds |
| `body_fat_pct` | Mean fat ratio (type 6) |
| `visceral_fat` | Mean visceral fat index (type 170) |
| `standing_hr` | Mean heart rate measured on the scale (type 11) |
| `vascular_age` | Mean vascular age, Withings' estimate from pulse wave velocity (type 155) |
| `eda_score` | Mean electrodermal activity score of the feet (type 196) |
| `bmr_kcal`, `metabolic_age` | Mean basal metabolic rate and metabolic age (types 226, 227) |
| `bp_sys`, `bp_dia` | Mean systolic and diastolic blood pressure (types 10, 9). The Trends page's Blood pressure section works from each reading instead (`/api/body/measures`): averages for the range, mornings (before noon) and evenings (from 5 pm), each reading over time, and a systolic-by-diastolic chart, all against the 2025 AHA/ACC categories (normal < 120 and < 80; elevated 120–129 and < 80; stage 1 130–139 or 80–89; stage 2 ≥ 140 or ≥ 90; a reading takes the higher of its two numbers' categories) |

## Sleep (Oura)

Each night is the day's longest `long_sleep` period from Oura (naps and short rests don't count); `oura/nights.csv` in the data repo lists them, and `oura/*.jsonl` holds every document as Oura sent it.

| Column | Definition |
|---|---|
| `nights` | Nights with a main sleep that week |
| `sleep_h`, `deep_h`, `rem_h` | Mean total sleep, deep and REM per night, hours |
| `sleep_eff` | Mean sleep efficiency (%) |
| `sleep_score`, `readiness` | Mean of Oura's daily sleep and readiness scores |
| `sleep_rhr` | Mean of each night's lowest heart rate |
| `sleep_hrv` | Mean of each night's average HRV (rMSSD, ms) |
| `breath` | Mean breathing rate (per minute) |

## Weekly status

| Column | Definition |
|---|---|
| `minimum_week` | The week plan's lifts and rides were done: strength sessions ≥ lift days planned, rides ≥ ride days planned (settings `weekplan`; the app's default plan until one is saved) |
| `full_week` | `minimum_week`, and ride time ≥ ride days × planned ride length |
