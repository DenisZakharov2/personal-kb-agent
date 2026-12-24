"""Обратная совместимость: модуль перенесён в ``kb_agent.utils.vector_math``."""

from __future__ import annotations

from kb_agent.utils.vector_math import cosine_scores_matrix, pack_vector, unpack_vector

__all__ = ["cosine_scores_matrix", "pack_vector", "unpack_vector"]
