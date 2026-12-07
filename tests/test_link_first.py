import unittest
from datetime import date
from weekly_launch_index import explicit_launch, assess, tags
class LinkFirstTest(unittest.TestCase):
    def test_start_only(self):
        self.assertEqual(explicit_launch("Акция действует с 1 декабря 2026 года.",None)[0],date(2026,12,1))
    def test_deadline_is_not_start(self):
        self.assertIsNone(explicit_launch("Участвуйте в розыгрыше до 6 декабря 2026 года.",date(2026,12,2))[0])
    def test_unknown_year_not_invented(self):
        self.assertIsNone(explicit_launch("Акция действует с 1 декабря.",None)[0])
    def test_referral_tag(self):
        self.assertIn("реферальная программа",tags("Приведи друга и получи бонус за карту"))
    def test_draw_not_cashback_only(self):
        self.assertIn("розыгрыш",tags("Кешбэк и розыгрыш призов"))
    def test_start_without_full_card(self):
        row={"bank":"ВТБ","source_url":"https://t.me/BankVTB/1","raw_text":"Акция для держателей карт ВТБ действует с 1 декабря 2026 года. Розыгрыш призов.","published_at":"2026-12-01","source_type":"telegram","decision_reason":"no_customer_action"}
        result=assess(row,date(2026,11,30),date(2026,12,6))
        self.assertEqual(result["status"],"start_evidenced")
        self.assertEqual(result["end"],"")
    def test_older_start_not_included(self):
        row={"bank":"ВТБ","source_url":"https://t.me/BankVTB/1","raw_text":"Акция для держателей карт ВТБ действует с 1 ноября 2026 года. Розыгрыш призов.","published_at":"2026-12-01","source_type":"telegram","decision_reason":"no_customer_action"}
        self.assertIsNone(assess(row,date(2026,11,30),date(2026,12,6)))
