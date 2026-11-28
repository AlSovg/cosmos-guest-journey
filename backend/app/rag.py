"""RAG: чанки по заголовкам «##» → эмбеддинги → косинус в numpy. Индекс кэшируется в .cache/index.npz."""
import hashlib
import json
import os
from pathlib import Path

import numpy as np

from .llm import EMBED_MODEL, client

ROOT = Path(__file__).resolve().parent.parent
KB_DIR = ROOT / "kb"
CACHE = ROOT / ".cache" / "index.npz"
LOCAL_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"  # fastembed, ~220 МБ, без torch

_local = None
_index = None  # (backend, chunks, vecs)


def load_chunks(kb_dir=KB_DIR):
    """Один чанк = раздел «## ...». Шапка файла до первого «##» (источники) в индекс не идёт."""
    chunks = []
    for f in sorted(kb_dir.glob("*.md")):
        title, section, lines = "", None, []
        for line in f.read_text(encoding="utf-8").splitlines() + ["## "]:
            if line.startswith("# "):
                title = line[2:].strip()
            elif line.startswith("## "):
                if section and "".join(lines).strip():
                    text = f"{title}. {section}\n" + "\n".join(lines).strip()
                    chunks.append({"source": f"{f.name}#{section}", "text": text})
                section, lines = line[3:].strip(), []
            elif section is not None:
                lines.append(line)
    return chunks


def embed(texts, backend):
    if backend == "remote":
        # ponytail: один запрос на все чанки; если провайдер ограничит размер батча — резать по 32
        vecs = [d.embedding for d in client.embeddings.create(model=EMBED_MODEL, input=texts).data]
    else:
        global _local
        if _local is None:
            from fastembed import TextEmbedding
            threads = int(os.getenv("FASTEMBED_THREADS") or 0) or None
            _local = TextEmbedding(LOCAL_MODEL, threads=threads)
        vecs = list(_local.embed(texts))
    v = np.array(vecs, dtype=np.float32)
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def build_index():
    chunks = load_chunks()
    key = hashlib.sha256(f"{EMBED_MODEL}|{client.base_url}|{json.dumps(chunks, ensure_ascii=False)}".encode()).hexdigest()
    if CACHE.exists():
        z = np.load(CACHE)
        if str(z["key"]) == key:
            return str(z["backend"]), chunks, z["vecs"]
    texts = [c["text"] for c in chunks]
    backend, vecs = "local", None
    if EMBED_MODEL:
        try:
            vecs, backend = embed(texts, "remote"), "remote"
        except Exception as e:
            print(f"[rag] эмбеддинги провайдера недоступны ({type(e).__name__}), использую fastembed")
    if vecs is None:
        vecs = embed(texts, "local")
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    np.savez(CACHE, key=key, backend=backend, vecs=vecs)
    return backend, chunks, vecs


def search(query, k=4):
    global _index
    if _index is None:
        _index = build_index()
    backend, chunks, vecs = _index
    scores = vecs @ embed([query], backend)[0]
    return [dict(chunks[i], score=float(scores[i])) for i in np.argsort(-scores)[:k]]
