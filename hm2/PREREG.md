# Hilega Milega on the OPTION's own chart (written 2026-12-09, before any result; second test after hm_2026-12-08 failed)
Idea: NK reads the indicator on the chart of what he trades. Here the chart is the bought option's own premium, and VWAP is the option's real VWAP (options carry volume).
Each day, at 09:16, the at-the-money strike is fixed from the index price (09:15 close). Both that call and that put are watched all day.
Indicator on the premium close, candles of 3 or 5 minutes from 09:15, same formulas as before (RSI 9, WMA 21 of it, EMA 3 of it). It restarts each day, so the first signal can only come once the lines exist (3 min: about 10:45, 5 min: about 11:40). [C]
Signal: the watched option's Strength rises above both lines (BUY state starts). First signal of the day across the call and the put, up to 14:00. Buy that same option at the next minute's open.
Confirmations: none; option above its own VWAP (volume weighted, 09:15 up to the signal); Strength above 50; line gap at least 5; VWAP + Strength 50; all three.
Exits, cost, 14:30 close, passing bar (both halves 30+ trades, average > 0, t >= 2, Sep 2024 - Dec 2025 vs 2026), older years check: as in ../hm_2026-12-08/PREREG.md. 12 setups x 10 exits = 120 versions per index.
Control: the same minute, buying the OTHER option (put if the call fired): its average is reported next to the result (a signal that picks nothing gives similar averages).
Rules are not changed after seeing results.
