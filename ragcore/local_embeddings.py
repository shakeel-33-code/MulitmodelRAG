"""Optional real CPU embedding provider; lazy load, one process-local model."""
import threading

_lock = threading.RLock()
_models = {}

def embedding_response(model, payload):
    from fastembed import TextEmbedding
    texts = payload["input"]
    if not isinstance(texts, list) or not 1 <= len(texts) <= 128 or any(
        not isinstance(t, str) or len(t) > 8000 for t in texts):
        raise ValueError("invalid local embedding input")
    with _lock:
        if model not in _models:
            _models[model] = TextEmbedding(model_name=model, threads=2)
        vectors = list(_models[model].embed(texts, batch_size=32))
    return {"data":[{"index":i,"embedding":v.tolist()} for i,v in enumerate(vectors)]}
