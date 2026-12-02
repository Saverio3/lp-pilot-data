# Forecasting pilot - can we predict net LP return & pick pools?

Panel: 1413 pool-months, 32 pools.

## Out-of-sample accuracy (R2 vs naive)

- pred_naive: R2=-0.593
- pred_ols: R2=-0.074
- pred_rf: R2=+0.009

## Decision value (realised net of top-3 picks, %/mo)

- model_RF: +3.48
- model_OLS: +3.62
- naive_lastmonth: +3.62
- equal-weight all: +0.61

**Model beats naive pool-picking by +0.00 pp/month.**