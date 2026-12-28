"""The raw layer: list and download ERCOT archive files, shared by every dataset.

Each ERCOT report is posted as a stream of files ("documents"). The API's archive endpoint lists
them with a docId and a postDatetime (when ERCOT published the file). We store each document
exactly as downloaded, one zip per docId, and record its listing entry in a manifest:

    data/raw/<emil-id>/<YYYY-MM of posting>/<docId>.zip
    data/raw/<emil-id>/manifest.jsonl          one JSON line per downloaded document

Syncing is idempotent: documents already in the manifest are never downloaded again, so an
interrupted backfill can simply be re-run. The cleaned tables are rebuilt from these files and
never require re-downloading.

API details (verified 2026-12-04, see RESEARCH.md §0):
  * GET  /archive/{emil}?postDatetimeFrom=&postDatetimeTo=&page=&size=   (size <= 1000)
  * POST /archive/{emil}/download  {"docIds": [...]}  -> zip of per-document zips
  * postDatetime and the filter parameters are LOCAL Central time, with no UTC offset.
"""

import io
import json
import os
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from .timeutil import CPT, UTC

# Where all data is saved: the "data" folder next to the code (battery-bidder/data), whatever
# directory you run from. Set BATTERY_DATA_DIR to keep it elsewhere, e.g. an external drive.
REPO_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("BATTERY_DATA_DIR") or REPO_DIR / "data").expanduser()
# The dataset starts at RTC+B go-live (2025-12-05). Set BATTERY_START_DATE (YYYY-MM-DD) for a longer
# history, e.g. for training forecast models, preferably together with its own BATTERY_DATA_DIR
# (see README, "Longer history"): prices before go-live were formed differently.
START_DATE = date.fromisoformat(os.environ.get("BATTERY_START_DATE") or "2025-12-05")
PAGE_SIZE = 1000
LOCAL_FMT = "%Y-%m-%dT%H:%M:%S"


# ---------------------------------------------------------------------- publication time
def published_at_utc(post_datetime, friendly_name=""):
    """Convert an archive postDatetime (local CPT, no offset) to an exact UTC timestamp.

    On the fall-back day the hour 01:00-02:00 happens twice, so a postDatetime like
    "2026-11-01T01:17:02" is ambiguous. ERCOT names the files posted during the second
    (standard-time) occurrence with an "_xhr" suffix, e.g. SPPHLZNP6905_20261101_0115_xhr,
    so the suffix picks the occurrence. (Verified on the 2026-11-01 NP6-905-CD files.)
    """
    local = datetime.fromisoformat(post_datetime[:19])
    fold = 1 if "_xhr" in friendly_name.lower() else 0
    return local.replace(tzinfo=CPT, fold=fold).astimezone(UTC)


# ---------------------------------------------------------------------- listing
def list_archive(client, emil_id, post_from, post_to):
    """All archive entries posted between two local datetimes (inclusive), oldest first."""
    params = {"postDatetimeFrom": post_from.strftime(LOCAL_FMT),
              "postDatetimeTo": post_to.strftime(LOCAL_FMT), "size": PAGE_SIZE}
    entries, page = [], 1
    while True:
        j = client.get_json(f"/archive/{emil_id.lower()}", {**params, "page": page})
        entries += j.get("archives", [])
        if page >= j["_meta"].get("totalPages", 1):
            break
        page += 1
    return sorted(entries, key=lambda e: (e["postDatetime"], e["docId"]))


def month_chunks(start, end):
    """Split [start, end] into calendar-month pieces, to keep each listing small."""
    chunks, cur = [], start
    while cur <= end:
        nxt = datetime(cur.year + cur.month // 12, cur.month % 12 + 1, 1)
        chunks.append((cur, min(end, nxt - timedelta(seconds=1))))
        cur = nxt
    return chunks


# ---------------------------------------------------------------------- the store
class RawStore:
    """Downloaded documents of one report, plus the manifest describing them."""

    def __init__(self, emil_id, data_dir=None):
        self.emil_id = emil_id.upper()
        self.dir = Path(data_dir or DATA_DIR) / "raw" / emil_id.lower()
        self.manifest_path = self.dir / "manifest.jsonl"

    def manifest(self):
        """Manifest entries keyed by docId (the last line wins if one was written twice)."""
        out = {}
        if self.manifest_path.exists():
            for line in self.manifest_path.read_text().splitlines():
                if line.strip():
                    e = json.loads(line)
                    out[e["docId"]] = e
        return out

    def path(self, entry):
        return self.dir / entry["path"]

    def read_member(self, entry):
        """Text of the (single) file inside a stored document zip."""
        with zipfile.ZipFile(self.path(entry)) as z:
            return z.read(z.namelist()[0]).decode("utf-8-sig")

    def _save(self, entry, content):
        rel = f"{entry['postDatetime'][:7]}/{entry['docId']}.zip"
        target = self.dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(content)
        tmp.replace(target)                   # atomic: no half-written files
        record = {"docId": entry["docId"], "friendlyName": entry["friendlyName"],
                  "postDatetime": entry["postDatetime"],
                  "published_at_utc": published_at_utc(entry["postDatetime"], entry["friendlyName"]).isoformat(),
                  "path": rel, "downloaded_at_utc": datetime.now(UTC).isoformat(timespec="seconds")}
        with self.manifest_path.open("a") as f:
            f.write(json.dumps(record) + "\n")
        return record

    def sync(self, client, post_from, post_to, batch_size=1000, log=print):
        """Download every document posted in [post_from, post_to] that we don't have yet.
        Returns the manifest records of the newly downloaded documents."""
        self.dir.mkdir(parents=True, exist_ok=True)
        have = self.manifest()
        new = []
        for a, b in month_chunks(post_from, post_to):
            todo = [e for e in list_archive(client, self.emil_id, a, b) if e["docId"] not in have]
            log(f"{self.emil_id} {a:%Y-%m-%d}..{b:%Y-%m-%d}: {len(todo)} new documents")
            for i in range(0, len(todo), batch_size):
                batch = {e["docId"]: e for e in todo[i:i + batch_size]}
                blob = client.download_bulk(self.emil_id, list(batch))
                with zipfile.ZipFile(io.BytesIO(blob)) as outer:
                    for name in outer.namelist():
                        doc_id = int(name.split(".")[0])     # inner names start with the docId
                        if doc_id in batch:
                            new.append(self._save(batch.pop(doc_id), outer.read(name)))
                if batch:
                    log(f"  WARNING: {len(batch)} requested documents missing from the download: "
                        f"{sorted(batch)[:5]}...")
                log(f"  downloaded {len(new)} so far")
        return new

    def latest_post(self):
        """Local postDatetime of the newest stored document, or None."""
        posts = [e["postDatetime"] for e in self.manifest().values()]
        return datetime.fromisoformat(max(posts)[:19]) if posts else None


def sync_window(mode, store, now_local=None, lead_days=0):
    """The posting-time window to sync: everything since START_DATE for "backfill", or from a
    day before the newest stored document for "update" (cheap, since known docIds are skipped).
    lead_days: start the backfill earlier, for reports posted before the day they cover
    (day-ahead prices for day D are posted on day D-1)."""
    now_local = now_local or datetime.now(CPT).replace(tzinfo=None, microsecond=0)
    latest = store.latest_post()
    if mode == "backfill" or latest is None:
        return datetime.combine(START_DATE - timedelta(days=lead_days), datetime.min.time()), now_local
    if mode == "update":
        return latest - timedelta(days=1), now_local
    raise ValueError(f"unknown mode {mode!r} (use backfill or update)")
