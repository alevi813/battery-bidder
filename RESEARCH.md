# ERCOT market data: research findings (Step 1)

> **Update 2026-12-04: checked against the live API.** See §0 below. It settles most of the
> UNVERIFIED items in §1 and §5.

Checked 2026-12-04. Sources: ERCOT data-product (EMIL) pages, ERCOT's Public API OpenAPI spec
(github.com/ercot/api-specs), the current Nodal Protocols, and the PUCT rule index.
Items marked **UNVERIFIED** could not be confirmed from a primary source in this session.

## 0. Verified against the live API (2026-12-04)

- **Auth:** both the subscription key and the B2C **id_token** (`Authorization: Bearer`) are needed,
  and the id_token works. The earlier 401s came from supplying the key as a Claude Code *network
  secret*; with the key in the env var `ERCOT_API_SUBSCRIPTION_KEY` everything works. Use the env var.
- **Archive depth:** every product reports `archiveDuration` = 2555 days (7 years). Oldest files:
  NP6-905-CD, NP4-190-CD, NP4-732-CD, NP6-345-CD 2014-05-01; NP4-737-CD 2016-02-10; NP3-565-CD
  2017-06-29. **All reach 2025-12-05.** (Note: 7 years is a rolling window, so the archive only
  goes back that far from today.)
- **Listing:** `GET /archive/{emil}?postDatetimeFrom=...&postDatetimeTo=...&page=N&size=M`.
  Max `size` is **1000** (larger values are capped). Sorted by `postDatetime` descending. `_meta` gives
  `totalRecords` / `totalPages`. Each entry: `docId`, `friendlyName`, `postDatetime`.
- **`postDatetime` is local CPT with no offset** (e.g. `2026-12-03T22:17:01.000` was listed at
  04:28 UTC on 12-04). The filter parameters use the same local time.
- **Download:** one file with `GET /archive/{emil}?download={docId}` (a zip holding one CSV), or
  **in bulk** with `POST /archive/{emil}/download`, body `{"docIds": [...]}`, which returns a zip of
  the per-document zips, named `{docId}.cdr.{reportTypeId}....{postYYYYMMDD}.{HHMMSS}.{friendlyName}.zip`.
  Per product `downloadLimit`: 1000 docIds per request (500 for NP4-190-CD).
- **Monthly bundles** also exist (`GET /bundle/{emil}`, e.g. `SPPHLZNP6905_2026-10`), up to the
  last complete month. Not used for now: the archive bulk download is precise and covers the current month too.
- **Rate limits:** no rate-limit headers are returned. A burst at ~1 request/s got an **HTTP 403 from
  the Imperva CDN** after ~10 calls; at one request per 2.5 s there were no errors. The client now
  waits 2.5 s between calls and backs off on 403. **UNVERIFIED:** the official limit (my recollection
  is 30 requests/minute).
- **NP6-905-CD file format:** columns `DeliveryDate (MM/DD/YYYY), DeliveryHour (1-24),
  DeliveryInterval (1-4), SettlementPointName, SettlementPointType, SettlementPointPrice, DSTFlag (Y/N)`;
  ~1,155 settlement points per file. File `SPPHLZNP6905_20261203_2215` holds hour 23 interval 1
  (22:00-22:15): the name carries the interval *end*.
- **DST, verified on real files:**
  - 2026-11-01 (fall back): hour 2, intervals 1-4, appears twice. The first time with `DSTFlag=N`, the
    second with **`DSTFlag=Y` = the second (standard-time) occurrence**, as `timeutil.py` assumed.
    The repeated-hour files are named with an **`_xhr`** suffix (e.g. `..._20261101_0115_xhr`), and
    their `postDatetime` repeats the same local time, so `_xhr` is what tells the two apart when converting it to UTC.
  - 2026-03-08 (spring forward): hour 3 is skipped. The file named `_0200` (hour 2 interval 4) was
    posted at 03:02 CDT.
- November 2026 has 2,884 NP6-905-CD files (30 × 96 + 4): one file per interval, no re-postings that month.
- **Backfill of NP6-905-CD (2025-12-05 to 2026-12-03, 34,937 files, ~340 MB raw):**
  - **Late "retry" files:** an interval can arrive days later in a file named `..._retry_YYYYMMDD_HHMM_csv`
    (2026-08-27 10:30 CPT was posted on 2026-09-08). So files must be matched to delivery dates by their
    *name*, not their posting date, and `published_at` honestly shows the late posting.
  - **Never published:** 2026-01-08, 2026-06-04 and 2026-07-09, 15:30-15:45 CPT, are missing from
    both the archive and the query endpoint. All are Thursdays, as is 2026-08-27. A regular Thursday
    system window is my guess, **UNVERIFIED**. They are left missing, not filled.
  - Two intervals were posted twice (2026-05-07 17:00 and 2026-10-08 11:30 CPT); the latest is kept.
  - Prices ranged from -$251.00 (the floor, reached) to $1,170.38. Median publication lag: 2 minutes.

- **Datasets 2-5 (backfilled 2026-12-08), verified on the real files:**
  - **DA prices (NP4-190-CD):** one file per day, posted 12:32 CPT on day D-1 (latest 16:11),
    always named `DAMSPNP4190_csv` (no date: the delivery date comes from the contents). Hours as
    `"01:00"`; price with a leading space. 23 / 25 hours on the DST days, matching the query endpoint.
    **No second file for the 2026-11-19 correction** announced in Market Notice M-C111926-01:
    exactly one file per day, so ERCOT may correct a file in place (then `published_at` would be the
    original posting time). UNVERIFIED how corrections appear.
  - **Load forecast (NP3-565-CD):** `InUseFlag` is set **per target hour**, not per posting: one
    posting can mark X in use for the next 3 days and E or M further out (59 of 216 postings
    checked). Exactly one in-use model per (posting, hour) throughout. Three postings missing on
    2026-03-06. Model A3 forecast exactly 25,000 MW for Coast for one hour (2026-07-22 16:00) in 12
    consecutive postings: probably a cap in that model; it was not in use.
  - **Wind (NP4-732-CD):** five hourly postings missing, three on the same Thursday afternoons as
    the RT price gaps (2026-01-08, 06-04, 08-27) and 01-28, 08-06: probably ERCOT-side outages.
    22 postings are truncated (74-192 rows instead of 216). Actual output never published for
    2026-03-08 01:00 CST and 2026-04-03 08:00 CDT.
  - **Solar (NP4-737-CD) labels the spring-forward hour differently:** on 2026-03-08 its files list
    hours 01, **03**, 04 ... where wind and load list 01, **02**, 04 ... (23 hours either way). It
    names 01:00-02:00 CST by its wall-clock end (03:00 CDT). Relabelled to 02 when parsing. Same
    five missing postings as wind; actual output never published for 2026-04-03 08:00 CDT (as for wind).
  - **Actual load (NP6-345-CD):** posted 05:50 CPT the next day; zones sum to the total (within
    0.03 MW); 23 / 25 hours on the DST days. Load ranged 39.7-91.1 GW.

## Decisions

- **Load forecast scope (2026-12-05):** keep **all 8 models** (A3, A6, E, E1, E2, E3, M, X) with
  `InUseFlag`, and the **Coast** weather zone (Houston) plus **SystemTotal**; drop the other 7 zones.
  About 13.5 M rows / ~155 MB Parquet per year. Raw files are kept, so adding zones later is a rebuild.
  (Each model forecasts all 8 zones and the total; the in-use forecast is one of the 8 models, not a
  blend, chosen per target hour.
  What the model codes mean is not documented in the API: UNVERIFIED.)
- **Storage:** run locally; all data in `data/` inside the repo (git-ignored).

## 1. Access: recommendation

**Use the ERCOT Public API** (`https://api.ercot.com/api/public-reports`), and specifically its
**archive endpoint** (`GET /archive/{emilId}`), which lists every posted file of a report with a
`docId` and a **`postDatetime`**.

Why:
- **The website keeps only ~1 week.** Each report's "Display Duration" on ERCOT's public MIS
  download pages is 7 days (31 for DAM prices and actual load), so a backfill to 2025-12-05 can't
  come from there.
- **The MIS download pages are bot-protected.** `www.ercot.com/misapp/GetReports.do?...` returned
  an Imperva block to a scripted request. Scraping them would mean working around that, so it's not an option.
- **Archive files give `published_at` for free.** Each archive document is one posted file, so its
  `postDatetime` is exactly "when ERCOT made it available", for every dataset, including prices,
  whose rows carry no posted time.
- **Raw and cleaned layers fall out naturally.** The downloaded zip/CSV files are the raw layer;
  parsing them gives the cleaned tables, and parsing can be re-run without re-downloading.
- **Vintages come out cleanly.** One forecast file per posting is one vintage.

**Authentication** (from the spec's `securitySchemes`): a subscription key, sent as header
`Ocp-Apim-Subscription-Key` (or query `subscription-key`). You get it by registering (free, as I
understand it) at the API Explorer, `https://apiexplorer.ercot.com`.
- **UNVERIFIED:** whether an ID token from ERCOT's Azure B2C login is *also* required
  (`Authorization: Bearer ...`; my recollection is yes). The docs site `developer.ercot.com` was
  not reachable from this session.

The spec also has per-report query endpoints (e.g. `/np6-905-cd/spp_node_zone_hub?deliveryDateFrom=...&settlementPoint=HB_HOUSTON`)
returning paged JSON. They're useful for filtered pulls and spot checks, but the forecast endpoints'
only notion of "vintage" is a `postedDatetime` filter, and the price endpoints have no posting time.
Archive files are the better primary source.

**UNVERIFIED, must check with a live key before building:**
- **How far back the archive goes.** Products have an `archiveDuration` field, but the spec gives
  no value. If it doesn't reach 2025-12-05 for some report, see the fallbacks in §5.
- **Archive list and download details.** Whether `/archive/{emilId}` takes `postDatetimeFrom/To`,
  `page` and `size` (the spec lists only `emilId`), and how a document is downloaded: by `docId`
  via the `links` in each archive entry, plus possibly a bulk download.
- **Rate limits and maximum page size.** Not stated in the spec.

## 2. Reports, one per dataset

All times are **Central Prevailing Time (CPT, America/Chicago)**, **interval-ending**, with a
**DST flag** marking the repeated hour on the fall-back day (ERCOT's long-standing convention;
the exact column formats are to be confirmed on the first downloaded file).

| # | Dataset | Report (EMIL ID) | Report Type ID | API endpoint | Granularity | Posted | Notes |
|---|---|---|---|---|---|---|---|
| 1 | RT settlement point prices, HB_HOUSTON | **NP6-905-CD** Settlement Point Prices at Resource Nodes, Hubs and Load Zones | 12301 | `/np6-905-cd/spp_node_zone_hub` | 15-min (DeliveryDate, DeliveryHour 1-24, DeliveryInterval 1-4, DSTFlag) | every 15 min | Each file has all settlement points; filter to HB_HOUSTON. No posted time in rows: use the archive `postDatetime`. |
| 2 | DA settlement point prices, HB_HOUSTON | **NP4-190-CD** DAM Settlement Point Prices | 12331 | `/np4-190-cd/dam_stlmnt_pnt_prices` | hourly (DeliveryDate, HourEnding, DSTFlag) | once per DAM run (day before) | `published_at` = archive `postDatetime`. |
| 3 | Load forecast, all vintages | **NP3-565-CD** Seven-Day Load Forecast by Model and Weather Zone | 14837 | `/np3-565-cd/lf_by_model_weather_zone` | hourly target hours, today + 7 days | hourly | Has **all forecast models** plus an `inUseFlag` for the one ERCOT was using at publication; has `SystemTotal`. Filterable by `postedDatetime`. |
| 4a | Wind forecast + actual, all vintages | **NP4-732-CD** Wind Power Production - Hourly Averaged Actual and Forecasted Values | 13028 | `/np4-732-cd/wpp_hrly_avrg_actl_fcast` | hourly | hourly | Each posting: actual GEN for the past 48 h, plus forecasts (STWPF, WGRPP, COP HSL) for the following days. |
| 4b | Solar forecast + actual, all vintages | **NP4-737-CD** Solar Power Production - Hourly Averaged Actual and Forecasted Values | 13483 | `/np4-737-cd/spp_hrly_avrg_actl_fcast` | hourly | hourly | Same structure: GEN, HSL, STPPF, PVGRPP, COP HSL. |
| 5a | Actual system load | **NP6-345-CD** Actual System Load by Weather Zone | 13101 | `/np6-345-cd/act_sys_load_by_wzn` | **hourly** (OperatingDay, HourEnding, DSTFlag) | daily | Includes the ERCOT total. |
| 5b | Actual wind / solar | from **NP4-732-CD / NP4-737-CD** (GEN column) | | | hourly | hourly | The GEN value for an hour appears in ~48 postings; use the latest. 5-min actuals also exist (NP4-733-CD wind, NP4-746-CD solar) if needed later. |

Alternatives considered:
- **NP3-560-CD** "Seven-Day Load Forecast by Forecast Zone" (the classic one) is **not on the
  Public API** (channel: Public, EWS only). NP3-565-CD has the same system total, plus every model.
- **NP3-566-CD** is by Model and *Study Area*, not needed here.
- **NP6-235-CD** System-Wide Demand (15-min actual) is not on the Public API.
- **NP6-785-ER / NP4-180-ER** "Historical RTM / DAM Load Zone and Hub Prices" are yearly xlsx
  archives, posted weekly. They aren't on the API, but they're a useful **cross-check** for HB_HOUSTON
  prices if they can be downloaded.

Forecast terms:
- **STWPF / STPPF:** Short-Term Wind / PhotoVoltaic Power Forecast, ERCOT's expected output.
- **WGRPP / PVGRPP:** an 80%-probability-of-exceedance forecast, i.e. a conservative one.
- **COP HSL:** the sum of the plants' own submitted capacity (Current Operating Plan, High Sustained Limit).

## 3. RTC+B (2025-12-05) changes that matter here

- **RT prices no longer include ORDC adders.** §6.6.1 now builds the RT settlement point price from
  SCED LMPs plus the **Real-Time Reliability Deployment Price Adder** only. Ancillary services are
  co-optimized with energy in SCED and priced from **Ancillary Service Demand Curves (ASDCs)**
  (§4.4.11). Price history before 2025-12-05 isn't directly comparable, a good reason to start the
  dataset at go-live.
- **NP6-323-CD was renamed and changed:** now "Real-Time Price Adders by SCED Interval", carrying
  reliability deployment adders for energy *and each ancillary service* (EMIL updated 2026-11-16).
  It isn't on the Public API.
- **New RT ancillary-service price reports:** NP6-331-CD "Real-Time Clearing Prices for Capacity
  by 15-Minute Settlement Interval" (first run **2025-12-05**) and NP6-332-CD (per SCED interval).
  Neither is on the Public API. They'll matter later for battery AS revenue; out of scope for v1.
- **Pending:** NPRR1214 (approved) would change how the reliability deployment adder is computed
  (grey boxes in §6.6.1.x and §4.4.11). Worth watching, since it changes how RT prices are formed.
- The price-report formats and IDs (NP6-905-CD, NP4-190-CD) are unchanged, but their EMIL pages were
  updated in Feb 2026. **Check the first downloaded file's columns against the API's `fields` list.**

## 4. Price bounds

- **Floor:** real-time settlement point prices have an administrative floor of **-$251/MWh**
  (Protocols §6.6.1, §6.6.1.1). The DAM floor isn't verified here.
- **Cap:** RTSWCAP and DASWCAP equal the **HCAP**, set by PUCT rule (§4.4.11). The rule is
  **PUCT 16 TAC §25.509, Scarcity Pricing Mechanism**
  (https://www.puc.texas.gov/agency/rulesnlaws/subrules/electric/25.509/). Its text is a PDF on
  `ftp.puc.texas.gov`, which this session can't reach, so the **HCAP dollar value is UNVERIFIED**
  (my understanding: $5,000/MWh).
- **Settlement prices can sit above the cap** in principle: the SPP is the LMP *plus* the
  reliability deployment adder, and the cap applies to offers. So the validation should **flag**
  values above ~$5,000, not reject them. The cap also drops (to the LCAP) if the Peaker Net Margin
  threshold is crossed during a year, and the Emergency Pricing Program can apply ECAP (§4.4.11).

## 5. Open questions and risks

1. **Archive depth:** does the API archive reach 2025-12-05 for every report? If not, the fallbacks
   are the yearly historical price xlsx files (prices only). Forecast vintages older than the
   archive would be unrecoverable.
2. **Is a B2C ID token needed** on top of the subscription key, and for how long is it valid?
3. **Rate limits:** a full backfill is ~8,700 hourly files per forecast report and ~35,000 15-min
   price files for NP6-905-CD (each file holds all ~1,000+ settlement points). Throughput depends
   on the limit. The per-report query endpoint filtered to HB_HOUSTON may be far cheaper for
   prices. Compare once there's a key.
4. **`published_at` for prices:** the archive `postDatetime` is the right value. With the query
   endpoint instead, there is none, and a proxy would be needed (e.g. the interval end + a fixed lag).
5. **Load forecast model choice:** keep all models with the `inUseFlag`, or just the in-use one?
   Keeping all multiplies rows by the model count but costs little in Parquet.
6. **DST and time formats** (e.g. HourEnding "01:00" vs 1, "24:00", DSTFlag Y/N) need confirming on
   real files, including 2026-03-08 (spring forward: 92 intervals) and 2026-11-01 (fall back: 100).
7. **Corrections and re-postings:** ERCOT sometimes re-posts prices after a correction (e.g. Market
   Notice M-C111926-01, a DAM price correction on 2026-11-19). The pipeline should keep every posting
   and let the cleaned table choose the latest, while keeping `published_at` honest.

## 6. Weather forecasts (dataset 6, added 2026-12-28)

Why: to forecast day-ahead load better than ERCOT, a model needs weather *forecasts as they were
issued* (using the weather that actually happened would leak information ERCOT didn't have).

Free options considered:
- **Iowa Environmental Mesonet (IEM) MOS archive: chosen.** NOAA's station forecasts (MOS) for
  airports, archived run by run: GFS MOS since 2003, NBM short-range text (NBS) since Nov 2018, NBM
  extended (NBE) since Jul 2020. Public domain (NOAA data), small CSV files, no key. Checked on
  KIAH: 2017-07-01 GFS and 2019-07-01 NBS exist; times are UTC (forecast low at 12Z, high at 21Z).
- **Open-Meteo Previous Runs API:** hourly, more variables, and the forecast from 1-7 days earlier
  directly. But history may start only in Jan 2024 (sources disagree; UNVERIFIED), and the free
  tier is non-commercial only. Its Historical Forecast API is stitched from the first hours of each
  run, so it is close to observed weather: not suitable for a day-ahead model.
- **NOAA NBM grids on AWS (noaa-nbm-grib2-pds):** best quality, free, but large GRIB2 files and
  history apparently from ~2021 (UNVERIFIED). A later option.

Findings and assumptions:
- Both GFS and NBS forecast every 3 h out to 72 h; 4 runs a day. NBS run hours changed:
  00/07/12/19Z until 2020-02-25, 01/07/13/19Z until 2026-05-05, 00/06/12/18Z since (from IEM's
  archive page; matched on samples).
- **Publication time is not in the archive.** `published_at` = run time + 5 h, an assumption meant
  to be conservative. UNVERIFIED: I understand MOS bulletins come out roughly 1-4 h after the run.
  With a 10:00 CPT day-ahead cutoff (UNVERIFIED too) that means the 06Z GFS and 06/07Z NBS runs are
  usable, the 12Z/13Z runs are not.
- Stations (12): two per large ERCOT weather zone, one per small zone; the airport-to-zone mapping
  is my own, not ERCOT's official station list.
- IEM sometimes resets a connection, and answers HTTP 429 ("too many requests") at about one
  request per second; the module waits 3 s between requests and backs off on 429.
- **Backfill 2025-12-01 to 2026-12-28 (834k rows):** no duplicates, all values plausible, all runs
  reach 48 h ahead, 4/4 spot checks match IEM's JSON API. Missing runs, the same at every station
  (so source outages): GFS 2026-09-20 00Z; NBS 6 runs, including 2026-02-22 07Z and 2026-11-03
  12Z/18Z. From 2026-05-01 to 05-05 IEM holds NBS runs on *both* schedules (old 01/07/13/19Z and new
  00/06/12/18Z, plus 08-11Z on 05-05): extra runs, not duplicates.
- Not included (yet): NBE (12-hourly, longer range), LAMP (hourly but short range), observations.

## Network hosts the pipeline will need

`api.ercot.com` (data), `apiexplorer.ercot.com` / `developer.ercot.com` (docs, key signup),
probably `ercotb2c.b2clogin.com` (token, UNVERIFIED), and `ftp.puc.texas.gov` (to verify the cap).
None are allowed in this environment yet.

Update 2026-12-28: `mesonet.agron.iastate.edu` (weather forecasts) is now allowed and used.
