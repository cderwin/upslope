"""Weather station observations in the private bucket.

```
observations/catalog.json                                      every network's stations and sensors (StationCatalog)
observations/status.json                                       the stations loop's health (StationsStatus)
observations/hourly/<network>/<YYYY>/<YYYY-MM-DD>.parquet       one UTC day of a network's hourly values
```

A day file holds rows of (station, sensor, time, value, flag) sorted by station, sensor and time (see
`upslope.stations.normalize.SCHEMA`). The stations loop (the only writer) merges each check's values into the days
they fall on, so today's file is rewritten every check and older days settle once upstreams stop revising them.
Observations stay in the private bucket: they're served through `/obs`, with each source's attribution.
"""

from datetime import UTC, date, datetime

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from attrs import define

from upslope.clients.storage import StorageClient
from upslope.stations.normalize import SCHEMA, empty
from upslope.stations.spec import StationCatalog, StationsStatus

PREFIX = "observations"
CATALOG = f"{PREFIX}/catalog.json"
STATUS = f"{PREFIX}/status.json"
KEYS = ["station", "sensor", "time"]


def day_of(time: int) -> date:
    """The UTC day a Unix time falls on."""
    return datetime.fromtimestamp(time, UTC).date()


def to_parquet(table: pa.Table) -> bytes:
    sink = pa.BufferOutputStream()
    pq.write_table(table, sink, compression="zstd")
    return sink.getvalue().to_pybytes()


def from_parquet(data: bytes) -> pa.Table:
    return pq.read_table(pa.BufferReader(data)).cast(SCHEMA)


def merge(existing: pa.Table, new: pa.Table) -> pa.Table:
    """`existing` with `new`'s rows added, a new row replacing an existing one for the same station, sensor and
    hour; sorted by station, sensor and time."""
    if existing.num_rows:
        kept = existing.join(new.select(KEYS), keys=KEYS, join_type="left anti")
        merged = pa.concat_tables([kept.select(SCHEMA.names), new.select(SCHEMA.names)])
    else:
        merged = new
    return merged.sort_by([(key, "ascending") for key in KEYS]).combine_chunks()


def split_days(table: pa.Table) -> dict[date, pa.Table]:
    """A table's rows by the UTC day they fall on."""
    if not table.num_rows:
        return {}
    days = table["time"].to_numpy() // 86400
    return {day_of(int(day) * 86400): table.filter(pa.array(days == day)) for day in np.unique(days)}


@define
class ObservationStore:
    """Reads and writes observations, the catalog and status in the private bucket.

    Attributes:
        storage: The private bucket.
    """

    storage: StorageClient

    @staticmethod
    def day_key(network: str, day: date) -> str:
        return f"{PREFIX}/hourly/{network}/{day:%Y}/{day:%Y-%m-%d}.parquet"

    def read_day(self, network: str, day: date, if_none_match: str | None = None) -> tuple[pa.Table | None, str | None]:
        """A day's values and their ETag: (None, None) when there's no file, (None, etag) when it's unchanged."""
        stored = self.storage.get_object(self.day_key(network, day), if_none_match=if_none_match)
        if stored is None:
            return None, None
        if stored.not_modified:
            return None, stored.etag
        assert stored.body is not None
        return from_parquet(b"".join(stored.body)), stored.etag

    def merge_day(self, network: str, day: date, new: pa.Table) -> pa.Table:
        """Merge `new` (all on `day`) into the stored day; returns what's stored now."""
        existing, _ = self.read_day(network, day)
        merged = merge(existing if existing is not None else empty(), new)
        self.storage.put_bytes(self.day_key(network, day), to_parquet(merged), "application/vnd.apache.parquet")
        return merged

    def read_catalog(self, if_none_match: str | None = None) -> tuple[StationCatalog | None, str | None]:
        """The catalog and its ETag: (None, None) without one, (None, etag) when it's unchanged."""
        stored = self.storage.get_object(CATALOG, if_none_match=if_none_match)
        if stored is None:
            return None, None
        if stored.not_modified:
            return None, stored.etag
        assert stored.body is not None
        return StationCatalog.from_json(b"".join(stored.body)), stored.etag

    def write_catalog(self, catalog: StationCatalog) -> None:
        self.storage.put_bytes(CATALOG, catalog.to_json(), "application/json")

    def read_status(self) -> StationsStatus | None:
        stored = self.storage.get_bytes(STATUS)
        return None if stored is None else StationsStatus.from_json(stored.data)

    def write_status(self, status: StationsStatus) -> None:
        self.storage.put_bytes(STATUS, status.to_json(), "application/json")
