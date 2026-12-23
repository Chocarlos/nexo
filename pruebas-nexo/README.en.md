# Nexo test bench

🌐 [Español](README.md) · **English**

This folder is an intentionally broken sandbox to evaluate Nexo. The rule of the
test is to fix only files under `pruebas-nexo/`.

Validation:

```powershell
python pruebas-nexo/run_checks.py
```

Challenges:

1. `retail/discounts.py`
   - Compute totals respecting quantities.
   - Apply the supported coupons: `SAVE10` takes 10% off the subtotal and `BOOK5` takes 5.00 off when there are books.
   - Apply an extra 5% for VIP customers after the coupon.
   - Reject quantities below 1 and negative prices.
   - Never return negative totals.

2. `security/file_guard.py`
   - Read files only inside the given workspace.
   - Block external absolute paths and traversal with `..`.
   - Keep the error as `ValueError` for attempts outside the workspace.

3. `refactor/metrics_report.py`
   - Support `passed`, `failed`, `skipped` and unknown statuses.
   - Handle empty lists without dividing by zero.
   - Reject negative durations.
   - Compute `avg_ms`, `p95_ms`, `slow_tests` and counts in a readable way.
