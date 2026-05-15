"""Index the DataHub context graph into Qdrant.

    .venv\\Scripts\\python -m app.indexer

One document per dataset (description, domain, owners, tags, glossary, lineage, columns) and one per
glossary term. Re-run after changing metadata in DataHub.
"""
import uuid

from langchain_core.documents import Document

from .catalog import get_catalog
from .vectorstore import _client, rebuild, search


def build_documents() -> list[Document]:
    cat = get_catalog(refresh=True)
    docs = []
    for ds in cat.datasets.values():
        docs.append(Document(page_content=ds.to_text(), metadata={
            "id": str(uuid.uuid5(uuid.NAMESPACE_URL, ds.urn)), "kind": "dataset", "key": ds.key,
            "urn": ds.urn, "source": ds.source, "domain": ds.domain, "tags": ds.tags,
            "pii_columns": [c for c, t in ds.tagged_columns.items() if "PII" in t],
            "confidential_columns": [c for c, t in ds.tagged_columns.items() if "Confidential" in t]}))
    for term, definition in cat.glossary.items():
        docs.append(Document(page_content=f"Glossary term '{term}': {definition}", metadata={
            "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"term:{term}")), "kind": "glossary", "key": term}))
    return docs


def main():
    docs = build_documents()
    n = rebuild(docs)
    print(f"Indexed {n} documents into Qdrant "
          f"({sum(d.metadata['kind'] == 'dataset' for d in docs)} datasets, "
          f"{sum(d.metadata['kind'] == 'glossary' for d in docs)} glossary terms).")
    for q in ["customer email address", "gross margin by category", "abandoned carts", "who owns payments"]:
        print(f"  '{q}' -> {[d.metadata['key'] for d in search(q, k=3)]}")
    _client().close()


if __name__ == "__main__":
    main()
