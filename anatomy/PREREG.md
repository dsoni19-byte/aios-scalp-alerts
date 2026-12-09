# Winner anatomy: work backwards from prices (written 2026-12-09, before any result)
Owner picked this. Method: look at what the market looked like just BEFORE option buys that later paid, learn a rule on the older years, freeze it, and test it ONCE on the newest years.

## Samples
Every day, entry minute E = 09:20, 10:30 or 12:00; the at-the-money call and the at-the-money put (strike from the index price of minute E-1), pooled over BANKNIFTY, NIFTY and SENSEX. Winner = the option's premium close reaches +50% before 14:30.
## Features (only data before E)
gap (09:15 value vs previous close), previous day range %, previous 5-day return, move since 09:15, range so far / average full-day range of the last 10 days, index above previous high (+1) / below previous low (-1) / inside (0), where the previous close sat in its range (0-1), weekday.
## Anatomy (descriptive)
For each E and feature: how far winners' average sits from the average of all samples (in standard deviations), in the choose period and in the check period (is the profile stable?).
## Rule search (choose period = up to 31 Aug 2024, all three indexes pooled)
Conditions: a feature in its lowest third / highest third (cut-offs from the choose period), the above/below/inside state, a weekday. A rule = one condition or two conditions together (253 rules).
Side: follow the move since open, fade it, follow the gap, fade the gap, always call, always put. Exit (premium closes): +30% / -20% or +50% / -25%; open at 14:30 sold. Cost as in earlier tests.
Candidates = 253 rules x 6 sides x 2 exits x 3 entry minutes = 9,108. Pick by t-statistic of average net points per trade, needing 100+ pooled trades. Freeze the top 3.
## Check (2 Sep 2024 - 9 Nov 2026, once)
PASS: pooled 100+ trades, average after cost > 0, t >= 2, and average > 0 on at least 2 of the 3 indexes. Reported beside it: the same entry/side/exit with no rule, per index worst trade, worst fall, longest losing run.
Mining control: the same search on outcomes shuffled across days (20 times) - how good the "best rule" looks when there is nothing to find.
Losses first. Rules are not changed after seeing results.
