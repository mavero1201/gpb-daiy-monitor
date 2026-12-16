"""Research-to-Telegram handoff. No heuristic rejection of incomplete cards."""
import argparse
import csv
import hashlib
import json
import re
import subprocess
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

BANKS = ("Газпромбанк","ВТБ","Альфа-Банк","Сбер","Т-Банк","Ozon Банк","Яндекс Банк","ПСБ","Совкомбанк","МТС Банк","ОТП Банк","Wildberries Банк")
MECHANICS = ("кешбэк","розыгрыш","реферальная программа","привлечение","транзакционная активность","скидка / промокод","другие механики")
DOMAINS = dict(zip(BANKS, [
    ("gazprombank.ru","gpb.ru"), ("vtb.ru",), ("alfabank.ru","alfabank.servicecdn.ru"),
    ("sberbank.ru","sberbank.com","sberspasibo.ru","spasibosberbank.ru"), ("tbank.ru","tbank-online.com"),
    ("finance.ozon.ru","ozon-bank.ru"), ("yandex.ru","pay.yandex.ru","yabank.yandex.ru"), ("psbank.ru",),
    ("sovcombank.ru","halvacard.ru"), ("mtsbank.ru",), ("otpbank.ru",), ("wb-bank.ru",)
]))
CHANNELS = dict(zip(BANKS, [
    ("gazprombank",), ("bankvtb","vtbvygoda"), ("alfabank","alfa_vygodno"), ("sberbank","sber"),
    ("tbank","tinkoffbank"), ("ozon_bank_official","ozonbank"), ("yandexfintech",), ("psbbank",),
    ("sovcombankofficial","sovcombank","halvacard_official","halvacard"), ("mts_bank_official",),
    ("otpbanknews",), ("wildberriesofficialcustomer","wildberriesru_official"),
]))
def official_url(bank, url):
    try:
        p = urlparse(url)
        host = (p.hostname or "").lower()
        if p.scheme != "https" or p.username or p.password or not p.path.strip("/"):
            return False
        if host in ("t.me","max.ru"):
            parts = p.path.strip("/").split("/")
            if parts[0] == "s" and host == "t.me":
                parts = parts[1:]
            return len(parts)==2 and parts[0].lower() in CHANNELS[bank] and bool(re.fullmatch(r"[A-Za-z0-9_-]+",parts[1]))
        return any(host == d or host.endswith("." + d) for d in DOMAINS[bank])
    except (ValueError,TypeError,KeyError):
        return False

def nonempty(value):
    return isinstance(value,str) and bool(value.strip())

def period(doc):
    start,end=map(date.fromisoformat,(doc["period_start"],doc["period_end"]))
    if start.weekday()!=0 or end-start!=timedelta(days=6):
        raise ValueError("Period must be Monday-Sunday")
    return start,end

def issue_date(row):
    basis=row.get("date_basis","confirmed_start")
    if basis=="confirmed_start":
        return date.fromisoformat(row["start"])
    if basis=="launch_announcement":
        if row.get("start"):
            raise ValueError("Announcement must not be presented as confirmed start")
        return date.fromisoformat(row["announcement_date"])
    raise ValueError("Unsupported date basis")

def evidence_urls(row):
    bank=row["bank"]
    if row.get("source_type","bank")=="bank":
        return official_url(bank,row["source_url"]) and official_url(bank,row["start_source_url"])
    if row.get("source_type")!="organizer_rules" or row.get("date_basis","confirmed_start")!="confirmed_start":
        return False
    if not all(nonempty(row.get(k)) for k in ("organizer","organizer_evidence")):
        return False
    url=row["source_url"]
    if url!=row["start_source_url"]:
        return False
    p=urlparse(url)
    if p.scheme!="https" or not p.hostname or p.username or p.password or not p.path.strip("/"):
        return False
    # Explicit, per-document organizer provenance, not blanket domain trust.
    registry=json.loads(Path(__file__).with_name("research_reference").joinpath("organizer_sources.json").read_text(encoding="utf-8"))
    return any(x["bank"]==bank and x["url"]==url and x["organizer"]==row["organizer"] and nonempty(x.get("evidence")) for x in registry["items"])

def validate(doc):
    start,end=period(doc)
    if type(doc.get("release")) is not bool:
        raise ValueError("release must be boolean")
    coverage=doc["coverage"]
    keys=set()
    for row in coverage:
        key=(row["bank"],row["mechanic"])
        if key[0] not in BANKS or key[1] not in MECHANICS or key in keys:
            raise ValueError("Invalid/duplicate coverage cell")
        keys.add(key)
        if row["status"] not in ("reviewed","limited","not_checked") or not nonempty(row.get("note")):
            raise ValueError("Coverage status and note required")
        if row["status"]=="reviewed" and not row.get("sources"):
            raise ValueError("Reviewed coverage requires recorded sources")
    if keys != {(b,m) for b in BANKS for m in MECHANICS}:
        raise ValueError("All 84 coverage cells are required")
    identities=set()
    for row in doc["campaigns"]:
        bank=row["bank"]
        if bank not in BANKS or not all(nonempty(row.get(k)) for k in ("key","title","start_evidence","scope_evidence","source_url","start_source_url")):
            raise ValueError("Missing identity, scope or start evidence")
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{2,100}",row["key"]) or row["key"] in identities:
            raise ValueError("Duplicate or invalid campaign key")
        identities.add(row["key"])
        if row.get("scope") not in ("daily_banking_retail", "daily_banking_mass"):
            raise ValueError("Campaign must be verified retail Daily Banking; business products excluded")
        launch=issue_date(row)
        if not start<=launch<=end:
            raise ValueError("Campaign start or launch announcement outside issue")
        if row.get("end") and date.fromisoformat(row["end"])<launch:
            raise ValueError("End before start")
        if not evidence_urls(row):
            raise ValueError("Unregistered official evidence URL")
        if not row.get("mechanics") or not set(row["mechanics"])<=set(MECHANICS):
            raise ValueError("Invalid mechanics")
        if len(row["title"])>180 or any(len(str(row.get(k,"")))>600 for k in ("reward","conditions","goal")):
            raise ValueError("Use short summary and official link, do not truncate conditions silently")
    if not isinstance(doc.get("unresolved"),list):
        raise ValueError("Unresolved candidates list required")
    if doc["release"] and not doc["campaigns"]:
        raise ValueError("Release blocked: no verified campaigns")
    # Coverage is a research quality metric, not a reason to suppress
    # individually verified campaigns. Unresolved leads stay in the registry.
    return start,end

def render(doc):
    start,end=validate(doc)
    header=f"📌 <b>Мониторинг банковских акций Daily Banking</b>\n<b>{start:%d.%m.%Y} - {end:%d.%m.%Y}</b>"
    if doc.get("supplement") is True:
        header=header.replace("Мониторинг банковских акций Daily Banking","Дополнение к выпуску Daily Banking")
    if any(r["status"]!="reviewed" for r in doc["coverage"]) or doc["unresolved"]:
        header += "\n<i>Подтверждённые предложения из доступных источников. Охват неполный; возможны пропуски. Неподтверждённые акции не включены.</i>"
    blocks=[]
    for row in sorted(doc["campaigns"],key=lambda r:(BANKS.index(r["bank"]),issue_date(r),r["title"])):
        lines=[f'<b>{escape(row["bank"])} - {escape(row["title"])}</b>']
        for field,label in (("reward","Вознаграждение"),("conditions","Условия"),("goal","Цель")):
            if row.get(field):
                lines.append(f"<b>{label}:</b> {escape(row[field])}")
        lines.append("<b>Механика:</b> "+escape(", ".join(row["mechanics"])))
        launch=issue_date(row)
        if row.get("date_basis")=="launch_announcement":
            lines.append(f"<b>Анонс запуска:</b> {launch:%d.%m.%Y}; точное начало не подтверждено")
            if row.get("end"):
                finish=date.fromisoformat(row["end"])
                lines.append(f"<b>Окончание:</b> {finish:%d.%m.%Y}")
        elif row.get("end"):
            finish=date.fromisoformat(row["end"])
            lines.append(f"<b>Срок акции:</b> {launch:%d.%m.%Y} - {finish:%d.%m.%Y}")
        else:
            lines.append(f"<b>Начало акции:</b> {launch:%d.%m.%Y}; окончание не подтверждено")
        if row.get("source_type")=="organizer_rules":
            lines.append("<b>Организатор:</b> "+escape(row["organizer"]))
        lines.append(f'<a href="{escape(row["source_url"],quote=True)}">Описание акции</a>')
        if row["source_url"]!=row["start_source_url"]:
            lines.append(f'<a href="{escape(row["start_source_url"],quote=True)}">Подтверждение даты</a>')
        blocks.append("\n".join(lines))
    pages=[]; current=header
    for block in blocks:
        if len(header)+len(block)+2>3600: raise ValueError("Card too large")
        if len(current)+len(block)+2>3600:
            pages.append(current); current=header
        current+="\n\n"+block
    if blocks: pages.append(current)
    return pages

def persist(path):
    subprocess.run(["git","add",str(path)],check=True)
    subprocess.run(["git","commit","-m",f"Record research digest delivery {path.stem}"],check=True)
    subprocess.run(["git","push","origin","HEAD:main"],check=True)

def previous_week():
    today=datetime.now(ZoneInfo("Europe/Moscow")).date()
    monday=today-timedelta(days=today.weekday())
    return monday-timedelta(days=7),monday-timedelta(days=1)

def publish(doc,pages):
    from main import send_telegram
    start,end=period(doc)
    if not doc["release"] or (start,end)!=previous_week():
        raise ValueError("No current-week release authorization")
    base=f"{start}_{end}"
    # Any overlapping legacy/manual issue blocks another whole-week send.
    for directory in ("data/manual_publications","data/weekly_auto_sent"):
        for path in Path(directory).glob("*"):
            m=re.search(r"(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})",path.name)
            if m and date.fromisoformat(m[1])<=end and date.fromisoformat(m[2])>=start:
                raise ValueError("Existing legacy delivery record; reconcile before sending")
    marker=Path("data/research_deliveries")/(base+".json")
    if doc.get("supplement") is True:
        original=json.loads(Path("research_inbox").joinpath(base+".json").read_text(encoding="utf-8"))
        prior=json.loads(marker.read_text(encoding="utf-8"))
        if prior.get("pending") is not None or not prior.get("hashes") or prior.get("sent")!=len(prior["hashes"]):
            raise ValueError("Original issue is not fully delivered")
        old_keys={r["key"] for r in original["campaigns"]}
        old_sources={r["source_url"] for r in original["campaigns"]}
        if any(r["key"] in old_keys or r["source_url"] in old_sources for r in doc["campaigns"]):
            raise ValueError("Supplement overlaps original publication")
        marker=Path("data/research_supplement_deliveries")/(base+".json")
    hashes=[hashlib.sha256(p.encode()).hexdigest() for p in pages]
    progress=json.loads(marker.read_text()) if marker.exists() else {"hashes":hashes,"sent":0,"pending":None}
    if progress["hashes"]!=hashes: raise ValueError("Issue changed after delivery began")
    if progress["pending"] is not None: raise ValueError("Previous send uncertain; reconcile, never blindly resend")
    marker.parent.mkdir(parents=True,exist_ok=True)
    for i,body in enumerate(pages):
        if i<progress["sent"]: continue
        progress["pending"]=i
        marker.write_text(json.dumps(progress,indent=2),encoding="utf-8"); persist(marker)
        send_telegram(body)
        progress["sent"]=i+1; progress["pending"]=None
        marker.write_text(json.dumps(progress,indent=2),encoding="utf-8"); persist(marker)
    print("DELIVERY CONFIRMED:",progress["sent"],"parts")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("manifest")
    args=parser.parse_args()
    path=Path(args.manifest)
    doc=json.loads(path.read_text(encoding="utf-8"))
    start,end=validate(doc)
    if path.name!=f"{start}_{end}.json":
        raise ValueError("Manifest filename does not match issue period")
    if (path.parent.name=="research_supplements") != (doc.get("supplement") is True):
        raise ValueError("Supplement must be in separate directory")
    pages=render(doc)
    suffix="_supplement" if doc.get("supplement") is True else ""
    out=Path("artifacts"); out.mkdir(exist_ok=True)
    for i,body in enumerate(pages,1):
        (out/f"research_preview_{start}_{end}{suffix}_part{i}.html").write_text(body,encoding="utf-8")
    fields=["bank","key","title","start","end","date_basis","announcement_date","source_type","organizer","mechanics","reward","conditions","goal","source_url","start_source_url","start_evidence","scope_evidence"]
    with (out/f"research_registry_{start}_{end}{suffix}.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=fields,delimiter=";",extrasaction="ignore")
        writer.writeheader()
        for row in doc["campaigns"]:
            writer.writerow(dict(row,mechanics=", ".join(row["mechanics"])))
    print("VALIDATED:",len(doc["campaigns"]),"campaigns; release =",doc["release"])
    if doc["release"]: publish(doc,pages)
    else: print("DRAFT ONLY: no Telegram send")

if __name__=="__main__":
    main()
