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

## Restaurant-source boundary

The restaurant queue uses only the licensed official registers listed below and Overture's attributed Places data. The UK Food Standards Agency register is the only source permitted to retain a name-and-location record without a website; it is marked `Website needed` and is never placed in the email finder queue. Its stable FHRS ID, official record URL, licence and attribution are retained as provenance. A business website may be accepted only when the source publishes that business's own URL or when a separately reviewed, provenance-bearing match is supplied; directory, social-network and search-result URLs are rejected. The crawler does not infer email addresses from business names.

Each restaurant page now writes a bounded geographic coverage event into the existing progress checkpoint: source, country, city, outcome, candidate count, acknowledged save count, retry count and time. It contains no lead, website, phone or email data. "Covered" means a source page was checked, never that every restaurant in the city or country has been found. A failure remains queued for the existing ten-minute retry.

The website email finder uses [extruct](https://github.com/scrapinghub/extruct) (BSD-3-Clause) to identify published same-domain organization contact emails in Schema.org JSON-LD and Microdata on pages it already visits. Lead signals record the extraction method. Existing website parsing is the fallback.

The finder atomically checkpoints each issued website batch before visiting pages, then replaces it with the collected results before submitting them to the Desk. It recovers that checkpoint before requesting more websites. Failed or incomplete acknowledgements retain the unconfirmed results and return a failure status; completed results leave an explicit empty checkpoint. This also protects legacy IDs that the Desk marks as claimed when issuing them.

Checkpoints contain website and contact evidence, encrypted with AES-GCM using a key derived from the existing `WEBHOOK_SECRET` and bound to the app origin. GitHub Actions restores and saves only this encrypted file through its cache, including after a failed finder run. The cache is not permanent storage. A changed secret, changed app origin, or damaged checkpoint stops recovery without deleting the file. Keep the matching configuration and encrypted state available for recovery; do not publish plaintext exports or credentials.

## Optional nonstop cloud workers

The default Docker service remains the five-market `crawler`. It reads the registry pipeline, stores positions in its existing `progress` volume, and needs `INKORA_OVERTURE_ENABLED=1` if you want that pipeline to use Overture. The `worldwide` profile adds the worldwide research collector and the public website finder. Run these services on a Linux cloud server with a durable disk and Docker Compose.

Set the existing INKORA `VERCEL_APP_URL` and `WEBHOOK_SECRET` privately on the host. Use the application's HTTPS origin. Keep the environment file off GitHub and restrict it to the cloud operator. After choosing which runtime owns the jobs, start the opt-in services from the repository directory.

```sh
docker compose -f compose.worker.yaml --profile worldwide up -d --build worldwide-crawler website-finder
docker compose -f compose.worker.yaml --profile worldwide ps
docker compose -f compose.worker.yaml --profile worldwide logs --tail 100 worldwide-crawler website-finder
```

Include `crawler` on the first line only if this host also owns the five-market registry pipeline. The worldwide collector uses four shards by default and runs them one at a time. Each shard writes an independent checkpoint in the named `inkora-worldwide-progress` volume. Keep `INKORA_WORLDWIDE_SHARDS` stable when resuming. Changing the count opens a different checkpoint directory. GitHub's cached checkpoints are separate from the Docker volume. On a fresh volume the crawler begins at the start of its source queues, and the Desk deduplicates repeat research records.

The website finder stores its lock and encrypted `pending.enc` checkpoint in the named `inkora-website-finder-state` volume mounted at `/data`. The worker passes `/data/pending.enc` explicitly; a custom `--state-dir` moves the checkpoint with that directory. Interrupted page checks recrawl their saved batch, and interrupted result saves replay the saved results before any new queue request. The Desk retains acknowledged results. Keep this volume across container replacement and restarts.

Both services start again automatically after typical Docker restarts. A failed task retries with a delay up to 10 minutes. Successful tasks are eligible again after two minutes. A worldwide shard is capped at 20 minutes and a website finder process at 14 minutes. Logs show the last finished task and its exit status. The workers collect and store research and contact evidence. Outreach remains a separate reviewed workflow.

### Hand off running jobs

Complete and acknowledge any pending website batch on its current runtime before handoff. GitHub's encrypted cache and the VM's named volume are separate stores; a fresh runtime cannot recover an unfinished checkpoint that remains only on the other runtime. Preserve the original checkpoint and matching secret if a batch still needs recovery.

Choose one production runtime per job. Set the GitHub Actions repository variable `INKORA_WORLDWIDE_RUNTIME` to `vm` before starting the VM workers. This skips the production jobs in **Worldwide lead research** and **Email finder** and stops the legacy watchdog from dispatching them. Wait until existing runs of the matching jobs finish or cancel their queued runs before starting the VM. If moving the five-market registry pipeline too, also pause **Continuous INKORA discovery**.

Check one complete worldwide shard and one website finder pass in the VM logs, then verify new acknowledged results in the Desk. To roll back, stop the VM services first and then remove the Actions variable or set it to `github`. Keep the Docker volumes if you might resume there later.
