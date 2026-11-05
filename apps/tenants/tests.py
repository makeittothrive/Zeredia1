import datetime
import unittest
from decimal import Decimal

from apps.tenants.billing import RentChange, apply_first_month_override, generate_rent_periods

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


class RentChangeAfterShiftTests(unittest.TestCase):
    """A room shift re-bases the rent for periods STARTING on/after the shifting date."""

    def amounts(self, ps):
        return [(p.period_start, p.amount, p.discounted) for p in ps]

    def test_periods_before_shift_keep_old_rent_and_later_ones_use_new_rent(self):
        change = RentChange(D(2026, 11, 15), Decimal(2000))
        ps = generate_rent_periods(D(2026, 10, 1), D(2027, 1, 31), Decimal(1500), rent_term="monthly", rent_changes=[change])
        # Oct + Nov started before the 15th Nov shift -> old rent; Dec, Jan -> new rent.
        self.assertEqual([p.amount for p in ps], [Decimal(1500), Decimal(1500), Decimal(2000), Decimal(2000)])

    def test_shift_on_the_1st_applies_to_that_month(self):
        change = RentChange(D(2026, 11, 1), Decimal(2000))
        ps = generate_rent_periods(D(2026, 10, 1), D(2026, 12, 31), Decimal(1500), rent_term="monthly", rent_changes=[change])
        self.assertEqual([p.amount for p in ps], [Decimal(1500), Decimal(2000), Decimal(2000)])

    def test_shift_discount_replaces_original_discounts_after_the_shift(self):
        old_disc = [{"from_month": D(2026, 10, 1), "to_month": D(2026, 12, 1), "discounted_rent": Decimal(1000)}]
        new_disc = ({"from_month": D(2027, 1, 1), "to_month": D(2027, 1, 1), "discounted_rent": Decimal(1800)},)
        change = RentChange(D(2026, 12, 1), Decimal(2000), new_disc)
        ps = generate_rent_periods(
            D(2026, 10, 1), D(2027, 2, 28), Decimal(1500), old_disc, rent_term="monthly", rent_changes=[change]
        )
        self.assertEqual(
            self.amounts(ps),
            [
                (D(2026, 10, 1), Decimal(1000), True),   # original discount
                (D(2026, 11, 1), Decimal(1000), True),   # original discount
                (D(2026, 12, 1), Decimal(2000), False),  # new rent; old Dec discount no longer applies
                (D(2027, 1, 1), Decimal(1800), True),    # discount on the new rent
                (D(2027, 2, 1), Decimal(2000), False),
            ],
        )

    def test_no_changes_is_identical_to_before(self):
        a = generate_rent_periods(D(2026, 10, 7), D(2026, 12, 31), Decimal(1000), rent_term="monthly")
        b = generate_rent_periods(D(2026, 10, 7), D(2026, 12, 31), Decimal(1000), rent_term="monthly", rent_changes=[])
        self.assertEqual(a, b)

    def test_weekly_periods_use_the_rent_of_the_week_they_start_in(self):
        change = RentChange(D(2026, 10, 19), Decimal(900))
        ps = generate_rent_periods(D(2026, 10, 5), D(2026, 11, 2), Decimal(700), rent_term="weekly", rent_changes=[change])
        self.assertEqual([p.amount for p in ps], [Decimal(700), Decimal(700), Decimal(900), Decimal(900)])

    def test_open_ended_monthly_picks_up_new_rent_for_current_month(self):
        change = RentChange(D(2026, 10, 1), Decimal(2000))
        ps = generate_rent_periods(
            D(2026, 8, 1), None, Decimal(1500), rent_term="monthly", bill_through=D(2026, 10, 10), rent_changes=[change]
        )
        self.assertEqual([p.amount for p in ps], [Decimal(1500), Decimal(1500), Decimal(2000)])


if __name__ == "__main__":
    unittest.main()


class ProfileMatchKeyTests(unittest.TestCase):
    """A customer is identified by phone + ID number, never phone alone."""

    def test_phone_formatting_collapses(self):
        from apps.tenants.models import normalize_phone

        self.assertEqual(normalize_phone("050 123 4567"), normalize_phone("050-123-4567"))

    def test_emirates_id_formatting_collapses(self):
        from apps.tenants.models import normalize_id_number

        self.assertEqual(normalize_id_number("784-1990-1234567-1"), normalize_id_number("784199012345671"))

    def test_same_phone_different_id_gives_different_keys(self):
        from apps.tenants.models import normalize_id_number, normalize_phone

        a = (normalize_phone("0501234567"), normalize_id_number("784-1990-1111111-1"))
        b = (normalize_phone("050 123 4567"), normalize_id_number("784-1985-2222222-2"))
        self.assertEqual(a[0], b[0])
        self.assertNotEqual(a, b)
