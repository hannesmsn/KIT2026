#!/usr/bin/env python3
"""Export a person re-identification network (OSNet from torchreid) to ONNX, for the people
service's appearance (camera_receiver.py --people-reid, tools/replay_people.py --embedder).

Colour histograms (the default) tell apart people in different clothes; two people both in
dark clothes need a network trained to tell people apart. OSNet x0.25 is small (0.2 M
parameters, a few ms per crop on the Jetson's GPU) and trained for exactly this.

NOT RUN YET (it needs downloads). On a laptop with internet:

    pip install torch torchvision onnx onnxruntime gdown
    pip install git+https://github.com/KaiyangZhou/deep-person-reid.git      # torchreid
    # weights trained on MSMT17 (torchreid's model zoo, "osnet_x0_25" / "msmt17"), e.g.
    #   https://kaiyangzhou.github.io/deep-person-reid/MODEL_ZOO  -> osnet_x0_25_msmt17*.pth
    python tools/export_reid.py --weights osnet_x0_25_msmt17.pth --out osnet_x0_25_msmt17.onnx

It checks the ONNX against torch with onnxruntime. Then compare it with the colour histograms
on a recorded session, before using it live:

    python tools/replay_people.py REC --embedder color --embedder osnet_x0_25_msmt17.onnx \\
        --embedder color+osnet_x0_25_msmt17.onnx --sheet sheet.html

and on the Jetson (the first start builds a TensorRT engine next to the .onnx, a minute or two):

    scp osnet_x0_25_msmt17.onnx jetson:kit2026/models/
    camera_receiver.py ... --people --people-reid color+/home/tim/kit2026/models/osnet_x0_25_msmt17.onnx
"""
import argparse

import numpy as np


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--weights", required=True, help="torchreid .pth (re-ID trained, e.g. on MSMT17)")
    ap.add_argument("--model", default="osnet_x0_25", help="torchreid model name")
    ap.add_argument("--out", required=True, help="the .onnx to write")
    ap.add_argument("--hw", default="256,128", help="input height,width (torchreid's default)")
    a = ap.parse_args()

    import torch
    import torchreid
    h, w = (int(x) for x in a.hw.split(","))
    model = torchreid.models.build_model(a.model, num_classes=1, pretrained=False)
    torchreid.utils.load_pretrained_weights(model, a.weights)
    model.eval()                          # eval: the forward gives the feature vector
    x = torch.randn(2, 3, h, w)
    with torch.no_grad():
        ref = model(x).numpy()
    torch.onnx.export(model, x, a.out, input_names=["input"], output_names=["feat"],
                      dynamic_axes={"input": {0: "batch"}, "feat": {0: "batch"}}, opset_version=17,
                      dynamo=False)
    import onnxruntime as ort
    got = ort.InferenceSession(a.out, providers=["CPUExecutionProvider"]).run(None, {"input": x.numpy()})[0]
    err = float(np.abs(got - ref).max())
    print(f"{a.out}: input (batch, 3, {h}, {w}) -> features {got.shape[1:]}, max difference to torch {err:.2e}")
    if err > 1e-3:
        raise SystemExit("ONNX and torch disagree")


if __name__ == "__main__":
    main()
