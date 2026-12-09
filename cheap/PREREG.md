# Cheap-premium days: BANKNIFTY, NIFTY, SENSEX (written 2026-12-09, before any result)
Owner picked this from three ideas. Question: when the at-the-money option is cheap compared with how far the index actually moved on recent days, does buying it make money?
Nothing here is taken from earlier tests. Split is REVERSED on purpose: choose on the older years, check on the newest.

## Cheapness (prices only, no look-ahead)
Entry minute E = 09:20 or 10:30. Straddle price S(E) = open of the at-the-money call + put at E (strike from the index price of minute E-1).
Realised move M(day) = |index at 14:29 - index at E-1| of a past day. Ratio r = S(E) / average M of the previous 10 days (all 10 needed).
CHEAP = r is in the lowest 25% (or 33%) of r over the previous 250 days that have an r (at least 60 needed). The threshold uses only earlier days.

## Trades [C = Claude's choice]
Structures: (a) STRADDLE: buy the call and the put at E. (b) FOLLOW (10:30 only): buy the call if the index is above its 09:15 value, else the put. [C]
Exits (on premium CLOSES of the minute bars, filled at that close; the combined straddle path is call+put): hold to 14:30; target +20% / stop -15%; +30% / -20%; +50% / -25%. [C] Open at 14:30 is sold.
Cost: BANKNIFTY 4+40/30 points a leg, NIFTY 2+40/65, SENSEX 4+40/20, plus 0.15% of exit premium.
Versions per index: straddle 2 entries x 2 cutoffs x 4 exits = 16, follow 1 x 2 x 4 = 8: 24.

## Judging
Choose period: first eligible day - 31 Aug 2024. Check period: 2 Sep 2024 - 9 Nov 2026. PASS: both periods 30+ trades, average after cost > 0, t >= 2.
Cheapness test: the same version on the NOT-cheap days is reported beside it. Luck control: the same number of randomly chosen days from all eligible days, 20 times.
Losses first: worst trade, worst fall from a peak, longest losing run. Rules are not changed after seeing results.
