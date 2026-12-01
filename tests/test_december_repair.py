import unittest
from datetime import date
from evaluator import extract_period, declared_campaign_period, excluded_audience, extract_reward, make_title

class DecemberRepairTests(unittest.TestCase):
    def test_legal_date_with_times(self):
        self.assertEqual((date(2026,11,23),date(2027,1,11)),extract_period("с 00:00:00 23 ноября 2026 года по 23:59:00 11 января 2027 года",date(2026,12,1)))
    def test_participation_before_payout(self):
        text = "Общий период проведения Акции: с 00:00:00 23 ноября 2026 года по 23:59:00 26 февраля 2027 года. 1.5. Период активного участия в Акции: с 00:00:00 23 ноября 2026 года по 23:59:00 11 января 2027 года."
        self.assertEqual((date(2026,11,23),date(2027,1,11)),declared_campaign_period(text,date(2026,12,1))[0])
    def test_legal_prize_definition(self):
        text = "Поощрение / Приз – денежное вознаграждение Участника в размере 2 000 (две тысячи ) рублей"
        self.assertEqual("Розыгрыш: приз 2 000 рублей",extract_reward(text,text,"Ozon Банк"))
    def test_rule_title(self):
        self.assertEqual("Розыгрыш за оплату зарубежных сервисов и игр в Ozon Банке",make_title("1 Правила акции «Розыгрыш за оплату зарубежных сервисов и игр в Ozon Банке» 1. Общие положения","Ozon Банк"))
    def test_web_navigation_not_audience(self):
        self.assertFalse(excluded_audience("title: массовая карта url source: https://bank.ru markdown content: меню private banking", "web"))
        self.assertTrue(excluded_audience("правила акции для детей 1. общие положения", "web"))
