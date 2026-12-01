# Country-specific business lead sources

The Worldwide Lead Research workflow reads these public sources and imports eligible organization listings into INKORA Desk. Most adapters require a published business website. The explicitly supported UK FSA restaurant register also retains named listings without a website as **Website needed**, using the official establishment ID; these are excluded from email discovery and outreach until contact evidence is available. Filter **Country code** to see a market. The crawler keeps a confirmed page cursor per source, retries independently, and retains the publisher and data licence with each record. The worldwide research cache contains progress only. The separate email finder retains encrypted result batches for recovery when saving fails. The established Continuous INKORA discovery schedule calls Worldwide Lead Research twice an hour.

## Worldwide sources

| Source | Coverage | Technology and terms |
| --- | --- | --- |
| Overture Maps Places | 2,763 city search areas across 246 country and territory codes. The expanded queue includes 2,217 additional city areas and has its own progress cursor. | [DuckDB](https://github.com/duckdb/duckdb) reads [Overture Places](https://docs.overturemaps.org/guides/places/) by indexed region. Search areas were derived from [Natural Earth public-domain places](https://www.naturalearthdata.com/about/terms-of-use/) and [GeoNames city data](https://www.geonames.org/export/) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). INKORA converts published coordinates into search rectangles. |
| Wikidata | Rotates all 249 assigned ISO country and territory codes for hospitals, hotels, restaurants and cafés with an official website statement. | [QLever](https://github.com/ad-freiburg/qlever) powers the [Wikimedia Wikidata Query Service](https://www.wikidata.org/wiki/Wikidata:SPARQL_query_service/API). [CC0 structured data](https://www.wikidata.org/wiki/Wikidata:Data_access). |
| Research Organization Registry | Rotates 249 country and territory codes for healthcare, education and research companies with a website. Results depend on ROR records and its paginated API. | [ROR API project](https://github.com/ror-community/ror-api) · [CC0 registry data](https://ror.org/about/) · [API pagination](https://ror.readme.io/docs/api-paging). |

Each source returns what its published dataset contains. Some remote territories have no suitable city area or business listings. The search queues track geographic reach and do not represent a count of businesses.

## Sector coverage

Use the [UN ISIC Rev. 5 sections](https://unstats.un.org/unsd/classifications/Econ/isic) as a coverage checklist. The examples below are INKORA sales segments. A place category can help find a business, while a declared activity code or a business website gives better evidence of what the organization does.

| ISIC section | Businesses and organizations to research | Discovery coverage |
| --- | --- | --- |
| A | Farms, fisheries, forestry and agricultural services | Business and licensing registers are the main source for production sites. |
| B | Mining, quarrying and extraction contractors | Business, permit and licence registers are the main source. |
| C | Manufacturers, fabricators, workshops and industrial equipment companies | Use industry-coded registers. Maps can find offices and workshops with public listings. |
| D | Electricity, gas and district-energy companies | Use utility licences and organization websites. |
| E | Water, waste collection, recycling and remediation companies | Use service-provider and environmental registers for completeness. |
| F | Builders, HVAC, plumbers, electricians, roofers and contractors | Core map categories, wider map categories and the French ADEME RGE register. |
| G | Retailers, wholesalers, showrooms and vehicle dealers | Wider shopping categories, dedicated automotive categories and trade registers. |
| H | Couriers, freight companies, movers, warehousing and transport operators | Wider transport categories, dedicated couriers and operator registers. |
| I | Hotels, short-stay accommodation, restaurants, cafés and takeaways | Dedicated maps and national or regional food and lodging registers. |
| J | Publishers, newsrooms, broadcasters and production studios | Wider business categories and media directories where reuse terms allow research. |
| K | Software, IT support, telecoms and computing services | Wider business categories and company registers. Online-only companies often lack a map listing. |
| L | Banks, lenders, insurance brokers and financial advisers | Dedicated insurance and adviser categories. Regulated firms can also be researched through the relevant registers. |
| M | Real estate agencies, property managers and building leasing | Dedicated real estate and property management categories. |
| N | Law firms, accountants, consultants, architects, veterinary clinics and laboratories | Dedicated professional categories and applicable professional directories. Check each directory's reuse terms. |
| O | Staffing firms, cleaning services, security, rentals and travel agencies | Dedicated services and travel categories plus wider business categories. |
| P | Public agencies and municipal services | Public directories and procurement for institutional research. |
| Q | Schools, colleges, training providers and tutoring | Education map categories and country education directories. |
| R | Dental and medical clinics, hospitals, care homes and social services | Dedicated healthcare categories and public health directories. |
| S | Gyms, sports clubs, event venues, museums and entertainment venues | Dedicated facilities and wider recreation and entertainment categories. |
| T | Salons, med spas, wellness providers, funeral services and repair businesses | Dedicated beauty, wellness, funeral and repair categories plus wider service categories. |
| U | Household activities | Private households are outside the business lead queue. Independently registered home-service businesses fall under their service activity. |
| V | International organizations and diplomatic bodies | Official institution directories for institutional research. |

**Sales priority.** Start with organizations that take bookings, serve after-hours callers, or route high volumes of calls. This includes clinics, dental practices, med spas, vets, trades, property managers, law firms, hotels, restaurants and automotive services. Research each company's published contact, region and service before outreach.

**Free worldwide tool.** [Overture Maps Places](https://docs.overturemaps.org/guides/places/) supplies public place listings through its dated open dataset. [DuckDB](https://duckdb.org/docs/stable/guides/network_cloud_storage/amazon_s3.html) reads the indexed tiles without a paid lead-data key. The broader commercial search supplements the priority search across configured city footprints. Leads still need a valid business website, licence evidence and a research review. Business-register coverage varies by jurisdiction. An area in the queue provides a search target and can return zero eligible rows.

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
| `FR` and French overseas territories | ADEME RGE businesses with current heating, heat-pump, ventilation or geothermal qualifications and a published company website. Keeps the qualification dates and SIRET as source evidence. | [Data Fair](https://github.com/data-fair/data-fair), called through the official public API | [ADEME RGE register](https://www.data.gouv.fr/datasets/liste-des-entreprises-rge) · [API and quota](https://www.data.gouv.fr/dataservices/api-professionnels-rge) · [Etalab Open Licence 2.0](https://www.data.gouv.fr/pages/legal/licences/etalab-2-0) |
| `US` | New York health facilities with a published organization website, including clinics, home care and assisted living. Pages advance by facility ID and retain the publisher and source record. | [Socrata SODA public API](https://dev.socrata.com/docs/endpoints.html) | [Health Facilities Information System](https://health.data.ny.gov/Health/Health-Facility-General-Information/vn5v-hh5r) · [OPEN-NY Terms of Use](https://data.ny.gov/dataset/OPEN-NY-Terms-Of-Use/77gx-ii52) · [NYSDOH data use policy](https://www.health.ny.gov/about/data_use.htm) |
| `PT` | Hotels and other registered tourist accommodation in mainland Portugal with a published business website. The adapter retains the RNET registration number, municipality, district and establishment type. | [ArcGIS REST query](https://developers.arcgis.com/rest/services-reference/enterprise/query-map-service-layer/) | [Turismo de Portugal RNET dataset](https://dados.gov.pt/en/datasets/empreendimentos-turisticos-existentes-6) · [Layer fields](https://geo.turismodeportugal.pt/server/rest/services/TDP/OpenData_ETExistentes/MapServer/layers) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| `NO` | Norwegian limited companies in dental care, medical services, hotels, legal services, HVAC, real estate and beauty | [Official Brønnøysund OpenAPI project](https://github.com/brreg/openAPI/blob/master/specs/enhetsregisteret.yml) | [Business register API](https://data.brreg.no/enhetsregisteret/api/dokumentasjon/en/index.html) · [NLOD 2.0](https://data.norge.no/nlod/no/) |
| `ES` | Active hotel and accommodation registrations in Valencia, from the published March 2026 tourism register snapshot | [Datos.gob.es Catalog client](https://github.com/datania/datosgobes-catalog) | [Generalitat Valenciana official directory](https://datos.gob.es/es/catalogo/a10002983-datos-de-turismo-sobre-hoteles-en-la-comunidad-valenciana) · [CC BY](https://opendefinition.org/licenses/cc-by/) |
| `SG` | Childcare and early-education centres with a published business website from the Early Childhood Development Agency directory | [data.gov.sg API](https://guide.data.gov.sg/developer-guide/api-overview) · [Open-source data.gov.sg client reference](https://github.com/aniruddha-adhikary/gahmen-mcp) | [Listing of Centres](https://data.gov.sg/datasets/d_696c994c50745b079b3684f0e90ffc53/view) · [Singapore Open Data Licence](https://developers.data.gov.sg/open-data-licence) |
| `FI` | Active Finnish limited companies with a registered website, across dental, legal, clinics, HVAC, hospitality, food and beauty sectors | [PRH OpenAPI](https://avoindata.prh.fi/en/info/swagger-ui) | Finnish Patent and Registration Office (PRH) and Finnish Business Information System (YTJ) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |

INKORA selects and normalizes the published fields under each provider's data terms. Each GitHub project's software licence governs that project's own code. The integration calls the published datasets and APIs directly.

## Restaurant sources added on 1 December 2026

These are running adapter integrations, distinct from catalogue entries and manual search shortcuts. No new paid API key is required for these public feeds. Source failures retain the acknowledged cursor and retry in a later run.

| Source | What the adapter retains | Coverage and contact limits |
| --- | --- | --- |
| `taiwan-tourism-restaurants` | Taiwan Tourism's current RestaurantList JSON archive, stable restaurant IDs, source cuisine codes/status, own-business website and published phone | [Official dataset](https://data.gov.tw/dataset/7779), [Government Data Open Licence v1.0](https://data.gov.tw/license). Includes restaurants and other tourism food venues; not every entry is a sit-down restaurant. Permanently closed records and intermediary-only URLs are excluded. Website data proceeds to the existing contact finder. |
| `south-tyrol-restaurants` | LTS active restaurant/café/pizzeria records, explicit Italian location, exact source record, own-business website, qualifying tags | [Open Data Hub Content API](https://github.com/noi-techpark/opendatahub-content-api), [filtering documentation](https://docs.opendatahub.com/use-data/content-api/filtering-and-sorting/), per-record public CC0 only. Generic gastronomy/winery tags alone do not qualify. |
| `uk-fsa-food-businesses` | Official FSA establishment ID, name, address/postcode, business type and published business phone, even without a website | [FSA API catalogue](https://www.api.gov.uk/fsa/food-hygiene-ratings-scheme-fhrs/), [API](https://api.ratings.food.gov.uk/help), [OGL v3](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/). Business types 1 (Restaurant/Cafe/Canteen) and 7844 (Takeaway/sandwich shop), each with independent page progress. Local-authority email/web fields belong to the regulator and are never used as restaurant contacts. |

The FSA adapter reads at most one 100-record page of each unfinished business type per run. The other new adapters return at most 100 eligible records/page. Saved source IDs enable idempotent repeats. A changing upstream page can still reorder between runs; periodic rescans are necessary, and no source proves complete worldwide coverage.

The existing dedicated Overture restaurant queue, Wikidata restaurant discovery, Dine Ontario, France DATAtourisme, Peru MINCETUR and Ireland Fáilte integrations remain available. The legacy core OSM route retains its existing five-market intake boundary; worldwide research remains separate.

Missing-website records do not contain a guessed URL or email. The Desk shows their original record and research search links, while website/email actions remain disabled. A public listing is research evidence, not automatic campaign approval. SMTP availability, contact review, suppression and sending windows are checked by the existing outreach system.

## GitHub repository inventory

On 29 November 2026, GitHub reported 10,764 public, non-archived repositories for `"lead generation" in:name,description,topics`. Two bounded scans across nine discovery themes returned 1,504 distinct repository IDs after deduplication. Of those, 78 new names met the existing catalogue's licence and lead-research relevance checks and were added as review entries. The Desk catalogue has 40,682 entries in this release.

Repeat the [inventory script](../tools/github_repository_catalog.py) with narrower creation-date ranges and up to ten pages per search. GitHub limits each search to 1,000 retrievable results, and repository searches can overlap. [GitHub Search API](https://docs.github.com/en/rest/search/search#about-search).
