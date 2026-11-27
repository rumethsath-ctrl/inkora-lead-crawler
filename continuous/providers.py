"""Country/city queries for Wikidata business websites, with stable page cursors."""
import json
def wikidata(cursor,cities,fetch):
    idx,last=json.loads(cursor or "[0, 0]")
    # Wikidata identifiers for the default cities.
    places=["Q60","Q84","Q172","Q3130","Q612","Q334"]
    country,city,*_=cities[idx]
    query = """
    SELECT DISTINCT ?biz ?bizLabel ?web WHERE {
      { SELECT DISTINCT ?biz WHERE {
        ?biz wdt:P159 wd:CITY; wdt:P856 ?site .
        FILTER (xsd:integer(STRAFTER(STR(?biz), "/Q")) > LAST)
      } ORDER BY (xsd:integer(STRAFTER(STR(?biz), "/Q"))) LIMIT 100 }
      ?biz wdt:P856 ?web .
      SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
    }""".replace("CITY",places[idx]).replace("LAST",str(int(last)))
    bindings=fetch("https://query.wikidata.org/sparql",{"query":query,"format":"json"})["results"]["bindings"]
    rows=[]
    ids=set()
    for b in bindings:
        ref=b["biz"]["value"]
        ids.add(int(ref.rsplit("Q",1)[1]))
        rows.append(dict(business_name=b["bizLabel"]["value"],website=b["web"]["value"],source_ref=ref,city=city,country=country,industry="Organization"))
    if len(ids)==100:
        return rows,json.dumps([idx,max(ids)]),False
    return rows,json.dumps([(idx+1)%len(places),0]),idx+1==len(places)

