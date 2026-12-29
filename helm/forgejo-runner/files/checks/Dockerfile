# Runs check.py on the repo (target repo) or on the built image (target image); see check.py.
FROM python:3.12-slim AS repo
RUN --mount=target=/src --mount=from=tools,target=/tools python /tools/check.py repo /src

FROM python:3.12-slim AS image
RUN --mount=from=built,target=/image --mount=from=base,target=/base --mount=from=meta,target=/meta \
    --mount=from=tools,target=/tools python /tools/check.py image /image /meta /base
