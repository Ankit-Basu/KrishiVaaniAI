"""Convert the trained PyTorch model to ONNX so the server can run it with onnxruntime
(no PyTorch at runtime: ~150 MB RAM instead of ~700 MB, small enough for free hosting).

Needs PyTorch, so run it on your training machine, not the server:
    pip install torch torchvision onnx onnxruntime
    python training/export_onnx.py

Writes model/leaf_disease.onnx and checks that ONNX and PyTorch agree on real preprocessing.
"""
import json
import os
import sys

import numpy as np
import onnxruntime as ort
import torch
from PIL import Image
from torchvision import models, transforms

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEL_DIR = os.path.join(ROOT, 'model')
PTH = os.path.join(MODEL_DIR, 'mobilenetv2_leaf_disease_final.pth')
ONNX = os.path.join(MODEL_DIR, 'leaf_disease.onnx')

with open(os.path.join(MODEL_DIR, 'index_to_name.json')) as f:
    n_classes = len(json.load(f))

net = models.mobilenet_v2(num_classes=n_classes)
net.load_state_dict(torch.load(PTH, map_location='cpu'))
net.eval()

torch.onnx.export(
    net, torch.randn(1, 3, 224, 224), ONNX,
    input_names=['image'], output_names=['logits'],
    dynamic_axes={'image': {0: 'batch'}, 'logits': {0: 'batch'}},
    opset_version=17, dynamo=False,
)
print('wrote', ONNX, f'{os.path.getsize(ONNX) / 1e6:.1f} MB')

# --- verify: torchvision pipeline + PyTorch vs the server's numpy pipeline + onnxruntime
sys.path.insert(0, ROOT)
from leaf_model import LeafModel  # noqa: E402

tv = transforms.Compose([
    transforms.Resize(256), transforms.CenterCrop(224), transforms.ToTensor(),
    transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
])
server_model = LeafModel(MODEL_DIR)
rng = np.random.default_rng(0)
samples = [Image.fromarray(rng.integers(0, 255, (h, w, 3), dtype=np.uint8)) for h, w in ((480, 640), (300, 300), (1024, 700))]
for name in ('web/images/hero.jpg', 'docs/screenshots/leaf-check.png'):
    path = os.path.join(ROOT, name)
    if os.path.exists(path):
        samples.append(Image.open(path).convert('RGB'))

worst = 0.0
for img in samples:
    with torch.no_grad():
        ref = torch.softmax(net(tv(img).unsqueeze(0))[0], 0).numpy()
    ours = server_model.probabilities(img)
    worst = max(worst, float(np.abs(ref - ours).max()))
    assert ref.argmax() == ours.argmax(), 'top class differs'
print(f'{len(samples)} images: same top class every time; max probability difference {worst:.4f}')
assert worst < 0.02, 'ONNX output drifted too far from PyTorch'
