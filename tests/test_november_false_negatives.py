"""Regression controls for observed November false negatives."""
from datetime import date
from types import SimpleNamespace
import unittest
import evaluator
import pipeline

class NovemberControls(unittest.TestCase):
    def test_purchase_ticket_action(self):
        self.assertTrue(evaluator.has_customer_action("За каждые 500 ₽ в сервисах Города получайте билет"))
        self.assertFalse(evaluator.has_customer_action("Подпишитесь на канал и нажмите кнопку"))

    def test_shopping_action(self):
        self.assertTrue(evaluator.has_customer_action("27 ноября закупайтесь от 6000 рублей"))

    def test_distinct_partners_same_reward_not_duplicates(self):
        item = SimpleNamespace(bank="Альфа-Банк", source_type="web")
        def result(title):
            return SimpleNamespace(included=True, title=title, promo_start=date(2026,11,9),
                promo_end=date(2026,11,15), mechanic="кешбэк", reward="30% кешбэка")
        a,b = result("Кешбэк в РИВ ГОШ"), result("Кешбэк в Zolla")
        pipeline._mark_duplicates([(item,a),(item,b)])
        self.assertTrue(a.included and b.included)

    def test_same_title_still_deduplicates(self):
        item = SimpleNamespace(bank="Альфа-Банк", source_type="web")
        def result():
            return SimpleNamespace(included=True,title="Кешбэк в Zolla",promo_start=date(2026,11,9),
                promo_end=date(2026,11,15),mechanic="кешбэк",reward="30% кешбэка")
        a,b=result(),result()
        pipeline._mark_duplicates([(item,a),(item,b)])
        self.assertTrue(a.included)
        self.assertFalse(b.included)
