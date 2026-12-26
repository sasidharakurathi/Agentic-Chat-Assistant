from app.config import settings
from app.rag.embedders.base import Embedder
from app.rag.embedders.local_bge import LocalBgeEmbedder
from app.rag.embedders.voyage import VoyageEmbedder


def get_embedder() -> Embedder:
    """Same auto-detection shape as ``app.agent.driver.get_driver``: explicit
    opt-out (``RAG_OFFLINE=1``) or a missing key both fall back to the free
    local model, so RAG never silently requires a paid key to function."""
    if settings.rag_offline or not settings.voyage_api_key:
        return LocalBgeEmbedder()
    return VoyageEmbedder()


def model_name(embedder: Embedder) -> str:
    """The model behind an embedder, as each chunk records it
    (`chunk_metadata["embedding_model"]`)."""
    return str(getattr(embedder, "model", None) or embedder.name)


def current_model() -> str:
    """What this server embeds with now. The choice is the server's, not an
    assistant's: offline mode or a missing Voyage key means the local model.
    Vectors from another model share the dimension, so they compare without
    an error and mean nothing: search leaves them out (`retrieve`), and the
    Sources list says to reindex them."""
    return model_name(get_embedder())


__all__ = [
    "Embedder",
    "LocalBgeEmbedder",
    "VoyageEmbedder",
    "current_model",
    "get_embedder",
    "model_name",
]
