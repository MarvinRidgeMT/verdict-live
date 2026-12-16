"""serve.py: byte-range GETs for the replay film (the browser cannot seek without them)."""

from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path

import pytest

SERVE = Path(__file__).resolve().parents[1] / "console" / "serve.py"


@pytest.fixture(scope="module")
def serve_module():
    spec = importlib.util.spec_from_file_location("verdict_console_serve", SERVE)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeHandler:
    """Only the pieces serve_range touches: headers, path lookup and the response."""

    def __init__(self, serve, path: str, requested: str) -> None:
        self.path = requested
        self._file = path
        self.headers: list[tuple[str, str]] = []
        self.status: int | None = None
        self.wfile = io.BytesIO()
        self.serve_range = serve.Handler.serve_range.__get__(self)

    def translate_path(self, path: str) -> str:
        return self._file

    def guess_type(self, path: str) -> str:
        return "video/mp4"

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, key: str, value: str) -> None:
        self.headers.append((key, value))

    def end_headers(self) -> None:
        pass


@pytest.fixture
def film(tmp_path: Path) -> Path:
    path = tmp_path / "sequence.mp4"
    path.write_bytes(bytes(range(256)) * 4)  # 1024 bytes, byte i == i % 256
    return path


def test_serves_a_middle_range(serve_module, film: Path) -> None:
    h = FakeHandler(serve_module, str(film), "/media/sequence.mp4")
    assert h.serve_range("bytes=10-19") is True
    assert h.status == 206
    assert ("Content-Range", "bytes 10-19/1024") in h.headers
    assert ("Content-Length", "10") in h.headers
    assert h.wfile.getvalue() == bytes(range(10, 20))


def test_open_ended_and_suffix_ranges(serve_module, film: Path) -> None:
    h = FakeHandler(serve_module, str(film), "/media/sequence.mp4")
    assert h.serve_range("bytes=1000-")
    assert h.wfile.getvalue() == (bytes(range(256)) * 4)[1000:]
    tail = FakeHandler(serve_module, str(film), "/media/sequence.mp4")
    assert tail.serve_range("bytes=-4")
    assert ("Content-Range", "bytes 1020-1023/1024") in tail.headers
    assert tail.wfile.getvalue() == bytes([252, 253, 254, 255])


def test_unsatisfiable_range_is_416(serve_module, film: Path) -> None:
    h = FakeHandler(serve_module, str(film), "/media/sequence.mp4")
    assert h.serve_range("bytes=5000-6000") is True
    assert h.status == 416
    assert ("Content-Range", "bytes */1024") in h.headers
    assert h.wfile.getvalue() == b""


def test_non_file_or_odd_header_falls_through(serve_module, film: Path, tmp_path: Path) -> None:
    folder = FakeHandler(serve_module, str(tmp_path), "/media/")
    assert folder.serve_range("bytes=0-1") is False
    odd = FakeHandler(serve_module, str(film), "/media/sequence.mp4")
    assert odd.serve_range("bytes=0-1,5-6") is False
    assert odd.status is None
