"""Phase 113: makes the tiny fake photo models in tests/data/photo (a few hundred bytes each) – the tests run the
whole photo enhancer, helper process included, without the real 590 MB. Needs the `onnx` package (not the app's):

    python scripts/make_photo_test_models.py tests/data/photo
"""
import hashlib
import json
import sys
from pathlib import Path
import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)

def save(model, name):
    model.opset_import[0].version = 17
    model.ir_version = 8
    onnx.checker.check_model(model)
    onnx.save(model, str(out / name))

def upscaler(name, with_weight):
    x = helper.make_tensor_value_info("input", TensorProto.FLOAT, [1, 3, None, None])
    y = helper.make_tensor_value_info("output", TensorProto.FLOAT, [1, 3, None, None])
    scales = numpy_helper.from_array(np.array([1, 1, 4, 4], np.float32), "scales")
    nodes = [helper.make_node("Resize", ["input", "", "scales"], ["up"], mode="nearest")]
    inits = [scales]
    if with_weight:
        inits.append(numpy_helper.from_array(np.array([1.0], np.float32), "w"))
        nodes.append(helper.make_node("Mul", ["up", "w"], ["output"]))
    else:
        nodes.append(helper.make_node("Identity", ["up"], ["output"]))
    save(helper.make_model(helper.make_graph(nodes, name, [x], [y], inits)), name)

upscaler("realesr-general-x4v3.onnx", True)
upscaler("realesrgan-x4plus.onnx", False)
np.savez(out / "realesr-general-blend.npz", **{"x4v3|w": np.array([1.0], np.float32), "wdn|w": np.array([1.0], np.float32)})

# faces: a fixed sharpening (adds detail, as a face model would)
k = np.array([[0, -1, 0], [-1, 5, -1], [0, -1, 0]], np.float32)
W = np.zeros((3, 1, 3, 3), np.float32)
W[:, 0] = k
x = helper.make_tensor_value_info("input", TensorProto.FLOAT, [1, 3, 512, 512])
y = helper.make_tensor_value_info("output", TensorProto.FLOAT, [1, 3, 512, 512])
g = helper.make_graph([helper.make_node("Conv", ["input", "W"], ["c"], group=3, pads=[1, 1, 1, 1]),
                       helper.make_node("Clip", ["c", "lo", "hi"], ["output"])], "face", [x], [y],
                      [numpy_helper.from_array(W, "W"), numpy_helper.from_array(np.array(-1, np.float32), "lo"),
                       numpy_helper.from_array(np.array(1, np.float32), "hi")])
save(helper.make_model(g), "gfpgan-v1.4.onnx")

# face finder: finds nothing (tests that need a face give one themselves)
x = helper.make_tensor_value_info("input", TensorProto.FLOAT, [1, 3, None, None])
outs = []
nodes = []
inits = []
for nm, c in (("loc", 4), ("conf", 2), ("landms", 10)):
    outs.append(helper.make_tensor_value_info(nm, TensorProto.FLOAT, [1, 0, c]))
    inits.append(numpy_helper.from_array(np.zeros((1, 0, c), np.float32), nm + "_c"))
    nodes.append(helper.make_node("Identity", [nm + "_c"], [nm]))
save(helper.make_model(helper.make_graph(nodes, "rf", [x], outs, inits)), "retinaface-mv2.onnx")

# damage finder: very dark pixels are "damage" (a black scratch on a test picture)
x = helper.make_tensor_value_info("input", TensorProto.FLOAT, [1, 1, None, None])
y = helper.make_tensor_value_info("output", TensorProto.FLOAT, [1, 1, None, None])
g = helper.make_graph([helper.make_node("Sub", ["t", "input"], ["d"]), helper.make_node("Relu", ["d"], ["r"]),
                       helper.make_node("Mul", ["r", "k"], ["output"])], "scratch", [x], [y],
                      [numpy_helper.from_array(np.array(0.08, np.float32), "t"),
                       numpy_helper.from_array(np.array(20.0, np.float32), "k")])
save(helper.make_model(g), "scratch-detector.onnx")



# LaMa stand-in (not in the manifest – the app takes LaMa from the "fill" engine): masked pixels become mid-grey
im = helper.make_tensor_value_info("image", TensorProto.FLOAT, [1, 3, 512, 512])
mk = helper.make_tensor_value_info("mask", TensorProto.FLOAT, [1, 1, 512, 512])
y = helper.make_tensor_value_info("output", TensorProto.FLOAT, [1, 3, 512, 512])
g = helper.make_graph([helper.make_node("Sub", ["one", "mask"], ["keep"]), helper.make_node("Mul", ["image", "keep"], ["a"]),
                       helper.make_node("Mul", ["mask", "half"], ["b"]), helper.make_node("Add", ["a", "b"], ["output"])],
                      "lama", [im, mk], [y], [numpy_helper.from_array(np.array(1, np.float32), "one"),
                                              numpy_helper.from_array(np.array(0.5, np.float32), "half")])
save(helper.make_model(g), "fake-lama.onnx")

man = {}
for p in sorted(out.iterdir()):
    if p.suffix in (".onnx", ".npz") and not p.name.startswith("fake-"):
        man[p.name] = {"bytes": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
(out / "models.json").write_text(json.dumps(man, indent=1))
print(json.dumps(man, indent=1))
