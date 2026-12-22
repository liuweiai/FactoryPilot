from __future__ import annotations

import hashlib
from pathlib import Path
from threading import Lock


class SentenceTransformerEmbedding:
    """Optional local semantic model. Never downloads weights implicitly."""

    semantic = True

    def __init__(self, model_path: str):
        if not model_path or not Path(model_path).is_dir():
            raise ValueError("sentence_transformers requires an existing local embedding_model_path")
        self.model_path = str(Path(model_path).resolve())
        # A model identity includes the actual local files, not just its mutable
        # directory name. Different weights cannot silently reuse the old index.
        digest = hashlib.sha256()
        for artifact in sorted(Path(self.model_path).rglob("*")):
            if artifact.is_file() and not any(part.startswith(".") for part in artifact.relative_to(self.model_path).parts):
                digest.update(str(artifact.relative_to(self.model_path)).encode())
                with artifact.open("rb") as handle:
                    for block in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(block)
        self.identity = "sentence-transformers:" + digest.hexdigest()
        self._model = None
        self._lock = Lock()

    def _load(self):
        with self._lock:
            if self._model is None:
                try:
                    from sentence_transformers import SentenceTransformer
                except ImportError as exc:
                    raise RuntimeError("Install agent-service[semantic] to use local semantic embeddings") from exc
                self._model = SentenceTransformer(self.model_path, local_files_only=True, device="cpu")
        return self._model

    @property
    def dimension(self) -> int:
        model = self._load()
        read_dimension = getattr(model, "get_embedding_dimension", None) or model.get_sentence_embedding_dimension
        return int(read_dimension())

    def embed(self, text: str) -> list[float]:
        return self._load().encode(text, normalize_embeddings=True).tolist()
