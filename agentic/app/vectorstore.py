"""Qdrant (local mode: embedded, on-disk, no server) + FastEmbed embeddings.

Hybrid retrieval: dense BAAI/bge-small-en-v1.5 (semantic) + sparse BM25 (exact names such as
'gstin' or 'csat_score'), fused by Qdrant.
"""
from __future__ import annotations

from functools import lru_cache

from fastembed import TextEmbedding
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_qdrant import FastEmbedSparse, QdrantVectorStore, RetrievalMode
from qdrant_client import QdrantClient

from . import config


class FastEmbedDense(Embeddings):
    def __init__(self, model_name: str):
        self.model = TextEmbedding(model_name=model_name)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [v.tolist() for v in self.model.embed(texts)]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self.model.query_embed(text))).tolist()


@lru_cache(maxsize=1)
def _client() -> QdrantClient:
    config.QDRANT_PATH.mkdir(parents=True, exist_ok=True)
    return QdrantClient(path=str(config.QDRANT_PATH))


@lru_cache(maxsize=1)
def _dense() -> FastEmbedDense:
    return FastEmbedDense(config.EMBED_MODEL)


@lru_cache(maxsize=1)
def _sparse() -> FastEmbedSparse:
    return FastEmbedSparse(model_name="Qdrant/bm25")


def rebuild(docs: list[Document]) -> int:
    client = _client()
    if client.collection_exists(config.QDRANT_COLLECTION):
        client.delete_collection(config.QDRANT_COLLECTION)
    _create_collection(client)
    store.cache_clear()
    store().add_documents(docs, ids=[d.metadata["id"] for d in docs])
    return len(docs)


def _create_collection(client: QdrantClient):
    from qdrant_client import models
    dim = len(_dense().embed_query("dimension probe"))
    client.create_collection(
        config.QDRANT_COLLECTION,
        vectors_config={"dense": models.VectorParams(size=dim, distance=models.Distance.COSINE)},
        sparse_vectors_config={"sparse": models.SparseVectorParams(modifier=models.Modifier.IDF)},
    )


@lru_cache(maxsize=1)
def store() -> QdrantVectorStore:
    return QdrantVectorStore(client=_client(), collection_name=config.QDRANT_COLLECTION, embedding=_dense(),
                             sparse_embedding=_sparse(), retrieval_mode=RetrievalMode.HYBRID,
                             vector_name="dense", sparse_vector_name="sparse")


def search(query: str, k: int = 6) -> list[Document]:
    return store().similarity_search(query, k=k)
