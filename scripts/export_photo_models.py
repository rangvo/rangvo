"""Rangvo Phase 113 – turn the authors' official weights into ONNX for the photo enhancer, and check each one.

Run once by the developer (needs torch; the app itself never needs torch):
    python export_photo_models.py <weights folder> <output folder> [<GFPGAN repo> <Bringing-Old-Photos repo>]

Sources (official releases, licences):
  realesr-general-x4v3.pth, realesr-general-wdn-x4v3.pth  github.com/xinntao/Real-ESRGAN  v0.2.5.0  BSD-3-Clause
  RealESRGAN_x4plus.pth                                     github.com/xinntao/Real-ESRGAN  v0.1.0    BSD-3-Clause
  GFPGANv1.4.pth                                            github.com/TencentARC/GFPGAN    v1.3.0    Apache-2.0
  checkpoints/detection/FT_Epoch_latest.pt                  github.com/microsoft/Bringing-Old-Photos-Back-to-Life v1.0
                                                            (global_checkpoints.zip)        MIT
  retinaface_mv2.onnx (already ONNX, copied)                github.com/yakhyo/retinaface-pytorch v0.0.1 MIT
Each ONNX is compared with the PyTorch original on random input; the largest difference is printed.
"""
import hashlib
import importlib.util
import json
import shutil
import sys
import types
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

OPSET = 17


# ---------------------------------------------------------------- Real-ESRGAN architectures (as in the authors' code)
class SRVGGNetCompact(nn.Module):
    def __init__(self, num_feat=64, num_conv=32, upscale=4):
        super().__init__()
        self.upscale = upscale
        self.body = nn.ModuleList([nn.Conv2d(3, num_feat, 3, 1, 1), nn.PReLU(num_parameters=num_feat)])
        for _ in range(num_conv):
            self.body.append(nn.Conv2d(num_feat, num_feat, 3, 1, 1))
            self.body.append(nn.PReLU(num_parameters=num_feat))
        self.body.append(nn.Conv2d(num_feat, 3 * upscale * upscale, 3, 1, 1))
        self.upsampler = nn.PixelShuffle(upscale)

    def forward(self, x):
        out = x
        for m in self.body:
            out = m(out)
        out = self.upsampler(out)
        return out + F.interpolate(x, scale_factor=self.upscale, mode="nearest")


class RDB(nn.Module):
    def __init__(self, nf=64, gc=32):
        super().__init__()
        self.conv1 = nn.Conv2d(nf, gc, 3, 1, 1)
        self.conv2 = nn.Conv2d(nf + gc, gc, 3, 1, 1)
        self.conv3 = nn.Conv2d(nf + 2 * gc, gc, 3, 1, 1)
        self.conv4 = nn.Conv2d(nf + 3 * gc, gc, 3, 1, 1)
        self.conv5 = nn.Conv2d(nf + 4 * gc, nf, 3, 1, 1)
        self.lrelu = nn.LeakyReLU(0.2, True)

    def forward(self, x):
        x1 = self.lrelu(self.conv1(x))
        x2 = self.lrelu(self.conv2(torch.cat((x, x1), 1)))
        x3 = self.lrelu(self.conv3(torch.cat((x, x1, x2), 1)))
        x4 = self.lrelu(self.conv4(torch.cat((x, x1, x2, x3), 1)))
        x5 = self.conv5(torch.cat((x, x1, x2, x3, x4), 1))
        return x5 * 0.2 + x


class RRDB(nn.Module):
    def __init__(self, nf=64, gc=32):
        super().__init__()
        self.rdb1, self.rdb2, self.rdb3 = RDB(nf, gc), RDB(nf, gc), RDB(nf, gc)

    def forward(self, x):
        return self.rdb3(self.rdb2(self.rdb1(x))) * 0.2 + x


class RRDBNet(nn.Module):
    def __init__(self, nf=64, nb=23, gc=32):
        super().__init__()
        self.conv_first = nn.Conv2d(3, nf, 3, 1, 1)
        self.body = nn.Sequential(*[RRDB(nf, gc) for _ in range(nb)])
        self.conv_body = nn.Conv2d(nf, nf, 3, 1, 1)
        self.conv_up1 = nn.Conv2d(nf, nf, 3, 1, 1)
        self.conv_up2 = nn.Conv2d(nf, nf, 3, 1, 1)
        self.conv_hr = nn.Conv2d(nf, nf, 3, 1, 1)
        self.conv_last = nn.Conv2d(nf, 3, 3, 1, 1)
        self.lrelu = nn.LeakyReLU(0.2, True)

    def forward(self, x):
        feat = self.conv_first(x)
        feat = feat + self.conv_body(self.body(feat))
        feat = self.lrelu(self.conv_up1(F.interpolate(feat, scale_factor=2, mode="nearest")))
        feat = self.lrelu(self.conv_up2(F.interpolate(feat, scale_factor=2, mode="nearest")))
        return self.conv_last(self.lrelu(self.conv_hr(feat)))


def _load_file(name, path, pkg=None):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    if pkg:
        mod.__package__ = pkg
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def gfpgan_net(repo):
    """GFPGANv1Clean from the official repo, without installing basicsr (stub registry + init helper)."""
    reg = types.SimpleNamespace(register=lambda *a, **k: (lambda c: c))
    for n in ("basicsr", "basicsr.utils", "basicsr.archs"):
        sys.modules.setdefault(n, types.ModuleType(n))
    sys.modules["basicsr.utils.registry"] = types.SimpleNamespace(ARCH_REGISTRY=reg)

    @torch.no_grad()
    def default_init_weights(module_list, scale=1, bias_fill=0, **kw):
        pass
    sys.modules["basicsr.archs.arch_util"] = types.SimpleNamespace(default_init_weights=default_init_weights)
    pkg = types.ModuleType("gfa")
    pkg.__path__ = [str(Path(repo) / "gfpgan" / "archs")]
    sys.modules["gfa"] = pkg
    _load_file("gfa.stylegan2_clean_arch", Path(repo) / "gfpgan/archs/stylegan2_clean_arch.py", "gfa")
    m = _load_file("gfa.gfpganv1_clean_arch", Path(repo) / "gfpgan/archs/gfpganv1_clean_arch.py", "gfa")
    return m.GFPGANv1Clean(out_size=512, num_style_feat=512, channel_multiplier=2, decoder_load_path=None,
                           fix_decoder=False, num_mlp=8, input_is_latent=True, different_w=True, narrow=1,
                           sft_half=True)


class GfpganOnnx(nn.Module):
    """Image in, image out (both -1..1, RGB, 512×512); noise fixed so the same face gives the same result."""
    def __init__(self, net):
        super().__init__()
        self.net = net

    def forward(self, x):
        return self.net(x, return_rgb=False, randomize_noise=False)[0]


def scratch_net(repo):
    dm = Path(repo) / "Global" / "detection_models"
    pkg = types.ModuleType("detection_models")
    pkg.__path__ = [str(dm)]
    sys.modules["detection_models"] = pkg
    sys.modules["detection_models.sync_batchnorm"] = types.SimpleNamespace(DataParallelWithCallback=lambda m: m)
    _load_file("detection_models.antialiasing", dm / "antialiasing.py", "detection_models")
    nets = _load_file("detection_models.networks", dm / "networks.py", "detection_models")
    return nets.UNet(in_channels=1, out_channels=1, depth=4, conv_num=2, wf=6, padding=True, batch_norm=True,
                     up_mode="upsample", with_tanh=False, sync_bn=False, antialiasing=True)


class ScratchOnnx(nn.Module):
    """Grey 0..1 in (short side about 256, sides a multiple of 16), probability 0..1 out."""
    def __init__(self, net):
        super().__init__()
        self.net = net

    def forward(self, x):
        return torch.sigmoid(self.net((x - 0.5) / 0.5))


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def export(model, sample, path, dynamic=True):
    model.eval()
    axes = {"input": {2: "h", 3: "w"}, "output": {2: "oh", 3: "ow"}} if dynamic else None
    with torch.no_grad():
        torch.onnx.export(model, sample, str(path), input_names=["input"], output_names=["output"],
                          opset_version=OPSET, dynamic_axes=axes, do_constant_folding=True, dynamo=False)
    import onnx
    m = onnx.load(str(path))
    onnx.checker.check_model(m)
    # one file, no external data
    onnx.save_model(m, str(path), save_as_external_data=False)


def check(model, path, sample):
    import onnxruntime as ort
    s = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    with torch.no_grad():
        ref = model(sample).numpy()
    out = s.run(None, {"input": sample.numpy()})[0]
    return float(np.abs(ref - out).max())


def main():
    wdir, out = Path(sys.argv[1]), Path(sys.argv[2])
    gfp_repo = sys.argv[3] if len(sys.argv) > 3 else None
    bop_repo = sys.argv[4] if len(sys.argv) > 4 else None
    out.mkdir(parents=True, exist_ok=True)
    torch.manual_seed(0)
    report = {}

    # general-x4v3 and its weak-denoise twin (the app blends their weights at load time – denoise strength)
    for name in ("realesr-general-x4v3", "realesr-general-wdn-x4v3"):
        net = SRVGGNetCompact()
        net.load_state_dict(torch.load(wdir / f"{name}.pth", map_location="cpu", weights_only=True)["params"])
        p = out / f"{name}.onnx"
        export(net, torch.rand(1, 3, 64, 64), p)
        report[p.name] = check(net, p, torch.rand(1, 3, 48, 80))

    net = RRDBNet()
    net.load_state_dict(torch.load(wdir / "RealESRGAN_x4plus.pth", map_location="cpu", weights_only=True)["params_ema"])
    p = out / "realesrgan-x4plus.onnx"
    export(net, torch.rand(1, 3, 64, 64), p)
    report[p.name] = check(net, p, torch.rand(1, 3, 40, 56))

    if gfp_repo:
        g = gfpgan_net(gfp_repo)
        g.load_state_dict(torch.load(wdir / "GFPGANv1.4.pth", map_location="cpu", weights_only=True)["params_ema"])
        m = GfpganOnnx(g).eval()
        p = out / "gfpgan-v1.4.onnx"
        export(m, torch.rand(1, 3, 512, 512) * 2 - 1, p, dynamic=False)
        report[p.name] = check(m, p, torch.rand(1, 3, 512, 512) * 2 - 1)

    if bop_repo:
        n = scratch_net(bop_repo)
        ck = torch.load(wdir / "checkpoints/detection/FT_Epoch_latest.pt", map_location="cpu", weights_only=False)
        sd = {k.replace("module.", "", 1): v for k, v in ck["model_state"].items()}
        n.load_state_dict(sd)
        m = ScratchOnnx(n).eval()
        p = out / "scratch-detector.onnx"
        export(m, torch.rand(1, 1, 256, 352), p)
        report[p.name] = check(m, p, torch.rand(1, 1, 256, 384))

    # the weak-denoise twin is kept only as weights: the app blends x4v3 with it at load time (ONNX Runtime
    # add_initializer) – the same as Real-ESRGAN's own --denoise_strength, without the onnx package in the app
    import onnx
    from onnx import numpy_helper
    a = onnx.load(str(out / "realesr-general-x4v3.onnx"))
    b = {i.name: numpy_helper.to_array(i) for i in onnx.load(str(out / "realesr-general-wdn-x4v3.onnx")).graph.initializer}
    blend = {}
    for init in a.graph.initializer:
        wa = numpy_helper.to_array(init)
        if init.name in b and wa.dtype == np.float32 and wa.shape == b[init.name].shape:
            blend["x4v3|" + init.name] = wa
            blend["wdn|" + init.name] = b[init.name]
    np.savez(out / "realesr-general-blend.npz", **blend)
    (out / "realesr-general-wdn-x4v3.onnx").unlink()

    rf = wdir / "retinaface_mv2.onnx"
    if rf.exists():
        shutil.copy(rf, out / "retinaface-mv2.onnx")

    files = {f.name: {"bytes": f.stat().st_size, "sha256": sha256(f)}
             for f in sorted(list(out.glob("*.onnx")) + list(out.glob("*.npz")))}
    print(json.dumps({"max_difference_vs_pytorch": report, "files": files}, indent=1))
    (out / "models.json").write_text(json.dumps(files, indent=1))


if __name__ == "__main__":
    main()
