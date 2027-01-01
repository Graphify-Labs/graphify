"""MinHash + band-LSH — datasketch-compatible drop-in (no scipy).

datasketch.lsh has `from scipy.integrate import quad` at module level.
scipy's array_api_compat layer then lazily loads numpy.testing, which calls
platform.machine() at import time to set test-skip decorator constants — and
that in turn spawns cmd.exe via subprocess, hanging for minutes under EDR
software in corporate Windows environments.

Covers the exact MinHash/MinHashLSH API surface used by dedup.py.
Hash family (Mersenne-prime permutations) and LSH band structure are
equivalent to datasketch so dedup quality is unchanged.
"""
from __future__ import annotations
import ctypes
import hashlib
import struct
import sys
from pathlib import Path

import numpy as np


def _load_rust_minhash():
    """Load optional zero-dependency Rust MinHash shared library if built."""
    lib_name = (
        "graphify_minhash.dll"
        if sys.platform == "win32"
        else ("libgraphify_minhash.dylib" if sys.platform == "darwin" else "libgraphify_minhash.so")
    )
    lib_path = Path(__file__).resolve().parents[1] / "rust_minhash" / "target" / "release" / lib_name
    if not lib_path.is_file():
        return None
    try:
        lib = ctypes.CDLL(str(lib_path))
        lib.optimal_lsh_params.argtypes = [
            ctypes.c_double,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.optimal_lsh_params.restype = ctypes.c_int32
        lib.minhash_batch_u64.argtypes = [
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_size_t),
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_uint64),
            ctypes.POINTER(ctypes.c_uint64),
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_uint64),
        ]
        lib.minhash_batch_u64.restype = ctypes.c_int32
        return lib
    except OSError:
        return None


_RUST_LIB = _load_rust_minhash()
USING_RUST_MINHASH: bool = _RUST_LIB is not None


_MP = np.uint64((1 << 61) - 1)  # Mersenne prime for the hash family
_MH = np.uint64(0xFFFF_FFFF)    # mask to 32-bit values

# One (a, b) coefficient array per num_perm, shared across all instances.
_MH_COEFFS: dict[int, tuple[np.ndarray, np.ndarray]] = {}


def _mh_coeffs(num_perm: int) -> tuple[np.ndarray, np.ndarray]:
    if num_perm not in _MH_COEFFS:
        rng = np.random.RandomState(1)
        a = rng.randint(1, int(_MP), num_perm, dtype=np.uint64)
        b = rng.randint(0, int(_MP), num_perm, dtype=np.uint64)
        _MH_COEFFS[num_perm] = (a, b)
    return _MH_COEFFS[num_perm]


class MinHash:
    """MinHash sketch — same API as datasketch.MinHash for the subset used here."""

    __slots__ = ("num_perm", "hashvalues", "_a", "_b")

    def __init__(self, num_perm: int = 128) -> None:
        self.num_perm = num_perm
        self.hashvalues = np.full(num_perm, int(_MH), dtype=np.uint64)
        self._a, self._b = _mh_coeffs(num_perm)

    def update(self, v: bytes) -> None:
        hv = np.uint64(struct.unpack("<I", hashlib.sha1(v).digest()[:4])[0])
        phv = np.bitwise_and((self._a * hv + self._b) % _MP, _MH)
        self.hashvalues = np.minimum(self.hashvalues, phv)


def _lsh_integrate(f, lo: float, hi: float, n: int = 128) -> float:
    """Numerical integration — replaces scipy.integrate.quad for LSH param search."""
    h = (hi - lo) / n
    return h * sum(f(lo + i * h) for i in range(n))


_LSH_PARAMS_CACHE: dict[tuple[float, int], tuple[int, int]] = {}


def _optimal_lsh_params_py(threshold: float, num_perm: int) -> tuple[int, int]:
    """Pure-Python fallback for LSH band/row parameter search."""
    best_err, best = float("inf"), (1, 1)
    for b in range(1, num_perm + 1):
        for r in range(1, num_perm // b + 1):
            fp = _lsh_integrate(
                lambda s, _b=float(b), _r=float(r): 1 - (1 - s ** _r) ** _b,
                0.0, threshold,
            )
            fn = _lsh_integrate(
                lambda s, _b=float(b), _r=float(r): 1 - (1 - (1 - s ** _r) ** _b),
                threshold, 1.0,
            )
            err = 0.5 * fp + 0.5 * fn
            if err < best_err:
                best_err, best = err, (b, r)
    return best


def _optimal_lsh_params(threshold: float, num_perm: int) -> tuple[int, int]:
    """Find (bands, rows) that minimise weighted FP+FN error, without scipy."""
    key = (threshold, num_perm)
    if key in _LSH_PARAMS_CACHE:
        return _LSH_PARAMS_CACHE[key]
    if _RUST_LIB is not None:
        out_b = ctypes.c_uint32()
        out_r = ctypes.c_uint32()
        if _RUST_LIB.optimal_lsh_params(float(threshold), int(num_perm), ctypes.byref(out_b), ctypes.byref(out_r)) == 0:
            best = (int(out_b.value), int(out_r.value))
            _LSH_PARAMS_CACHE[key] = best
            return best
    best = _optimal_lsh_params_py(threshold, num_perm)
    _LSH_PARAMS_CACHE[key] = best
    return best


def make_minhashes_batch(texts: list[str], num_perm: int = 128) -> list[MinHash]:
    """Compute MinHash sketches for a batch of texts (strips spaces, 3-char shingles)."""
    if not texts:
        return []
    a, b = _mh_coeffs(num_perm)
    if _RUST_LIB is not None:
        encoded = [t.encode("utf-8") for t in texts]
        data = b"".join(encoded)
        offsets = (ctypes.c_size_t * (len(encoded) + 1))()
        pos = 0
        offsets[0] = 0
        for i, chunk in enumerate(encoded):
            pos += len(chunk)
            offsets[i + 1] = pos
        out = np.empty((len(encoded), num_perm), dtype=np.uint64)
        rc = _RUST_LIB.minhash_batch_u64(
            data if data else b"",
            offsets,
            len(encoded),
            a.ctypes.data_as(ctypes.POINTER(ctypes.c_uint64)),
            b.ctypes.data_as(ctypes.POINTER(ctypes.c_uint64)),
            num_perm,
            out.ctypes.data_as(ctypes.POINTER(ctypes.c_uint64)),
        )
        if rc == 0:
            sketches: list[MinHash] = []
            for i in range(len(encoded)):
                m = MinHash.__new__(MinHash)
                m.num_perm = num_perm
                m.hashvalues = out[i]
                m._a = a
                m._b = b
                sketches.append(m)
            return sketches

    sketches = []
    for text in texts:
        stripped = text.replace(" ", "")
        shingles = {stripped} if len(stripped) < 3 else {stripped[i : i + 3] for i in range(len(stripped) - 2)}
        m = MinHash(num_perm=num_perm)
        for shingle in shingles:
            m.update(shingle.encode("utf-8"))
        sketches.append(m)
    return sketches


class MinHashLSH:
    """Band-hashing LSH — same API as datasketch.MinHashLSH for the subset used here."""

    def __init__(self, threshold: float = 0.5, num_perm: int = 128) -> None:
        self.b, self.r = _optimal_lsh_params(threshold, num_perm)
        self._tables: list[dict[bytes, list[str]]] = [{} for _ in range(self.b)]
        self._keys: set[str] = set()

    def insert(self, key: str, minhash: MinHash) -> None:
        if key in self._keys:
            raise ValueError(f"Key {key!r} already exists in MinHashLSH")
        self._keys.add(key)
        hv = minhash.hashvalues
        for i, table in enumerate(self._tables):
            band = hv[i * self.r : (i + 1) * self.r].tobytes()
            table.setdefault(band, []).append(key)

    def query(self, minhash: MinHash) -> list[str]:
        hv = minhash.hashvalues
        candidates: set[str] = set()
        for i, table in enumerate(self._tables):
            band = hv[i * self.r : (i + 1) * self.r].tobytes()
            candidates.update(table.get(band, []))
        return list(candidates)
