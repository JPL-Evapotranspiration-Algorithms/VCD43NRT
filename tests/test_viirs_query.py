from datetime import date, datetime, timezone
import os
import threading
import time

import pytest

from VCD43NRT import VIIRS_query
from VCD43NRT._v1_7_0_hardening import cmr_concurrency_slot
from VCD43NRT.exceptions import CMRServerUnreachable


@pytest.mark.parametrize("value", [date(2026, 10, 1), "2026-10-01T14:30:00Z"])
def test_query_date_boundaries(value):
    assert VIIRS_query.earliest_datetime(value) == datetime(2026, 10, 1, tzinfo=timezone.utc)
    assert VIIRS_query.latest_datetime(value) == datetime(2026, 10, 1, 23, 59, 59, tzinfo=timezone.utc)


class FakeQuery:
    def __init__(self, granules=None, error=None, fail_attempts: int = 0, delay: float = 0.0):
        self.calls = []
        self.granules = granules
        self.error = error
        self.fail_attempts = fail_attempts
        self.delay = delay
        self.get_calls = 0

    def __getattr__(self, name):
        def record(*args):
            self.calls.append((name, args))
            return self
        return record

    def get(self):
        self.get_calls += 1
        if self.delay > 0.0:
            time.sleep(self.delay)
        if self.error is not None and (self.fail_attempts == 0 or self.get_calls <= self.fail_attempts):
            raise self.error
        return self.granules


def granule(timestamp, name):
    return {
        "umm": {"TemporalExtent": {"RangeDateTime": {"BeginningDateTime": timestamp}}},
        "meta": {"native-id": name},
    }


@pytest.mark.parametrize(
    ("mission", "env", "override", "expected"),
    [
        ("SNPP", "VCD43NRT_VNP09GA_CONCEPT_ID", "test-id", ("concept_id", ("test-id",))),
        ("JPSS2", "VCD43NRT_VJ209GA_CONCEPT_ID", None, ("concept_id", ("C2817354878-LPCLOUD",))),
    ],
)
def test_query_filters_and_sorts_granules(monkeypatch, tmp_path, mission, env, override, expected):
    if override is None:
        monkeypatch.delenv(env, raising=False)
    else:
        monkeypatch.setenv(env, override)
    earlier = granule("2026-10-01T00:00:00Z", "earlier")
    later = granule("2026-10-02T00:00:00Z", "later")
    query = FakeQuery([later, earlier])
    monkeypatch.setattr(VIIRS_query.earthaccess, "granule_query", lambda: query)

    result = VIIRS_query.VIIRS_CMR_query(
        "2026-10-01",
        "2026-10-02",
        mission,
        tile="h08v05",
        cache_dir=tmp_path,
    )

    assert result == [earlier, later]
    assert expected in query.calls
    assert ("readable_granule_name", ("*.h08v05.*",)) in query.calls
    assert query.calls[0] == (
        "temporal",
        (datetime(2026, 10, 1, tzinfo=timezone.utc), datetime(2026, 10, 2, 23, 59, 59, tzinfo=timezone.utc)),
    )


def test_query_retries_transient_cmr_errors_and_succeeds(monkeypatch, tmp_path):
    sleeps = []
    monkeypatch.setattr(VIIRS_query.time, "sleep", lambda s: sleeps.append(s))
    expected_granules = [granule("2026-10-01T00:00:00Z", "ok")]
    query = FakeQuery(
        granules=expected_granules,
        error=RuntimeError('{"errors":["An Internal Error has occurred."]}'),
        fail_attempts=2,
    )
    monkeypatch.setattr(VIIRS_query.earthaccess, "granule_query", lambda: query)

    result = VIIRS_query.VIIRS_CMR_query(
        "2026-10-01",
        "2026-10-02",
        "SNPP",
        retries=3,
        backoff_seconds=1.0,
        cache_dir=tmp_path,
    )

    assert result == expected_granules
    assert query.get_calls == 3
    assert len(sleeps) == 2


def test_query_reports_cmr_failure_after_exhausting_retries(monkeypatch, tmp_path):
    sleeps = []
    monkeypatch.setattr(VIIRS_query.time, "sleep", lambda s: sleeps.append(s))
    query = FakeQuery(error=RuntimeError("network failed"))
    monkeypatch.setattr(VIIRS_query.earthaccess, "granule_query", lambda: query)

    with pytest.raises(CMRServerUnreachable, match="network failed"):
        VIIRS_query.VIIRS_CMR_query(
            "2026-10-01",
            "2026-10-02",
            "SNPP",
            retries=3,
            backoff_seconds=1.0,
            cache_dir=tmp_path,
        )

    assert query.get_calls == 3
    assert len(sleeps) == 2


def test_query_disk_cache_hits_and_ttl_expiration(monkeypatch, tmp_path):
    expected_granules = [granule("2026-10-01T00:00:00Z", "cached")]
    query = FakeQuery(granules=expected_granules)
    monkeypatch.setattr(VIIRS_query.earthaccess, "granule_query", lambda: query)

    now = [1_700_000_000.0]
    monkeypatch.setattr(VIIRS_query.time, "time", lambda: now[0])

    first = VIIRS_query.VIIRS_CMR_query(
        "2026-10-01",
        "2026-10-02",
        "SNPP",
        cache_dir=tmp_path,
        cache_ttl_seconds=60.0,
    )
    second = VIIRS_query.VIIRS_CMR_query(
        "2026-10-01",
        "2026-10-02",
        "SNPP",
        cache_dir=tmp_path,
        cache_ttl_seconds=60.0,
    )
    assert first == expected_granules
    assert second == expected_granules
    assert query.get_calls == 1

    now[0] += 61.0
    third = VIIRS_query.VIIRS_CMR_query(
        "2026-10-01",
        "2026-10-02",
        "SNPP",
        cache_dir=tmp_path,
        cache_ttl_seconds=60.0,
    )
    assert third == expected_granules
    assert query.get_calls == 2


def test_query_concurrent_cache_deduplication(monkeypatch, tmp_path):
    expected_granules = [granule("2026-10-01T00:00:00Z", "shared")]
    query = FakeQuery(granules=expected_granules, delay=0.05)
    monkeypatch.setattr(VIIRS_query.earthaccess, "granule_query", lambda: query)

    results = []
    errors = []
    lock = threading.Lock()

    def worker():
        try:
            res = VIIRS_query.VIIRS_CMR_query(
                "2026-10-01",
                "2026-10-02",
                "SNPP",
                cache_dir=tmp_path,
                cache_ttl_seconds=600.0,
            )
            with lock:
                results.append(res)
        except Exception as exc:
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert len(results) == 4
    assert all(res == expected_granules for res in results)
    assert query.get_calls == 1


def test_resolve_concurrency_quota_default_env_and_invalid(monkeypatch):
    monkeypatch.delenv(VIIRS_query.CONCURRENCY_QUOTA_ENV, raising=False)
    assert VIIRS_query._resolve_concurrency_quota(None) is None
    assert VIIRS_query._resolve_concurrency_quota(4) == 4

    monkeypatch.setenv(VIIRS_query.CONCURRENCY_QUOTA_ENV, "12")
    assert VIIRS_query._resolve_concurrency_quota(None) == 12

    monkeypatch.setenv(VIIRS_query.CONCURRENCY_QUOTA_ENV, "not-an-int")
    assert VIIRS_query._resolve_concurrency_quota(None) is None


def test_cmr_concurrency_slot_enforces_quota_and_recovers_stale_lease(tmp_path):
    slots_dir = tmp_path / "slots"
    active = 0
    max_active = 0
    state_lock = threading.Lock()

    def worker():
        nonlocal active, max_active
        with cmr_concurrency_slot(slots_dir=slots_dir, quota=1, stale_seconds=60.0, poll_interval=0.01) as slot:
            assert slot is not None
            with state_lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.03)
            with state_lock:
                active -= 1

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert max_active == 1

    stale_lease = slots_dir / "slot_0.lease"
    stale_lease.write_text("99999:0\n", encoding="utf-8")
    old_time = time.time() - 3600.0
    os.utime(stale_lease, (old_time, old_time))

    with cmr_concurrency_slot(slots_dir=slots_dir, quota=1, stale_seconds=60.0, poll_interval=0.01) as slot:
        assert slot == stale_lease
        assert stale_lease.exists()
