"""Build-time only: bake TRIDENT model weights into the image and register them.

    python fetch_weights.py /opt/models   # download, register in local_ckpts.json
    python fetch_weights.py --verify      # with no network: load each model

Gated models also need HF_TOKEN in the environment (a BuildKit secret, never ARG or ENV).

TRIDENT won't download weights when it can't reach huggingface.co, even with a filled
Hugging Face cache, so each file is registered by absolute path in the local_ckpts.json
files inside the installed package. The hest segmenter also builds a torchvision
ResNet-50 whose ImageNet backbone torchvision downloads into TORCH_HOME.

Edit WEIGHTS for the models the notebook uses. Check each encoder's loader in
trident/patch_encoder_models/load.py at the pinned commit: it decides whether the
registered path is a file or a directory, and some encoders reject local paths.
Set TORCH_HOME (and run with the same value) before running this.
"""

import json
import sys
from importlib.util import find_spec
from pathlib import Path

# (registry folder in the trident package, model name, Hugging Face repo, files). The first
# file is registered; the rest are downloaded next to it. Encoders that load with
# Transformers read the registered file's folder, so list their config.json too.
WEIGHTS = [
    # Gated: needs HF_TOKEN.
    ("patch_encoder_models", "uni_v1", "MahmoodLab/UNI", ("pytorch_model.bin",)),
    # ("patch_encoder_models", "<name>", "<org>/<repo>", ("model.safetensors", "config.json")),
    (
        "segmentation_models",
        "hest",
        "MahmoodLab/hest-tissue-seg",
        ("deeplabv3_seg_v4.ckpt",),
    ),
]
NEEDS_RESNET50_BACKBONE = {"hest"}


def registry(folder: str) -> Path:
    package_dir = Path(find_spec("trident").submodule_search_locations[0])
    return package_dir / folder / "local_ckpts.json"


def fetch(root: Path) -> None:
    from huggingface_hub import hf_hub_download

    for folder, name, repo, files in WEIGHTS:
        path, *_ = [
            Path(hf_hub_download(repo, f, local_dir=root / name)).resolve()
            for f in files
        ]
        ckpts = registry(folder)
        entries = json.loads(ckpts.read_text())
        entries[name] = str(path)
        ckpts.write_text(json.dumps(entries, indent=4) + "\n")
        print(f"{name}: {path} registered in {ckpts}")
    if NEEDS_RESNET50_BACKBONE & {name for _, name, _, _ in WEIGHTS}:
        from torchvision.models import ResNet50_Weights

        ResNet50_Weights.IMAGENET1K_V1.get_state_dict(
            progress=False
        )  # into $TORCH_HOME/hub/checkpoints


def verify() -> None:
    from trident.patch_encoder_models import encoder_factory
    from trident.patch_encoder_models.load import BasePatchEncoder
    from trident.segmentation_models import segmentation_model_factory

    if BasePatchEncoder._has_internet:
        sys.exit("--verify must run with no network (RUN --network=none)")
    for folder, name, _, _ in WEIGHTS:
        factory = (
            encoder_factory
            if folder == "patch_encoder_models"
            else segmentation_model_factory
        )
        factory(name)
        print(f"{name} loads with no network")


if __name__ == "__main__":
    if sys.argv[1:] == ["--verify"]:
        verify()
    elif len(sys.argv) == 2:
        fetch(Path(sys.argv[1]))
    else:
        sys.exit(__doc__)
