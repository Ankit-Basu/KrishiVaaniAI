"""Leaf disease classifier: MobileNetV2 (trained in PyTorch) run with onnxruntime.

Preprocessing mirrors the torchvision pipeline used in training:
Resize(256) on the short side -> CenterCrop(224) -> scale to 0..1 -> ImageNet normalisation.
"""
import io
import json
import os

import numpy as np
import onnxruntime as ort
from PIL import Image

MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def preprocess(image):
    """PIL image -> float32 array of shape (1, 3, 224, 224)."""
    image = image.convert('RGB')
    w, h = image.size
    # Same size rule as torchvision Resize(256): short side -> 256, long side truncated
    if w <= h:
        size = (256, int(256 * h / w))
    else:
        size = (int(256 * w / h), 256)
    # torchvision's Resize on PIL images is PIL bilinear (with antialiasing)
    image = image.resize(size, Image.BILINEAR)
    w, h = image.size
    left, top = int(round((w - 224) / 2.0)), int(round((h - 224) / 2.0))
    image = image.crop((left, top, left + 224, top + 224))
    x = np.asarray(image, dtype=np.float32) / 255.0
    x = (x - MEAN) / STD
    return x.transpose(2, 0, 1)[np.newaxis].astype(np.float32)


class LeafModel:
    def __init__(self, model_dir):
        with open(os.path.join(model_dir, 'index_to_name.json')) as f:
            self.classes = {int(k): v for k, v in json.load(f).items()}
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2  # small free-tier CPUs
        self.session = ort.InferenceSession(os.path.join(model_dir, 'leaf_disease.onnx'), opts,
                                            providers=['CPUExecutionProvider'])
        self.input_name = self.session.get_inputs()[0].name

    def probabilities(self, image):
        logits = self.session.run(None, {self.input_name: preprocess(image)})[0][0]
        e = np.exp(logits - logits.max())
        return e / e.sum()

    def predict(self, image_bytes, k=3):
        """Top-k [(class_name, probability), ...], best first."""
        probs = self.probabilities(Image.open(io.BytesIO(image_bytes)))
        top = np.argsort(probs)[::-1][:k]
        return [(self.classes[int(i)], float(probs[i])) for i in top]
