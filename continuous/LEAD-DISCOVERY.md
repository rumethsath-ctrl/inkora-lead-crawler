# INKORA lead discovery

The crawler submits directly to INKORA Desk's lead intake API. The existing app upsert handles duplicate emails and websites. Provider names and source attribution are included in each lead's signals. These sources are wired into the scheduled workflow and the long-running Docker service.

| Source | Data | Access |
| --- | --- | --- |
| NYC Small Business Services | Certified businesses that publish a website | [NYC Open Data](https://data.cityofnewyork.us/d/ci93-uc8s) |
| Québec SIT | Licensed hotels that publish a website | [Données Québec](https://www.donneesquebec.ca/recherche/dataset/sit-quebec-hotels), CC BY 4.0 |
| OpenStreetMap | Businesses in configured cities with public contact information | [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), ODbL |
| Wikidata | Organizations with published websites | [Wikidata structured data](https://www.wikidata.org/wiki/Wikidata:Licensing), CC0 |
| Overture Places | Bounded business listings with websites, for the five intake markets | [Overture Places](https://docs.overturemaps.org/guides/places/), attribution per source |

GitHub Actions uses the existing `VERCEL_APP_URL` and `WEBHOOK_SECRET` repository secrets. Use the app's confirmed HTTPS URL. GitHub Actions caches SQLite source positions. The Docker service stores positions on its mounted volume. Neither state file contains leads. A failed delivery does not advance a source position. Listings need a website or a published organization inbox and must be in US, GB, AU, CA or AE to fit the current intake.

Open **Continuous INKORA discovery** in Actions and run it with `dry_run` to fetch and count eligible listings without importing. GitHub Actions enables Overture by default. Set repository variable `INKORA_OVERTURE_ENABLED` to `0` to pause it. To include Overture in the Docker service, set the same environment option to `1`. The Overture adapter defaults to a dated release and can be pointed at a newer compatible release with `INKORA_OVERTURE_RELEASE` in the worker environment. Update the release and test availability before moving to a newer schema.

These adapters deliver leads and emit counts. Email verification and any outreach remain under INKORA's existing separate jobs.
