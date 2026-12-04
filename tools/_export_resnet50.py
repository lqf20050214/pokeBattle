"""把 torchvision ResNet50（去掉 fc）导出成 ONNX。

★ 只在构建期用（需要 torch + onnx），运行时不依赖。
被 `build_team_assets.py` 通过子进程调用（用装了 torch 的 Python）。

用法:
    python tools/_export_resnet50.py <out.onnx> [--torch-home DIR]
"""
import argparse
import os


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--torch-home", default="")
    args = ap.parse_args()

    if args.torch_home:
        os.environ.setdefault("TORCH_HOME", args.torch_home)

    import torch
    import torch.nn as nn
    from torchvision.models import resnet50, ResNet50_Weights

    weights = ResNet50_Weights.IMAGENET1K_V1
    model = resnet50(weights=weights)
    model = nn.Sequential(*list(model.children())[:-1])   # 输出 (N,2048,1,1)
    model.eval()

    dummy = torch.zeros(1, 3, 224, 224)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    torch.onnx.export(
        model, dummy, args.out,
        input_names=["input"], output_names=["feat"],
        dynamic_axes={"input": {0: "batch"}, "feat": {0: "batch"}},
        opset_version=17, do_constant_folding=True, dynamo=False,
    )
    print("exported:", args.out, os.path.getsize(args.out), "bytes")


if __name__ == "__main__":
    main()
