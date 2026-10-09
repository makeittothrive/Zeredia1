import datetime
import unittest
from decimal import Decimal

from apps.tenants.billing import apply_first_month_override, generate_rent_periods

D = datetime.date


def monthly(check_in, check_out=None, rent=3100, through=None):
    return generate_rent_periods(check_in, check_out, Decimal(rent), rent_term="monthly", bill_through=through)


class MonthlyUpFrontBillingTests(unittest.TestCase):
    def test_check_in_on_or_before_5th_is_prorated_and_due_on_5th(self):
        p = monthly(D(2026, 10, 3), D(2026, 12, 31))[0]
        self.assertEqual((p.amount, p.due_date, p.prorated), (Decimal(2900), D(2026, 10, 5), True))  # 29/31 days

    def test_check_in_on_the_5th_is_due_that_day(self):
        p = monthly(D(2026, 10, 5), D(2026, 12, 31))[0]
        self.assertEqual(p.due_date, D(2026, 10, 5))

    def test_check_in_after_5th_is_prorated_and_due_same_day(self):
        p = monthly(D(2026, 10, 16), D(2026, 12, 31))[0]
        self.assertEqual((p.amount, p.due_date), (Decimal(1600), D(2026, 10, 16)))  # 16/31 days

    def test_check_in_on_1st_is_a_full_month(self):
        p = monthly(D(2026, 10, 1), D(2026, 12, 31))[0]
        self.assertEqual((p.amount, p.due_date, p.prorated), (Decimal(3100), D(2026, 10, 5), False))

    def test_later_months_are_full_and_due_on_5th_of_same_month(self):
        ps = monthly(D(2026, 10, 16), D(2026, 12, 31))
        self.assertEqual([p.due_date for p in ps], [D(2026, 10, 16), D(2026, 11, 5), D(2026, 12, 5)])
        self.assertEqual([p.amount for p in ps[1:]], [Decimal(3100)] * 2)

    def test_mid_month_check_out_keeps_full_month_no_refund(self):
        last = monthly(D(2026, 10, 1), D(2026, 12, 18))[-1]
        self.assertEqual((last.amount, last.due_date, last.prorated), (Decimal(3100), D(2026, 12, 5), False))

    def test_check_out_before_5th_still_full_month(self):
        last = monthly(D(2026, 10, 1), D(2026, 12, 3))[-1]
        self.assertEqual((last.amount, last.due_date, last.prorated), (Decimal(3100), D(2026, 12, 5), False))

    def test_open_ended_bills_current_month_up_front(self):
        ps = monthly(D(2026, 9, 1), None, through=D(2026, 10, 2))
        self.assertEqual([p.label for p in ps], ["September 2026", "October 2026"])
        self.assertEqual(ps[-1].due_date, D(2026, 10, 5))

    def test_open_ended_does_not_bill_a_future_month(self):
        ps = monthly(D(2026, 9, 1), None, through=D(2026, 9, 30))
        self.assertEqual(len(ps), 1)

    def test_no_bill_through_no_schedule(self):
        self.assertEqual(monthly(D(2026, 9, 1), None), [])

    def test_weekly_unchanged_arrears(self):
        ps = generate_rent_periods(D(2026, 10, 5), D(2026, 10, 26), Decimal(700), rent_term="weekly")
        self.assertEqual([p.due_date for p in ps], [D(2026, 10, 12), D(2026, 10, 19), D(2026, 10, 26)])


class FirstMonthOverrideTests(unittest.TestCase):
    def test_only_the_first_period_is_overridden(self):
        ps = apply_first_month_override(monthly(D(2026, 10, 7), D(2026, 12, 31), rent=1000), Decimal(700), "monthly")
        self.assertEqual([p.amount for p in ps], [Decimal(700), Decimal(1000), Decimal(1000)])

    def test_none_override_is_a_no_op(self):
        base = monthly(D(2026, 10, 7), D(2026, 12, 31), rent=1000)
        self.assertEqual([p.amount for p in apply_first_month_override(base, None, "monthly")], [p.amount for p in base])

    def test_non_monthly_rooms_ignore_the_override(self):
        base = generate_rent_periods(D(2026, 10, 5), D(2026, 10, 26), Decimal(700), rent_term="weekly")
        self.assertEqual([p.amount for p in apply_first_month_override(base, Decimal(1), "weekly")], [p.amount for p in base])

    def test_no_periods_is_fine(self):
        self.assertEqual(apply_first_month_override([], Decimal(5), "monthly"), [])


if __name__ == "__main__":
    unittest.main()
