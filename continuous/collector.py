"""INKORA lead collector. Python 3.10+, no packages or paid API keys."""
import argparse
import csv
from providers import wikidata
import json
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
FIELDS = "business_name industry country city address website email phone".split()
CITIES = [
    ("US", "New York", 40.713, -74.006), ("GB", "London", 51.507, -0.128),
    ("CA", "Toronto", 43.653, -79.383), ("AU", "Sydney", -33.869, 151.209),
    ("AE", "Dubai", 25.204, 55.271), ("SG", "Singapore", 1.352, 103.820),
]
NY = "https://data.cityofnewyork.us/resource/w7w3-xahh.json"
def fetch(url, params):
    req = Request(url + "?" + urlencode(params), headers={"User-Agent":"INKORA-Lead-Collector/1.0", "Accept":"application/json"})
    with urlopen(req, timeout=70) as response:
        return json.load(response)

def nyc(cursor):
    params = {"$limit":500, "$order":"license_nbr", "$where":"license_status='Active' AND license_nbr > '" + cursor.replace("'", "''") + "'"}
    data = fetch(NY, params)
    rows = []
    for x in data:
        rows.append(dict(business_name=x.get("dba_trade_name") or x.get("business_name"), industry=x.get("business_category"), country="US", city=x.get("address_city"), address=" ".join(filter(None,[x.get("address_building"), x.get("address_street_name")])), phone=x.get("contact_phone"), source_ref=NY+"?"+urlencode({"license_nbr":x["license_nbr"]})))
    return rows, data[-1]["license_nbr"] if len(data)==500 else "", len(data)<500

def osm(cursor, cities=None):
    if cities is None:
        cities = json.loads((ROOT/"cities.json").read_text(encoding="utf-8-sig")) if (ROOT/"cities.json").exists() else CITIES
    index = int(cursor or 0) % len(cities)
    country, city, lat, lon = cities[index]
    scope = f'(around:3000,{float(lat)},{float(lon)})'
    kind = '[~"^(amenity|healthcare|shop|craft|office|tourism|leisure)$"~"."]'
    query = (
        f'[out:json][timeout:30];(nwr{scope}[name]{kind}[~"^(contact:)?website$"~"."];'
        f'nwr{scope}[name]{kind}[~"^(contact:)?email$"~"."];);out tags 225;'
    )
    try:
        data = fetch("https://overpass-api.de/api/interpreter", {"data":query})
    except OSError:
        data = fetch("https://overpass.kumi.systems/api/interpreter", {"data":query})
    if data.get("remark"):
        raise ValueError(data["remark"])
    rows = []
    for item in data["elements"]:
        t = item["tags"]
        rows.append(dict(business_name=t["name"], country=country, city=t.get("addr:city", city), address=" ".join(filter(None,[t.get("addr:housenumber"), t.get("addr:street")])), industry=next((t[k] for k in ("healthcare","office","craft","shop","tourism","amenity","leisure") if k in t),""), phone=t.get("contact:phone") or t.get("phone"), website=t.get("contact:website") or t.get("website"), email=t.get("contact:email") or t.get("email"), source_ref=f'https://www.openstreetmap.org/{item["type"]}/{item["id"]}'))
    return rows,str((index+1)%len(cities)),index+1==len(cities)

def save(db, rows, source):
    for row in rows:
        vals = [str(row.get(k) or "").strip() for k in FIELDS]
        if not vals[0]:
            continue
        ref = str(row.get("source_ref") or "").strip()
        identity = "|".join([vals[0],vals[2],vals[3],vals[4] or vals[7] or vals[5] or ref]).casefold()
        db.execute("insert or replace into observations values(?,?,?,?,?)",(source,ref or identity,identity,json.dumps(vals,ensure_ascii=False),time.time()))

def export(db):
    tmp = ROOT/"leads.tmp"
    with tmp.open("w",newline="",encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(FIELDS+["sources","source_refs"])
        import itertools
        for _, group in itertools.groupby(db.execute("select identity,source,ref,vals from observations order by identity,updated"),lambda r:r[0]):
            merged=[""]*len(FIELDS)
            sources,refs=set(),set()
            for _,source,ref,vals in group:
                merged=[b or a for a,b in zip(merged,json.loads(vals))]
                sources.add(source)
                refs.add(ref)
            cells=merged+[" | ".join(sorted(sources))," | ".join(sorted(refs))]
            writer.writerow(["'"+v if v.lstrip().startswith(("=","+","-","@")) else v for v in cells])
    tmp.replace(ROOT/"leads.csv")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--watch",action="store_true")
    p.add_argument("--source",choices=["all","nyc","osm","wikidata","imports"],default="all")
    args=p.parse_args()
    db=sqlite3.connect(ROOT/"leads.sqlite",timeout=60)
    db.executescript("create table if not exists observations(source,ref,identity,vals,updated,primary key(source,ref)); create index if not exists by_identity on observations(identity); create table if not exists state(job primary key,cursor,due);")
    inbox=ROOT/"imports"
    inbox.mkdir(exist_ok=True)
    while True:
        for job,read in [("nyc",nyc),("osm",osm),("wikidata",lambda c: wikidata(c,CITIES,fetch))]:
            if args.source not in ("all",job):
                continue
            cursor,due=db.execute("select cursor,due from state where job=?",(job,)).fetchone() or ("",0)
            if due>time.time():
                continue
            try:
                rows,nxt,done=read(cursor)
                with db:
                    save(db,rows,{"nyc":"NYC Open Data","wikidata":"Wikidata (CC0)","osm":"© OpenStreetMap contributors (ODbL)"}[job])
                    db.execute("insert or replace into state values(?,?,?)",(job,nxt,time.time()+(86400 if done else 60)))
                print(job,len(rows),flush=True)
            except Exception as err:
                with db:
                    db.execute("insert or replace into state values(?,?,?)",(job,cursor,time.time()+600))
                print(job,str(err),flush=True)
        if args.source in ("all","imports"):
            for f in inbox.glob("*/*.csv"):
                key=str(f.relative_to(inbox))
                stamp=str(f.stat().st_mtime_ns)
                if db.execute("select 1 from state where job=? and cursor=?",(key,stamp)).fetchone():
                    continue
                try:
                    with db,f.open(encoding="utf-8-sig",newline="") as handle:
                        reader=csv.DictReader(handle)
                        if "business_name" not in (reader.fieldnames or []):
                            raise ValueError("missing business_name")
                        save(db,reader,f.parent.name)
                        db.execute("insert or replace into state values(?,?,0)",(key,stamp))
                except (ValueError,OSError,csv.Error) as err:
                    print(key,str(err),flush=True)
        try:
            export(db)
        except PermissionError:
            print("Close leads.csv to refresh export",flush=True)
        if not args.watch:
            break
        time.sleep(60)
if __name__=="__main__":
    main()
