# syntax=docker/dockerfile:1
# Built by build.sh, which adds command.json as the org.nrg.commands label.
# Base: the builder's Jupyter image, pinned by digest.
FROM quay.io/jupyter/pytorch-notebook:cuda12-hub-4.0.2@sha256:REPLACE_WITH_DIGEST

# Every step runs as root, and the image keeps root as its user whatever the base's
# default (docker-stacks images default to UID 1000): the usual Container Service
# convention. A site can still run it as another UID (its container user setting), so
# code and weights stay world-readable and every write goes under /tmp.
USER root

# System libraries the base lacks (libgl1 and libglib2.0-0 are for opencv-python), and the
# weights directory. Delete what isn't needed.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /opt/models

# Packages the code needs beyond the base, pinned (see references/jupyter-to-container.md).
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

# Model weights, if any. Copy the fetch script on its own so a code change doesn't
# download the weights again. Tokens only through BuildKit secrets, never ARG or ENV.
# chmod in the same RUN: a later chmod layer copies every weight file again.
# For TRIDENT, start from templates/trident_fetch_weights.py.
# ENV TORCH_HOME=/opt/models/torch HF_HOME=/opt/models/hf
# COPY app/fetch_weights.py /app/fetch_weights.py
# RUN --mount=type=secret,id=hf_token,required=true \
#     HF_TOKEN="$(cat /run/secrets/hf_token)" python /app/fetch_weights.py /opt/models \
#     && chmod -R a+rX /opt/models
# RUN --network=none python /app/fetch_weights.py --verify
# ENV HF_HUB_OFFLINE=1

# Notebook mode only: papermill needs a registered python3 kernel. Uncomment both when the
# base is a slim image without ipykernel (add ipykernel to requirements.txt too).
# RUN python -m ipykernel install --sys-prefix --name python3
# RUN jupyter kernelspec list | grep -q python3

# GPU: only for a base image that lacks NVIDIA_VISIBLE_DEVICES, and only when the site runs
# standalone Docker with the nvidia runtime. Never set it in command.json: on Kubernetes it
# can override the GPU device plugin and expose every GPU on the node.
# ENV NVIDIA_VISIBLE_DEVICES=all

COPY app/ /app/
# papermill's --cwd /tmp would otherwise break `import helpers` for modules in /app.
ENV PYTHONPATH=/app

# Code must be readable by whatever UID the server runs containers as.
RUN chmod -R a+rX /app

# A site's container user may have no home directory: keep every write under /tmp.
# docker-stacks images set WORKDIR /home/jovyan, which another UID can't enter.
WORKDIR /tmp
ENV HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache \
    MPLCONFIGDIR=/tmp/matplotlib \
    MPLBACKEND=Agg \
    NUMBA_CACHE_DIR=/tmp/numba \
    PYTHONUNBUFFERED=1

# Container Service runs `/bin/sh -c "<command-line>"` (override-entrypoint: true).
ENTRYPOINT []
CMD []
