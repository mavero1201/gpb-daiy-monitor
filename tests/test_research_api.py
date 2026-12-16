import unittest
from datetime import date
from research_api import grounded,to_campaign,chunks,canonical
class ApiResearchTests(unittest.TestCase):
    def setUp(self):
        self.bank="ВТБ"; self.url="https://t.me/BankVTB/1"
        self.row={"status":"candidate","title":"Розыгрыш за покупки","start":"2026-12-08","end":"","reward":"","conditions":"","goal":"","source_url":self.url,"start_source_url":self.url,"start_evidence":"Акция начинается 8 декабря 2026 года.","scope_source_url":self.url,"scope_evidence":"Участники — держатели дебетовых карт ВТБ.","end_evidence":"","mechanics":["розыгрыш"],"reason":""}
        self.raw={canonical(self.url):[self.row["start_evidence"]+" "+self.row["scope_evidence"]]}
    def convert(self):
        return to_campaign(self.bank,self.row,date(2026,12,7),date(2026,12,13),self.raw,set(),set())[0]
    def test_short_verified_card(self):
        self.assertIsNotNone(self.convert())
    def test_reject_invented_start_quote(self):
        self.row["start_evidence"]="Несуществующая в источнике цитата"
        self.assertIsNone(self.convert())
    def test_reject_old_start(self):
        self.row["start"]="2026-12-06"
        self.assertIsNone(self.convert())
    def test_search_result_is_not_opened_page(self):
        self.assertFalse(grounded(self.bank,self.url,self.row["start_evidence"],{},set(),{canonical(self.url)}))
    def test_opened_cited_source(self):
        self.assertTrue(grounded(self.bank,self.url,self.row["start_evidence"],{},{canonical(self.url)},{canonical(self.url)}))
    def test_exclude_unofficial_url(self):
        self.row["source_url"]="https://example.com/promo"
        self.assertIsNone(self.convert())
    def test_unconfirmed_end_not_required(self):
        self.row["end"]="2027-01-01"
        self.assertNotIn("end",self.convert())
    def test_long_pdf_not_silently_truncated(self):
        text="a"*230000+"LAST"
        batches=list(chunks([{"text":text}]))
        self.assertGreater(len(batches),2)
        self.assertTrue(batches[-1][-1]["text"].endswith("LAST"))
