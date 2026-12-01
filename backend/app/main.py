from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from PIL import Image
import pytesseract, io, os
app=FastAPI(title="Codex OCR Studio API",version="0.1.0")
app.add_middleware(CORSMiddleware,allow_origins=os.getenv("CORS_ORIGINS","*").split(","),allow_methods=["*"],allow_headers=["*"])
@app.get("/health")
def health(): return {"status":"ok","service":"codex-ocr-studio"}
@app.post("/api/ocr/image")
async def ocr_image(file:UploadFile=File(...),lang:str="spa"):
 if not file.content_type or not file.content_type.startswith("image/"): raise HTTPException(415,"Upload an image")
 try:
  im=Image.open(io.BytesIO(await file.read())).convert("RGB")
  text=pytesseract.image_to_string(im,lang=lang)
  d=pytesseract.image_to_data(im,lang=lang,output_type=pytesseract.Output.DICT)
  words=[{"text":t.strip(),"x":int(d["left"][i]),"y":int(d["top"][i]),"width":int(d["width"][i]),"height":int(d["height"][i]),"confidence":float(d["conf"][i])} for i,t in enumerate(d["text"]) if t.strip()]
  return {"text":text,"words":words,"width":im.width,"height":im.height}
 except pytesseract.TesseractNotFoundError: raise HTTPException(503,"Tesseract unavailable")
 except Exception as e: raise HTTPException(400,str(e))
