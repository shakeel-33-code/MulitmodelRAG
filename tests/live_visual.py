"""Real CLIP smoke test, no mock embeddings."""
from PIL import Image,ImageDraw
from ragcore.enterprise.visual import CLIP,search
from ragcore.connectors import FileConnector
def test_real_clip(tmp_path):
    for name,color,shape in [("a.png","red","circle"),("b.png","blue","square"),("c.png","green","triangle")]:
        im=Image.new("RGB",(224,224),"white");d=ImageDraw.Draw(im)
        if shape=="circle":d.ellipse((32,32,192,192),fill=color)
        elif shape=="square":d.rectangle((32,32,192,192),fill=color)
        else:d.polygon([(112,20),(20,200),(204,200)],fill=color)
        im.save(tmp_path/name)
    src=FileConnector("pixels",{"root":str(tmp_path),"allow_visual_index":True,"visual_min_score":-1})
    encoder=CLIP()
    result=search(src,encoder,None,3,reference="a.png")
    assert result["evidence"][0]["image_ref"]=="a.png"
    assert result["evidence"][0]["score"]>0.99
    q=encoder.query("a red circle on white background")
    assert len(q)==512
    result=search(src,encoder,"a red circle on white background",3)
    assert result["evidence"][0]["image_ref"]=="a.png",result
