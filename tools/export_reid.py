#!/usr/bin/env python3
"""Export a person re-identification network (OSNet from torchreid) to ONNX, for the people
service's appearance (camera_receiver.py --people-reid, tools/replay_people.py --embedder).

Colour histograms (the default) tell apart people in different clothes; two people both in
dark clothes need a network trained to tell people apart.

The deck uses OSNet-AIN x1.0 trained on all of MSMT17 (torchreid's model zoo, "cross-domain"
table: msmt17 combineall, cosine softmax). Of the zoo's models it carries over best to a room
it never saw (MSMT17 -> Market-1501 rank-1 70.1 %, x0.25: 59.9 %), at 2.2 M parameters and
about 1 GFLOP per 256x128 crop. It gives 512 numbers per crop.

Made on 2026-12-06 on the laptop (Python 3.14, torch 2.15 CPU, onnx 1.23, onnxruntime 1.32):

    python -m venv reidenv && reidenv/Scripts/pip install --index-url \\
        https://download.pytorch.org/whl/cpu torch torchvision
    reidenv/Scripts/pip install onnx onnxruntime gdown
    # the weights (Google Drive id from MODEL_ZOO, 17 MB, sha256 8a07e8da...46d919f):
    reidenv/Scripts/python -m gdown 1SigwBE6mPdqiJMqhuIY4aqC7--5CsMal -O osnet_ain_x1_0_msmt17_combineall.pth
    # the model's definition, one file of torchreid (no need to build all of torchreid):
    #   https://raw.githubusercontent.com/KaiyangZhou/deep-person-reid/master/torchreid/models/osnet_ain.py
    reidenv/Scripts/python tools/export_reid.py --model-file osnet_ain.py --model osnet_ain_x1_0 \\
        --weights osnet_ain_x1_0_msmt17_combineall.pth --out osnet_ain_x1_0_msmt17.onnx

With torchreid installed, leave out --model-file. It checks the ONNX against torch with
onnxruntime. Then on the Jetson (the first start builds a TensorRT engine next to the .onnx):

    scp osnet_ain_x1_0_msmt17.onnx jetson:kit2026/models/
    camera_receiver.py ... --people --people-reid color+/home/tim/kit2026/models/osnet_ain_x1_0_msmt17.onnx

and compare it with colour alone on a recorded session:

    python tools/replay_people.py REC --embedder color --embedder color+osnet_ain_x1_0_msmt17.onnx --sheet sheet.html
"""
import argparse
import importlib.util

import numpy as np


def build(model_name, model_file):
    if model_file:
        spec = importlib.util.spec_from_file_location("reid_model_def", model_file)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return getattr(mod, model_name)(num_classes=1, pretrained=False)
    import torchreid
    return torchreid.models.build_model(model_name, num_classes=1, pretrained=False)


def load(model, weights):
    """torchreid checkpoints: a bare state dict or {"state_dict": ...}, keys maybe prefixed
    with "module." (DataParallel). The classifier is for the training identities: left out."""
    import torch
    ck = torch.load(weights, map_location="cpu", weights_only=True)
    sd = ck.get("state_dict", ck)
    sd = {k[7:] if k.startswith("module.") else k: v for k, v in sd.items()}
    sd = {k: v for k, v in sd.items() if not k.startswith("classifier.")}
    own = model.state_dict()
    bad = [k for k, v in sd.items() if k not in own or own[k].shape != v.shape]
    missing = [k for k in own if k not in sd and not k.startswith("classifier.")]
    if bad or missing:
        raise SystemExit(f"weights don't fit {type(model).__name__}: unexpected {bad[:5]}, missing {missing[:5]}")
    model.load_state_dict(sd, strict=False)
    print(f"loaded {len(sd)} tensors from {weights}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--weights", required=True, help="torchreid .pth (re-ID trained, e.g. on MSMT17)")
    ap.add_argument("--model", default="osnet_ain_x1_0", help="torchreid model name")
    ap.add_argument("--model-file", default="", help="a torchreid model .py (e.g. osnet_ain.py) instead of torchreid")
    ap.add_argument("--out", required=True, help="the .onnx to write")
    ap.add_argument("--hw", default="256,128", help="input height,width (torchreid's default)")
    a = ap.parse_args()

    import torch
    h, w = (int(x) for x in a.hw.split(","))
    model = build(a.model, a.model_file)
    load(model, a.weights)
    model.eval()                          # eval: the forward gives the feature vector
    x = torch.randn(4, 3, h, w)
    with torch.no_grad():
        ref = model(x).numpy()
    torch.onnx.export(model, x, a.out, input_names=["input"], output_names=["feat"],
                      dynamic_axes={"input": {0: "batch"}, "feat": {0: "batch"}}, opset_version=17,
                      dynamo=False)
    import onnxruntime as ort
    sess = ort.InferenceSession(a.out, providers=["CPUExecutionProvider"])
    got = sess.run(None, {"input": x.numpy()})[0]
    one = sess.run(None, {"input": x.numpy()[:1]})[0]
    err = max(float(np.abs(got - ref).max()), float(np.abs(one[0] - ref[0]).max()))
    print(f"{a.out}: input (batch, 3, {h}, {w}) -> features {got.shape[1:]}, max difference to torch {err:.2e}")
    if err > 1e-3:
        raise SystemExit("ONNX and torch disagree")


if __name__ == "__main__":
    main()
