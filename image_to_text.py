from pathlib import Path

import torch
from PIL import Image
from transformers import AutoProcessor, BitsAndBytesConfig, Qwen3VLForConditionalGeneration

MODEL = "Qwen/Qwen3-VL-4B-Instruct"
PROMPT = ("Deskripsikan foto ini dalam satu atau dua kalimat bahasa Indonesia: "
          "kegiatan, tempat, jumlah orang, sudut kamera, dan jenis pakaian. "
          "Jangan menilai bentuk tubuh atau daya tarik, dan jangan menebak identitas.")

processor = AutoProcessor.from_pretrained(MODEL)
model = Qwen3VLForConditionalGeneration.from_pretrained(
    MODEL,
    device_map="auto",
    quantization_config=BitsAndBytesConfig(
        load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=torch.bfloat16),
)

for path in sorted(Path("data/images").glob("*.jpg"))[:3]:  # try 3 first
    messages = [{"role": "user", "content": [
        {"type": "image", "image": Image.open(path).convert("RGB")},
        {"type": "text", "text": PROMPT}]}]
    inputs = processor.apply_chat_template(
        messages, tokenize=True, add_generation_prompt=True,
        return_dict=True, return_tensors="pt").to(model.device)
    out = model.generate(**inputs, max_new_tokens=100, do_sample=False)
    print(path.name, processor.decode(out[0, inputs["input_ids"].shape[1]:], skip_special_tokens=True))