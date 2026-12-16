"""Local paired CLIP embeddings with bounded image enumeration and content cache."""
from collections import OrderedDict
import hashlib
import io
import threading
from PIL import Image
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
def search(source,encoder,query,limit,reference=None):
    if not source.spec.get("allow_visual_index",False):
        raise PermissionError("visual indexing disabled")
    from ragcore.connectors import FileConnector,evidence
    if not isinstance(source,FileConnector):
        raise ValueError("visual file connector required")
    q=encoder.image(source.image_bytes(reference)) if reference else encoder.query(query)
    hits=[]
    scanned=0
    bounded=False
    for i,p in enumerate(source.root.rglob("*")):
        if i>=1000 or scanned>=128:
            bounded=True
            break
        if p.is_symlink() or not p.is_file() or p.suffix.lower() not in {".png",".jpg",".jpeg",".webp"}:
            continue
        ref=str(p.relative_to(source.root))
        vector=encoder.image(source.image_bytes(ref))
        if len(q)!=len(vector):
            raise ValueError("incompatible visual dimensions")
        score=sum(a*b for a,b in zip(q,vector))
        scanned+=1
        if score>=float(source.spec.get("visual_min_score",0.15)):
            hits.append(evidence(source.name,ref,"Visual similarity candidate; pixels indexed locally.",
                                 "image_metadata",image_ref=ref,score=score))
    hits.sort(key=lambda x:(-x["score"],x["ref"]))
    return {"evidence":hits[:limit],"scanned":scanned,"bounded":bounded,"method":"local_clip"}
