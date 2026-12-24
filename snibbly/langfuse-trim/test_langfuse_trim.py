import datetime

import pytest

import langfuse_trim as lt

NOW = datetime.datetime(2026, 12, 24, tzinfo=datetime.timezone.utc)


class FakeLangfuse:
    """Traces as {id: timestamp}; deletes at once, the worst case for paging."""

    def __init__(self, traces):
        self.traces = dict(traces)
        self.deletes = []

    def __call__(self, method, path, params=None, body=None):
        assert path == "/api/public/traces"
        if method == "DELETE":
            assert 0 < len(body["traceIds"]) <= lt.PAGE
            self.deletes.append(body["traceIds"])
            for i in body["traceIds"]:
                del self.traces[i]
            return {"message": "ok"}
        hits = sorted((ts, i) for i, ts in self.traces.items() if ts < params["toTimestamp"])
        start = (params["page"] - 1) * params["limit"]
        return {"data": [{"id": i} for _, i in hits[start:start + params["limit"]]],
                "meta": {"totalPages": -(-len(hits) // params["limit"])}}


def days_ago(n):
    return (NOW - datetime.timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_deletes_only_old_traces_across_pages():
    old = {f"old{i}": days_ago(31) for i in range(250)}
    new = {"new1": days_ago(29), "new2": days_ago(0)}
    api = FakeLangfuse({**old, **new})
    assert lt.trim(api, 30, NOW) == 250
    assert set(api.traces) == set(new)
    assert [len(d) for d in api.deletes] == [100, 100, 50]


def test_dry_run_and_empty_delete_nothing():
    api = FakeLangfuse({"old": days_ago(90)})
    assert lt.trim(api, 30, NOW, dry_run=True) == 1
    assert api.deletes == []
    assert lt.trim(FakeLangfuse({}), 30, NOW) == 0


def test_too_short_retention_is_refused():
    api = FakeLangfuse({"t": days_ago(3)})
    with pytest.raises(SystemExit):
        lt.trim(api, 0, NOW)
    assert api.traces


def test_read_env(tmp_path):
    f = tmp_path / ".env"
    f.write_text('# note\nA=plain\nB="quoted=x"\n\n')
    assert lt.read_env(f) == {"A": "plain", "B": "quoted=x"}
