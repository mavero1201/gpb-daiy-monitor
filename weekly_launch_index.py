"""Link-first launch discovery. Review artifact only, not automatic publication."""
import csv
import json
import re
from datetime import date
from pathlib import Path
from html import escape
from urllib.parse import urlparse
from concurrent.futures import ThreadPoolExecutor
from xml.etree import ElementTree
import requests
from collector import _fetch_document, _extract_published_at_html
from evaluator import MONTHS, declared_campaign_period, excluded_audience, has_multiple_offers, make_title, tidy
from official_rules_search import is_official_document_url
from sources import BANKS, reference_urls

FAMILIES = {
    "розыгрыш": r"розыгрыш|разыгра|разыгрыв|мегарозыгрыш|призов",
    "реферальная программа": r"реферал|приведи друга|пригласи\w* друг|приглаша\w* друз|деньги за рекомендац|рекоменду\w* карт",
    "кешбэк": r"к[еэ]шб[еэ]к",
    "бонусы / привлечение": r"бонус|вознаграждени|сертификат|подарок|подарки",
    "скидка / рассрочка": r"скидк|промокод|рассрочк",
}
DOMAINS = dict(zip(BANKS, ["gazprombank.ru","vtb.ru","alfabank.ru","sberbank.ru","tbank.ru","finance.ozon.ru","pay.yandex.ru","psbank.ru","halvacard.ru","mtsbank.ru","otpbank.ru","wb-bank.ru"]))
QUERIES = ("акция розыгрыш призов карта","приведи друга реферальная программа карта","новая акция карта кешбэк бонус оплата")

def tags(text):
    return [k for k,p in FAMILIES.items() if re.search(p,text,re.I)]

def explicit_launch(text,published=None):
    try:
        pair,quote=declared_campaign_period(text,published or date.today())
    except ValueError:
        pair,quote=None,""
    if quote=="conflicting_campaign_periods":
        return None,None,quote
    if pair:
        return pair[0],pair[1],quote
    value=re.sub(r'[«»"]','',text)
    months="|".join(MONTHS)
    dates=rf"(?P<day>\d{{1,2}})(?:[./](?P<num>\d{{1,2}})(?:[./](?P<ny>20\d{{2}}))?|\s+(?P<mon>{months})(?:\s+(?P<wy>20\d{{2}}))?)"
    subject=r"(?:акци\w*|предложени\w*|реферальн\w* программ\w*|новые условия)"
    verb=r"(?:старт\w*|начина\w*|действу\w*|провод\w*|продл\w*|вступа\w* в силу)"
    patterns=[rf"{subject}[^.!?]{{0,100}}?{verb}\s+с\s+{dates}",rf"\bс\s+{dates}(?:\s+года)?[^.!?]{{0,60}}?{verb}[^.!?]{{0,60}}?{subject}",rf"(?:период|срок)\s+(?:активного\s+)?участия\s+в\s+акции\s*[:–—-]?\s*с\s+{dates}"]
    found={}
    for pattern in patterns:
        for m in re.finditer(pattern,value,re.I):
            year=m.group("ny") or m.group("wy")
            if not year and published is None: continue
            try:
                dt=date(int(year) if year else published.year,int(m.group("num")) if m.group("num") else MONTHS[m.group("mon").lower()],int(m.group("day")))
            except ValueError:
                continue
            found[dt]=m.group(0)
    if len(found)==1:
        dt,proof=next(iter(found.items()))
        return dt,None,proof
    return None,None,"conflicting_start_dates" if found else ""

def official_source(bank,url):
    parsed=urlparse(url)
    if parsed.hostname=="t.me":
        channel=parsed.path.strip("/").split("/")[0].lower()
        return any(urlparse(ref).hostname=="t.me" and urlparse(ref).path.strip("/").lower()==channel for ref in reference_urls(bank)) and bool(re.search(r"/\d+$",parsed.path))
    return is_official_document_url(bank,url)

def day(value):
    try: return date.fromisoformat(value[:10])
    except (ValueError,TypeError): return None

def assess(row,start,end):
    text=row["raw_text"]; bank=row["bank"]; url=row["source_url"]
    mechanics=tags(text)
    if not mechanics or not official_source(bank,url): return None
    if excluded_audience(text.lower(),row.get("source_type","web")): return None
    if not re.search(r"дебетов|карт\w*|халв[аыой]|зарплат|плат[её]ж|оплат\w*|перевод\w*",text,re.I): return None
    reason=row.get("decision_reason","")
    if reason in {"marketplace_discount_without_bank_product","ecosystem_service_not_bank_product"}: return None
    pub=day(row.get("published_at",""))
    launch,finish,proof=explicit_launch(text,pub)
    if reason=="included" and day(row.get("promo_start","")):
        launch=day(row["promo_start"]); finish=day(row.get("promo_end","")); proof=row.get("date_evidence","") or proof
    if launch and not start<=launch<=end: return None
    if launch is None and pub and not start<=pub<=end: return None
    status="start_evidenced" if launch else "needs_start"
    if has_multiple_offers(text) or reason in {"multiple_offers_require_split","conflicting_campaign_periods"}: status="needs_offer_separation"
    if reason=="gamified_random_mechanic" or re.search(r"для юридических лиц|для предпринимателей|откры\w* (?:любой |рубл[её]вый )?вклад|куп\w* па[ий]|инвестиционн\w* продукт",text,re.I): status="needs_scope"
    return dict(bank=bank,title=tidy(row.get("title") or make_title(text,bank))[:180],mechanisms=", ".join(mechanics),start=launch.isoformat() if launch else "",end=finish.isoformat() if finish else "",status=status,evidence=proof,description_url=url,old_reason=reason,source_text=text)

def search_task(bank,query,end):
    q=f"site:{DOMAINS[bank]} {bank} {query} {next(k for k,v in MONTHS.items() if v==end.month)} {end.year}"
    report=dict(bank=bank,query=q,status="ok",urls=[])
    try:
        r=requests.get("https://www.bing.com/search",params={"q":q,"format":"rss"},headers={"User-Agent":"Mozilla/5.0"},timeout=12); r.raise_for_status()
        report["urls"]=list(dict.fromkeys(n.text for n in ElementTree.fromstring(r.content).findall(".//item/link") if n.text and is_official_document_url(bank,n.text)))[:3]
        if not report["urls"]: report["status"]="no_official_results"
    except Exception as exc:
        report.update(status="search_error",error=str(exc)[:240])
    return report

def fetch_candidate(pair):
    bank,url=pair
    try:
        text,soup,final=_fetch_document(url)
        if not is_official_document_url(bank,final): raise ValueError("redirect outside official domains")
        pub=_extract_published_at_html(soup,final) if soup is not None else None
        return dict(bank=bank,source_url=final,raw_text=text,source_type="web",published_at=pub.isoformat() if pub else "",decision_reason="independent_search"),None
    except Exception as exc:
        return None,dict(bank=bank,url=url,error=str(exc)[:240])

def build_index(raw_csv,out_dir,start,end,search=True):
    with open(raw_csv,encoding="utf-8-sig",newline="") as f: rows=list(csv.DictReader(f,delimiter=";"))
    log=[]; errors=[]
    if search:
        with ThreadPoolExecutor(max_workers=8) as pool:
            log=list(pool.map(lambda x:search_task(*x,end),[(b,q) for b in BANKS for q in QUERIES]))
        pairs=list(dict.fromkeys((r["bank"],u) for r in log for u in r["urls"]))
        with ThreadPoolExecutor(max_workers=4) as pool:
            for row,err in pool.map(fetch_candidate,pairs):
                if row: rows.append(row)
                if err: errors.append(err)
    entries=[]; seen=set()
    for row in rows:
        rec=assess(row,start,end)
        if not rec: continue
        key=(rec["bank"],re.sub(r"\W+"," ",rec["source_text"].lower()).strip())
        if key in seen: continue
        seen.add(key); entries.append(rec)
    entries.sort(key=lambda r:(BANKS.index(r["bank"]),r["status"],r["start"],r["title"]))
    out=Path(out_dir); out.mkdir(parents=True,exist_ok=True)
    fields=["bank","title","mechanisms","start","end","status","evidence","description_url","old_reason","source_text"]
    with (out/"launch_index.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=fields,delimiter=";"); writer.writeheader(); writer.writerows(entries)
    blocks=["<b>Новые акции Daily Banking — реестр ссылок для проверки</b>",f"{start:%d.%m.%Y} - {end:%d.%m.%Y}","<i>Даты подтверждены в источнике; охват, периметр и дубли между источниками требуют проверки. Не опубликовано.</i>"]
    for row in entries:
        if row["status"]!="start_evidenced": continue
        blocks.append(f'<b>{escape(row["bank"])} — {escape(row["title"])}</b>\n{escape(row["mechanisms"])}\nСтарт: {escape(row["start"])}\n<a href="{escape(row["description_url"],quote=True)}">Описание акции</a>')
    (out/"launch_preview.html").write_text("\n\n".join(blocks),encoding="utf-8")
    counts={status:sum(r["status"]==status for r in entries) for status in sorted({r["status"] for r in entries})}
    (out/"launch_search_audit.json").write_text(json.dumps(dict(counts=counts,searches=log,fetch_errors=errors),ensure_ascii=False,indent=2),encoding="utf-8")
    print("LINK-FIRST COUNTS:",counts)
    return entries

if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("raw_csv"); parser.add_argument("out_dir"); parser.add_argument("start",type=date.fromisoformat); parser.add_argument("end",type=date.fromisoformat)
    args=parser.parse_args()
    build_index(args.raw_csv,args.out_dir,args.start,args.end)
