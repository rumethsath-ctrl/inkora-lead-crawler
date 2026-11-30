# INKORA lead discovery

The crawler submits directly to INKORA Desk's lead intake API. The existing app upsert handles duplicate emails and websites. Provider names and source attribution are included in each lead's signals. These sources are wired into the scheduled workflow and the long-running Docker service.

| Source | Data | Access |
| --- | --- | --- |
| NYC Small Business Services | Certified businesses that publish a website | [NYC Open Data](https://data.cityofnewyork.us/d/ci93-uc8s) |
| Québec SIT | Licensed hotels that publish a website | [Données Québec](https://www.donneesquebec.ca/recherche/dataset/sit-quebec-hotels), CC BY 4.0 |
| CQC care directory | Website-bearing registered care and healthcare providers in England | [Care Quality Commission](https://www.cqc.org.uk/about-us/transparency/using-cqc-data), Open Government Licence |
| Dine Ontario | Participating Ontario restaurants with their own published websites | [Dine Ontario open data](https://open.canada.ca/data/en/dataset/3763e0f9-37ca-40c4-a455-9dffe67e4b85), Open Government Licence – Ontario |
| Indiana hospitals | Published facility websites from the 2023 Indiana snapshot | [Indiana Geographic Information Office](https://www.arcgis.com/home/item.html?id=726429746f0c4185b1ef07760e4409b9) |
| OpenStreetMap | Businesses in configured cities with public contact information | [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), ODbL |
| Wikidata | Organizations with published websites | [Wikidata structured data](https://www.wikidata.org/wiki/Wikidata:Licensing), CC0 |
| Overture Places | Bounded business listings with websites, for the five intake markets | [Overture Places](https://docs.overturemaps.org/guides/places/), attribution per source |

Worldwide research also reads the [Fáilte Ireland Activities and Attractions dataset](https://data.gov.ie/dataset/tourism-activities-and-attractions) (CC BY 4.0). It saves qualifying Irish restaurant and café listings with business websites, county and attribution in the private research store. The website finder checks the business's own pages for published contact details. Staff review is required before outreach.

GitHub Actions uses the existing `VERCEL_APP_URL` and `WEBHOOK_SECRET` repository secrets. Use the app's confirmed HTTPS URL. GitHub Actions caches SQLite source positions. The Docker service stores positions on its mounted volume. Neither state file contains leads. A failed delivery does not advance a source position. Listings need a website or a published organization inbox and must be in US, GB, AU, CA or AE to fit the current intake.

Open **Continuous INKORA discovery** in Actions and run it with `dry_run` to fetch and count eligible listings without importing. GitHub Actions enables Overture by default. Set repository variable `INKORA_OVERTURE_ENABLED` to `0` to pause it. To include Overture in the Docker service, set the same environment option to `1`. The Overture adapter defaults to a dated release and can be pointed at a newer compatible release with `INKORA_OVERTURE_RELEASE` in the worker environment. Update the release and test availability before moving to a newer schema.

These adapters deliver leads and emit counts. Email verification and any outreach remain under INKORA's existing separate jobs.

The website email finder uses [extruct](https://github.com/scrapinghub/extruct) (BSD-3-Clause) to identify published same-domain organization contact emails in Schema.org JSON-LD and Microdata on pages it already visits. Lead signals record the extraction method. Existing website parsing is the fallback.
