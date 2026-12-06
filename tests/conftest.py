"""Test hygiene: raw recorders opened by a test (LiveRunner builds one) are closed at the end of that test.
Without this, a gzip file left open is finalized by the garbage collector at a random later moment - possibly
after its underlying file object - and Python prints 'Exception ignored ... write to closed file' under whatever
test happens to be running then."""
import pytest

from data_agent import rawstore


@pytest.fixture(autouse=True)
def _close_raw_recorders(monkeypatch):
    opened = []
    orig = rawstore.RawRecorder.__init__

    def init(self, *a, **k):
        orig(self, *a, **k)
        opened.append(self)
    monkeypatch.setattr(rawstore.RawRecorder, "__init__", init)
    yield
    for r in opened:
        try:
            r.close()
        except Exception:                      # noqa: BLE001 - cleanup only
            pass
