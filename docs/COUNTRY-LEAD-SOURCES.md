# Country-specific business lead sources

The Worldwide Lead Research workflow reads these public sources and imports eligible organization listings with published websites into INKORA Desk. Filter **Country code** to see a market. The crawler keeps a confirmed page cursor per source, retries independently, and retains the publisher and data licence with each record. The GitHub Actions cache contains progress only.

| Code | Coverage | GitHub project or tool | Official data and terms |
| --- | --- | --- | --- |
| `AU` | Australian registered charities with published websites in health, education or welfare | [CKAN DataStore](https://github.com/ckan/ckan), used through the official public API | [Australian Charities and Not-for-profits Commission, ACNC Register](https://www.acnc.gov.au/charity/about-charity-register/download-charity-register-data) · [Data catalogue](https://data.gov.au/data/dataset/acnc-register) · [CC BY 3.0 Australia](https://creativecommons.org/licenses/by/3.0/au/) |
| `TW` | Taiwanese hotels and homestays with a published business website | [GOV-TW tourism catalogue](https://github.com/GOV-TW/TBROC_GOV_TW), cross-reference for the public government dataset | [Tourism Administration lodging dataset](https://data.gov.tw/dataset/7780) · [Open Government Data License v1.0](https://data.gov.tw/license) |
| `IT` | Hotels, B&Bs, farm stays and campsites in South Tyrol, Italy | [Open Data Hub Content API](https://github.com/noi-techpark/opendatahub-content-api), used through the regional tourism API | [South Tyrol tourism accommodation](https://databrowser.opendatahub.com/dataset-overview/7c8f490d-7b54-4a88-801f-f7669f5aaed9) · [Per-record CC0 licensing](https://docs.opendatahub.com/licensing/) |

INKORA selects and normalizes the published fields under each provider's data terms. Each GitHub project's software licence governs that project's own code. The integration calls the published datasets and APIs directly.
