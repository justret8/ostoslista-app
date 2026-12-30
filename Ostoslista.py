"""Ostoslista, valinnainen automaattinen hintojen päivitys. Python 3.10+."""
from __future__ import annotations
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import concurrent.futures
import json
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time
import urllib.request
import urllib.error
import urllib.robotparser
import webbrowser

BASE = Path(__file__).resolve().parent
CACHE = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Ostoslista" / "hinnat-v1.json"
STORE = {"s":"S-kaupat","k":"K-Ruoka"}
ROOT = {"s":"https://www.s-kaupat.fi", "k":"https://www.k-ruoka.fi"}
AGENT = "OstoslistaFI/1.0 (personal grocery price check)"
MAX_SIZE = 6_000_000


def clock():
    # Euroopan kesä- ja talviaika ilman erillistä Windowsin aikavyöhykepakettia.
    now = datetime.now(timezone.utc)
    def change(month):
        dt = datetime(now.year, month, 31, 1, tzinfo=timezone.utc)
        return dt-timedelta(days=(dt.weekday()+1)%7)
    return now + timedelta(hours=3 if change(3)<=now<change(10) else 2)


class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts=[]
        self.hidden=0
        self.heading=False
        self.before=""
        self.started=False
        self.ld=[]
        self.json_tag=False

    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        if tag in ("style","script","noscript","svg","template"):
            self.hidden+=1
        if tag=="script" and attrs.get("type")=="application/ld+json":
            self.json_tag=True
        if not self.hidden and not self.heading and tag not in ("h1","a","button"):
            label=attrs.get("aria-label") or ""
            if len(label)<100 and re.match(r"^(?:(?:Normaali)?hinta|Ilman Plussa-korttia|Noin)\s+",label,re.I) and "€" in label:
                self.parts.append(label)
        if tag=="h1" and not self.hidden and not self.started:
            self.before=" ".join(self.parts)[-180:]
            self.parts=[]
            self.started=True
            self.heading=True

    def handle_endtag(self,tag):
        if tag in ("style","script","noscript","svg","template"): self.hidden=max(0,self.hidden-1)
        if tag=="script": self.json_tag=False
        if tag=="h1": self.heading=False

    def handle_data(self,data):
        if self.json_tag: self.ld.append(data)
        if self.hidden==0 and not self.heading: self.parts.append(data)


def money(value):
    m=re.fullmatch(r"(\d{1,5})(?:[,.](\d{1,2}))?", str(value).strip())
    if not m: raise ValueError("Tuntematon hintamuoto")
    cents=int(m[1])*100+int((m[2] or "").ljust(2,"0"))
    if not 0<cents<=9999999: raise ValueError("Hinta puuttuu")
    return cents


def product_amount(page,ean):
    # Vain saman EAN-tunnuksen EUR-tarjous. Ei hintahaarukoita, ehdotuksia tai muita tuotteita.
    values=set()
    for raw in page.ld:
        try: d=json.loads(raw)
        except (ValueError,RecursionError): continue
        nodes=d if isinstance(d,list) else d.get("@graph",[d]) if isinstance(d,dict) else []
        if not isinstance(nodes,list): continue
        for p in nodes:
            if not isinstance(p,dict) or p.get("@type")!="Product": continue
            if str(p.get("gtin13") or p.get("gtin") or p.get("sku"))!=ean: continue
            offers=p.get("offers",[])
            for offer in offers if isinstance(offers,list) else [offers]:
                if not isinstance(offer,dict) or offer.get("priceCurrency")!="EUR": continue
                if "OutOfStock" in str(offer.get("availability","")): continue
                if "price" in offer: values.add(money(offer["price"]))
    if len(values)==1: return values.pop()
    raise ValueError("Yksiselitteinen pakkaushinta puuttuu")


def parse(html,shop,ean):
    page=Page()
    page.feed(html)
    text=" ".join(" ".join(page.parts).split()).replace("‑","-").replace("–","-")
    # Käytetään vain päätuotteen aluetta. Kilohinnat ja suositustuotteet jätetään pois.
    top=re.split(r"Pakkausmerkinnät|Tuotetiedot|Lisää ostoskoriin|Lisää suosikkeihin|Saatavuus muissa kaupoissa|Suosittelemme myös",text,1,flags=re.I)[0][:850]
    if re.search(r"ei (?:ole )?(?:saatavilla|valikoimassa)|tuotetta ei löytynyt|poistunut valikoimasta|ei myynnissä",page.before+" "+top,re.I):
        raise ValueError("Ei myynnissä")
    if len(text)<8: raise ValueError("Sivu on tyhjä")
    store=STORE[shop]
    if shop=="s":
        m=re.search(r"Myymälä\s*:\s*([^<>|]{2,64}?)\s*Hyllyväli",text)
        if m: store=m[1].strip()
        if re.search("kampanjahinta|alennettu hinta|30 päivän|tarjouserä",top,re.I):
            raise ValueError("Tilapäinen tarjous")
        found=re.search(r"Noin\s*(\d{1,5}\s*,\s*\d\d)\s*€(?!\s*/)",top,re.I)
    else:
        m=re.search(r"Hinta voimassa valitussa kaupassa\s+([^.<]{3,70})\.",text)
        if m: store=m[1].strip()
        tail=r"\s*(?:noin\s*)?(\d{1,5}\s*,\s*\d\d)\s*€\s*(?:kappale|pakkaus|kpl)"
        found=re.search(r"(?:Normaalihinta|Ilman Plussa-korttia)"+tail,top,re.I)
        if not found and re.search(r"Plussa|Etuhinta|tarjous voimassa|kampanja",top,re.I):
            raise ValueError("Ehdollinen hinta")
        if not found: found=re.search(r"\bHinta"+tail,top,re.I)
    cents=money(found[1].replace(" ","")) if found else product_amount(page,ean)
    return cents,store


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kw):
        return None


def read_url(url,limit):
    req=urllib.request.Request(url,headers={"User-Agent":AGENT,"Accept":"text/html,text/plain","Accept-Language":"fi"})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=5) as r:
        if r.status!=200: raise ValueError("Vastausta ei saatu")
        if r.headers.get('Age') and int(r.headers['Age'])>86400:
            raise ValueError("Välimuisti on liian vanha")
        if r.headers.get('Date'):
            stamp=parsedate_to_datetime(r.headers['Date'])
            if stamp.tzinfo and (datetime.now(timezone.utc)-stamp).total_seconds()>86400:
                raise ValueError("Vastaus on liian vanha")
        data=r.read(limit+1)
        if len(data)>limit: raise ValueError("Vastaus liian suuri")
        return data.decode('utf-8','replace')


def valid_url(source):
    shop=source.get("shop")
    if shop not in ROOT or not re.fullmatch(r"\d{13}",source.get("ean","")):return False
    start=ROOT[shop]+("/tuote/" if shop=="s" else "/kauppa/tuote/")
    end=("/" if shop=="s" else "-")+source["ean"]
    return bool(re.fullmatch(re.escape(start)+r"[a-z0-9_-]+"+re.escape(end),source.get("url","")))


class Prices:
    def __init__(self,folder=BASE,cache=CACHE):
        self.items={p["id"]:p for p in json.loads((folder/"hinnat.json").read_text(encoding="utf-8"))}
        self.cache=cache
        try:
            self.seen=json.loads(self.cache.read_text(encoding="utf-8"))
            if not isinstance(self.seen,dict):self.seen={}
        except (OSError,ValueError): self.seen={}
        self.delays={}
        self.rules={}
        self.last={}
        self.lock=threading.Lock()

    def allowed(self,source):
        shop=source["shop"]
        now=time.monotonic()
        if now<self.delays.get(shop,0): return False
        if shop not in self.rules or now-self.rules[shop][0]>86400:
            parser=urllib.robotparser.RobotFileParser()
            try:
                txt=read_url(ROOT[shop]+"/robots.txt",500000)
                parser.parse(txt.splitlines())
            except urllib.error.HTTPError as ex:
                if ex.code!=404: raise
                parser.parse([])
            self.rules[shop]=(now,parser)
        rules=self.rules[shop][1]
        if not rules.can_fetch(AGENT,source["url"]):return False
        wait=max(1.5,rules.crawl_delay(AGENT) or 0)-(time.monotonic()-self.last.get(shop,0))
        if wait>0:time.sleep(min(wait,8))
        if wait>8:return False
        self.last[shop]=time.monotonic()
        return True

    def one(self,source):
        if not valid_url(source): raise ValueError("Virheellinen tuoteosoite")
        shop=source["shop"]
        try:
            if not self.allowed(source):return None
            raw=read_url(source["url"],MAX_SIZE)
            price,store=parse(raw,shop,source["ean"])
            if not source["cents"]*0.25<=price<=source["cents"]*4:
                return None
            return dict(source,cents=price,store=store,date=clock().date().isoformat())
        except urllib.error.HTTPError as ex:
            if ex.code in (401,403,429,503):
                self.delays[shop]=time.monotonic()+86400
        except (ValueError,TypeError,OverflowError,RecursionError,IndexError):
            pass
        except OSError:
            self.delays[shop]=time.monotonic()+60
        return None

    def lookup(self,ean):
        item=self.items[ean]
        with self.lock:
            now=time.time()
            sources=item["offers"]
            to_query=[]
            for src in sources:
                if not valid_url(src) or src["ean"]!=ean: raise ValueError("Tuote ei täsmää")
                entry=self.seen.get(src["url"],{})
                if not isinstance(entry,dict) or not isinstance(entry.get("attempt"),(float,int)) or not 0<=now-entry["attempt"]<(86400 if entry.get("ok") else 900):
                    to_query.append(src)
            if to_query:
                # Enintään yksi pyyntö kerrallaan kumpaankin kauppaan.
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    for src,quote in zip(to_query,pool.map(self.one,to_query)):
                        url=src["url"]
                        previous=self.seen.get(url,{})
                        previous=previous.get("value") if isinstance(previous,dict) else None
                        self.seen[url]={"attempt":now, "ok":bool(quote),"value":quote or previous}
                try:
                    self.cache.parent.mkdir(exist_ok=True,parents=True)
                    temp=self.cache.with_suffix(".tmp")
                    temp.write_text(json.dumps(self.seen,ensure_ascii=False),encoding="utf-8")
                    temp.replace(self.cache)
                except OSError: pass
            fresh=[]
            ok=True
            for src in sources:
                rec=self.seen.get(src["url"],{})
                value=rec.get("value")
                if isinstance(value,dict) and value.get("date","")>=src["date"]:
                    fresh.append(value)
                if not rec.get("ok"):ok=False
            return {"id":ean,"offers":fresh,"complete":ok and len(fresh)==len(sources)}


def send_price(handler):
    match=re.fullmatch(r"/hinta/(\d{13})",handler.path)
    if not match or match[1] not in handler.server.prices.items:
        return handler.send(404)
    try: result=handler.server.prices.lookup(match[1])
    except (OSError,ValueError,KeyError,TypeError):return handler.send(503)
    handler.send(200,json.dumps(result,ensure_ascii=False).encode("utf-8"))


class Personal(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def setup(self):
        super().setup()
        self.connection.settimeout(8)
    def send(self,status,data=b"",mime="application/json; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type",mime)
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        if data:self.wfile.write(data)
    def do_GET(self):
        if self.headers.get("Host")!=self.server.hostport:return self.send(403)
        if self.path=="/":return self.send(200,self.server.html,"text/html; charset=utf-8")
        token=self.headers.get("X-Lista","")
        if not token.isascii() or not secrets.compare_digest(token,self.server.key):return self.send(403)
        send_price(self)


def serve():
    with ThreadingHTTPServer(("127.0.0.1",8790),Personal) as srv:
        srv.hostport="127.0.0.1:8790"
        srv.prices=Prices()
        srv.key=secrets.token_urlsafe(24)
        srv.html=(BASE/"Ostoslista.html").read_text(encoding="utf-8").replace(
            "<head>",'<head><meta id="online-service" content="local" name="hintapalvelu">',1).encode("utf-8")
        url="http://"+srv.hostport+"/#"+srv.key
        print("Ostoslista toimii vain tällä koneella. Pidä ikkuna auki käytön ajan.")
        print("Kaupoista tarkistetaan tunnistettujen tuotteiden julkiset tuotesivut.")
        print("Lopeta painamalla Ctrl + C. Avaa tarvittaessa tämä osoite selaimessa.")
        print(url)
        threading.Timer(0.35,webbrowser.open,args=[url]).start()
        srv.serve_forever()


def batch():
    db=Prices()
    count=0
    for p in db.items.values():
        reply=db.lookup(p["id"])
        byshop={o["shop"]:o for o in reply["offers"]}
        p["offers"]=[byshop.get(o["shop"],o) for o in p["offers"]]
        count+=len(byshop)
    print("Saatuja hintahavaintoja",count)
    if count:
        tmp=BASE/"hinnat.tmp"
        tmp.write_text(json.dumps(list(db.items.values()),indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
        tmp.replace(BASE/"hinnat.json")
    else:
        print("Yhtään uutta hintaa ei löytynyt. Aiempi hinnasto säilytettiin.")
        sys.exit(1)


if __name__=="__main__":
    try:
        if sys.argv[1:]==["--paivita"]:batch()
        else:serve()
    except KeyboardInterrupt:print("\nSuljettu.")
    except (OSError,ValueError) as exc:
        print("Tarkista, että ZIP on purettu ja ettei sovellus ole jo käynnissä.",exc)
        if not sys.argv[1:]:input("Sulje painamalla Enter.")
        sys.exit(1)
