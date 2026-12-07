from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlparse, urljoin
import re

import requests
import urllib3
from bs4 import BeautifulSoup

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

from collector import RawItem, clean_text, _fetch_document, content_text, decode_web_response, reject_access_page
from sources import official_link_priority
from official_rules_search import discover_official_rule_urls

MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4,
    "мая": 5, "июня": 6, "июля": 7, "августа": 8,
    "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}

MONTHS_LOCATIVE = {
    "январе": 1, "феврале": 2, "марте": 3, "апреле": 4,
    "мае": 5, "июне": 6, "июле": 7, "августе": 8,
    "сентябре": 9, "октябре": 10, "ноябре": 11, "декабре": 12,
}

PROMO_SIGNALS = (
    "акци", "кешбэк", "кэшбэк", "бонус", "розыгрыш", "подар",
    "скидк", "промокод", "выигра", "приз", "вернем", "вернём",
    "сертификат", "подарочн", "поощрен", "разыгра", "разыгрыв", "бесплатно", "без комиссии", "реферал", "приведи друга", "пригласите друга", "деньги за рекомендац",
)
ACTION_SIGNALS = (
    # Только явные клиентские действия по продукту/транзакции.
    # Нельзя использовать существительные вроде "покупки"/"перевод" или
    # общее "участвовать": иначе в Daily Banking попадают конкурсы и
    # нефинансовые промо, где эти слова встречаются лишь в описании приза.
    "оформ", "закаж", "соверш", "оплат", "оплачива", "потрать", "покупайт", "купит", "осуществить", "выбирайте", "забронируйте", "рекомендуйте", "воспользуетесь", "пригласите", "приглашайте", "порекомендуйте", "приведите", "отправьте ссылку",
    "попол", "снимайт", "снять", "перевед", "подключ", "активир",
    "откро", "перенес", "перенос", "зачисл", "выпуст",
)

ACTION_PATTERNS = (
    r"\b(?:зайдите|заходите)\s+в\s+(?:мобильное\s+)?(?:приложение|интернет-банк)",
    r"\bзарегистриру\w*\s+(?:в|на)\s+(?:акци\w*|программ\w*)",
    r"\bвыберите\s+(?:категори\w*|предложени\w*|кешбэк\w*|кэшбэк\w*)",
    r"\bиспользуйте\s+промокод",
    r"\bза\s+кажд\w*\s+\d[\d\s]*\s*(?:₽|руб\w*)[^.!?]{0,150}(?:билет|шанс|бонус|приз)",
    r"\bзакупайтесь\s+от\s+\d",
    r"\b(?:получите|получать|получайте)\s+зарплат\w*\s+на\s+карт",
)
BANKING_CONTEXT = (
    "карт", "дебетов", "счет", "счёт", "платеж", "оплат", "покуп",
    "перевод", "попол", "сняти", "банкомат", "кешбэк", "кэшбэк",
    "балл", "кошелек", "кошелёк", "вклад", "страхован", "осаго",
    "каско", "pay", "пэй", "зарплат", "перенос номера", "оплата улыбкой", "втб онлайн", "приложении банка",
)
EXCLUDE_KEYWORDS = (
    "детская карта", "детской карт", "детских карт", "для детей",
    "альфа-картах для детей", "premium", "private banking", "премиальн",
    # Узкие сегменты вне mass-market Daily Banking.
    "военная пенсия", "военной пенсии", "военную пенсию", "военных пенсион",
)

GAMIFICATION_SIGNALS = (
    "барабан", "колесо фортуны", "крутите колесо", "крути колесо",
    "вращайте колесо", "дополнительная попытка", "получите попытку",
    "получи попытку", "попытку за", "попытки за",
)

RULE_LINK_HINTS = (
    "правил", "услов", "rule", "rules", "terms", "promo", "action",
    "cashback", "bonus", "offer", "document", "docs", ".pdf",
)

EMOJI_RE = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")


@dataclass
class Evaluation:
    included: bool
    reason: str
    title: str = ""
    goal: str = ""
    mechanic: str = ""
    reward: str = ""
    conditions: str = ""
    promo_start: date | None = None
    promo_end: date | None = None
    evidence_url: str = ""
    date_status: str = ""
    date_evidence: str = ""


def tidy(text: str) -> str:
    text = EMOJI_RE.sub("", text)
    text = clean_text(text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    return text.strip(" -–—")


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", tidy(text))
    return [p.strip() for p in parts if p.strip()]


def has_customer_action(text: str) -> bool:
    low = tidy(text).lower()
    if any(signal in low for signal in ACTION_SIGNALS):
        return True
    return any(re.search(pattern, low, re.IGNORECASE) for pattern in ACTION_PATTERNS)


def is_gamified_random_mechanic(text: str) -> bool:
    """Exclude spin/wheel/attempt mechanics with an uncertain immediate outcome.

    Formal prize draws remain a separate promo mechanic in scope according to
    the existing regression baseline. This guard targets in-app gamification
    such as "spin the drum/wheel" rather than every probabilistic promotion.
    """
    low = tidy(text).lower()
    return any(signal in low for signal in GAMIFICATION_SIGNALS)


def has_monitored_bank_product_link(item: RawItem, evidence_text: str) -> bool:
    post = tidy(item.text).lower()
    evidence = tidy(evidence_text).lower()

    # Публикация в канале банка сама по себе не означает, что акция
    # стимулирует использование продукта этого банка.
    if item.bank == "МТС Банк" and "мтс оплат" in post:
        phrases = (
            "картой мтс банка",
            "карта мтс банка",
            "карты мтс банка",
            "карте мтс банка",
            "мтс деньги",
            "mts cashback",
            "счет мтс банка",
            "счёт мтс банка",
            "приложении мтс банка",
            "приложение мтс банка",
            "интернет-банк мтс банка",
            "клиент мтс банка",
            "клиенты мтс банка",
            "держателям карт мтс",
            "держатели карт мтс",
        )
        return any(value in post or value in evidence for value in phrases)

    return True


def is_external_link(url: str) -> bool:
    try:
        host = urlparse(url).netloc.lower()
    except ValueError:
        return False
    return bool(host) and "t.me" not in host and "telegram.me" not in host


def fetch_page_text(url: str) -> str:
    try:
        kwargs = {
            "timeout": 20,
            "headers": {"User-Agent": "Mozilla/5.0 GPB-Daily-Monitor/3.1"},
            "allow_redirects": True,
        }
        try:
            response = requests.get(url, **kwargs)
        except requests.exceptions.SSLError:
            response = requests.get(url, verify=False, **kwargs)
        response.raise_for_status()
        if "text/html" not in response.headers.get("content-type", "").lower():
            return ""
        soup = BeautifulSoup(decode_web_response(response), "html.parser")
        reject_access_page(clean_text(soup.get_text(" ", strip=True)))
        return content_text(soup)[:40000]
    except Exception:
        try:
            response = requests.get(
                "https://r.jina.ai/" + url,
                timeout=45,
                headers={
                    "User-Agent": "Mozilla/5.0 GPB-Daily-Monitor/3.2",
                    "Accept": "text/plain",
                },
            )
            response.raise_for_status()
            text = clean_text(decode_web_response(response))
            reject_access_page(text)
            return text[:40000]
        except Exception:
            return ""


def build_evidence(item: RawItem) -> tuple[str, str]:
    parts = [item.text]
    evidence_url = item.url
    checked = 0
    links = [
        link for link in item.external_links
        if is_external_link(link)
    ]
    links.sort(key=lambda link: official_link_priority(item.bank, link))

    for link in links:
        page_text = fetch_page_text(link)
        if page_text:
            parts.append(page_text)
            evidence_url = link
            checked += 1
        if checked >= 3:
            break
    return clean_text(" ".join(parts)), evidence_url


def _rule_link_priority(bank: str, url: str) -> tuple[int, int]:
    low = (url or "").lower()
    has_rule_hint = any(hint in low for hint in RULE_LINK_HINTS)
    return (0 if has_rule_hint else 1, official_link_priority(bank, url))


def recheck_exact_period(
    item: RawItem,
    base_evidence: str,
    base_url: str,
) -> tuple[tuple[date, date] | None, str, str]:
    """Targeted second pass for promo-like posts without a confirmed full period.

    We follow more external/rules links than the normal evaluator and one nested
    level of likely rules/documents. A promo remains excluded unless an exact
    start and end date are found in the official evidence.
    """
    queue = [
        link for link in item.external_links
        if is_external_link(link)
    ]
    queue = sorted(dict.fromkeys(queue), key=lambda url: _rule_link_priority(item.bank, url))

    # A social post often omits the official rules link. Search official
    # bank domains for candidates; never use search snippets as evidence.
    # The same matching-rules check below must validate the fetched document.
    for candidate in discover_official_rule_urls(item.bank, item.text):
        if candidate not in queue:
            queue.append(candidate)

    seen: set[str] = set()
    checked = 0
    evidence = base_evidence
    evidence_url = base_url

    while queue and checked < 8:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)

        try:
            page_text, soup, final_url = _fetch_document(url)
        except Exception:
            continue

        checked += 1
        if page_text:
            combined = clean_text(f"{evidence} {page_text}")
            period = period_from_matching_rules(item, page_text)
            if period:
                return period, combined, final_url or url
            evidence = combined
            evidence_url = final_url or url

        nested_links: list[str] = []
        if soup is not None:
            for tag in soup.select("a[href]"):
                href = tag.get("href") or ""
                if not href:
                    continue
                nested_links.append(urljoin(final_url or url, href))
        elif page_text:
            nested_links.extend(
                href.rstrip(".,;")
                for _, href in re.findall(
                    r"\[([^\]]*)\]\((https?://[^)\s]+)\)",
                    page_text,
                )
            )

        for link in nested_links:
            if not is_external_link(link) or link in seen or link in queue:
                continue
            low = link.lower()
            if any(hint in low for hint in RULE_LINK_HINTS):
                queue.append(link)

        queue.sort(key=lambda link: _rule_link_priority(item.bank, link))

    return None, evidence, evidence_url


def parse_numeric_date(day: str, month: str, year: str) -> date | None:
    try:
        y = int(year)
        if y < 100:
            y += 2000
        return date(y, int(month), int(day))
    except ValueError:
        return None


def extract_period(text: str, publication_date: date) -> tuple[date, date] | None:
    # Normalize legal-document time stamps and date suffixes, not the dates.
    text = re.sub(r"\b\d{1,2}:\d{2}(?::\d{2})?\b", "", text)
    text = re.sub(r"\b\d{1,2}\s*(?:час(?:ов|а)?|ч\.)\s*\d{1,2}\s*(?:минут(?:а|ы)?|мин\.)(?:\s*\d{1,2}\s*(?:секунд(?:а|ы)?|сек\.))?", "", text, flags=re.I)
    text = re.sub(r"[«»“”]", "", text)
    text = re.sub(r"(?<=\d{4})\s+(?:года|г\.)", "", text, flags=re.I)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\bдо\b", "по", text, flags=re.I)
    # Two explicit adjacent calendar dates, including cross-month weekends:
    # "на 31 октября и 1 ноября" is a two-day offer, not a single day.
    month_names = "|".join(MONTHS.keys())
    weekend = re.search(
        rf"\bна\s+(\d{{1,2}})\s+({month_names})\s+и\s+"
        rf"(\d{{1,2}})\s+({month_names})(?:\s+(20\d{{2}}))?\b",
        text, re.IGNORECASE,
    )
    if weekend:
        first_day, first_month, last_day, last_month, year = weekend.groups()
        year = int(year) if year else publication_date.year
        try:
            start_day = date(year, MONTHS[first_month.lower()], int(first_day))
            end_year = year + 1 if first_month.lower() == "декабря" and last_month.lower() == "января" else year
            end_day = date(end_year, MONTHS[last_month.lower()], int(last_day))
            if (end_day - start_day).days == 1:
                return start_day, end_day
        except ValueError:
            pass

    numeric = re.search(
        r"(?:с\s*)?(\d{1,2})[./](\d{1,2})[./](\d{2,4})\s*(?:-|–|—|по)\s*"
        r"(\d{1,2})[./](\d{1,2})[./](\d{2,4})",
        text, re.IGNORECASE,
    )
    if numeric:
        start = parse_numeric_date(numeric.group(1), numeric.group(2), numeric.group(3))
        end = parse_numeric_date(numeric.group(4), numeric.group(5), numeric.group(6))
        if start and end and start <= end:
            return start, end

    month_names = "|".join(MONTHS.keys())

    full_words = re.search(
        rf"с\s+(\d{{1,2}})\s+({month_names})\s+(\d{{4}})\s+по\s+"
        rf"(\d{{1,2}})\s+({month_names})\s+(\d{{4}})",
        text, re.IGNORECASE,
    )
    if full_words:
        start = date(int(full_words.group(3)), MONTHS[full_words.group(2).lower()], int(full_words.group(1)))
        end = date(int(full_words.group(6)), MONTHS[full_words.group(5).lower()], int(full_words.group(4)))
        if start <= end:
            return start, end

    shared_year = re.search(
        rf"с\s+(\d{{1,2}})\s+({month_names})\s+по\s+"
        rf"(\d{{1,2}})\s+({month_names})\s+(\d{{4}})",
        text, re.IGNORECASE,
    )
    if shared_year:
        year = int(shared_year.group(5))
        start = date(year, MONTHS[shared_year.group(2).lower()], int(shared_year.group(1)))
        end = date(year, MONTHS[shared_year.group(4).lower()], int(shared_year.group(3)))
        if start <= end:
            return start, end

    cross_month = re.search(
        rf"с\s+(\d{{1,2}})\s+({month_names})\s+по\s+"
        rf"(\d{{1,2}})\s+({month_names})(?!\s+\d{{4}})",
        text, re.IGNORECASE,
    )
    if cross_month:
        year = publication_date.year
        start = date(year, MONTHS[cross_month.group(2).lower()], int(cross_month.group(1)))
        end = date(year, MONTHS[cross_month.group(4).lower()], int(cross_month.group(3)))
        if start <= end:
            return start, end

    same_month = re.search(
        rf"(?:с\s+)?(\d{{1,2}})\s*(?:-|–|—|по)\s*(\d{{1,2}})\s+"
        rf"({month_names})(?:\s+(\d{{4}}))?",
        text, re.IGNORECASE,
    )
    if same_month:
        year = int(same_month.group(4)) if same_month.group(4) else publication_date.year
        month = MONTHS[same_month.group(3).lower()]
        start = date(year, month, int(same_month.group(1)))
        end = date(year, month, int(same_month.group(2)))
        if start <= end:
            return start, end

    whole_month = re.search(
        rf"(?:весь|всю|в\s+течение)\s+({month_names})",
        text, re.IGNORECASE,
    )
    if whole_month:
        month = MONTHS[whole_month.group(1).lower()]
        year = publication_date.year
        return date(year, month, 1), date(year, month, monthrange(year, month)[1])

    return None


def declared_campaign_period(text: str, reference_date: date) -> tuple[tuple[date, date] | None, str]:
    """Read a named CAMPAIGN period, not a draw, payout or purchase deadline.

    Only a full year-anchored period is accepted from documents. Absence of a
    year or a conflicting/malformed period is sent to manual review. This is
    stronger evidence than the first numeric pair on a long rules page.
    """
    # Customer participation outranks the administrative payout/draw window.
    participation = re.compile(r"(?:период|срок)\s+(?:активного\s+|принятия\s+)?участия\s+в\s+акции", re.I)
    active = []
    for marker in participation.finditer(text):
        chunk = text[marker.end():marker.end()+230]
        chunk = re.split(r"\b\d+\.\d+\.\s", chunk, maxsplit=1)[0]
        if re.search(r"\b20\d{2}\b", chunk):
            try:
                pair = extract_period(chunk, reference_date)
            except ValueError:
                pair = None
            if pair:
                active.append((pair, tidy(marker.group(0) + chunk[:170])))
    if len({pair for pair, _ in active}) > 1:
        return None, "conflicting_campaign_periods"
    if active:
        return active[0]
    markers = re.compile(
        r"(?:общий\s+)?(?:период|срок)\s+проведения\s+"
        r"(?:настоящей\s+)?акции"
        r"|акци[яи]\s+(?:действу\w*|провод\w*|проход\w*)",
        re.IGNORECASE,
    )
    found = []
    for m in markers.finditer(text):
        chunk = text[m.end():m.end() + 230]
        chunk = re.split(r"(?:(?:Период|Срок)\s+(?:выплаты|начисления|совершения|участия|приема|приёма))", chunk, maxsplit=1, flags=re.IGNORECASE)[0]
        if not re.search(r"\b20\d{2}\b", chunk):
            continue
        try:
            period = extract_period(chunk, reference_date)
        except ValueError:
            period = None
        if period:
            found.append((period, tidy(text[m.start():m.end()] + chunk[:170])))
    if not found:
        return None, ""
    distinct = {pair for pair, _ in found}
    if len(distinct) > 1:
        return None, "conflicting_campaign_periods"
    return found[0]


def extract_single_day_event(text: str, publication_date: date) -> tuple[date, date] | None:
    """Recognize an explicitly dated one-day promo, for REVIEW only.

    The quality gate rejects single-day offers from automatic publication.
    A standalone date is not a general campaign start/end period.
    """
    month_names = "|".join(MONTHS)
    for match in re.finditer(
        rf"\b(\d{{1,2}})\s+({month_names})(?:\s+(20\d{{2}}))?\b",
        text, re.IGNORECASE,
    ):
        before = text[max(0, match.start() - 20):match.start()].lower()
        if re.search(r"\b(?:до|по|к|после|с)\s*$", before):
            continue  # A deadline is not a one-day campaign period.
        nearby = text[max(0, match.start() - 100):min(len(text), match.end() + 120)].lower()
        if not any(token in nearby for token in (
            "кешбэк", "кэшбэк", "скидк", "акци", "альфа-пятниц",
            "возвращаем", "розыгрыш", "оплат",
        )):
            continue
        try:
            day = date(
                int(match.group(3)) if match.group(3) else publication_date.year,
                MONTHS[match.group(2).lower()],
                int(match.group(1)),
            )
        except ValueError:
            continue
        if abs((day - publication_date).days) <= 45:
            return day, day
    return None


def extract_date_hint(text: str) -> tuple[str, str]:
    """Keep deadline/activity-month wording without inventing campaign dates."""
    month_names = "|".join(MONTHS)
    deadline = re.search(
        rf"\bдо\s+\d{{1,2}}\s+(?:{month_names})(?:\s+20\d{{2}})?\b",
        text, re.IGNORECASE,
    )
    if deadline:
        return "deadline_only", tidy(deadline.group(0))
    activity_months = "|".join(MONTHS_LOCATIVE)
    activity = re.search(
        rf"\b(?:за\s+покупки\s+)?в\s+(?:{activity_months})(?:\s+20\d{{2}})?\b",
        text, re.IGNORECASE,
    )
    if activity:
        return "activity_month_only", tidy(activity.group(0))
    return "", ""


def has_multiple_offers(text: str) -> bool:
    """Do not merge different mechanics and their unrelated dates in one post."""
    low = tidy(text).lower()
    referral_and_marketplace = (
        any(x in low for x in ("рекоменд", "другу", "друзьям"))
        and "скидк" in low
        and any(x in low for x in ("wildberries", "wb"))
    )
    cashback_and_redemption = (
        ("кешбэк" in low or "кэшбэк" in low)
        and "специальный курс" in low
        and ("бонус" in low or "спасибо" in low)
    )
    return referral_and_marketplace or cashback_and_redemption


def period_from_matching_rules(
    item: RawItem, page_text: str,
) -> tuple[date, date] | None:
    """Only accept rule dates near the same reward, never from an arbitrary page."""
    reward = extract_reward(item.text, item.text, item.bank)
    amounts = re.findall(
        r"\d+(?:[,.]\d+)?\s*(?:%|₽|руб\w*|млн)",
        reward.lower(), re.IGNORECASE,
    )
    if not amounts:
        return None
    compact_page = re.sub(r"\s+", "", page_text.lower())
    for amount in amounts:
        needle = re.sub(r"\s+", "", amount.lower())
        start = 0
        while True:
            pos = compact_page.find(needle, start)
            if pos < 0:
                break
            # Find the corresponding position in the uncompressed text.
            # Use a conservative local excerpt: unrelated rules stay excluded.
            words = list(re.finditer(re.escape(amount.strip()).replace(r"\ ", r"\s*"), page_text, re.IGNORECASE))
            for found in words[:10]:
                excerpt = page_text[max(0, found.start() - 1100):min(len(page_text), found.end() + 1100)]
                # Без даты публикации год не выводим из времени сканирования.
                if item.published_at is None and not re.search(r"\b20\d{2}\b", excerpt):
                    continue
                reference_date = item.published_at.date() if item.published_at else date.today()
                declared, declaration_text = declared_campaign_period(
                    excerpt, reference_date,
                )
                if declaration_text == "conflicting_campaign_periods":
                    continue
                # Only rules clearly describing the same reward may supply
                # dates; the named campaign period outranks a random example.
                period = declared
                if period is None and "период проведения акции" not in excerpt.lower():
                    period = extract_period(excerpt, reference_date)
                if period:
                    return period
            start = pos + len(needle)
            break
    return None


def find_amount(text: str) -> str:
    match = re.search(r"\b\d[\d\s]{0,12}\s*(?:₽|руб(?:лей|ля|ль|\.)?)", text, re.IGNORECASE)
    return tidy(match.group(0)) if match else ""


def make_title(post_text: str, bank: str) -> str:
    text = tidy(post_text)
    low = text.lower()

    if "золот" in low and "яблок" in low and "50%" in low.replace(" ", ""):
        return "50% кешбэка в «Золотом Яблоке»"

    if "steam" in low and ("розыгрыш" in low or "разыгрыв" in low):
        amount = find_amount(text)
        return f"Розыгрыш {amount} за пополнение Steam" if amount else "Розыгрыш за пополнение Steam"

    if "apple id" in low and ("скидк" in low or "промокод" in low):
        pct = re.search(r"\b\d{1,3}\s*%", text)
        return f"Скидка {tidy(pct.group(0))} на пополнение Apple ID" if pct else "Скидка на пополнение Apple ID"

    named = re.search(r"(?:правила|условия)\s+(?:проведения\s+)?(?:маркетинговой\s+)?акции\s+[«\"]([^»\"]{3,110})[»\"]", text, re.I)
    if named:
        return tidy(named.group(1))
    for sentence in sentences(text):
        if any(x in sentence.lower() for x in PROMO_SIGNALS):
            sentence = re.sub(r"^(дарим|получайте|получите)\s+", "", sentence, flags=re.IGNORECASE)
            return tidy(sentence)

    return f"Акция {bank}"


def extract_reward(post_text: str, evidence_text: str, bank: str) -> str:
    post = tidy(post_text)
    low = post.lower()
    # Legal prize definitions often spell out the amount in parentheses.
    prize = re.search(r"(?:поощрение\s*/\s*приз|приз)\s*[-–—]\s*денежное вознаграждение[^.]{0,100}?в размере\s+(\d[\d ]*)\s*(?:\([^)]{1,80}\)\s*)?(руб\w*|₽)", post, re.I)
    if prize:
        return "Розыгрыш: приз " + tidy(prize.group(1) + " " + prize.group(2))

    if "золот" in low and "яблок" in low:
        pct = re.search(r"\b\d{1,3}\s*%", post)
        cap = re.search(r"максимальн\w*[^\d]{0,50}(\d[\d\s]*\s*₽)", post, re.IGNORECASE)
        if pct:
            result = f"{tidy(pct.group(0))} кешбэка"
            if cap:
                result += f", максимум {tidy(cap.group(1))}"
            return result

    if "steam" in low and ("розыгрыш" in low or "разыгрыв" in low):
        if bank == "МТС Банк":
            main_prize = re.search(r"главн\w*\s+приз[^\d]{0,40}(\d[\d\s]*\s*₽)", post, re.IGNORECASE)
            if main_prize:
                return f"Главный приз - {tidy(main_prize.group(1))}"
        prize_fund = re.search(r"призов\w*\s+фонд\w*[^\d]{0,30}(\d[\d\s]*\s*₽)", post, re.IGNORECASE)
        if prize_fund:
            return f"Призовой фонд {tidy(prize_fund.group(1))}"
        amount = find_amount(post)
        if amount:
            return f"Приз {amount}"

    if "apple id" in low:
        pct = re.search(r"\b\d{1,3}\s*%", post)
        if pct:
            return f"Скидка {tidy(pct.group(0))}"

    if any(x in low for x in ("розыгрыш", "разыгрыв", "разыграем", "приз")):
        bonus_prize = re.search(
            r"\b(\d+(?:[,.]\d+)?\s*(?:млн|миллион\w*)\s+бонус\w*(?:\s+спасибо)?)",
            post, re.IGNORECASE,
        )
        if bonus_prize:
            return f"Розыгрыш {tidy(bonus_prize.group(1))}"
        main_prize = re.search(
            r"главн\w*\s+приз\s*[-–—:]*\s*"
            r"(\d+(?:[,.]\d+)?\s*(?:млн|миллион\w*)\s*(?:₽|руб\w*))",
            post, re.IGNORECASE,
        )
        if main_prize:
            return f"Розыгрыш: главный приз {tidy(main_prize.group(1))}"

    cash_return = re.search(
        r"\b(?:верн(?:ем|ём|ут|ётся|ется)|возвращаем|вернём)\s+"
        r"(\d[\d\s]*\s*(?:₽|руб(?:лей|ля|ль|\.)?))",
        post, re.IGNORECASE,
    )
    if cash_return:
        return f"Возврат {tidy(cash_return.group(1))}"

    # A certificate is the reward, not the customer's payment amount.
    cert = re.search(
        r"сертификат(?:\s+[«\"„][^»\"“]{1,55}[»\"“])?"
        r"\s+(?:номиналом|на\s+сумму|в\s+размере)\s*"
        r"(\d[\d\s]{0,10}\s*(?:₽|руб\w*))"
        r"|сертификат\s+(\d[\d\s]{0,10}\s*(?:₽|руб\w*))",
        post, re.IGNORECASE,
    )
    if cert:
        return f"Сертификат {tidy(cert.group(1) or cert.group(2))}"

    for source in (post, evidence_text):
        for sentence in sentences(source):
            low_sentence = sentence.lower()
            if any(x in low_sentence for x in ("кешбэк", "кэшбэк", "бонус", "розыгрыш", "подар", "приз", "скидк", "сертификат")):
                without_dates = re.sub(r"\b\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?\b", "", sentence)
                if re.search(r"\d[\d\s]*(?:%|₽|руб)|\b\d+\s*балл", without_dates, re.IGNORECASE):
                    return tidy(sentence)
    return ""


def extract_conditions(post_text: str, evidence_text: str, bank: str) -> str:
    post = tidy(post_text)
    low = post.lower()

    if "золот" in low and "яблок" in low:
        amount = re.search(r"от\s+(\d[\d\s]*\s*₽)", post, re.IGNORECASE)
        result = "Оплатить покупку в «Золотом Яблоке» картой «Мир» Газпромбанка"
        if amount:
            result += f" на сумму {tidy(amount.group(0))}"
        return result + "."

    if "steam" in low:
        amount = re.search(r"от\s+(\d[\d\s]*\s*₽)", post, re.IGNORECASE)
        if bank == "Т-Банк":
            result = "Пополнить Steam через приложение Т-Банка"
            if amount:
                result += f" на сумму {tidy(amount.group(0))} одной транзакцией"
            return result + "."
        if bank == "МТС Банк":
            result = "Пополнить Steam через МТС Оплату"
            if amount:
                result += f" на сумму {tidy(amount.group(0))}"
            return result + "."

    if "apple id" in low:
        result = "Оплатить пополнение Apple ID ОТП Картой"
        if "промокод" in low:
            result += " с промокодом из условий акции"
        return result + "."

    for pattern in (
        r"(За каждые\s+\d[^.!?;]*[.!?;]?)",
        r"(\d{1,2}\s+[а-яё]+\s+закупайтесь[^.!?]*[.!?]?\s*(?:А оплачивайте[^.!?]*[.!?]?)?)",
        r"(Чтобы участвовать[^.!?]*[.!?]?)",
        r"(Оплатите[^.!?]*[.!?]?)",
        r"(Оплатить[^.!?]*[.!?]?)",
        r"(Совершите[^.!?]*[.!?]?)",
        r"(Оформите[^.!?]*[.!?]?)",
        r"(Пополните[^.!?]*[.!?]?)",
        r"(Снимите[^.!?]*[.!?]?)",
        r"(Активируйте[^.!?]*[.!?]?)",
        r"(Зарегистрируйтесь[^.!?]*[.!?]?)",
        r"(Переведите\s+зарплату[^.!?]*[.!?]?)",
        r"(Перенесите\s+номер[^.!?]*[.!?]?)",
        r"(Зайдите[^.!?]*[.!?]?)",
        r"(Заходите[^.!?]*[.!?]?)",
        r"(Выберите[^.!?]*[.!?]?)",
        r"(Используйте\s+промокод[^.!?]*[.!?]?)",
    ):
        match = re.search(pattern, post, re.IGNORECASE)
        if match:
            return tidy(match.group(1))

    for sentence in sentences(evidence_text):
        if has_customer_action(sentence):
            return tidy(sentence)
    return ""


def classify_goal(post_text: str) -> str:
    low = tidy(post_text).lower()
    if any(x in low for x in ("новым клиент", "новые клиенты", "новым владельц", "впервые оформ")):
        return "привлечение новых клиентов"
    if any(x in low for x in ("оформите кредит", "оформите карту", "откройте вклад", "открывайте вклад")):
        return "оформление банковского продукта"
    return "транзакционная активность текущих клиентов"


def classify_mechanic(post_text: str) -> str:
    low = tidy(post_text).lower()
    if any(x in low for x in ("розыгрыш", "разыгрыв", "разыгра")):
        return "розыгрыш"
    if any(x in low for x in ("реферал", "пригласите друга", "приглашайте друзей", "приведи друга", "деньги за рекомендац", "рекомендацию карты")):
        return "реферальная программа"
    if "сертификат" in low or "подарочная карта" in low:
        return "сертификат"
    if "кешбэк" in low or "кэшбэк" in low:
        return "кешбэк"
    if "скидк" in low or "промокод" in low:
        return "скидка / промокод"
    if "бонус" in low or "балл" in low:
        return "бонусы"
    if re.search(r"\b(?:вернем|вернём|возвращаем)\s+\d", low):
        return "денежный возврат"
    return "промо-механика"


def official_alfa_rule_campaign_period(text: str) -> tuple[date, date] | None:
    """Prefer the explicitly declared campaign period in official Alfa rules.

    A reporting, qualifying or participation subperiod MUST NOT silently
    become the campaign start. Do not infer dates from unrelated PDF examples.
    """
    if not tidy(text).lower().startswith(("правила проведения акции", "правила акции")):
        return None
    for match in re.finditer(
        r"Период\s+проведения\s+Акции\s*[–—-]\s*",
        text, re.IGNORECASE,
    ):
        excerpt = text[match.end():match.end() + 100]
        # PDF without an explicit campaign year must go to review, not
        # silently inherit the year of the current monitoring run.
        if not re.search(r"\b20\d{2}\b", excerpt):
            continue
        period = extract_period(excerpt, date(2026, 1, 1))
        if period:
            return period
    return None


def excluded_audience(text: str, source_type: str = "telegram") -> bool:
    # Category "товары для детей" does not define the eligible audience.
    text = re.sub(r"\b(?:товар\w*|одежд\w*|обув\w*|подар\w*|игруш\w*)\s+для детей\b", "", text)
    if source_type == "web":
        # Explicit eligibility or campaign title, not a site-wide menu.
        title = re.split(r"\b(?:url source\s*:|markdown content\s*:|1\.\s*общие положения\b)", text, maxsplit=1)[0][:220]
        target = r"(?:детск\w*\s+карт\w*|для детей|private banking|premium|премиальн\w*\s+(?:клиент\w*|карт\w*|обслуживан\w*)|военн\w*\s+пенси\w*)"
        if re.search(target, title):
            return True
        return bool(re.search(r"(?:акция\s+(?:только\s+)?для|участник\w*\s+(?:явля\w*|долж\w*|мож\w*)|предложение\s+для|оформите)\s+[^.!?]{0,80}" + target, text))
    return bool(re.search(r"\bдетск\w*\s+карт\w*\b", text)) or any(x in text for x in EXCLUDE_KEYWORDS)


def evaluate(item: RawItem) -> Evaluation:
    post_low = item.text.lower()

    if excluded_audience(post_low, item.source_type):
        return Evaluation(False, "excluded_segment")
    if item.bank == "Ozon Банк" and "зелён" in post_low and "цен" in post_low and not any(x in post_low for x in ("ozon карт", "озон карт", "картой ozon банка", "картой озон банка")):
        return Evaluation(False, "marketplace_discount_without_bank_product")
    if item.bank == "Газпромбанк" and "газпром бонус" in post_low and "х5" in post_low and "шанс на миллион" in post_low:
        return Evaluation(False, "ecosystem_subscription_promo")
    if is_gamified_random_mechanic(item.text):
        return Evaluation(False, "gamified_random_mechanic")
    if not any(x in post_low for x in PROMO_SIGNALS):
        return Evaluation(False, "no_promo_signal")
    if not any(x in post_low for x in BANKING_CONTEXT):
        return Evaluation(False, "no_banking_context")
    if not has_customer_action(item.text):
        return Evaluation(False, "no_customer_action")

    evidence, evidence_url = build_evidence(item)

    if not has_monitored_bank_product_link(item, evidence):
        return Evaluation(
            False,
            "ecosystem_service_not_bank_product",
            evidence_url=evidence_url,
        )

    # A mixed social post can describe separate offers with separate periods.
    # Never borrow the reward or dates of one offer for another.
    if has_multiple_offers(item.text):
        return Evaluation(
            False, "multiple_offers_require_split",
            evidence_url=item.url,
            date_status="multiple_offers",
            date_evidence="Несколько разных предложений в одной публикации",
        )

    # Если отсутствует дата публикации, для периода требуется явный год.
    reference_date = item.published_at.date() if item.published_at else date.today()
    explicit_year = bool(re.search(r"\b20\d{2}\b", item.text))
    is_official_alfa_rules = (
        item.bank == "Альфа-Банк"
        and item.source_type == "web"
        and tidy(item.text).lower().startswith(("правила проведения акции", "правила акции"))
    )
    # Explicitly labelled campaign periods outrank dates of draws, payouts,
    # activity windows, publications and deadlines on long official pages.
    declared_period, declared_quote = declared_campaign_period(
        item.text, reference_date,
    )
    period = (
        declared_period
        if declared_period is not None
        else official_alfa_rule_campaign_period(item.text)
        if is_official_alfa_rules
        else extract_period(item.text, reference_date)
        if item.published_at is not None or explicit_year
        else None
    )
    if declared_quote == "conflicting_campaign_periods":
        # A conflict is a hard REVIEW result. A later one-day phrase or a
        # second web lookup must never silently override it.
        return Evaluation(
            False, "conflicting_campaign_periods",
            date_status="conflicting_campaign_periods",
            date_evidence="Conflicting declared campaign periods",
            evidence_url=item.url,
        )
    # A date of a concert, draw or action deadline is not a campaign period.
    # Linked official rules outrank a date of a one-day benefit inside a longer campaign.
    one_day = None
    if not period and item.published_at is not None and extract_date_hint(item.text)[0] != "deadline_only":
        one_day = extract_single_day_event(item.text, reference_date)
    # An unlinked search result with the same percentage is insufficient
    # to replace an explicit one-day offer. Keep it in the review queue.
    if not period and not is_official_alfa_rules and (not one_day or any(is_external_link(link) for link in item.external_links)):
        found, checked_evidence, checked_url = recheck_exact_period(item, evidence, evidence_url)
        if found:
            period, evidence, evidence_url = found, checked_evidence, checked_url
    if not period and one_day:
        period = one_day
        evidence_url = item.url

    # Do not infer a period from the post date or a deadline alone.
    # Rules recheck was already performed above.

    # Keep fields from the original offer together for audit and review.
    # The linked rules can establish dates only when the reward matches.
    reward = extract_reward(item.text, item.text, item.bank)
    conditions = extract_conditions(item.text, item.text, item.bank)
    title = make_title(item.text, item.bank)
    mechanic = classify_mechanic(item.text)
    goal = classify_goal(item.text)
    base = dict(
        title=title, reward=reward, conditions=conditions,
        mechanic=mechanic, goal=goal, evidence_url=evidence_url,
    )

    if not period:
        date_status, date_evidence = extract_date_hint(item.text)
        if declared_quote == "conflicting_campaign_periods":
            date_status, date_evidence = "conflicting_campaign_periods", "More than one declared campaign period"
        reason = {
            "deadline_only": "deadline_only_needs_start",
            "activity_month_only": "activity_month_only_needs_terms",
        }.get(date_status, "no_exact_period_after_recheck")
        if date_status == "conflicting_campaign_periods":
            reason = "conflicting_campaign_periods"
        return Evaluation(
            False, reason, **base,
            date_status=date_status, date_evidence=date_evidence,
        )

    start, end = period
    if not reward:
        return Evaluation(
            False, "no_reward", **base, promo_start=start, promo_end=end,
        )
    if not conditions:
        return Evaluation(
            False, "no_conditions", **base, promo_start=start, promo_end=end,
        )
    if item.published_at is not None and end < item.published_at.date():
        return Evaluation(
            False, "period_ended_before_publication",
            **base, promo_start=start, promo_end=end,
        )

    return Evaluation(
        True, "included", **base,
        promo_start=start, promo_end=end,
        date_status="single_day" if start == end else "exact_period",
        date_evidence=declared_quote or (
            f"{start:%d.%m.%Y}" if start == end
            else f"{start:%d.%m.%Y} - {end:%d.%m.%Y}"
        ),
    )
