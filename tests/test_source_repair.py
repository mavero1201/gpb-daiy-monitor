import unittest
from types import SimpleNamespace
from bs4 import BeautifulSoup
from collector import decode_web_response, content_text, reject_access_page
from evaluator import excluded_audience

class SourceRepairTests(unittest.TestCase):
    def test_utf8_even_with_wrong_http_encoding(self):
        value = "Дебетовые карты"
        response = SimpleNamespace(content=value.encode("utf-8"), text="incorrect")
        self.assertEqual(value, decode_web_response(response))

    def test_navigation_does_not_exclude_mass_offer(self):
        soup = BeautifulSoup("<nav>Private Banking Детская карта</nav><main>Кешбэк за покупки картой</main>", "html.parser")
        self.assertFalse(excluded_audience(content_text(soup).lower()))
        self.assertIsNotNone(soup.nav)

    def test_children_category_not_audience(self):
        self.assertFalse(excluded_audience("кешбэк на товары для детей"))
        self.assertTrue(excluded_audience("акция для детей"))
        self.assertTrue(excluded_audience("оформите детскую карту"))

    def test_error_page_is_not_source_content(self):
        for value in ("Target URL returned error 401: Unauthorized", "Возникла проблема при открытии сайта Сбербанка"):
            with self.assertRaises(RuntimeError):
                reject_access_page(value)
