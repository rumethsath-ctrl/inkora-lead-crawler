# Country-specific business lead sources

The Worldwide Lead Research workflow reads these public sources and imports eligible organization listings with published websites into INKORA Desk. Filter **Country code** to see a market. The crawler keeps a confirmed page cursor per source, retries independently, and retains the publisher and data licence with each record. The GitHub Actions cache contains progress only. The established Continuous INKORA discovery schedule calls Worldwide Lead Research twice an hour.

## Worldwide sources

| Source | Coverage | Technology and terms |
| --- | --- | --- |
| Overture Maps Places | 2,763 city search areas across 246 country and territory codes. The expanded queue includes 2,217 additional city areas and has its own progress cursor. | [DuckDB](https://github.com/duckdb/duckdb) reads [Overture Places](https://docs.overturemaps.org/guides/places/) by indexed region. Search areas were derived from [Natural Earth public-domain places](https://www.naturalearthdata.com/about/terms-of-use/) and [GeoNames city data](https://www.geonames.org/export/) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). INKORA converts published coordinates into search rectangles. |
| Wikidata | Rotates all 249 assigned ISO country and territory codes for hospitals, hotels, restaurants and cafés with an official website statement. | [QLever](https://github.com/ad-freiburg/qlever) powers the [Wikimedia Wikidata Query Service](https://www.wikidata.org/wiki/Wikidata:SPARQL_query_service/API). [CC0 structured data](https://www.wikidata.org/wiki/Wikidata:Data_access). |
| Research Organization Registry | Rotates 249 country and territory codes for healthcare, education and research companies with a website. Results depend on ROR records and its paginated API. | [ROR API project](https://github.com/ror-community/ror-api) · [CC0 registry data](https://ror.org/about/) · [API pagination](https://ror.readme.io/docs/api-paging). |

Each source returns what its published dataset contains. Some remote territories have no suitable city area or business listings. The search queues track geographic reach and do not represent a count of businesses.

## Country directories

| Code | Coverage | GitHub project or tool | Official data and terms |
| --- | --- | --- | --- |
| `AU` | Australian registered charities with published websites in health, education or welfare | [CKAN DataStore](https://github.com/ckan/ckan), used through the official public API | [Australian Charities and Not-for-profits Commission, ACNC Register](https://www.acnc.gov.au/charity/about-charity-register/download-charity-register-data) · [Data catalogue](https://data.gov.au/data/dataset/acnc-register) · [CC BY 3.0 Australia](https://creativecommons.org/licenses/by/3.0/au/) |
| `TW` | Taiwanese hotels and homestays with a published business website | [GOV-TW tourism catalogue](https://github.com/GOV-TW/TBROC_GOV_TW), cross-reference for the public government dataset | [Tourism Administration lodging dataset](https://data.gov.tw/dataset/7780) · [Open Government Data License v1.0](https://data.gov.tw/license) |
| `IT` | Hotels, B&Bs, farm stays and campsites in South Tyrol, Italy | [Open Data Hub Content API](https://github.com/noi-techpark/opendatahub-content-api), used through the regional tourism API | [South Tyrol tourism accommodation](https://databrowser.opendatahub.com/dataset-overview/7c8f490d-7b54-4a88-801f-f7669f5aaed9) · [Per-record CC0 licensing](https://docs.opendatahub.com/licensing/) |
| `NZ` | Registered charities in education, healthcare, aged care and social services with a declared website | [NZ Open Data catalogue](https://github.com/olitreadwell/awesome-nz-open-data) and [OData](https://github.com/OData/odata.net) | [Charities Services Open Data](https://www.charities.govt.nz/charities-in-new-zealand/the-charities-register/open-data) · [CC BY 3.0 New Zealand](https://creativecommons.org/licenses/by/3.0/nz/) |
| `DE` | Germany's 2024 official hospital and rehabilitation directory, published in May 2026 | Python's standard ZIP and XML readers for the official XLSX | [German Federal and State Statistical Offices](https://www.statistikportal.de/de/veroeffentlichungen/krankenhausverzeichnis), reuse permitted with source attribution |
| `MX` | INEGI DENUE establishment directory, May 2026 CSV release. Target sectors include healthcare, hotels, real estate, legal services, HVAC and beauty salons | [mxcensus](https://github.com/CentroFuturoCiudades/mxcensus), reference for the bulk file layout | [INEGI DENUE](https://www.inegi.org.mx/app/mapa/denue/) · [INEGI terms of use](https://www.inegi.org.mx/inegi/terminos.html) |
| `FR` and French overseas territories | Open private education and medico-social establishments with declared websites | [Data Gouv Client](https://github.com/EdouardCourty/data-gouv-client/blob/main/docs/education.md) | [Ministry of Education directory](https://data.education.gouv.fr/explore/assets/fr-en-annuaire-education/export/) · [Etalab Open Licence 2.0](https://www.data.gouv.fr/pages/legal/licences/etalab-2-0) |
| `NO` | Norwegian limited companies in dental care, medical services, hotels, legal services, HVAC, real estate and beauty | [Official Brønnøysund OpenAPI project](https://github.com/brreg/openAPI/blob/master/specs/enhetsregisteret.yml) | [Business register API](https://data.brreg.no/enhetsregisteret/api/dokumentasjon/en/index.html) · [NLOD 2.0](https://data.norge.no/nlod/no/) |
| `ES` | Active hotel and accommodation registrations in Valencia, from the published March 2026 tourism register snapshot | [Datos.gob.es Catalog client](https://github.com/datania/datosgobes-catalog) | [Generalitat Valenciana official directory](https://datos.gob.es/es/catalogo/a10002983-datos-de-turismo-sobre-hoteles-en-la-comunidad-valenciana) · [CC BY](https://opendefinition.org/licenses/cc-by/) |

INKORA selects and normalizes the published fields under each provider's data terms. Each GitHub project's software licence governs that project's own code. The integration calls the published datasets and APIs directly.

## GitHub repository inventory

On 29 November 2026, GitHub reported 10,764 public, non-archived repositories for `"lead generation" in:name,description,topics`. Two bounded scans across nine discovery themes returned 1,504 distinct repository IDs after deduplication. Of those, 78 new names met the existing catalogue's licence and lead-research relevance checks and were added as review entries. The Desk catalogue has 40,682 entries in this release.

Repeat the [inventory script](../tools/github_repository_catalog.py) with narrower creation-date ranges and up to ten pages per search. GitHub limits each search to 1,000 retrievable results, and repository searches can overlap. [GitHub Search API](https://docs.github.com/en/rest/search/search#about-search).
