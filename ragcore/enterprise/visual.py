"""Local paired CLIP embeddings with bounded image enumeration and content cache."""
from collections import OrderedDict
import hashlib
import io
import threading
from PIL import Image
from ragcore.connectors import FileConnector, evidence
from ragcore.vector_index import unit
class CLIP:
    def __init__(self):
        self.lock=threading.RLock()
        self.vision=None
        self.text=None
        self.cache=OrderedDict()
    def _load(self):
        if self.vision is None or self.text is None:
            from fastembed import ImageEmbedding,TextEmbedding
            vision=ImageEmbedding(model_name="Qdrant/clip-ViT-B-32-vision",threads=2)
            text=TextEmbedding(model_name="Qdrant/clip-ViT-B-32-text",threads=2)
            self.vision,self.text=vision,text
    def image(self,data):
        digest=hashlib.sha256(data).hexdigest()
        with self.lock:
            if digest not in self.cache:
                self._load()
                with Image.open(io.BytesIO(data)) as im:
                    vector=unit(next(iter(self.vision.embed([im.convert("RGB")]))).tolist())
                self.cache[digest]=vector
                while len(self.cache)>256:
                    self.cache.popitem(last=False)
            self.cache.move_to_end(digest)
            return self.cache[digest]
    def query(self,text):
        with self.lock:
            self._load()
            return unit(next(iter(self.text.embed([text]))).tolist())
def require_visual(source):
    if not source.spec.get("allow_visual_index",False):
        raise PermissionError("visual indexing disabled")
    if not isinstance(source,FileConnector):
        raise ValueError("visual file connector required")

def candidates(source):
    items = {}
    bounded = False
    total_bytes = 0
    for position, path in enumerate(source.root.rglob("*")):
        if position >= 1000 or len(items) >= 128:
            bounded = True
            break
        if path.is_symlink() or not path.is_file() or path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            continue
        ref = str(path.relative_to(source.root))
        data = source.image_bytes(ref)
        total_bytes += len(data)
        if total_bytes > 16 * 1024 * 1024:
            bounded = True
            break
        ident = hashlib.sha256(ref.encode() + b"\0" + data).hexdigest()
        hit = evidence(source.name, ref, "Visual similarity candidate.", "image_metadata", image_ref=ref)
        items[ident] = (hit, data)
    return items, bounded

def publish(source, encoder, index):
    require_visual(source)
    items, bounded = candidates(source)
    return index.publish_visual(source, items, encoder, bounded)

def search(source,encoder,query,limit,reference=None,index=None):
    require_visual(source)
    if index is not None and hasattr(index, "visual_status"):
        try:
            status = index.visual_status(source)
            if status["indexed"]:
                hits = index.search_visual(source, encoder, query, limit, reference)
                return {"evidence": hits, "indexed": status["items"], "method": "qdrant_clip"}
        except Exception:
            local = search(source, encoder, query, limit, reference)
            return {**local, "warning": "visual_index_unavailable"}
    q=encoder.image(source.image_bytes(reference)) if reference else encoder.query(query)
    hits=[]
    items, bounded = candidates(source)
    for hit, data in items.values():
        vector=encoder.image(data)
        if len(q)!=len(vector):
            raise ValueError("incompatible visual dimensions")
        score=sum(a*b for a,b in zip(q,vector))
        if score>=float(source.spec.get("visual_min_score",0.15)):
            hits.append({**hit, "score": score})
    hits.sort(key=lambda x:(-x["score"],x["ref"]))
    return {"evidence":hits[:limit],"scanned":len(items),"bounded":bounded,"method":"local_clip"}
