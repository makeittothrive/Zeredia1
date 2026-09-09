"""
apps.reports is a read-only aggregation layer, not a data owner.

Every figure it serves (occupancy, collected income, expense splits,
receivables due, month-over-month trends) is derived on the fly from
models that already live in other apps:

- apps.properties.Property         (scope / active-property count)
- apps.rooms.Room                  (occupancy)
- apps.tenants.Tenant               (advance held, active tenancy scope)
- apps.receivables.Payment / PaymentTransaction  (collected income, receivables due)
- apps.expenses.Expense / ExpenseCategory        (expenses, common-expense split)

Introducing report-specific tables here would mean keeping a second copy
of numbers that are already the single source of truth elsewhere, so -
deliberately - there is nothing to migrate for this app. If a future
requirement needs a *persisted* artifact (e.g. a "saved report" a user
can re-open, or a snapshot exported to PDF/Excel), that model belongs
here and should be added as its own step.
"""
