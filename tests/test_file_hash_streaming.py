import hashlib
import tracemalloc

from graphify.cache import file_hash
from graphify.paths import take_preread_bytes


def test_file_hash_streams_large_source_without_changing_digest(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"small")
    file_hash(source, tmp_path, tmp_path)
    assert take_preread_bytes(source) == b"small"

    body = b"large file body\n" * (512 * 1024)
    source.write_bytes(body)
    expected = hashlib.sha256(body + b"\x00source.bin").hexdigest()

    tracemalloc.start()
    try:
        actual = file_hash(source, tmp_path, tmp_path)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert actual == expected
    assert peak < 2 * 1024**2
    assert take_preread_bytes(source) is None
