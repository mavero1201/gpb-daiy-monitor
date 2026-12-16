import unittest
from research_handoff import validate, render, BANKS, MECHANICS, official_url
def fixture():
    return dict(period_start="2026-11-30",period_end="2026-12-06",release=False,unresolved=[],
        coverage=[dict(bank=b,mechanic=m,status="reviewed",note="Official sources reviewed",sources=["https://example.com"]) for b in BANKS for m in MECHANICS],
        campaigns=[dict(bank="ВТБ",key="test-referral",title="Реферальное предложение",scope="daily_banking_mass",mechanics=["реферальная программа"],start="2026-12-01",source_url="https://www.vtb.ru/personal/friends/",start_source_url="https://www.vtb.ru/personal/friends/",start_evidence="Новые условия с 1 декабря",scope_evidence="Дебетовая карта")])
class ResearchHandoffTests(unittest.TestCase):
    def test_short_card_without_end(self):
        doc=fixture()
        self.assertIn("окончание не подтверждено",render(doc)[0])
    def test_reject_outside_week(self):
        doc=fixture(); doc["campaigns"][0]["start"]="2026-11-29"
        with self.assertRaises(ValueError): validate(doc)
    def test_require_complete_matrix(self):
        doc=fixture(); doc["coverage"].pop()
        with self.assertRaises(ValueError): validate(doc)
    def test_allow_partial_release_with_disclosure(self):
        doc=fixture(); doc["release"]=True; doc["coverage"][0]["status"]="limited"
        doc["unresolved"]=[{"title":"Unverified lead"}]
        validate(doc)
        self.assertIn("Охват неполный",render(doc)[0])
        self.assertNotIn("Unverified lead",render(doc)[0])
    def test_block_empty_release(self):
        doc=fixture(); doc["release"]=True; doc["campaigns"]=[]
        with self.assertRaises(ValueError): validate(doc)
    def test_block_unverified_start_even_with_limited_coverage(self):
        doc=fixture(); doc["release"]=True; doc["coverage"][0]["status"]="limited"
        doc["campaigns"][0]["start_evidence"]=""
        with self.assertRaises(ValueError): validate(doc)
    def test_block_unofficial_source_even_with_limited_coverage(self):
        doc=fixture(); doc["release"]=True; doc["coverage"][0]["status"]="limited"
        doc["campaigns"][0]["source_url"]="https://example.com/promo"
        with self.assertRaises(ValueError): validate(doc)
    def test_reject_duplicate(self):
        doc=fixture(); doc["campaigns"].append(dict(doc["campaigns"][0]))
        with self.assertRaises(ValueError): validate(doc)
    def test_official_link(self):
        self.assertTrue(official_url("Т-Банк","https://max.ru/tbank/AaI8Q19NUtU"))
        self.assertFalse(official_url("Т-Банк","https://max.ru/random/AaI8Q19NUtU"))
        self.assertFalse(official_url("ВТБ","https://vtb.ru.evil.example/promo"))

    def test_retail_targeted_offer_without_mass_evidence(self):
        doc=fixture(); doc["campaigns"][0]["scope"]="daily_banking_retail"
        doc["campaigns"][0]["scope_evidence"]="Персональное задание держателю розничной дебетовой карты"
        validate(doc)
    def test_reject_business_scope(self):
        doc=fixture(); doc["campaigns"][0]["scope"]="business"
        with self.assertRaises(ValueError): validate(doc)
    def test_retail_scope_still_requires_product_evidence(self):
        doc=fixture(); doc["campaigns"][0]["scope"]="daily_banking_retail"
        doc["campaigns"][0]["scope_evidence"]=""
        with self.assertRaises(ValueError): validate(doc)

    def test_announcement_does_not_invent_start(self):
        doc=fixture(); row=doc["campaigns"][0]; row.pop("start"); row.update(date_basis="launch_announcement",announcement_date="2026-12-01")
        self.assertIn("Анонс запуска:",render(doc)[0]); self.assertNotIn("Начало акции:",render(doc)[0])
    def test_announcement_with_fake_start_rejected(self):
        doc=fixture(); doc["campaigns"][0].update(date_basis="launch_announcement",announcement_date="2026-12-01")
        with self.assertRaises(ValueError): validate(doc)
    def test_announcement_outside_week(self):
        doc=fixture(); row=doc["campaigns"][0]; row.pop("start"); row.update(date_basis="launch_announcement",announcement_date="2026-11-29")
        with self.assertRaises(ValueError): validate(doc)
    def test_organizer_rules_requires_exact_registered_document(self):
        doc=fixture(); row=doc["campaigns"][0]; url="https://storage.yandexcloud.net/gbplus/pdf/mtsd_kk_podarok_flash_rules.pdf"
        row.update(bank="МТС Банк",source_type="organizer_rules",organizer="ООО «ГЕТБЛОГГЕР»",organizer_evidence="Правила акции для физических лиц",source_url=url,start_source_url=url)
        validate(doc)
        row.update(source_url=url+"-other",start_source_url=url+"-other")
        with self.assertRaises(ValueError): validate(doc)
    def test_supplement_header(self):
        doc=fixture(); doc["supplement"]=True
        self.assertIn("Дополнение к выпуску",render(doc)[0])
