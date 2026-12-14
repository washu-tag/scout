# TRIDENT notebooks

Facts from mahmoodlab/trident `main` at 27f7247 (2026-11-26, pyproject version 0.3.2). Re-check
each one at the commit the builder uses: the project moves quickly.

## Install

- Python `>=3.10,<3.13`. No Dockerfile or requirements file in the repo.
- `pip install "git+https://github.com/mahmoodlab/trident@<commit>"`. Never by name:
  PyPI's `trident` is an unrelated astrophysics package. Extras:
  `[patch-encoders]` (CONCH, MUSK, and others from git), `[slide-encoders]`, `[czi]`,
  `[isyntax]`, `[omezarr]`, `[convert]`, `[full]`.
- Core deps include torch, torchvision, timm (`<2`), transformers (`>=4.51,<5`),
  openslide-python, openslide-bin (ships the OpenSlide library, so no apt package),
  opencv-python (not headless; needs `libgl1` and `libglib2.0-0` on slim images),
  geopandas, shapely, h5py, pyvips (imported lazily, only for `trident convert`).
- Check an image with `trident-doctor --profile base` (add `--profile patch-encoders
  --check-gated` for gated models), or
  `python -c "from trident.patch_encoder_models import encoder_factory"`.
- Builders often install it editable from a clone in `/workspace` and change it. Check
  the report's `editable` entry for `dirty: true`.

## Python API (tutorial 1)

```python
from trident import OpenSlideWSI
from trident.segmentation_models import segmentation_model_factory
from trident.patch_encoder_models import encoder_factory

slide = OpenSlideWSI(slide_path=path, lazy_init=False)
seg = segmentation_model_factory("hest")
geojson = slide.segment_tissue(segmentation_model=seg, target_mag=10, job_dir=out, device=dev)
coords = slide.extract_tissue_coords(target_mag=20, patch_size=256, save_coords=out)
slide.visualize_coords(coords_path=coords, save_patch_viz=f"{out}/visualization")
enc = encoder_factory("uni_v1"); enc.eval(); enc.to(dev)
feats = slide.extract_patch_features(patch_encoder=enc, coords_path=coords,
                                     save_features=f"{out}/features_uni_v1", device=dev)
```

The tutorial downloads its test slide from Hugging Face (`snapshot_download` of
`MahmoodLab/unit-testing`). Replace that with the mounted input directory. Drop
`huggingface_hub.login(...)` cells: with baked weights the container needs no token, and
`os.environ['HF_TOKEN']` raises `KeyError` without one.

## CLI alternative

If the notebook runs the API on a list of slides, `run_batch_of_slides.py` (also the
`trident batch` entry point) may replace it:

```
python run_batch_of_slides.py --task all --wsi_dir /input --job_dir /output/trident \
  --patch_encoder conch_v15 --mag 20 --patch_size 256 --segmenter hest --gpus 0
```

Useful flags: `--task {seg,coords,feat,all}`, `--gpus` (`-1` for CPU), `--segmenter
{hest,grandqc,tissueqc,otsu}`, `--wsi_ext`, `--search_nested`, `--custom_list_of_wsis`,
`--skip_errors`, `--patch_encoder_ckpt_path`, `--remove_holes`, `--remove_artifacts`.

Output layout under `--job_dir`: `thumbnails/`, `contours/`, `contours_geojson/`,
`<mag>x_<ps>px_<ov>px_overlap/patches/<slide>_patches.h5`,
`<mag>x_<ps>px_<ov>px_overlap/features_<encoder>/<slide>.h5`, plus `_config_*.json` and
`_logs_*.txt`. Finished slides are skipped on rerun.

Gotchas: `--overlap` must be smaller than `--patch_size` or the job hangs. `hest` needs a
GPU; on CPU use `--segmenter otsu --gpus -1`. `run_single_slide.py` has no CPU path for
encoders.

## Slides in XNAT

- Default extensions: `.png .jpg .jpeg .svs .tif .tiff .dcm .vms .vmu .ndpi .scn .mrxs
  .svslide .bif .czi .isyntax`. A mounted resource also holds `*_catalog.xml`, which this
  list skips, but `.dcm` matches DICOM files of every kind. Pass `--wsi_ext` (or filter
  in code) with exactly the builder's slide format.
- Ask where slides live: a resource on the project, on each session, or on scans of a
  slide microscopy session (`xnat:smSessionData`, `xnat:smScanData`). That decides the
  wrapper context and the unit of work.
- `.mrxs` slides come with a sidecar directory; mount the whole resource, not single
  files.
- Results: the job directory (contours, coordinates, features) goes back as a resource.
  Per-session values worth searching (slides processed, encoder, TRIDENT commit) can go
  in an assessor only if a site admin has created a data type for it; see
  `assessor-and-scan-xml.md`.

## Model weights

Patch encoders and the `hest`, `grandqc`, and `tissueqc` segmenters download weights from
Hugging Face. Gated (approved account plus `HF_TOKEN`): UNI, UNI2, CONCH v1 and v1.5,
Virchow and Virchow2, H-optimus-0 and -1, Prov-GigaPath, Hibou-L, and the slide encoders
(TITAN, Threads, PRISM, GigaPath, Feather). Free: Phikon, Phikon-v2, KEEP, Midnight,
GPFM, PLIP, Kaiko, Lunit, among others. Check licenses: several are non-commercial.
Baking gated weights into an image gives them to anyone who can pull it: check the
model's licence terms, and keep the registry private.

TRIDENT checks for internet access itself, once, when its model modules are imported: a
socket connection to `HF_ENDPOINT` (default `huggingface.co:443`, 3-second timeout), then
an HTTP HEAD fallback with the same timeout. Without access, loading any model that has no
registered local path raises `FileNotFoundError`, even if the Hugging Face cache already
holds the weights. So a baked `HF_HOME` plus `HF_HUB_OFFLINE=1` is not enough on nodes
without internet, and every run there spends several seconds on the check.

What works offline: register each baked weight file in the `local_ckpts.json` files
inside the installed package. Absolute paths are used as-is.

- `trident/patch_encoder_models/local_ckpts.json`: encoder name to weights path.
- `trident/segmentation_models/local_ckpts.json`: segmenter name to weights path.
- A wrong path silently falls back to downloading, so check the paths in the build.
- Some loaders reject a local path (`hibou_l`, MUSK, and H0-mini raised
  `NotImplementedError`). Those need network access at run time.
- The loader decides whether the path is a file or a directory: read the encoder's branch
  in `trident/patch_encoder_models/load.py` at the pinned commit. An encoder that loads with
  Transformers reads the registered file's folder, so bake its `config.json` next to the
  weights (list both files in the template's `WEIGHTS`).
- Run from a clone, `run_batch_of_slides.py` imports the clone's `trident` folder, not
  the installed package. If the image runs it from a clone, install that clone editable
  (`pip install -e`), so the weights are registered where the script reads them.
- `hest` builds torchvision's `deeplabv3_resnet50(weights=None)`, which still downloads
  the ImageNet ResNet-50 backbone (`weights_backbone` defaults to `IMAGENET1K_V1`) into
  `TORCH_HOME`. Bake it too, and set `TORCH_HOME` to the baked path.
- Segmenter weights default to `TRIDENT_HOME`, else `$XDG_CACHE_HOME/trident`, not
  `HF_HOME`.

Build pattern: `templates/trident_fetch_weights.py` downloads the listed files, registers
them, bakes the ResNet-50 backbone, and has a `--verify` mode that loads every model. Use
it with the commented weights block in `templates/Dockerfile`:

```dockerfile
ENV TORCH_HOME=/opt/models/torch HF_HOME=/opt/models/hf
COPY app/fetch_weights.py /app/fetch_weights.py
RUN --mount=type=secret,id=hf_token,required=true \
    HF_TOKEN="$(cat /run/secrets/hf_token)" python /app/fetch_weights.py /opt/models \
    && chmod -R a+rX /opt/models
RUN --network=none python /app/fetch_weights.py --verify
ENV HF_HUB_OFFLINE=1
```

TRIDENT must be installed (from `requirements.txt`) before this block, since the script
writes into the installed package. Build with
`./build.sh <image> --secret id=hf_token,env=HF_TOKEN`. An image with gated weights inside
must stay in a private registry. With no gated models, drop the `--mount=type=secret` line
and the `HF_TOKEN=...` prefix, and build without `--secret`.

Tested with a patch encoder and `hest` at TRIDENT 0.3.2: the build's `--verify` step and a run
with no network as another UID both pass. For other models, check the first build's
output.

If the nodes do have internet access, the alternative is a run-time download with
`HF_TOKEN` passed as a Container Service secret (see `command-json.md`). Each container
then downloads several GB, and the admin has to set the token as a system property on the
XNAT JVM.

## Compute

- One GPU per container is the usual shape. Set `"runtime": "nvidia"` and
  `"generic-resources": {"gpu": "1"}` together (see "GPU" in `command-json.md`); on Swarm
  the admin replaces the `gpu` key. Never set `NVIDIA_VISIBLE_DEVICES` in `command.json`.
- Feature extraction uses a PyTorch DataLoader; set `shm-size` to 2 GB or more.
- Loading a large encoder takes a while. Prefer one container per session or project over
  one per slide when there are many slides.
- `--max_workers` and batch sizes trade memory for speed; leave them at TRIDENT's defaults
  unless the builder tuned them in the notebook.
