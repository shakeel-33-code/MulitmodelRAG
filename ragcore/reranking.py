"""Optional local cross-encoder for bounded evidence candidate sets."""

import math
import threading


class LocalReranker:
    def __init__(self, model):
        self.model = model
        self.encoder = None
        self.lock = threading.Lock()

    def rank(self, question, hits):
        texts = [hit["text"][:2000] for hit in hits]
        with self.lock:
            if self.encoder is None:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                self.encoder = TextCrossEncoder(model_name=self.model, threads=2)
            scores = [float(score) for score in self.encoder.rerank(question, texts, batch_size=16)]
        if len(scores) != len(hits) or not all(math.isfinite(score) for score in scores):
            raise ValueError("invalid reranker scores")
        ranked = sorted(zip(hits, scores), key=lambda pair: -pair[1])
        return [{**hit, "rerank_score": score} for hit, score in ranked]
