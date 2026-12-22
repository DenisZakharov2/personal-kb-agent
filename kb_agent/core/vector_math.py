"""Векторная математика: сериализация/десериализация и расчёт сходства (Трек B3).

Предоставляет:
- :func:`pack_vector` — сериализация нормализованного вектора в BLOB (float32).
- :func:`unpack_vector` — обратная десериализация.
- :func:`cosine_scores_matrix` — быстрое вычисление косинусного сходства
  wielu векторов против одного запроса (numpy если доступен, иначе
  ``array("f")`` из стандартной библиотеки).

Векторы L2-нормализуются при упаковке, поэтому косинусное сходство сводится к
скалярному произведению (dot product).
"""

from __future__ import annotations

from array import array
from typing import Sequence

try:
    import numpy as np

    _HAS_NUMPY = True
except ImportError:  # pragma: no cover - depends on environment
    _HAS_NUMPY = False


def pack_vector(vec: Sequence[float]) -> bytes:
    """Сериализует нормализованный вектор в BLOB (float32, L2-нормализованный).

    После нормализации косинусное сходство между векторами a и b равно
    скалярному произведению ``dot(a, b)``.
    """
    import math as _math

    norm = _math.sqrt(sum(float(x) * float(x) for x in vec))
    if norm == 0.0:
        norm = 1.0
    normalized = [float(x) / norm for x in vec]
    return array("f", normalized).tobytes()


def unpack_vector(buf: bytes) -> list[float]:
    """Десериализует BLOB (float32) обратно в список float."""
    return list(array("f", buf))


def cosine_scores_matrix(
    vectors: list[bytes], query_vec: Sequence[float], dim: int
) -> list[float]:
    """Возвращает косинусное сходство каждого вектора из ``vectors`` с ``query_vec``.

    Векторы в ``vectors`` уже L2-нормализованы (упакованы через ``pack_vector``),
    поэтому сходство = скалярное произведение.

    Если установлен ``numpy`` — используется векторизованный BLAS dot product
    (быстро на 10к+ векторах). Иначе — fallback на ``array("f")``.
    """
    import math as _math

    q_norm = _math.sqrt(sum(float(x) * float(x) for x in query_vec))
    if q_norm == 0.0:
        q_norm = 1.0
    q = [float(x) / q_norm for x in query_vec]

    if not vectors:
        return []

    if _HAS_NUMPY:
        import numpy as np

        mat = np.frombuffer(b"".join(vectors), dtype=np.float32).reshape(
            len(vectors), dim
        )
        q_arr = np.array(q, dtype=np.float32)
        scores = mat @ q_arr
        return [float(s) for s in scores]

    # Fallback без numpy
    scores: list[float] = []
    for buf in vectors:
        v = array("f", buf)
        dot = _math.fsum(float(a) * float(b) for a, b in zip(v, q))
        scores.append(dot)
    return scores
