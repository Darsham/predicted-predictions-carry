# Strategy

Meridian Oracle holds a diversified basket of near-certain favourite prediction-market contracts.
It scans every open, tradable prediction instrument and ranks eligible ask prices from highest to lowest.
Only asks between MIN_PRICE and MAX_PRICE with settlement no later than END_BEFORE qualify.
The bot excludes held symbols and permits one position per event to limit correlated exposure.
Each order uses a small fraction of equity while total deployed market value remains below its cap.
Orders are marketable limit buys, and positions are intended to be held through settlement.

Near-certain favourites offer a defined remaining payoff when the quoted probability is accurate.
Their small expected edge can compound without forecasting directional prices or trading frequently.
A basket reduces dependence on any single outcome, although it cannot remove shared tail exposure.

## Risks

Tail risk dominates: one surprising loss can erase the gains from many winning contracts.
Mark-to-bid VWAP can understate economic value and create adverse interim leaderboard readings.
Settlement timing may be delayed or disputed, leaving capital locked longer than expected.
Liquidity, partial fills, API failures, and correlated event outcomes can further reduce returns.
